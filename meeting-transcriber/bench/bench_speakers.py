"""Évalue la reconnaissance des interlocuteurs sur de vrais enregistrements.

1. Vérification de voix (empreintes mémorisées) : pour chaque paire
   d'énoncés français, « même personne ? ». Donne le taux d'égale erreur (EER)
   et les seuils utilisés par le moteur.
2. Diarisation sur les conversations reconstituées (prepare_data.py), en
   simulant le fonctionnement réel :
   * détection de parole par blocs de 100 ms, comme en direct ;
   * découpage aux changements de voix ;
   * attribution en direct (OnlineClustering) ;
   * passe de fin de réunion (refine : fusion des centres + réattribution).
   Mesure : part du temps de parole attribuée au mauvais interlocuteur
   (après la meilleure correspondance étiquette ↔ personne), nombre
   d'interlocuteurs trouvés, et justesse des extraits marqués « sûrs ».

Usage : python bench_speakers.py DOSSIER_JEU DOSSIER_MODELES [SEUIL_DIRECT SEUIL_FIN]
  (seuils par défaut : 0.40 et 0.45, ceux du moteur)
"""

from __future__ import annotations

import itertools
import json
import sys
import time
import wave
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from mt_engine.speakers import (ChangeDetector, OnlineClustering, SpeakerEmbedder,  # noqa: E402
                                l2n, refine)
from mt_engine.vad import Segmenter, SileroVad  # noqa: E402

SR = 16000


def read_wav(p: Path) -> np.ndarray:
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def eer(same: np.ndarray, diff: np.ndarray):
    ths = np.linspace(-0.2, 1.0, 1201)
    best = (1.0, 0.0)
    for t in ths:
        frr = float((same < t).mean())
        far = float((diff >= t).mean())
        if abs(frr - far) < best[0]:
            best = (abs(frr - far), t, (frr + far) / 2)
    return best[2], best[1]


def verification(root: Path, emb: SpeakerEmbedder) -> dict:
    items = [json.loads(l) for l in open(root / "asr_fr.jsonl", encoding="utf-8")]
    items += [json.loads(l) for l in open(root / "asr_en.jsonl", encoding="utf-8")]
    vecs, spk = [], []
    t0 = time.time()
    dur = 0.0
    for it in items:
        lang = "fr" if it["id"].startswith("fr_") else "en"
        a = read_wav(root / f"asr_{lang}" / f"{it['id']}.wav")
        dur += len(a) / SR
        # Extrait de 4 s : durée réaliste d'une intervention.
        vecs.append(emb.embed(a[: 4 * SR]))
        spk.append(it["speaker"])
    rtf = (time.time() - t0) / dur
    V = np.stack(vecs)
    S = V @ V.T
    same, diff = [], []
    for i, j in itertools.combinations(range(len(V)), 2):
        (same if spk[i] == spk[j] else diff).append(S[i, j])
    e, th = eer(np.array(same), np.array(diff))
    return {"paires_meme": len(same), "paires_diff": len(diff), "eer": round(e * 100, 2),
            "seuil_eer": round(float(th), 3),
            "cos_meme_median": round(float(np.median(same)), 3),
            "cos_diff_p99": round(float(np.percentile(diff, 99)), 3),
            "rtf_empreinte": round(rtf, 4)}


def diarize(audio: np.ndarray, emb: SpeakerEmbedder, chg: ChangeDetector, th_online: float,
            th_final: float, use_change: bool = True):
    seg = Segmenter(SileroVad(), soft_max_s=6.0, hard_max_s=12.0)
    pieces = []  # (t0, t1, emb, online_cid, confidence)
    online = OnlineClustering(threshold=th_online)
    calc = 0.0
    for k in range(0, len(audio), 1600):
        for s in seg.feed(audio[k:k + 1600]):
            t = time.time()
            spans = chg.split(s.audio) if use_change else [(0.0, len(s.audio) / SR)]
            for a, b in spans:
                x = s.audio[int(a * SR):int(b * SR)]
                e = emb.embed(x)
                asg = online.assign(e, b - a)
                pieces.append((s.t0 + a, s.t0 + b, e, asg.cid, asg.confidence))
            calc += time.time() - t
    last = seg.finish()
    if last is not None:
        e = emb.embed(last.audio)
        asg = online.assign(e, last.t1 - last.t0)
        pieces.append((last.t0, last.t1, e, asg.cid, asg.confidence))
    t = time.time()
    ok = [i for i, p in enumerate(pieces) if p[2] is not None and p[3] is not None]
    final = np.zeros(len(pieces), int)
    if ok:
        E = np.stack([pieces[i][2] for i in ok])
        W = np.array([pieces[i][1] - pieces[i][0] for i in ok])
        lab = refine(E, W, np.array([pieces[i][3] for i in ok]), th_final)
        for i, l in zip(ok, lab):
            final[i] = l
        # Extraits sans empreinte : étiquette du centre le plus proche dans le temps.
        for i in range(len(pieces)):
            if final[i] == 0:
                near = min(ok, key=lambda j: abs(pieces[j][0] - pieces[i][0]))
                final[i] = final[near]
    calc += time.time() - t
    return pieces, final, calc


