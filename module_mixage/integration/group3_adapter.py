"""Adaptateur de sortie : intégration dans l'application principale (groupe 3).

Le groupe 3 dispose de trois façons d'utiliser le module :

1. **Widget embarqué** dans sa fenêtre principale (onglet « Montage audio ») ::

       from module_mixage.integration.group3_adapter import create_editor_widget
       editeur = create_editor_widget(parent=self, workspace=dossier_projet)
       self.onglets.addTab(editeur, "Montage audio")
       editeur.mixExported.connect(self.module_video.charger_audio)   # chemin du WAV final

2. **Mixage en tâche de fond sans interface** (QThread fourni) ::

       job = MixJob(projet_ou_chemin, "workspace/mix/final.wav")
       job.progress.connect(barre.setValue_fraction)
       job.finished_ok.connect(lambda res: video.charger_audio(res["path"]))
       job.failed.connect(afficher_erreur)
       job.start()

3. **Appel Python direct** : :func:`module_mixage.api.mix_project`.

**Thème.** La timeline de l'éditeur est toujours sombre. Pour un rendu cohérent,
appliquer le thème du module à toute l'application, une seule fois au démarrage ::

    from module_mixage.integration.group3_adapter import apply_theme
    app = QApplication(sys.argv)
    apply_theme(app)

:func:`module_info` décrit le module (nom, version, formats, points d'entrée)
pour la navigation de l'application intégrée.
"""

from __future__ import annotations

import os
import threading
from functools import lru_cache
from typing import Any

from .. import __version__, MODULE_ID


def module_info() -> dict[str, Any]:
    return {
        "id": MODULE_ID,
        "name": "Montage et mixage audio",
        "group": 2,
        "version": __version__,
        "inputs": ["audiovision.tracks/v1 (manifeste)", "WAV", "MP3", "FLAC", "OGG", "M4A"],
        "outputs": ["WAV (pcm16/pcm24/float32)", "MP3", "audiovision.mix/v1 (manifeste)"],
        "project_extension": ".avproj",
        "entry_points": {
            "widget": "module_mixage.integration.group3_adapter:create_editor_widget",
            "job": "module_mixage.integration.group3_adapter:MixJob",
            "function": "module_mixage.api:mix_project",
            "theme": "module_mixage.integration.group3_adapter:apply_theme",
            "cli": "python -m module_mixage mix <projet.avproj> -o <sortie.wav>",
        },
    }


def create_editor_widget(parent=None, workspace: str | os.PathLike | None = None, project=None):
    """Retourne l'éditeur multipiste sous forme de ``QWidget`` intégrable.

    Signaux utiles du widget renvoyé (:class:`~module_mixage.gui.editor.MixerEditor`) :

    - ``mixExported(str)``   : chemin du fichier exporté (WAV ou MP3) ;
    - ``exportResult(dict)`` : :class:`ExportResult` sous forme de dictionnaire ;
    - ``projectChanged()``   : le projet a été modifié.

    Méthodes utiles : ``load_project(path)``, ``import_group1(payload)``,
    ``export_mix(path, format)``, ``current_project()``.
    """
    from ..gui.editor import MixerEditor

    w = MixerEditor(parent=parent, workspace=workspace)
    if project is not None:
        if isinstance(project, (str, os.PathLike)):
            w.load_project(project)
        else:
            w.set_project(project)
    return w


@lru_cache(maxsize=1)
def _make_job_class():
    from PySide6.QtCore import QThread, Signal

    from ..api import mix_project
    from ..core.errors import MixageError

    class MixJob(QThread):
        """Mixage en arrière-plan : l'interface reste réactive (règle commune n°6)."""

        progress = Signal(float, str)      # fraction 0..1, message
        finished_ok = Signal(dict)         # ExportResult.to_dict()
        failed = Signal(str)               # message d'erreur lisible

        def __init__(self, project, output, parent=None, **kwargs):
            super().__init__(parent)
            self._project, self._output, self._kwargs = project, output, kwargs
            self._cancel = threading.Event()

        def cancel(self):
            self._cancel.set()

        def run(self):
            try:
                res = mix_project(self._project, self._output, cancel=self._cancel,
                                  progress=lambda f, m: self.progress.emit(f, m), **self._kwargs)
                self.finished_ok.emit(res.to_dict())
            except MixageError as exc:
                self.failed.emit(str(exc))
            except Exception as exc:  # erreur inattendue : message générique + journal
                import logging
                logging.getLogger(__name__).exception("Erreur de mixage")
                self.failed.emit(f"Erreur inattendue pendant le mixage : {exc}")

    return MixJob


def apply_theme(app=None, extra_stylesheet: str = ""):
    """Applique le thème sombre du module à toute l'application hôte.

    Voir :func:`module_mixage.gui.theme.apply_theme`.
    """
    from ..gui.theme import apply_theme as _apply

    return _apply(app, extra_stylesheet)


def __getattr__(name):
    if name == "MixJob":
        return _make_job_class()
    raise AttributeError(name)
