"""Entrées / sorties audio : lecture, vérification, conversion, export.

Représentation interne : tableau NumPy ``float32`` de forme
``(nb_echantillons, nb_canaux)``, valeurs nominales dans [-1, 1].

- Lecture : SoundFile (WAV, FLAC, OGG, AIFF, MP3 avec libsndfile >= 1.1),
  repli automatique sur FFmpeg pour les autres formats (M4A, AAC, WMA, vidéo...).
- Rééchantillonnage : filtre polyphasé ``scipy.signal.resample_poly`` (qualité
  élevée, sans repliement), pour ramener chaque source à la fréquence du projet.
- Export : WAV via SoundFile (16 / 24 bits entiers ou 32 bits flottants),
  MP3 via FFmpeg/libmp3lame.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from dataclasses import dataclass, asdict
from math import gcd
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from .errors import AudioFormatError, FFmpegError
from .ffmpeg_tools import run_ffmpeg

log = logging.getLogger(__name__)

#: Extensions proposées dans les boîtes de dialogue d'import.
SUPPORTED_EXTENSIONS = (
    ".wav", ".flac", ".ogg", ".aiff", ".aif", ".mp3", ".m4a", ".aac", ".wma", ".opus",
)

#: Nombre d'échantillons résumés par un point de « peaks » (forme d'onde).
PEAK_BLOCK = 256


@dataclass(frozen=True)
class AudioInfo:
    """Métadonnées d'un fichier audio (vérification à l'import)."""

    path: str
    sample_rate: int
    channels: int
    frames: int
    duration: float
    format: str
    subtype: str

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- lecture

def probe(path: str | os.PathLike) -> AudioInfo:
    """Vérifie un fichier et retourne son format, sa durée, sa fréquence et ses canaux."""
    p = Path(path)
    if not p.is_file():
        raise AudioFormatError(f"Fichier introuvable : {p}")
    if p.stat().st_size == 0:
        raise AudioFormatError(f"Le fichier est vide : {p.name}")
    try:
        i = sf.info(str(p))
        info = AudioInfo(str(p), int(i.samplerate), int(i.channels), int(i.frames),
                         float(i.frames) / i.samplerate, i.format, i.subtype)
    except Exception:
        data, sr = _decode_with_ffmpeg(p)
        info = AudioInfo(str(p), sr, data.shape[1], data.shape[0], data.shape[0] / sr,
                         p.suffix.lstrip(".").upper(), "ffmpeg")
    if info.frames <= 0:
        raise AudioFormatError(f"Le fichier ne contient aucun échantillon : {p.name}")
    return info


def _decode_with_ffmpeg(path: Path) -> tuple[np.ndarray, int]:
    """Décode n'importe quel format lisible par FFmpeg vers un WAV flottant temporaire."""
    fd, tmp = tempfile.mkstemp(suffix=".wav", prefix="avmix_dec_")
    os.close(fd)
    try:
        run_ffmpeg(["-y", "-i", str(path), "-vn", "-acodec", "pcm_f32le", tmp])
        data, sr = sf.read(tmp, dtype="float32", always_2d=True)
        return data, int(sr)
    except FFmpegError as exc:
        raise AudioFormatError(
            f"Format non pris en charge ou fichier corrompu : {path.name}", exc.details
        ) from exc
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def read_audio(path: str | os.PathLike) -> tuple[np.ndarray, int]:
    """Lit un fichier audio sans conversion. Retourne ``(data[n, ch] float32, sr)``."""
    p = Path(path)
    if not p.is_file():
        raise AudioFormatError(f"Fichier introuvable : {p}")
    try:
        data, sr = sf.read(str(p), dtype="float32", always_2d=True)
    except Exception:
        log.info("SoundFile ne lit pas %s, décodage FFmpeg", p.name)
        data, sr = _decode_with_ffmpeg(p)
    if data.size == 0:
        raise AudioFormatError(f"Le fichier ne contient aucun échantillon : {p.name}")
    if not np.all(np.isfinite(data)):
        data = np.nan_to_num(data, nan=0.0, posinf=1.0, neginf=-1.0)
    return np.ascontiguousarray(data, dtype=np.float32), int(sr)


