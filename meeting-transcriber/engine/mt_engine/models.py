"""Catalogue des modèles, téléchargement vérifié et chargement à la demande.

Chaque modèle est épinglé sur une révision précise (commit) du dépôt
Hugging Face ; chaque fichier de poids est vérifié par empreinte SHA-256.
Une fois téléchargés, les modèles s'exécutent hors ligne : aucune requête
réseau pendant l'utilisation.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("mt.models")

HF = "https://huggingface.co"


@dataclass(frozen=True)
class ModelFile:
    remote: str
    size: int
    sha256: Optional[str] = None

    @property
    def local_name(self) -> str:
        return self.remote.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class ModelSpec:
    key: str
    label: str
    repo: str
    revision: str
    files: tuple
    license: str
    local_dir: str

    @property
    def total_size(self) -> int:
        return sum(f.size for f in self.files)


CATALOG: dict = {}


def _add(spec: ModelSpec) -> None:
    CATALOG[spec.key] = spec


_add(ModelSpec(
    "asr:parakeet-v3", "Parakeet TDT 0.6B v3 (NVIDIA) — 25 langues européennes, rapide",
    "istupakov/parakeet-tdt-0.6b-v3-onnx", "8f23f0c03c8761650bdb5b40aaf3e40d2c15f1ce",
    (ModelFile("config.json", 97),
     ModelFile("vocab.txt", 93939),
     ModelFile("nemo128.onnx", 139764, "a9fde1486ebfcc08f328d75ad4610c67835fea58c73ba57e3209a6f6cf019e9f"),
     ModelFile("decoder_joint-model.int8.onnx", 18202004,
               "eea7483ee3d1a30375daedc8ed83e3960c91b098812127a0d99d1c8977667a70"),
     ModelFile("encoder-model.int8.onnx", 652183999,
               "6139d2fa7e1b086097b277c7149725edbab89cc7c7ae64b23c741be4055aff09")),
    "CC-BY-4.0 (NVIDIA ; conversion ONNX par istupakov)", "asr/parakeet-v3"))
_add(ModelSpec(
    "asr:small", "Whisper small multilingue (OpenAI) — amorce par glossaire",
    "Systran/faster-whisper-small", "536b0662742c02347bc0e980a01041f333bce120",
    (ModelFile("config.json", 2370),
     ModelFile("model.bin", 483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
     ModelFile("tokenizer.json", 2203239),
     ModelFile("vocabulary.txt", 459861)),
    "MIT (OpenAI Whisper ; conversion CTranslate2 par Systran)", "asr/whisper-small"))
_add(ModelSpec(
    "asr:large-v3-turbo", "Whisper large-v3-turbo (OpenAI) — le plus précis, lent sans GPU",
    "dropbox-dash/faster-whisper-large-v3-turbo", "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
    (ModelFile("config.json", 2263),
     ModelFile("model.bin", 1617884929, "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"),
     ModelFile("preprocessor_config.json", 340),
     ModelFile("tokenizer.json", 2710337),
     ModelFile("vocabulary.json", 1068114)),
    "MIT (OpenAI Whisper ; conversion CTranslate2)", "asr/whisper-large-v3-turbo"))
_add(ModelSpec(
    "spk:wespeaker", "Empreintes vocales WeSpeaker ResNet34-LM",
    "Wespeaker/wespeaker-voxceleb-resnet34-LM", "f0c48c298fd835726c27956a5d617bad7115627e",
    (ModelFile("voxceleb_resnet34_LM.onnx", 26530309,
               "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068"),),
    "CC-BY-4.0 (WeNet / WeSpeaker, entraîné sur VoxCeleb)", "speakers/wespeaker"))
_add(ModelSpec(
    "spk:segmentation", "Détection des changements de voix (pyannote segmentation-3.0)",
    "onnx-community/pyannote-segmentation-3.0", "733a93b6473d019a773298e08cefa686894b1854",
    (ModelFile("onnx/model.onnx", 5986908, "057ee564753071c0b09b5b611648b50ac188d50846bff5f01e9f7bbf1591ea25"),),
    "MIT (pyannote ; conversion ONNX onnx-community)", "speakers/segmentation"))

ASR_KEYS = {"parakeet-v3": "asr:parakeet-v3", "small": "asr:small", "large-v3-turbo": "asr:large-v3-turbo"}
SPEAKER_KEYS = ("spk:wespeaker", "spk:segmentation")

ProgressCb = Callable[[str, int, int], None]


class DownloadError(RuntimeError):
    pass


def model_dir(models_dir, spec: ModelSpec) -> Path:
    return Path(models_dir) / spec.local_dir


def is_installed(models_dir, spec: ModelSpec) -> bool:
    d = model_dir(models_dir, spec)
    return all((d / f.local_name).is_file() and (d / f.local_name).stat().st_size == f.size for f in spec.files)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _download(url: str, dest: Path, size: int, on_bytes) -> None:
    tmp = dest.with_name(dest.name + ".part")
    have = tmp.stat().st_size if tmp.exists() else 0
    if have > size:
        tmp.unlink()
        have = 0
    attempts = 0
    while have < size:
        attempts += 1
        req = urllib.request.Request(url, headers={"User-Agent": "meeting-transcriber-local/0.1"})
        if have:
            req.add_header("Range", f"bytes={have}-")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                if have and resp.status != 206:
                    have = 0
                with open(tmp, "ab" if have else "wb") as out:
                    while True:
                        block = resp.read(1 << 18)
                        if not block:
                            break
                        out.write(block)
                        have += len(block)
                        on_bytes(have)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            if attempts >= 5:
                raise DownloadError(f"Téléchargement impossible : {url} ({exc}). "
                                    "Vérifiez la connexion Internet puis relancez.") from exc
            time.sleep(2 ** attempts)
            have = tmp.stat().st_size if tmp.exists() else 0
    if have != size:
        tmp.unlink(missing_ok=True)
        raise DownloadError(f"Taille inattendue pour {dest.name} : {have} au lieu de {size}.")
    os.replace(tmp, dest)


def ensure_model(models_dir, key: str, progress: Optional[ProgressCb] = None) -> Path:
    spec = CATALOG[key]
    d = model_dir(models_dir, spec)
    if is_installed(models_dir, spec):
        return d
    d.mkdir(parents=True, exist_ok=True)
    done = 0
    for f in spec.files:
        dest = d / f.local_name
        if dest.is_file() and dest.stat().st_size == f.size:
            done += f.size
            continue
        url = f"{HF}/{spec.repo}/resolve/{spec.revision}/{f.remote}"
        log.info("Téléchargement de %s / %s (%.0f Mo)", spec.key, f.local_name, f.size / 1e6)
        base = done
        _download(url, dest, f.size, lambda n, base=base: progress and progress(key, base + n, spec.total_size))
        if f.sha256 and _sha256(dest) != f.sha256:
            dest.unlink(missing_ok=True)
            raise DownloadError(f"Empreinte SHA-256 incorrecte pour {f.local_name} : fichier supprimé.")
        done += f.size
    return d


class ModelManager:
    """Charge les modèles au premier besoin et les garde en mémoire."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._asr: dict = {}
        self._embedder = None
        self._changes = None

    def _asr_status(self, name):
        if not name:
            return None
        key = ASR_KEYS[name]
        return {"model": name, "installed": is_installed(self.cfg.models_dir, CATALOG[key]),
                "loaded": name in self._asr}

    def status(self) -> dict:
        return {
            "asr": self._asr_status(self.cfg.effective_asr_model),
            "refine": self._asr_status(self.cfg.effective_refine_model),
            "speakers": {"installed": all(is_installed(self.cfg.models_dir, CATALOG[k]) for k in SPEAKER_KEYS)},
        }

    def _load(self, name: str):
        with self._lock:
            if name not in self._asr:
                spec = CATALOG[ASR_KEYS[name]]
                if not is_installed(self.cfg.models_dir, spec):
                    raise RuntimeError(f"modèle « {name} » non installé (lancez l'installation des modèles)")
                path = model_dir(self.cfg.models_dir, spec)
                t0 = time.time()
                if name == "parakeet-v3":
                    from .asr_parakeet import ParakeetTranscriber
                    self._asr[name] = ParakeetTranscriber(str(path), threads=self.cfg.threads)
                else:
                    from .asr import Transcriber
                    self._asr[name] = Transcriber(str(path), threads=self.cfg.threads, device=self.cfg.device,
                                                  compute_type=self.cfg.compute_type,
                                                  beam_size=self.cfg.effective_beam)
                log.info("Modèle %s chargé en %.1f s", name, time.time() - t0)
            return self._asr[name]

    def transcriber(self):
        """Reconnaissance du direct (obligatoire)."""
        return self._load(self.cfg.effective_asr_model)

    def refiner(self):
        """Reconnaissance d'affinage, ou None (désactivée ou modèle absent)."""
        name = self.cfg.effective_refine_model
        if not name:
            return None
        try:
            return self._load(name)
        except RuntimeError as e:
            log.warning("Affinage indisponible : %s", e)
            return None

    def speaker_tracker(self, store):
        """Nouveau suivi des interlocuteurs pour une réunion (modèles partagés)."""
        if not all(is_installed(self.cfg.models_dir, CATALOG[k]) for k in SPEAKER_KEYS):
            log.warning("Modèles « voix » absents : pas de distinction entre les autres participants.")
            return None
        import numpy as np

        from .speakers import ChangeDetector, SpeakerEmbedder, SpeakerTracker
        with self._lock:
            if self._embedder is None:
                d = self.cfg.models_dir
                self._embedder = SpeakerEmbedder(str(model_dir(d, CATALOG["spk:wespeaker"]) / "voxceleb_resnet34_LM.onnx"),
                                                 threads=2)
                self._changes = ChangeDetector(str(model_dir(d, CATALOG["spk:segmentation"]) / "model.onnx"), threads=2)
        prints = [(v["id"], v["name"], np.frombuffer(v["embedding"], dtype=np.float32))
                  for v in store.list_voiceprints(with_embeddings=True) if not v["is_me"]]
        return SpeakerTracker(self._embedder, self._changes, threshold=self.cfg.speaker_threshold,
                              final_threshold=self.cfg.speaker_final_threshold, voiceprints=prints)

    def audio_writer_factory(self):
        from .audiofile import AudioWriter
        base = Path(self.cfg.data_dir) / "audio"
        return lambda meeting_id: AudioWriter(base / meeting_id)
