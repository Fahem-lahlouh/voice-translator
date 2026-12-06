"""Tests unitaires du moteur (sans modèle de reconnaissance).

    cd engine && .venv/bin/python -m unittest discover -s tests -t .
"""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

import numpy as np

from mt_engine.asr import AsrResult, Word, judge
from mt_engine.asr_parakeet import guess_lang
from mt_engine.config import Config
from mt_engine.session import Clock, MeetingSession, SessionSettings, echo_score
from mt_engine.speakers import Fbank, OnlineClustering, l2n, refine
from mt_engine.store import Store, fts_query
from mt_engine.textproc import Glossary, find_refs

SR = 16000


class TestGlossary(unittest.TestCase):
    def test_aliases_case_and_tickets(self):
        g = Glossary.parse("Kubernetes | cube air nettes\n# commentaire\nABC\nServiceNow\n")
        self.assertEqual(g.ticket_keys, ["ABC"])
        self.assertEqual(g.apply("on déploie sur cube air nettes"), "on déploie sur Kubernetes")
        self.assertEqual(g.apply("le ticket abc 4512 et ABC-4513 et Abc tiret 12"),
                         "le ticket ABC-4512 et ABC-4513 et ABC-12")
        self.assertEqual(g.apply("ouvrir servicenow"), "ouvrir ServiceNow")
        self.assertIn("Kubernetes", g.prompt("fr"))

    def test_no_partial_word_replacement(self):
        g = Glossary.parse("API\n")
        self.assertEqual(g.apply("les capacités rapides"), "les capacités rapides")

    def test_find_refs(self):
        refs = find_refs("Le ticket ABC-4512, l'incident INC0012345 et la version 2.4.1, et le ticket 7781.")
        values = {r["value"] for r in refs}
        self.assertTrue({"ABC-4512", "INC0012345", "2.4.1", "7781"} <= values, values)


class TestJudge(unittest.TestCase):
    def res(self, text, lp=-0.2, nsp=0.0, words=None):
        return AsrResult(text=text, lang="fr", lang_prob=1.0, words=words or [], avg_logprob=lp, no_speech_prob=nsp)

    def test_known_hallucination_rejected(self):
        r = self.res("Sous-titres réalisés par la communauté d'Amara.org")
        judge(r, 3.0)
        self.assertEqual(r.rejected, "phrase parasite connue")

    def test_repetition_rejected(self):
        r = self.res("on va on va " * 20)
        judge(r, 10.0)
        self.assertIsNotNone(r.rejected)

    def test_weak_phrase_needs_clear_speech(self):
        r = self.res("Merci.", lp=-1.2, nsp=0.5)
        judge(r, 1.0)
        self.assertIsNotNone(r.rejected)
        r = self.res("Merci.", lp=-0.1, nsp=0.01)
        judge(r, 1.0)
        self.assertIsNone(r.rejected)

    def test_doubtful_words_mark_uncertain(self):
        ws = [Word("a", 0, 1, 0.2), Word("b", 1, 2, 0.3), Word("c", 2, 3, 0.9)]
        r = self.res("a b c", words=ws)
        judge(r, 3.0)
        self.assertTrue(r.uncertain)

    def test_lang_guess(self):
        self.assertEqual(guess_lang("Est-ce que le ticket a été livré ?", ("fr", "en"), None)[0], "fr")
        self.assertEqual(guess_lang("Can you check the dashboard for the service?", ("fr", "en"), None)[0], "en")
        self.assertEqual(guess_lang("OK.", ("fr", "en"), "en")[0], "en")