def resample(data: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    """Rééchantillonne ``data[n, ch]`` de ``sr_in`` vers ``sr_out`` (filtre polyphasé)."""
    if sr_in == sr_out:
        return data
    g = gcd(int(sr_in), int(sr_out))
    up, down = sr_out // g, sr_in // g
    out = resample_poly(data, up, down, axis=0).astype(np.float32)
    # longueur exacte attendue (évite une dérive d'un échantillon)
    expected = int(round(data.shape[0] * sr_out / sr_in))
    if out.shape[0] > expected:
        out = out[:expected]
    elif out.shape[0] < expected:
        out = np.pad(out, ((0, expected - out.shape[0]), (0, 0)))
    return out


def convert_channels(data: np.ndarray, channels: int) -> np.ndarray:
    """Convertit le nombre de canaux (mono <-> stéréo, réduction des multicanaux)."""
    n_in = data.shape[1]
    if n_in == channels:
        return data
    if channels == 1:
        return data.mean(axis=1, keepdims=True).astype(np.float32)
    if channels == 2:
        if n_in == 1:
            return np.repeat(data, 2, axis=1)
        # multicanal -> stéréo : G/D conservés, canaux restants répartis à -3 dB
        out = data[:, :2].copy()
        if n_in > 2:
            extra = data[:, 2:].sum(axis=1, keepdims=True) * 0.7071
            out += extra
        return out.astype(np.float32)
    raise AudioFormatError(f"Nombre de canaux de sortie non pris en charge : {channels}")


def load_audio(path: str | os.PathLike, sample_rate: int, channels: int) -> np.ndarray:
    """Lit un fichier et le convertit au format du projet (fréquence + canaux)."""
    data, sr = read_audio(path)
    data = convert_channels(data, channels)
    return resample(data, sr, sample_rate)


def compute_peaks(data: np.ndarray, block: int = PEAK_BLOCK) -> tuple[np.ndarray, np.ndarray]:
    """Résumé min/max par blocs (pour dessiner rapidement la forme d'onde)."""
    mono = data.mean(axis=1) if data.ndim == 2 else data
    n = mono.shape[0]
    nb = max(1, -(-n // block))
    padded = np.zeros(nb * block, dtype=np.float32)
    padded[:n] = mono
    blocks = padded.reshape(nb, block)
    return blocks.min(axis=1), blocks.max(axis=1)


# --------------------------------------------------------------------------- cache

@dataclass
class SourceAudio:
    """Fichier source chargé et converti au format du projet."""

    path: str
    info: AudioInfo
    data: np.ndarray            # (n, ch) float32, au format du projet
    peaks_min: np.ndarray
    peaks_max: np.ndarray

    @property
    def frames(self) -> int:
        return self.data.shape[0]


class AudioLibrary:
    """Cache (thread-safe) des sources audio déjà chargées.

    Un même fichier utilisé par plusieurs clips n'est lu et converti qu'une fois.
    Les fichiers originaux ne sont jamais modifiés.
    """

    def __init__(self, sample_rate: int, channels: int):
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self._items: dict[str, SourceAudio] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _key(path: str | os.PathLike) -> str:
        return os.path.normcase(os.path.abspath(str(path)))

    def get(self, path: str | os.PathLike) -> SourceAudio:
        key = self._key(path)
        with self._lock:
            item = self._items.get(key)
            if item is not None:
                return item
        info = probe(path)
        data = load_audio(path, self.sample_rate, self.channels)
        pmin, pmax = compute_peaks(data)
        item = SourceAudio(str(path), info, data, pmin, pmax)
        with self._lock:
            self._items[key] = item
        log.info("Source chargée : %s (%.2f s, %d Hz, %d canal/canaux)",
                 Path(path).name, info.duration, info.sample_rate, info.channels)
        return item

    def frames(self, path: str | os.PathLike) -> int:
        return self.get(path).frames

    def duration(self, path: str | os.PathLike) -> float:
        return self.get(path).frames / self.sample_rate

    def ensure_format(self, sample_rate: int, channels: int) -> None:
        """Vide le cache si le format du projet a changé."""
        with self._lock:
            if sample_rate != self.sample_rate or channels != self.channels:
                self.sample_rate, self.channels = int(sample_rate), int(channels)
                self._items.clear()

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


# --------------------------------------------------------------------------- export

WAV_SUBTYPES = {"pcm16": "PCM_16", "pcm24": "PCM_24", "float32": "FLOAT"}


def write_wav(path: str | os.PathLike, data: np.ndarray, sample_rate: int, bit_depth: str = "pcm24") -> None:
    subtype = WAV_SUBTYPES.get(bit_depth)
    if subtype is None:
        raise AudioFormatError(f"Profondeur WAV inconnue : {bit_depth} (pcm16, pcm24, float32)")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(data, -1.0, 1.0) if subtype != "FLOAT" else data
    sf.write(str(path), clipped, int(sample_rate), subtype=subtype)


def write_mp3(path: str | os.PathLike, data: np.ndarray, sample_rate: int, bitrate_kbps: int = 192,
              cancel: "threading.Event | None" = None) -> None:
    """Encode en MP3 via FFmpeg (passage par un WAV temporaire flottant, sans perte).

    Si l'encodage échoue ou est annulé (``cancel``), aucun MP3 partiel n'est laissé.
    """
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".wav", prefix="avmix_enc_")
    os.close(fd)
    ok = False
    try:
        sf.write(tmp, data, int(sample_rate), subtype="FLOAT")
        run_ffmpeg(["-y", "-i", tmp, "-codec:a", "libmp3lame", "-b:a", f"{int(bitrate_kbps)}k",
                    "-id3v2_version", "3", str(out)], cancel=cancel)
        ok = True
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
        if not ok:
            try:
                out.unlink()
            except OSError:
                pass
