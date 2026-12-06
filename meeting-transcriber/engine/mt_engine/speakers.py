"""Reconnaissance des interlocuteurs : empreintes vocales et regroupement.

Trois briques, toutes exécutées localement par onnxruntime (aucune dépendance
à PyTorch) :

* ``Fbank`` : coefficients « filterbank » 80 bandes, calculés exactement comme
  Kaldi (fenêtre de 25 ms, pas de 10 ms, préaccentuation 0,97, Hamming), car
  c'est l'entrée attendue par le modèle d'empreinte ;
* ``SpeakerEmbedder`` : WeSpeaker ResNet34-LM (VoxCeleb, CC-BY-4.0), qui
  transforme quelques secondes de voix en un vecteur de 256 nombres ; deux
  extraits d'une même voix donnent des vecteurs proches (cosinus élevé) ;
* ``ChangeDetector`` : pyannote segmentation-3.0 (MIT), qui repère *où*
  la voix change à l'intérieur d'un extrait (tours de parole rapides) ;
* ``OnlineClustering`` : attribution en direct de chaque extrait à un
  interlocuteur (« Interlocuteur 1, 2… »), avec un indice de confiance, puis
  ``refine`` : passe de fin de réunion (fusion des groupes en double,
  réattribution des extraits) pour corriger les erreurs du direct.

Aucune de ces briques ne connaît de prénom : les noms viennent de
l'utilisateur, ou d'empreintes mémorisées avec l'accord des personnes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

SR = 16000

# ---------------------------------------------------------------- fbank


class Fbank:
    """Filterbank 80 bandes compatible Kaldi / torchaudio.compliance.kaldi."""

    def __init__(self, num_mel_bins: int = 80, frame_len: int = 400, shift: int = 160,
                 n_fft: int = 512, low_freq: float = 20.0, high_freq: float = SR / 2):
        self.frame_len, self.shift, self.n_fft = frame_len, shift, n_fft
        i = np.arange(frame_len)
        self.window = (0.54 - 0.46 * np.cos(2 * np.pi * i / (frame_len - 1))).astype(np.float32)

        def mel(f):
            return 1127.0 * np.log(1.0 + np.asarray(f, dtype=np.float64) / 700.0)

        n_bins = n_fft // 2
        bin_width = SR / n_fft
        mlo, mhi = mel(low_freq), mel(high_freq)
        delta = (mhi - mlo) / (num_mel_bins + 1)
        fft_mel = mel(bin_width * np.arange(n_bins))
        banks = np.zeros((num_mel_bins, n_bins + 1), dtype=np.float32)  # +1 : Nyquist, poids nul
        for b in range(num_mel_bins):
            left, center, right = mlo + b * delta, mlo + (b + 1) * delta, mlo + (b + 2) * delta
            up = (fft_mel - left) / (center - left)
            down = (right - fft_mel) / (right - center)
            w = np.maximum(0.0, np.minimum(up, down))
            w[(fft_mel <= left) | (fft_mel >= right)] = 0.0
            banks[b, :n_bins] = w
        self.banks = banks.T  # (257, 80)

    def __call__(self, audio: np.ndarray) -> np.ndarray:
        """audio float32 [-1, 1] à 16 kHz -> (trames, 80), moyenne retirée."""
        x = audio.astype(np.float32) * 32768.0
        if x.size < self.frame_len:
            x = np.pad(x, (0, self.frame_len - x.size))
        n = 1 + (x.size - self.frame_len) // self.shift
        idx = np.arange(self.frame_len)[None, :] + self.shift * np.arange(n)[:, None]
        frames = x[idx]
        frames = frames - frames.mean(axis=1, keepdims=True)
        # Préaccentuation façon Kaldi (le premier échantillon est préaccentué
        # avec lui-même).
        prev = np.concatenate([frames[:, :1], frames[:, :-1]], axis=1)
        frames = frames - 0.97 * prev
        frames = frames * self.window
        spec = np.abs(np.fft.rfft(frames, n=self.n_fft, axis=1)) ** 2
        feats = np.log(np.maximum(spec.astype(np.float32) @ self.banks, np.finfo(np.float32).eps))
        return (feats - feats.mean(axis=0, keepdims=True)).astype(np.float32)


# ----------------------------------------------------------- empreintes


def _session(path: str, threads: int):
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.intra_op_num_threads = max(1, threads)
    so.inter_op_num_threads = 1
    so.log_severity_level = 3
    return ort.InferenceSession(path, sess_options=so, providers=["CPUExecutionProvider"])


def l2n(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.maximum(n, 1e-9)


class SpeakerEmbedder:
    """WeSpeaker ResNet34-LM : extrait -> vecteur unitaire de 256 dimensions."""

    MIN_S = 0.4  # en dessous, l'empreinte n'a pas de sens

    def __init__(self, model_path: str, threads: int = 2):
        self.sess = _session(model_path, threads)
        self.fbank = Fbank()

    def embed(self, audio: np.ndarray) -> Optional[np.ndarray]:
        if audio.size < self.MIN_S * SR:
            return None
        feats = self.fbank(audio)[None]
        emb = self.sess.run(None, {"feats": feats})[0][0]
        return l2n(emb.astype(np.float32))


# ------------------------------------------------ changements de locuteur

# Classes « powerset » de segmentation-3.0 : 3 locuteurs locaux, 2 simultanés.
_POWERSET = [(), (0,), (1,), (2,), (0, 1), (0, 2), (1, 2)]
SEG_WINDOW = 10 * SR


class ChangeDetector:
    """Découpe un extrait aux changements de voix (pyannote segmentation-3.0)."""

    def __init__(self, model_path: str, threads: int = 2):
        self.sess = _session(model_path, threads)

    def local_labels(self, audio: np.ndarray):
        """Renvoie (pas_en_s, étiquettes) : locuteur local dominant par trame
        (-1 = personne). Fenêtre de 10 s maximum (le modèle est entraîné
        ainsi) ; au-delà, fenêtres successives traitées indépendamment."""
        out = []
        step_s = None
        for s in range(0, max(1, audio.size), SEG_WINDOW):
            chunk = audio[s:s + SEG_WINDOW]
            pad = SEG_WINDOW - chunk.size
            x = np.pad(chunk, (0, pad))[None, None].astype(np.float32)
            logits = self.sess.run(None, {"input_values": x})[0][0]  # (589, 7)
            frames = logits.shape[0]
            step_s = 10.0 / frames
            keep = int(math.ceil(chunk.size / SR / step_s))
            cls = logits[:keep].argmax(axis=1)
            lab = np.array([(_POWERSET[c][0] if len(_POWERSET[c]) == 1 else
                             (-2 if len(_POWERSET[c]) == 2 else -1)) for c in cls])
            # Les étiquettes locales ne sont comparables qu'à l'intérieur d'une
            # fenêtre : on les décale pour ne pas les confondre entre fenêtres.
            lab = np.where(lab >= 0, lab + 3 * (s // SEG_WINDOW), lab)
            out.append(lab)
        return step_s or 10.0 / 589, np.concatenate(out) if out else np.zeros(0, int)

    def split(self, audio: np.ndarray, min_turn_s: float = 0.5):
        """Renvoie des intervalles (début, fin) en secondes, un par tour de parole.

        Les chevauchements (-2) et silences courts (-1) sont rattachés au tour
        voisin ; un tour plus court que ``min_turn_s`` est fusionné avec son
        voisin (on préfère rater un « oui » bref que créer un faux locuteur).
        """
        dur = audio.size / SR
        step, lab = self.local_labels(audio)
        turns = []  # [locuteur, début_trame, fin_trame]
        for i, l in enumerate(lab):
            if l < 0:
                continue
            if turns and turns[-1][0] == l:
                turns[-1][2] = i + 1
            else:
                turns.append([int(l), i, i + 1])
        if not turns:
            return [(0.0, dur)]
        # Fusion des tours trop courts.
        merged = True
        while merged and len(turns) > 1:
            merged = False
            for k, t in enumerate(turns):
                if (t[2] - t[1]) * step < min_turn_s:
                    if k == 0:
                        turns[1][1] = t[1]
                    elif k == len(turns) - 1 or (turns[k - 1][2] - turns[k - 1][1]) >= (turns[k + 1][2] - turns[k + 1][1]):
                        turns[k - 1][2] = t[2]
                    else:
                        turns[k + 1][1] = t[1]
                    del turns[k]
                    merged = True
                    break
            # Deux tours voisins du même locuteur : un seul.
            k = 0
            while k < len(turns) - 1:
                if turns[k][0] == turns[k + 1][0]:
                    turns[k][2] = turns[k + 1][2]
                    del turns[k + 1]
                    merged = True
                else:
                    k += 1
        # Frontières au milieu des trous ; premier et dernier tours étendus aux bords.
        bounds = [0.0]
        for a, b in zip(turns, turns[1:]):
            bounds.append(round((a[2] + b[1]) / 2 * step, 3))
        bounds.append(dur)
        return [(bounds[i], bounds[i + 1]) for i in range(len(turns))]


# --------------------------------------------------------- regroupement


@dataclass
class Cluster:
    cid: int
    sum: np.ndarray
    weight: float = 0.0
    n: int = 0

    @property
    def centroid(self) -> np.ndarray:
        return l2n(self.sum)


@dataclass
class Assignment:
    cid: Optional[int]  # None : extrait trop court, non attribué
    score: float  # cosinus avec le centre retenu
    margin: float  # écart avec le deuxième meilleur centre
    new: bool = False

    @property
    def confidence(self) -> str:
        """« sure », « probable » ou « incertaine » (affichée à l'utilisateur)."""
        if self.cid is None:
            return "incertaine"
        if self.new:
            return "probable"
        if self.score >= 0.62 and self.margin >= 0.12:
            return "sure"
        if self.score >= 0.45:
            return "probable"
        return "incertaine"


@dataclass
class OnlineClustering:
    """Attribution en direct. ``threshold`` : cosinus minimal pour rejoindre
    un interlocuteur existant ; en dessous, un nouvel interlocuteur est créé
    (si l'extrait dure au moins ``min_new_s``)."""

    threshold: float = 0.45
    min_new_s: float = 1.0
    clusters: list = field(default_factory=list)
    _next: int = 1

    def scores(self, emb: np.ndarray) -> list:
        return sorted(((float(c.centroid @ emb), c.cid) for c in self.clusters), reverse=True)

    def assign(self, emb: Optional[np.ndarray], dur_s: float, update: bool = True) -> Assignment:
        if emb is None:
            return Assignment(None, 0.0, 0.0)
        sc = self.scores(emb)
        best, bid = sc[0] if sc else (-1.0, None)
        second = sc[1][0] if len(sc) > 1 else -1.0
        if bid is not None and best >= self.threshold:
            a = Assignment(bid, best, best - second)
        elif dur_s >= self.min_new_s:
            c = Cluster(self._next, np.zeros_like(emb))
            self._next += 1
            self.clusters.append(c)
            a = Assignment(c.cid, 1.0, 1.0 - max(best, -1.0), new=True)
            bid = c.cid
        else:
            # Trop court pour fonder un nouvel interlocuteur : meilleur candidat,
            # marqué incertain.
            return Assignment(bid, max(best, 0.0), best - second)
        if update:
            c = next(c for c in self.clusters if c.cid == a.cid)
            w = min(dur_s, 10.0)
            c.sum = c.sum + emb * w
            c.weight += w
            c.n += 1
        return a


def refine(embs: np.ndarray, weights: np.ndarray, init: np.ndarray, merge_threshold: float,
           iters: int = 3, min_cluster_s: float = 3.0, renumber: bool = True) -> np.ndarray:
    """Passe de fin de réunion partant des groupes du direct.

    1. centres pondérés des groupes du direct ;
    2. fusion des centres trop proches (liaison par centroïde : la similarité
       de deux centres ne s'effondre pas avec le bruit des extraits courts,
       contrairement à la liaison moyenne entre extraits) ;
    3. groupes minuscules (< ``min_cluster_s`` s de parole) rattachés au plus
       proche s'il est assez ressemblant ;
    4. réattribution de chaque extrait au centre le plus proche, répétée.

    ``init`` : étiquette du direct pour chaque extrait (entiers > 0).
    Renvoie les étiquettes finales : avec ``renumber``, 1..k (1 = le plus
    présent) ; sinon l'étiquette du direct qui a survécu (jamais de nouveau
    groupe : la passe ne fait que fusionner et réattribuer).
    """
    n = len(embs)
    if n == 0:
        return np.zeros(0, int)
    w = np.minimum(weights.astype(np.float64), 10.0)
    labels = init.astype(int).copy()

    def centres(lab):
        out = {}
        for c in sorted(set(lab.tolist())):
            m = lab == c
            out[c] = (l2n((embs[m] * w[m, None]).sum(0)), float(weights[m].sum()))
        return out

    # 2. fusion des centres.
    while True:
        C = centres(labels)
        keys = list(C)
        if len(keys) < 2:
            break
        M = np.stack([C[k][0] for k in keys])
        S = M @ M.T
        np.fill_diagonal(S, -np.inf)
        i, j = np.unravel_index(np.argmax(S), S.shape)
        small = min(C[keys[i]][1], C[keys[j]][1]) < min_cluster_s
        if S[i, j] >= merge_threshold or (small and S[i, j] >= merge_threshold - 0.15):
            labels[labels == keys[j]] = keys[i]
            continue
        # 3. un groupe minuscule peut aussi être absorbé par son plus proche voisin.
        merged = False
        for a, k in enumerate(keys):
            if C[k][1] < min_cluster_s:
                b = int(np.argmax(S[a]))
                if S[a, b] >= merge_threshold - 0.15:
                    labels[labels == k] = keys[b]
                    merged = True
                    break
        if not merged:
            break
    # 4. réattribution.
    for _ in range(iters):
        C = centres(labels)
        keys = list(C)
        M = np.stack([C[k][0] for k in keys])
        new = np.array([keys[int(np.argmax(M @ e))] for e in embs])
        if np.array_equal(new, labels):
            break
        labels = new
    if not renumber:
        return labels
    order = sorted(set(labels.tolist()), key=lambda c: -weights[labels == c].sum())
    remap = {c: k + 1 for k, c in enumerate(order)}
    return np.array([remap[c] for c in labels])


# ------------------------------------------------- suivi pendant la réunion

PALETTE_SIZE = 12  # nombre de couleurs distinctes côté interface


class SpeakerTracker:
    """Attribue chaque intervention du canal « others » à un interlocuteur.

    * en direct : découpage aux changements de voix + ``OnlineClustering`` ;
    * à l'arrêt : ``refine`` sur toutes les empreintes, puis réétiquetage
      des interventions déjà enregistrées (les erreurs du direct sont
      corrigées, les noms donnés par l'utilisateur sont conservés) ;
    * voix mémorisées (avec consentement) : si une empreinte correspond
      nettement, l'interlocuteur reçoit son prénom, marqué « reconnu ».
    """

    KNOWN_SURE = 0.62  # cosinus pour nommer d'après une voix mémorisée
    KNOWN_MAYBE = 0.50  # en dessous : pas de nom proposé

    def __init__(self, embedder: SpeakerEmbedder, changes: Optional[ChangeDetector], *,
                 threshold: float = 0.40, final_threshold: float = 0.45, voiceprints=None):
        self.embedder = embedder
        self.changes = changes
        self.online = OnlineClustering(threshold=threshold)
        self.final_threshold = final_threshold
        self.pieces: list = []  # [t0, t1, emb | None, cid]
        self.cluster_speaker: dict = {}  # cid -> speakers.id
        # Empreintes mémorisées : [(id, nom, vecteur)]
        self.voiceprints = voiceprints or []

    def _speaker_for(self, session, cid: int) -> int:
        if cid not in self.cluster_speaker:
            sid = session.store.ensure_speaker(session.meeting_id, f"spk{cid}",
                                               color=1 + (cid - 1) % (PALETTE_SIZE - 1))
            self.cluster_speaker[cid] = sid
        return self.cluster_speaker[cid]

    def _maybe_name(self, session, cid: int) -> None:
        """Propose un nom si le centre du groupe ressemble à une voix mémorisée."""
        if not self.voiceprints:
            return
        c = next((c for c in self.online.clusters if c.cid == cid), None)
        if c is None or c.weight < 3.0:
            return
        cen = c.centroid
        best = max(((float(v @ cen), vid, name) for vid, name, v in self.voiceprints), default=None)
        if best and best[0] >= self.KNOWN_SURE:
            sid = self._speaker_for(session, cid)
            row = session.store.db.execute("SELECT name, voiceprint_id FROM speakers WHERE id=?", (sid,)).fetchone()
            if row and row["name"] is None:
                session.store.db.execute("UPDATE speakers SET name=?, voiceprint_id=? WHERE id=?",
                                         (best[2], best[1], sid))
                session.emit({"type": "speaker", "meeting_id": session.meeting_id, "speaker_id": sid,
                              "name": best[2], "recognized": True, "score": round(best[0], 3)})

    def attribute(self, session, seg) -> list:
        dur = len(seg.audio) / SR
        spans = self.changes.split(seg.audio) if self.changes is not None and dur >= 1.5 else [(0.0, dur)]
        out = []
        for a, b in spans:
            x = seg.audio[int(a * SR):int(b * SR)]
            emb = self.embedder.embed(x)
            asg = self.online.assign(emb, b - a)
            if asg.cid is None:
                # Aucun interlocuteur encore connu et extrait trop court.
                sid = session.store.ensure_speaker(session.meeting_id, "unknown", name=None, color=PALETTE_SIZE - 1)
                out.append((a, b, sid, "incertaine"))
                self.pieces.append([seg.t0 + a, seg.t0 + b, emb, None])
                continue
            sid = self._speaker_for(session, asg.cid)
            self.pieces.append([seg.t0 + a, seg.t0 + b, emb, asg.cid])
            out.append((a, b, sid, asg.confidence))
            self._maybe_name(session, asg.cid)
        return out

    def finalize(self, session) -> dict:
        """Regroupement global ; renvoie le nombre d'interventions corrigées."""
        ok = [p for p in self.pieces if p[2] is not None and p[3] is not None]
        if len(ok) < 2:
            return {"changed": 0}
        E = np.stack([p[2] for p in ok])
        W = np.array([p[1] - p[0] for p in ok])
        labels = refine(E, W, np.array([p[3] for p in ok]), self.final_threshold, renumber=False)
        # Chaque extrait rejoint l'interlocuteur du direct qui a « survécu »
        # (et garde donc son nom éventuel).
        final_to_sid = {int(c): self._speaker_for(session, int(c)) for c in set(labels.tolist())}
        changed = 0
        db = session.store.db
        with session.store._lock:
            for p, l in zip(ok, labels):
                sid = final_to_sid[l]
                cur = db.execute(
                    "UPDATE segments SET speaker_id=?, speaker_conf=CASE WHEN speaker_id=? THEN speaker_conf "
                    "ELSE 'corrigee' END WHERE meeting_id=? AND channel='others' AND t0>=? AND t1<=? "
                    "AND speaker_id IS NOT ? AND kind='speech'",
                    (sid, sid, session.meeting_id, p[0] - 0.01, p[1] + 0.01, sid))
                changed += cur.rowcount
            # Interlocuteurs devenus vides.
            db.execute("DELETE FROM speakers WHERE meeting_id=? AND is_me=0 AND id NOT IN "
                       "(SELECT DISTINCT speaker_id FROM segments WHERE meeting_id=? AND speaker_id IS NOT NULL)",
                       (session.meeting_id, session.meeting_id))
            # Numérotation sans trou (« Interlocuteur 1, 2, 3… » dans l'ordre
            # d'apparition) ; les couleurs et les noms donnés sont conservés.
            rows = db.execute(
                "SELECT sp.id FROM speakers sp JOIN segments s ON s.speaker_id=sp.id "
                "WHERE sp.meeting_id=? AND sp.is_me=0 AND sp.label LIKE 'spk%' "
                "GROUP BY sp.id ORDER BY MIN(s.t0)", (session.meeting_id,)).fetchall()
            for r in rows:
                db.execute("UPDATE speakers SET label='tmp' || id WHERE id=?", (r[0],))
            for k, r in enumerate(rows, 1):
                db.execute("UPDATE speakers SET label=? WHERE id=?", (f"spk{k}", r[0]))
        session.emit({"type": "relabeled", "meeting_id": session.meeting_id, "changed": changed})
        return {"changed": changed}
