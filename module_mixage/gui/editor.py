"""Éditeur multipiste : widget principal du module (intégrable par le groupe 3).

Le widget :class:`MixerEditor` réunit la barre d'outils, la règle, les
en-têtes de piste, la timeline, le transport (lecture / pause / arrêt), les
panneaux « Clip » et « Mixage », l'annulation multiple et l'export.
Tous les traitements longs (chargement, rendu, export) passent par
:class:`~module_mixage.gui.workers.Worker` : l'interface ne se bloque jamais.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QMenu, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSlider, QSplitter, QStyle, QSizePolicy, QTabWidget,
    QToolBar, QToolButton, QVBoxLayout, QWidget,
)

from .. import api
from ..core import editing
from ..core.audio_io import SUPPORTED_EXTENSIONS, AudioLibrary
from ..core.engine import render_project
from ..core.errors import MixageError
from ..core.models import PROJECT_EXTENSION, Project, TrackKind
from ..integration.group1_adapter import specs_from_group1, validate_specs
from .panels import ClipPanel, ExportDialog, MixPanel, MusicLoopDialog
from .playback import AudioPlayer
from .timeline import RULER_H, TRACK_H, Ruler, TimelineCanvas, fmt_time
from .track_header import HEADER_W, TrackHeaderColumn
from .workers import Worker

log = logging.getLogger(__name__)

AUDIO_FILTER = "Fichiers audio (" + " ".join(f"*{e}" for e in SUPPORTED_EXTENSIONS) + ");;Tous les fichiers (*)"
MAX_UNDO = 100


def guess_kind(path: str) -> TrackKind:
    n = Path(path).stem.lower()
    if any(k in n for k in ("music", "musique", "bgm", "jingle")):
        return TrackKind.MUSIQUE
    if any(k in n for k in ("ambi", "pluie", "rain", "room", "bruit")):
        return TrackKind.AMBIANCE
    return TrackKind.VOIX_PRINCIPALE


class MixerEditor(QWidget):
    """Éditeur audio multipiste."""

    mixExported = Signal(str)        # chemin du fichier final
    exportResult = Signal(dict)      # ExportResult.to_dict()
    projectChanged = Signal()
    dirtyChanged = Signal(bool)
    titleChanged = Signal(str)

    def __init__(self, parent=None, workspace: str | Path | None = None):
        super().__init__(parent)
        self.workspace = Path(workspace) if workspace else None
        self.project: Project = api.create_project()
        self.library = AudioLibrary(self.project.sample_rate, self.project.channels)
        self.pps = 40.0
        self.playhead = 0.0
        self.selected_clip_id: str | None = None
        self.current_track_id: str | None = self.project.tracks[0].id if self.project.tracks else None
        self.snap_enabled = True
        self.dirty = False
        self._undo: list[tuple[str, dict]] = []
        self._redo: list[tuple[str, dict]] = []
        self._coalesce: tuple[str | None, float] = (None, 0.0)
        self._play_start = 0.0
        self._render_cache: tuple[str, object] | None = None
        self._render_worker: Worker | None = None
        self._job: Worker | None = None
        self.player = AudioPlayer(self)
        self.player.positionChanged.connect(self._on_play_pos)
        self.player.stateChanged.connect(self._on_play_state)
        self.player.error.connect(lambda m: self.message(m, error=True))
        self.player.notice.connect(self.message)
        self._rerender = QTimer(self)
        self._rerender.setSingleShot(True)
        self._rerender.setInterval(350)
        self._rerender.timeout.connect(self._restart_playback_after_edit)
        self._build_actions()
        self._build_ui()
        self.refresh(rebuild=True)

    # ================================================================== construction
    def _act(self, key, text, slot, shortcut=None, tip=None, checkable=False) -> QAction:
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
            a.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        a.setToolTip(f"{tip or text}" + (f"  ({QKeySequence(shortcut).toString()})" if shortcut else ""))
        a.setStatusTip(tip or text)
        a.setCheckable(checkable)
        a.triggered.connect(slot)
        self.addAction(a)
        self.acts[key] = a
        return a

    def _build_actions(self):
        self.acts: dict[str, QAction] = {}
        A = self._act
        A("new", "Nouveau", self.new_project, "Ctrl+N", "Nouveau projet")
        A("open", "Ouvrir…", self.open_project_dialog, "Ctrl+O", "Ouvrir un projet .avproj")
        A("save", "Enregistrer", self.save, "Ctrl+S", "Enregistrer le projet")
        A("save_as", "Enregistrer sous…", self.save_as, "Ctrl+Shift+S")
        A("import", "Importer audio…", self.import_dialog, "Ctrl+I",
          "Importer un ou plusieurs fichiers audio sur la piste sélectionnée (placés bout à bout)")
        A("import_g1", "Pistes groupe 1…", self.import_group1_dialog, None,
          "Importer les voix séparées/nettoyées par le module de traitement vocal (manifeste JSON ou WAV)")
        A("export", "Exporter…", self.export_dialog, "Ctrl+E", "Exporter le mixage en WAV / MP3")
        A("undo", "Annuler", self.undo, "Ctrl+Z")
        A("redo", "Rétablir", self.redo, "Ctrl+Y")
        A("split", "Couper", self.split_selected, "S", "Couper le clip à la tête de lecture")
        A("delete", "Supprimer", lambda: self.delete_selected(False), "Delete", "Supprimer le clip sélectionné")
        A("ripple", "Supprimer et refermer", lambda: self.delete_selected(True), "Shift+Delete")
        A("duplicate", "Dupliquer", self.duplicate_selected, "Ctrl+D")
        A("assemble", "Assembler", self.assemble_current_track, "Ctrl+J",
          "Placer les clips de la piste bout à bout, sans silence, dans leur ordre actuel")
        A("crossfade", "Fondu enchaîné", self.crossfade_selected, "Ctrl+T",
          "Transition entre le clip sélectionné et le suivant")
        A("loop", "Boucler musique…", self.open_loop_dialog, "Ctrl+L",
          "Répéter la musique pour couvrir la durée des voix")
        A("play", "▶  Lecture", self.play_pause, "Space", "Lecture / pause")
        A("stop", "■  Arrêt", self.stop, None, "Arrêter et revenir au point de départ")
        A("home", "⏮", self.go_start, "Home", "Revenir au début")
        A("zoom_in", "Zoom +", lambda: self.zoom(1.5), "Ctrl++")
        A("zoom_out", "Zoom −", lambda: self.zoom(1 / 1.5), "Ctrl+-")
        A("zoom_fit", "Ajuster", self.zoom_fit, "Ctrl+0", "Afficher tout le projet")
        icons = {
            "new": QStyle.StandardPixmap.SP_FileIcon,
            "open": QStyle.StandardPixmap.SP_DialogOpenButton,
            "save": QStyle.StandardPixmap.SP_DialogSaveButton,
            "import": QStyle.StandardPixmap.SP_ArrowDown,
            "import_g1": QStyle.StandardPixmap.SP_DirOpenIcon,
            "export": QStyle.StandardPixmap.SP_DialogSaveButton,
            "undo": QStyle.StandardPixmap.SP_ArrowBack,
            "redo": QStyle.StandardPixmap.SP_ArrowForward,
            "split": QStyle.StandardPixmap.SP_ArrowRight,
            "delete": QStyle.StandardPixmap.SP_TrashIcon,
            "ripple": QStyle.StandardPixmap.SP_TrashIcon,
            "duplicate": QStyle.StandardPixmap.SP_FileDialogNewFolder,
            "assemble": QStyle.StandardPixmap.SP_DialogApplyButton,
            "crossfade": QStyle.StandardPixmap.SP_DialogApplyButton,
            "loop": QStyle.StandardPixmap.SP_BrowserReload,
        }
        for key, pixmap in icons.items():
            self.acts[key].setIcon(self.style().standardIcon(pixmap))

    def _build_ui(self):
        tb = QToolBar()
        tb.setObjectName("mainToolbar")
        tb.setIconSize(QSize(16, 16))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        tb.setMovable(False)
        tb.setFloatable(False)
        for k in ("new", "open", "save"):
            tb.addAction(self.acts[k])
        tb.addSeparator()
        for k in ("import", "import_g1"):
            tb.addAction(self.acts[k])
        add_btn = QToolButton()
        add_btn.setText("+ Piste")
        add_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogNewFolder))
        add_btn.setToolTip("Ajouter une piste")
        add_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        m = QMenu(add_btn)
        for kind in TrackKind:
            m.addAction(kind.label, lambda k=kind: self.add_track(k))
        add_btn.setMenu(m)
        tb.addWidget(add_btn)
        tb.addSeparator()
        for k in ("undo", "redo"):
            tb.addAction(self.acts[k])
        tb.addSeparator()
        for k in ("split", "delete", "duplicate", "assemble", "crossfade", "loop"):
            tb.addAction(self.acts[k])
        tb.addSeparator()
        export_button = QToolButton()
        export_button.setObjectName("primaryToolButton")
        export_button.setDefaultAction(self.acts["export"])
        export_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        tb.addWidget(export_button)
        for key in (
            "new", "open", "save", "import_g1", "undo", "redo", "split", "delete",
            "duplicate", "assemble", "crossfade", "loop",
        ):
            button = tb.widgetForAction(self.acts[key])
            if isinstance(button, QToolButton):
                button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)

        # --- zone timeline
        corner = QLabel("  Pistes")
        corner.setFixedSize(HEADER_W, RULER_H)
        corner.setStyleSheet("background:#1A1D22; color:#8C96A8;")
        self.ruler = Ruler(self)
        self.ruler.seek.connect(self.seek)
        self.canvas = TimelineCanvas(self)
        self.canvas.zoomRequested.connect(lambda f, t: self.zoom(f, t))
        self.tl_scroll = QScrollArea()
        self.tl_scroll.setWidget(self.canvas)
        self.tl_scroll.setWidgetResizable(False)
        self.tl_scroll.setMinimumWidth(0)
        self.tl_scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.tl_scroll.viewport().installEventFilter(self)
        self.headers = TrackHeaderColumn(self)
        self.hd_scroll = QScrollArea()
        self.hd_scroll.setWidget(self.headers)
        self.hd_scroll.setWidgetResizable(False)
        self.hd_scroll.setFixedWidth(HEADER_W)
        self.hd_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.hd_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tl_scroll.verticalScrollBar().valueChanged.connect(self.hd_scroll.verticalScrollBar().setValue)
        self.tl_scroll.horizontalScrollBar().valueChanged.connect(self.ruler.set_offset)
        grid = QGridLayout()
        grid.setSpacing(0)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(corner, 0, 0)
        grid.addWidget(self.ruler, 0, 1)
        grid.addWidget(self.hd_scroll, 1, 0)
        grid.addWidget(self.tl_scroll, 1, 1)

        # --- transport
        self.btn_home = QPushButton()
        self.btn_home.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaSkipBackward))
        self.btn_home.setToolTip("Revenir au début (Origine)")
        self.btn_home.setAccessibleName("Revenir au début")
        self.btn_home.setFixedWidth(40)
        self.btn_home.clicked.connect(self.go_start)
        self.btn_play = QPushButton("Lecture")
        self.btn_play.setObjectName("playButton")
        self.btn_play.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.btn_play.setToolTip("Lire ou mettre en pause (Espace)")
        self.btn_play.setAccessibleName("Lecture")
        self.btn_play.setMinimumWidth(110)
        self.btn_play.clicked.connect(self.play_pause)
        self.btn_pause = QPushButton()
        self.btn_pause.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPause))
        self.btn_pause.setToolTip("Mettre en pause")
        self.btn_pause.setAccessibleName("Pause")
        self.btn_pause.setFixedWidth(40)
        self.btn_pause.clicked.connect(self.pause)
        self.btn_stop = QPushButton()
        self.btn_stop.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaStop))
        self.btn_stop.setToolTip("Arrêter la lecture")
        self.btn_stop.setAccessibleName("Arrêt")
        self.btn_stop.setFixedWidth(40)
        self.btn_stop.clicked.connect(self.stop)
        for button in (self.btn_home, self.btn_play, self.btn_pause, self.btn_stop):
            button.setIconSize(QSize(18, 18))
            button.setMinimumHeight(36)
        self.time_label = QLabel()
        self.time_label.setObjectName("timeLabel")
        self.time_label.setFixedWidth(270)
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(5, 2000)
        self.zoom_slider.setFixedWidth(120)
        self.zoom_slider.setToolTip("Zoom (pixels par seconde) — Ctrl + molette sur la timeline")
        self.zoom_slider.valueChanged.connect(lambda v: self.set_zoom(float(v)))
        self.snap_box = QCheckBox("Aimantation")
        self.snap_box.setFixedWidth(130)
        self.snap_box.setChecked(True)
        self.snap_box.setToolTip("Coller les clips aux bords des autres clips et à la tête de lecture")
        self.snap_box.toggled.connect(lambda v: setattr(self, "snap_enabled", v))
        fit = QPushButton("Tout afficher")
        fit.setFixedWidth(120)
        fit.clicked.connect(self.zoom_fit)
        tr = QHBoxLayout()
        tr.setSpacing(6)
        for w in (self.btn_home, self.btn_play, self.btn_pause, self.btn_stop):
            tr.addWidget(w)
        tr.addSpacing(12)
        tr.addWidget(self.time_label)
        tr.addStretch(1)
        tr.addWidget(self.snap_box)
        tr.addWidget(QLabel("Zoom"))
        tr.addWidget(self.zoom_slider)
        tr.addWidget(fit)

        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addLayout(grid, 1)
        lv.addLayout(tr)

        # --- panneaux
        self.clip_panel = ClipPanel(self)
        self.mix_panel = MixPanel(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.clip_panel, "Clip")
        self.tabs.addTab(self.mix_panel, "Mixage")
        self.tabs.setDocumentMode(True)
        self.tabs.setMinimumWidth(300)
        split = QSplitter()
        split.setHandleWidth(5)
        split.addWidget(left)
        split.addWidget(self.tabs)
        split.setStretchFactor(0, 1)
        split.setSizes([1000, 330])

        # --- état
        self.status = QLabel("Prêt")
        self.status.setObjectName("statusMessage")
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setFixedWidth(220)
        self.progress.hide()
        self.cancel_btn = QPushButton("Annuler")
        self.cancel_btn.hide()
        self.cancel_btn.clicked.connect(self._cancel_job)
        st = QHBoxLayout()
        st.addWidget(self.status, 1)
        st.addWidget(self.progress)
        st.addWidget(self.cancel_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.addWidget(tb)
        root.addWidget(split, 1)
        root.addLayout(st)
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(int(self.pps))
        self.zoom_slider.blockSignals(False)

    def eventFilter(self, obj, ev):
        if obj is self.tl_scroll.viewport() and ev.type() == QEvent.Type.Resize:
            self.canvas.viewport_size = (ev.size().width(), ev.size().height())
            self._update_geometry()
        return super().eventFilter(obj, ev)

    # ================================================================== rafraîchissement
    def _update_geometry(self):
        self.canvas.update_size()
        self.headers.setFixedHeight(self.canvas.height())
        self.ruler.update()

    def refresh(self, rebuild: bool = True):
        if rebuild:
            self.headers.rebuild()
        self._update_geometry()
        self.canvas.update()
        self.clip_panel.refresh()
        self.mix_panel.refresh()
        self._update_time()
        self._update_actions()

    def _update_actions(self):
        has_sel = self.selected_clip_id is not None
        for k in ("split", "delete", "ripple", "duplicate", "crossfade"):
            self.acts[k].setEnabled(has_sel)
        self.acts["undo"].setEnabled(bool(self._undo))
        self.acts["redo"].setEnabled(bool(self._redo))
        self.acts["undo"].setToolTip(f"Annuler : {self._undo[-1][0]}" if self._undo else "Annuler")

    def _update_time(self):
        self.time_label.setText(f"{fmt_time(self.playhead)}/{fmt_time(self.project.duration)}")

    def message(self, text: str, error: bool = False):
        self.status.setText(text)
        self.status.setStyleSheet("color:#ff6b6b;" if error else "")
        (log.warning if error else log.info)(text)

    def _error(self, text: str):
        self.message(text, error=True)
        self._notify("AudioVision — Mixage", text, QMessageBox.Icon.Warning)

    def _notify(self, title: str, text: str, icon=QMessageBox.Icon.Information):
        """Boîte d'information non bloquante (n'interrompt pas l'application hôte)."""
        box = QMessageBox(icon, title, text, QMessageBox.StandardButton.Ok, self)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.setModal(False)
        box.show()
        return box

    def _set_dirty(self, d: bool):
        if d != self.dirty:
            self.dirty = d
            self.dirtyChanged.emit(d)
        self.titleChanged.emit(self.window_title())

    def window_title(self) -> str:
        name = Path(self.project.path).name if self.project.path else self.project.name
        return f"{'*' if self.dirty else ''}{name} — AudioVision Studio · Montage et mixage"

    # ================================================================== annulation
    def checkpoint(self, label: str, coalesce: str | None = None):
        """Mémorise l'état avant une modification (Ctrl+Z).

        ``coalesce`` regroupe les modifications successives d'un même réglage
        (ex. glisser un curseur de volume) en une seule étape d'annulation.
        """
        now = time.monotonic()
        if coalesce and self._coalesce[0] == coalesce and now - self._coalesce[1] < 1.5:
            self._coalesce = (coalesce, now)
            return
        self._coalesce = (coalesce, now)
        self._undo.append((label, self.project.to_dict()))
        del self._undo[:-MAX_UNDO]
        self._redo.clear()

    def _restore(self, d: dict):
        path = self.project.path
        self.project = Project.from_dict(d)
        self.project.path = path
        self.library.ensure_format(self.project.sample_rate, self.project.channels)
        ids = {c.id for _, c in self.project.iter_clips()}
        if self.selected_clip_id not in ids:
            self.selected_clip_id = None
        if self.current_track_id not in {t.id for t in self.project.tracks}:
            self.current_track_id = self.project.tracks[0].id if self.project.tracks else None
        self._coalesce = (None, 0.0)
        self.notify_changed()

    def undo(self):
        if not self._undo:
            return
        label, state = self._undo.pop()
        self._redo.append((label, self.project.to_dict()))
        self._restore(state)
        self.message(f"Annulé : {label}")

    def redo(self):
        if not self._redo:
            return
        label, state = self._redo.pop()
        self._undo.append((label, self.project.to_dict()))
        self._restore(state)
        self.message(f"Rétabli : {label}")

    def notify_changed(self, rebuild: bool = True):
        """À appeler après toute modification du projet."""
        self._set_dirty(True)
        self.refresh(rebuild=rebuild)
        self.projectChanged.emit()
        if self.player.state == "playing":
            self._rerender.start()

    def live_edit(self):
        """Modification en cours de glisser (sans reconstruire l'interface)."""
        self.canvas.update()
        self.clip_panel.refresh()
        self._update_time()

    # ================================================================== projet
    def current_project(self) -> Project:
        return self.project

    def set_project(self, project: Project):
        self.stop()
        self.project = project
        self.library.ensure_format(project.sample_rate, project.channels)
        self._undo.clear()
        self._redo.clear()
        self._render_cache = None
        self.selected_clip_id = None
        self.current_track_id = project.tracks[0].id if project.tracks else None
        self.playhead = 0.0
        self._preload_sources()
        self.refresh(rebuild=True)
        self.zoom_fit()
        self._set_dirty(False)

    def _preload_sources(self):
        """Charge les sources en arrière-plan (formes d'onde) sans bloquer l'interface."""
        paths = sorted({c.source for _, c in self.project.iter_clips()})
        if not paths:
            return

        def job(progress, cancel):
            errors = []
            for i, p in enumerate(paths):
                if cancel.is_set():
                    break
                progress(i / len(paths), f"Chargement de {Path(p).name}")
                try:
                    self.library.get(p)
                except MixageError as exc:
                    errors.append(str(exc))
            return errors

        self._run_job(job, "Chargement des fichiers", lambda errs: (
            self.refresh(rebuild=False),
            self._error("Certains fichiers sont introuvables :\n" + "\n".join(errs)) if errs else
            self.message("Fichiers chargés")))

    def maybe_save(self) -> bool:
        if not self.dirty or not any(t.clips for t in self.project.tracks):
            return True
        r = QMessageBox.question(self, "Projet modifié", "Enregistrer les modifications du projet ?",
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                                 QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Save:
            return self.save()
        return r == QMessageBox.StandardButton.Discard

    def new_project(self):
        if self.maybe_save():
            self.set_project(api.create_project())
            self.message("Nouveau projet")

    def _default_dir(self) -> str:
        if self.project.path:
            return str(Path(self.project.path).parent)
        return str(self.workspace) if self.workspace else str(Path.home())

    def open_project_dialog(self):
        if not self.maybe_save():
            return
        f, _ = QFileDialog.getOpenFileName(self, "Ouvrir un projet", self._default_dir(),
                                           f"Projet AudioVision (*{PROJECT_EXTENSION})")
        if f:
            self.load_project(f)

    def load_project(self, path: str | Path):
        try:
            self.set_project(Project.load(path))
            self.message(f"Projet ouvert : {Path(path).name}")
        except MixageError as exc:
            self._error(str(exc))

    def save(self) -> bool:
        if not self.project.path:
            return self.save_as()
        try:
            self.project.save()
            self._set_dirty(False)
            self.message(f"Projet enregistré : {self.project.path}")
            return True
        except (MixageError, OSError) as exc:
            self._error(f"Enregistrement impossible : {exc}")
            return False

    def save_as(self) -> bool:
        f, _ = QFileDialog.getSaveFileName(self, "Enregistrer le projet",
                                           str(Path(self._default_dir()) / "projet.avproj"),
                                           f"Projet AudioVision (*{PROJECT_EXTENSION})")
        if not f:
            return False
        self.project.path = f
        return self.save()

    # ================================================================== pistes / import
    def set_current_track(self, track_id: str | None):
        if track_id != self.current_track_id:
            self.current_track_id = track_id
            self.headers.refresh_selection()
            self.canvas.update()

    def add_track(self, kind: TrackKind = TrackKind.AUTRE):
        self.checkpoint("Ajouter une piste")
        n = sum(1 for t in self.project.tracks if t.kind == kind)
        t = self.project.add_track(kind.label + (f" {n + 1}" if n else ""), kind,
                                   volume_db=-8.0 if kind == TrackKind.MUSIQUE else
                                   (-14.0 if kind == TrackKind.AMBIANCE else 0.0))
        self.current_track_id = t.id
        self.notify_changed()

    def remove_track(self, track_id: str):
        try:
            t = self.project.track(track_id)
        except MixageError:
            return
        if t.clips and QMessageBox.question(
                self, "Supprimer la piste", f"Supprimer la piste « {t.name} » et ses {len(t.clips)} clip(s) ?"
        ) != QMessageBox.StandardButton.Yes:
            return
        self.checkpoint("Supprimer la piste")
        self.project.remove_track(track_id)
        if self.selected_clip_id and self.selected_clip_id in {c.id for c in t.clips}:
            self.selected_clip_id = None
        self.current_track_id = self.project.tracks[0].id if self.project.tracks else None
        self.notify_changed()

    def import_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Importer des fichiers audio", self._default_dir(), AUDIO_FILTER)
        if files:
            ti = next((i for i, t in enumerate(self.project.tracks) if t.id == self.current_track_id), None)
            self.import_files_at(files, ti, None)

    def import_files_at(self, paths: list[str], track_index: int | None, at: float | None):
        """Importe des fichiers (chargement en arrière-plan) puis les place bout à bout."""
        def job(progress, cancel):
            for i, p in enumerate(paths):
                if cancel.is_set():
                    return None
                progress(i / len(paths), f"Lecture de {Path(p).name}")
                self.library.get(p)
            return paths

        def done(res):
            if not res:
                return
            self.checkpoint("Importer des fichiers")
            tracks = self.project.tracks
            if track_index is not None and 0 <= track_index < len(tracks):
                track = tracks[track_index]
            else:
                kind = guess_kind(paths[0])
                track = self.project.add_track(Path(paths[0]).stem, kind,
                                               volume_db=-8.0 if kind == TrackKind.MUSIQUE else 0.0)
            clips = []
            for i, p in enumerate(paths):
                clips.append(editing.add_clip(self.project, track, p, self.library,
                                              start=at if i == 0 else None))
            self.current_track_id = track.id
            self.selected_clip_id = clips[-1].id
            self.notify_changed()
            self.message(f"{len(clips)} fichier(s) importé(s) sur « {track.name} »")

        self._run_job(job, "Import", done)

    def import_group1(self, payload):
        """Importe les pistes du groupe 1 (manifeste, dossier, liste de WAV...)."""
        def job(progress, cancel):
            specs = specs_from_group1(payload)
            warnings = validate_specs(specs)
            for i, s in enumerate(specs):
                progress(i / len(specs), f"Lecture de {Path(s.path).name}")
                self.library.get(s.path)
            return warnings

        def done(warnings):
            self.checkpoint("Importer les pistes du groupe 1")
            try:
                tracks = api.import_group1_tracks(self.project, payload, self.library)
            except MixageError as exc:
                self._error(str(exc))
                return
            self.notify_changed()
            msg = f"{len(tracks)} piste(s) vocale(s) importée(s) depuis le module de traitement vocal"
            self.message(msg)
            if warnings:
                self._notify("Import groupe 1", msg + "\n\nAvertissements :\n" + "\n".join(warnings))

        self._run_job(job, "Import groupe 1", done)

    def import_group1_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Pistes du module de traitement vocal (groupe 1)", self._default_dir(),
            "Manifeste groupe 1 (*.json);;Fichiers WAV (*.wav)")
        if not files:
            return
        payload = files[0] if len(files) == 1 and files[0].lower().endswith(".json") else files
        self.import_group1(payload)

    # ================================================================== édition
    def select_clip(self, clip_id: str | None):
        if clip_id != self.selected_clip_id:
            self.selected_clip_id = clip_id
            if clip_id:
                try:
                    t, _ = self.project.find_clip(clip_id)
                    self.set_current_track(t.id)
                except MixageError:
                    pass
            self.canvas.update()
            self.clip_panel.refresh()
            self._update_actions()

    def focus_clip_panel(self):
        self.tabs.setCurrentWidget(self.clip_panel)

    def _selected(self):
        if not self.selected_clip_id:
            return None, None
        try:
            return self.project.find_clip(self.selected_clip_id)
        except MixageError:
            return None, None

    def split_selected(self):
        track, clip = self._selected()
        if clip is None:
            # pas de sélection : clip sous la tête de lecture sur la piste courante
            t = next((t for t in self.project.tracks if t.id == self.current_track_id), None)
            clip = next((c for c in (t.clips if t else []) if c.start < self.playhead < c.end), None)
            if clip is None:
                self.message("Placez la tête de lecture sur un clip pour le couper.", error=True)
                return
        if not (clip.start < self.playhead < clip.end):
            self.message("La tête de lecture doit être à l'intérieur du clip pour couper.", error=True)
            return
        self.checkpoint("Couper le clip")
        try:
            _, right = editing.split_clip(self.project, clip.id, self.playhead)
        except MixageError as exc:
            self._undo.pop()
            self._error(str(exc))
            return
        self.selected_clip_id = right.id
        self.notify_changed(rebuild=False)

    def delete_selected(self, ripple: bool = False):
        _, clip = self._selected()
        if clip is None:
            return
        self.checkpoint("Supprimer le clip")
        editing.delete_clip(self.project, clip.id, ripple=ripple)
        self.selected_clip_id = None
        self.notify_changed(rebuild=False)

    def duplicate_selected(self):
        _, clip = self._selected()
        if clip is None:
            return
        self.checkpoint("Dupliquer le clip")
        new = editing.duplicate_clip(self.project, clip.id)
        self.selected_clip_id = new.id
        self.notify_changed(rebuild=False)

    def assemble_current_track(self):
        t = next((t for t in self.project.tracks if t.id == self.current_track_id), None)
        if t is None or not t.clips:
            self.message("Sélectionnez une piste contenant des clips.", error=True)
            return
        self.checkpoint("Assembler la piste")
        first = min(c.start for c in t.clips)
        editing.assemble(self.project, t.id, start=first)
        self.notify_changed(rebuild=False)
        self.message(f"« {t.name} » : {len(t.clips)} clip(s) assemblé(s) bout à bout")

    def crossfade_selected(self):
        track, clip = self._selected()
        if clip is None:
            return
        nxt = [c for c in track.sorted_clips() if c.start > clip.start and c.id != clip.id]
        if not nxt:
            self.message("Aucun clip après celui-ci sur la même piste.", error=True)
            return
        dur, ok = QInputDialog.getDouble(self, "Fondu enchaîné", "Durée de la transition (s) :", 0.5, 0.01, 30, 2)
        if not ok:
            return
        self.checkpoint("Fondu enchaîné")
        try:
            editing.crossfade(self.project, clip.id, nxt[0].id, dur)
        except MixageError as exc:
            self._undo.pop()
            self._error(str(exc))
            return
        self.notify_changed(rebuild=False)

    def open_loop_dialog(self):
        track, _ = self._selected()
        tid = track.id if track is not None and not track.kind.is_voice else None
        if tid is None:
            tid = next((t.id for t in self.project.tracks if t.kind == TrackKind.MUSIQUE and t.clips), None)
        if not any(t.clips and not t.kind.is_voice for t in self.project.tracks):
            self._error("Importez d'abord une musique sur une piste « Musique » ou « Ambiance ».")
            return
        dlg = MusicLoopDialog(self, self, tid)
        if dlg.exec() != MusicLoopDialog.DialogCode.Accepted:
            return
        v = dlg.values()
        if not v:
            return
        self.checkpoint("Boucler la musique")
        try:
            tid = v.pop("track_id")
            clip = editing.fit_music_to_voices(self.project, tid, **v)
        except MixageError as exc:
            self._undo.pop()
            self._error(str(exc))
            return
        self.selected_clip_id = clip.id
        self.notify_changed(rebuild=False)

    def show_clip_menu(self, clip_id: str, global_pos, t: float):
        m = QMenu(self)
        m.addAction("Couper ici", lambda: (self.seek(t), self.split_selected()))
        m.addAction(self.acts["duplicate"])
        m.addAction(self.acts["crossfade"])
        m.addSeparator()
        for label, fi, fo in (("Fondu entrant 0,5 s", 0.5, None), ("Fondu sortant 0,5 s", None, 0.5),
                              ("Fondus entrant + sortant 1 s", 1.0, 1.0), ("Retirer les fondus", 0.0, 0.0)):
            m.addAction(label, lambda fi=fi, fo=fo: self._quick_fade(clip_id, fi, fo))
        m.addSeparator()
        m.addAction(self.acts["loop"])
        m.addAction("Propriétés…", self.focus_clip_panel)
        m.addSeparator()
        m.addAction(self.acts["delete"])
        m.addAction(self.acts["ripple"])
        m.exec(global_pos)

    def _quick_fade(self, clip_id, fi, fo):
        self.checkpoint("Fondu")
        editing.set_fades(self.project, clip_id, fi, fo)
        self.notify_changed(rebuild=False)

    # ================================================================== zoom
    def set_zoom(self, pps: float, anchor: float | None = None):
        pps = float(max(5.0, min(2000.0, pps)))
        hbar = self.tl_scroll.horizontalScrollBar()
        if anchor is None:
            anchor = (hbar.value() + self.tl_scroll.viewport().width() / 2) / self.pps
        screen_x = anchor * self.pps - hbar.value()
        self.pps = pps
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(int(pps))
        self.zoom_slider.blockSignals(False)
        self._update_geometry()
        hbar.setValue(int(anchor * pps - screen_x))
        self.canvas.update()

    def zoom(self, factor: float, anchor: float | None = None):
        self.set_zoom(self.pps * factor, anchor)

    def zoom_fit(self):
        d = max(5.0, self.project.duration + 2)
        w = max(200, self.tl_scroll.viewport().width() - 20)
        self.set_zoom(w / d, 0)
        self.tl_scroll.horizontalScrollBar().setValue(0)

    # ================================================================== lecture
    def _project_key(self) -> str:
        return json.dumps(self.project.to_dict(), sort_keys=True)

    def seek(self, t: float):
        was_playing = self.player.state == "playing"
        self.playhead = max(0.0, t)
        if was_playing:
            self.start_playback(self.playhead)
        elif self.player.state == "paused":
            self.player.stop(emit=False)
            self._on_play_state("stopped")
        self.canvas.update()
        self.ruler.update()
        self._update_time()

    def go_start(self):
        self.seek(0.0)
        self.tl_scroll.horizontalScrollBar().setValue(0)

    def play_pause(self):
        st = self.player.state
        if st == "playing":
            self.pause()
        elif st == "paused" and self._render_cache and self._render_cache[0] == self._project_key():
            self.player.resume()
        else:
            self.start_playback(self.playhead)

    def pause(self):
        if self.player.state == "playing":
            self.player.pause()

    def stop(self):
        self._rerender.stop()
        if self._render_worker is not None:
            self._render_worker.cancel()
        if self.player.state != "stopped":
            self.player.stop()
            self.playhead = self._play_start
            self.canvas.update()
            self.ruler.update()
            self._update_time()

    def start_playback(self, pos: float):
        if not any(t.clips for t in self.project.tracks):
            self.message("Le projet est vide.", error=True)
            return
        if not AudioPlayer.available():
            self._error("Aucune sortie audio n'est disponible : la pré-écoute est impossible "
                        "(l'export reste possible).")
            return
        key = self._project_key()
        self._play_start = pos
        if self._render_cache and self._render_cache[0] == key:
            self.player.play(self._render_cache[1], self.project.sample_rate, pos)
            return
        snapshot = self.project.clone()
        lib = self.library
        if self._render_worker is not None:
            self._render_worker.cancel()

        def job(progress, cancel):
            audio, _ = render_project(snapshot, lib, progress, cancel)
            return key, audio

        def done(res):
            k, audio = res
            self._render_cache = (k, audio)
            self.player.play(audio, snapshot.sample_rate, pos)

        self._render_worker = self._run_job(job, "Préparation de la pré-écoute", done, exclusive=False)

    def _restart_playback_after_edit(self):
        if self.player.state == "playing":
            self.start_playback(self.player.position())

    def _on_play_pos(self, t: float):
        self.playhead = t
        self.canvas.update()
        self.ruler.update()
        self._update_time()
        # défilement automatique pour suivre la tête de lecture
        hbar = self.tl_scroll.horizontalScrollBar()
        x = t * self.pps
        vw = self.tl_scroll.viewport().width()
        if x > hbar.value() + vw - 40 or x < hbar.value():
            hbar.setValue(int(x - 60))

    def _on_play_state(self, st: str):
        self.btn_play.setText("⏸  Pause" if st == "playing" else "▶  Lecture")
        self.acts["play"].setText(self.btn_play.text())

    # ================================================================== export
    def export_dialog(self):
        if not any(t.clips for t in self.project.tracks):
            self._error("Le projet est vide : ajoutez des fichiers audio avant d'exporter.")
            return
        base = Path(self.project.path).parent if self.project.path else (self.workspace or Path.home())
        name = (Path(self.project.path).stem if self.project.path else "mixage") + "_mix.wav"
        dlg = ExportDialog(self, str(Path(base) / "exports" / name))
        if dlg.exec() != ExportDialog.DialogCode.Accepted:
            return
        self.export_mix(**dlg.values())

    def export_mix(self, output: str, format: str | None = None, **kwargs):
        """Exporte le mixage en arrière-plan ; émet ``mixExported`` et ``exportResult`` à la fin."""
        snapshot = self.project.clone()
        lib = self.library

        def job(progress, cancel):
            return api.mix_project(snapshot, output, format=format, progress=progress, cancel=cancel,
                                   library=lib, **kwargs)

        def done(res):
            files = [res.path] + res.other_paths
            msg = (f"Export terminé : {', '.join(Path(f).name for f in files)} — {res.duration:.2f} s, "
                   f"{res.sample_rate} Hz, crête {res.peak_dbfs:.1f} dBFS")
            self.message(msg)
            self._notify("Export terminé", msg + f"\n\nDossier : {Path(res.path).parent}")
            self.mixExported.emit(res.path)
            self.exportResult.emit(res.to_dict())

        self._run_job(job, "Export du mixage", done)

    # ================================================================== tâches de fond
    def _run_job(self, fn, label: str, on_success, exclusive: bool = True) -> Worker:
        if exclusive and self._job is not None and self._job.isRunning():
            self.message("Un traitement est déjà en cours…", error=True)
            return self._job
        w = Worker(fn, self)
        self.progress.setValue(0)
        self.progress.show()
        self.cancel_btn.show()
        self.message(label + "…")

        def finish():
            if self._job is w:
                self._job = None
            if not (self._job and self._job.isRunning()) and not (
                    self._render_worker and self._render_worker is not w and self._render_worker.isRunning()):
                self.progress.hide()
                self.cancel_btn.hide()
            if self._render_worker is w:
                self._render_worker = None
            w.deleteLater()

        w.progress.connect(lambda f, m: (self.progress.setValue(int(f * 1000)), self.status.setText(m)))
        w.succeeded.connect(on_success)
        w.failed.connect(self._error)
        w.cancelled.connect(lambda: self.message(f"{label} : annulé"))
        w.finished.connect(finish)
        if exclusive:
            self._job = w
        w.start()
        return w

    def _cancel_job(self):
        for w in (self._job, self._render_worker):
            if w is not None:
                w.cancel()

    def shutdown(self):
        """À appeler avant de fermer (arrête la lecture et attend les tâches)."""
        self.player.stop(emit=False)
        for w in (self._job, self._render_worker):
            if w is not None and w.isRunning():
                w.cancel()
                w.wait(3000)
