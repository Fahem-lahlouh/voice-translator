"""Évalue la sortie de « mt_engine selftest --json-out » sur la réunion de
synthèse (bench/make_meeting.py) : taux d'erreur de mots du direct et de
l'affinage, termes techniques retrouvés, attribution des interlocuteurs.

    python eval_selftest.py meeting.json selftest.json
"""

from __future__ import annotations

import json
import sys
from collections import Counter

import jiwer

from bench_asr import norm


def main() -> int:
    gt = json.load(open(sys.argv[1], encoding="utf-8"))
    st = json.load(open(sys.argv[2], encoding="utf-8"))
    m = st["meeting"]
    live = {int(k): v for k, v in (st.get("live_texts") or {}).items()}
    segs = sorted(m["segments"], key=lambda s: s["t0"])
    speakers = {s["id"]: s for s in m["speakers"]}
    turns = gt["turns"]

    def text_of(which):
        return " ".join(norm(live.get(s["id"], s["text"]) if which == "direct" else s["text"]) for s in segs)

    ref = " ".join(norm(t["text"]) for t in turns)
    out = {}
    for which in ("direct", "final"):
        hyp = text_of(which)
        terms = [t for tt in turns for t in tt.get("terms", [])]
        found = sum(1 for t in terms if norm(t) in hyp)
        out[which] = {"wer": round(100 * jiwer.wer(ref, hyp), 1), "termes": f"{found}/{len(terms)}"}
    # Attribution : chaque intervention reconnue -> tour de référence le plus recouvrant.
    pairs = Counter()
    for s in segs:
        best = max(turns, key=lambda t: min(t["end"], s["t1"]) - max(t["start"], s["t0"]))
        sp = speakers.get(s["speaker_id"]) or {}
        pairs[(best["speaker"] + (" (moi)" if best["me"] else ""), "MOI" if sp.get("is_me") else sp.get("label"))] += 1
    # Correspondance majoritaire étiquette -> personne.
    by_label = {}
    for (who, lab), n in pairs.items():
        if n > by_label.get(lab, ("", 0))[1]:
            by_label[lab] = (who, n)
    ok = sum(n for (who, lab), n in pairs.items() if by_label[lab][0] == who)
    total = sum(pairs.values())
    out["interlocuteurs"] = {"interventions_bien_attribuees": f"{ok}/{total}",
                             "voix_reelles": len({t["speaker"] for t in turns}),
                             "voix_trouvees": len({lab for _, lab in pairs})}
    out["mesures"] = st.get("stats")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
