"""The desktop app's look, from the PSL site: colors, stylesheet, fonts, headings, error messages and mana symbols."""
import html
import re
from pathlib import Path
from string import Template

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPalette, QPen
from PySide6.QtWidgets import QLabel

FONTS = Path(__file__).parent / "fonts"

# Every color in the app is in these two tables.
COLORS = {
    "background": "#0d0b0a",
    "glow": "#2d2414",  # the glow's center: rgb(214, 168, 73) at 16% on the background
    "bar": "rgba(13, 11, 10, 85%)",  # the menu bar, and the button bar of a dialog
    "panel": "#18120f",
    "field": "#120e0b",
    "button": "#211914",
    "text": "#f4e6c8",
    "secondary": "#bfa77a",
    "gold": "#c9a35f",
    "bright_gold": "#dfbd79",
    "on_gold": "#0d0b0a",
    "selected": "rgba(201, 163, 95, 18%)",
    "thin_line": "rgba(201, 163, 95, 24%)",
    "strong_line": "rgba(201, 163, 95, 42%)",
    "focus": "#f0c56e",
    "error_fill": "rgba(135, 59, 44, 28%)",
    "error_line": "rgba(210, 106, 75, 60%)",
    "error_icon": "#ec9a80",
    "mana_text": "#151515",
    "mana_line": "rgba(21, 21, 21, 42%)",
}
MANA = {"W": "#f2e7b7", "U": "#9dc7da", "B": "#c2b5a4", "R": "#d08a6a", "G": "#9fc28b", "C": "#cbc4b6"}

# A widget picks a variant with setProperty("look", ...): "panel", "main" (the gold button) or "secondary" (text).
# Text colors that aren't here come from the palette in apply().
STYLESHEET = Template("""
QWidget { font-family: "Segoe UI"; font-size: 14px; }
QMainWindow, QDialog {
    background: qradialgradient(cx: 0.18, cy: 0.12, radius: 0.6, fx: 0.18, fy: 0.12,
                                stop: 0 $glow, stop: 1 $background);
}
QFrame[look="panel"] { background: $panel; border: 1px solid $strong_line; border-radius: 14px; }
QLabel[look="secondary"] { color: $secondary; }
Heading { font-family: Cinzel; font-size: 20px; font-weight: 700; letter-spacing: 0.03em; }
ErrorLabel {
    background: $error_fill; border: 1px solid $error_line; border-radius: 8px; padding: 12px 14px 12px 42px;
}

QLineEdit, QComboBox, QPushButton {
    min-height: 24px; padding: 5px 10px; border: 1px solid $thin_line; border-radius: 6px; background: $field;
}
QComboBox QLineEdit { min-height: 0; padding: 0; border: 0; background: transparent; }
QComboBox { combobox-popup: 0; }  /* a plain list: Fusion's popup menu would ignore the colors below */
QComboBox QAbstractItemView {
    background: $field; border: 1px solid $strong_line; outline: 0;
    selection-background-color: $selected; selection-color: $bright_gold;
}
QPushButton {
    padding: 5px 14px; border-color: $strong_line; background: $button;
    font-family: Cinzel; font-size: 13px; font-weight: 600; letter-spacing: 0.03em;
}
QPushButton[look="main"]:enabled { border-color: $gold; background: $gold; color: $on_gold; }
QLineEdit:focus, QComboBox:focus { border: 2px solid $focus; padding: 4px 9px; }
QPushButton:focus { border: 2px solid $focus; padding: 4px 13px; }
QPushButton[look="main"]:focus { border-color: $focus; outline: 1px solid $on_gold; }
QDialogButtonBox { background: $bar; border-top: 1px solid $thin_line; dialogbuttonbox-buttons-have-icons: 0; }

QTabWidget::pane { border: 0; }
QTabBar { font-size: 15px; qproperty-drawBase: 0; }
QTabBar::tab {
    margin-right: 6px; padding: 14px 6px 11px; border: 2px solid transparent; border-bottom: 3px solid transparent;
}
QTabBar::tab:selected { border-bottom-color: $gold; color: $bright_gold; }
QTabBar::tab:focus { border-color: $focus; }

QMenuBar { background: $bar; padding: 2px 8px; }
QMenuBar::item { padding: 4px 9px; border: 1px solid transparent; border-radius: 4px; }
QMenu { background: $panel; border: 1px solid $strong_line; padding: 4px; }
QMenu::item { padding: 6px 24px 6px 10px; border: 1px solid transparent; border-radius: 4px; }
QMenuBar::item:selected, QMenu::item:selected {
    background: $selected; border-color: $gold; color: $bright_gold;
}

QLabel[look="mana"] {
    border: 1px solid $mana_line; border-radius: 10px; color: $mana_text; font-size: 12px; font-weight: 700;
}
""").substitute(COLORS)


def apply(app):
    """Give the app its look. A font that can't load isn't an error: Qt then uses a system font."""
    for file in FONTS.glob("*.ttf"):
        QFontDatabase.addApplicationFont(str(file))
    app.setStyle("Fusion")  # the same on every platform, where the native one would draw its own focus marks
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)  # also gives the windows a dark title bar
    palette, role = QPalette(), QPalette.ColorRole
    for each, color in ((role.Window, "background"), (role.Base, "field"), (role.Button, "button"),
                        (role.WindowText, "text"), (role.Text, "text"), (role.ButtonText, "text"),
                        (role.PlaceholderText, "secondary"), (role.Link, "bright_gold"),
                        (role.Highlight, "gold"), (role.HighlightedText, "on_gold")):
        palette.setColor(each, QColor(COLORS[color]))
    for each in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, each, QColor(COLORS["secondary"]))  # also in a field's menu
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET)


class Heading(QLabel):
    """A heading in Cinzel. Its digits are Cormorant Garamond's, because Cinzel's 1 looks like an I."""

    def __init__(self, text):
        super().__init__(textFormat=Qt.TextFormat.RichText)
        font = self.font()
        font.setFeature(QFont.Tag("lnum"), 1)  # Cormorant's usual digits are only as tall as an x
        self.setFont(font)
        self.setText(text)

    def setText(self, text):
        # Escaped, because a heading can hold a name the user typed or Claude wrote.
        # quote=False, because the code for a quote has digits in it.
        super().setText(re.sub("[0-9]+", r"""<span style="font-family: 'Cormorant Garamond'">\g<0></span>""",
                               html.escape(text, quote=False)))


class ErrorLabel(QLabel):
    """An error message in a red box with an icon."""

    def __init__(self):
        super().__init__(textFormat=Qt.TextFormat.PlainText)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(COLORS["error_icon"]), 1.5, c=Qt.PenCapStyle.RoundCap))
        painter.translate(15, 15)
        painter.drawEllipse(QPointF(8, 8), 6.3, 6.3)
        painter.drawLine(QPointF(8, 4.8), QPointF(8, 8.8))
        painter.drawPoint(QPointF(8, 11.2))


def mana_symbol(symbol):
    """A mana symbol as a lettered circle: W, U, B, R or G in its color, and a number or C as colorless."""
    label = QLabel(symbol, alignment=Qt.AlignmentFlag.AlignCenter, textFormat=Qt.TextFormat.PlainText)
    label.setProperty("look", "mana")
    label.setStyleSheet(f"background: {MANA.get(symbol, MANA['C'])}")
    label.setFixedSize(20, 20)
    return label
