"""Tests for the desktop app's matchup screens, offscreen, on throwaway settings and folders. Skipped without PySide6.

A fake build stands in for the engine, so nothing here can reach Claude, Scryfall or Forge.
"""
import contextlib
import io
import json
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # before any Qt import: no test may open a real window

try:
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtGui import QAccessible
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel, QMessageBox, QProgressBar, QPushButton
    from shiboken6 import isValid
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":  # a broken install must fail, not skip
        raise
    raise unittest.SkipTest("PySide6 isn't installed")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import sealed_sim  # noqa: E402
from desktop import look, matchups, window as desktop_window  # noqa: E402
from sealed_sim import SimError  # noqa: E402

FAKE_KEY = "sk-ant-fake-key-for-tests"
MARKUP = "<b>W&U</b> &amp; <img src='x'>"
STATES = ("Done", "In progress", "Not started")
Key = Qt.Key


def setUpModule():
    global app  # Qt needs the one QApplication to stay alive
    app = QApplication.instance() or QApplication([])
    look.apply(app)
    # No test may reach the network or launch Forge.
    for owner, name in ((sealed_sim, "http_json"), (sealed_sim.subprocess, "run"), (sealed_sim.subprocess, "Popen")):
        refuse = mock.patch.object(owner, name, side_effect=AssertionError("tests must stub network and Forge calls"))
        refuse.start()
        unittest.addModuleCleanup(refuse.stop)


def spoken(widget):
    """What a screen reader calls the widget. For a label that's the text it shows, as plain characters."""
    return QAccessible.queryAccessibleInterface(widget).text(QAccessible.Text.Name)


def texts(widget):
    """What every visible label in the widget says, in the order they were added."""
    return [spoken(label) for label in widget.findChildren(QLabel) if label.isVisible() and spoken(label)]


def result(name="WU Flyers", notes="Bring in <i>Bolt</i>.", analysis="Deep in white."):
    """Decks as Claude submits them."""
    def deck(title, colors, likelihood, *cards, **more):
        return {"name": title, "colors": colors, "likelihood": likelihood, "plan": f"{title} wins.",
                "main": [{"count": count, "name": card} for count, card in cards], **more}
    flyers = deck(name, "WU", 0, (2, "Serra Angel"), (1, "Pacifism"), (37, "Plains"), sideboard_notes=notes)
    return {"analysis": analysis, "my_decks": [flyers, deck("GW Tokens", "GW", 0, (40, "Forest"))],
            "opponent_decks": [deck("BR Aggro", "BR splash G", 0.55, (40, "Swamp")),
                               deck("BG Value", "BG", 0.45, (40, "Swamp"))]}


def write_result(out_dir, decks=None):
    """What a build that went well leaves in the folder."""
    cards = {"Serra Angel": ("Creature — Angel", "{3}{W}{W}"), "Pacifism": ("Enchantment — Aura", "{1}{W/P}")}
    (out_dir / "pools.json").write_text(json.dumps({"theirs": {}, "mine": {
        name: {"qty": 2, "card": {"name": name, "type": kind, "cost": cost, "mv": 2}}
        for name, (kind, cost) in cards.items()}}), encoding="utf-8")
    sealed_sim.write_decks(decks or result(), out_dir)


class FakeBuild:
    """Stands in for sealed_sim.build_decks. It waits on the app's build thread for what the test does next."""

    def __init__(self):
        self.calls, self.todo, self.thread = [], queue.Queue(), None

    def __call__(self, mine, opp, out_dir, model, notes, progress):
        self.calls.append((mine, opp, out_dir, model, notes))
        self.thread = threading.current_thread()
        while True:
            step = self.todo.get(timeout=30)
            if callable(step):
                return step(out_dir)
            progress(*step)

    def progress(self, step, counts=None):
        self.todo.put((step, counts))

    def finish(self, decks=None):
        self.todo.put(lambda out_dir: write_result(out_dir, decks))

    def fail(self, error):
        def step(out_dir):
            raise error
        self.todo.put(step)


class ScreensTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.folder = self.dir / "matchups"
        self.folder.mkdir()
        self.mine, self.opp = self.dir / "mine.csv", self.dir / "opponent.txt"
        self.mine.write_text("Quantity,Name\n2,Serra Angel\n1,Pacifism\n", encoding="utf-8")
        self.opp.write_text("1 Shock\n", encoding="utf-8")
        self.build = FakeBuild()
        key = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": FAKE_KEY})
        key.start()
        self.addCleanup(key.stop)
        announce = mock.patch.object(QAccessible, "updateAccessibility")
        self.announce = announce.start()
        self.addCleanup(announce.stop)

    def settings(self):
        return QSettings(str(self.dir / "settings.ini"), QSettings.Format.IniFormat)

    def open(self, folder=True, **build):
        if folder:
            self.settings().setValue("matchup_folder", str(self.folder))
        self.window = desktop_window.MainWindow(self.settings, **build or {"build": self.build})
        self.addCleanup(self.close, self.window)
        self.window.show()
        self.window.activateWindow()
        app.processEvents()
        return self.window.list

    def close(self, window):
        if window.building:
            self.build.fail(SimError("The test is over."))
            self.wait(lambda: not window.building)
        window.close()

    def wait(self, condition):
        end = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), end, "waited too long")
            app.processEvents()
            time.sleep(0.005)
        app.processEvents()

    def announced(self):
        return [call.args[0].message() for call in self.announce.call_args_list]

    def without_key(self):
        os.environ.pop("ANTHROPIC_API_KEY")  # setUp's patch puts the environment back

    def built(self, name="Week 6", decks=None):
        path = self.folder / name
        path.mkdir()
        write_result(path, decks)
        return path

    def dialog(self):
        dialog = app.activeModalWidget()
        self.assertIsInstance(dialog, desktop_window.MatchupDialog)
        self.addCleanup(lambda: isValid(dialog) and dialog.close())
        dialog.activateWindow()
        app.processEvents()
        return dialog

    def new_dialog(self):
        self.window.list.new_button.click()
        return self.dialog()

    def fill(self, dialog, name="Week 6", mine=None, opp=None, notes=""):
        dialog.name.setText(name)
        dialog.my_pool.setText(str(mine or self.mine))
        dialog.opponent_pool.setText(str(opp or self.opp))
        dialog.notes.setPlainText(notes)

    def type_over(self, field, text):
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field, str(text))

    def start_build(self):
        dialog = self.new_dialog()
        self.fill(dialog)
        dialog.build_button.click()
        self.window.activateWindow()  # the platform does this when a dialog closes, but not offscreen
        self.wait(lambda: self.build.thread)

    def end_build(self):
        self.wait(lambda: not self.window.building)

    def open_row(self, row=0):
        self.window.list.table.setCurrentCell(row, 0)
        QTest.keyClick(self.window.list.table, Key.Key_Return)
        app.processEvents()
        return self.window.page

    def assert_text_fits(self, widget):
        """Every visible label has the room its text needs, also after wrapping."""
        app.processEvents()
        for label in widget.findChildren(QLabel):
            if label.isVisible() and label.text():
                needed = label.minimumSizeHint().expandedTo(label.size())
                needed.setHeight(label.heightForWidth(label.width()) if label.wordWrap() else label.sizeHint().height())
                self.assertEqual(label.size().expandedTo(needed), label.size(), spoken(label))

    def rows(self):
        """The list as a screen reader reads it."""
        table, role = self.window.list.table, Qt.ItemDataRole
        cells = [[table.item(row, column) for column in range(4)] for row in range(table.rowCount())]
        return [[cell.data(role.AccessibleTextRole) or cell.text() for cell in row] for row in cells]


