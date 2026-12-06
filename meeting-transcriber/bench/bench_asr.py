"""Compare des moteurs de reconnaissance vocale locaux sur de vrais enregistrements.

Mesures : taux d'erreur sur les mots (WER, texte normalisé), temps de calcul
rapporté à la durée audio (RTF : 0,2 = 1 min d'audio traitée en 12 s),
justesse de la détection de langue (français / anglais, sans indication).

Usage : python bench_asr.py DOSSIER_JEU moteur [moteur...]
  moteurs : whisper:small, whisper:large-v3-turbo, whisper:medium, parakeet-v3
"""

from __future__ import annotations

import json
import re
import sys
import time
import unicodedata
import wave
from pathlib import Path

import numpy as np
import jiwer

THREADS = 4
LANGS = ("fr", "en")


def read_wav(p: Path) -> np.ndarray:
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def norm(t: str) -> str:
    t = unicodedata.normalize("NFC", t.lower()).replace("’", "'")
    t = re.sub(r"[^\w' ]+", " ", t)
    t = t.replace("'", "' ")  # « d'ouvrir » → « d' ouvrir » des deux côtés
    return re.sub(r"\s+", " ", t).strip()


class Whisper:
    def __init__(self, size: str, models_dir: str):
        from faster_whisper import WhisperModel
        self.m = WhisperModel(size, device="cpu", compute_type="int8", cpu_threads=THREADS,
                              download_root=models_dir)

    def __call__(self, audio):
        # Détection limitée aux langues attendues (évite « nn », « ca »…).
        _, _, probs = self.m.detect_language(audio)
        lang = max((p for p in probs if p[0] in LANGS), key=lambda p: p[1])[0]
        segs, _ = self.m.transcribe(audio, language=lang, beam_size=5, vad_filter=False,
                                    condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segs), lang


class Parakeet:
    def __init__(self, models_dir: str):
        import onnx_asr
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = THREADS
        self.m = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", quantization="int8",
                                     sess_options=so)

    def __call__(self, audio):
        txt = self.m.recognize(audio, sample_rate=16000)
        return txt, None


def load(name: str, models_dir: str):
    if name.startswith("whisper:"):
        return Whisper(name.split(":", 1)[1], models_dir)
    if name == "parakeet-v3":
        return Parakeet(models_dir)
    raise SystemExit(f"moteur inconnu : {name}")


def run(engine_name: str, root: Path, models_dir: str) -> dict:
    t0 = time.time()
    eng = load(engine_name, models_dir)
    load_s = time.time() - t0
    eng(np.zeros(16000 * 2, dtype=np.float32))  # échauffement
    out = {"engine": engine_name, "load_s": round(load_s, 1)}
    for lang in LANGS:
        items = [json.loads(l) for l in open(root / f"asr_{lang}.jsonl", encoding="utf-8")]
        refs, hyps, dur, calc, lang_ok, n_lang = [], [], 0.0, 0.0, 0, 0
        for it in items:
            a = read_wav(root / f"asr_{lang}" / f"{it['id']}.wav")
            t = time.time()
            hyp, det = eng(a)
            calc += time.time() - t
            dur += len(a) / 16000
            refs.append(norm(it["text"]))
            hyps.append(norm(hyp) or "∅")
            if det:
                n_lang += 1
                lang_ok += det == lang
        wer = jiwer.wer(refs, hyps)
        out[lang] = {"n": len(items), "audio_min": round(dur / 60, 1), "wer": round(wer * 100, 1),
                     "rtf": round(calc / dur, 3),
                     "lang_acc": (round(lang_ok / n_lang, 3) if n_lang else None)}
        # Quelques exemples pour juger à l'œil.
        out[lang]["exemples"] = [{"ref": r, "hyp": h} for r, h in list(zip(refs, hyps))[:3]]
        print(json.dumps({engine_name: {lang: {k: v for k, v in out[lang].items() if k != 'exemples'}}},
                         ensure_ascii=False), flush=True)
    return out


def main() -> int:
    root = Path(sys.argv[1])
    models_dir = str(root.parent / "models")
    results = [run(n, root, models_dir) for n in sys.argv[2:]]
    with open(root.parent / "asr_results.json", "a", encoding="utf-8") as fh:
        for r in results:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
