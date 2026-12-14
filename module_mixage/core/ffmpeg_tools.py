"""Appels contrôlés à FFmpeg.

Règle commune n°8 du cahier des charges : *FFmpeg doit être appelé de manière
contrôlée et les erreurs de traitement doivent être remontées à l'interface.*

- recherche de l'exécutable dans un ordre déterministe (variable
  d'environnement, dossier ``third_party`` livré avec l'application, y compris
  une fois empaquetée avec PyInstaller, PATH, paquet ``imageio-ffmpeg``) ;
- recherche de ``ffprobe`` à côté de FFmpeg (utile au module vidéo) ;
- appel avec une liste d'arguments (jamais de shell), ``-nostdin``,
  ``-hide_banner``, un délai maximal et une annulation possible ;
- sous Windows, pas de fenêtre console qui s'ouvre (``CREATE_NO_WINDOW``) ;
- toute erreur est convertie en :class:`FFmpegError` avec la fin de stderr.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path

from .errors import FFmpegError

log = logging.getLogger(__name__)

#: Variables d'environnement permettant d'imposer un exécutable précis.
ENV_VAR = "AUDIOVISION_FFMPEG"
ENV_VAR_PROBE = "AUDIOVISION_FFPROBE"

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]

#: Sous-dossiers explorés dans chaque dossier de base de l'application.
_SUBDIRS = (Path("third_party") / "ffmpeg" / "bin", Path("third_party") / "ffmpeg", Path("ffmpeg") / "bin", Path("ffmpeg"))


def _exe_name(tool: str) -> str:
    return f"{tool}.exe" if os.name == "nt" else tool


def _app_dirs() -> list[Path]:
    """Dossiers où l'application peut être installée, du plus spécifique au plus général.

    - dossier du dépôt (développement, ``pip install -e``) ;
    - application empaquetée avec PyInstaller : dossier interne ``sys._MEIPASS``
      et dossier de l'exécutable (là où l'installateur du groupe 3 copie FFmpeg).
    """
    dirs = [_PACKAGE_ROOT]
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(Path(meipass))
        dirs.append(Path(sys.executable).resolve().parent)
    return list(dict.fromkeys(dirs))


def _candidates(tool: str = "ffmpeg") -> list[Path]:
    exe = _exe_name(tool)
    out: list[Path] = []
    env = os.environ.get(ENV_VAR if tool == "ffmpeg" else ENV_VAR_PROBE)
    if env:
        out.append(Path(env))
    for base in _app_dirs():
        out.extend(base / sub / exe for sub in _SUBDIRS)
        if base != _PACKAGE_ROOT:  # exécutable posé directement à côté de l'application
            out.append(base / exe)
    found = shutil.which(tool)
    if found:
        out.append(Path(found))
    return out


@lru_cache(maxsize=1)
def find_ffmpeg() -> str | None:
    """Retourne le chemin de FFmpeg, ou ``None`` s'il est introuvable.

    Ordre de recherche : ``AUDIOVISION_FFMPEG``, dossiers de l'application
    (voir :func:`_app_dirs`), ``PATH``, puis paquet ``imageio-ffmpeg``.
    """
    for cand in _candidates("ffmpeg"):
        if cand.is_file():
            return str(cand)
    try:  # repli optionnel : pip install imageio-ffmpeg
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


@lru_cache(maxsize=1)
def find_ffprobe() -> str | None:
    """Retourne le chemin de ffprobe, ou ``None``.

    Cherché d'abord à côté de FFmpeg (les distributions Windows les livrent
    ensemble), puis aux mêmes endroits que FFmpeg. La copie d'``imageio-ffmpeg``
    n'en contient pas.
    """
    env = os.environ.get(ENV_VAR_PROBE)
    if env and Path(env).is_file():
        return env
    ff = find_ffmpeg()
    if ff:
        sibling = Path(ff).with_name(_exe_name("ffprobe"))
        if sibling.is_file():
            return str(sibling)
    for cand in _candidates("ffprobe"):
        if cand.is_file():
            return str(cand)
    return None


def clear_cache() -> None:
    """Oublie les exécutables trouvés (après avoir changé une variable d'environnement)."""
    find_ffmpeg.cache_clear()
    find_ffprobe.cache_clear()


def require_ffmpeg() -> str:
    path = find_ffmpeg()
    if not path:
        raise FFmpegError(
            "FFmpeg est introuvable. Installez-le (par exemple « winget install ffmpeg ») "
            "ou copiez ffmpeg.exe dans le dossier third_party/ffmpeg/bin de l'application."
        )
    return path


def _stop(proc: subprocess.Popen) -> None:
    """Arrête FFmpeg : demande polie, puis arrêt forcé après 2 s."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2.0)


def run_ffmpeg(args: list[str], timeout: float = 600.0, input_bytes: bytes | None = None,
               cancel: threading.Event | None = None) -> bytes:
    """Exécute FFmpeg avec ``args`` et retourne stdout.

    :param timeout: délai maximal (s) ; au-delà, FFmpeg est arrêté.
    :param cancel:  ``threading.Event`` ; s'il est levé, FFmpeg est arrêté en
        moins de 2 s et :class:`~module_mixage.core.engine.RenderCancelled` est levée.

    Lève :class:`FFmpegError` en cas de code de retour non nul ou de délai dépassé.
    """
    exe = require_ffmpeg()
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-nostdin", *args]
    if input_bytes is not None:
        cmd.remove("-nostdin")
    log.debug("FFmpeg : %s", " ".join(cmd))
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **kwargs,
        )
    except OSError as exc:
        raise FFmpegError("Impossible de lancer FFmpeg.", str(exc)) from exc

    # communicate() tourne dans un fil séparé : les tuyaux sont vidés en continu
    # (pas de blocage sur une sortie volumineuse) pendant qu'on surveille
    # l'annulation et le délai.
    result: dict[str, bytes] = {}
    reader = threading.Thread(
        target=lambda: result.update(zip(("out", "err"), proc.communicate(input_bytes))), daemon=True
    )
    reader.start()
    deadline = time.monotonic() + timeout
    while reader.is_alive():
        reader.join(0.05)
        if cancel is not None and cancel.is_set():
            _stop(proc)
            reader.join(2.0)
            from .engine import RenderCancelled  # import local : engine dépend de ce module

            log.info("FFmpeg arrêté à la demande de l'utilisateur.")
            raise RenderCancelled("Opération annulée.")
        if time.monotonic() > deadline:
            _stop(proc)
            reader.join(2.0)
            raise FFmpegError("FFmpeg n'a pas répondu dans le délai imparti.", f"délai de {timeout:.0f} s dépassé")

    if proc.returncode != 0:
        tail = result.get("err", b"").decode("utf-8", "replace").strip()[-1500:]
        log.error("FFmpeg a échoué (%s) : %s", proc.returncode, tail)
        raise FFmpegError(f"FFmpeg a échoué : {tail.splitlines()[-1] if tail else 'erreur inconnue'}", tail)
    return result.get("out", b"")
