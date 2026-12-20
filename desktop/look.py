"""The desktop app's look, from the PSL site: colors, stylesheet, fonts, headings, error messages and mana symbols."""
import html
import re
from pathlib import Path
from string import Template

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (QAccessible, QAccessibleAnnouncementEvent, QColor, QFont, QFontDatabase, QPainter, QPalette,
                           QPen)
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QStyle, QStyleOptionButton, QWidget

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
    "notice_fill": "rgba(201, 163, 95, 12%)",
    "done": "#cfe6d2",  # a finished step's check mark
    "track": "#2a201a",  # the empty part of a progress bar
    "mana_text": "#151515",
    "mana_line": "rgba(21, 21, 21, 42%)",
}
MANA = {"W": "#f2e7b7", "U": "#9dc7da", "B": "#c2b5a4", "R": "#d08a6a", "G": "#9fc28b", "C": "#cbc4b6"}
MANA_NAMES = {"W": "white", "U": "blue", "B": "black", "R": "red", "G": "green", "C": "colorless", "S": "snow",
              "P": "2 life"}

# A widget picks a variant with setProperty("look", ...): "panel", "main" (the gold button), "back" (a button without a
# box), "secondary", "small" or "column" (text), "done", "active" or "current" (a build step), "underlined" or
# "overlined", a part of the chat, or a heading's place.
# Text colors that aren't here come from the palette in apply().
STYLESHEET = Template("""
QWidget { font-family: "Segoe UI"; font-size: 14px; }
QMainWindow, QDialog {
    background: qradialgradient(cx: 0.18, cy: 0.12, radius: 0.6, fx: 0.18, fy: 0.12,
                                stop: 0 $glow, stop: 1 $background);
}
QFrame[look="panel"] { background: $panel; border: 1px solid $strong_line; border-radius: 14px; }
QFrame[look="panel"]:focus { border: 2px solid $focus; }
QFrame[look="underlined"] { border: 0; border-bottom: 1px solid $thin_line; }
QFrame[look="overlined"] { border: 0; border-top: 1px solid $thin_line; }
QLabel[look="secondary"] { color: $secondary; }
QLabel[look="small"] { min-height: 16px; color: $secondary; font-size: 12px; }
QLabel[look="column"] { min-height: 16px; color: $secondary; font-size: 12px; font-weight: 600; }
QLabel[look="done"] { color: $done; }
QLabel[look="active"] { color: $gold; }
QLabel[look="current"] { font-weight: 600; }
Heading { font-family: Cinzel; font-size: 20px; font-weight: 700; letter-spacing: 0.03em; }
Heading[look="page"] { font-size: 26px; }
Heading[look="matchup"] { font-size: 22px; }
Heading[look="message"] { font-size: 16px; font-weight: 600; }
Heading[look="number"] { color: $gold; font-size: 56px; }
Heading[look="group"] { color: $gold; font-size: 14px; font-weight: 600; }
Heading[look="side"] { color: $gold; font-size: 13px; font-weight: 600; }
ErrorLabel {
    background: $error_fill; border: 1px solid $error_line; border-radius: 8px; padding: 12px 14px 12px 42px;
}
NoticeLabel { background: $notice_fill; border-color: $strong_line; }
ErrorLabel:focus { border: 2px solid $focus; padding: 11px 13px 11px 41px; }

Heading[look="chat"] { font-size: 14px; font-weight: 600; }
QLabel[look="claude"] { color: $secondary; font-size: 12px; font-weight: 600; }
QTextEdit { border: 0; background: transparent; }
QFrame[look="question"] { border: 1px solid $thin_line; border-radius: 10px; background: $track; }
QFrame[look="problem"] { border: 1px solid $error_line; border-radius: 8px; background: $error_fill; }
QFrame[look="problem"] ErrorLabel { padding-bottom: 2px; border: 0; background: transparent; font-weight: 600; }
QScrollArea[look="history"] { border: 2px solid transparent; border-radius: 6px; background: transparent; }
QScrollArea[look="history"]:focus { border-color: $focus; }

QListWidget { padding: 10px 8px; }
QListWidget:focus { padding: 9px 7px; }
QListWidget, QTableWidget { outline: 0; }  /* the selected row has its own mark */
QTableWidget { selection-background-color: $selected; }  /* a cell's own background would go on top of it */
QListWidget::item { border: 1px solid transparent; border-radius: 6px; }
QTableWidget::item { padding: 0 12px; border: 0; border-bottom: 1px solid $thin_line; }
QListWidget::item:selected { border-color: $gold; background: $selected; color: $bright_gold; }
QTableWidget::item:selected { background: none; color: $bright_gold; }
QHeaderView { background: transparent; }
QHeaderView::section {
    padding: 6px 12px; border: 0; border-bottom: 1px solid $thin_line; background: transparent;
    color: $secondary; font-size: 12px; font-weight: 600;
}
QScrollArea[look="panel"] > #qt_scrollarea_viewport > QWidget,
QScrollArea[look="history"] > #qt_scrollarea_viewport > QWidget { background: transparent; }
QProgressBar { min-height: 8px; max-height: 8px; border: 0; border-radius: 4px; background: $track; }
QProgressBar::chunk { border-radius: 4px; background: $gold; }
QProgressBar[maximum="0"]::chunk { width: 120px; }  /* the moving part of one without an end */

QPlainTextEdit { padding: 6px 10px; border: 1px solid $thin_line; border-radius: 6px; background: $field; }
QPlainTextEdit:focus { border: 2px solid $focus; padding: 5px 9px; }
QPlainTextEdit:disabled { background: $button; }
QLineEdit, QComboBox, QSpinBox, QPushButton {
    min-height: 24px; padding: 5px 10px; border: 1px solid $thin_line; border-radius: 6px; background: $field;
}
QSpinBox { max-height: 24px; }  /* its own idea of its height is a bit more than the other fields' */
QComboBox QLineEdit, QSpinBox QLineEdit { min-height: 0; padding: 0; border: 0; background: transparent; }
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
QPushButton[look="back"] {
    padding: 0 10px 4px; border-color: transparent; background: transparent; font-family: "Segoe UI"; font-size: 22px;
}
QLineEdit:read-only { color: $secondary; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border: 2px solid $focus; padding: 4px 9px; }
QRadioButton, QCheckBox { spacing: 10px; padding: 2px 4px 2px 0; border: 2px solid transparent; border-radius: 6px; }
QRadioButton:focus, QCheckBox:focus { border-color: $focus; }
QRadioButton::indicator, QCheckBox::indicator {
    width: 14px; height: 14px; border: 2px solid $secondary; border-radius: 9px; background: $field;
}
QCheckBox::indicator { border-radius: 4px; }
QRadioButton::indicator:checked { width: 8px; height: 8px; border: 5px solid $gold; }
QCheckBox::indicator:checked { border-color: $gold; background: $gold; }
QRadioButton::indicator:checked:disabled { border-color: $secondary; }
QCheckBox::indicator:checked:disabled { border-color: $secondary; background: $secondary; }
QPushButton:focus { border: 2px solid $focus; padding: 4px 13px; }
QPushButton[look="main"]:focus { border-color: $focus; outline: 1px solid $on_gold; }
QPushButton[look="back"]:focus { border-color: $focus; padding: 0 9px 4px; }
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


def plain_label(text, look=None):
    """A label that wraps and shows its text as plain characters, never as markup."""
    label = QLabel(text, wordWrap=True, textFormat=Qt.TextFormat.PlainText)
    label.setProperty("look", look)
    return label


def announce(widget, text):
    """Have a screen reader say the text."""
    QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(widget, text))


class ErrorLabel(QLabel):
    """An error message in a red box with an icon."""
    ICON = "error_icon"

    def __init__(self, text="", **options):
        super().__init__(text, textFormat=Qt.TextFormat.PlainText, **options)

    def show_error(self, text):
        self.setText(text)
        self.setVisible(bool(text))
        if text:
            announce(self, text)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(COLORS[self.ICON]), 1.5, c=Qt.PenCapStyle.RoundCap, j=Qt.PenJoinStyle.RoundJoin))
        painter.translate(15, 15)
        self.draw_icon(painter)

    def draw_icon(self, painter):
        painter.drawEllipse(QPointF(8, 8), 6.3, 6.3)
        painter.drawLine(QPointF(8, 4.8), QPointF(8, 8.8))
        painter.drawPoint(QPointF(8, 11.2))


class NoticeLabel(ErrorLabel):
    """Something to take care of first, in a gold box with a warning triangle."""
    ICON = "bright_gold"

    def draw_icon(self, painter):
        painter.drawPolygon([QPointF(8, 2.2), QPointF(14.5, 13.5), QPointF(1.5, 13.5)])
        painter.drawLine(QPointF(8, 6.5), QPointF(8, 9.7))
        painter.drawPoint(QPointF(8, 11.8))


class CheckBox(QCheckBox):
    """A check box that draws its check mark, because the stylesheet could only take that from an image file."""

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.isChecked():
            option = QStyleOptionButton()
            self.initStyleOption(option)
            box = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(COLORS["on_gold"]), 2, c=Qt.PenCapStyle.RoundCap, j=Qt.PenJoinStyle.RoundJoin))
            painter.translate(box.topLeft())
            painter.drawPolyline([QPointF(4.5, 9.5), QPointF(7.5, 12.5), QPointF(13.5, 5.5)])


def mana_symbol(symbol):
    """A mana symbol as a lettered circle: W, U, B, R or G in its color, and anything else as colorless.
    A long one, like the hybrid W/U, is wider."""
    label = QLabel(symbol, alignment=Qt.AlignmentFlag.AlignCenter, textFormat=Qt.TextFormat.PlainText)
    label.setProperty("look", "mana")
    label.setStyleSheet(f"background: {MANA.get(symbol, MANA['C'])}")
    label.setAccessibleName(" or ".join(MANA_NAMES.get(part, part) for part in symbol.split("/")))
    label.ensurePolished()  # so the width below is the stylesheet's font's
    label.setFixedSize(max(20, label.fontMetrics().horizontalAdvance(symbol) + 6), 20)
    return label


class ManaCost(QWidget):
    """The symbols of a mana cost like "{3}{W}{W}", or "{1}{R} // {1}{U}" for a split card."""

    def __init__(self, cost):
        super().__init__()
        layout = QHBoxLayout(self, spacing=2)
        layout.setContentsMargins(0, 0, 0, 0)
        for symbol in re.findall(r"(?<=\{)[^{}]+|//", cost):
            label = plain_label("//") if symbol == "//" else mana_symbol(symbol)
            if symbol == "//":
                label.setAccessibleName("or")
            layout.addWidget(label)
        self.setAccessibleName(", ".join(label.accessibleName() for label in self.findChildren(QLabel)))
