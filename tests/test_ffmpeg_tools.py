"""Recherche de FFmpeg une fois l'application installée, ffprobe, annulation et délai."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import tone
from module_mixage import api
from module_mixage.core import ffmpeg_tools as ft
from module_mixage.core.engine import RenderCancelled
from module_mixage.core.errors import FFmpegError


@pytest.fixture(autouse=True)
def cache_propre(monkeypatch):
    """Chaque test repart d'une recherche neuve, sans variable d'environnement héritée."""
    monkeypatch.delenv(ft.ENV_VAR, raising=False)
    monkeypatch.delenv(ft.ENV_VAR_PROBE, raising=False)
    ft.clear_cache()
    yield
    ft.clear_cache()


def _faux_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return path


def _sans_ffmpeg_systeme(monkeypatch):
    """Simule un PC sans FFmpeg dans le PATH ni paquet imageio-ffmpeg."""
    monkeypatch.setattr(ft.shutil, "which", lambda _name: None)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)


def test_variable_d_environnement_prioritaire(monkeypatch, tmp_path):
    exe = _faux_exe(tmp_path / "outils" / ft._exe_name("ffmpeg"))
    monkeypatch.setenv(ft.ENV_VAR, str(exe))
    assert ft.find_ffmpeg() == str(exe)


@pytest.mark.parametrize("sous_dossier", ["third_party/ffmpeg/bin", "ffmpeg/bin", "."])
def test_application_installee_trouve_ffmpeg_a_cote_de_l_exe(monkeypatch, tmp_path, sous_dossier):
    """Application empaquetée (PyInstaller) : FFmpeg copié par l'installateur à côté de l'exécutable."""
    _sans_ffmpeg_systeme(monkeypatch)
    app_dir = tmp_path / "Program Files" / "AudioVision Studio"
    _faux_exe(app_dir / "AudioVision.exe")
    exe = _faux_exe(app_dir / sous_dossier / ft._exe_name("ffmpeg"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app_dir / "AudioVision.exe"))
    monkeypatch.setattr(ft, "_PACKAGE_ROOT", tmp_path / "site-packages")
    assert Path(ft.find_ffmpeg()).resolve() == exe.resolve()


def test_application_installee_trouve_ffmpeg_dans_meipass(monkeypatch, tmp_path):
    _sans_ffmpeg_systeme(monkeypatch)
    interne = tmp_path / "_internal"
    exe = _faux_exe(interne / "third_party" / "ffmpeg" / "bin" / ft._exe_name("ffmpeg"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(interne), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "AudioVision.exe"))
    monkeypatch.setattr(ft, "_PACKAGE_ROOT", tmp_path / "site-packages")
    assert Path(ft.find_ffmpeg()) == exe


def test_ffmpeg_introuvable_message_clair(monkeypatch, tmp_path):
    _sans_ffmpeg_systeme(monkeypatch)
    monkeypatch.setattr(ft, "_PACKAGE_ROOT", tmp_path)
    assert ft.find_ffmpeg() is None
    with pytest.raises(FFmpegError, match="FFmpeg est introuvable"):
        ft.require_ffmpeg()


def test_ffprobe_trouve_a_cote_de_ffmpeg(monkeypatch, tmp_path):
    bin_dir = tmp_path / "ffmpeg" / "bin"
    ffmpeg = _faux_exe(bin_dir / ft._exe_name("ffmpeg"))
    ffprobe = _faux_exe(bin_dir / ft._exe_name("ffprobe"))
    monkeypatch.setenv(ft.ENV_VAR, str(ffmpeg))
    assert ft.find_ffprobe() == str(ffprobe)


def test_ffprobe_absent_renvoie_none(monkeypatch, tmp_path):
    _sans_ffmpeg_systeme(monkeypatch)
    monkeypatch.setattr(ft, "_PACKAGE_ROOT", tmp_path)
    monkeypatch.setenv(ft.ENV_VAR, str(_faux_exe(tmp_path / "seul" / ft._exe_name("ffmpeg"))))
    assert ft.find_ffprobe() is None


# ------------------------------------------------------------------ exécution réelle

reel = pytest.mark.skipif(ft.find_ffmpeg() is None, reason="FFmpeg absent sur cette machine")

# Une heure de silence lue en temps réel (-re) : FFmpeg ne finira pas seul pendant le test.
COMMANDE_LONGUE = ["-re", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "3600", "-f", "null", "-"]


@reel
def test_annulation_arrete_ffmpeg_rapidement():
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    t0 = time.monotonic()
    with pytest.raises(RenderCancelled):
        ft.run_ffmpeg(COMMANDE_LONGUE, cancel=stop)
    assert time.monotonic() - t0 < 4.0


@reel
def test_delai_depasse_arrete_ffmpeg():
    t0 = time.monotonic()
    with pytest.raises(FFmpegError, match="délai"):
        ft.run_ffmpeg(COMMANDE_LONGUE, timeout=0.5)
    assert time.monotonic() - t0 < 4.0


@reel
def test_erreur_ffmpeg_remontee_lisiblement(tmp_path):
    with pytest.raises(FFmpegError, match="FFmpeg a échoué"):
        ft.run_ffmpeg(["-i", str(tmp_path / "absent.wav"), str(tmp_path / "x.mp3")])


@reel
def test_export_mp3_annule_ne_laisse_aucun_fichier(make_wav, tmp_path, monkeypatch):
    """Annulation pendant l'encodage MP3 (export « both ») : ni MP3 partiel, ni WAV isolé."""
    voix = make_wav("voix.wav", tone(220, 3.0))
    projet = api.create_project("annulation mp3")
    api.import_files(projet, [voix])
    stop = threading.Event()

    vrai_run = ft.run_ffmpeg

    def run_puis_annule(args, **kw):
        stop.set()  # l'utilisateur clique sur Annuler au moment où l'encodage démarre
        return vrai_run(COMMANDE_LONGUE, **kw)

    monkeypatch.setattr("module_mixage.core.audio_io.run_ffmpeg", run_puis_annule)
    sortie = tmp_path / "export" / "mix.wav"
    with pytest.raises(RenderCancelled):
        api.mix_project(projet, sortie, format="both", cancel=stop)
    assert not sortie.exists()
    assert not sortie.with_suffix(".mp3").exists()
    assert os.path.exists(voix)
