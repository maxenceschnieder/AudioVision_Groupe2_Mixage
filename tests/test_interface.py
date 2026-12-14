"""Tests de l'interface graphique (exécutés sans écran : QT_QPA_PLATFORM=offscreen)."""

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from conftest import tone  # noqa: E402
from module_mixage.core.models import TrackKind  # noqa: E402
from module_mixage.gui.timeline import TITLE_H, TRACK_H  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_lancement_transmet_un_projet_absent_pour_afficher_erreur(monkeypatch, app, tmp_path):
    from module_mixage.gui import app as app_module

    opened = []

    class FakeWindow:
        def __init__(self, project_path):
            opened.append(project_path)

        def show(self):
            pass

    monkeypatch.setattr(app_module, "MainWindow", FakeWindow)
    monkeypatch.setattr(app_module, "setup_logging", lambda: None)
    monkeypatch.setattr(QApplication, "exec", lambda self: 0)
    missing = str(tmp_path / "absent.avproj")

    assert app_module.run_gui(missing) == 0
    assert opened == [missing]


def _wait(app, cond, timeout=20):
    t0 = time.time()
    while not cond() and time.time() - t0 < timeout:
        app.processEvents()
        time.sleep(0.01)
    assert cond(), "délai dépassé"


@pytest.fixture
def editor(app, make_wav):
    from module_mixage.integration.group3_adapter import create_editor_widget
    ed = create_editor_widget()
    ed.resize(1300, 700)
    ed.show()
    files = [make_wav("a.wav", tone(220, 2.0, amp=0.4)), make_wav("b.wav", tone(330, 1.0, amp=0.4))]
    ed.import_files_at(files, 0, 0.0)
    _wait(app, lambda: sum(len(t.clips) for t in ed.project.tracks) == 2)
    ed.set_zoom(100.0, 0)
    app.processEvents()
    yield ed
    ed.dirty = False
    ed.shutdown()
    ed.close()


def test_import_place_les_clips_bout_a_bout(editor):
    t = editor.project.tracks[0]
    a, b = t.sorted_clips()
    assert a.start == 0.0 and b.start == pytest.approx(2.0)
    assert editor.headers.headers[0].name.text() == t.name


def test_glisser_un_clip_et_annuler(app, editor):
    t = editor.project.tracks[0]
    b = t.sorted_clips()[1]
    y = TRACK_H // 2 + 10
    start = QPoint(int(b.start * editor.pps) + 40, y)
    end = QPoint(start.x() + 150, y + TRACK_H)        # +1,5 s et piste suivante
    c = editor.canvas
    QTest.mousePress(c, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
    for i in range(1, 11):
        QTest.mouseMove(c, start + (end - start) * (i / 10))
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
    moved = editor.project.find_clip(b.id)
    assert moved[0].id == editor.project.tracks[1].id
    assert moved[1].start == pytest.approx(3.5, abs=0.02)
    editor.undo()
    tr, back = editor.project.find_clip(b.id)
    assert tr.id == editor.project.tracks[0].id and back.start == pytest.approx(2.0)


def test_poignee_de_fondu(app, editor):
    a = editor.project.tracks[0].sorted_clips()[0]
    y = 4 + TITLE_H // 2
    p0 = QPoint(1, y)
    c = editor.canvas
    QTest.mousePress(c, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p0)
    for x in range(1, 51, 5):
        QTest.mouseMove(c, QPoint(x, y))
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(51, y))
    assert editor.project.find_clip(a.id)[1].fade_in == pytest.approx(0.5, abs=0.05)


def test_couper_au_clavier_et_assembler(app, editor):
    a = editor.project.tracks[0].sorted_clips()[0]
    editor.select_clip(a.id)
    editor.seek(1.0)
    editor.canvas.setFocus()
    editor.split_selected()
    t = editor.project.tracks[0]
    assert len(t.clips) == 3
    # on supprime le milieu sans refermer, puis on réassemble
    mid = [c for c in t.sorted_clips()][1]
    editor.select_clip(mid.id)
    editor.delete_selected()
    editor.set_current_track(t.id)
    editor.assemble_current_track()
    clips = editor.project.tracks[0].sorted_clips()
    assert clips[1].start == pytest.approx(clips[0].end)


def test_export_depuis_l_interface(app, editor, tmp_path):
    got = []
    editor.mixExported.connect(got.append)
    editor.export_mix(str(tmp_path / "ui.wav"), "wav")
    _wait(app, lambda: got)
    assert got[0].endswith("ui.wav") and os.path.exists(got[0])


def test_ajout_suppression_piste(app, editor):
    n = len(editor.project.tracks)
    editor.add_track(TrackKind.AMBIANCE)
    assert len(editor.project.tracks) == n + 1 and len(editor.headers.headers) == n + 1
    editor.remove_track(editor.project.tracks[-1].id)
    assert len(editor.project.tracks) == n


def test_apply_theme_rend_l_application_hote_coherente(app):
    """Groupe 3 : un seul appel applique le thème sombre à toute l'application."""
    from PySide6.QtGui import QPalette

    from module_mixage.gui.theme import STYLESHEET
    from module_mixage.integration.group3_adapter import apply_theme, module_info

    ancienne_feuille, ancienne_palette = app.styleSheet(), app.palette()
    try:
        assert apply_theme(app, "QTabBar::tab { padding: 6px; }") is app
        assert app.styleSheet().startswith(STYLESHEET)
        assert app.styleSheet().endswith("QTabBar::tab { padding: 6px; }")
        assert app.palette().color(QPalette.ColorRole.Window).name() == "#171b22"
        apply_theme(app)  # deuxième appel : même résultat, sans accumulation
        assert app.styleSheet() == STYLESHEET
        assert "theme" in module_info()["entry_points"]
    finally:
        app.setStyleSheet(ancienne_feuille)
        app.setPalette(ancienne_palette)
