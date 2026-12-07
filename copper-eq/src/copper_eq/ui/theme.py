"""Dark, hardware-inspired theme: colour tokens, fonts and the global stylesheet.

Everything visual in Copper EQ pulls its colours from :data:`COLORS` so the
graph, widgets and stylesheet stay in sync.
"""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

COLORS: dict[str, str] = {
    # monochrome, slightly blue-cooled metal
    "bg": "#0E1013",
    "surface": "#15181D",
    "surface_alt": "#1B1F25",
    "surface_high": "#22272E",
    "border": "#2C323A",
    "border_strong": "#3B434E",
    "text": "#E9E7E4",
    "text_dim": "#98A0A8",
    "text_faint": "#697077",
    # muted copper accent
    "accent": "#C8813F",
    "accent_bright": "#E5A05C",
    "accent_dim": "#7E5228",
    "ok": "#5FBF8F",
    "warn": "#DDB24A",
    "danger": "#DC5A4C",
    # graph
    "grid": "#242A32",
    "grid_major": "#333B45",
    "curve": "#E5A05C",
    "curve_fill": "#3A2C1D",
    "spectrum_pre": "#4E7FA6",
    "spectrum_post": "#8A6BAE",
    "band": "#D8D5D0",
    "band_active": "#E5A05C",
    "band_selected": "#FFF2E2",
    "axis": "#7A828B",
}

FONT_UI = '"Inter", "Cantarell", "Noto Sans", "DejaVu Sans", sans-serif'
FONT_MONO = '"JetBrains Mono", "DejaVu Sans Mono", monospace'

#: Small caps-ish label used for section headers and readouts.
LABEL_POINT_SIZE = 10


def qcolor(name: str, alpha: int | None = None) -> QColor:
    """Look a token up as a :class:`QColor` (optionally with alpha)."""
    color = QColor(COLORS[name])
    if alpha is not None:
        color.setAlpha(alpha)
    return color


def app_font() -> QFont:
    font = QFont()
    font.setFamilies(["Inter", "Cantarell", "Noto Sans", "DejaVu Sans"])
    font.setPointSize(10)
    return font


