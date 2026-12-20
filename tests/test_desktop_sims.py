"""Tests for the desktop app's Test tab, offscreen, on throwaway settings and folders. Skipped without PySide6.

A fake run_sim, or a fake Forge under the real one, stands in for Forge, so nothing here can start it.
"""
import io
import json
import os
import queue
import shutil
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # before any Qt import: no test may open a real window
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

import test_desktop_matchups as screens  # noqa: E402  (skips this module too without PySide6)
import test_desktop_chat as chats  # noqa: E402
from PySide6.QtCore import QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (QApplication, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar,  # noqa: E402
                               QPushButton, QVBoxLayout, QWidget)

import sealed_sim  # noqa: E402
from desktop import look, matchups, sim_tab, sims, window as desktop_window  # noqa: E402
from desktop.sims import Test  # noqa: E402
from sealed_sim import SimError  # noqa: E402
from test_desktop_matchups import spoken, texts  # noqa: E402
from test_matchups import decided  # noqa: E402
from test_sealed_sim import fake_forge, forge_games, runs_until_killed, win  # noqa: E402

Close, Cancel = QMessageBox.StandardButton.Close, QMessageBox.StandardButton.Cancel
PAIR = "Me1 WU Flyers against Opp1 BR Aggro"
NAMES = ("Me1 WU Flyers", "Me2 GW Tokens", "Opp1 BR Aggro", "Opp2 BG Value")


def setUpModule():
    global app
    screens.setUpModule()
    app = screens.app
    unittest.addModuleCleanup(unittest.doModuleCleanups)


def even(wins, losses):
    """A pair's stats with half of its games, all decided, on each side."""
    return decided(wins, losses, (wins // 2, (wins + losses) // 2), (wins - wins // 2, (wins + losses + 1) // 2))


class FakeSim:
    """Stands in for sealed_sim.run_sim. It waits on the test's thread for what the test does next. After a cancel it
    ends only once the test lets Forge end."""

    def __init__(self):
        self.calls, self.todo, self.ended = [], queue.Queue(), threading.Event()
        self.ended.set()

    def __call__(self, plan, pairs, args, progress=None, cancel=None, log_prefix="", ready=None):
        self.calls.append((plan, pairs, args, log_prefix))
        self.report, self.ready = progress, ready
        while not cancel.is_set():
            try:
                step = self.todo.get(timeout=0.005)
            except queue.Empty:
                continue
            result = step()
            if result is not None:
                return result
        self.ended.wait(30)
        return None

    def play(self, games, seconds=0.0, cached=False):
        self.todo.put(lambda: self.report(0, 0, {"games": games}, cached, seconds) and None)

    def check_done(self):
        self.todo.put(lambda: self.ready() and None)

    def finish(self, stats):
        self.todo.put(lambda: {self.calls[-1][1][0]: stats})

    def fail(self, error):
        def step():
            raise error
        self.todo.put(step)


class SimScreens(screens.ScreensTest):
    def setUp(self):
        super().setUp()
        self.sim = FakeSim()
        patch = mock.patch.object(sealed_sim, "run_sim", self.sim)
        patch.start()
        self.addCleanup(patch.stop)
        self.forge = self.dir / "forge.exe"  # not a jar, so it needs no Java
        self.forge.write_text("", encoding="utf-8")
        self.set_forge(self.forge)

    def set_forge(self, path):
        self.settings().setValue("forge_jar", str(path))

    def close(self, window):
        if window.testing:
            self.sim.ended.set()
            window.testing.cancel.set()
            self.wait(lambda: not window.testing)
        super().close(window)

    def add_results(self, path, stats, goldfish=False):
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            (sealed_sim.goldfish_report if goldfish else sealed_sim.report)(matchups.read_plan(path), stats, path)

    def open_tests(self, name="Week 6"):
        """Open a matchup from the list on its Test tab."""
        paths = self.window.list.paths
        page = self.open_row([path.name for path in paths].index(name))
        page.tabs.setCurrentWidget(page.tests)
        self.settle()
        return page.tests

    def open_tab(self, **options):
        """A window with one matchup, open on its Test tab."""
        self.path = self.built(**options)
        self.open()
        return self.open_tests()

    def tab(self):
        return self.window.page.tests

    def settle(self):
        """Wait until the tab has read everything."""
        self.wait(lambda: not self.window.page.tests.reading)

    def start(self, tab, button=None):
        calls = len(self.sim.calls)
        (button or tab.run_button).click()
        self.wait(lambda: len(self.sim.calls) > calls)

    def end(self):
        self.wait(lambda: not self.window.testing)
        if self.window.page:
            self.settle()

    def shown(self):
        """What the right panel says."""
        return texts(self.tab().view)

    def cells(self, name):
        """The table with this name, as a screen reader reads its cells."""
        table = next(widget for widget in self.tab().view.findChildren(QWidget) if widget.accessibleName() == name)
        return [spoken(label) for label in table.findChildren(QLabel)]

    def choose(self, tab, mode=None, mine=None, theirs=None, games=None):
        if mode:
            tab.modes[mode].click()
        for field, value in ((tab.my_deck, mine), (tab.their_deck, theirs)):
            if value is not None:
                field.setCurrentIndex(value)
        self.settle()
        if games is not None:
            tab.games.setValue(games)
            self.settle()


class ChoicesTest(SimScreens):
    def test_the_tab_is_off_until_the_decks_are_built(self):
        self.open()
        self.start_build()
        tabs = self.window.page.tabs
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())], ["Decks", "Test"])
        self.assertFalse(tabs.isTabEnabled(1))
        self.build.finish()
        self.end_build()
        self.assertTrue(self.window.page.tabs.isTabEnabled(1))
        self.assertEqual(self.window.page.tabs.currentIndex(), 0)
        self.assertTrue(self.window.page.chat.question.isEnabled())

    def test_the_tab_is_off_for_a_damaged_plan_and_without_my_decks(self):
        for name, plan in (("damaged", "{"), ("none of mine", '{"mine": [], "theirs": []}')):
            (self.built(name) / "plan.json").write_text(plan, encoding="utf-8")
        self.open()
        for row in (0, 1):
            self.assertFalse(self.open_row(row).tabs.isTabEnabled(1))
            self.window.page.back_button.click()

    def test_my_first_deck_and_their_most_likely_one_are_chosen(self):
        decks = screens.result()
        decks["opponent_decks"][0]["likelihood"], decks["opponent_decks"][1]["likelihood"] = 0.3, 0.7
        tab = self.open_tab(decks=decks)
        self.assertTrue(tab.modes["sim"].isChecked())
        self.assertEqual((tab.my_deck.currentText(), tab.their_deck.currentText()),
                         ("Me1 WU Flyers", "Opp2 BG Value, 70% chance"))
        self.assertEqual((tab.games.value(), tab.workers.value()), (1000, 2))
        self.assertIn("Me1 WU Flyers against Opp2 BG Value", self.shown())
        self.choose(tab, "goldfish")
        self.assertEqual((tab.games.value(), tab.new_match.isChecked()), (200, False))

    def test_each_test_has_its_own_choices(self):
        tab = self.open_tab()
        fields = (tab.my_deck, tab.their_deck, tab.games, tab.workers, tab.new_match)
        for mode, shown, button in (("sim", (1, 1, 1, 1, 0), "Run full sim"),
                                    ("goldfish", (1, 0, 1, 1, 1), "Run goldfish"), ("draw", (1, 0, 0, 0, 0), "Run draw sim")):
            self.choose(tab, mode)
            self.assertEqual([field.isVisible() for field in fields], list(map(bool, shown)))
            self.assertEqual((tab.run_button.text(), tab.run_button.isEnabled(), tab.start_over_button.isVisible()),
                             (button, True, False))
            self.assertEqual("Each Forge uses about 2 GB of memory." in texts(tab), mode != "draw")

    def test_what_the_page_shows_is_what_runs(self):
        tab = self.open_tab()
        self.choose(tab, "sim", 1, 1, 120)
        tab.workers.setValue(3)
        self.start(tab)
        plan, pairs, args, prefix = self.sim.calls[0]
        self.assertEqual((plan, pairs, prefix), (matchups.read_plan(self.path), [(1, 1)], ""))
        self.assertEqual((args.games, args.batch, args.workers, args.forge, args.out),
                         (120, 50, 3, str(self.forge), str(self.path)))
        self.sim.finish(even(80, 40))
        self.end()
        self.choose(tab, "goldfish", 0, games=7)
        tab.new_match.click()
        self.settle()
        self.start(tab)
        self.assertIn("The result appears when every game is finished.", self.shown())  # each game counts by itself
        plan, pairs, args, prefix = self.sim.calls[1]
        self.assertEqual((plan["theirs"][0]["file"], pairs, prefix, args.games, args.batch),
                         ("goldfish.dck", [(0, 0)], "goldfish_", 7, 1))

    def test_what_was_asked_for_comes_back(self):
        tab = self.open_tab()
        self.choose(tab, theirs=1, games=300)
        self.start(tab)
        self.sim.finish(even(200, 100))
        self.end()
        self.choose(tab, theirs=0)
        self.assertEqual(tab.games.value(), 1000)
        self.window.page.back_button.click()
        tab = self.open_tests()
        self.choose(tab, theirs=1)
        self.assertEqual(tab.games.value(), 300)

    def test_without_their_decks_there_is_no_full_sim(self):
        self.path = self.built()
        plan = json.loads((self.path / "plan.json").read_text(encoding="utf-8"))
        (self.path / "plan.json").write_text(json.dumps(plan | {"theirs": []}), encoding="utf-8")
        self.open()
        tab = self.open_tests()
        self.assertFalse(tab.modes["sim"].isEnabled())
        self.assertTrue(tab.modes["goldfish"].isChecked())
        self.assertTrue(tab.run_button.isEnabled())

    def test_the_window_stays_usable_while_the_files_are_read(self):
        tab = self.open_tab()
        go, real = threading.Event(), sims.look_up
        self.addCleanup(go.set)

        def look_up(path, plan, test, forge, cancel):
            if test.theirs == 1:
                go.wait(30)
            return real(path, plan, test, forge, cancel)
        with mock.patch.object(sims, "look_up", look_up):
            tab.their_deck.setCurrentIndex(1)
            app.processEvents()
            self.assertFalse(tab.run_button.isEnabled())  # nothing tells yet what it would do
            tab.their_deck.setCurrentIndex(0)
            self.settle()
            self.assertTrue(tab.run_button.isEnabled())
            self.assertIn(PAIR, self.shown())
            late = threading.enumerate()
            go.set()  # the answer about the deck that isn't chosen any more changes nothing
            self.wait(lambda: not any(thread.daemon and thread.is_alive() for thread in late))
        self.assertIn(PAIR, self.shown())

    def test_a_read_that_nothing_needs_any_more_is_stopped(self):
        tab, cancels = self.open_tab(), []
        tabs = self.window.page.tabs

        def look_up(path, plan, test, forge, cancel):
            cancels.append(cancel)
            cancel.wait(30)
        with mock.patch.object(sims, "look_up", look_up):
            tab.look_up()
            for name, action, goes_on in (("another deck", lambda: tab.their_deck.setCurrentIndex(1), True),
                                          ("other games", lambda: tab.games.setValue(5), True),
                                          ("draw sim", tab.modes["draw"].click, False),
                                          ("full sim", tab.modes["sim"].click, True),
                                          ("another tab", lambda: tabs.setCurrentIndex(0), False),
                                          ("back", lambda: tabs.setCurrentIndex(1), True),
                                          ("the list", self.window.page.back_button.click, False)):
                with self.subTest(name):
                    self.wait(lambda: len(cancels) > 0)
                    before = len(cancels)
                    action()
                    self.assertTrue(all(cancel.is_set() for cancel in cancels[:before]))
                    if goes_on:
                        self.wait(lambda: len(cancels) > before)
                        self.assertFalse(cancels[-1].is_set())
                    self.assertEqual(len(cancels), before + goes_on)


