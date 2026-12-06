"""Reconnaissance vocale multilingue (Whisper via faster-whisper / CTranslate2).

Principes, dictés par l'exigence « ne rien inventer » :

* la langue est détectée **pour chaque intervention**, parmi les langues
  autorisées seulement (français / anglais par défaut) : Whisper ne peut donc
  pas « dériver » vers une langue voisine sur un passage difficile ;
* un extrait très court (« ok », « oui ») dont la langue est douteuse garde la
  langue précédente du même canal ;
* le vocabulaire du glossaire (applications, projets, sigles) est donné au
  modèle comme amorce : c'est ce qui lui fait écrire « Kubernetes » plutôt que
  « cube air nettes » ;
* chaque mot garde sa probabilité : les mots douteux sont signalés à
  l'utilisateur au lieu d'être présentés comme sûrs ;
* un passage où Whisper ne produit que du bruit ou une phrase « parasite »
  connue (« Sous-titres réalisés par la communauté d'Amara.org »…) est rejeté
  et signalé comme inaudible : il n'apparaît jamais comme une parole réelle.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import zlib
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

log = logging.getLogger("mt.asr")

SR = 16000

# Phrases que Whisper produit sur du silence ou de la musique (apprises sur
# des sous-titres de vidéos). Comparées au texte entier normalisé.
HALLUCINATIONS = {
    "sous titres réalisés par la communauté d amara org",
    "sous titres réalisés para la communauté d amara org",
    "sous titrage st 501",
    "sous titrage société radio canada",
    "merci d avoir regardé cette vidéo",
    "merci d avoir regardé",
    "merci de votre attention",
    "abonnez vous",
    "n oubliez pas de vous abonner",
    "thanks for watching",
    "thank you for watching",
    "please subscribe",
    "subtitles by the amara org community",
    "you",
}
# Courtes formules plausibles en réunion mais aussi typiques des
# hallucinations : acceptées seulement si la parole est nette.
WEAK = {"merci", "thank you", "thanks", "ok", "okay", "bye", "au revoir", "oui", "non"}


def _norm(t: str) -> str:
    t = t.lower().replace("’", "'")
    t = re.sub(r"[^\w]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


@dataclass
class Word:
    text: str
    start: float
    end: float
    prob: float


@dataclass
class AsrResult:
    text: str
    lang: str
    lang_prob: float
    words: list = field(default_factory=list)
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0
    rejected: Optional[str] = None  # raison du rejet, sinon None
    uncertain: bool = False  # passage globalement douteux
    asr_s: float = 0.0

    def to_dict(self) -> dict:
        return {
            "text": self.text, "lang": self.lang, "lang_prob": round(self.lang_prob, 3),
            "words": [[w.text, round(w.start, 2), round(w.end, 2), round(w.prob, 3)] for w in self.words],
            "avg_logprob": round(self.avg_logprob, 3), "no_speech_prob": round(self.no_speech_prob, 3),
            "uncertain": self.uncertain, "rejected": self.rejected,
        }


def compression_ratio(text: str) -> float:
    b = text.encode("utf-8")
    return len(b) / max(1, len(zlib.compress(b)))


def judge(r: AsrResult, dur_s: float, word_doubt: float = 0.45) -> None:
    """Rejette les sorties non fiables, marque les passages douteux (commun aux moteurs)."""
    n = _norm(r.text)
    if not n:
        r.rejected = "vide"
        return
    if n in HALLUCINATIONS:
        r.rejected = "phrase parasite connue"
        return
    if compression_ratio(r.text) > 2.6 and len(r.text) > 40:
        r.rejected = "texte répétitif"
        return
    if r.no_speech_prob > 0.6 and r.avg_logprob < -0.8:
        r.rejected = "pas de parole nette"
        return
    if n in WEAK and (r.avg_logprob < -0.7 or r.no_speech_prob > 0.4):
        r.rejected = "formule courte douteuse"
        return
    # Débit impossible : plus de 7 mots par seconde de parole.
    if len(n.split()) > 7 * max(dur_s, 0.5) + 3:
        r.rejected = "débit incohérent"
        return
    doubtful = [w for w in r.words if w.prob < word_doubt]
    r.uncertain = r.avg_logprob < -0.75 or (len(r.words) >= 3 and len(doubtful) / len(r.words) > 0.4)


class Transcriber:
    """Enveloppe thread-safe autour d'un modèle faster-whisper."""

    WORD_DOUBT = 0.45  # en dessous : mot affiché comme douteux

    def __init__(self, model_path: str, *, threads: int = 4, device: str = "cpu",
                 compute_type: str = "int8", langs=("fr", "en"), beam_size: int = 5):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(model_path, device=device, compute_type=compute_type,
                                  cpu_threads=threads)
        self.langs = tuple(langs)
        self.beam_size = beam_size
        self._lock = threading.Lock()

    def detect_language(self, audio: np.ndarray) -> tuple:
        _, _, probs = self.model.detect_language(audio)
        allowed = [p for p in probs if p[0] in self.langs]
        if not allowed:
            return self.langs[0], 0.0
        lang, p = max(allowed, key=lambda x: x[1])
        total = sum(q for _, q in allowed) or 1.0
        return lang, p / total  # probabilité relative aux langues autorisées

    def transcribe(self, audio: np.ndarray, *, prompt: str = "", prev_lang: Optional[str] = None,
                   hotwords: Optional[str] = None) -> AsrResult:
        t0 = time.time()
        with self._lock:
            if len(self.langs) == 1:
                lang, lp = self.langs[0], 1.0
            else:
                lang, lp = self.detect_language(audio)
                # Extrait court et langue douteuse : on garde celle du canal.
                if prev_lang in self.langs and lp < 0.8 and audio.size < 3 * SR:
                    lang = prev_lang
            segs, _info = self.model.transcribe(
                audio, language=lang, beam_size=self.beam_size, word_timestamps=True,
                vad_filter=False, condition_on_previous_text=False,
                initial_prompt=prompt or None, hotwords=hotwords or None,
                temperature=[0.0, 0.2, 0.4], compression_ratio_threshold=2.4,
                log_prob_threshold=-1.0, no_speech_threshold=0.6,
                suppress_blank=True,
            )
            segs = list(segs)
        words: list = []
        texts = []
        lp_sum, lp_n, nsp = 0.0, 0, 0.0
        for s in segs:
            texts.append(s.text.strip())
            lp_sum += s.avg_logprob * max(1, len(s.tokens))
            lp_n += max(1, len(s.tokens))
            nsp = max(nsp, s.no_speech_prob)
            for w in (s.words or []):
                words.append(Word(w.word, float(w.start), float(w.end), float(w.probability)))
        text = re.sub(r"\s+", " ", " ".join(texts)).strip()
        res = AsrResult(text=text, lang=lang, lang_prob=lp, words=words,
                        avg_logprob=(lp_sum / lp_n if lp_n else -5.0), no_speech_prob=nsp,
                        asr_s=time.time() - t0)
        judge(res, audio.size / SR, word_doubt=self.WORD_DOUBT)
        return res
