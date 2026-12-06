"""Point d'entrée du moteur local.

    python -m mt_engine                 démarre le moteur (127.0.0.1:47900)
    python -m mt_engine install         télécharge les modèles du profil choisi
    python -m mt_engine selftest ME.wav AUTRES.wav [--glossary F] [--realtime]
                                        rejoue une réunion enregistrée (deux pistes)
                                        dans la vraie chaîne et affiche la transcription
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

from .config import ENGINE_DIR, PROFILES, Config
from .models import ASR_KEYS, CATALOG, SPEAKER_KEYS, ModelManager, ensure_model, is_installed

log = logging.getLogger("mt")


def _config(args) -> Config:
    path = args.config or (ENGINE_DIR / "config.json")
    return Config.load(path, profile=args.profile, port=args.port, data_dir=args.data_dir,
                       models_dir=args.models_dir, asr_model=args.asr_model, refine_model=args.refine_model)


def cmd_install(cfg: Config) -> int:
    keys = [ASR_KEYS[cfg.effective_asr_model]] + list(SPEAKER_KEYS)
    if cfg.effective_refine_model:
        keys.insert(1, ASR_KEYS[cfg.effective_refine_model])
    for k in keys:
        spec = CATALOG[k]
        state = "déjà installé" if is_installed(cfg.models_dir, spec) else f"{spec.total_size / 1e6:.0f} Mo"
        print(f"- {spec.label} [{spec.license}] : {state}")
    last = [0.0]

    def progress(key, done, total):
        now = time.time()
        if now - last[0] > 2 or done >= total:
            last[0] = now
            print(f"  {key} : {100 * done / max(1, total):.0f} %", flush=True)

    for k in keys:
        ensure_model(cfg.models_dir, k, progress)
    print("Modèles installés et vérifiés (SHA-256).")
    return 0


def cmd_serve(cfg: Config) -> int:
    from .server import Engine, run
    from .store import Store

    store = Store(Path(cfg.data_dir) / "reunions.sqlite3")
    models = ModelManager(cfg)
    engine = Engine(cfg, store, models)
    log.info("Données : %s", cfg.data_dir)

    # Chargement anticipé du modèle : la première réunion démarre sans attente.
    def preload():
        try:
            models.transcriber()
            models.refiner()
        except Exception as e:
            log.error("%s", e)
    threading.Thread(target=preload, daemon=True).start()

    stop = asyncio.Event()

    async def main():
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:  # Windows : Ctrl+C lève KeyboardInterrupt
                pass
        await run(engine, stop)

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    store.close()
    return 0


def read_audio(path: str) -> np.ndarray:
    """Fichier audio -> float32 mono 16 kHz (WAV lu directement ; autres
    formats — FLAC, OGG, MP3… — décodés par PyAV)."""
    if path.lower().endswith(".wav"):
        with wave.open(path) as w:
            if w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2:
                return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
    from faster_whisper.audio import decode_audio
    return decode_audio(path, sampling_rate=16000).astype(np.float32)


def cmd_selftest(cfg: Config, args) -> int:
    """Rejoue deux pistes dans la vraie chaîne (même code que pendant une réunion)."""
    from .session import MeetingSession, SessionSettings
    from .store import Store

    me = read_audio(args.me)
    others = read_audio(args.others)
    n = max(me.size, others.size)
    me = np.pad(me, (0, n - me.size))
    others = np.pad(others, (0, n - others.size))
    tmp = tempfile.mkdtemp(prefix="mt-selftest-")
    store = Store(Path(tmp) / "test.sqlite3")
    models = ModelManager(cfg)
    events = []
    wall0 = time.time()
    lat = []
    rlat = []
    live = {}

    def emit(ev):
        if ev.get("type") == "segment":
            seg = ev["segment"]
            # Retard = fin de la parole -> texte disponible.
            lat.append(time.time() - (wall0 + seg["t1"]) if args.realtime else None)
            live[seg["id"]] = seg["text"]
        elif ev.get("type") == "segment_update" and args.realtime:
            rlat.append(time.time() - (wall0 + ev["segment"]["t1"]))
        events.append(ev)

    settings = SessionSettings(glossary=Path(args.glossary).read_text(encoding="utf-8") if args.glossary else "",
                               me_name=args.me_name, diarization=not args.no_diarization)
    asr = models.transcriber()
    tracker = models.speaker_tracker(store) if settings.diarization else None
    s = MeetingSession(store=store, transcriber=asr, settings=settings, title="Test", platform="test",
                       wall_start=wall0, emit=emit, speaker_tracker=tracker, refiner=models.refiner())
    t0 = time.time()
    for k in range(0, n, 1600):
        s.feed("me", me[k:k + 1600])
        s.feed("others", others[k:k + 1600])
        if args.realtime:
            delay = wall0 + (k + 1600) / 16000 - time.time()
            if delay > 0:
                time.sleep(delay)
    summary = s.stop()
    calc = time.time() - t0
    s.wait_refined()
    calc_refine = time.time() - t0
    summary = s.summary()
    m = store.get_meeting(s.meeting_id)
    names = {sp["id"]: (sp["name"] or sp["label"]) for sp in m["speakers"]}
    for seg in m["segments"]:
        ts = time.strftime("%H:%M:%S", time.localtime(seg["wall"]))
        flag = " (?)" if seg["uncertain"] else ""
        conf = f" [{seg['speaker_conf']}]" if seg["speaker_conf"] not in (None, "sure") else ""
        print(f"{ts} – {names.get(seg['speaker_id'], '?')}{conf} : {seg['text']}{flag}")
        if live.get(seg["id"], seg["text"]) != seg["text"]:
            print(f"           (direct : {live[seg['id']]})")
    lat = [x for x in lat if x is not None]
    out = {"resume": summary, "duree_audio_s": round(n / 16000, 1), "calcul_s": round(calc, 1)}
    if s.refiner is not None:
        out["calcul_avec_affinage_s"] = round(calc_refine, 1)
    if rlat:
        out["affinage_retard_median_s"] = round(float(np.median(rlat)), 2)
    if lat:
        out["retard_median_s"] = round(float(np.median(lat)), 2)
        out["retard_max_s"] = round(float(np.max(lat)), 2)
    print(json.dumps(out, ensure_ascii=False))
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump({"meeting": m, "stats": out, "live_texts": live}, fh, ensure_ascii=False, indent=1, default=str)
    store.close()
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="mt_engine", description="Moteur local du transcripteur de réunions")
    p.add_argument("command", nargs="?", default="serve", choices=["serve", "install", "selftest"])
    p.add_argument("me", nargs="?")
    p.add_argument("others", nargs="?")
    p.add_argument("--config")
    p.add_argument("--profile", choices=sorted(PROFILES))
    p.add_argument("--asr-model", choices=sorted(ASR_KEYS), help="modèle du direct")
    p.add_argument("--refine-model", choices=sorted(ASR_KEYS) + ["none"], help="modèle d'affinage (none : aucun)")
    p.add_argument("--port", type=int)
    p.add_argument("--data-dir")
    p.add_argument("--models-dir")
    p.add_argument("--glossary")
    p.add_argument("--me-name", default="Moi")
    p.add_argument("--no-diarization", action="store_true")
    p.add_argument("--realtime", action="store_true")
    p.add_argument("--json-out")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s : %(message)s", datefmt="%H:%M:%S")
    cfg = _config(args)
    if args.command == "install":
        return cmd_install(cfg)
    if args.command == "selftest":
        if not (args.me and args.others):
            p.error("selftest : deux fichiers audio attendus (micro, réunion)")
        return cmd_selftest(cfg, args)
    return cmd_serve(cfg)


if __name__ == "__main__":
    sys.exit(main())