class TestEcho(unittest.TestCase):
    def test_echo_detected_and_own_voice_not(self):
        rng = np.random.default_rng(0)
        # « Parole » : bruit modulé par une enveloppe syllabique irrégulière.
        n = 4 * SR
        env = np.repeat(rng.uniform(0, 1, n // 1600) ** 2, 1600)
        meeting = (rng.standard_normal(n) * env * 0.2).astype(np.float32)
        lead = int(0.6 * SR)
        ref = np.concatenate([np.zeros(lead, np.float32), meeting])
        # Écho : réunion retardée de 120 ms, filtrée, atténuée, plus bruit de la pièce.
        delay = int(0.12 * SR)
        echo = np.concatenate([np.zeros(delay, np.float32), meeting[:-delay]]) * 0.3
        echo = np.convolve(echo, np.ones(8) / 8, mode="same") + rng.standard_normal(n).astype(np.float32) * 0.002
        self.assertGreater(echo_score(echo.astype(np.float32), ref), 0.55)
        # Ma voix pendant que la réunion parle aussi : enveloppe indépendante.
        env2 = np.repeat(rng.uniform(0, 1, n // 1600) ** 2, 1600)
        mine = (rng.standard_normal(n) * env2 * 0.2).astype(np.float32)
        self.assertLess(echo_score(mine, ref), 0.55)


class TestClock(unittest.TestCase):
    def test_wall_mapping_with_pause(self):
        c = Clock()
        c.mark(0, 1000.0)
        c.mark(10 * SR, 2000.0)  # reprise après une pause
        self.assertAlmostEqual(c.wall(5.0), 1005.0)
        self.assertAlmostEqual(c.wall(12.0), 2002.0)


class TestSpeakers(unittest.TestCase):
    def test_fbank_shape_and_sine_peak(self):
        fb = Fbank()
        t = np.arange(SR) / SR
        x = (0.5 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
        f = fb(x)
        self.assertEqual(f.shape, (98, 80))  # 1 + (16000 - 400) // 160
        # Énergie concentrée autour de la bande de 1 kHz (avant retrait de la moyenne).
        raw = fb.banks.T @ (np.abs(np.fft.rfft(x[:400] * fb.window, 512)) ** 2)
        self.assertTrue(20 <= int(np.argmax(raw)) <= 30)

    def test_clustering_separates_two_voices(self):
        rng = np.random.default_rng(1)
        a, b = l2n(rng.standard_normal(256)), l2n(rng.standard_normal(256))
        oc = OnlineClustering(threshold=0.45)
        labels = []
        for i in range(20):
            base = a if i % 3 else b
            e = l2n(base + rng.standard_normal(256) * 0.04)
            labels.append(oc.assign(e, 3.0).cid)
        self.assertEqual(len(oc.clusters), 2)
        self.assertEqual(len({labels[i] for i in range(20) if i % 3}), 1)
        # Extrait court face à une voix inconnue : pas de nouvel interlocuteur.
        asg = oc.assign(l2n(rng.standard_normal(256)), 0.6)
        self.assertEqual(len(oc.clusters), 2)
        self.assertEqual(asg.confidence, "incertaine")

    def test_refine(self):
        rng = np.random.default_rng(2)
        cents = [l2n(rng.standard_normal(256)) for _ in range(3)]
        E = np.stack([l2n(cents[i % 3] + rng.standard_normal(256) * 0.05) for i in range(30)])
        # Direct imparfait : la voix 0 a été coupée en deux groupes (1 et 4),
        # et deux extraits de la voix 2 ont été rangés chez la voix 1.
        init = np.array([(1 if i < 15 else 4) if i % 3 == 0 else (2 if i % 3 == 1 else 3) for i in range(30)])
        init[[2, 5]] = 2
        lab = refine(E, np.full(30, 2.0), init, 0.45, renumber=False)
        self.assertEqual(len(set(lab.tolist())), 3)
        for k in range(3):
            self.assertEqual(len(set(lab[k::3].tolist())), 1)
        self.assertEqual(set(lab[2::3].tolist()), {3})  # extraits mal rangés corrigés
        self.assertEqual(sorted(set(refine(E, np.full(30, 2.0), init, 0.45).tolist())), [1, 2, 3])


class TestStore(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.s = Store(Path(self.dir) / "t.sqlite3")

    def tearDown(self):
        self.s.close()

    def test_meeting_lifecycle_search_and_delete(self):
        mid = self.s.create_meeting("Point projet", "meet")
        me = self.s.ensure_speaker(mid, "me", is_me=True, name="Said")
        sp = self.s.ensure_speaker(mid, "spk1", color=1)
        self.s.add_segment(mid, {"channel": "me", "speaker_id": me, "t0": 0, "t1": 2, "wall": 100,
                                 "text": "Le déploiement est terminé.", "lang": "fr"})
        seg2 = self.s.add_segment(mid, {"channel": "others", "speaker_id": sp, "t0": 3, "t1": 5, "wall": 103,
                                        "text": "Il faut corriger le ticket ABC-12.", "lang": "fr"})
        self.assertTrue(self.s.rename_speaker(sp, "Tanguy"))
        self.assertEqual(len(self.s.list_meetings(query="deploiement")), 1)  # accents ignorés, préfixe
        self.assertEqual(len(self.s.list_meetings(speaker="Tanguy")), 1)
        self.assertEqual(len(self.s.list_meetings(query="inexistant")), 0)
        self.assertTrue(self.s.update_segment_text(seg2, "Il faut corriger le ticket ABC-13."))
        m = self.s.get_meeting(mid)
        self.assertEqual(m["segments"][1]["original_text"], "Il faut corriger le ticket ABC-12.")
        self.assertEqual(len(self.s.search_segments(mid, "ABC-13")), 1)
        self.assertEqual(len(self.s.search_segments(mid, "ABC-12")), 0)
        self.assertTrue(self.s.rename_meeting(mid, "Revue de sprint"))
        self.assertTrue(self.s.delete_meeting(mid))
        self.assertIsNone(self.s.get_meeting(mid))
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM segments").fetchone()[0], 0)
        self.assertEqual(len(self.s.list_meetings(query="corriger")), 0)
        # Le texte effacé ne subsiste pas dans le fichier (secure_delete + VACUUM).
        raw = (Path(self.dir) / "t.sqlite3").read_bytes()
        self.assertNotIn("corriger le ticket".encode(), raw)

    def test_voiceprint_requires_consent(self):
        with self.assertRaises(ValueError):
            self.s.add_voiceprint("Reda", b"\0" * 1024, 10.0, consent="  ")
        vid = self.s.add_voiceprint("Reda", np.ones(256, np.float32).tobytes(), 10.0, consent="accord oral le 06/12")
        self.assertEqual(len(self.s.list_voiceprints()), 1)
        self.assertEqual(self.s.delete_voiceprint(vid), 1)
        self.assertEqual(self.s.list_voiceprints(), [])

    def test_fts_query_is_safe(self):
        self.assertEqual(fts_query('a" OR 1=1 --'), '"a"* "OR"* "1"* "1"* "--"*')


class FakeAsr:
    """Transcripteur factice : renvoie la durée de l'extrait (pour tester la chaîne)."""

    def __init__(self, prefix="parole"):
        self.calls = 0
        self.prefix = prefix

    def transcribe(self, audio, prompt="", prev_lang=None, hotwords=None):
        self.calls += 1
        r = AsrResult(text=f"{self.prefix} de {audio.size / SR:.1f} secondes", lang="fr", lang_prob=1.0,
                      words=[], avg_logprob=-0.1)
        judge(r, audio.size / SR)
        return r


def speechlike(seconds, seed):
    """Signal que Silero considère comme de la parole : voyelles synthétiques."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    f0 = 120 + 30 * np.sin(2 * np.pi * 0.7 * t)
    phase = 2 * np.pi * np.cumsum(f0) / SR
    x = sum(np.sin(k * phase) / k for k in range(1, 25))
    syll = (np.sin(2 * np.pi * 4 * t) > -0.3).astype(np.float32)
    return (0.15 * x * syll + rng.standard_normal(t.size) * 0.002).astype(np.float32)


class TestSession(unittest.TestCase):
    def test_two_channels_pause_and_stop(self):
        d = tempfile.mkdtemp()
        store = Store(Path(d) / "s.sqlite3")
        events = []
        s = MeetingSession(store=store, transcriber=FakeAsr(), settings=SessionSettings(me_name="Said",
                           diarization=False), title="T", platform="test", wall_start=1000.0, emit=events.append)
        def z(sec):
            return np.zeros(int(sec * SR), np.float32)
        # Moi de 1 à 4 s ; les autres de 5 à 8 s ; 2 s de silence final.
        me = np.concatenate([z(1), speechlike(3, 1), z(6)])
        others = np.concatenate([z(5), speechlike(3, 2), z(2)])
        for k in range(0, me.size, 1600):
            s.feed("me", me[k:k + 1600])
            s.feed("others", others[k:k + 1600])
        s.pause()
        s.feed("me", speechlike(2, 3))  # ignoré : en pause
        s.resume(5000.0)
        summary = s.stop()
        m = store.get_meeting(s.meeting_id)
        chans = [seg["channel"] for seg in m["segments"]]
        self.assertIn("me", chans)
        self.assertIn("others", chans)
        me_seg = next(x for x in m["segments"] if x["channel"] == "me")
        self.assertAlmostEqual(me_seg["wall"], 1000.0 + me_seg["t0"], places=1)
        self.assertEqual(m["status"], "ended")
        self.assertEqual(summary["segments"], len(m["segments"]))
        self.assertTrue(any(e["type"] == "state" and e["state"] == "paused" for e in events))
        store.close()


    def test_refinement_replaces_text_but_not_manual_corrections(self):
        d = tempfile.mkdtemp()
        store = Store(Path(d) / "s.sqlite3")
        events = []
        gate = threading.Event()
        refiner = FakeAsr("affiné")
        plain = refiner.transcribe
        refiner.transcribe = lambda *a, **k: (gate.wait(10), plain(*a, **k))[1]
        s = MeetingSession(store=store, transcriber=FakeAsr("direct"), settings=SessionSettings(diarization=False),
                           title="T", platform="test", wall_start=1000.0, emit=events.append,
                           refiner=refiner)
        z = np.zeros(SR, np.float32)
        audio = np.concatenate([z, speechlike(2, 1), z, z, speechlike(2, 2), z, z])
        for k in range(0, audio.size, 1600):
            s.feed("others", audio[k:k + 1600])
        # Correction manuelle de la première intervention avant l'affinage.
        first = None
        for _ in range(200):
            first = next((e["segment"] for e in events if e["type"] == "segment"), None)
            if first:
                break
            time.sleep(0.01)
        store.update_segment_text(first["id"], "corrigé à la main")
        gate.set()
        s.stop()
        self.assertTrue(s.wait_refined(10))
        segs = store.get_meeting(s.meeting_id)["segments"]
        self.assertEqual(len(segs), 2)
        texts = {x["id"]: x["text"] for x in segs}
        self.assertEqual(texts[first["id"]], "corrigé à la main")
        other = next(x for x in segs if x["id"] != first["id"])
        self.assertTrue(other["text"].startswith("affiné"))
        self.assertEqual(other["refined"], 1)
        self.assertTrue(any(e["type"] == "segment_update" for e in events))
        self.assertTrue(any(e["type"] == "refined" for e in events))
        self.assertEqual(s.summary()["affinage"]["changed"], 1)
        # La recherche plein texte suit le texte affiné.
        self.assertEqual(len(store.list_meetings(query="affiné")), 1)
        store.close()


class TestConfig(unittest.TestCase):
    def test_refuses_non_loopback(self):
        with self.assertRaises(ValueError):
            Config(host="0.0.0.0")


if __name__ == "__main__":
    unittest.main()
