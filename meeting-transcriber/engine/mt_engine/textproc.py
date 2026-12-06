"""Vocabulaire technique : glossaire, références de tickets, amorce du modèle.

Le glossaire est un texte libre, une entrée par ligne :

    Kubernetes | cube air nettes, kuber netes      → terme et formes mal reconnues
    PROJ                                            → préfixe de ticket (tout en majuscules)
    # commentaire

* Les termes servent d'**amorce** à Whisper (il les écrit alors correctement).
* Les formes mal reconnues listées après « | » sont remplacées par le terme.
* Un terme tout en majuscules de 2 à 10 lettres est aussi un **préfixe de
  ticket** : « PROJ 1234 », « proj-1234 », « Proj tiret 1234 » deviennent
  « PROJ-1234 ».

Aucune correction ne touche au sens : on ne réécrit que l'orthographe de
termes déclarés par l'utilisateur, et on ne fait que *repérer* les autres
références (numéros d'incident, de ticket…).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_TERMS = 400
MAX_LINE = 200


@dataclass
class Glossary:
    terms: list = field(default_factory=list)
    aliases: dict = field(default_factory=dict)  # forme fautive (minuscules) -> terme
    ticket_keys: list = field(default_factory=list)

    @classmethod
    def parse(cls, text: str) -> "Glossary":
        g = cls()
        for raw in (text or "").splitlines()[: MAX_TERMS]:
            line = raw.strip()[:MAX_LINE]
            if not line or line.startswith("#"):
                continue
            term, _, alias = line.partition("|")
            term = term.strip()
            if not term:
                continue
            g.terms.append(term)
            for a in alias.split(","):
                a = a.strip().lower()
                if a and a != term.lower():
                    g.aliases[a] = term
            if re.fullmatch(r"[A-Z][A-Z0-9]{1,9}", term):
                g.ticket_keys.append(term)
        return g

    def prompt(self, lang: str) -> str:
        """Amorce : une phrase naturelle citant les termes (plus efficace
        qu'une liste brute, constaté dans le projet de doublage)."""
        if not self.terms:
            return ""
        terms = ", ".join(self.terms[:60])
        if lang == "fr":
            return f"Réunion de projet informatique. Sujets : {terms}."
        return f"IT project meeting. Topics: {terms}."

    def apply(self, text: str) -> str:
        out = text
        for wrong, term in sorted(self.aliases.items(), key=lambda kv: -len(kv[0])):
            out = re.sub(rf"(?<!\w){re.escape(wrong)}(?!\w)", term, out, flags=re.IGNORECASE)
        for t in self.terms:
            # Casse officielle restaurée (« kubernetes » → « Kubernetes »).
            if len(t) >= 3:
                out = re.sub(rf"(?<!\w){re.escape(t)}(?!\w)", t, out, flags=re.IGNORECASE)
        for key in self.ticket_keys:
            out = re.sub(rf"(?<![\w-]){re.escape(key)}\s*(?:-|–|tiret|dash|\s)\s*(\d{{1,7}})\b",
                         rf"{key}-\1", out, flags=re.IGNORECASE)
        return out


# Références reconnues sans configuration (repérage seulement, pas de réécriture).
REF_PATTERNS = [
    ("ticket", re.compile(r"\b[A-Z][A-Z0-9]{1,9}-\d{1,7}\b")),  # JIRA, YouTrack…
    ("incident", re.compile(r"\b(?:INC|CHG|PRB|RITM|REQ|TASK)\d{5,10}\b", re.I)),  # ServiceNow
    ("ticket", re.compile(r"(?:(?<=ticket )|(?<=ticket n° )|(?<=ticket numéro )|(?<=issue )|(?<=bug )|(?<=PR )|(?<=MR ))#?\d{2,7}\b", re.I)),
    ("version", re.compile(r"\bv?\d+\.\d+(?:\.\d+)+\b")),
]


def find_refs(text: str) -> list:
    seen, out = set(), []
    for kind, rx in REF_PATTERNS:
        for m in rx.finditer(text):
            v = m.group(0)
            if v.upper() not in seen:
                seen.add(v.upper())
                out.append({"kind": kind, "value": v, "start": m.start(), "end": m.end()})
    return out
