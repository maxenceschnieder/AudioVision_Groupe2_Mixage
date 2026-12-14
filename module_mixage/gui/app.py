"""Fenêtre autonome du module (utilisée pendant le développement, avant l'intégration).

Le groupe 3 n'a pas besoin de cette fenêtre : il intègre directement le widget
:class:`~module_mixage.gui.editor.MixerEditor` dans son application.
"""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

from .. import __version__
from ..logging_setup import log_dir, setup_logging
from .editor import MixerEditor
from .theme import apply_theme


def _application_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#202630"))
    painter.setPen(QPen(QColor("#3A5968"), 2))
    painter.drawRoundedRect(3, 3, 58, 58, 14, 14)
    for x, height in ((13, 12), (21, 24), (29, 34), (37, 20), (45, 28), (53, 14)):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#8FD5E8" if x != 37 else "#FF7185"))
        painter.drawRoundedRect(x, 32 - height // 2, 4, height, 2, 2)
    painter.end()
    return QIcon(pixmap)


class MainWindow(QMainWindow):
    def __init__(self, project_path: str | None = None):
        super().__init__()
        self.setWindowIcon(_application_icon())
        self.editor = MixerEditor(self)
        self.setCentralWidget(self.editor)
        self.resize(1440, 820)
        self.editor.titleChanged.connect(self.setWindowTitle)
        self.setWindowTitle(self.editor.window_title())
        a = self.editor.acts
        mb = self.menuBar()
        m = mb.addMenu("&Fichier")
        for k in ("new", "open", "save", "save_as"):
            m.addAction(a[k])
        m.addSeparator()
        for k in ("import", "import_g1"):
            m.addAction(a[k])
        m.addSeparator()
        m.addAction(a["export"])
        m.addSeparator()
        m.addAction("Quitter", self.close)
        e = mb.addMenu("&Édition")
        for k in ("undo", "redo"):
            e.addAction(a[k])
        e.addSeparator()
        for k in ("split", "delete", "ripple", "duplicate", "assemble", "crossfade", "loop"):
            e.addAction(a[k])
        lec = mb.addMenu("&Lecture")
        for k in ("play", "stop", "home"):
            lec.addAction(a[k])
        lec.addSeparator()
        for k in ("zoom_in", "zoom_out", "zoom_fit"):
            lec.addAction(a[k])
        h = mb.addMenu("&Aide")
        h.addAction("Raccourcis clavier", self._shortcuts)
        h.addAction("À propos", self._about)
        if project_path:
            self.editor.load_project(project_path)

    def _shortcuts(self):
        QMessageBox.information(self, "Raccourcis clavier", (
            "Espace : lecture / pause\nOrigine : revenir au début\nS : couper à la tête de lecture\n"
            "Suppr : supprimer le clip\nMaj+Suppr : supprimer et refermer le trou\nCtrl+D : dupliquer\n"
            "Ctrl+J : assembler la piste (bout à bout)\nCtrl+T : fondu enchaîné\nCtrl+L : boucler la musique\n"
            "Ctrl+Z / Ctrl+Y : annuler / rétablir\nCtrl+molette : zoom\nCtrl+I : importer\nCtrl+E : exporter\n"
            "Ctrl+S : enregistrer\n\nSouris : glisser un clip pour le déplacer (aussi vers une autre piste), "
            "glisser ses bords pour le raccourcir, glisser les losanges pour régler les fondus, "
            "clic droit pour le menu. Glisser-déposer des fichiers depuis l'Explorateur Windows."))

    def _about(self):
        QMessageBox.about(self, "À propos", (
            f"<b>AudioVision Studio — Montage et mixage audio</b><br>Module du groupe 2, version {__version__}<br><br>"
            "Python · PySide6 · NumPy · SciPy · SoundFile · FFmpeg<br><br>"
            f"Journal : {log_dir() / 'mixage.log'}"))

    def closeEvent(self, ev):
        if self.editor.maybe_save():
            self.editor.shutdown()
            ev.accept()
        else:
            ev.ignore()


def run_gui(project_path: str | None = None) -> int:
    setup_logging()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("AudioVision Studio — Mixage")
    apply_theme(app)
    app.setWindowIcon(_application_icon())
    w = MainWindow(project_path)
    w.show()
    return app.exec()
