"""Serveur local (WebSocket), réservé à l'extension.

Protections (reprises du projet de doublage, éprouvées) :
* écoute sur 127.0.0.1 uniquement (refus de toute autre adresse) ;
* en-tête ``Origin`` obligatoirement celui de l'extension : une page web ou
  une autre extension est refusée avant l'ouverture du WebSocket ;
* en-tête ``Host`` limité à la boucle locale (anti « DNS rebinding ») ;
* jeton partagé facultatif, comparé en temps constant ;
* messages validés (type, taille, champs) ; un message invalide ferme la
  connexion.

Deux rôles de connexion :
* ``capture`` (document offscreen) : une seule à la fois ; envoie l'audio
  des deux canaux et les commandes démarrer / pause / reprise / arrêt ;
* ``ui`` (panneau latéral, historique, options) : appels de méthodes
  (« rpc ») et réception en direct des nouvelles interventions.
"""

from __future__ import annotations

import asyncio
import hmac
import http
import json
import logging
import time
from typing import Optional

import numpy as np
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from . import PROTOCOL_VERSION, __version__
from .config import Config
from .session import CHANNELS, MeetingSession, SessionSettings

log = logging.getLogger("mt.server")

MAX_JSON = 1024 * 1024
MAX_AUDIO_SAMPLES = 2 * 16000  # 2 s par trame au maximum
CLOSE_POLICY = 1008
CLOSE_REPLACED = 4001


class ProtocolError(Exception):
    pass


def _str(p: dict, key: str, max_len: int = 500, required: bool = True) -> str:
    v = p.get(key)
    if v is None and not required:
        return ""
    if not isinstance(v, str) or len(v) > max_len:
        raise ProtocolError(f"paramètre « {key} » invalide")
    return v


def _int(p: dict, key: str) -> int:
    v = p.get(key)
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise ProtocolError(f"paramètre « {key} » invalide")
    return v


