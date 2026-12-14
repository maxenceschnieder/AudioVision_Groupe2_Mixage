"""Couleurs et feuille de style de l'éditeur (thème sombre, lisible).

La timeline dessine ses couleurs directement (``QPainter``) : elle est toujours
sombre. Pour que l'éditeur reste cohérent une fois inséré dans l'application du
groupe 3, toute l'application doit utiliser ce thème : appeler
:func:`apply_theme` une seule fois, juste après la création de ``QApplication``.
"""

from PySide6.QtGui import QColor, QPalette

from ..core.models import TrackKind

KIND_COLORS = {
    TrackKind.VOIX_PRINCIPALE: QColor("#4FC3F7"),
    TrackKind.VOIX_SECONDAIRE: QColor("#81C784"),
    TrackKind.MUSIQUE: QColor("#FFB74D"),
    TrackKind.AMBIANCE: QColor("#BA68C8"),
    TrackKind.AUTRE: QColor("#90A4AE"),
}

BG = QColor("#171B22")
LANE_A = QColor("#202630")
LANE_B = QColor("#1C222B")
GRID = QColor("#303946")
GRID_STRONG = QColor("#465261")
TEXT = QColor("#E4EAF2")
TEXT_DIM = QColor("#A2ADBC")
PLAYHEAD = QColor("#FF7185")
SELECTION = QColor("#F4FAFF")

STYLESHEET = """
QWidget { background: #171B22; color: #E4EAF2; font-size: 10pt; }
QMainWindow, QDialog { background: #171B22; }
QToolBar#mainToolbar {
    background: #1D232C; border: 1px solid #2A323D; border-radius: 7px;
    spacing: 5px; padding: 5px;
}
QToolBar::separator { background: #3A4553; width: 1px; margin: 4px 3px; }
QToolButton { padding: 6px 9px; border: 1px solid transparent; border-radius: 5px; }
QToolButton:hover { background: #2A3441; border-color: #3A4858; }
QToolButton:pressed, QToolButton:checked { background: #354456; color: #FFFFFF; }
QToolButton#primaryToolButton {
    background: #237A9A; color: #FFFFFF; border: 1px solid #3296B9;
    border-radius: 5px; padding: 6px 13px; font-weight: 600;
}
QToolButton#primaryToolButton:hover { background: #2B8EAF; border-color: #62C3DF; }
QToolButton#primaryToolButton:pressed { background: #1C637D; }
QPushButton {
    background: #252D38; border: 1px solid #3A4654; border-radius: 5px;
    padding: 6px 11px; min-height: 18px;
}
QPushButton:hover { background: #303B49; border-color: #526174; }
QPushButton:pressed { background: #202833; }
QPushButton:checked { background: #316984; border-color: #4F9AB4; color: #FFFFFF; }
QPushButton:disabled { background: #20252D; border-color: #2C333D; color: #6D7888; }
QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox {
    background: #202630; border: 1px solid #3A4654; border-radius: 5px;
    padding: 4px 7px; selection-background-color: #277E9B;
}
QLineEdit:hover, QDoubleSpinBox:hover, QSpinBox:hover, QComboBox:hover { border-color: #59697B; }
QLineEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus, QComboBox:focus {
    border: 1px solid #55B5D2;
}
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: #202630; border: 1px solid #465363;
    selection-background-color: #2B6177; outline: 0;
}
QCheckBox, QRadioButton { spacing: 7px; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 15px; height: 15px; border: 1px solid #596778; border-radius: 4px;
    background: #202630;
}
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: #68C1DB; }
QCheckBox::indicator:checked, QRadioButton::indicator:checked {
    background: #2585A3; border-color: #55B5D2;
}
QRadioButton::indicator { border-radius: 8px; }
QGroupBox {
    background: #1B2028; border: 1px solid #303A47; border-radius: 7px;
    margin-top: 13px; padding: 10px 8px 8px;
}
QGroupBox::title {
    subcontrol-origin: margin; left: 10px; padding: 0 5px;
    color: #8FD5E8; font-weight: 600;
}
QTabWidget::pane { background: #171B22; border: 1px solid #303A47; border-radius: 0 0 6px 6px; }
QTabBar::tab {
    background: #1D232C; color: #A2ADBC; border: 1px solid #303A47;
    padding: 7px 15px; min-width: 44px;
}
QTabBar::tab:hover { color: #E4EAF2; background: #252D38; }
QTabBar::tab:selected {
    background: #252D38; color: #8FD5E8;
    border-bottom: 2px solid #49A9C6; font-weight: 600;
}
QSlider::groove:horizontal { height: 5px; background: #35404D; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #347F98; border-radius: 2px; }
QSlider::handle:horizontal {
    width: 13px; margin: -5px 0; background: #8FD5E8;
    border: 2px solid #1B2028; border-radius: 7px;
}
QSlider::handle:horizontal:hover { background: #C0F1FC; }
QProgressBar {
    background: #202630; border: 1px solid #3A4654; border-radius: 5px;
    text-align: center; height: 15px; color: #E4EAF2;
}
QProgressBar::chunk { background: #2585A3; border-radius: 4px; }
QPushButton#playButton {
    background: #237A9A; color: #FFFFFF; border: 1px solid #3296B9;
    font-weight: 600; padding-left: 15px; padding-right: 15px;
}
QPushButton#playButton:hover { background: #2B8EAF; border-color: #62C3DF; }
QPushButton#playButton:pressed { background: #1C637D; }
QScrollBar:horizontal, QScrollBar:vertical { background: #171B22; border: none; }
QScrollBar:vertical { width: 11px; margin: 2px; }
QScrollBar:horizontal { height: 11px; margin: 2px; }
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {
    background: #3B4654; border-radius: 5px; min-height: 24px; min-width: 24px;
}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover { background: #586779; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QSplitter::handle { background: #242B35; }
QSplitter::handle:hover { background: #3B7185; }
QMenuBar { background: #171B22; border-bottom: 1px solid #2A323D; }
QMenuBar::item { background: transparent; padding: 6px 10px; }
QMenuBar::item:selected { background: #2A3441; border-radius: 4px; }
QMenu {
    background: #202630; border: 1px solid #3A4654;
    padding: 4px; border-radius: 5px;
}
QMenu::item { padding: 6px 26px 6px 10px; border-radius: 3px; }
QMenu::item:selected { background: #2B6177; color: #FFFFFF; }
QMenu::separator { height: 1px; background: #3A4654; margin: 4px 6px; }
QToolTip {
    background: #26313D; color: #F2F6FB; border: 1px solid #526174;
    padding: 5px 7px; border-radius: 4px;
}
QStatusBar { background: #1D232C; border-top: 1px solid #2A323D; }
QLabel#timeLabel {
    background: #202630; border: 1px solid #303A47; border-radius: 5px;
    padding: 4px 8px; font-family: Consolas, 'DejaVu Sans Mono', monospace;
    font-size: 10pt; color: #8FD5E8;
}
QLabel#statusMessage { color: #A2ADBC; padding: 3px 6px; }
QFrame#trackHeader { background: #202630; border-bottom: 1px solid #303A47; }
QFrame#trackHeader[selected="true"] { background: #293542; }
"""


