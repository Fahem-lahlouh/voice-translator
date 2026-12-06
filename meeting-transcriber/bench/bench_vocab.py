"""Vocabulaire technique : chaque intervention de la réunion de test est
transcrite par chaque moteur, avec et sans glossaire.

Mesures : WER (texte normalisé) et « termes retrouvés » (noms d'applications,
références de tickets, numéros de version écrits exactement comme attendu,
casse ignorée).

Usage : python bench_vocab.py DOSSIER_REUNION DOSSIER_MODELES moteur...
  moteurs : whisper:small, whisper:small+glossaire, whisper:large-v3-turbo+glossaire,
            parakeet-v3, parakeet-v3+glossaire
"""

from __future__ import annotations

import json
import re
import sys
import time
import wave
from pathlib import Path

import jiwer
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from mt_engine.textproc import Glossary  # noqa: E402
from bench_asr import norm  # noqa: E402

SR = 16000


def read_wav(p: Path) -> np.ndarray:
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def main() -> int:
    root, mdir = Path(sys.argv[1]), sys.argv[2]
    gt = json.load(open(root / "meeting.json", encoding="utf-8"))
    mix = read_wav(root / "meeting_mix.wav")
    gl = Glossary.parse((root / "glossaire.txt").read_text(encoding="utf-8"))
    results = {}
    for name in sys.argv[3:]:
        base, _, opt = name.partition("+")
        use_gl = opt == "glossaire"
        if base.startswith("whisper:"):
            from faster_whisper import WhisperModel
            m = WhisperModel(base.split(":")[1], device="cpu", compute_type="int8", cpu_threads=4,
                             download_root=mdir)

            def rec(a, lang, m=m):
                segs, _ = m.transcribe(a, language=lang, beam_size=5, condition_on_previous_text=False,
                                       initial_prompt=(gl.prompt(lang) if use_gl else None))
                return " ".join(s.text.strip() for s in segs)
        else:
            import onnx_asr
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.intra_op_num_threads = 4
            m = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", quantization="int8", sess_options=so)

            def rec(a, lang, m=m):
                return m.recognize(a, sample_rate=SR)
        refs, hyps, found, total, calc, dur = [], [], 0, 0, 0.0, 0.0
        rows = []
        for t in gt["turns"]:
            a = mix[int((t["start"] - 0.2) * SR):int((t["end"] + 0.2) * SR)]
            t0 = time.time()
            hyp = rec(a, t["lang"])
            calc += time.time() - t0
            dur += len(a) / SR
            if use_gl:
                hyp = gl.apply(hyp)
            refs.append(norm(t["text"]))
            hyps.append(norm(hyp) or "∅")
            ok = [term for term in t["terms"] if re.search(re.escape(term), hyp, re.I)]
            found += len(ok)
            total += len(t["terms"])
            rows.append({"ref": t["text"], "hyp": hyp, "termes_manques": [x for x in t["terms"] if x not in ok]})
        results[name] = {"wer": round(100 * jiwer.wer(refs, hyps), 1), "termes": f"{found}/{total}",
                         "rtf": round(calc / dur, 3), "details": rows}
        print(json.dumps({name: {k: v for k, v in results[name].items() if k != "details"}}, ensure_ascii=False),
              flush=True)
    with open(root / "vocab_results.json", "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