def stylesheet() -> str:
    """The global QSS.  Deliberately flat: surfaces, hairlines, one accent."""
    c = COLORS
    return f"""
    * {{
        outline: none;
    }}
    QWidget {{
        background-color: {c["bg"]};
        color: {c["text"]};
        font-family: {FONT_UI};
        font-size: 10pt;
    }}
    QMainWindow, QDialog {{
        background-color: {c["bg"]};
    }}
    QToolTip {{
        background-color: {c["surface_high"]};
        color: {c["text"]};
        border: 1px solid {c["border_strong"]};
        padding: 4px 6px;
    }}
    QFrame#Card {{
        background-color: {c["surface"]};
        border: 1px solid {c["border"]};
        border-radius: 8px;
    }}
    QLabel#CardTitle {{
        color: {c["text_dim"]};
        font-size: 8pt;
        font-weight: 600;
        letter-spacing: 1.2px;
        text-transform: uppercase;
    }}
    QLabel#Readout {{
        color: {c["text"]};
        font-family: {FONT_MONO};
        font-size: 9pt;
    }}
    QLabel#Value {{
        color: {c["accent_bright"]};
        font-family: {FONT_MONO};
        font-size: 9pt;
    }}
    QLabel#Dim {{
        color: {c["text_faint"]};
        font-size: 9pt;
    }}
    QLabel#Heading {{
        color: {c["text"]};
        font-size: 15pt;
        font-weight: 600;
    }}
    QLabel#SubHeading {{
        color: {c["text_dim"]};
        font-size: 9pt;
    }}
    QPushButton, QToolButton {{
        background-color: {c["surface_alt"]};
        color: {c["text"]};
        border: 1px solid {c["border"]};
        border-radius: 5px;
        padding: 5px 12px;
    }}
    QPushButton:hover, QToolButton:hover {{
        background-color: {c["surface_high"]};
        border-color: {c["border_strong"]};
    }}
    QPushButton:pressed, QToolButton:pressed {{
        background-color: {c["border"]};
    }}
    QPushButton:checked, QToolButton:checked {{
        background-color: {c["accent_dim"]};
        border-color: {c["accent"]};
        color: {c["text"]};
    }}
    QPushButton:disabled, QToolButton:disabled {{
        color: {c["text_faint"]};
        background-color: {c["surface"]};
    }}
    QPushButton#Primary {{
        background-color: {c["accent_dim"]};
        border-color: {c["accent"]};
        font-weight: 600;
    }}
    QPushButton#Primary:hover {{
        background-color: {c["accent"]};
        color: {c["bg"]};
    }}
    QPushButton#Danger {{
        background-color: transparent;
        border-color: {c["danger"]};
        color: {c["danger"]};
        font-weight: 600;
    }}
    QPushButton#Danger:hover {{
        background-color: {c["danger"]};
        color: {c["bg"]};
    }}
    QPushButton#Ghost {{
        background-color: transparent;
        border: 1px solid transparent;
        color: {c["text_dim"]};
        padding: 4px 8px;
    }}
    QPushButton#Ghost:hover {{
        color: {c["text"]};
        border-color: {c["border"]};
    }}
    QComboBox {{
        background-color: {c["surface_alt"]};
        border: 1px solid {c["border"]};
        border-radius: 5px;
        padding: 4px 10px;
        min-height: 20px;
    }}
    QComboBox:hover {{
        border-color: {c["border_strong"]};
    }}
    QComboBox::drop-down {{
        border: none;
        width: 18px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {c["surface_alt"]};
        border: 1px solid {c["border_strong"]};
        selection-background-color: {c["accent_dim"]};
        selection-color: {c["text"]};
        padding: 2px;
    }}
    QLineEdit, QSpinBox, QDoubleSpinBox {{
        background-color: {c["surface_alt"]};
        border: 1px solid {c["border"]};
        border-radius: 5px;
        padding: 4px 8px;
        selection-background-color: {c["accent_dim"]};
    }}
    QLineEdit:focus, QSpinBox:focus {{
        border-color: {c["accent"]};
    }}
    QMenu {{
        background-color: {c["surface_alt"]};
        border: 1px solid {c["border_strong"]};
        padding: 4px;
    }}
    QMenu::item {{
        padding: 6px 24px 6px 14px;
        border-radius: 4px;
    }}
    QMenu::item:selected {{
        background-color: {c["accent_dim"]};
        color: {c["text"]};
    }}
    QMenu::separator {{
        height: 1px;
        background: {c["border"]};
        margin: 4px 8px;
    }}
    QScrollArea, QScrollArea > QWidget > QWidget {{
        background-color: transparent;
        border: none;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {c["border_strong"]};
        border-radius: 4px;
        min-height: 24px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {c["text_faint"]};
    }}
    QScrollBar::add-line, QScrollBar::sub-line {{
        height: 0;
        width: 0;
    }}
    QSplitter::handle {{
        background-color: {c["border"]};
    }}
    QCheckBox::indicator {{
        width: 14px;
        height: 14px;
        border-radius: 3px;
        border: 1px solid {c["border_strong"]};
        background: {c["surface_alt"]};
    }}
    QCheckBox::indicator:checked {{
        background: {c["accent"]};
        border-color: {c["accent"]};
    }}
    """


def apply_theme(app: QApplication) -> None:
    """Apply the palette, font and stylesheet to *app*."""
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, qcolor("bg"))
    palette.setColor(QPalette.ColorRole.WindowText, qcolor("text"))
    palette.setColor(QPalette.ColorRole.Base, qcolor("surface"))
    palette.setColor(QPalette.ColorRole.AlternateBase, qcolor("surface_alt"))
    palette.setColor(QPalette.ColorRole.Text, qcolor("text"))
    palette.setColor(QPalette.ColorRole.Button, qcolor("surface_alt"))
    palette.setColor(QPalette.ColorRole.ButtonText, qcolor("text"))
    palette.setColor(QPalette.ColorRole.Highlight, qcolor("accent_dim"))
    palette.setColor(QPalette.ColorRole.HighlightedText, qcolor("text"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, qcolor("surface_high"))
    palette.setColor(QPalette.ColorRole.ToolTipText, qcolor("text"))
    app.setPalette(palette)
    app.setFont(app_font())
    app.setStyleSheet(stylesheet())