class Engine:
    """État du moteur : stockage, modèles chargés, réunion en cours."""

    def __init__(self, cfg: Config, store, models):
        self.cfg = cfg
        self.store = store
        self.models = models  # mt_engine.models.ModelManager
        self.session: Optional[MeetingSession] = None
        self.capture: Optional[ServerConnection] = None
        self.ui: set = set()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._allowed_origins = cfg.allowed_origins()
        self._allowed_hosts = {f"127.0.0.1:{cfg.port}", f"localhost:{cfg.port}", f"[::1]:{cfg.port}"}

    # ------------------------------------------------------- événements
    def broadcast(self, event: dict) -> None:
        """Appelable depuis n'importe quel fil."""
        data = json.dumps(event, ensure_ascii=False)
        if self.loop is None:
            return

        def _send():
            targets = list(self.ui) + ([self.capture] if self.capture else [])
            for ws in targets:
                asyncio.ensure_future(self._safe_send(ws, data))

        self.loop.call_soon_threadsafe(_send)

    @staticmethod
    async def _safe_send(ws, data) -> None:
        try:
            await ws.send(data)
        except ConnectionClosed:
            pass

    # ----------------------------------------------------- filtrage HTTP
    def process_request(self, connection: ServerConnection, request):
        headers = request.headers
        host = headers.get("Host", "")
        if host not in self._allowed_hosts:
            log.warning("Connexion refusée : en-tête Host inattendu (%r)", host)
            return connection.respond(http.HTTPStatus.FORBIDDEN, "Hôte refusé.\n")
        path = request.path.split("?", 1)[0]
        origin = headers.get("Origin")
        if path == "/health":
            response = connection.respond(http.HTTPStatus.OK, "meeting-transcriber: ok\n")
            if origin in self._allowed_origins:
                response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Cache-Control"] = "no-store"
            return response
        if path != "/ws":
            return connection.respond(http.HTTPStatus.NOT_FOUND, "Introuvable.\n")
        if origin not in self._allowed_origins:
            log.warning("Connexion refusée : origine non autorisée (%r)", origin)
            return connection.respond(http.HTTPStatus.FORBIDDEN, "Origine refusée.\n")
        return None

    # -------------------------------------------------------- connexion
    async def handler(self, ws: ServerConnection) -> None:
        try:
            first = await asyncio.wait_for(ws.recv(), timeout=5)
        except (asyncio.TimeoutError, ConnectionClosed):
            await ws.close(CLOSE_POLICY, "poignée de main attendue")
            return
        try:
            hello = self._json(first)
            if hello.get("type") != "hello" or hello.get("protocol") != PROTOCOL_VERSION:
                raise ProtocolError("protocole incompatible")
            if self.cfg.auth_token:
                tok = hello.get("token")
                if not isinstance(tok, str) or not hmac.compare_digest(tok, self.cfg.auth_token):
                    raise ProtocolError("jeton invalide")
            role = hello.get("role")
            if role not in ("capture", "ui"):
                raise ProtocolError("rôle inconnu")
        except ProtocolError as e:
            await ws.close(CLOSE_POLICY, str(e))
            return
        await ws.send(json.dumps({"type": "welcome", "version": __version__, "protocol": PROTOCOL_VERSION,
                                  "status": self.status()}, ensure_ascii=False))
        if role == "ui":
            await self._ui_loop(ws)
        else:
            await self._capture_loop(ws)

    def status(self) -> dict:
        s = self.session
        return {
            "models": self.models.status(),
            "profile": self.cfg.profile,
            "asr_model": self.cfg.effective_asr_model,
            "refine_model": self.cfg.effective_refine_model,
            "meeting": ({"id": s.meeting_id, "paused": s.paused} if s and not s.stopped else None),
            "capture_connected": self.capture is not None,
        }

    @staticmethod
    def _json(msg) -> dict:
        if not isinstance(msg, str) or len(msg) > MAX_JSON:
            raise ProtocolError("message texte attendu")
        try:
            obj = json.loads(msg)
        except json.JSONDecodeError as e:
            raise ProtocolError("JSON invalide") from e
        if not isinstance(obj, dict):
            raise ProtocolError("objet JSON attendu")
        return obj

    # ------------------------------------------------------------ capture
    async def _capture_loop(self, ws: ServerConnection) -> None:
        old = self.capture
        self.capture = ws
        if old is not None:
            await old.close(CLOSE_REPLACED, "remplacée par une nouvelle connexion")
        loop = asyncio.get_running_loop()
        try:
            async for msg in ws:
                if isinstance(msg, bytes):
                    self._on_audio(msg)
                    continue
                m = self._json(msg)
                t = m.get("type")
                if t == "start":
                    res = await loop.run_in_executor(None, self._start, m)
                    await ws.send(json.dumps(res, ensure_ascii=False))
                elif t == "pause":
                    if self.session:
                        self.session.pause()
                elif t == "resume":
                    wall = m.get("wall")
                    if self.session and isinstance(wall, (int, float)):
                        self.session.resume(float(wall) / 1000.0)
                elif t == "stop":
                    res = await loop.run_in_executor(None, self._stop)
                    await ws.send(json.dumps({"type": "stopped", **res}, ensure_ascii=False))
                elif t == "mic":
                    if self.session and isinstance(m.get("enabled"), bool):
                        self.session.settings.mic = m["enabled"]
                elif t == "ping":
                    await ws.send(json.dumps({"type": "pong"}))
                else:
                    raise ProtocolError("type de message inconnu")
        except ProtocolError as e:
            log.warning("Capture : %s", e)
            await ws.close(CLOSE_POLICY, str(e))
        except ConnectionClosed:
            pass
        finally:
            if self.capture is ws:
                self.capture = None
                # Connexion perdue en pleine réunion : on met en pause (rien
                # n'est perdu) ; l'extension reprendra la même réunion.
                if self.session and not self.session.stopped:
                    self.session.pause()

    def _on_audio(self, data: bytes) -> None:
        if self.session is None or self.session.stopped:
            return
        if len(data) < 3 or (len(data) - 1) % 2 or (len(data) - 1) // 2 > MAX_AUDIO_SAMPLES:
            raise ProtocolError("trame audio invalide")
        ch = data[0]
        if ch >= len(CHANNELS):
            raise ProtocolError("canal inconnu")
        pcm = np.frombuffer(data, dtype="<i2", offset=1).astype(np.float32) / 32768.0
        self.session.feed(CHANNELS[ch], pcm)

    def _start(self, m: dict) -> dict:
        try:
            meeting = m.get("meeting") or {}
            title = _str(meeting, "title", 200, required=False) or "Réunion"
            platform = _str(meeting, "platform", 60, required=False)
            wall = m.get("wall")
            if not isinstance(wall, (int, float)):
                raise ProtocolError("heure de démarrage manquante")
            settings = SessionSettings.from_dict(m.get("settings") or {})
            resume_id = m.get("resume_meeting_id")
        except ProtocolError as e:
            return {"type": "start_error", "error": str(e)}
        s = self.session
        if s and not s.stopped:
            if resume_id == s.meeting_id:
                s.resume(float(wall) / 1000.0)
                return {"type": "started", "meeting_id": s.meeting_id, "resumed": True}
            s.stop()
        try:
            transcriber = self.models.transcriber()
        except Exception as e:  # modèle absent ou illisible
            log.exception("modèle de reconnaissance indisponible")
            return {"type": "start_error", "error": f"Modèle de reconnaissance indisponible : {e}"}
        tracker = self.models.speaker_tracker(self.store) if (settings.diarization and self.cfg.diarization) else None
        self.session = MeetingSession(
            store=self.store, transcriber=transcriber, settings=settings, title=title,
            platform=platform, wall_start=float(wall) / 1000.0, emit=self.broadcast,
            speaker_tracker=tracker, audio_writer_factory=self.models.audio_writer_factory(),
            refiner=self.models.refiner() if settings.refine else None)
        log.info("Réunion démarrée : %s (%s)", self.session.meeting_id, platform or "?")
        self.broadcast({"type": "state", "meeting_id": self.session.meeting_id, "state": "live"})
        return {"type": "started", "meeting_id": self.session.meeting_id, "resumed": False,
                "diarization": tracker is not None, "refine": self.session.refiner is not None}

    def _stop(self) -> dict:
        s = self.session
        if s is None:
            return {"meeting_id": None}
        res = s.stop()
        log.info("Réunion terminée : %s", res)
        return res

    # ----------------------------------------------------------------- ui
    async def _ui_loop(self, ws: ServerConnection) -> None:
        self.ui.add(ws)
        loop = asyncio.get_running_loop()
        try:
            async for msg in ws:
                m = self._json(msg)
                if m.get("type") != "rpc":
                    raise ProtocolError("type de message inconnu")
                rid = m.get("id")
                if not isinstance(rid, int):
                    raise ProtocolError("identifiant d'appel invalide")
                method = m.get("method")
                params = m.get("params") or {}
                if not isinstance(params, dict):
                    raise ProtocolError("paramètres invalides")
                fn = getattr(self, f"rpc_{method}", None) if isinstance(method, str) and method.isidentifier() else None
                if fn is None:
                    await ws.send(json.dumps({"type": "rpc", "id": rid, "ok": False, "error": "méthode inconnue"}))
                    continue
                try:
                    result = await loop.run_in_executor(None, fn, params)
                    out = {"type": "rpc", "id": rid, "ok": True, "result": result}
                except ProtocolError as e:
                    out = {"type": "rpc", "id": rid, "ok": False, "error": str(e)}
                except Exception as e:
                    log.exception("appel %s", method)
                    out = {"type": "rpc", "id": rid, "ok": False, "error": f"erreur interne : {e}"}
                await ws.send(json.dumps(out, ensure_ascii=False))
        except ProtocolError as e:
            await ws.close(CLOSE_POLICY, str(e))
        except ConnectionClosed:
            pass
        finally:
            self.ui.discard(ws)

    # Méthodes appelables par l'interface (paramètres validés).
    def rpc_status(self, p):
        return self.status()

    def rpc_list_meetings(self, p):
        q = _str(p, "query", 200, required=False)
        spk = _str(p, "speaker", 80, required=False)
        df, dt = p.get("from"), p.get("to")
        for v in (df, dt):
            if v is not None and not isinstance(v, (int, float)):
                raise ProtocolError("date invalide")
        return self.store.list_meetings(q, spk, df, dt)

    def rpc_get_meeting(self, p):
        m = self.store.get_meeting(_str(p, "id", 64))
        if m is None:
            raise ProtocolError("réunion introuvable")
        return m

    def rpc_rename_meeting(self, p):
        return self.store.rename_meeting(_str(p, "id", 64), _str(p, "title", 200))

    def rpc_rename_speaker(self, p):
        ok = self.store.rename_speaker(_int(p, "speaker_id"), _str(p, "name", 80))
        if ok:
            self.broadcast({"type": "speaker", "speaker_id": p["speaker_id"], "name": p["name"].strip() or None})
        return ok

    def rpc_update_segment(self, p):
        sid = _int(p, "segment_id")
        ok = True
        if "text" in p:
            ok = self.store.update_segment_text(sid, _str(p, "text", 5000))
        if ok and "speaker_id" in p:
            ok = self.store.set_segment_speaker(sid, _int(p, "speaker_id"))
        return ok

    def rpc_search(self, p):
        return self.store.search_segments(_str(p, "id", 64), _str(p, "query", 200))

    def rpc_delete_meeting(self, p):
        mid = _str(p, "id", 64)
        if self.session and self.session.meeting_id == mid and not self.session.stopped:
            raise ProtocolError("arrêtez la transcription avant de supprimer cette réunion")
        return self.store.delete_meeting(mid)


async def run(engine: Engine, stop_event: Optional[asyncio.Event] = None) -> None:
    engine.loop = asyncio.get_running_loop()
    cfg = engine.cfg

    async def metrics_task():
        while True:
            await asyncio.sleep(1.0)
            s = engine.session
            if s and not s.stopped:
                engine.broadcast(s.metrics())

    async with serve(engine.handler, cfg.host, cfg.port, process_request=engine.process_request,
                     max_size=MAX_JSON, ping_interval=20, ping_timeout=20):
        log.info("Moteur à l'écoute sur ws://%s:%d/ws (profil %s)", cfg.host, cfg.port, cfg.profile)
        task = asyncio.create_task(metrics_task())
        try:
            if stop_event is None:
                await asyncio.Future()
            else:
                await stop_event.wait()
        finally:
            task.cancel()
            if engine.session and not engine.session.stopped:
                await asyncio.get_running_loop().run_in_executor(None, engine.session.stop)
