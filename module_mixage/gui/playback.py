"""Pré-écoute du mixage.

Le projet est d'abord rendu hors ligne (même moteur que l'export, donc ce que
l'on entend est exactement ce qui sera exporté), puis le tampon est joué :

- moteur principal : ``QAudioSink`` (Qt Multimedia, inclus dans PySide6) ;
- repli : ``sounddevice`` (PortAudio) s'il est installé.

Le son est **poussé** vers la carte son par petits morceaux (mode « push » de
``QAudioSink``), au rythme où elle les réclame : aucun ``QBuffer`` partagé avec
le fil de lecture de Qt, qui pouvait être fermé pendant qu'il le lisait encore
(« QIODevice::read (QBuffer): device not open » avec le moteur FFmpeg de Qt 6).

Le format de lecture est **négocié avec la carte son** (:func:`choose_format`) :
beaucoup de sorties Windows n'acceptent que leur propre format (par exemple
44,1 kHz en flottant). Le tampon est alors converti (:func:`to_device_pcm`)
pour la pré-écoute seulement ; le projet et l'export ne changent pas.
"""

from __future__ import annotations

import logging
import time

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal

log = logging.getLogger(__name__)

try:
    from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QMediaDevices
    HAVE_QTMM = True
except Exception:  # pragma: no cover - dépend de l'installation
    HAVE_QTMM = False

try:  # pragma: no cover
    import sounddevice as _sd
except Exception:  # pragma: no cover
    _sd = None


# ---------------------------------------------------------------------- format de sortie

def _sample_formats():
    """Formats d'échantillon gérés, du plus souhaitable au moins souhaitable."""
    sf = QAudioFormat.SampleFormat
    return (sf.Int16, sf.Float, sf.Int32, sf.UInt8)


def choose_format(device, sample_rate: int, channels: int):
    """Choisit un format accepté par ``device`` (``QAudioDevice``).

    1. le format du projet (fréquence et canaux) en entiers 16 bits ;
    2. le format du projet avec un autre type d'échantillon ;
    3. le format préféré de la carte son (fréquence, canaux et type) ;
    4. à défaut, le format du projet (la lecture signalera alors l'erreur).
    """
    for sample_format in _sample_formats():
        fmt = QAudioFormat()
        fmt.setSampleRate(int(sample_rate))
        fmt.setChannelCount(int(channels))
        fmt.setSampleFormat(sample_format)
        if device.isFormatSupported(fmt):
            return fmt
    pref = device.preferredFormat()
    if pref.isValid() and pref.sampleFormat() in _sample_formats():
        log.info("Pré-écoute au format de la carte son : %d Hz, %d canaux, %s",
                 pref.sampleRate(), pref.channelCount(), pref.sampleFormat().name)
        return pref
    fmt = QAudioFormat()
    fmt.setSampleRate(int(sample_rate))
    fmt.setChannelCount(int(channels))
    fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    return fmt


def to_device_pcm(data: np.ndarray, sample_rate: int, fmt) -> bytes:
    """Convertit ``data[n, ch]`` (float32) au format ``fmt`` et renvoie les octets PCM entrelacés."""
    from ..core.audio_io import convert_channels, resample

    out_ch = fmt.channelCount()
    x = resample(np.asarray(data, dtype=np.float32), int(sample_rate), fmt.sampleRate())
    if out_ch <= 2:
        x = convert_channels(x, out_ch)
    else:  # sortie multicanal (5.1, 7.1) : stéréo sur avant gauche / avant droit, le reste en silence
        st = convert_channels(x, 2)
        x = np.zeros((st.shape[0], out_ch), dtype=np.float32)
        x[:, :2] = st
    x = np.clip(x, -1.0, 1.0)
    sf = QAudioFormat.SampleFormat
    kind = fmt.sampleFormat()
    if kind == sf.Float:
        return x.astype("<f4").tobytes()
    if kind == sf.Int32:
        return (x.astype(np.float64) * 2147483647.0).astype("<i4").tobytes()
    if kind == sf.UInt8:
        return (x * 127.0 + 128.0).round().astype(np.uint8).tobytes()
    return (x * 32767.0).astype("<i2").tobytes()


