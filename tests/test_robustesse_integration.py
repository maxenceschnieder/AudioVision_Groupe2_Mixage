"""Robustesse dans les conditions de l'application intégrée (groupe 3).

Ces cas reproduisent ce que l'application finale fera réellement : des voix au
format du groupe 1 (16 kHz mono), des noms de fichiers Windows avec accents,
espaces et apostrophes, un projet déplacé, une annulation en plein rendu.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import stat
import threading
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from module_mixage import api
from module_mixage.core.engine import RenderCancelled
from module_mixage.core.errors import MixageError

SR_G1 = 16000
DOSSIER_DIFFICILE = "Réunion d'équipe 2026 (copie)"


def _sha(p) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _voix_avec_reperes(duree: float, reperes: list[float], sr: int = SR_G1) -> np.ndarray:
    """Voix simulée : bruit faible et bips de 150 ms aux instants ``reperes``."""
    rng = np.random.default_rng(0)
    x = 0.02 * rng.standard_normal(int(sr * duree)).astype(np.float32)
    n = int(0.15 * sr)
    bip = 0.6 * np.sin(2 * np.pi * 440 * np.arange(n) / sr).astype(np.float32)
    for t in reperes:
        i = int(round(t * sr))
        x[i:i + n] += bip
    return x


def _premier_repere(signal: np.ndarray, sr: int, seuil: float = 0.3) -> float:
    env = np.abs(signal.mean(axis=1) if signal.ndim == 2 else signal)
    return int(np.argmax(env > seuil)) / sr


@pytest.fixture
def voix_g1(tmp_path):
    """Deux voix séparées au format du groupe 1, rangées dans un dossier au nom difficile."""
    d = tmp_path / DOSSIER_DIFFICILE
    d.mkdir()
    a, b = d / "voix_A.wav", d / "voix_B.wav"
    sf.write(a, _voix_avec_reperes(20.0, [1.0, 7.0, 13.0]), SR_G1, subtype="PCM_16")
    sf.write(b, _voix_avec_reperes(20.0, [4.0, 10.0, 16.0]), SR_G1, subtype="PCM_16")
    return d, a, b


def test_voix_16k_mono_vers_48k_stereo_sans_decalage(voix_g1):
    """Le mixage reste calé sur les voix à la milliseconde : la vidéo restera synchronisée."""
    d, a, b = voix_g1
    projet = api.create_project("calage")
    api.import_group1_tracks(projet, [str(a), str(b)])
    res = api.mix_project(projet, d / "mix final é'.wav", format="wav")

    mix, sr = sf.read(res.path, always_2d=True)
    assert (sr, mix.shape[1]) == (48000, 2)
    assert abs(len(mix) / sr - 20.0) < 1e-3
    assert abs(_premier_repere(mix, sr) - 1.0) < 0.002

    manifeste = json.loads(Path(res.manifest_path).read_text(encoding="utf-8"))
    assert manifeste["path"] == "mix final é'.wav"
    assert abs(manifeste["duration"] - 20.0) < 1e-3


def test_noms_difficiles_et_originaux_intacts(voix_g1):
    d, a, b = voix_g1
    empreintes = {p: _sha(p) for p in (a, b)}
    projet = api.create_project("noms")
    api.import_group1_tracks(projet, [str(a), str(b)])

    premier = api.mix_project(projet, d / "mix final é'.wav", format="wav")
    second = api.mix_project(projet, d / "mix final é'.wav", format="wav")
    assert Path(second.path).name == "mix final é'_1.wav"
    assert Path(premier.path).exists()

    with pytest.raises(MixageError, match="fichier source"):
        api.mix_project(projet, a, format="wav")
    assert all(_sha(p) == h for p, h in empreintes.items())


def test_projet_deplace_se_rouvre(voix_g1, tmp_path):
    """Chemins relatifs : on peut copier le dossier du projet sur un autre PC."""
    d, a, b = voix_g1
    projet = api.create_project("déplacement")
    api.import_group1_tracks(projet, [str(a), str(b)])
    api.save_project(projet, d / "projet.avproj")

    ailleurs = tmp_path / "Autre PC" / "Documents"
    shutil.copytree(d, ailleurs)
    shutil.rmtree(d)  # l'ancien emplacement n'existe plus

    recharge = api.load_project(ailleurs / "projet.avproj")
    sources = [Path(c.source) for _, c in recharge.iter_clips()]
    assert sources and all(s.is_file() and s.parent == ailleurs for s in sources)
    assert Path(api.mix_project(recharge, ailleurs / "mix.wav").path).exists()


def test_annulation_rendu_long_sans_fichier_partiel(tmp_path):
    long = tmp_path / "long.wav"
    sf.write(long, (0.1 * np.random.default_rng(1).standard_normal(SR_G1 * 300)).astype(np.float32), SR_G1)
    projet = api.create_project("annulation")
    api.import_group1_tracks(projet, [str(long)])
    stop, issue = threading.Event(), {}
    sortie = tmp_path / "mix.wav"

    def tache():
        try:
            api.mix_project(projet, sortie, cancel=stop)
            issue["r"] = "terminé"
        except RenderCancelled:
            issue["r"] = "annulé"

    th = threading.Thread(target=tache)
    th.start()
    stop.set()
    th.join(10)
    assert not th.is_alive()
    assert issue["r"] == "annulé"
    assert not sortie.exists() and not Path(str(sortie) + ".json").exists()


@pytest.mark.skipif(not hasattr(stat, "S_IREAD"), reason="permissions POSIX indisponibles")
def test_source_en_lecture_seule(voix_g1, tmp_path):
    d, a, _ = voix_g1
    ro = tmp_path / "clé USB"
    ro.mkdir()
    copie = ro / "voix.wav"
    shutil.copy(a, copie)
    copie.chmod(stat.S_IREAD)
    try:
        projet = api.create_project("lecture seule")
        api.import_group1_tracks(projet, [str(copie)])
        assert Path(api.mix_project(projet, tmp_path / "sortie.wav").path).exists()
    finally:
        copie.chmod(stat.S_IREAD | stat.S_IWRITE)