def score(turns, pieces, labels, dur: float):
    """Erreur d'attribution sur le temps de parole (pas de 10 ms)."""
    n = int(dur * 100) + 1
    ref = np.full(n, -1)
    spk_ids = sorted({t["speaker"] for t in turns})
    for t in turns:
        ref[int(t["start"] * 100):int(t["end"] * 100)] = spk_ids.index(t["speaker"])
    hyp = np.full(n, -1)
    for p, l in zip(pieces, labels):
        if l is None:
            continue
        hyp[int(p[0] * 100):int(p[1] * 100)] = l
    speech = ref >= 0
    hl = sorted({int(h) for h in hyp if h >= 0})
    M = np.zeros((len(spk_ids), max(1, len(hl))))
    for a in range(len(spk_ids)):
        for b, h in enumerate(hl):
            M[a, b] = np.sum((ref == a) & (hyp == h))
    r, c = linear_sum_assignment(-M)
    correct = M[r, c].sum()
    missed = np.sum(speech & (hyp < 0))
    total = speech.sum()
    mapping = {hl[cc]: rr for rr, cc in zip(r, c)} if hl else {}
    return {"erreur_attribution": round(100 * (total - correct - missed) / total, 1),
            "parole_non_couverte": round(100 * missed / total, 1),
            "interlocuteurs_trouves": len(hl), "interlocuteurs_reels": len(spk_ids)}, mapping, ref


def confidence_accuracy(pieces, online_map_ref, ref):
    """Pour les extraits marqués « sûre » en direct : part correctement attribuée."""
    stats = {}
    for p in pieces:
        conf = p[4]
        if p[3] is None:
            continue
        seg = ref[int(p[0] * 100):int(p[1] * 100)]
        seg = seg[seg >= 0]
        if seg.size == 0:
            continue
        truth = np.bincount(seg).argmax()
        ok = online_map_ref.get(p[3]) == truth
        s = stats.setdefault(conf, [0, 0])
        s[0] += ok
        s[1] += 1
    return {k: f"{v[0]}/{v[1]} ({100 * v[0] / v[1]:.0f} %)" for k, v in stats.items()}


def main() -> int:
    root, mdir = Path(sys.argv[1]), Path(sys.argv[2])
    # DOSSIER_MODELES : celui du moteur (engine/models) ou un dossier à plat.
    def find(*cands):
        return str(next((mdir / c for c in cands if (mdir / c).is_file()), mdir / cands[0]))
    emb = SpeakerEmbedder(find("speakers/wespeaker/voxceleb_resnet34_LM.onnx", "wespeaker_resnet34_LM.onnx"), threads=4)
    chg = ChangeDetector(find("speakers/segmentation/model.onnx", "segmentation-3.0.onnx"), threads=4)
    res = {"verification": verification(root, emb)}
    print(json.dumps(res, ensure_ascii=False), flush=True)
    th_on = float(sys.argv[3]) if len(sys.argv) > 3 else 0.40
    th_fin = float(sys.argv[4]) if len(sys.argv) > 4 else 0.45
    for name in ("conv_fr4", "conv_fr6", "conv_mix5"):
        gt = json.load(open(root / f"{name}.json", encoding="utf-8"))
        audio = read_wav(root / f"{name}.wav")
        for use_change in (False, True):
            pieces, final, calc = diarize(audio, emb, chg, th_on, th_fin, use_change)
            online_labels = [p[3] for p in pieces]
            s_on, map_on, ref = score(gt["turns"], pieces, online_labels, gt["duration"])
            s_fin, _, _ = score(gt["turns"], pieces, list(final), gt["duration"])
            out = {"conversation": name, "decoupage_changements": use_change,
                   "direct": s_on, "fin_de_reunion": s_fin,
                   "confiance_direct": confidence_accuracy(pieces, map_on, ref),
                   "rtf": round(calc / gt["duration"], 3)}
            res[f"{name}_{'chg' if use_change else 'vad'}"] = out
            print(json.dumps(out, ensure_ascii=False), flush=True)
    with open(root.parent / "speaker_results.json", "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
