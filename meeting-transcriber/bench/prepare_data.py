"""Prépare les jeux d'essai à partir d'enregistrements réels libres de droits.

* Multilingual LibriSpeech, partie française « test » (CC-BY-4.0) ;
* LibriSpeech « test-clean » (CC-BY-4.0).

Produit dans DOSSIER :
* asr_fr/*.wav + asr_fr.jsonl : énoncés français (un par locuteur tiré au sort) ;
* asr_en/*.wav + asr_en.jsonl : idem en anglais ;
* conv_*.wav + conv_*.json : conversations reconstituées (tours de parole de
  vrais locuteurs différents, enchaînés avec de courtes pauses), avec la
  vérité terrain « qui parle quand ».

Usage : python prepare_data.py MLS.parquet LS.parquet DOSSIER
"""

from __future__ import annotations

import io
import json
import random
import sys
import wave
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from faster_whisper.audio import decode_audio

SR = 16000


def write_wav(path: Path, audio: np.ndarray) -> None:
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def load_rows(parquet: str, text_col: str):
    t = pq.read_table(parquet)
    rows = t.to_pylist()
    by_spk: dict = {}
    for r in rows:
        by_spk.setdefault(str(r["speaker_id"]), []).append(r)
    return by_spk, text_col


def decode(row) -> np.ndarray:
    return decode_audio(io.BytesIO(row["audio"]["bytes"]), sampling_rate=SR)


def asr_set(by_spk, text_col, out: Path, name: str, per_spk: int, rng, max_items: int) -> None:
    d = out / f"asr_{name}"
    d.mkdir(parents=True, exist_ok=True)
    items = []
    for spk in sorted(by_spk):
        rows = list(by_spk[spk])
        rng.shuffle(rows)
        for r in rows[:per_spk]:
            a = decode(r)
            if not (5.0 <= len(a) / SR <= 20.0):
                continue
            fid = f"{name}_{r['id']}"
            write_wav(d / f"{fid}.wav", a)
            items.append({"id": fid, "speaker": spk, "text": r[text_col], "duration": round(len(a) / SR, 2)})
    rng.shuffle(items)
    items = items[:max_items]
    keep = {i["id"] for i in items}
    for f in d.glob("*.wav"):
        if f.stem not in keep:
            f.unlink()
    with open(out / f"asr_{name}.jsonl", "w", encoding="utf-8") as fh:
        for i in sorted(items, key=lambda x: x["id"]):
            fh.write(json.dumps(i, ensure_ascii=False) + "\n")
    print(f"asr_{name}: {len(items)} énoncés, {sum(i['duration'] for i in items) / 60:.1f} min")


def conversation(by_spk, text_col, speakers, n_turns, rng, out: Path, name: str,
                 lang_of=None) -> None:
    """Enchaîne des tours de parole (2 à 9 s) de vrais locuteurs différents."""
    pools = {s: list(by_spk[s]) for s in speakers}
    for p in pools.values():
        rng.shuffle(p)
    audio = [np.zeros(int(0.5 * SR), dtype=np.float32)]
    t = 0.5
    turns = []
    prev = None
    for _ in range(n_turns):
        spk = rng.choice([s for s in speakers if s != prev])
        prev = spk
        row = pools[spk].pop()
        a = decode(row)
        # Tour court ou long, comme en réunion (réponse brève / explication).
        dur = rng.choice([2.0, 3.0, 4.0, 6.0, 9.0])
        a = a[: int(dur * SR)] if len(a) > dur * SR else a
        # Fondu de 30 ms pour éviter un clic à la coupe.
        f = min(len(a), int(0.03 * SR))
        a[-f:] *= np.linspace(1, 0, f, dtype=np.float32)
        turns.append({"speaker": spk, "start": round(t, 3), "end": round(t + len(a) / SR, 3),
                      "text_full": row[text_col], "lang": (lang_of or {}).get(spk)})
        audio.append(a)
        gap = rng.uniform(0.25, 0.9)
        audio.append(np.zeros(int(gap * SR), dtype=np.float32))
        t += len(a) / SR + gap
    full = np.concatenate(audio)
    write_wav(out / f"{name}.wav", full)
    with open(out / f"{name}.json", "w", encoding="utf-8") as fh:
        json.dump({"duration": round(len(full) / SR, 2), "speakers": speakers, "turns": turns},
                  fh, ensure_ascii=False, indent=1)
    print(f"{name}: {len(turns)} tours, {len(full) / SR / 60:.1f} min, {len(speakers)} locuteurs")


def main() -> int:
    mls, ls, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261206)
    fr, fr_col = load_rows(mls, "transcript")
    en, en_col = load_rows(ls, "text")
    asr_set(fr, fr_col, out, "fr", per_spk=3, rng=rng, max_items=40)
    asr_set(en, en_col, out, "en", per_spk=1, rng=rng, max_items=30)
    fr_spk = sorted(fr)
    en_spk = sorted(en)
    # 1) Réunion de 4 personnes en français.
    conversation(fr, fr_col, rng.sample(fr_spk, 4), 60, rng, out, "conv_fr4")
    # 2) Réunion de 6 personnes en français (plus difficile).
    conversation(fr, fr_col, rng.sample(fr_spk, 6), 70, rng, out, "conv_fr6")
    # 3) Réunion mixte : 3 francophones + 2 anglophones.
    sf, se = rng.sample(fr_spk, 3), rng.sample(en_spk, 2)
    mixed = {**{s: fr[s] for s in sf}, **{s: en[s] for s in se}}
    # Les colonnes de texte diffèrent : on les unifie.
    for s in se:
        for r in mixed[s]:
            r["transcript"] = r["text"]
    conversation(mixed, "transcript", sf + se, 60, rng, out, "conv_mix5",
                 lang_of={**{s: "fr" for s in sf}, **{s: "en" for s in se}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
