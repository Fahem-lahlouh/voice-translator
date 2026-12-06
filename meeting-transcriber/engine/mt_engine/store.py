"""Stockage local des réunions (SQLite, un seul fichier sur votre disque).

* Recherche plein texte (FTS5) sur les interventions.
* Suppression **définitive** d'une réunion : lignes effacées, index plein
  texte mis à jour, fichiers audio supprimés, puis ``VACUUM`` pour que les
  données ne subsistent pas dans les pages libres du fichier.
* Les empreintes vocales mémorisées sont dans une table séparée, chacune
  accompagnée de la trace du consentement de la personne.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS meetings (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  started_at REAL NOT NULL,
  ended_at REAL,
  platform TEXT,
  status TEXT NOT NULL DEFAULT 'live',
  langs TEXT,
  audio_dir TEXT,
  settings TEXT
);
CREATE TABLE IF NOT EXISTS speakers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
  label TEXT NOT NULL,
  name TEXT,
  is_me INTEGER NOT NULL DEFAULT 0,
  color INTEGER NOT NULL DEFAULT 0,
  voiceprint_id INTEGER,
  UNIQUE(meeting_id, label)
);
CREATE TABLE IF NOT EXISTS segments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
  channel TEXT NOT NULL,
  speaker_id INTEGER REFERENCES speakers(id) ON DELETE SET NULL,
  speaker_conf TEXT,
  t0 REAL NOT NULL,
  t1 REAL NOT NULL,
  wall REAL NOT NULL,
  lang TEXT,
  kind TEXT NOT NULL DEFAULT 'speech',
  text TEXT NOT NULL,
  original_text TEXT,
  words TEXT,
  uncertain INTEGER NOT NULL DEFAULT 0,
  refs TEXT,
  refined INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS seg_meeting ON segments(meeting_id, t0);
CREATE VIRTUAL TABLE IF NOT EXISTS segments_fts USING fts5(
  text, content='segments', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS seg_ai AFTER INSERT ON segments BEGIN
  INSERT INTO segments_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS seg_ad AFTER DELETE ON segments BEGIN
  INSERT INTO segments_fts(segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS seg_au AFTER UPDATE OF text ON segments BEGIN
  INSERT INTO segments_fts(segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
  INSERT INTO segments_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TABLE IF NOT EXISTS voiceprints (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  is_me INTEGER NOT NULL DEFAULT 0,
  embedding BLOB NOT NULL,
  seconds REAL NOT NULL,
  created_at REAL NOT NULL,
  consent TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS analyses (
  meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  provider TEXT NOT NULL,
  created_at REAL NOT NULL,
  data TEXT NOT NULL,
  PRIMARY KEY (meeting_id, kind)
);
"""


def _row(r: sqlite3.Row) -> dict:
    return {k: r[k] for k in r.keys()}


