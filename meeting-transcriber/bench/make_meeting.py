"""Génère une réunion technique de test, avec vérité terrain.

Voix de synthèse Piper (libres) pour 5 personnes, dont « moi » sur une piste
séparée (le micro) et les autres sur la piste « réunion » (le son de l'onglet).
Le texte prononcé est écrit comme on le dit (« ABC 4512 »), la référence
comme on veut le lire (« ABC-4512 »).

Usage : python make_meeting.py DOSSIER_VOIX DOSSIER_SORTIE
Produit : meeting_me.wav, meeting_others.wav, meeting_mix.wav, meeting.json
"""

from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

import numpy as np

SR = 16000

# (personne, voix, n° de locuteur Piper)
PEOPLE = {
    "Tanguy": ("fr_FR-tom-medium", None),
    "Said": ("fr_FR-upmc-medium", 1),  # « moi » : piste micro
    "Reda": ("fr_FR-upmc-medium", 0),
    "Inès": ("fr_FR-siwis-medium", None),
    "Alan": ("en_GB-alan-medium", None),
}
ME = "Said"

# (personne, texte prononcé, texte de référence attendu, termes à retrouver)
SCRIPT = [
    ("Tanguy", "Bonjour à tous. On commence par le point sur le sprint.",
     "Bonjour à tous. On commence par le point sur le sprint.", []),
    ("Tanguy", "Est-ce que le ticket ABC 4512 a été livré en intégration ?",
     "Est-ce que le ticket ABC-4512 a été livré en intégration ?", ["ABC-4512"]),
    ("Said", "Oui, il a été livré et testé. Le pipeline Jenkins est passé au vert.",
     "Oui, il a été livré et testé. Le pipeline Jenkins est passé au vert.", ["Jenkins"]),
    ("Reda", "Je vais faire les tests en préproduction sur Kubernetes demain matin.",
     "Je vais faire les tests en préproduction sur Kubernetes demain matin.", ["Kubernetes"]),
    ("Inès", "Attention, il y a une fuite mémoire dans le microservice de facturation.",
     "Attention, il y a une fuite mémoire dans le microservice de facturation.", ["microservice"]),
    ("Tanguy", "Said, tu peux redémarrer le pod de l'API Gateway avant midi ?",
     "Said, tu peux redémarrer le pod de l'API Gateway avant midi ?", ["API Gateway"]),
    ("Said", "Oui, je m'en occupe, et je mets à jour la page Confluence.",
     "Oui, je m'en occupe, et je mets à jour la page Confluence.", ["Confluence"]),
    ("Alan", "Can you check the Grafana dashboard for the payment service latency?",
     "Can you check the Grafana dashboard for the payment service latency?", ["Grafana"]),
    ("Reda", "Le batch Talend plante à cause d'un timeout sur la base PostgreSQL.",
     "Le batch Talend plante à cause d'un timeout sur la base PostgreSQL.", ["Talend", "PostgreSQL"]),
    ("Inès", "Les logs sont dans Kibana, regarde l'index Elasticsearch de la prod.",
     "Les logs sont dans Kibana, regarde l'index Elasticsearch de la prod.", ["Kibana", "Elasticsearch"]),
    ("Alan", "The hotfix for ticket ABC 4520 is merged into the release branch.",
     "The hotfix for ticket ABC-4520 is merged into the release branch.", ["ABC-4520"]),
    ("Tanguy", "Très bien. On décide de livrer la version deux point quatre vendredi.",
     "Très bien. On décide de livrer la version 2.4 vendredi.", ["2.4"]),
    ("Said", "Je m'engage à livrer le correctif avant jeudi soir.",
     "Je m'engage à livrer le correctif avant jeudi soir.", []),
    ("Reda", "Et qui s'occupe de la migration Terraform du cluster de recette ?",
     "Et qui s'occupe de la migration Terraform du cluster de recette ?", ["Terraform"]),
    ("Tanguy", "On n'a pas encore de responsable, on en reparle lundi.",
     "On n'a pas encore de responsable, on en reparle lundi.", []),
    ("Inès", "Dernier point : le jeton OAuth expire trop vite sur l'application mobile.",
     "Dernier point : le jeton OAuth expire trop vite sur l'application mobile.", ["OAuth"]),
    ("Said", "Je crée une sous-tâche dans Jira et je l'assigne à Reda.",
     "Je crée une sous-tâche dans Jira et je l'assigne à Reda.", ["Jira"]),
    ("Tanguy", "Parfait, merci à tous, bonne journée.",
     "Parfait, merci à tous, bonne journée.", []),
]

GLOSSARY = """# Glossaire de test
ABC
Jenkins
Kubernetes
API Gateway
Confluence
Grafana
Talend
PostgreSQL
Kibana
Elasticsearch
Terraform
OAuth
Jira
"""


def synth(voice, text: str, speaker_id) -> np.ndarray:
    from piper import SynthesisConfig

    cfg = SynthesisConfig(speaker_id=speaker_id, length_scale=1.0)
    parts = [c.audio_float_array for c in voice.synthesize(text, cfg)]
    a = np.concatenate(parts).astype(np.float32)
    sr = voice.config.sample_rate
    if sr != SR:  # rééchantillonnage linéaire (22,05 kHz -> 16 kHz)
        t = np.arange(int(len(a) * SR / sr)) * sr / SR
        a = np.interp(t, np.arange(len(a)), a).astype(np.float32)
    return a * 0.8


def write(path: Path, a: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(a, -1, 1) * 32767).astype("<i2").tobytes())


def main() -> int:
    from piper import PiperVoice

    vdir, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    voices = {}
    clips = []
    for who, spoken, ref, terms in SCRIPT:
        vname, sid = PEOPLE[who]
        if vname not in voices:
            voices[vname] = PiperVoice.load(str(vdir / f"{vname}.onnx"))
        clips.append((who, synth(voices[vname], spoken, sid), ref, terms))
    t = 1.0
    turns = []
    for who, a, ref, terms in clips:
        turns.append({"speaker": who, "me": who == ME, "start": round(t, 3), "end": round(t + len(a) / SR, 3),
                      "text": ref, "terms": terms, "lang": "en" if who == "Alan" else "fr"})
        t += len(a) / SR + 0.7
    n = int((t + 1.0) * SR)
    me, others = np.zeros(n, np.float32), np.zeros(n, np.float32)
    for (who, a, _, _), tr in zip(clips, turns):
        s = int(tr["start"] * SR)
        (me if who == ME else others)[s:s + len(a)] += a
    write(out / "meeting_me.wav", me)
    write(out / "meeting_others.wav", others)
    write(out / "meeting_mix.wav", me + others)
    (out / "glossaire.txt").write_text(GLOSSARY, encoding="utf-8")
    with open(out / "meeting.json", "w", encoding="utf-8") as fh:
        json.dump({"duration": round(n / SR, 2), "me": ME, "turns": turns}, fh, ensure_ascii=False, indent=1)
    print(f"réunion : {len(turns)} interventions, {n / SR:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