class RunTest(SimScreens):
    def test_a_run_from_start_to_result(self):
        tab = self.open_tab()
        self.assertIn("Not run yet", self.shown())
        self.start(tab)
        self.assertFalse(any(choice.isEnabled() for choice in (*tab.modes.values(), tab.my_deck, tab.their_deck,
                                                               tab.games, tab.workers, tab.run_button)))
        self.wait(lambda: "0 of 1,000 games. Checking that Forge runs and can load the decks." in self.shown())
        self.assertEqual(self.shown()[:2], [PAIR, "Full sim, running"])
        self.assertIn("The result appears when every game is finished. Games are counted in batches of 50.",
                      self.shown())
        self.assertIn("Me1 WU Flyers, Opp1 BR Aggro: Running", self.cells("Win rate for every pair so far"))
        self.assertTrue(tab.cancel_button.hasFocus())
        self.sim.check_done()
        self.wait(lambda: "0 of 1,000 games" in self.shown())
        self.sim.play(50, 720)
        self.wait(lambda: "50 of 1,000 games, about 12 minutes left" in self.shown())
        bar = tab.findChild(QProgressBar)
        self.assertEqual((bar.value(), bar.maximum(), spoken(bar)), (50, 1000, "Games finished"))
        self.sim.finish(decided(540, 457, (271, 468), (269, 529)) | {"draws": 3})
        self.end()
        self.assertEqual(self.shown()[:5], [PAIR, "Full sim, 1,000 games, 3 draws left out", "54.4%",
                                            "My win rate, half on the play and half on the draw", "95% range 51% to 57%"])
        self.assertTrue(all(choice.isEnabled() for choice in (*tab.modes.values(), tab.my_deck, tab.games)))
        self.assertTrue(tab.view.hasFocus())  # not a button: a key pressed twice must not start anything

    def test_the_result_has_a_table_with_a_chart_for_each_row(self):
        tab = self.open_tab()
        self.add_results(self.path, {(0, 0): decided(540, 457, (271, 468), (269, 529)), (0, 1): decided(30, 10)})
        self.choose(tab, mine=1)
        self.choose(tab, mine=0)
        cells = self.cells("Full sim result")
        self.assertEqual(cells[:cells.index("50/50 blend")], ["", "Win rate", "95% range", "Games", "Win rate and 95% range",
                                                             "30%", "50%", "70%"])
        self.assertEqual([cell for cell in cells if cell.startswith("On the play")],
                         ["On the play", "On the play, Win rate: 57.9%", "On the play, 95% range: 53% to 62%",
                          "On the play, Games: 468"])
        self.assertEqual([chart.accessibleName() for chart in tab.view.findChildren(sim_tab.RangeChart)],
                         ["54.4%, 95% range 51% to 57%", "57.9%, 95% range 53% to 62%", "50.9%, 95% range 47% to 55%",
                          "54.2%, 95% range 51% to 57%"])
        # A pair with no logged first player has no blend.
        self.choose(tab, theirs=1)
        self.assertEqual(self.shown()[1:4], ["Full sim, 40 games", "75.0%",
                                             "My win rate in all games. A 50/50 blend needs games on the play and on the draw."])
        self.assertIn("On the play, Win rate: n/a", self.cells("Full sim result"))
        self.assertEqual(len(tab.view.findChildren(sim_tab.RangeChart)), 1)

    def test_every_pair_so_far(self):
        self.path = self.built()
        self.add_results(self.path, {(0, 0): even(60, 40), (0, 1): even(40, 60), (1, 0): even(50, 50)})
        self.open()
        self.open_tests()
        cells = self.cells("Win rate for every pair so far")
        self.assertEqual(cells[:4], ["My deck", "Opp1 BR Aggro", "55% chance", "Opp2 BG Value"])
        self.assertEqual(cells[4:6], ["45% chance", "Expected, weighted\nby chance"])
        rows = [cell.partition(": ")[2] for cell in cells if ": " in cell]
        self.assertEqual(rows, ["60.0%", "50% to 69%", "40.0%", "31% to 50%", "51.0%", "50.0%", "41% to 59%", "Not run",
                                "Needs both"])
        self.assertEqual([cell for cell in cells if cell.startswith("Me2")][-2:],
                         ["Me2 GW Tokens, Opp2 BG Value: Not run",
                          "Me2 GW Tokens, Expected, weighted by chance: Needs both"])

    def test_games_without_a_winner_are_named_and_the_pair_is_not_run(self):
        self.path = self.built()
        self.add_results(self.path, {(0, 0): dict(sealed_sim.EMPTY_STATS, draws=1, missing=2),
                                     (0, 1): even(5, 5) | {"draws": 1, "missing": 1}})
        self.open()
        tab = self.open_tests()
        self.assertEqual(self.shown()[:2], [PAIR, "Not run yet. The last run decided no game: 1 draw and 2 games with no "
                                                  "result."])
        self.choose(tab, theirs=1)
        self.assertEqual(self.shown()[1], "Full sim, 12 games, 1 draw and 1 game with no result left out")

    def test_cancel_says_it_is_stopping_until_forge_has_ended(self):
        tab = self.open_tab()
        self.sim.ended.clear()
        self.start(tab)
        self.sim.play(50, 60)
        self.wait(lambda: any(text.startswith("50 of") for text in self.shown()))
        tab.cancel_button.click()
        self.assertEqual((tab.cancel_button.text(), tab.cancel_button.isEnabled()), ("Stopping...", False))
        self.assertIn("50 of 1,000 games. Forge is being stopped.", self.shown())
        self.assertFalse(tab.run_button.isEnabled())
        self.assertTrue(self.window.testing)
        self.sim.ended.set()
        self.end()
        self.assertFalse((self.path / "results.csv").exists())
        self.assertIn("Not run yet", self.shown())  # this fake left no logs
        self.assertTrue(tab.run_button.isEnabled())

    def test_a_failed_run_shows_the_engines_message_until_the_next_run(self):
        self.built("Week 5")
        tab = self.open_tab()
        self.start(tab)
        output = "\n".join(f"at forge.card.{'X' * 90}.<init>(Line:{i})" for i in range(25))[-2500:]
        self.sim.fail(SimError("Test game Me1 vs Opp1: Forge did not report a game result. End of its output:\n\n" + output
                               + "\n\nCheck the Forge path, and that every card exists in your Forge version."))
        self.end()
        error, details = tab.view.findChild(look.ErrorLabel), tab.view.findChild(QPlainTextEdit)
        self.assertEqual(error.text(), "Test game Me1 vs Opp1: Forge did not report a game result. End of its output:\n"
                                       "Check the Forge path, and that every card exists in your Forge version.")
        self.assertTrue(error.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse)
        self.assertTrue(error.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.assertEqual((details.toPlainText(), details.isReadOnly(), spoken(details)),
                         (output, True, "The end of Forge's output"))
        self.assertEqual(details.horizontalScrollBar().maximum(), 0)  # long lines wrap
        self.assertIn("The test of Week 6 failed. Test game Me1 vs Opp1: Forge did not report a game result. End of its "
                      "output:", self.announced())
        # It's still there after another matchup, and belongs to this test only.
        self.window.page.back_button.click()
        self.open_tests("Week 5")
        self.assertIsNone(self.tab().view.findChild(look.ErrorLabel))
        self.window.page.back_button.click()
        tab = self.open_tests()
        self.assertTrue(tab.view.findChild(look.ErrorLabel))
        self.choose(tab, theirs=1)
        self.assertIsNone(tab.view.findChild(look.ErrorLabel))
        self.choose(tab, theirs=0)
        self.start(tab)
        self.assertIsNone(tab.view.findChild(look.ErrorLabel))

    def test_only_the_start_and_the_end_are_announced(self):
        tab = self.open_tab()
        self.announce.reset_mock()
        self.start(tab)
        self.sim.check_done()
        for _ in range(20):
            self.sim.play(50, 60)
        self.sim.finish(even(600, 400))
        self.end()
        self.assertEqual(self.announced(), [f"Test started: {PAIR}", "The test of Week 6 is finished"])

    def test_names_are_shown_as_plain_characters(self):
        decks = screens.result(name=screens.MARKUP)
        tab = self.open_tab(decks=decks)
        name = f"Me1 {screens.MARKUP}"
        self.assertEqual((tab.my_deck.currentText(), self.shown()[0]), (name, f"{name} against Opp1 BR Aggro"))
        self.assertIn(name, self.cells("Win rate for every pair so far"))


class ResumeTest(SimScreens):
    """These runs go through the real run_sim, with a fake Forge whose seat 1 wins every game."""

    def setUp(self):
        super().setUp()
        self.launches, self.hold, self.script = [], None, None
        patch = mock.patch.object(sealed_sim, "run_sim", self.real_run_sim)
        patch.start()
        self.addCleanup(patch.stop)
        forge = fake_forge(self.play, self.launches)
        forge.__enter__()
        self.addCleanup(forge.__exit__, None, None, None)
        output = mock.patch("sys.stdout", new_callable=io.StringIO)
        output.start()
        self.addCleanup(output.stop)

    real_run_sim = staticmethod(sealed_sim.run_sim)

    def play(self, proc):
        """self.hold batches finish, and the next ones run until they're killed."""
        games = forge_games(proc.cmd)
        if self.script:
            return self.script(proc)
        # A batch can be one game too, so the test game is the one that was launched first.
        if self.hold is not None and proc is not self.launches[0] and sum(p is not proc
                                                                          for p in self.launches[1:]) >= self.hold:
            return runs_until_killed(proc)
        return "".join(win(number) for number in range(1, games + 1))

    def press(self, button):
        self.launches.clear()
        button.click()

    def buttons(self, tab):
        return [button.text() for button in (tab.run_button, tab.start_over_button) if button.isVisible()
                and button.isEnabled()]

    def cancel_at(self, tab, games):
        self.wait(lambda: any(text.startswith(f"{games} of") and "Checking" not in text for text in self.shown()))
        tab.cancel_button.click()
        self.end()

    def test_cancel_then_resume_after_a_restart_then_start_over(self):
        tab = self.open_tab()
        self.choose(tab, games=200)
        tab.workers.setValue(1)
        self.hold = 2
        self.press(tab.run_button)
        self.cancel_at(tab, 100)
        self.assertTrue(all(proc.poll() is not None for proc in self.launches))
        self.assertEqual(self.shown()[:3], [PAIR, "Full sim, stopped", "Stopped at 100 of 200 games. Finished games are "
                                                                       "kept."])
        self.assertEqual(tab.view.findChild(QProgressBar).value(), 100)
        self.assertEqual(self.buttons(tab), ["Resume", "Start over"])
        # Another window knows it from the matchup's files alone.
        self.window.close()
        self.open()
        tab, self.hold = self.open_tests(), None
        self.assertEqual((tab.games.value(), self.buttons(tab)), (200, ["Resume", "Start over"]))
        self.press(tab.run_button)
        self.end()
        self.assertEqual(sorted(forge_games(proc.cmd) for proc in self.launches), [1, 50, 50])
        self.assertIn("Full sim, 200 games", self.shown())
        self.assertEqual(self.buttons(tab), ["Start over"])
        # More games go on from these; fewer are finished already.
        tab.games.setValue(300)
        self.settle()
        self.assertEqual(self.buttons(tab), ["Run full sim", "Start over"])
        self.assertIn("200 of 300 games are finished. A run plays the others.", self.shown())
        tab.games.setValue(100)
        self.settle()
        self.assertEqual(self.buttons(tab), ["Start over"])
        # Start over that ends while Forge is being checked: the old games are still there.
        self.script = runs_until_killed
        tab.games.setValue(300)
        self.settle()
        self.press(tab.start_over_button)
        self.wait(lambda: any(text.startswith("0 of 300 games. Checking") for text in self.shown()))
        tab.cancel_button.click()
        self.end()
        self.script = None
        self.assertIn("200 of 300 games are finished. A run plays the others.", self.shown())
        # Start over plays everything again. Its result replaces the old one only at the end.
        tab.games.setValue(200)
        self.settle()
        tab.workers.setValue(1)
        self.hold, before = 1, (self.path / "results.csv").read_bytes()
        self.press(tab.start_over_button)
        self.cancel_at(tab, 50)
        self.assertEqual((self.path / "results.csv").read_bytes(), before)
        self.assertEqual(self.shown()[1:3], ["50 of 200 games are finished. A run plays the others.", "Full sim, 200 games"])
        self.assertEqual(self.buttons(tab), ["Resume", "Start over"])

    def test_a_number_of_games_that_cannot_be_kept_is_named(self):
        tab = self.open_tab()
        (self.path / "matchup.json").write_text("{", encoding="utf-8")
        notice = ("The number of games can't be kept\nmatchup.json in Week 6 can't be saved. After a restart, or after you "
                  "choose another test, enter the same number again to go on with this one.")

        def notices():
            return [label.text() for label in self.tab().view.findChildren(look.NoticeLabel)]
        self.choose(tab, games=200)
        tab.workers.setValue(1)
        self.hold = 1
        self.press(tab.run_button)
        self.wait(lambda: self.window.testing.done == 50)
        self.assertEqual(notices(), [notice])  # while it runs: closing the app may be next
        self.assertTrue(tab.cancel_button.hasFocus())
        self.assertIn("The number of games can't be kept", self.announced())
        # The page still has the number, also after another page.
        self.window.page.back_button.click()
        tab = self.open_tests()
        self.assertEqual((notices(), tab.games.value()), ([notice], 200))
        self.cancel_at(tab, 50)
        self.assertIn("Stopped at 50 of 200 games. Finished games are kept.", self.shown())
        self.window.page.back_button.click()
        tab = self.open_tests()
        self.assertEqual((notices(), tab.games.value(), self.buttons(tab)), ([notice], 200, ["Resume", "Start over"]))
        self.choose(tab, theirs=1)
        self.assertEqual((notices(), tab.games.value()), ([], 1000))
        self.assertEqual((self.path / "matchup.json").read_text(encoding="utf-8"), "{")
        # The next run can save it.
        (self.path / "matchup.json").unlink()
        self.choose(tab, theirs=0, games=200)
        self.hold = None
        self.press(tab.run_button)
        self.end()
        self.assertEqual((notices(), self.buttons(tab)), ([], ["Start over"]))

    def test_goldfish_games_can_be_found_again_without_matchup_json(self):
        tab = self.open_tab()
        (self.path / "matchup.json").write_text("{", encoding="utf-8")
        self.choose(tab, "goldfish", games=5)
        tab.new_match.click()
        tab.workers.setValue(1)
        self.hold = 2
        self.launches.clear()
        self.settle()
        tab.run_button.click()  # its batches are single games, as the test game
        self.wait(lambda: self.window.testing.done == 2)
        tab.cancel_button.click()
        self.end()
        notice = ("The number of games can't be kept\nmatchup.json in Week 6 can't be saved. After a restart, or after you "
                  "choose another test, enter the same number again and set New match for every game as it was to go on with "
                  "this one.")
        self.assertEqual([label.text() for label in tab.view.findChildren(look.NoticeLabel)], [notice])
        self.window.close()
        self.open()
        tab = self.open_tests()
        self.choose(tab, "goldfish", games=5)
        self.assertEqual(self.buttons(tab), ["Run goldfish"])  # with only one of the two
        tab.new_match.click()
        self.settle()
        self.assertEqual(self.buttons(tab), ["Resume", "Start over"])
        self.assertIn("Stopped at 2 of 5 games. Finished games are kept.", self.shown())

    def test_goldfish_games_without_a_first_player_are_named(self):
        def script(proc):
            lines = "Turn: Turn 1 (Ai(1)-x)\nGame Outcome: Turn 6\n"
            return "".join((lines if number > 1 else "") + win(number) for number in range(1, forge_games(proc.cmd) + 1))
        tab, self.script = self.open_tab(), script
        for games, title in ((50, "Goldfish, 49 games against 40 Plains, 1 game with no logged first player left out"),
                             (100, "Goldfish, 98 games against 40 Plains, 2 games with no logged first player left out")):
            self.choose(tab, "goldfish", games=games)
            self.press(tab.run_button)
            self.end()
            self.assertEqual((self.shown()[1], self.buttons(tab)), (title, ["Start over"]))
        tab.games.setValue(50)
        self.settle()
        self.assertEqual((self.shown()[1], self.buttons(tab)), (title, ["Start over"]))
        # A result that isn't from these logs: nothing tells how many it leaves out.
        self.add_results(self.path, {(0, 0): {"tally": {("on_play", True, 5): 2, (None, True, 6): 1}}}, goldfish=True)
        tab.look_up()
        self.settle()
        self.assertEqual(self.shown()[1:3], ["All 50 games are finished, but the result below isn't from these games. Resume "
                                             "makes theirs.", "Goldfish, 2 games against 40 Plains"])
        self.assertEqual(self.buttons(tab), ["Resume", "Start over"])

    def test_a_result_that_could_not_be_saved_is_made_by_resume_also_beside_an_older_one(self):
        tab, real = self.open_tab(), matchups.replace_file

        def replace_file(file, data):
            if file.name == "results.txt":
                raise PermissionError(13, "Permission denied", str(file))
            real(file, data)
        self.choose(tab, games=50)
        self.press(tab.run_button)
        self.end()
        self.script = lambda proc: "".join(win(number, 2) for number in range(1, forge_games(proc.cmd) + 1))
        with mock.patch.object(matchups, "replace_file", replace_file):
            self.press(tab.start_over_button)
            self.end()
        self.assertIn("the result couldn't be saved.", tab.view.findChild(look.ErrorLabel).text())
        self.window.close()
        self.open()
        tab = self.open_tests()
        self.assertEqual(self.shown()[:4], [PAIR, "All 50 games are finished, but the result below isn't from these games. "
                                                  "Resume makes theirs.", "Full sim, 50 games", "100.0%"])
        self.assertEqual(self.buttons(tab), ["Resume", "Start over"])
        self.press(tab.run_button)
        self.end()
        self.assertEqual([forge_games(proc.cmd) for proc in self.launches], [1])
        self.assertEqual((self.shown()[2], self.buttons(tab)), ("0.0%", ["Start over"]))

    def test_goldfish_games_without_a_first_player_need_no_resume(self):
        tab = self.open_tab()
        self.choose(tab, "goldfish", games=100)
        self.press(tab.run_button)  # this fake never logs who plays first
        self.end()
        self.assertEqual(self.shown(), ["How fast Me1 WU Flyers wins", "Not run yet. The last run has no result: 100 games "
                                                                       "with no logged first player."])
        self.assertEqual(self.buttons(tab), ["Start over"])

    def test_a_matchup_folder_that_goes_away_ends_the_run_and_every_forge(self):
        tab = self.open_tab()
        moved = self.dir / "moved"

        def play(proc):
            if proc is self.launches[0]:  # the test game
                return win(1)
            if proc is not self.launches[1]:  # the other worker's batch, if it gets that far
                return runs_until_killed(proc)
            self.path.rename(moved)
            return "".join(win(number) for number in range(1, 51))
        self.script = play
        self.press(tab.run_button)
        self.end()
        self.assertTrue(all(proc.poll() is not None for proc in self.launches))
        self.assertTrue(tab.view.findChild(look.ErrorLabel).text())
        self.assertFalse(self.path.exists())
        self.window.page.back_button.click()
        self.assertEqual(self.rows(), [])

    def test_leaving_the_page_goes_on_and_no_forge_is_left(self):
        tab = self.open_tab()
        self.hold = 0
        self.press(tab.run_button)
        self.wait(lambda: len(self.launches) == 3)  # the test game, and both workers' batches
        self.window.page.back_button.click()
        self.assertTrue(self.window.testing)
        self.assertTrue(all(proc.poll() is None for proc in self.launches[1:]))
        self.window.testing.cancel.set()
        self.wait(lambda: not self.window.testing)
        self.assertTrue(all(proc.poll() is not None for proc in self.launches))

    def test_closing_the_window_waits_for_forge_without_freezing_and_keeps_the_games(self):
        tab = self.open_tab()
        self.choose(tab, games=200)
        tab.workers.setValue(1)
        self.hold = 1
        self.press(tab.run_button)
        self.wait(lambda: self.window.testing and self.window.testing.done == 50 and len(self.launches) == 3)
        self.window.close()
        app.activeModalWidget().button(Close).click()
        self.assertTrue(self.window.isVisible())
        self.wait(lambda: not self.window.isVisible())
        self.assertTrue(all(proc.poll() is not None for proc in self.launches))
        plan = matchups.read_plan(self.path)
        self.assertEqual(sims.look_up(self.path, plan, Test("sim", 0, 0), str(self.forge), threading.Event()).finished, 50)


class OneTestTest(SimScreens):
    """One test at a time in the whole app. It belongs to the window."""

    def setUp(self):
        super().setUp()
        self.other = self.built("Week 5")
        self.tab_ = self.open_tab()
        self.choose(self.tab_, mine=1, theirs=1)

    def test_the_run_goes_on_behind_other_pages_and_coming_back_shows_it(self):
        self.start(self.tab_)
        self.window.page.tabs.setCurrentIndex(0)
        self.sim.play(50, 60)
        self.window.page.back_button.click()
        self.sim.play(50, 60)
        self.wait(lambda: self.window.testing.done == 100)
        page = self.open_row([path.name for path in self.window.list.paths].index("Week 6"))
        self.assertIs(page.tabs.currentWidget(), page.tests)
        self.settle()
        self.assertEqual(self.shown()[:3], ["Me2 GW Tokens against Opp2 BG Value", "Full sim, running",
                                            "100 of 1,000 games, about 1 minute left"])
        self.assertEqual((page.tests.my_deck.currentIndex(), page.tests.their_deck.currentIndex()), (1, 1))
        self.assertFalse(page.tests.run_button.isEnabled() or page.tests.my_deck.isEnabled())
        self.assertTrue(page.tests.cancel_button.hasFocus())
        self.assertIn("Me2 GW Tokens, Opp2 BG Value: Running", self.cells("Win rate for every pair so far"))
        self.sim.play(50, 60)
        self.wait(lambda: "150 of 1,000 games, about 1 minute left" in self.shown())
        self.sim.finish(even(600, 400))
        self.end()
        self.assertIn("60.0%", self.shown())

    def test_another_matchup_says_which_one_is_tested_and_its_draw_sim_still_works(self):
        self.start(self.tab_)
        self.window.page.back_button.click()
        tab = self.open_tests("Week 5")
        notice = tab.view.findChild(look.NoticeLabel)
        self.assertEqual(notice.text(), "Week 6 is being tested\nOnly one test can run at a time. Draw sim works now too.")
        self.assertFalse(tab.run_button.isEnabled())
        self.assertTrue(tab.my_deck.isEnabled())
        self.choose(tab, "draw")
        self.assertTrue(tab.run_button.isEnabled())
        with mock.patch.object(sims, "draw_sim", side_effect=SimError("No cards.")):
            tab.run_button.click()
            self.wait(lambda: not tab.drawing)
        self.assertIn("No cards.", self.shown())
        self.choose(tab, "sim")
        self.sim.finish(even(600, 400))
        self.end()
        self.assertIsNone(tab.view.findChild(look.NoticeLabel))
        self.assertTrue(tab.run_button.isEnabled())
        self.assertFalse((self.other / "results.csv").exists())
        self.assertTrue((self.path / "results.csv").exists())

    def test_a_test_that_ends_while_the_list_is_open_shows_there(self):
        self.start(self.tab_)
        self.window.page.back_button.click()
        self.assertEqual({row[1] for row in self.rows()}, {"Decks built"})
        self.sim.finish(even(600, 400))
        self.wait(lambda: not self.window.testing)
        self.assertIn(["Week 6", "Tested", "60.0%, Me2 GW Tokens against Opp2 BG Value"], [row[:3] for row in self.rows()])

    def test_a_build_can_run_beside_a_test(self):
        self.start(self.tab_)
        self.window.page.back_button.click()
        dialog = self.new_dialog()
        self.fill(dialog, name="Week 7")
        dialog.build_button.click()
        self.window.activateWindow()
        self.wait(lambda: self.build.thread)
        self.sim.finish(even(600, 400))  # ends while the other matchup is being built
        self.wait(lambda: not self.window.testing)
        self.assertTrue(self.window.building)
        self.build.finish()
        self.end_build()
        self.assertEqual(self.window.page.path.name, "Week 7")
        self.assertTrue(self.window.page.tabs.isTabEnabled(1))


class CloseTest(SimScreens):
    def question(self):
        self.window.close()
        self.assertTrue(self.window.isVisible())
        return app.activeModalWidget()

    def test_closing_during_a_test_asks_first(self):
        tab = self.open_tab()
        self.start(tab)
        question = self.question()
        self.assertEqual(question.text(), "Week 6 is still being tested. If you close the app now, the test stops. The "
                                          "finished games are kept, so you can resume it later.")
        self.assertEqual(question.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual((question.button(Cancel).text(), question.defaultButton()),
                         ("Keep testing", question.button(Cancel)))
        question.button(Cancel).click()
        app.processEvents()
        self.assertFalse(self.window.testing.cancel.is_set())
        self.sim.ended.clear()
        self.question().button(Close).click()
        self.assertTrue(self.window.testing.cancel.is_set())
        for _ in range(3):  # Forge hasn't ended yet, whatever is pressed
            self.window.close()
            app.processEvents()
            self.assertTrue(self.window.isVisible())
            self.assertIsNone(app.activeModalWidget())
        self.assertEqual(self.window.windowTitle(), "Stopping the test...")
        self.assertIn("Stopping...", [button.text() for button in tab.findChildren(QPushButton)])
        self.sim.ended.set()
        self.wait(lambda: not self.window.isVisible())
        self.assertIsNone(self.window.testing)

    def test_a_test_that_ends_by_itself_while_the_question_is_open(self):
        tab = self.open_tab()
        self.start(tab)
        question = self.question()
        self.sim.finish(even(600, 400))
        self.end()
        question.button(Close).click()
        self.wait(lambda: not self.window.isVisible())
        self.assertTrue((self.path / "results.csv").exists())

    def test_closing_during_a_build_and_a_test_names_both(self):
        tab = self.open_tab()
        self.sim.ended.clear()
        self.start(tab)
        self.window.page.back_button.click()
        dialog = self.new_dialog()
        self.fill(dialog, name="Week 7")
        dialog.build_button.click()
        self.window.activateWindow()
        self.wait(lambda: self.build.thread)
        question = self.question()
        self.assertIn("Claude is still building decks.", question.text())
        self.assertIn("Week 6 is still being tested.", question.text())
        self.assertEqual(question.button(Cancel).text(), "Keep the app open")
        question.button(Close).click()
        self.assertTrue(self.window.isVisible())
        self.sim.ended.set()
        self.wait(lambda: not self.window.isVisible())

    def test_without_a_test_the_window_just_closes(self):
        self.open_tab()
        self.window.close()
        self.assertFalse(self.window.isVisible())


class ChatTest(SimScreens, chats.ChatTest):
    """The chat on the Decks tab during a test of the same matchup."""

    def setUp(self):
        super().setUp()
        self.path = self.matchup(*[chats.QUESTION, chats.REPLY] * 20)
        self.open()
        self.start(self.open_tests())

    def assert_newest_in_view(self, text):
        """The chat shows its newest message without scrolling. Until now its tab was hidden."""
        self.window.page.tabs.setCurrentIndex(0)
        self.settle()
        message = self.message()
        self.assertEqual(message.toPlainText(), text)
        view = self.chat.history.viewport()
        self.assertTrue(view.rect().contains(message.mapTo(view, QPoint(0, 0))))

    def test_neither_changes_the_other(self):
        self.window.page.back_button.click()
        page = self.open_row()
        self.assertIs(page.tabs.currentWidget(), page.tests)
        self.assertTrue(page.tests.cancel_button.hasFocus())
        self.assert_newest_in_view("It's cheap removal.")
        self.ask("Why?")
        self.sim.play(50, 60)
        self.wait(lambda: self.window.testing.done == 50)
        page.tabs.setCurrentWidget(page.tests)
        page.tests.cancel_button.setFocus()
        self.answer("Because.")
        self.assertTrue(page.tests.cancel_button.hasFocus())
        self.assertIn("50 of 1,000 games, about 1 minute left", self.shown())
        self.assert_newest_in_view("Because.")
        self.type("And")
        self.sim.finish(even(600, 400))
        self.end()
        self.assertEqual((app.focusWidget(), self.chat.question.toPlainText()), (self.chat.question, "And"))
        self.assertEqual([message["text"] for message in self.saved(self.path)[40:]], ["Why?", "Because."])
        page.tabs.setCurrentWidget(page.tests)
        self.assertIn("60.0%", self.shown())

    def test_closing_asks_only_about_the_test_and_waits_only_for_forge(self):
        self.sim.ended.clear()
        self.window.page.tabs.setCurrentIndex(0)
        self.ask("Why?")
        self.window.close()
        question = app.activeModalWidget()
        self.assertEqual(question.text(), "Week 6 is still being tested. If you close the app now, the test stops. The "
                                          "finished games are kept, so you can resume it later.")
        question.button(Close).click()
        self.assertTrue(self.window.isVisible())
        self.sim.ended.set()
        self.wait(lambda: not self.window.isVisible())
        self.assertTrue(self.chat.chat.request)  # Claude hasn't replied yet


class ForgeMissingTest(SimScreens):
    def test_a_missing_forge_is_explained_and_fixed_in_the_settings(self):
        gone = self.dir / "gone.jar"
        self.set_forge(gone)
        self.path = self.built()
        self.add_results(self.path, {(0, 0): even(60, 40)})
        self.open()
        tab = self.open_tests()
        notice = tab.view.findChild(look.NoticeLabel)
        self.assertEqual(notice.text(), sims.forge_problem(str(gone)))
        self.assertFalse(tab.run_button.isEnabled())
        self.assertIn("60.0%", self.shown())  # what is there still shows
        tab.settings_button.click()
        dialog = app.activeModalWidget()
        dialog.forge_jar.setText(str(self.forge))
        dialog.accept()
        self.settle()
        self.assertIsNone(tab.view.findChild(look.NoticeLabel))
        self.assertTrue(tab.run_button.isEnabled())
        self.start(tab)
        self.assertEqual(self.sim.calls[0][2].forge, str(self.forge))

    def test_missing_java_is_explained_and_the_draw_sim_needs_neither(self):
        self.set_forge(self.dir / "forge.jar")
        (self.dir / "forge.jar").write_text("", encoding="utf-8")
        with mock.patch.object(sims.shutil, "which", return_value=None):
            tab = self.open_tab()
            self.assertIn("Java wasn't found\nForge needs Java 17 or newer.", tab.view.findChild(look.NoticeLabel).text())
            self.assertTrue(tab.settings_button.isVisible())
            self.assertFalse(tab.run_button.isEnabled())
            self.choose(tab, "goldfish")
            self.assertFalse(tab.run_button.isEnabled())
            self.choose(tab, "draw")
            self.assertTrue(tab.run_button.isEnabled())
            self.assertIsNone(tab.view.findChild(look.NoticeLabel))

    def test_a_forge_that_goes_away_after_the_page_was_read_starts_nothing(self):
        tab = self.open_tab()
        self.forge.unlink()
        tab.run_button.click()
        self.end()
        self.assertEqual(self.sim.calls, [])
        self.assertEqual([label.text() for label in tab.view.findChildren(look.ErrorLabel)],
                         [sims.forge_problem(str(self.forge))])  # once, not as a notice and an error


class GoldfishTest(SimScreens):
    def test_the_result_has_two_charts_and_a_table(self):
        self.path = self.built()
        rounds = {("on_play", True, 5): 3, ("on_play", True, 8): 27, ("on_play", False, 33): 1, ("on_draw", True, 8): 4,
                  ("on_draw", True, 10): 2}
        self.add_results(self.path, {(0, 0): {"tally": rounds}}, goldfish=True)
        self.open()
        tab = self.open_tests()
        self.choose(tab, "goldfish")
        self.assertEqual(self.shown()[:8], [
            "How fast Me1 WU Flyers wins", "Goldfish, 37 games against 40 Plains",
            "On the play", "Median win in round 8. Middle half: round 8.", "Wins in each round", "Forge round",
            "On the draw", "Median win in round 8. Middle half: rounds 8 to 9.5."])
        charts = tab.view.findChildren(sim_tab.WinsChart)
        self.assertEqual([chart.accessibleName() for chart in charts],
                         ["Wins in each round. Round 5: 3, round 8: 27", "Wins in each round. Round 8: 4, round 10: 2"])
        self.assertEqual([(list(chart.rounds), chart.step, chart.top) for chart in charts],
                         [([5, 6, 7, 8, 9, 10], 10, 30)] * 2)
        cells = self.cells("Goldfish result")
        self.assertEqual([cell.partition(": ")[2] for cell in cells if cell.startswith("On the play,")],
                         ["31", "30", "1", "8", "8"])
        self.choose(tab, mine=1)
        self.assertIn("Not run yet", self.shown())

    def test_a_side_without_wins_has_no_chart(self):
        self.path = self.built()
        rounds = {("on_draw", True, 7): 1, ("on_play", False, 33): 2}
        self.add_results(self.path, {(0, 0): {"tally": rounds}}, goldfish=True)
        self.open()
        tab = self.open_tests()
        self.choose(tab, "goldfish")
        self.assertIn("No wins with a known round.", self.shown())
        self.assertEqual(len(tab.view.findChildren(sim_tab.WinsChart)), 1)
        self.assertIn("On the play, Median round: n/a", self.cells("Goldfish result"))


class DrawSimTest(SimScreens):
    def report(self, angel, pacifism):
        return {"mulligan_rate": 0.12, "mulligan_to_5": 0.01, "land_drops": {2: 0.99, 3: 0.92, 4: 0.77, 5: 0.6},
                "castable_on_curve": 0.7, "spells": {
                    "Pacifism": {"copies": 1, "colors_by_mv": 0.9, "on_curve": pacifism},
                    "Serra Angel": {"copies": 2, "colors_by_mv": 0.86, "on_curve": angel}}}

    def test_the_result_lists_the_hardest_spell_first(self):
        tab = self.open_tab()
        self.choose(tab, "draw")
        self.assertIn("Not run yet", self.shown())
        go = threading.Event()
        self.addCleanup(go.set)

        def draw_sim(path, file):
            go.wait(30)
            self.asked = path, file
            return self.report(0.56, 0.84), self.report(0.67, 0.5), {"Pacifism": "{1}{W}", "Serra Angel": "{3}{W}{W}"}
        with mock.patch.object(sims, "draw_sim", draw_sim):
            tab.run_button.click()
            self.assertFalse(tab.run_button.isEnabled())
            self.assertIn("Draw sim, running", self.shown())
            go.set()
            self.wait(lambda: not tab.drawing)
        self.assertEqual(self.asked, (self.path, "me1_WU-Flyers.dck"))
        self.assertEqual(self.shown()[:2], ["Opening hands and draws for Me1 WU Flyers",
                                            "Draw sim, 10,000 shuffles each on the play and on the draw"])
        cells = [cell for cell in self.cells("Whole deck") if ": " in cell]
        self.assertEqual(cells[:4], ["Spells I can cast on curve, On the play: 70%",
                                     "Spells I can cast on curve, On the draw: 70%",
                                     "Mulligan to 6 or 5, On the play: 12%", "Mulligan to 6 or 5, On the draw: 12%"])
        self.assertIn("5 lands by turn 5, On the draw: 60%", cells)
        spells = [cell for cell in self.cells("Each spell") if ": " in cell]
        self.assertEqual(spells, ["Serra Angel, Copies: 2", "Serra Angel, Colors ready, on the play: 86%",
                                  "Serra Angel, On curve, on the play: 56%", "Serra Angel, On curve, on the draw: 67%",
                                  "Pacifism, Copies: 1", "Pacifism, Colors ready, on the play: 90%",
                                  "Pacifism, On curve, on the play: 84%", "Pacifism, On curve, on the draw: 50%"])
        self.assertEqual(self.announced()[-2:], ["The draw sim is running", "The draw sim is finished"])
        self.choose(tab, mine=1)
        self.assertIn("Not run yet", self.shown())  # that was the other deck's

    def test_a_late_answer_about_another_deck_is_ignored(self):
        tab = self.open_tab()
        self.choose(tab, "draw")
        go, done = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def draw_sim(path, file):
            go.wait(30)
            done.set()
            raise SimError("late")
        with mock.patch.object(sims, "draw_sim", draw_sim):
            tab.run_button.click()
            task = tab.drawing
            self.choose(tab, mine=1)
            go.set()
            self.wait(lambda: task.error)
        self.assertNotIn("late", self.shown())
        self.assertTrue(tab.run_button.isEnabled())


class LayoutTest(SimScreens):
    def controls(self, tab):
        return [widget for widget in tab.findChildren(QWidget) if widget.isVisible() and widget.isEnabled()
                and widget.focusPolicy() & Qt.FocusPolicy.TabFocus
                and not isinstance(widget.parent(), sim_tab.QSpinBox)]

    def test_every_control_has_a_name_and_tab_reaches_it(self):
        self.set_forge("")
        tab = self.open_tab()
        for mode in tab.modes:
            self.choose(tab, mode)
            controls = self.controls(tab)
            self.assertEqual([type(control).__name__ for control in controls if not spoken(control)], [])
            controls[0].setFocus()
            visited = set()
            for _ in range(20):
                visited.add(self.window.focusWidget())
                self.window.focusNextChild()
            radios = set(tab.modes.values())  # the arrow keys move between these
            self.assertEqual(set(controls) - radios - visited, set())
        self.assertEqual([spoken(tab.games), spoken(tab.workers), spoken(tab.my_deck), spoken(tab.their_deck)],
                         ["Games", "Forge at once", "My deck", "Their deck"])

    def test_all_text_fits_also_with_long_names(self):
        long = "A very long deck name with many words in it, splash green"
        decks = screens.result(name=long)
        for deck in (*decks["my_decks"], *decks["opponent_decks"]):
            deck["name"] = long
        self.path = self.built(decks=decks)
        self.add_results(self.path, {(0, 0): even(600, 400), (0, 1): even(3, 1)})
        rounds = {("on_play", True, n): 1000 + n for n in range(1, 40)}
        self.add_results(self.path, {(0, 0): {"tally": rounds}}, goldfish=True)
        self.open()
        tab = self.open_tests()
        for size in ((1280, 760), (900, 600), (560, 500)):
            self.window.resize(*size)
            for mode in tab.modes:
                with self.subTest(mode, size=size):
                    self.choose(tab, mode)
                    self.assert_text_fits(tab)
                    self.assertEqual(tab.setup.horizontalScrollBar().maximum(), 0)
                    for button in (tab.run_button, tab.start_over_button):
                        if button.isVisible():
                            self.assertGreaterEqual(button.width(), button.sizeHint().width())
        self.choose(tab, "sim")
        self.start(tab)
        self.assert_text_fits(tab)

    def test_both_buttons_fit_side_by_side_also_in_a_short_window(self):
        tab = self.open_tab()
        self.window.resize(900, 400)  # the choices get a scroll bar
        for mode in ("sim", "goldfish"):
            self.choose(tab, mode)
            tab.start_over_button.show()
            app.processEvents()
            for button in (tab.run_button, tab.start_over_button):
                self.assertGreaterEqual(button.width(), button.sizeHint().width())
            self.assertEqual(tab.setup.horizontalScrollBar().maximum(), 0)


class LookTest(unittest.TestCase):
    """How the Test tab's own controls and charts are drawn."""

    def show(self, *widgets):
        page = QWidget()
        page.setStyleSheet(f"QWidget#page {{ background: {look.COLORS['panel']}; }}")
        page.setObjectName("page")
        layout = QVBoxLayout(page)
        for widget in widgets:
            layout.addWidget(widget)
        self.addCleanup(page.close)
        page.show()
        page.activateWindow()
        app.processEvents()
        return page

    def color_at(self, widget, x, y):
        point = widget.mapTo(widget.window(), QPoint(round(x), round(y)))
        image = widget.window().grab().toImage()
        scale = image.devicePixelRatio()
        return image.pixelColor(int((point.x() + 0.5) * scale), int((point.y() + 0.5) * scale)).getRgb()[:3]

    def near(self, color, name):
        return all(abs(a - b) <= 12 for a, b in zip(color, QColor(look.COLORS[name]).getRgb()))

    def test_a_progress_bar_is_gold_exactly_as_far_as_it_is(self):
        bar = QProgressBar(maximum=1000, value=450, textVisible=False)
        self.show(bar)
        for share, color in ((0.1, "gold"), (0.43, "gold"), (0.47, "track"), (0.9, "track")):
            self.assertTrue(self.near(self.color_at(bar, bar.width() * share, 4), color), share)

    def test_the_range_chart_puts_the_rate_and_its_range_on_the_scale(self):
        charts = [sim_tab.RangeChart(rate) for rate in ((0.6, 0.55, 0.65), (0.9, 0.8, 0.95), (0.1, 0.05, 0.2))]
        self.show(*charts)
        inside, above, below = charts
        self.assertTrue(self.near(self.color_at(inside, inside.x_of(0.6), 10), "gold"))
        self.assertTrue(self.near(self.color_at(inside, inside.x_of(0.56), 10), "gold"))
        self.assertFalse(self.near(self.color_at(inside, inside.x_of(0.68), 10), "gold"))
        self.assertFalse(self.near(self.color_at(inside, inside.x_of(0.35), 10), "gold"))
        # A rate off the scale is an arrow at that end.
        self.assertTrue(self.near(self.color_at(above, above.width() - 5, 10), "gold"))
        self.assertFalse(self.near(self.color_at(above, 5, 10), "gold"))
        self.assertTrue(self.near(self.color_at(below, 4, 10), "gold"))
        self.assertFalse(self.near(self.color_at(below, below.width() - 5, 10), "gold"))

    def test_the_wins_charts_bars_are_as_high_as_their_wins(self):
        chart = sim_tab.WinsChart({5: 10, 7: 20}, range(5, 8), 5, 20)
        self.show(chart)
        for turn, share in ((5, 0.5), (7, 1)):
            bar = chart.bar(turn)
            self.assertAlmostEqual(bar.height() / chart.bar(7).height(), share)
            self.assertTrue(self.near(self.color_at(chart, bar.center().x(), bar.center().y()), "gold"))
        self.assertFalse(self.near(self.color_at(chart, chart.bar(6).center().x(), chart.bar(7).center().y()), "gold"))

    def test_many_rounds_still_draw(self):
        for rounds in ({turn: 1 for turn in range(1, 1000)}, {7: 10 ** 9}, {7: 0}):  # 0: edited by hand
            image = QImage(400, 200, QImage.Format.Format_ARGB32)
            chart = sim_tab.WinsChart(rounds, range(min(rounds), max(rounds) + 1), *sim_tab.scale(max(rounds.values())))
            painter = QPainter(image)
            chart.render(painter, QPoint(0, 0))
            painter.end()

    def test_the_scale_has_round_steps(self):
        self.assertEqual([sim_tab.scale(most) for most in (0, 1, 4, 5, 27, 40, 41, 900)],
                         [(1, 1), (1, 1), (1, 4), (2, 6), (10, 30), (10, 40), (20, 60), (500, 1000)])

    def test_the_focus_is_visible_and_the_chosen_option_differs_by_shape(self):
        one, two, box, games, other = (sim_tab.QRadioButton("One"), sim_tab.QRadioButton("Two"), look.CheckBox("Box"),
                                       sim_tab.QSpinBox(), QLineEdit())
        self.show(other, one, two, box, games)
        for control in (one, box, games):
            other.setFocus()
            app.processEvents()
            size, before = control.size(), control.grab().toImage()
            control.setFocus()
            app.processEvents()
            self.assertNotEqual(control.grab().toImage(), before)
            self.assertEqual(control.size(), size)
            image = control.grab().toImage()  # its top edge, where a scale like 1.25 blends some pixels
            edge = [image.pixelColor(image.width() // 2, y).getRgb() for y in range(5)]
            self.assertTrue(any(self.near(color, "focus") for color in edge), (type(control).__name__, edge))
        self.assertEqual(games.height(), 36)
        other.setFocus()
        one.setChecked(True)
        app.processEvents()
        self.assertEqual(one.size().height(), two.size().height())

        def drawn(control):
            """The shape of its indicator, without its colors."""
            image = control.grab(control.rect().adjusted(0, 0, 30 - control.width(), 0)).toImage().convertToFormat(
                QImage.Format.Format_Grayscale8)
            return [image.pixelColor(x, y).lightness() > 90 for x in range(image.width()) for y in range(image.height())]
        self.assertNotEqual(drawn(one), drawn(two))
        empty = drawn(box)
        box.setChecked(True)
        app.processEvents()
        self.assertNotEqual(drawn(box), empty)


if __name__ == "__main__":
    unittest.main()
