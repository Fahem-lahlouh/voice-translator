"""Conservation facultative de l'audio (désactivée par défaut).

Chaque canal est enregistré dans son propre fichier Ogg/Opus à 24 kbit/s
(≈ 11 Mo par heure et par canal), dans le dossier de données de
l'utilisateur. Ces fichiers sont supprimés avec la réunion.
"""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

SR = 16000


class AudioWriter:
    def __init__(self, directory: Path):
        import av

        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._out = {}
        for ch in ("me", "others"):
            c = av.open(str(self.directory / f"{ch}.ogg"), "w", format="ogg")
            s = c.add_stream("libopus", rate=SR, layout="mono")
            s.bit_rate = 24000
            self._out[ch] = (c, s)
        self._pts = {ch: 0 for ch in self._out}
        self.closed = False

    def write(self, channel: str, pcm: np.ndarray) -> None:
        import av

        with self._lock:
            if self.closed:
                return
            c, s = self._out[channel]
            data = (np.clip(pcm, -1, 1) * 32767).astype(np.int16).reshape(1, -1)
            frame = av.AudioFrame.from_ndarray(data, format="s16", layout="mono")
            frame.sample_rate = SR
            frame.pts = self._pts[channel]
            self._pts[channel] += data.shape[1]
            for pkt in s.encode(frame):
                c.mux(pkt)

    def close(self) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            for c, s in self._out.values():
                for pkt in s.encode(None):
                    c.mux(pkt)
                c.close()
