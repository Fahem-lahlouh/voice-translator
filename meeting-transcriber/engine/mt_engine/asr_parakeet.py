"""Reconnaissance vocale Parakeet TDT 0.6B v3 (NVIDIA), via onnx-asr.

Atouts mesurés (voir docs/etude.md) : plus précis que Whisper small en
français et en anglais, ~6 fois plus rapide sur processeur, ponctuation et
majuscules natives, et surtout **pas d'hallucination** sur le silence : un
transducteur ne « complète » pas un passage vide comme le fait Whisper.

Limites compensées ici :
* pas d'amorce par glossaire -> correction après coup (``Glossary.apply``) ;
* pas d'étiquette de langue -> détection sur le texte (mots-outils FR / EN),
  la langue précédente du canal départageant les extraits trop courts ;
* la probabilité de chaque mot est reconstituée à partir de celles de ses
  sous-mots (minimum), pour signaler les mots douteux.
"""

from __future__ import annotations

import math
import re
import threading
import time
from typing import Optional

import numpy as np

from .asr import AsrResult, Word, judge

SR = 16000

FR_WORDS = set("""le la les un une des de du et est sont pas que qui quoi dans pour sur avec ce cette
ces il elle ils elles on nous vous je tu y en au aux mais ou donc car ne se sa son ses leur
leurs été fait faire très bien oui non merci alors est-ce c'est j'ai qu'il d'un d'une l'on""".split())
EN_WORDS = set("""the a an and is are was were be been to of in on for with that this these those it
he she they we you i not but or so do does did have has had will would can could should
what which who yes no thanks please there their our your my""".split())


def guess_lang(text: str, allowed, prev: Optional[str]) -> tuple:
    words = re.findall(r"[a-zà-ÿ']+", text.lower())
    fr = sum(w in FR_WORDS or w.startswith(("l'", "d'", "j'", "qu'", "c'", "n'", "s'")) for w in words)
    en = sum(w in EN_WORDS for w in words)
    fr += sum(1 for c in text if c in "éèêàùçôîû") * 0.5
    total = fr + en
    if total < 2:
        lang = prev if prev in allowed else allowed[0]
        return lang, 0.5
    lang = "fr" if fr >= en else "en"
    if lang not in allowed:
        lang = allowed[0]
    return lang, max(fr, en) / total


class ParakeetTranscriber:
    WORD_DOUBT = 0.45

    def __init__(self, model_dir: str, *, threads: int = 4, langs=("fr", "en")):
        import onnx_asr
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, threads)
        so.inter_op_num_threads = 1
        so.log_severity_level = 3
        self.model = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", path=model_dir, quantization="int8",
                                         sess_options=so).with_timestamps()
        self.langs = tuple(langs)
        self._lock = threading.Lock()

    def transcribe(self, audio: np.ndarray, *, prompt: str = "", prev_lang: Optional[str] = None,
                   hotwords: Optional[str] = None) -> AsrResult:
        t0 = time.time()
        with self._lock:
            r = self.model.recognize(audio.astype(np.float32), sample_rate=SR)
        text = (r.text or "").strip()
        words = self._words(r)
        lps = [lp for lp in (r.logprobs or []) if lp is not None]
        avg = float(np.mean(lps)) if lps else -5.0
        lang, lp = guess_lang(text, self.langs, prev_lang)
        res = AsrResult(text=text, lang=lang, lang_prob=lp, words=words, avg_logprob=avg,
                        no_speech_prob=0.0, asr_s=time.time() - t0)
        judge(res, audio.size / SR, word_doubt=self.WORD_DOUBT)
        return res

    @staticmethod
    def _words(r) -> list:
        toks = r.tokens or []
        ts = r.timestamps or []
        lps = r.logprobs or [0.0] * len(toks)
        words: list = []
        cur = None
        for i, tok in enumerate(toks):
            start = float(ts[i]) if i < len(ts) else 0.0
            p = math.exp(float(lps[i])) if i < len(lps) and lps[i] is not None else 1.0
            new_word = tok.startswith((" ", "▁")) or cur is None
            piece = tok.replace("▁", " ")
            if new_word and piece.strip() and not re.fullmatch(r"\s*[.,;:!?…»)\]]+", piece):
                if cur is not None:
                    words.append(cur)
                cur = Word(piece.strip(), start, start + 0.08, p)
            elif cur is not None:
                cur.text += piece.strip() if piece.startswith(" ") is False else piece
                cur.end = start + 0.08
                cur.prob = min(cur.prob, p)
        if cur is not None:
            words.append(cur)
        for w in words:
            w.text = w.text.strip()
        return [w for w in words if w.text]