# ---------------------------------------------------------------------- choix de la sortie

#: Mots qui désignent le profil « appel » d'un casque Bluetooth (HFP) : 8 ou 16 kHz
#: mono, et souvent muet tant qu'aucune communication n'est ouverte.
_MAINS_LIBRES = ("hands-free", "handsfree", "mains libres", "mains-libres", "ag audio")


def is_hands_free(description: str) -> bool:
    d = description.lower()
    return any(m in d for m in _MAINS_LIBRES)


def _nom_appareil(description: str) -> str:
    """« Casque (MB-TM67 Hands-Free AG Audio) » -> « mb-tm67 »."""
    inner = description.split("(", 1)[1] if "(" in description else description
    mots = inner.replace(")", " ").split()
    return mots[0].lower() if mots else ""


def output_candidates(default, outputs) -> list:
    """Sorties à essayer, dans l'ordre.

    - la sortie par défaut de Windows en premier, **sauf** si c'est le profil
      mains libres d'un casque Bluetooth : on essaie alors d'abord le profil
      stéréo du même casque, puis les autres sorties ;
    - les profils mains libres passent toujours en dernier.
    """
    tous = [d for d in ([default] if default is not None and not default.isNull() else []) + list(outputs)
            if not d.isNull()]
    uniques, vus = [], set()
    for d in tous:  # sans doublon, en gardant l'ordre (la sortie par défaut reste en tête)
        if bytes(d.id()) not in vus:
            vus.add(bytes(d.id()))
            uniques.append(d)
    if not uniques:
        return []
    defaut = uniques[0] if default is not None and not default.isNull() else None
    normales = [d for d in uniques if not is_hands_free(d.description())]
    appels = [d for d in uniques if is_hands_free(d.description())]
    if defaut is not None and not is_hands_free(defaut.description()):
        return [defaut] + [d for d in normales if d is not defaut] + appels
    nom = _nom_appareil(defaut.description()) if defaut is not None else ""
    meme_casque = [d for d in normales if nom and _nom_appareil(d.description()) == nom]
    return meme_casque + [d for d in normales if d not in meme_casque] + appels


def _nom(valeur) -> str:
    """Nom d'une valeur d'état ou d'erreur audio de Qt (« NoError », « IdleState »...).

    Depuis Qt 6.7, ``QAudioSink.error()`` et ``state()`` renvoient des valeurs
    ``QtAudio`` ; en PySide6 elles ne sont **jamais égales** aux valeurs ``QAudio``
    de même nom (``QtAudio.Error.NoError != QAudio.Error.NoError``). On compare
    donc les noms, ce qui fonctionne avec toutes les versions.
    """
    return getattr(valeur, "name", str(valeur).rsplit(".", 1)[-1])