class MatchupListTest(ScreensTest):
    def test_first_run_asks_for_a_matchup_folder(self):
        screen = self.open(folder=False)
        self.assertFalse(screen.new_button.isEnabled())
        self.assertFalse(screen.table.isVisible())
        self.assertIn("Choose a matchup folder first", texts(screen))
        screen.settings_button.click()
        dialog = app.activeModalWidget()
        self.assertIsInstance(dialog, desktop_window.SettingsDialog)
        self.built()
        dialog.matchup_folder.setText(str(self.folder))
        dialog.accept()
        self.assertTrue(screen.new_button.isEnabled())
        self.assertNotIn("Choose a matchup folder first", texts(screen))
        self.assertEqual([row[0] for row in self.rows()], ["Week 6"])

    def test_a_matchup_folder_that_is_gone_is_explained(self):
        self.folder.rmdir()
        screen = self.open()
        self.assertFalse(screen.new_button.isEnabled())
        self.assertTrue(screen.settings_button.isVisible())
        self.assertTrue(any(text.startswith("Can't open matchups: ") for text in texts(screen)), texts(screen))

    def test_an_empty_matchup_folder_offers_a_new_matchup(self):
        screen = self.open()
        self.assertTrue(screen.new_button.isEnabled())
        self.assertFalse(screen.table.isVisible() or screen.settings_button.isVisible())
        self.assertIn("No matchups yet", texts(screen))

    def test_each_matchup_is_a_row_with_the_newest_first(self):
        for day, name in enumerate(("Week & 4", "Tested", "Not built"), 1):
            path = self.built(name)
            if name == "Not built":
                (path / "plan.json").unlink()
                matchups.save_setup(path, my_pool="", opponent_pool="", notes="")
            if name == "Tested":
                (path / "results.csv").write_text("my_deck,opponent_deck,my_wins,opp_wins,win_pct,blend_win_pct\n"
                                                  "Me1 WU Flyers,Opp1 BR Aggro,6,4,0.6,0.542\n", encoding="utf-8")
            for file in path.glob("*.*"):
                stamp = time.mktime((2020, 5, day, 12, 0, 0, 0, 0, -1))
                os.utime(file, (stamp, stamp))
        screen = self.open()
        self.assertTrue(screen.table.isVisible())
        self.assertEqual(self.rows(), [
            ["Not built", "Decks not built", "No result", "3 May 2020"],
            ["Tested", "Tested", "54.2%, Me1 WU Flyers against Opp1 BR Aggro", "2 May 2020"],
            ["Week & 4", "Decks built", "No result", "1 May 2020"]])
        self.assertEqual(texts(screen.table.cellWidget(1, 2)), ["54.2%", "Me1 WU Flyers against Opp1 BR Aggro"])
        for width in (1280, 800, 560):  # the pair's names wrap in a narrow window
            self.window.resize(width, 600)
            self.assert_text_fits(self.window)
        self.assertEqual([screen.table.horizontalHeaderItem(i).text() for i in range(4)],
                         ["Name", "Status", "Latest win rate", "Last changed"])

    def test_a_matchup_opens_with_enter_or_a_click_and_the_list_comes_back_on_it(self):
        for name in ("Week 5", "Week 6"):
            self.built(name)
        screen = self.open()
        names = [row[0] for row in self.rows()]
        self.assertEqual(screen.table.currentRow(), 0)
        screen.table.setFocus()
        QTest.keyClick(screen.table, Key.Key_Down)
        QTest.keyClick(screen.table, Key.Key_Return)
        self.assertEqual(spoken(self.window.page.title), names[1])
        self.assertFalse(screen.isVisible())
        self.window.page.back_button.click()
        app.processEvents()
        self.assertTrue(screen.isVisible())
        self.assertIsNone(self.window.page)
        self.assertEqual((screen.table.currentRow(), app.focusWidget()), (1, screen.table))
        QTest.mouseClick(screen.table.viewport(), Qt.MouseButton.LeftButton,
                         pos=screen.table.visualItemRect(screen.table.item(0, 0)).center())
        self.assertEqual(spoken(self.window.page.title), names[0])

    def test_the_list_shows_what_changed_while_a_matchup_was_open(self):
        path = self.built()
        self.open()
        page = self.open_row()
        (path / "plan.json").unlink()
        page.back_button.click()
        self.assertEqual(self.rows()[0][1], "Decks not built")

    def test_tab_leaves_the_table(self):
        self.built()
        screen = self.open()
        screen.table.setFocus()
        QTest.keyClick(screen.table, Key.Key_Tab)
        self.assertIsNot(app.focusWidget(), screen.table)

    def test_names_for_screen_readers(self):
        self.built()
        screen = self.open()
        self.assertEqual([spoken(screen.table), spoken(screen.new_button)], ["Matchups", "New matchup"])


