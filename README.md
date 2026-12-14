# AudioVision Studio — Module 2 : Montage et mixage audio (groupe 2)

Éditeur audio multipiste en Python / PySide6. Il permet d'importer plusieurs fichiers, de les monter sur une timeline avec leur forme d'onde (découper, déplacer, assembler sans silence), de régler le volume et le panoramique de chaque piste, d'ajouter des fondus et des fondus enchaînés, de boucler une musique pour couvrir la durée des voix et d'activer le ducking. On peut pré-écouter le résultat puis l'exporter en WAV ou en MP3.

📘 **Documentation complète : [DOCUMENTATION_GROUPE2.md](DOCUMENTATION_GROUPE2.md)** (architecture, algorithmes, technologies, interfaces avec les groupes 1 et 3, tests).

![Éditeur](docs/capture_editeur.png)

## Prérequis

- Windows 10 / 11 (fonctionne aussi sous Linux)
- Python 3.10 à 3.13
- FFmpeg : installé automatiquement via `imageio-ffmpeg`, ou `winget install Gyan.FFmpeg`

## Installation et lancement

**Windows** : double-cliquer sur `installer_windows.bat`, puis sur `lancer_windows.bat`.

**Ligne de commande :**

```bash
python -m venv .venv
.venv\Scripts\activate                 # Linux : source .venv/bin/activate
pip install -r requirements-dev.txt
python scripts/generate_demo.py        # crée la démonstration (médias, projet, exports)
python -m module_mixage gui demo/projet_demo.avproj
```

## Autres commandes

```bash
python -m module_mixage mix demo/projet_demo.avproj -o sortie/mix.wav --format both
python -m module_mixage quickmix --voice v1.wav v2.wav --music musique.mp3 -o mix.wav
python -m module_mixage import-group1 demo/groupe1_simule/manifest.json -o projet.avproj
python -m module_mixage info fichier.wav
```

## Tests

```bash
python -m pytest                          # 45 tests (interface comprise, en mode sans écran)
python scripts/run_test_procedure.py      # tests + mesures -> tests/RESULTATS_TESTS.md
```

Sous Windows : `tester_windows.bat`.

## Intégration (groupe 3)

```python
from module_mixage.integration.group3_adapter import apply_theme, create_editor_widget
apply_theme(app)                       # une fois, juste après QApplication(...)
editeur = create_editor_widget(parent=fenetre, workspace=dossier_projet)
editeur.mixExported.connect(module_video.charger_audio)   # chemin du WAV final
```

Ou sans interface : `module_mixage.api.mix_project("projet.avproj", "final.wav")`.

## Arborescence

| Dossier | Contenu |
|---|---|
| `module_mixage/core/` | Modèle, montage, moteur de rendu, entrées/sorties (sans interface) |
| `module_mixage/gui/` | Éditeur PySide6 (widget `MixerEditor` intégrable) |
| `module_mixage/integration/` | Contrats d'échange avec les groupes 1 et 3 |
| `module_mixage/api.py` | API publique |
| `demo/` | Projet de démonstration à 4 pistes et exports |
| `tests/` | Tests pytest et rapport de résultats |
| `scripts/` | Génération de la démo, procédure de test |