class AudioPlayer(QObject):
    """Lecteur d'un tampon float32 ``(n, canaux)`` avec position courante."""

    positionChanged = Signal(float)   # secondes
    stateChanged = Signal(str)        # "playing" | "paused" | "stopped"
    error = Signal(str)
    notice = Signal(str)              # information (changement de sortie audio, etc.)

    #: Délai (s) au-delà duquel une sortie qui n'a encore rien joué est jugée muette.
    SILENT_TIMEOUT = 2.5   # un casque Bluetooth en veille peut mettre plus d'une seconde à démarrer

    def __init__(self, parent=None):
        super().__init__(parent)
        self._sink = None
        self._io = None                  # QIODevice renvoyé par QAudioSink.start() (mode push)
        self._pcm = b""                  # tampon converti au format de la carte son
        self._written = 0                # octets déjà envoyés à la carte son
        self._audio: np.ndarray | None = None   # mixage complet (pour changer de sortie en cours de route)
        self._candidates: list = []      # sorties audio restant à essayer
        self._device = None              # sortie audio en cours
        self._good_id: bytes | None = None      # dernière sortie qui a réellement joué
        self._started_at = 0.0
        self._sr = 48000
        self._ch = 2
        self._offset = 0.0               # position (s) de début de lecture du tampon
        self._data: np.ndarray | None = None
        self._state = "stopped"
        self._sd_t0 = 0.0
        self._sd_paused_at = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._tick)
        self._feeder = QTimer(self)
        self._feeder.setInterval(10)
        self._feeder.timeout.connect(self._feed)

    # ------------------------------------------------------------------ propriétés
    @property
    def state(self) -> str:
        return self._state

    @staticmethod
    def available() -> bool:
        if HAVE_QTMM:
            try:
                if not QMediaDevices.defaultAudioOutput().isNull():
                    return True
            except Exception:
                pass
        return _sd is not None

    def position(self) -> float:
        if self._state == "stopped":
            return self._offset
        if self._sink is not None:
            return self._offset + self._sink.processedUSecs() / 1e6
        if _sd is not None and self._data is not None:
            if self._state == "paused":
                return self._offset + self._sd_paused_at
            return self._offset + (time.monotonic() - self._sd_t0)
        return self._offset

    # ------------------------------------------------------------------ commandes
    def play(self, audio: np.ndarray, sample_rate: int, start: float = 0.0) -> None:
        self.stop(emit=False)
        self._sr, self._ch = int(sample_rate), int(audio.shape[1])
        if audio.shape[0] == 0:
            self.error.emit("Le projet est vide : rien à écouter.")
            return
        s = int(max(0.0, start) * self._sr)
        if s >= audio.shape[0]:
            s = 0  # tête de lecture à la fin : on repart du début, comme tout lecteur
        self._offset = s / self._sr
        self._audio = audio
        data = audio[s:]
        try:
            if HAVE_QTMM and self._prepare_candidates():
                self._start_next_device(data)
            elif _sd is not None:
                self._play_sd(data)
            else:
                self.error.emit("Aucune sortie audio disponible pour la pré-écoute.")
                return
        except Exception as exc:  # aucune sortie n'a accepté la lecture
            log.warning("Pré-écoute impossible : %s", exc)
            self.stop(emit=False)
            self.error.emit(f"Pré-écoute impossible : {exc} Vérifiez la sortie audio de Windows.")
            return
        self._set_state("playing")
        self._timer.start()

    def _prepare_candidates(self) -> bool:
        cands = output_candidates(QMediaDevices.defaultAudioOutput(), QMediaDevices.audioOutputs())
        if self._good_id is not None:  # la sortie qui a marché la dernière fois passe devant
            cands.sort(key=lambda d: bytes(d.id()) != self._good_id)
        self._candidates = cands
        return bool(cands)

    def _start_next_device(self, data: np.ndarray) -> None:
        """Démarre sur la première sortie qui accepte ; lève RuntimeError si aucune."""
        refus = []
        while self._candidates:
            dev = self._candidates.pop(0)
            try:
                self._play_qt(data, dev)
                return
            except RuntimeError as exc:
                refus.append(str(exc))
                log.warning("%s", exc)
                self._release_sink()
        raise RuntimeError(refus[-1] if refus else "Aucune sortie audio disponible.")

    def _switch_device(self, raison: str) -> None:
        """La sortie en cours ne joue pas : reprise à la même position sur la suivante."""
        ancien = self._device.description() if self._device is not None else "?"
        pos = self.position()
        self._release_sink()
        if self._audio is None or not self._candidates:
            self.stop()
            self.error.emit(f"La lecture s'est arrêtée : la sortie « {ancien} » {raison}. "
                            "Choisissez une autre sortie dans les paramètres du son de Windows.")
            return
        self._offset = pos
        s = min(int(pos * self._sr), self._audio.shape[0] - 1)
        try:
            self._start_next_device(self._audio[s:])
        except RuntimeError as exc:
            self.stop()
            self.error.emit(f"Pré-écoute impossible : {exc}")
            return
        self.notice.emit(f"La sortie « {ancien} » {raison} : lecture sur « {self._device.description()} ».")

    def _play_qt(self, data: np.ndarray, dev) -> None:
        fmt = choose_format(dev, self._sr, self._ch)
        self._pcm = to_device_pcm(data, self._sr, fmt)
        self._written = 0
        self._sink = QAudioSink(dev, fmt, self)
        # Taille du tampon laissée à Qt : imposer une taille fait refuser l'ouverture
        # par certaines sorties Windows avec le moteur FFmpeg de Qt 6 (vérifié sur
        # un casque Bluetooth et une carte Realtek).
        self._sink.stateChanged.connect(self._on_qt_state)
        self._io = self._sink.start()
        if self._io is None or _nom(self._sink.error()) != "NoError":
            raise RuntimeError(
                f"La sortie audio « {dev.description()} » refuse la lecture "
                f"({fmt.sampleRate()} Hz, {fmt.channelCount()} canaux, code Qt : {_nom(self._sink.error())})."
            )
        self._device = dev
        self._started_at = time.monotonic()
        log.info("Pré-écoute sur « %s » (%s Hz, %s canaux)", dev.description(), fmt.sampleRate(), fmt.channelCount())
        self._feed()
        self._feeder.start()

    def _feed(self) -> None:
        """Envoie à la carte son autant d'octets qu'elle peut en recevoir."""
        if self._sink is None or self._io is None or self._state == "paused":
            return
        if self._written >= len(self._pcm):
            self._feeder.stop()
            return
        free = self._sink.bytesFree()
        if free <= 0:
            return
        n = self._io.write(self._pcm[self._written:self._written + free])
        if n > 0:
            self._written += int(n)

    @property
    def finished_sending(self) -> bool:
        return self._written >= len(self._pcm)

    def _play_sd(self, data: np.ndarray) -> None:  # pragma: no cover - dépend du matériel
        self._data = data
        _sd.play(data, self._sr)
        self._sd_t0 = time.monotonic()

    def _on_qt_state(self, st) -> None:
        if self._sink is None:
            return
        etat, erreur = _nom(st), _nom(self._sink.error())
        if etat == "StoppedState" and erreur not in ("NoError", "UnderrunError"):
            log.warning("Sortie audio arrêtée : %s", self._sink.error())
            self._switch_device("ne répond pas")
        elif etat == "IdleState" and self._state == "playing" and self.finished_sending:
            self.stop()  # tout a été joué ; un « Idle » avant la fin n'est qu'un manque de données passager

    def pause(self) -> None:
        if self._state != "playing":
            return
        if self._sink is not None:
            self._sink.suspend()
        elif _sd is not None:  # pragma: no cover
            self._sd_paused_at = time.monotonic() - self._sd_t0
            _sd.stop()
        self._set_state("paused")

    def resume(self) -> None:
        if self._state != "paused":
            return
        if self._sink is not None:
            self._sink.resume()
            self._feeder.start()
        elif _sd is not None and self._data is not None:  # pragma: no cover
            s = int(self._sd_paused_at * self._sr)
            _sd.play(self._data[s:], self._sr)
            self._sd_t0 = time.monotonic() - self._sd_paused_at
        self._set_state("playing")

    def _release_sink(self) -> None:
        self._feeder.stop()
        if self._sink is not None:
            sink, self._sink = self._sink, None
            try:
                sink.stateChanged.disconnect(self._on_qt_state)
            except (RuntimeError, TypeError):
                pass
            sink.stop()          # en mode push, Qt possède le QIODevice : rien d'autre à fermer
            sink.deleteLater()

    def stop(self, emit: bool = True) -> None:
        pos = self.position()
        self._timer.stop()
        self._release_sink()
        self._device = None
        self._candidates = []
        self._io = None
        self._pcm = b""
        self._written = 0
        if _sd is not None and self._data is not None:  # pragma: no cover
            _sd.stop()
        self._data = None
        was = self._state
        self._offset = pos
        self._state = "stopped"
        if emit and was != "stopped":
            self.stateChanged.emit("stopped")

    # ------------------------------------------------------------------ interne
    def _set_state(self, s: str) -> None:
        self._state = s
        self.stateChanged.emit(s)

    def _tick(self) -> None:
        if (self._state == "playing" and self._sink is not None and self._written > 0
                and self._sink.processedUSecs() == 0
                and time.monotonic() - self._started_at > self.SILENT_TIMEOUT):
            self._switch_device("ne joue aucun son")
            return
        if self._sink is not None and self._device is not None and self._sink.processedUSecs() > 0:
            self._good_id = bytes(self._device.id())
        self.positionChanged.emit(self.position())
