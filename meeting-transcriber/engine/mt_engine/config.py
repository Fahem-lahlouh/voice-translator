"""Configuration du moteur local."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 47900

# Identifiant de l'extension, dérivé de la clé publique inscrite dans
# extension/manifest.json ("key") : identique sur tous les PC.
DEFAULT_EXTENSION_ID = "dficnlaiiboejcbkbdannbneccbhnmnf"


def default_data_dir() -> Path:
    """Données des réunions : dossier de l'utilisateur, hors du dépôt."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "TranscripteurReunions"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "transcripteur-reunions"


# Profils matériels. La transcription se fait en deux passes :
#  * « live » : Parakeet, très rapide (≈ 0,3 s par intervention sur 4 cœurs),
#    affiche le texte presque immédiatement ;
#  * « refine » : Whisper guidé par le glossaire, plus lent mais bien meilleur
#    sur le vocabulaire technique ; il remplace le texte en arrière-plan, quand
#    le processeur est libre (et termine après la réunion si besoin).
PROFILES = {
    "leger": {"asr_model": "parakeet-v3", "refine_model": None, "beam_size": 2,
              "description": "PC modeste : une seule passe (Parakeet), vocabulaire technique moins bien reconnu."},
    "equilibre": {"asr_model": "parakeet-v3", "refine_model": "small", "beam_size": 5,
                  "description": "Défaut : direct Parakeet + affinage Whisper small avec glossaire (4 cœurs et plus)."},
    "qualite": {"asr_model": "parakeet-v3", "refine_model": "large-v3-turbo", "beam_size": 5,
                "description": "PC puissant (8 cœurs et plus, ou GPU) : affinage Whisper large-v3-turbo."},
}


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    profile: str = "equilibre"
    data_dir: str = ""
    models_dir: str = str(ENGINE_DIR / "models")

    allowed_extension_ids: list = field(default_factory=lambda: [DEFAULT_EXTENSION_ID])
    auth_token: str = ""  # facultatif : jeton partagé avec l'extension

    asr_model: str = ""  # modèle du direct ; vide = valeur du profil
    refine_model: str = ""  # modèle d'affinage ; vide = profil, « none » = pas d'affinage
    beam_size: int = 0
    device: str = "cpu"
    compute_type: str = "int8"
    cpu_threads: int = 0  # 0 = automatique

    diarization: bool = True  # nécessite les modèles « voix » (≈ 33 Mo)
    speaker_threshold: float = 0.40
    speaker_final_threshold: float = 0.45

    def __post_init__(self):
        if self.host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("Le moteur n'écoute que sur la boucle locale (127.0.0.1).")
        if self.profile not in PROFILES:
            raise ValueError(f"Profil inconnu : {self.profile}")
        if not self.data_dir:
            self.data_dir = str(default_data_dir())

    @property
    def effective_asr_model(self) -> str:
        return self.asr_model or PROFILES[self.profile]["asr_model"]

    @property
    def effective_refine_model(self):
        name = self.refine_model or PROFILES[self.profile]["refine_model"]
        if not name or name == "none" or name == self.effective_asr_model:
            return None
        return name

    @property
    def effective_beam(self) -> int:
        return self.beam_size or PROFILES[self.profile]["beam_size"]

    @property
    def threads(self) -> int:
        return self.cpu_threads or max(1, min(8, (os.cpu_count() or 4)))

    def allowed_origins(self) -> set:
        return {f"chrome-extension://{i}" for i in self.allowed_extension_ids}

    @classmethod
    def load(cls, path: str | os.PathLike | None, **overrides) -> "Config":
        data: dict = {}
        if path and Path(path).is_file():
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        known = set(cls.__dataclass_fields__)
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"Options inconnues dans {path} : {', '.join(sorted(unknown))}")
        data.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**data)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["auth_token"] = "***" if self.auth_token else ""
        return d