class Store:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA secure_delete=ON")  # pages effacées remplies de zéros
        self.db.executescript(SCHEMA)
        self.db.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema', ?)", (str(SCHEMA_VERSION),))

    def close(self) -> None:
        with self._lock:
            self.db.close()

    # ------------------------------------------------------------ réunions
    def create_meeting(self, title: str, platform: str = "", langs=("fr", "en"),
                       settings: Optional[dict] = None, started_at: Optional[float] = None) -> str:
        mid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        with self._lock:
            self.db.execute(
                "INSERT INTO meetings(id, title, started_at, platform, status, langs, settings) "
                "VALUES (?,?,?,?,?,?,?)",
                (mid, title[:200] or "Réunion", started_at or time.time(), platform[:60],
                 "live", ",".join(langs), json.dumps(settings or {}, ensure_ascii=False)))
        return mid

    def set_status(self, mid: str, status: str, ended_at: Optional[float] = None) -> None:
        with self._lock:
            self.db.execute("UPDATE meetings SET status=?, ended_at=COALESCE(?, ended_at) WHERE id=?",
                            (status, ended_at, mid))

    def set_audio_dir(self, mid: str, path: str) -> None:
        with self._lock:
            self.db.execute("UPDATE meetings SET audio_dir=? WHERE id=?", (path, mid))

    def rename_meeting(self, mid: str, title: str) -> bool:
        title = title.strip()[:200]
        if not title:
            return False
        with self._lock:
            return self.db.execute("UPDATE meetings SET title=? WHERE id=?", (title, mid)).rowcount == 1

    def get_meeting(self, mid: str) -> Optional[dict]:
        with self._lock:
            r = self.db.execute("SELECT * FROM meetings WHERE id=?", (mid,)).fetchone()
            if not r:
                return None
            m = _row(r)
            m["settings"] = json.loads(m["settings"] or "{}")
            m["speakers"] = [_row(x) for x in self.db.execute(
                "SELECT * FROM speakers WHERE meeting_id=? ORDER BY is_me DESC, id", (mid,))]
            m["segments"] = [self._seg(x) for x in self.db.execute(
                "SELECT * FROM segments WHERE meeting_id=? ORDER BY t0, id", (mid,))]
            return m

    def list_meetings(self, query: str = "", speaker: str = "", date_from: Optional[float] = None,
                      date_to: Optional[float] = None, limit: int = 200) -> list:
        """Recherche par mot-clé (plein texte), interlocuteur et période."""
        sql = ("SELECT m.id, m.title, m.started_at, m.ended_at, m.platform, m.status, "
               "(SELECT COUNT(*) FROM segments s WHERE s.meeting_id=m.id) AS n_segments, "
               "(SELECT GROUP_CONCAT(COALESCE(sp.name, sp.label), ', ') FROM speakers sp "
               " WHERE sp.meeting_id=m.id) AS speakers FROM meetings m WHERE 1=1")
        args: list = []
        if query.strip():
            sql += (" AND (m.id IN (SELECT s.meeting_id FROM segments s JOIN segments_fts f "
                    "ON f.rowid=s.id WHERE segments_fts MATCH ?) OR m.title LIKE ?)")
            args += [fts_query(query), f"%{query.strip()}%"]
        if speaker.strip():
            sql += " AND m.id IN (SELECT meeting_id FROM speakers WHERE COALESCE(name, label) LIKE ?)"
            args.append(f"%{speaker.strip()}%")
        if date_from is not None:
            sql += " AND m.started_at >= ?"
            args.append(date_from)
        if date_to is not None:
            sql += " AND m.started_at < ?"
            args.append(date_to)
        sql += " ORDER BY m.started_at DESC LIMIT ?"
        args.append(int(limit))
        with self._lock:
            return [_row(r) for r in self.db.execute(sql, args)]

    def search_segments(self, mid: str, query: str, limit: int = 50) -> list:
        with self._lock:
            return [self._seg(r) for r in self.db.execute(
                "SELECT s.* FROM segments s JOIN segments_fts f ON f.rowid=s.id "
                "WHERE s.meeting_id=? AND segments_fts MATCH ? ORDER BY s.t0 LIMIT ?",
                (mid, fts_query(query), limit))]

    def delete_meeting(self, mid: str) -> bool:
        """Effacement définitif : base, index, fichiers audio."""
        with self._lock:
            r = self.db.execute("SELECT audio_dir FROM meetings WHERE id=?", (mid,)).fetchone()
            if not r:
                return False
            self.db.execute("DELETE FROM segments WHERE meeting_id=?", (mid,))
            self.db.execute("DELETE FROM speakers WHERE meeting_id=?", (mid,))
            self.db.execute("DELETE FROM analyses WHERE meeting_id=?", (mid,))
            self.db.execute("DELETE FROM meetings WHERE id=?", (mid,))
            self.db.execute("INSERT INTO segments_fts(segments_fts) VALUES ('optimize')")
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.db.execute("VACUUM")
        if r["audio_dir"]:
            d = Path(r["audio_dir"])
            if d.is_dir():
                for f in d.iterdir():
                    f.unlink(missing_ok=True)
                d.rmdir()
        return True

    # ------------------------------------------------------ interlocuteurs
    def ensure_speaker(self, mid: str, label: str, *, is_me: bool = False, name: Optional[str] = None,
                       color: int = 0) -> int:
        with self._lock:
            r = self.db.execute("SELECT id FROM speakers WHERE meeting_id=? AND label=?", (mid, label)).fetchone()
            if r:
                return r["id"]
            return self.db.execute(
                "INSERT INTO speakers(meeting_id, label, name, is_me, color) VALUES (?,?,?,?,?)",
                (mid, label, name, int(is_me), color)).lastrowid

    def rename_speaker(self, speaker_id: int, name: str) -> bool:
        name = name.strip()[:80] or None
        with self._lock:
            return self.db.execute("UPDATE speakers SET name=? WHERE id=?", (name, speaker_id)).rowcount == 1

    # ------------------------------------------------------- interventions
    def add_segment(self, mid: str, seg: dict) -> int:
        with self._lock:
            return self.db.execute(
                "INSERT INTO segments(meeting_id, channel, speaker_id, speaker_conf, t0, t1, wall, lang, "
                "kind, text, words, uncertain, refs) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, seg["channel"], seg.get("speaker_id"), seg.get("speaker_conf"), seg["t0"], seg["t1"],
                 seg["wall"], seg.get("lang"), seg.get("kind", "speech"), seg["text"],
                 json.dumps(seg.get("words") or [], ensure_ascii=False), int(bool(seg.get("uncertain"))),
                 json.dumps(seg.get("refs") or [], ensure_ascii=False))).lastrowid

    def update_segment_text(self, seg_id: int, text: str) -> bool:
        """Correction manuelle : le texte d'origine est conservé une fois."""
        text = text.strip()[:5000]
        with self._lock:
            return self.db.execute(
                "UPDATE segments SET original_text=COALESCE(original_text, text), text=?, words=NULL, "
                "uncertain=0 WHERE id=?", (text, seg_id)).rowcount == 1

    def refine_segment(self, seg_id: int, *, text: str, lang, words, uncertain: bool, refs) -> bool:
        """Remplace le texte du direct par celui de l'affinage, sauf si
        l'utilisateur a déjà corrigé l'intervention. Renvoie True si modifié."""
        with self._lock:
            return self.db.execute(
                "UPDATE segments SET text=?, lang=?, words=?, uncertain=?, refs=?, kind='speech', refined=1 "
                "WHERE id=? AND original_text IS NULL",
                (text, lang, json.dumps(words or [], ensure_ascii=False), int(bool(uncertain)),
                 json.dumps(refs or [], ensure_ascii=False), seg_id)).rowcount == 1

    def mark_uncertain(self, seg_id: int) -> bool:
        with self._lock:
            return self.db.execute(
                "UPDATE segments SET uncertain=1, refined=1 WHERE id=? AND original_text IS NULL AND uncertain=0",
                (seg_id,)).rowcount == 1

    def get_segment(self, seg_id: int):
        with self._lock:
            r = self.db.execute("SELECT * FROM segments WHERE id=?", (seg_id,)).fetchone()
        return self._seg(r) if r else None

    def set_segment_speaker(self, seg_id: int, speaker_id: int, conf: str = "manuelle") -> bool:
        with self._lock:
            return self.db.execute("UPDATE segments SET speaker_id=?, speaker_conf=? WHERE id=?",
                                   (speaker_id, conf, seg_id)).rowcount == 1

    @staticmethod
    def _seg(r: sqlite3.Row) -> dict:
        d = _row(r)
        d["words"] = json.loads(d["words"]) if d.get("words") else []
        d["refs"] = json.loads(d["refs"]) if d.get("refs") else []
        return d

    # ------------------------------------------------- empreintes vocales
    def add_voiceprint(self, name: str, embedding: bytes, seconds: float, consent: str,
                       is_me: bool = False) -> int:
        if not consent.strip():
            raise ValueError("consentement obligatoire")
        with self._lock:
            return self.db.execute(
                "INSERT INTO voiceprints(name, is_me, embedding, seconds, created_at, consent) "
                "VALUES (?,?,?,?,?,?)", (name.strip()[:80], int(is_me), embedding, seconds, time.time(),
                                         consent.strip()[:500])).lastrowid

    def list_voiceprints(self, with_embeddings: bool = False) -> list:
        cols = "*" if with_embeddings else "id, name, is_me, seconds, created_at, consent"
        with self._lock:
            return [_row(r) for r in self.db.execute(f"SELECT {cols} FROM voiceprints ORDER BY name")]

    def delete_voiceprint(self, vid: Optional[int] = None) -> int:
        """Supprime une empreinte, ou toutes si ``vid`` est None."""
        with self._lock:
            if vid is None:
                n = self.db.execute("DELETE FROM voiceprints").rowcount
            else:
                n = self.db.execute("DELETE FROM voiceprints WHERE id=?", (vid,)).rowcount
            self.db.execute("UPDATE speakers SET voiceprint_id=NULL WHERE voiceprint_id NOT IN "
                            "(SELECT id FROM voiceprints)")
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.db.execute("VACUUM")
            return n


def fts_query(q: str) -> str:
    """Requête utilisateur -> requête FTS5 sûre (chaque mot entre guillemets,
    préfixe accepté : « déploi » trouve « déploiement »)."""
    words = [w for w in "".join(c if c.isalnum() or c in "-_." else " " for c in q).split() if w]
    return " ".join(f'"{w}"*' for w in words[:12]) or '""'
