"""Tests for the desktop app's look. They run offscreen, on throwaway settings, and skip without PySide6."""
import os
import re
import runpy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # before any Qt import: no test may open a real window

try:
    from PySide6.QtCore import QPoint, QSettings, Qt
    from PySide6.QtGui import QAccessible, QColor, QFontDatabase, QFontInfo, QPalette, QTextDocument
    from PySide6.QtWidgets import (QApplication, QComboBox, QDialogButtonBox, QLabel, QLineEdit, QListWidget,
                                   QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QTableWidget,
                                   QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":  # a broken install must fail, not skip
        raise
    raise unittest.SkipTest("PySide6 isn't installed")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import look, window as desktop_window  # noqa: E402

# The design's colors, written out again so that a changed color fails here.
BACKGROUND, PANEL, FIELD, BUTTON = "#0d0b0a", "#18120f", "#120e0b", "#211914"
TEXT, SECONDARY, GOLD, BRIGHT_GOLD, ON_GOLD = "#f4e6c8", "#bfa77a", "#c9a35f", "#dfbd79", "#0d0b0a"
FOCUS, ERROR_ICON = "#f0c56e", "#ec9a80"
MANA = {"W": "#f2e7b7", "U": "#9dc7da", "B": "#c2b5a4", "R": "#d08a6a", "G": "#9fc28b", "3": "#cbc4b6", "C": "#cbc4b6"}
OK, CANCEL = QDialogButtonBox.StandardButton.Ok, QDialogButtonBox.StandardButton.Cancel


class FailingSettings(QSettings):
    """A store that takes the values but reports that they couldn't be written."""

    def status(self):
        return QSettings.Status.AccessError


def rgb(color):
    return QColor(color).getRgb()[:3]


def blend(color, alpha, behind):
    return tuple(round(a * alpha + b * (1 - alpha)) for a, b in zip(rgb(color), behind))


def flatten(color, behind):
    """A color of the stylesheet as it looks on top of another one."""
    parts = re.fullmatch(r"rgba\((\d+), (\d+), (\d+), (\d+)%\)", color)
    if not parts:
        return rgb(color)
    *channels, percent = map(int, parts.groups())
    return blend(QColor(*channels), percent / 100, behind)


def contrast(one, other):
    """The WCAG contrast ratio."""
    def luminance(channels):
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (c / 255 for c in channels)]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    dark, light = sorted((luminance(one), luminance(other)))
    return (light + 0.05) / (dark + 0.05)


def whole_scale():
    """At a display scale like 1.25, Qt blends thin lines with the colors beside them, so those aren't exact."""
    return app.devicePixelRatio().is_integer()


def setUpModule():
    global app  # Qt needs the one QApplication to stay alive
    app = QApplication.instance() or QApplication([])
    look.apply(app)


class LookTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.settings_class = QSettings

    def open_window(self):
        window = desktop_window.MainWindow(
            lambda: self.settings_class(str(self.dir / "settings.ini"), QSettings.Format.IniFormat))
        self.addCleanup(window.close)
        window.show()
        app.processEvents()
        return window

    def open_dialog(self):
        self.open_window().settings_action.trigger()
        dialog = app.activeModalWidget()
        self.addCleanup(dialog.close)
        app.processEvents()
        return dialog

    def show_widgets(self, *widgets):
        """Show the widgets in a plain window."""
        page = QWidget()
        layout = QVBoxLayout(page)
        for widget in widgets:
            layout.addWidget(widget)
        self.addCleanup(page.close)
        page.show()
        app.processEvents()
        return page

    def color_at(self, widget, x, y):
        """The color on screen. Negative positions count from the widget's right and bottom edges."""
        point = widget.mapTo(widget.window(), QPoint(x % widget.width(), y % widget.height()))
        image = widget.window().grab().toImage()
        scale = image.devicePixelRatio()  # Windows' display scale: the image has that many pixels for each of Qt's
        return image.pixelColor(int((point.x() + 0.5) * scale), int((point.y() + 0.5) * scale)).getRgb()[:3]

    def colors_in(self, widget):
        image = widget.grab().toImage()
        return {image.pixelColor(x, y).getRgb()[:3] for x in range(image.width()) for y in range(image.height())}

    def assert_color(self, actual, expected, within=2):
        expected = rgb(expected) if isinstance(expected, str) else expected
        self.assertTrue(all(abs(a - b) <= within for a, b in zip(actual, expected)), f"{actual} is not {expected}")

    def assert_line(self, actual, color, alpha, behind):
        """A see-through border. Qt fills only half of the space under it, so the color is a little off."""
        if whole_scale():
            self.assert_color(actual, blend(color, alpha, rgb(behind)), within=8)
        else:
            self.assertGreater(actual[0], rgb(behind)[0] + 5)  # still brighter than the space it encloses

    def button(self, dialog, which):
        return dialog.findChild(QDialogButtonBox).button(which)

    def test_python_m_desktop_applies_the_look(self):
        settings = QSettings(str(self.dir / "settings.ini"), QSettings.Format.IniFormat)
        fake_app = mock.Mock(**{"exec.side_effect": lambda: app.closeAllWindows() or 0})
        with mock.patch("PySide6.QtWidgets.QApplication", return_value=fake_app), \
                mock.patch("PySide6.QtCore.QSettings", return_value=settings), self.assertRaises(SystemExit):
            runpy.run_module("desktop", run_name="__main__")
        fake_app.setStyleSheet.assert_called_once_with(app.styleSheet())

    # Fonts

    def test_the_app_uses_the_stylesheet_and_the_bundled_fonts(self):
        families = {}

        def add_font(path):
            font_id = QFontDatabase.addApplicationFont(path)
            families[Path(path).name] = QFontDatabase.applicationFontFamilies(font_id)  # none if it didn't load
            return font_id
        # Asks for each file's own families: the same fonts could also be installed on this computer.
        with mock.patch.object(look, "QFontDatabase", mock.Mock(**{"addApplicationFont.side_effect": add_font})):
            look.apply(app)
        self.assertEqual(sorted(families), ["Cinzel.ttf", "CormorantGaramond.ttf"])
        self.assertIn("Cinzel", families["Cinzel.ttf"])
        self.assertIn("Cormorant Garamond", families["CormorantGaramond.ttf"])
        dialog = self.open_dialog()
        self.assertTrue(app.styleSheet())
        for widget in (*dialog.findChildren(QPushButton), *dialog.findChildren(look.Heading)):
            self.assertEqual(QFontInfo(widget.font()).family(), "Cinzel")
        for widget in (dialog.forge_jar, dialog.model, dialog.api_key):
            self.assertEqual(widget.font().family(), "Segoe UI")  # asked for: it may not be installed
        self.assertEqual([heading.text() for heading in dialog.findChildren(look.Heading)], ["Settings"])

    def test_a_font_that_cannot_load_still_shows_the_text(self):
        self.addCleanup(look.apply, app)
        broken, no_cormorant = self.dir / "broken", self.dir / "no Cormorant"
        broken.mkdir()
        for name in ("Cinzel.ttf", "CormorantGaramond.ttf"):
            (broken / name).write_bytes(b"not a font")
        no_cormorant.mkdir()
        shutil.copy(look.FONTS / "Cinzel.ttf", no_cormorant)
        for fonts in (broken, self.dir / "missing", no_cormorant):
            with self.subTest(fonts.name), mock.patch.object(look, "FONTS", fonts):
                QFontDatabase.removeAllApplicationFonts()
                look.apply(app)
                dialog, digits = self.open_dialog(), look.Heading("16")
                self.assertTrue(dialog.parent().isVisible() and dialog.isVisible())
                self.show_widgets(digits)
                for text in (dialog.findChild(look.Heading), self.button(dialog, CANCEL), digits):
                    self.assertGreaterEqual(contrast(max(self.colors_in(text)), rgb(BACKGROUND)), 4.5)

    def test_heading_digits_are_full_height_cormorant(self):
        heading = look.Heading("Week 16: 4 decks")
        document = QTextDocument()
        document.setHtml(heading.text())
        digits, block = "", document.begin()
        pieces = block.begin()
        while not pieces.atEnd():
            piece = pieces.fragment()
            if "Cormorant Garamond" in (piece.charFormat().fontFamilies() or []):
                digits += piece.text()
            pieces += 1
        self.assertEqual(digits, "164")

        def ink_height(text):
            label = look.Heading(text)
            self.show_widgets(label)
            image = label.grab().toImage()
            rows = [y for y in range(image.height())
                    if any(image.pixelColor(x, y).lightness() > 120 for x in range(image.width()))]
            return rows[-1] - rows[0] + 1
        self.assertGreaterEqual(ink_height("1"), ink_height("H") * 0.8)  # its usual 1 is only as tall as an x

    def test_heading_text_is_shown_as_plain_characters(self):
        text = """Me1 <b>W&U</b> "Flyers' &amp; &#49; <img src='x'>"""
        heading = look.Heading("Old")
        heading.setText(text)
        self.show_widgets(heading)
        self.assertEqual(QAccessible.queryAccessibleInterface(heading).text(QAccessible.Text.Name), text)

    # Colors

    def test_every_text_is_readable_on_every_surface(self):
        colors = look.COLORS
        surfaces = {name: rgb(colors[name]) for name in ("background", "glow", "panel", "field", "button")}
        surfaces |= {f"bar on {name}": flatten(colors["bar"], surfaces[name]) for name in ("background", "glow")}
        pairs = {(text, name): (rgb(colors[text]), behind)
                 for text in ("text", "secondary", "gold", "bright_gold") for name, behind in surfaces.items()}
        for name in ("background", "glow", "panel", "field"):
            selected = flatten(colors["selected"], surfaces[name])
            error = flatten(colors["error_fill"], surfaces[name])
            pairs["bright_gold", f"selected on {name}"] = rgb(colors["bright_gold"]), selected
            pairs["text", f"error on {name}"] = rgb(colors["text"]), error
            pairs["error_icon", f"error on {name}"] = rgb(colors["error_icon"]), error
            notice = flatten(colors["notice_fill"], surfaces[name])
            pairs["text", f"notice on {name}"] = rgb(colors["text"]), notice
            pairs["bright_gold", f"notice on {name}"] = rgb(colors["bright_gold"]), notice
        pairs["done", "panel"] = rgb(colors["done"]), surfaces["panel"]
        pairs["on_gold", "gold"] = rgb(colors["on_gold"]), rgb(colors["gold"])
        pairs |= {("mana_text", name): (rgb(colors["mana_text"]), rgb(color)) for name, color in look.MANA.items()}
        for names, (text, behind) in pairs.items():
            with self.subTest(names):
                self.assertGreaterEqual(contrast(text, behind), 4.5)
        self.assertEqual(app.palette().color(QPalette.ColorRole.PlaceholderText).getRgb()[:3], rgb(SECONDARY))

    def test_the_windows_have_the_designs_colors(self):
        window = self.open_window()
        panel = window.list.message
        dialog = self.open_dialog()
        ok, cancel = self.button(dialog, OK), self.button(dialog, CANCEL)
        for top in (window, dialog):
            self.assert_color(self.color_at(top, -2, top.height() // 2), BACKGROUND)
            glow = self.color_at(top, 10, top.height() // 4)
            self.assertGreater(glow[0], rgb(BACKGROUND)[0] + 10)
            self.assertGreater(glow[0], glow[2])  # gold, not gray
        self.assert_color(self.color_at(panel, panel.width() // 2, 5), PANEL)
        self.assert_line(self.color_at(panel, panel.width() // 2, 0), GOLD, 0.42, PANEL)
        self.assertNotEqual(self.color_at(panel, 1, 1), self.color_at(panel, panel.width() // 2, 5))  # rounded
        for field in (dialog.matchup_folder, dialog.model):
            self.assert_color(self.color_at(field, 20, 3), FIELD)
            self.assert_line(self.color_at(field, 20, -1), GOLD, 0.24, FIELD)
        for button in (cancel, dialog.forge_jar_browse):
            self.assert_color(self.color_at(button, 12, 4), BUTTON)
            self.assert_line(self.color_at(button, 12, 0), GOLD, 0.42, BUTTON)
            self.assertIn(rgb(TEXT), self.colors_in(button))
        self.assert_color(self.color_at(ok, 12, 4), GOLD)
        self.assert_color(min(self.colors_in(ok)), ON_GOLD)
        self.assertIn(rgb(SECONDARY), self.colors_in(dialog.api_key))
        self.assertIn(rgb(TEXT), self.colors_in(dialog.model.lineEdit()))

    def test_links_are_bright_gold(self):
        link = QLabel('<a href="x">HHHH</a>')
        self.show_widgets(link)
        self.assertIn(rgb(BRIGHT_GOLD), self.colors_in(link))

    def test_the_selected_tab_is_underlined_in_gold(self):
        tabs = QTabWidget()
        tabs.addTab(QWidget(), "Decks")
        tabs.addTab(QWidget(), "Test")
        page = self.show_widgets(tabs, QLineEdit())
        page.findChildren(QLineEdit)[-1].setFocus()
        bar = tabs.tabBar()
        selected, other = (self.color_at(bar, bar.tabRect(i).center().x(), bar.tabRect(i).bottom() - 1) for i in (0, 1))
        self.assert_color(selected, GOLD)
        self.assert_color(other, BACKGROUND)
        self.assertIn(rgb(BRIGHT_GOLD), self.colors_in(bar))

    def test_the_selected_list_entry_is_bright_gold(self):
        for editable in (True, False):
            with self.subTest(editable=editable):
                combo = QComboBox(editable=editable)
                combo.addItems(["HHHH", "HHHH"])
                self.show_widgets(combo)
                combo.showPopup()
                self.addCleanup(combo.hidePopup)
                app.processEvents()
                entries = combo.view().viewport()
                selected, other = (combo.view().visualRect(combo.model().index(row, 0)) for row in (0, 1))
                self.assert_color(self.color_at(entries, selected.right() - 5, selected.center().y()),
                                  blend(GOLD, 0.18, rgb(FIELD)))
                self.assert_color(self.color_at(entries, other.right() - 5, other.center().y()), FIELD)
                self.assert_color(max(self.colors_in(entries)), TEXT)
                self.assertTrue(any(max(abs(a - b) for a, b in zip(color, rgb(BRIGHT_GOLD))) <= 4
                                    for color in self.colors_in(entries)))

    def test_mana_symbols_are_lettered_circles(self):
        for symbol, color in MANA.items():
            with self.subTest(symbol):
                label = look.mana_symbol(symbol)
                self.show_widgets(label)
                self.assertEqual((label.text(), label.width(), label.height()), (symbol, 20, 20))
                self.assertGreaterEqual(label.width() - 2, label.fontMetrics().horizontalAdvance(symbol))
                self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)  # card data, never markup
                self.assert_color(self.color_at(label, 10, 2), color)
                self.assert_color(self.color_at(label, 0, 0), BACKGROUND)
                self.assertLess(max(min(self.colors_in(label))), 40)

    def test_mana_symbols_are_spoken_and_long_ones_fit(self):
        for symbol, spoken in (("W", "white"), ("C", "colorless"), ("3", "3"), ("X", "X"), ("16", "16"),
                               ("W/U", "white or blue"), ("2/R", "2 or red"), ("G/U/P", "green or blue or 2 life")):
            with self.subTest(symbol):
                label = look.mana_symbol(symbol)
                self.show_widgets(label)
                self.assertEqual(label.accessibleName(), spoken)
                self.assertGreaterEqual(label.width() - 2, label.fontMetrics().horizontalAdvance(symbol))
        cost = look.ManaCost("{3}{W}{W} // {X}{U}")
        self.assertEqual([label.text() for label in cost.findChildren(QLabel)], ["3", "W", "W", "//", "X", "U"])
        self.assertEqual(cost.accessibleName(), "3, white, white, or, X, blue")
        self.assertEqual(look.ManaCost("?").findChildren(QLabel), [])  # a card Scryfall doesn't know

    # Lists, tables and progress

    def test_the_selected_row_is_bright_gold_and_keeps_its_color_without_focus(self):
        table, rows = QTableWidget(2, 1), QListWidget()
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        for i in range(2):
            table.setItem(i, 0, QTableWidgetItem("HHHH"))
        rows.addItems(["HHHH", "HHHH"])
        other = QLineEdit()
        for view in (table, rows):
            view.setProperty("look", "panel")
        self.show_widgets(table, rows, other).activateWindow()
        for view in (table, rows):
            view.setCurrentIndex(view.model().index(0, 0))
            for focused in (view, other):
                with self.subTest(view=type(view).__name__, focused=focused is view):
                    focused.setFocus()
                    app.processEvents()
                    entries = view.viewport()
                    selected, plain = (view.visualRect(view.model().index(row, 0)) for row in (0, 1))
                    self.assert_color(self.color_at(entries, selected.right() - 8, selected.center().y()),
                                      blend(GOLD, 0.18, rgb(PANEL)))
                    self.assert_color(self.color_at(entries, plain.right() - 8, plain.center().y()), PANEL)
                    colors = self.colors_in(entries)
                    self.assertTrue(any(max(abs(a - b) for a, b in zip(color, rgb(BRIGHT_GOLD))) <= 4
                                        for color in colors))
                    self.assertIn(rgb(TEXT), colors)

    def test_the_space_in_a_scrolling_panel_has_the_panels_color(self):
        area = QScrollArea(widgetResizable=True)
        area.setProperty("look", "panel")
        area.setWidget(QWidget())
        self.show_widgets(area)
        self.assert_color(self.color_at(area, area.width() // 2, area.height() // 2), PANEL)

    def test_a_busy_progress_bar_is_gold_on_a_dark_track(self):
        bar = QProgressBar(maximum=0)
        self.show_widgets(bar)
        self.assertEqual(bar.height(), 8)
        colors = self.colors_in(bar)
        self.assertTrue(any(max(abs(a - b) for a, b in zip(color, rgb("#2a201a"))) <= 2 for color in colors), colors)
        self.assertEqual(bar.text(), "")

    # Controls

    def test_fields_and_buttons_are_36_pixels_tall(self):
        self.open_window()
        dialog = self.open_dialog()
        controls = [dialog.forge_jar, dialog.matchup_folder, dialog.model, *dialog.findChildren(QPushButton)]
        self.assertEqual([control.height() for control in controls], [36] * 7)

    def test_keyboard_focus_is_visible_on_every_control(self):
        combo, main, tabs, back = QComboBox(), QPushButton("OK"), QTabWidget(), QPushButton("‹")
        main.setProperty("look", "main")
        back.setProperty("look", "back")
        panels = {"table": QTableWidget(1, 1), "deck list": QListWidget(), "scroll area": QScrollArea()}
        for panel in panels.values():
            panel.setProperty("look", "panel")
        tabs.addTab(QWidget(), "Decks")
        bar = tabs.tabBar()
        controls = {"field": QLineEdit(), "button": QPushButton("Cancel"), "main button": main,
                    "editable list": QComboBox(editable=True), "list": combo, "tab": bar,
                    "back button": back, "notes": QPlainTextEdit(), **panels}
        other = QLineEdit()
        page = self.show_widgets(other, *(tabs if control is bar else control for control in controls.values()))
        page.activateWindow()
        for name, control in controls.items():
            with self.subTest(name):
                x = bar.tabRect(0).center().x() if control is bar else control.width() // 2
                other.setFocus()
                app.processEvents()
                size, before = control.size(), [self.color_at(control, x, y) for y in (0, 1)]
                control.setFocus()
                app.processEvents()
                ring = [self.color_at(control, x, y) for y in (0, 1)]
                self.assertTrue(all(new != old for new, old in zip(ring, before)), (ring, before))
                if whole_scale():
                    self.assertEqual(ring, [rgb(FOCUS)] * 2)
                self.assertEqual(control.size(), size)
        main.setFocus()
        app.processEvents()
        # The ring is close to the button's own gold, so there is also a dark line inside it.
        self.assertIn(rgb(ON_GOLD), [self.color_at(main, 20, y) for y in range(10)])
        for surface in ("background", "glow", "panel", "field", "button"):
            self.assertGreaterEqual(contrast(rgb(FOCUS), rgb(look.COLORS[surface])), 3)

    def test_disabled_controls_look_disabled(self):
        main, other = QPushButton("HHHH"), QPushButton("HHHH")
        main.setProperty("look", "main")
        self.show_widgets(main, other)
        for button in (main, other):
            button.setEnabled(False)
            self.assert_color(self.color_at(button, 12, 4), BUTTON)
            self.assertIn(rgb(SECONDARY), self.colors_in(button))
            self.assertNotIn(rgb(TEXT), self.colors_in(button))

    def test_tab_moves_through_the_dialog_in_reading_order(self):
        dialog = self.open_dialog()
        expected = [dialog.forge_jar, dialog.forge_jar_browse, dialog.matchup_folder, dialog.matchup_folder_browse,
                    dialog.model, *dialog.findChild(QDialogButtonBox).buttons()]
        dialog.forge_jar.setFocus()
        visited = []
        for _ in expected:
            visited.append(dialog.focusWidget())
            dialog.focusNextChild()
        self.assertEqual(visited, expected)

    # Errors

    def test_a_failed_save_shows_the_error_style(self):
        self.settings_class = FailingSettings
        dialog = self.open_dialog()
        error = dialog.error
        self.assertFalse(error.isVisible())
        self.button(dialog, OK).click()
        app.processEvents()
        self.assertTrue(error.isVisible())
        self.assertEqual(error.textFormat(), Qt.TextFormat.PlainText)  # later messages quote names
        self.assertTrue(dialog.rect().contains(error.geometry()))
        self.assertEqual(error.size().expandedTo(error.sizeHint()), error.size())
        fill = QColor(*blend("#873b2c", 0.28, rgb(BACKGROUND)))
        self.assert_color(self.color_at(error, -10, 5), fill.name())
        self.assert_line(self.color_at(error, -10, 0), "#d26a4b", 0.6, fill)
        self.assertIn(rgb(ERROR_ICON), self.colors_in(error))
        self.assertIn(rgb(TEXT), self.colors_in(error))

    def test_a_notice_is_gold(self):
        notice = look.NoticeLabel("HHHH <b>")
        self.show_widgets(notice)
        self.assertEqual(notice.textFormat(), Qt.TextFormat.PlainText)
        fill = QColor(*blend(GOLD, 0.12, rgb(BACKGROUND)))
        self.assert_color(self.color_at(notice, -10, 5), fill.name())
        self.assert_line(self.color_at(notice, -10, 0), GOLD, 0.42, fill)
        self.assertIn(rgb(BRIGHT_GOLD), self.colors_in(notice))
        self.assertIn(rgb(TEXT), self.colors_in(notice))


if __name__ == "__main__":
    unittest.main()