class MatchupDialogTest(ScreensTest):
    def setUp(self):
        super().setUp()
        self.open()

    def nothing_happened(self):
        self.assertEqual((self.build.calls, list(self.folder.iterdir())), ([], []))

    def test_build_makes_the_folder_saves_the_fields_and_starts_the_build(self):
        self.settings().setValue("model", "some-model")
        dialog = self.new_dialog()
        self.fill(dialog, notes=MARKUP + "\nline 2")
        self.nothing_happened()
        dialog.build_button.click()
        self.assertFalse(dialog.isVisible())
        self.wait(lambda: self.build.thread)
        path = self.folder / "Week 6"
        self.assertEqual(matchups.read_setup(path), {"my_pool": str(self.mine), "opponent_pool": str(self.opp),
                                                     "notes": MARKUP + "\nline 2"})
        self.assertEqual(self.build.calls,
                         [(str(self.mine), str(self.opp), path, "some-model", MARKUP + "\nline 2")])
        self.assertIsNot(self.build.thread, threading.main_thread())
        self.assertTrue(self.build.thread.daemon)  # so it can't keep the app from closing
        self.assertEqual(spoken(self.window.page.title), "Week 6")

    def test_without_the_key_a_message_says_so_and_build_is_off(self):
        self.without_key()
        dialog = self.new_dialog()
        self.assertIn("ANTHROPIC_API_KEY is not set\nBuilding decks needs it. Set it, then restart the app.",
                      texts(dialog))
        self.fill(dialog)
        self.assertFalse(dialog.build_button.isEnabled())
        dialog.name.setFocus()
        QTest.keyClick(dialog.name, Key.Key_Return)
        self.assertTrue(dialog.isVisible())
        self.nothing_happened()

    def test_with_the_key_there_is_no_message(self):
        dialog = self.new_dialog()
        self.assertTrue(dialog.build_button.isEnabled())
        self.assertFalse(any("ANTHROPIC_API_KEY" in text for text in texts(dialog)))

    def test_a_pool_is_read_when_its_field_is_left_not_at_every_key(self):
        dialog = self.new_dialog()
        with mock.patch.object(matchups, "count_cards", wraps=matchups.count_cards) as count:
            self.type_over(dialog.my_pool, self.mine)
            count.assert_not_called()
            dialog.notes.setFocus()
            count.assert_called_once_with(str(self.mine))
            self.assertEqual(dialog.my_count.text(), "3 cards")
            QTest.keyClicks(dialog.my_pool, "x")
            self.assertEqual(dialog.my_count.text(), "")  # that was the other file's count
            count.assert_called_once()

    def test_browse_fills_a_pool_and_shows_its_count(self):
        dialog = self.new_dialog()
        browse = [button for button in dialog.findChildren(QPushButton) if button.text() == "Browse..."]
        self.assertEqual([spoken(button) for button in browse],
                         ["Browse for my pool", "Browse for the opponent's pool"])
        for picked in (str(self.opp), ""):  # "" when the file dialog is cancelled
            with mock.patch.object(desktop_window.QFileDialog, "getOpenFileName", return_value=(picked, "")):
                browse[1].click()
            self.assertEqual((dialog.opponent_pool.text(), dialog.opponent_count.text()), (str(self.opp), "1 card"))

    def test_a_bad_pool_is_explained_at_once_and_the_message_goes_when_it_is_fixed(self):
        bad = self.dir / "bad.csv"
        bad.write_text("Quantity,Name\ntwo,Horta\n", encoding="utf-8")
        dialog = self.new_dialog()
        self.fill(dialog)
        for path in (bad, self.dir / "gone.csv"):
            with self.subTest(path.name):
                self.type_over(dialog.my_pool, path)
                dialog.notes.setFocus()
                app.processEvents()
                self.assertTrue(dialog.error.isVisible())
                self.assertIn(path.name, dialog.error.text())
                self.assertEqual(self.announced()[-1], dialog.error.text())
                self.assertEqual(dialog.error.size().expandedTo(dialog.error.sizeHint()), dialog.error.size())
                dialog.build_button.click()
                self.assertTrue(dialog.isVisible())
        self.nothing_happened()
        self.type_over(dialog.my_pool, self.mine)
        dialog.notes.setFocus()
        self.assertFalse(dialog.error.isVisible())

    def test_leaving_a_bad_pool_with_a_click_shows_the_message_after_the_click(self):
        # Shown while the button is down, it would make the dialog grow and move what is being clicked.
        dialog = self.new_dialog()
        size = dialog.size()
        self.type_over(dialog.my_pool, self.dir / "gone.csv")
        with mock.patch.object(desktop_window.QApplication, "mouseButtons", return_value=Qt.MouseButton.LeftButton):
            dialog.notes.setFocus()
            QTest.qWait(150)
            self.assertFalse(dialog.error.isVisible())
            self.assertEqual(dialog.size(), size)
        self.wait(dialog.error.isVisible)

    def test_build_names_every_missing_or_wrong_field_and_goes_to_the_first(self):
        self.built("Taken")
        dialog = self.new_dialog()
        dialog.notes.setFocus()
        dialog.build_button.click()
        self.assertEqual(dialog.error.text(),
                         "Give the matchup a name.\nChoose your pool.\nChoose the opponent's pool.")
        self.assertIs(dialog.focusWidget(), dialog.name)
        for name, part in (("a/b", "can't contain"), ("CON", "Windows reserves"), ("Taken", "already has")):
            with self.subTest(name):
                self.fill(dialog, name=name)
                dialog.build_button.click()
                self.assertTrue(dialog.isVisible())
                self.assertIn(part, dialog.error.text())
        self.fill(dialog, opp=self.dir / "gone.csv")
        dialog.build_button.click()
        self.assertIs(dialog.focusWidget(), dialog.opponent_pool)
        self.assertEqual(self.build.calls, [])

    def test_a_folder_that_cannot_be_made_is_explained(self):
        dialog = self.new_dialog()
        self.fill(dialog)
        self.folder.rmdir()
        dialog.build_button.click()
        self.assertTrue(dialog.isVisible())
        self.assertTrue(dialog.error.text().startswith("Can't open Week 6: "), dialog.error.text())

    def test_cancel_changes_nothing(self):
        dialog = self.new_dialog()
        self.fill(dialog)
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()
        self.assertFalse(dialog.isVisible())
        self.nothing_happened()

    def test_tab_reaches_every_field_and_each_has_a_name(self):
        dialog = self.new_dialog()
        dialog.name.setFocus()
        visited = [spoken(app.focusWidget())]
        for _ in range(7):
            QTest.keyClick(app.focusWidget(), Key.Key_Tab)
            visited.append(spoken(app.focusWidget()))
        self.assertEqual(visited[:6], ["Name", "My pool", "Browse for my pool", "Opponent's pool",
                                       "Browse for the opponent's pool", "Notes for Claude (optional)"])
        self.assertEqual(set(visited[6:]), {"Build decks", "Cancel"})


