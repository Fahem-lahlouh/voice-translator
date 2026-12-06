"""Session de réunion : deux canaux audio -> interventions horodatées.

Canaux reçus de l'extension (PCM 16 bits, 16 kHz, mono, blocs de 100 ms) :

* ``me``     : votre microphone  -> vos interventions (« Moi ») ;
* ``others`` : le son de l'onglet de la réunion -> les autres participants.

Les deux flux sont produits par le même ``AudioContext`` côté navigateur :
leurs horloges sont alignées échantillon par échantillon, ce qui permet de
reconnaître l'écho (le son des haut-parleurs repris par votre micro).

Chaîne pour chaque canal : détection de parole -> (canal « others » :
découpage aux changements de voix et attribution à un interlocuteur) ->
reconnaissance rapide (direct) -> filtres anti-invention -> glossaire et
références -> stockage -> événement « segment » envoyé à l'interface.

Affinage (facultatif) : chaque intervention est ensuite retranscrite par un
second modèle (Whisper guidé par le glossaire), dans un fil de priorité
basse qui ne travaille que lorsque le direct n'a rien en attente. Le texte
affiné remplace celui du direct (événement « segment_update »), sauf si
l'utilisateur l'a déjà corrigé à la main.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

from .asr import Transcriber
from .textproc import Glossary, find_refs
from .vad import Segmenter, SileroVad, SpeechSegment

log = logging.getLogger("mt.session")

SR = 16000
CHANNELS = ("me", "others")
ECHO_KEEP_S = 90.0  # son des autres conservé en mémoire pour détecter l'écho


@dataclass
class SessionSettings:
    langs: tuple = ("fr", "en")
    glossary: str = ""
    me_name: str = "Moi"
    transcription: bool = True
    keep_audio: bool = False
    diarization: bool = True
    mic: bool = True
    refine: bool = True

    @classmethod
    def from_dict(cls, d: dict) -> "SessionSettings":
        s = cls()
        langs = d.get("langs")
        if isinstance(langs, list) and langs and all(isinstance(x, str) and len(x) == 2 for x in langs):
            s.langs = tuple(langs[:4])
        for k in ("glossary", "me_name"):
            v = d.get(k)
            if isinstance(v, str):
                setattr(s, k, v[:20000] if k == "glossary" else (v.strip()[:60] or "Moi"))
        for k in ("transcription", "keep_audio", "diarization", "mic", "refine"):
            v = d.get(k)
            if isinstance(v, bool):
                setattr(s, k, v)
        return s


def envelope(x: np.ndarray, hop: int = 160) -> np.ndarray:
    n = x.size // hop
    if n == 0:
        return np.zeros(0, np.float32)
    e = np.sqrt(np.mean(x[: n * hop].reshape(n, hop) ** 2, axis=1) + 1e-10)
    return np.log(e).astype(np.float32)


def echo_score(mic: np.ndarray, ref: np.ndarray, max_lag_s: float = 0.6) -> float:
    """Corrélation maximale entre enveloppes d'énergie (pas de 10 ms) du
    micro et du son de la réunion, pour un retard de 0 à ``max_lag_s``
    (le micro entend les haut-parleurs *après* l'onglet).

    Les enveloppes résistent au filtrage des haut-parleurs et de la pièce,
    contrairement aux échantillons bruts."""
    em, er = envelope(mic), envelope(ref)
    if em.size < 30 or er.size < em.size:
        return 0.0
    best = 0.0
    lags = int(max_lag_s * 100)
    a = em - em.mean()
    na = np.linalg.norm(a)
    if na < 1e-6:
        return 0.0
    for lag in range(0, min(lags, er.size - em.size) + 1):
        # ref[t - lag] doit ressembler à mic[t] : on décale la référence vers la gauche.
        start = er.size - em.size - lag
        if start < 0:
            break
        b = er[start:start + em.size]
        b = b - b.mean()
        nb = np.linalg.norm(b)
        if nb < 1e-6:
            continue
        best = max(best, float(a @ b / (na * nb)))
    return best


@dataclass
class Channel:
    name: str
    segmenter: Segmenter
    samples: int = 0  # échantillons reçus (horloge du canal)
    prev_lang: Optional[str] = None
    level: float = 0.0
    speech: bool = False


@dataclass
class Clock:
    """Correspondance horloge audio -> heure murale (pauses incluses)."""
    marks: list = field(default_factory=list)  # [(échantillon, heure murale en s)]

    def mark(self, sample: int, wall: float) -> None:
        self.marks.append((sample, wall))

    def wall(self, t_s: float) -> float:
        s = t_s * SR
        base = self.marks[0]
        for m in self.marks:
            if m[0] <= s:
                base = m
        return base[1] + (s - base[0]) / SR


class MeetingSession:
    """Une réunion en cours. ``emit`` reçoit les événements pour l'interface."""

    def __init__(self, *, store, transcriber: Transcriber, settings: SessionSettings,
                 title: str, platform: str, wall_start: float, emit: Callable[[dict], None],
                 speaker_tracker=None, audio_writer_factory=None, refiner=None):
        self.store = store
        self.asr = transcriber
        self.settings = settings
        self.glossary = Glossary.parse(settings.glossary)
        self.emit = emit
        self.tracker = speaker_tracker
        self.meeting_id = store.create_meeting(title, platform, settings.langs,
                                               settings={"keep_audio": settings.keep_audio,
                                                         "diarization": settings.diarization,
                                                         "transcription": settings.transcription},
                                               started_at=wall_start)
        self.clock = Clock()
        self.clock.mark(0, wall_start)
        self.channels = {c: Channel(c, Segmenter(SileroVad(), soft_max_s=8.0, hard_max_s=15.0,
                                                 min_silence_s=0.5)) for c in CHANNELS}
        self._others_buf: deque = deque()  # (échantillon de début, bloc)
        self._others_buf_n = 0
        self.me_speaker = store.ensure_speaker(self.meeting_id, "me", is_me=True,
                                               name=settings.me_name, color=0)
        self.paused = False
        self.stopped = False
        self._q: queue.Queue = queue.Queue()
        self.backlog_s = 0.0
        self.stats = {"segments": 0, "rejected": 0, "echo": 0, "inaudible": 0, "asr_s": 0.0, "audio_s": 0.0}
        self.writer = audio_writer_factory(self.meeting_id) if (audio_writer_factory and settings.keep_audio) else None
        if self.writer:
            store.set_audio_dir(self.meeting_id, str(self.writer.directory))
        self.refiner = refiner if settings.refine else None
        self._rq: queue.Queue = queue.Queue()
        self.refine_backlog_s = 0.0
        self.refine_stats = {"refined": 0, "changed": 0, "asr_s": 0.0}
        self._refine_done = threading.Event()
        self._worker = threading.Thread(target=self._run, name=f"asr-{self.meeting_id}", daemon=True)
        self._worker.start()
        if self.refiner is not None:
            self._refine_worker = threading.Thread(target=self._run_refine, name=f"refine-{self.meeting_id}",
                                                   daemon=True)
            self._refine_worker.start()
        else:
            self._refine_done.set()

    # ------------------------------------------------------------- entrée
    def feed(self, channel: str, pcm: np.ndarray) -> None:
        """Bloc PCM float32 d'un canal. Appelé par le serveur (fil réseau)."""
        if self.stopped or self.paused:
            return
        ch = self.channels[channel]
        start = ch.samples
        ch.samples += pcm.size
        ch.level = float(np.sqrt(np.mean(pcm ** 2))) if pcm.size else 0.0
        if self.writer:
            self.writer.write(channel, pcm)
        if channel == "others":
            self._others_buf.append((start, pcm))
            self._others_buf_n += pcm.size
            while self._others_buf_n > ECHO_KEEP_S * SR:
                _, old = self._others_buf.popleft()
                self._others_buf_n -= old.size
        if channel == "me" and not self.settings.mic:
            return
        if not self.settings.transcription:
            return
        for seg in ch.segmenter.feed(pcm):
            self._enqueue(channel, seg)
        ch.speech = ch.segmenter.in_speech

    def _enqueue(self, channel: str, seg: SpeechSegment) -> None:
        self.backlog_s += seg.t1 - seg.t0
        self._q.put((channel, seg))

    def pause(self) -> None:
        if self.paused or self.stopped:
            return
        for c, ch in self.channels.items():
            seg = ch.segmenter.finish()
            if seg is not None:
                self._enqueue(c, seg)
        self.paused = True
        self.store.set_status(self.meeting_id, "paused")
        self.emit({"type": "state", "meeting_id": self.meeting_id, "state": "paused"})

    def resume(self, wall: float) -> None:
        if not self.paused or self.stopped:
            return
        # L'horloge audio continue là où elle s'était arrêtée ; l'heure murale
        # reprend à l'heure de la reprise.
        self.clock.mark(max(ch.samples for ch in self.channels.values()), wall)
        for ch in self.channels.values():
            ch.segmenter.reset(at_sample=ch.samples)
        self.paused = False
        self.store.set_status(self.meeting_id, "live")
        self.emit({"type": "state", "meeting_id": self.meeting_id, "state": "live"})

    def stop(self, timeout: float = 120.0) -> dict:
        if self.stopped:
            return self.summary()
        if not self.paused:
            for c, ch in self.channels.items():
                seg = ch.segmenter.finish()
                if seg is not None:
                    self._enqueue(c, seg)
        self.stopped = True
        self._q.put(None)
        self._worker.join(timeout)
        # L'affinage restant se poursuit en arrière-plan (voir wait_refined).
        self._rq.put(None)
        if self.writer:
            self.writer.close()
        if self.tracker is not None:
            try:
                self.tracker.finalize(self)
            except Exception:  # la transcription reste valable sans regroupement final
                log.exception("regroupement final des voix impossible")
        self.store.set_status(self.meeting_id, "ended", ended_at=time.time())
        self.emit({"type": "state", "meeting_id": self.meeting_id, "state": "ended"})
        return self.summary()

    def wait_refined(self, timeout: Optional[float] = None) -> bool:
        """Attend la fin de l'affinage (après stop)."""
        return self._refine_done.wait(timeout)

    def summary(self) -> dict:
        r = lambda d: {k: (round(v, 2) if isinstance(v, float) else v) for k, v in d.items()}  # noqa: E731
        out = {"meeting_id": self.meeting_id, **r(self.stats)}
        if self.refiner is not None:
            out["affinage"] = r(self.refine_stats)
        return out

    def metrics(self) -> dict:
        a = self.stats["audio_s"]
        return {
            "type": "metrics", "meeting_id": self.meeting_id,
            "levels": {c: round(ch.level, 4) for c, ch in self.channels.items()},
            "speech": {c: ch.speech for c, ch in self.channels.items()},
            "backlog_s": round(self.backlog_s, 1),
            "refine_backlog_s": round(self.refine_backlog_s, 1),
            "rtf": round(self.stats["asr_s"] / a, 3) if a else 0.0,
            "paused": self.paused,
        }

    # ------------------------------------------------------------ calcul
    def _others_audio(self, t0: float, t1: float) -> np.ndarray:
        s0, s1 = int(t0 * SR), int(t1 * SR)
        parts = []
        for start, blk in list(self._others_buf):
            end = start + blk.size
            if end <= s0 or start >= s1:
                continue
            parts.append(blk[max(0, s0 - start):min(blk.size, s1 - start)])
        return np.concatenate(parts) if parts else np.zeros(0, np.float32)

    def _is_echo(self, seg: SpeechSegment) -> bool:
        # Référence : le son de la réunion un peu avant et pendant l'extrait.
        ref = self._others_audio(seg.t0 - 0.6, seg.t1)
        if ref.size < (seg.t1 - seg.t0 + 0.6) * SR * 0.9:
            return False
        if np.sqrt(np.mean(ref ** 2)) < 1e-3:
            return False  # la réunion était silencieuse : ce ne peut pas être de l'écho
        return echo_score(seg.audio, ref) >= 0.55

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            channel, seg = item
            try:
                self._process(channel, seg)
            except Exception:
                log.exception("traitement d'un extrait impossible")
                self.emit({"type": "warning", "meeting_id": self.meeting_id,
                           "message": "Un passage n'a pas pu être transcrit (erreur interne)."})
            finally:
                self.backlog_s = max(0.0, self.backlog_s - (seg.t1 - seg.t0))

    def _process(self, channel: str, seg: SpeechSegment) -> None:
        dur = seg.t1 - seg.t0
        self.stats["audio_s"] += dur
        if channel == "me" and self._is_echo(seg):
            self.stats["echo"] += 1
            log.debug("extrait du micro ignoré : écho de la réunion (%.1f s)", dur)
            return
        # Qui parle ? (canal « others » : découpage aux changements de voix)
        if channel == "me":
            pieces = [(0.0, dur, self.me_speaker, "sure")]
        elif self.tracker is not None and self.settings.diarization:
            pieces = self.tracker.attribute(self, seg)
        else:
            sid = self.store.ensure_speaker(self.meeting_id, "others", name="Participants", color=1)
            pieces = [(0.0, dur, sid, None)]
        for a, b, speaker_id, conf in pieces:
            audio = seg.audio[int(a * SR):int(b * SR)]
            if audio.size < 0.3 * SR:
                continue
            self._transcribe_piece(channel, seg.t0 + a, seg.t0 + b, audio, speaker_id, conf)

    def _transcribe_piece(self, channel, t0, t1, audio, speaker_id, conf) -> None:
        ch = self.channels[channel]
        res = self.asr.transcribe(audio, prompt=self.glossary.prompt(ch.prev_lang or self.settings.langs[0]),
                                  prev_lang=ch.prev_lang)
        self.stats["asr_s"] += res.asr_s
        if res.rejected:
            self.stats["rejected"] += 1
            # De la parole a été entendue mais rien de fiable n'en sort : on le
            # signale plutôt que de l'ignorer silencieusement — sauf pour les
            # bruits très courts.
            if t1 - t0 >= 1.5 and res.rejected in ("pas de parole nette", "texte répétitif", "débit incohérent"):
                self.stats["inaudible"] += 1
                sid = self._save(channel, t0, t1, speaker_id, conf, kind="inaudible", text="[inaudible]",
                                 lang=None, words=[], uncertain=True, refs=[])
                self._queue_refine(sid, channel, t0, audio, None)
            return
        ch.prev_lang = res.lang
        text = self.glossary.apply(res.text)
        words = [[w.text, round(t0 + w.start, 2), round(t0 + w.end, 2), round(w.prob, 3)] for w in res.words]
        sid = self._save(channel, t0, t1, speaker_id, conf, kind="speech", text=text, lang=res.lang,
                         words=words, uncertain=res.uncertain, refs=find_refs(text))
        self._queue_refine(sid, channel, t0, audio, res.lang)

    def _save(self, channel, t0, t1, speaker_id, conf, *, kind, text, lang, words, uncertain, refs):
        seg = {"channel": channel, "speaker_id": speaker_id, "speaker_conf": conf,
               "t0": round(t0, 2), "t1": round(t1, 2), "wall": round(self.clock.wall(t0), 2),
               "lang": lang, "kind": kind, "text": text, "words": words,
               "uncertain": uncertain, "refs": refs}
        seg["id"] = self.store.add_segment(self.meeting_id, seg)
        self.stats["segments"] += 1
        self.emit({"type": "segment", "meeting_id": self.meeting_id, "segment": seg})
        return seg["id"]

    # ---------------------------------------------------------- affinage
    def _queue_refine(self, seg_id, channel, t0, audio, lang) -> None:
        if self.refiner is None:
            return
        self.refine_backlog_s += audio.size / SR
        self._rq.put((seg_id, channel, t0, audio, lang))

    def _run_refine(self) -> None:
        try:
            while True:
                item = self._rq.get()
                if item is None:
                    return
                # Priorité au direct : on attend qu'il n'ait plus rien en attente.
                while not self.stopped and self.backlog_s > 0.05:
                    time.sleep(0.05)
                seg_id, channel, t0, audio, lang = item
                try:
                    self._refine(seg_id, channel, t0, audio, lang)
                except Exception:
                    log.exception("affinage d'un extrait impossible")
                finally:
                    self.refine_backlog_s = max(0.0, self.refine_backlog_s - audio.size / SR)
        finally:
            self._refine_done.set()
            if self.stopped:
                self.emit({"type": "refined", "meeting_id": self.meeting_id, **self.refine_stats})

    def _refine(self, seg_id, channel, t0, audio, live_lang) -> None:
        res = self.refiner.transcribe(audio, prompt=self.glossary.prompt(live_lang or self.settings.langs[0]),
                                      prev_lang=live_lang)
        self.refine_stats["refined"] += 1
        self.refine_stats["asr_s"] += res.asr_s
        if res.rejected:
            # Le second modèle ne confirme pas : on garde le direct, marqué incertain
            # s'il n'était pas déjà « inaudible ».
            if live_lang is not None and self.store.mark_uncertain(seg_id):
                self._emit_update(seg_id)
            return
        text = self.glossary.apply(res.text)
        words = [[w.text, round(t0 + w.start, 2), round(t0 + w.end, 2), round(w.prob, 3)] for w in res.words]
        if self.store.refine_segment(seg_id, text=text, lang=res.lang, words=words,
                                     uncertain=res.uncertain, refs=find_refs(text)):
            self.refine_stats["changed"] += 1
            self._emit_update(seg_id)

    def _emit_update(self, seg_id) -> None:
        seg = self.store.get_segment(seg_id)
        if seg:
            self.emit({"type": "segment_update", "meeting_id": self.meeting_id, "segment": seg})