def dark_palette() -> QPalette:
    """Palette sombre assortie à :data:`STYLESHEET`.

    Elle s'applique aux éléments que la feuille de style ne couvre pas
    (boîtes de dialogue Qt, menus contextuels, info-bulles du système).
    """
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: "#171B22",
        QPalette.ColorRole.WindowText: "#E4EAF2",
        QPalette.ColorRole.Base: "#202630",
        QPalette.ColorRole.AlternateBase: "#1C222B",
        QPalette.ColorRole.ToolTipBase: "#26313D",
        QPalette.ColorRole.ToolTipText: "#F2F6FB",
        QPalette.ColorRole.Text: "#E4EAF2",
        QPalette.ColorRole.Button: "#252D38",
        QPalette.ColorRole.ButtonText: "#E4EAF2",
        QPalette.ColorRole.BrightText: "#FF7185",
        QPalette.ColorRole.Highlight: "#277E9B",
        QPalette.ColorRole.HighlightedText: "#FFFFFF",
        QPalette.ColorRole.Link: "#55B5D2",
        QPalette.ColorRole.PlaceholderText: "#6D7888",
    }
    for role, color in roles.items():
        pal.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor("#6D7888"))
    return pal


def apply_theme(app=None, extra_stylesheet: str = ""):
    """Applique le thème sombre du module à toute l'application.

    :param app: instance de ``QApplication`` (par défaut ``QApplication.instance()``).
    :param extra_stylesheet: règles ajoutées après celles du module, pour les
        widgets propres à l'application hôte (onglets du groupe 3, par exemple).
    :returns: l'application, pour pouvoir chaîner les appels.

    La fonction peut être appelée plusieurs fois : le résultat est le même.
    """
    from PySide6.QtWidgets import QApplication

    app = app or QApplication.instance()
    if app is None:
        raise RuntimeError("apply_theme() doit être appelée après la création de QApplication.")
    app.setStyle("Fusion")
    app.setPalette(dark_palette())
    app.setStyleSheet(STYLESHEET + ("\n" + extra_stylesheet if extra_stylesheet else ""))
    return app