class BuildTest(ScreensTest):
    def setUp(self):
        super().setUp()
        self.open()

    def steps(self):
        """Each step as (its state, its text)."""
        shown = texts(self.window.page.view)
        return [(shown[i], shown[i + 1]) for i in range(len(shown)) if shown[i] in STATES]

    def fail_build(self, error):
        self.start_build()
        self.build.fail(error)
        self.end_build()
        return self.window.page

    def test_the_steps_follow_the_build_while_the_window_stays_usable(self):
        self.start_build()
        page = self.window.page
        self.assertEqual(texts(page.view)[0], "Building the decks")
        self.assertEqual(spoken(page.view.findChild(QProgressBar)), "Building the decks")
        self.assertEqual(self.steps(), [
            ("In progress", "Reading both pools"), ("Not started", "Get the card text from Scryfall"),
            ("Not started", "Have Claude build the decks"), ("Not started", "Check every deck against its pool")])
        self.build.progress("pools", (90, 1))
        self.wait(lambda: self.steps()[0][0] == "Done")
        self.assertIn("My pool: 90 cards. Their pool: 1 card.", texts(page.view))
        self.assertEqual(self.steps()[:2], [("Done", "Read both pools"),
                                            ("In progress", "Getting the card text from Scryfall")])
        self.build.progress("cards")
        self.build.progress("building")
        self.wait(lambda: self.steps()[1][0] == "Done")
        self.assertEqual(self.steps()[1:], [
            ("Done", "Got the card text from Scryfall"), ("In progress", "Claude is building the decks"),
            ("Not started", "Check every deck against its pool")])
        for text in ("My pool: 90 cards. Their pool: 1 card.", "This can take a minute or two."):
            self.assertIn(text, texts(page.view))
        self.assertIn("Claude is building the decks", self.announced())
        self.assertEqual(texts(page.list).count("None yet"), 2)
        self.assert_text_fits(page)
        self.assertFalse(page.back_button.isEnabled())
        self.window.settings_action.trigger()  # the window still answers while the build thread waits
        self.assertIsInstance(app.activeModalWidget(), desktop_window.SettingsDialog)
        app.activeModalWidget().reject()
        self.build.progress("checked")
        self.wait(lambda: self.steps()[-1] == ("Done", "Checked every deck against its pool"))

    def test_a_finished_build_opens_on_my_first_deck(self):
        self.start_build()
        self.build.finish()
        self.end_build()
        page = self.window.page
        self.assertEqual(spoken(page.title), "Week 6")
        self.assertEqual(texts(page.view)[0], "Me1 WU Flyers")
        self.assertIs(app.focusWidget(), page.list)
        self.assertIn("The decks are built", self.announced())
        page.back_button.click()
        self.assertEqual([row[:2] for row in self.rows()], [["Week 6", "Decks built"]])

    def test_deck_problems_are_listed_with_build_again(self):
        problems = ['My deck \'<b>Flyers</b>\': 3x "Serra Angel" but the pool only has 2',
                    "Opponent deck 'BR Aggro': only 39 cards (needs at least 40)"]
        title = "Claude's decks still had problems after two fixes"
        page = self.fail_build(SimError(f"{title}:\n  " + "\n  ".join(problems), problems))
        message = f"{title}\n• " + "\n• ".join(problems)
        shown = texts(page.view)
        self.assertEqual(shown[:2], ["No decks yet", message])
        self.assertIn("Building again makes a new request to Claude, which is billed to your API key.", shown)
        self.assertEqual([button.text() for button in (page.build_button, page.change_button)],
                         ["Build again", "Change pools or notes"])
        self.assertIn(message, self.announced())
        self.assertEqual(texts(page.list).count("None yet"), 2)
        self.assert_text_fits(page)
        # Still listed after a look at the list, but another start of the app no longer has them.
        page.back_button.click()
        self.assertEqual(self.rows()[0][:2], ["Week 6", "Decks not built"])
        self.assertIn(message, texts(self.open_row().view))
        self.window.close()
        self.open()
        self.assertEqual(texts(self.open_row().view)[0], "No decks yet")
        self.assertNotIn(message, texts(self.window.page.view))

    def test_build_again_makes_the_same_build_and_forgets_the_old_error(self):
        page = self.fail_build(SimError("Claude API error 529"))
        self.assertIn("Claude API error 529", texts(page.view))
        page.build_button.click()
        self.wait(lambda: len(self.build.calls) == 2)
        self.assertEqual(self.build.calls[0], self.build.calls[1])
        self.build.finish()
        self.end_build()
        self.assertNotIn("Claude API error 529", texts(self.window.page))
        self.assertIsNone(self.window.page.build_button)  # never offered once there are decks

    def test_change_pools_or_notes_keeps_the_name_and_builds_again(self):
        page = self.fail_build(SimError("Claude API error 529"))
        path = self.folder / "Week 6"
        matchups.save_setup(path, games=500)
        page.change_button.click()
        dialog = self.dialog()
        self.assertEqual((dialog.name.text(), dialog.name.isReadOnly()), ("Week 6", True))
        self.assertEqual((dialog.my_pool.text(), dialog.my_count.text()), (str(self.mine), "3 cards"))
        dialog.notes.setPlainText("New notes")
        dialog.build_button.click()
        self.wait(lambda: len(self.build.calls) == 2)
        self.assertEqual(self.build.calls[1],
                         (str(self.mine), str(self.opp), path, sealed_sim.DEFAULT_MODEL, "New notes"))
        saved = json.loads((path / "matchup.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["games"], saved["notes"]), (500, "New notes"))

    def test_pool_files_that_went_bad_are_explained_before_claude_is_asked(self):
        self.fail_build(SimError("Claude API error 529"))
        for content, part in (("Quantity,Name\ntwo,Horta\n", "whole number"), ("", "No cards found in"),
                              (None, "Can't open mine.csv: ")):
            self.mine.unlink() if content is None else self.mine.write_text(content, encoding="utf-8")
            self.window.page.build_button.click()
            self.end_build()
            self.assertTrue(any(part in text for text in texts(self.window.page.view)), texts(self.window.page.view))
        self.assertEqual(len(self.build.calls), 1)

    def test_an_unexpected_error_is_a_short_message_without_the_key(self):
        for error in (ValueError(f"Invalid header value b'{FAKE_KEY}\\n'"), KeyError(FAKE_KEY), SystemExit(FAKE_KEY)):
            with self.subTest(type(error).__name__), contextlib.redirect_stderr(io.StringIO()) as stderr:
                if self.window.page:
                    self.window.page.build_button.click()
                else:
                    self.start_build()
                self.build.fail(error)
                self.end_build()
                shown = texts(self.window.page)
                self.assertIn(f"Something unexpected went wrong ({type(error).__name__}).", shown)
                self.assertNotIn(FAKE_KEY, "".join(shown + self.announced()) + stderr.getvalue())
                self.assertIn("in step", stderr.getvalue())  # where it went wrong
                self.assertTrue(self.window.page.back_button.isEnabled())

    def test_an_error_after_the_decks_were_saved_shows_both(self):
        def save_then_fail(out_dir):
            write_result(out_dir)
            raise OSError(28, "No space left on device", str(out_dir / "decks.md"))
        self.start_build()
        self.build.todo.put(save_then_fail)
        self.end_build()
        page = self.window.page
        self.assertIn("Can't open decks.md: No space left on device.", texts(page))
        self.assertEqual(texts(page.view)[0], "Me1 WU Flyers")
        self.assertIsNone(page.build_button)

    def test_closing_during_a_build_asks_first(self):
        self.start_build()
        self.window.close()
        question = app.activeModalWidget()
        self.assertIsInstance(question, QMessageBox)
        self.assertIn("may still be billed", question.text())
        self.assertTrue(self.window.isVisible())
        question.button(QMessageBox.StandardButton.Cancel).click()
        self.assertTrue(self.window.isVisible())
        self.build.finish()
        self.end_build()
        self.assertEqual(texts(self.window.page.view)[0], "Me1 WU Flyers")
        self.window.close()
        self.assertFalse(self.window.isVisible())  # nothing to ask without a build

    def test_leaving_during_a_build_closes_the_window_and_its_late_end_is_harmless(self):
        self.start_build()
        self.window.close()
        app.activeModalWidget().button(QMessageBox.StandardButton.Close).click()
        self.assertFalse(self.window.isVisible())
        self.build.progress("cards")
        self.build.finish()
        self.build.thread.join(10)
        self.assertFalse(self.build.thread.is_alive())
        app.processEvents()
        self.assertFalse(self.window.isVisible())


class DecksTest(ScreensTest):
    def open_decks(self, decks=None):
        self.path = self.built(decks=decks)
        self.open()
        return self.open_row()

    def test_the_deck_list_has_the_analysis_and_both_sides(self):
        page = self.open_decks()
        items = [page.list.item(i) for i in range(page.list.count())]
        self.assertEqual([item.data(Qt.ItemDataRole.AccessibleTextRole) for item in items], [
            "Claude's analysis", "My decks", "Me1 WU Flyers, white, blue", "Me2 GW Tokens, green, white",
            "Their likely decks", "Opp1 BR Aggro, 55% chance, black, red, green",
            "Opp2 BG Value, 45% chance, black, green"])
        self.assertEqual([texts(page.list.itemWidget(page.list.item(i))) for i in (2, 4, 5)], [
            ["Me1 WU Flyers", "white", "blue"], ["Their likely decks", "Chance"],
            ["Opp1 BR Aggro", "55%", "black", "red", "green"]])

    def test_long_names_wrap_and_all_text_fits(self):
        page = self.open_decks(result(name="White-blue flyers with a light green splash for two removal spells"))
        for width in (1280, 700):
            self.window.resize(width, 500)
            self.assert_text_fits(page)
        page.list.setCurrentRow(0)
        self.assert_text_fits(page)

    def test_my_first_deck_is_open_with_everything_about_it(self):
        page = self.open_decks()
        self.assertEqual(page.list.currentRow(), 2)
        self.assertEqual(texts(page.view), [
            "Me1 WU Flyers", "white", "blue", "40 cards", "WU Flyers wins.", "Sideboard notes. Bring in <i>Bolt</i>.",
            "Creatures", "2", "2", "Serra Angel", "3", "white", "white",
            "Other spells", "1", "1", "Pacifism", "1", "white or 2 life",
            "Lands", "37", "37", "Plains"])
        self.assertEqual([spoken(cost) for cost in page.view.findChildren(look.ManaCost)],
                         ["white, blue", "3, white, white", "1, white or 2 life"])

    def test_the_arrows_move_through_the_decks(self):
        page = self.open_decks()
        self.assertIs(app.focusWidget(), page.list)
        shown = []
        for key in (Key.Key_Down, Key.Key_Down, Key.Key_Down, Key.Key_Down, Key.Key_Home):
            QTest.keyClick(page.list, key)
            shown.append(texts(page.view)[0])
        self.assertEqual(shown, ["Me2 GW Tokens", "Opp1 BR Aggro", "Opp2 BG Value", "Opp2 BG Value",
                                 "Claude's analysis"])
        self.assertEqual(texts(page.view), ["Claude's analysis", "Deep in white."])
        QTest.mouseClick(page.list.viewport(), Qt.MouseButton.LeftButton,
                         pos=page.list.visualItemRect(page.list.item(3)).center())
        self.assertEqual(texts(page.view)[0], "Me2 GW Tokens")

    def test_colors_that_are_not_only_letters_are_also_shown_as_written(self):
        page = self.open_decks()
        page.list.setCurrentRow(5)
        self.assertEqual(texts(page.view)[:6], ["Opp1 BR Aggro", "black", "red", "green", "BR splash G", "40 cards"])

    def test_markup_is_shown_as_plain_characters(self):
        page = self.open_decks(result(name=MARKUP, notes=MARKUP, analysis=f"First\n\n{MARKUP}"))
        shown = texts(page.view)
        self.assertEqual(shown[0], f"Me1 {MARKUP}")
        self.assertIn(f"{MARKUP} wins.", shown)
        self.assertIn(f"Sideboard notes. {MARKUP}", shown)
        self.assertIn(f"Me1 {MARKUP}", texts(page.list))
        page.list.setCurrentRow(0)
        self.assertEqual(texts(page.view)[1], f"First\n\n{MARKUP}")
        for label in self.window.findChildren(QLabel):
            if not isinstance(label, look.Heading):  # which escapes its text
                self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText, label.text())

    def test_a_deck_edited_by_hand_shows_its_new_cards(self):
        page = self.open_decks()
        (self.path / "decks" / "me2_GW-Tokens.dck").write_text("[Main]\n3 <b>New</b> Card\n", encoding="utf-8")
        page.list.setCurrentRow(3)
        self.assertEqual(texts(page.view)[3:], ["3 cards", "GW Tokens wins.", "Other spells", "3", "3",
                                                "<b>New</b> Card"])

    def test_a_deck_file_that_is_gone_is_explained_and_the_others_still_open(self):
        page = self.open_decks()
        (self.path / "decks" / "me2_GW-Tokens.dck").unlink()
        page.list.setCurrentRow(3)
        self.assertTrue(texts(page.view)[-1].startswith("Can't open me2_GW-Tokens.dck: "))
        page.list.setCurrentRow(2)
        self.assertIn("Serra Angel", texts(page.view))

    def test_a_plan_with_none_of_my_decks_still_opens(self):
        self.path = self.built()
        plan = json.loads((self.path / "plan.json").read_text(encoding="utf-8"))
        (self.path / "plan.json").write_text(json.dumps(plan | {"mine": []}), encoding="utf-8")
        self.open()
        page = self.open_row()
        self.assertEqual(texts(page.view), ["Claude's analysis", "Deep in white."])
        self.assertEqual(texts(page.list).count("None yet"), 1)

    def test_a_damaged_plan_is_explained_and_never_built_over(self):
        self.path = self.built()
        (self.path / "plan.json").write_text("{", encoding="utf-8")
        self.open()
        page = self.open_row()
        self.assertTrue(any("plan.json" in text for text in texts(page)))
        self.assertIsNone(page.build_button)

    def test_a_folder_from_the_command_line_without_decks_asks_for_its_pools(self):
        path = self.folder / "run"
        path.mkdir()
        (path / "pools.json").write_text("{}", encoding="utf-8")
        self.open()
        page = self.open_row()
        self.assertFalse(page.build_button.isEnabled())  # it doesn't know the pool files
        page.change_button.click()
        dialog = self.dialog()
        self.assertEqual((dialog.name.text(), dialog.my_pool.text()), ("run", ""))
        self.assertFalse(dialog.error.isVisible())

    def test_without_the_key_build_again_is_off(self):
        path = self.folder / "Week 6"
        path.mkdir()
        matchups.save_setup(path, my_pool=str(self.mine), opponent_pool=str(self.opp), notes="")
        self.without_key()
        self.open()
        page = self.open_row()
        self.assertFalse(page.build_button.isEnabled())
        self.assertTrue(any("ANTHROPIC_API_KEY is not set" in text for text in texts(page.view)))

    def test_names_for_screen_readers(self):
        page = self.open_decks()
        self.assertEqual([spoken(w) for w in (page.back_button, page.list, page.view)],
                         ["Back to matchups", "Decks", "Open deck"])
        self.assertEqual([page.tabs.tabText(i) for i in range(page.tabs.count())], ["Decks"])


class EngineTest(ScreensTest):
    def test_a_matchup_the_app_built_has_the_layout_sim_reads(self):
        """The app's own build function, with a stubbed network, and then the sim command on the same folder."""
        requests = []

        def http_json(url, payload=None, headers=None, timeout=60):
            requests.append(url)
            if url == sealed_sim.SCRYFALL_COLLECTION:
                return {"data": [{"id": name, "name": name, "type_line": "Creature", "cmc": 1, "mana_cost": "{W}"}
                                 for name in ("Serra Angel", "Pacifism", "Shock")]}
            return {"content": [{"type": "tool_use", "id": "1", "name": "submit_decks", "input": result()}]}
        self.settings().setValue("matchup_folder", str(self.folder))
        self.window = desktop_window.MainWindow(self.settings)
        self.addCleanup(self.window.close)
        self.window.show()
        with mock.patch.object(sealed_sim, "http_json", http_json), mock.patch.object(sealed_sim.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            dialog = self.new_dialog()
            self.fill(dialog)
            dialog.build_button.click()
            end = time.monotonic() + 10  # not self.wait: its sleep is the one patched above
            while self.window.building and time.monotonic() < end:
                app.processEvents()
        self.assertEqual(requests, [sealed_sim.SCRYFALL_COLLECTION, sealed_sim.ANTHROPIC_URL])
        self.assertIn("Serra Angel", texts(self.window.page.view))
        path = self.folder / "Week 6"
        with mock.patch.object(sys, "argv", ["sealed_sim.py", "sim", "--out", str(path), "--forge", "x"]), \
                mock.patch.object(sealed_sim, "run_sim", return_value={}) as run_sim, \
                contextlib.redirect_stdout(io.StringIO()):
            sealed_sim.main()
        plan, pairs = run_sim.call_args.args[:2]
        self.assertEqual(pairs, [(0, 0), (0, 1), (1, 0), (1, 1)])
        for deck in plan["mine"] + plan["theirs"]:
            self.assertTrue((path / "decks" / deck["file"]).is_file())


if __name__ == "__main__":
    unittest.main()
