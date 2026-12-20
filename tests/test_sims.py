"""Tests for the desktop app's tests of a matchup: results, finished games, runs and the draw sim. They run on plain
Python, in throwaway folders. Forge is always a fake."""
import csv
import io
import json
import os
import shutil
import sys
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import sealed_sim  # noqa: E402
from desktop import chats, matchups, sims  # noqa: E402
from desktop.sims import Test  # noqa: E402
from sealed_sim import SimError  # noqa: E402
from test_matchups import MatchupsTest, decided, make_link  # noqa: E402
from test_sealed_sim import (draw, fake_forge, first_deck, forge_games, game_results, runs_until_killed,  # noqa: E402
                             setUpModule, tearDownModule, win)  # noqa: F401


def stats(play=(12, 20), on_draw=(8, 20), **more):
    """A pair's stats with (wins, games) on each side."""
    wins = play[0] + on_draw[0]
    return decided(wins, play[1] + on_draw[1] - wins, play, on_draw) | more


def game(number, first, rounds, winner):
    """Forge's lines for one game: the seat that played first, the rounds and the winning seat."""
    return f"Turn: Turn 1 (Ai({first})-x)\nGame Outcome: Turn {rounds}\n" + win(number, winner)


class SimsTest(MatchupsTest):
    """A matchup whose decks were built, with a fake Forge whose seat 1 plays first and wins every game in round 6."""

    def setUp(self):
        super().setUp()
        self.forge = self.dir / "forge.exe"  # not a jar, so it needs no Java
        self.forge.write_text("", encoding="utf-8")
        self.launches, self.steps, self.cancel = [], [], threading.Event()
        self.path = self.built()
        self.plan = matchups.read_plan(self.path)

    def play(self, proc):
        return "".join(game(number, 1, 6, 1) for number in range(1, forge_games(proc.cmd) + 1))

    def run_test(self, test, script=None, start_over=False, plan=None):
        """Run a test as the app does. Returns whether it finished."""
        self.launches.clear()
        self.steps.clear()
        with fake_forge(script or self.play, self.launches), mock.patch("sys.stdout", new_callable=io.StringIO):
            return sims.run(self.path, plan or self.plan, test, str(self.forge), start_over, self.cancel,
                            lambda *step: self.steps.append(step))

    def decks_of(self, proc):
        return tuple(proc.cmd[proc.cmd.index("-d") + 1:][:2])

    def refused(self, test, **options):
        """The message of a run that must not start Forge."""
        with self.assertRaises((SimError, OSError)) as cm:
            self.run_test(test, **options)
        self.assertEqual(self.launches, [])
        return matchups.explain(cm.exception)

    def look_up(self, test=Test("sim", 0, 0), cancel=None):
        """What the page reads, also after a restart: it has only the files."""
        return sims.look_up(self.path, self.plan, test, str(self.forge), cancel or threading.Event())

    def command_line(self, pairs, goldfish=False):
        """What the command line leaves for these stats: its result files, dated after the decks and the logs."""
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            (sealed_sim.goldfish_report if goldfish else sealed_sim.report)(self.plan, pairs, self.path)
        for file in self.path.glob("goldfish.*" if goldfish else "results.*"):
            self.at(file, 2026, 12, 2)
        for log in self.path.glob("logs/*"):
            self.at(log, 2026, 12, 1)

    def run_command(self, *command):
        """Run sim or goldfish on the command line, with the same fake Forge."""
        self.launches.clear()
        with fake_forge(self.play, self.launches), mock.patch("sys.stdout", new_callable=io.StringIO), mock.patch.object(
                sys, "argv", ["sealed_sim.py", *command, "--forge", str(self.forge), "--out", str(self.path),
                              "--workers", "1"]):
            sealed_sim.main()

    def unwritable(self, *names, after=0):
        """Replacing these files fails, from the next time on after it worked that often."""
        real, tries = matchups.os.replace, []

        def replace(new, file):
            if Path(file).name in names:
                tries.append(file)
                if len(tries) > after:
                    raise PermissionError(13, "Permission denied", str(file))
            real(new, file)
        return mock.patch.object(matchups.os, "replace", replace)

    def rows(self, name="results.csv"):
        with open(self.path / name, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def text(self, name):
        return (self.path / name).read_text(encoding="utf-8")

    def logs(self):
        return sorted(file.name for file in (self.path / "logs").iterdir())

    def files(self):
        return {str(file.relative_to(self.path)): file.read_bytes() for file in self.path.rglob("*") if file.is_file()}


class ResultsTest(SimsTest):
    def results(self, mode="sim"):
        return self.look_up(Test(mode, 0)).results

    def test_the_command_lines_results_are_read_and_pairs_that_did_not_run_have_none(self):
        self.command_line({(0, 0): stats(missing=2), (1, 1): decided(3, 1)})
        results = self.results()
        self.assertEqual({pair for pair, found in results.items() if sims.headline(found)}, {(0, 0), (1, 1)})
        self.assertEqual(results[0, 0], stats(missing=2))
        # A fresh matchup, and one with a results file where nothing was decided.
        (self.path / "results.csv").unlink()
        self.assertEqual(self.results(), {})
        self.command_line({(0, 1): dict(sealed_sim.EMPTY_STATS, draws=3)})
        self.assertFalse(any(map(sims.headline, self.results().values())))

    def test_the_rates_are_those_of_results_txt(self):
        self.command_line({(0, 0): stats((30, 40), (20, 50)), (0, 1): decided(9, 3, None, (8, 10))})
        both, one_side = self.results()[0, 0], self.results()[0, 1]
        blend, play, on_draw, every = sims.rates(both)
        self.assertEqual([(title, games) for title, games, _ in (blend, play, on_draw, every)],
                         [("50/50 blend", 90), ("On the play", 40), ("On the draw", 50), ("All games", 90)])
        self.assertEqual(blend[2], sealed_sim.blend(30, 40, 20, 50))
        self.assertEqual((play[2][0], on_draw[2][0], every[2][0]), (0.75, 0.4, 50 / 90))
        self.assertEqual(play[2][1:], sealed_sim.wilson(30, 40))
        self.assertIn(f"{sims.headline(both)[0]:.1%}  (", self.text("results.txt"))
        # No games on the play: no blend, so the number for all games stands in, as in results.txt.
        self.assertEqual([rate for _, _, rate in sims.rates(one_side)][:2], [None, None])
        self.assertEqual(sims.headline(one_side)[0], 0.75)

    def test_the_expected_rate_needs_every_pair_of_the_deck(self):
        self.command_line({(0, 0): stats((20, 20), (20, 20)), (1, 0): stats(), (1, 1): stats()})
        self.assertIsNone(sims.expected(self.plan, self.results(), 0))
        self.command_line({(0, 0): stats((20, 20), (20, 20)), (0, 1): stats((0, 20), (0, 20))})
        self.assertEqual(sims.expected(self.plan, self.results(), 0), 0.5)
        self.assertIn("likelihood): 50.0%", self.text("results.txt"))

    def test_results_older_than_the_plan_or_a_deck_are_not_shown(self):
        for mode, goldfish in (("sim", False), ("goldfish", True)):
            sides = {"tally": {("on_play", True, 5): 2}}
            self.command_line({pair: sides for pair in ((0, 0), (1, 0))} if goldfish else
                              {(0, 0): stats(), (1, 0): stats()}, goldfish)
            with self.subTest(mode):
                self.assertTrue({(0, 0), (1, 0)} <= set(self.results(mode)))
                deck = self.path / "decks" / self.plan["mine"][0]["file"]
                self.at(deck, 2026, 12, 3)
                self.assertNotIn((0, 0), self.results(mode))
                self.assertIn((1, 0), self.results(mode))
                self.at(deck, 2026, 12, 1)
                self.at(self.path / "plan.json", 2026, 12, 3)
                self.assertEqual(self.results(mode), {})
                self.at(self.path / "plan.json", 2026, 12, 1)

    def test_decks_with_the_same_name_keep_their_own_results(self):
        self.rename("Me", "Opp")
        self.command_line({(0, 0): decided(1, 9), (0, 1): decided(2, 8), (1, 0): decided(3, 7), (1, 1): decided(4, 6)})
        self.assertEqual({pair: found["me"] for pair, found in self.results().items()},
                         {(0, 0): 1, (0, 1): 2, (1, 0): 3, (1, 1): 4})
        tally = {(0, 0): {"tally": {("on_play", True, 5): 3}}, (1, 0): {"tally": {("on_play", True, 7): 4}}}
        self.command_line(tally, goldfish=True)
        self.assertEqual([self.results("goldfish")[i, 0]["on_play"]["wins"] for i in (0, 1)], [3, 4])
        # One of the rows was removed by hand: nothing tells whose the others are.
        lines = self.text("results.csv").splitlines(keepends=True)
        (self.path / "results.csv").write_text("".join(lines[:-1]), encoding="utf-8")
        self.assertEqual(self.results(), {})

    def rename(self, mine, theirs):
        plan = json.loads(self.text("plan.json"))
        for side, name in (("mine", mine), ("theirs", theirs)):
            for deck in plan[side]:
                deck["label"] = name
        (self.path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        self.at(self.path / "plan.json", 2026, 12, 1)
        self.plan = matchups.read_plan(self.path)

    def test_rows_in_another_order_still_belong_to_their_pair(self):
        self.command_line({(0, 0): decided(1, 9), (1, 1): decided(4, 6)})
        head, *lines = self.text("results.csv").splitlines()
        (self.path / "results.csv").write_text("\n".join([head, *reversed(lines)]), encoding="utf-8")
        self.assertEqual([self.results()[pair]["me"] for pair in ((0, 0), (1, 1))], [1, 4])

    def test_a_damaged_results_file_has_no_results(self):
        label, other = self.plan["mine"][0]["label"], self.plan["theirs"][0]["label"]
        head = "my_deck,opponent_deck,my_wins,opp_wins,draws,no_result,on_play_wins,on_play_games,on_draw_wins,on_draw_games"
        damage = ["", "a,b\n1,2\n", b"\xff\xfe\x00", "my_deck,opponent_deck\n", *(
            f"{head}\n{label},{other},{numbers}\n" for numbers in (
                "x,1,0,0,0,0,0,0", "-1,5,0,0,0,0,0,0", "5,5,0,0,6,5,0,0", "5,5,0,0,5,5,1,5", "1,1,0,0,0,9,0,0",
                "9" * 5000 + ",1,0,0,0,0,0,0", "9" * 400 + ",1,0,0,0,0,0,0", "nan,1,0,0,0,0,0,0"))]
        for content in damage:
            with self.subTest(str(content)[-60:]):
                (self.path / "results.csv").write_bytes(content if isinstance(content, bytes) else content.encode())
                self.assertFalse(any(map(sims.headline, self.results().values())))
        head = "my_deck,side,games,wins,not_won,median_turns,q1_turns,q3_turns,turn_counts"
        for numbers in ("x,1,0,6,6,6,6:1", "1,2,0,6,6,6,6:2", "1,1,0,6,6,6,6:2", "1,1,0,6,6,6,6", "2,2,0,6,6,6,6:-1 7:2",
                        "1,1,0,6,6,6,999999999:1", "1,1,0,6,6,6,0:1", "-1,-1,0,,,,", ""):
            with self.subTest(numbers):
                rows = "".join(f"{label},{side},{numbers}\n" for side in ("on_play", "on_draw"))
                (self.path / "goldfish.csv").write_text(f"{head}\n{rows}", encoding="utf-8")
                self.assertEqual(self.results("goldfish"), {})

    def test_results_from_before_the_play_and_draw_columns_still_show(self):
        label, other = self.plan["mine"][0]["label"], self.plan["theirs"][0]["label"]
        (self.path / "results.csv").write_text("my_deck,opponent_deck,opponent_likelihood,my_wins,opp_wins,draws,"
                                               f"no_result,win_pct,ci_low,ci_high\n{label},{other},0.5,6,4,0,0,0.6,0.3,"
                                               "0.8\n", encoding="utf-8")
        self.assertEqual(sims.headline(self.results()[0, 0])[0], 0.6)


class RunTest(SimsTest):
    """A run plays one test and writes the command line's files."""

    def test_a_run_writes_the_command_lines_files_with_the_earlier_results(self):
        earlier = {(0, 1): stats((30, 41), (13, 40), draws=3, missing=2), (1, 1): decided(3, 1),
                   (1, 0): dict(sealed_sim.EMPTY_STATS, draws=2, missing=1)}
        self.command_line(earlier)
        before = {(row["my_deck"], row["opponent_deck"]): row for row in self.rows()}
        lines = self.text("results.txt").splitlines()
        self.assertTrue(self.run_test(Test("sim", 0, 0, games=100)))
        new = decided(50, 50, (50, 50), (0, 50))  # my deck is in seat 1 in the first batch, and in seat 2 in the other
        self.assertEqual(self.look_up().results[0, 0], new)
        for row in self.rows()[1:]:
            self.assertEqual(row, before[row["my_deck"], row["opponent_deck"]])
        self.assertEqual(self.text("results.txt").splitlines()[6:8], lines[6:8])
        # Exactly the files the command line makes from the same games.
        app = self.files()
        self.command_line(earlier | {(0, 0): new})
        self.assertEqual(app, self.files())

    def test_the_app_and_the_command_line_go_on_with_each_others_runs(self):
        for test, command in ((Test("sim", 0, 0, games=100), ["sim", "--games", "100"]),
                              (Test("goldfish", 1, games=100), ["goldfish", "--games", "100"]),
                              (Test("goldfish", 0, games=3, new_match=True),
                               ["goldfish", "--games", "3", "--batch", "1"])):
            for app_first in (True, False):
                with self.subTest(command, app_first=app_first):
                    shutil.rmtree(self.path / "logs", ignore_errors=True)
                    (self.path / "decks" / "goldfish.dck").unlink(missing_ok=True)
                    if app_first:
                        self.run_test(test)
                        pair = {name for proc in self.launches for name in self.decks_of(proc)}
                        self.run_command(*command)
                        played = [proc for proc in self.launches if set(self.decks_of(proc)) == pair]
                        self.assertEqual((len(played), forge_games(played[0].cmd)), (1, 1))  # only the test game
                    else:
                        self.run_command(*command)
                        self.assertEqual(self.look_up(test).finished, test.games)
                        self.run_test(test)
                        self.assertEqual([forge_games(proc.cmd) for proc in self.launches], [1])

    def test_goldfish_writes_its_files_and_keeps_the_other_decks_result(self):
        self.command_line({(1, 0): {"tally": {("on_play", True, 5): 4, ("on_play", True, 7): 2, ("on_play", False, 30): 1,
                                              ("on_play", True, None): 1, ("on_draw", False, 33): 2}}}, goldfish=True)
        other, lines = self.rows("goldfish.csv")[2:], self.text("goldfish.txt").splitlines()
        self.assertTrue(self.run_test(Test("goldfish", 0, games=100)))
        self.assertEqual(self.rows("goldfish.csv")[2:], other)
        place = lines.index(self.plan["mine"][1]["label"])
        self.assertEqual(self.text("goldfish.txt").splitlines()[place:], lines[place:])
        self.assertEqual(self.look_up(Test("goldfish", 0)).results[0, 0], {
            "on_play": {"games": 50, "wins": 50, "rounds": {6: 50}, "median": "6", "middle": ("6", "6")},
            "on_draw": {"games": 50, "wins": 0, "rounds": {}, "median": "", "middle": ("", "")}})
        self.assertFalse((self.path / "results.csv").exists())
        self.assertEqual(self.text("decks/goldfish.dck"), sealed_sim.GOLDFISH_DECK)
        self.assertEqual({self.decks_of(proc) for proc in self.launches},
                         {("me1_WU-Flyers.dck", "goldfish.dck"), ("goldfish.dck", "me1_WU-Flyers.dck")})

    def test_an_outdated_result_never_gets_a_new_date(self):
        for goldfish in (False, True):
            with self.subTest(goldfish=goldfish):
                found = {"tally": {("on_play", True, 5): 4}} if goldfish else stats()
                self.command_line({(0, 0): found, (1, 0): found}, goldfish)
                deck = self.path / "decks" / self.plan["mine"][1]["file"]
                self.at(deck, 2026, 12, 3)
                test = Test("goldfish" if goldfish else "sim", 0, games=2)
                self.run_test(test)
                results = self.look_up(test).results
                self.assertFalse(results[1, 0]["on_play"]["games"] if goldfish else sims.headline(results[1, 0]))
                self.at(deck, 2026, 12, 1)

    def test_a_damaged_results_file_is_replaced_by_the_next_finished_run(self):
        (self.path / "results.csv").write_bytes(b"\xff\xfe\x00")
        self.run_test(Test("sim", 1, 1, games=2))
        self.assertEqual([row["my_wins"] for row in self.rows()], ["0", "0", "0", "2"])

    def test_a_results_file_that_cannot_be_read_now_is_never_replaced(self):
        self.command_line({(1, 1): decided(3, 1)})
        before, real = self.files(), open

        def locked(file, *args, **kwargs):
            if Path(file).name == "results.csv":
                raise PermissionError(13, "Permission denied", str(file))
            return real(file, *args, **kwargs)
        with mock.patch("builtins.open", locked), self.assertRaises(SimError) as cm:
            self.run_test(Test("sim", 0, 0, games=2))
        self.assertEqual(str(cm.exception), "Every game is finished and kept, but the result couldn't be saved.\n"
                                            "Can't open results.csv: Permission denied.")
        for name in ("results.csv", "results.txt"):
            self.assertEqual((self.path / name).read_bytes(), before[name])
        # The games are all there, and Resume saves their result.
        state = self.look_up(Test("sim", 0, 0))
        self.assertEqual((state.finished, state.test.games, state.action), (2, 2, "resume"))
        self.assertTrue(self.run_test(Test("sim", 0, 0, games=2)))
        self.assertEqual([row["my_wins"] for row in self.rows()], ["2", "0", "0", "3"])
        self.assertEqual(self.look_up(Test("sim", 0, 0)).action, "")

    def test_a_full_disk_never_leaves_half_a_results_file(self):
        self.command_line({(1, 1): decided(3, 1)})
        before = self.text("results.csv")
        with mock.patch.object(matchups, "create_file", side_effect=OSError(28, "No space left on device")), \
                self.assertRaises(SimError) as cm:
            self.run_test(Test("sim", 0, 0, games=2))
        self.assertIn("No space left on device", str(cm.exception))
        self.assertEqual(self.text("results.csv"), before)

    def test_linked_results_are_replaced_and_the_other_file_stays(self):
        outside = self.dir / "outside.csv"
        outside.write_text("mine", encoding="utf-8")
        make_link(self.path / "results.csv", outside, hard=True)
        self.run_test(Test("sim", 0, 0, games=2))
        self.assertEqual(outside.read_text(encoding="utf-8"), "mine")
        self.assertEqual(self.rows()[0]["my_wins"], "2")

    def test_decks_changed_since_the_page_opened_are_not_run(self):
        self.built("Other", mine=("UG Ramp", "GW Tokens"))
        shutil.copy(self.dir / "Other" / "plan.json", self.path / "plan.json")
        self.assertEqual(self.refused(Test("sim", 0, 0, games=2)),
                         "The decks of Week 6 have changed since you opened it. Open the matchup again.")

    def test_decks_changed_during_the_run_give_no_result(self):
        deck = self.path / "decks" / self.plan["mine"][0]["file"]
        changes = {"a deck": lambda: deck.write_text("[Main]\n40 Island\n", encoding="utf-8"), "a deck is gone": deck.unlink,
                   "the plan": lambda: (self.path / "plan.json").write_text('{"mine": [], "theirs": []}', encoding="utf-8")}
        for name, change in changes.items():
            with self.subTest(name):
                shutil.rmtree(self.path)
                self.path = self.built()

                def script(proc):
                    if forge_games(proc.cmd) == 50 and first_deck(proc.cmd).startswith("opp"):
                        change()
                    return self.play(proc)
                with self.assertRaises(SimError) as cm:
                    self.run_test(Test("sim", 0, 0, games=100, workers=1), script)
                self.assertEqual(str(cm.exception), "The decks of Week 6 changed during the test, so its result wasn't "
                                                    "saved. Run it again for the decks as they are now.")
                self.assertFalse((self.path / "results.csv").exists())

    def test_deck_files_that_are_gone_or_outside_the_matchup_are_not_run(self):
        (self.path / "decks" / self.plan["theirs"][1]["file"]).unlink()
        self.assertIn("Can't open opp2_BG-Value.dck: ", self.refused(Test("sim", 0, 1, games=2)))
        plan = json.loads(self.text("plan.json"))
        plan["mine"][0]["file"] = "../plan.json"
        (self.path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        self.plan = matchups.read_plan(self.path)
        self.assertIn("isn't in this matchup's decks folder", self.refused(Test("goldfish", 0, games=2)))

    def test_a_matchup_folder_that_is_gone_is_explained_and_not_made_again(self):
        shutil.rmtree(self.path)
        self.assertIn("plan.json is missing or damaged", self.refused(Test("sim", 0, 0, games=2)))
        self.assertEqual(self.look_up().results, {})
        self.assertFalse(self.path.exists())

    def test_a_matchup_folder_that_goes_away_during_the_run_ends_every_forge(self):
        def script(proc):
            if forge_games(proc.cmd) == 1:
                return self.play(proc)
            if first_deck(proc.cmd).startswith("me"):
                shutil.rmtree(self.path)
                return self.play(proc)
            return runs_until_killed(proc)
        with self.assertRaises(OSError) as cm:
            self.run_test(Test("sim", 0, 0, games=100), script)
        self.assertIn("Can't open m1_o1_b001.log: ", matchups.explain(cm.exception))
        self.assertTrue(all(proc.poll() is not None for proc in self.launches))
        self.assertFalse(self.path.exists())

    def test_another_goldfish_deck_is_never_overwritten(self):
        file = self.path / "decks" / "goldfish.dck"
        file.write_text("[Main]\n60 Plains\n", encoding="utf-8")
        self.assertEqual(self.refused(Test("goldfish", 0, games=2)),
                         "goldfish.dck in the decks folder of Week 6 isn't the deck of 40 Plains that the app makes, so "
                         "nothing was run. Rename or move it.")
        self.assertEqual(file.read_text(encoding="utf-8"), "[Main]\n60 Plains\n")

    def test_a_goldfish_deck_that_turns_up_at_the_last_moment_stays(self):
        file, real = self.path / "decks" / "goldfish.dck", matchups.add_file

        def add_file(name, data):
            file.write_text("other", encoding="utf-8")
            real(name, data)
        with mock.patch.object(matchups, "add_file", add_file):
            self.assertIn("isn't the deck of 40 Plains", self.refused(Test("goldfish", 0, games=2)))
        self.assertEqual(file.read_text(encoding="utf-8"), "other")


class CancelledEarlyTest(SimsTest):
    """A test can have 100,000 logs. Cancel stops whatever the app does with them before Forge plays."""
    TEST = Test("goldfish", 0, games=40, new_match=True)

    def setUp(self):
        super().setUp()
        self.run_test(self.TEST)
        self.before = self.files()

    def cancels(self, owner, name, log, cancel=None):
        """Set cancel on the first call of this function about a batch log, which log(its arguments) tells. Returns the
        patch and the calls."""
        calls, real = [], getattr(owner, name)

        def call(*args, **kwargs):
            if "_b" in log(args).name:
                calls.append(args)
                (cancel or self.cancel).set()
            return real(*args, **kwargs)
        return mock.patch.object(owner, name, call), calls

    def changed(self):
        after = self.files()
        return {name for name in self.before.keys() | after.keys() if self.before.get(name) != after.get(name)}

    def test_while_the_logs_are_checked(self):
        for start_over in (False, True):
            patch, calls = self.cancels(Path, "lstat", lambda args: args[0])
            with self.subTest(start_over=start_over), patch:
                self.assertIs(self.run_test(self.TEST, start_over=start_over), False)
                self.assertEqual((len(calls), self.launches, self.steps, self.changed()), (1, [], [], set()))
            self.cancel.clear()

    def test_while_the_finished_games_are_counted(self):
        patch, calls = self.cancels(sealed_sim, "finished_log", lambda args: args[0]["log"])
        with patch:
            self.assertIs(self.run_test(self.TEST), False)
        self.assertEqual((len(calls), self.launches, self.steps), (1, [], []))  # no step: it would have a partial count
        self.assertEqual(self.changed(), set())

    def test_while_start_over_removes_the_old_logs(self):
        patch, calls = self.cancels(Path, "unlink", lambda args: args[0])
        with patch:
            self.assertIs(self.run_test(self.TEST, start_over=True), False)
        self.assertEqual([forge_games(proc.cmd) for proc in self.launches], [1])  # the test game
        self.assertEqual(len(calls), 1)
        changed, = self.changed()  # one of its logs, whichever the folder lists first
        self.assertRegex(Path(changed).name, r"goldfish_m1_o1_b0\d\d\.log")
        state = self.look_up(Test("goldfish", 0))
        self.assertEqual((state.finished, state.test.games, state.action), (39, 40, "resume"))

    def test_a_look_up_that_nothing_needs_any_more(self):
        def beyond(args):  # a log that only the result of more games has
            return args[0] if args[0].name >= "goldfish_m1_o1_b006.log" else Path()
        for test, owner, name, log in ((self.TEST, Path, "lstat", lambda args: args[0]),
                                       (self.TEST, sealed_sim, "finished_log", lambda args: args[0]["log"]),
                                       (self.TEST, Path, "stat", lambda args: args[0]),
                                       (self.TEST._replace(games=5), Path, "lstat", beyond)):
            cancel = threading.Event()
            patch, calls = self.cancels(owner, name, log, cancel)
            with self.subTest(name, games=test.games), patch:
                self.assertIsNone(self.look_up(test, cancel))
                self.assertEqual(len(calls), 1)


class OutsideTest(SimsTest):
    """Neither the page nor a run reads or writes a file outside the matchup, whatever its plan or a link in it says."""

    def setUp(self):
        super().setUp()
        self.outside = self.dir / "outside"

    def move_out(self, name):
        """Put a folder or file of the matchup outside, and a link to it in its place."""
        (self.path / name).rename(self.outside)
        make_link(self.path / name, self.outside)

    def check(self, test, message):
        def content():
            files = [self.outside] if self.outside.is_file() else self.outside.iterdir()
            return {file.name: file.read_bytes() for file in files}

        def noted(name):
            real = getattr(Path, name)

            def read(file, *args, **kwargs):
                reads.append(file.resolve())
                return real(file, *args, **kwargs)
            return mock.patch.object(Path, name, read)
        before, reads = content(), []
        with noted("read_bytes"), noted("read_text"):
            state = self.look_up(test)
            refused = [self.refused(test, start_over=start_over) for start_over in (False, True)]
        self.assertEqual((state.problem, state.finished), ("", 0))
        self.assertEqual(refused, [message] * 2)
        self.assertEqual([file for file in reads if not file.is_relative_to(self.path.resolve())], [])
        self.assertEqual(content(), before)

    def test_a_deck_name_in_the_plan_that_leaves_the_matchup(self):
        self.outside.write_text("secret", encoding="utf-8")
        plan = json.loads(self.text("plan.json"))
        plan["mine"][0]["file"] = "../../outside"
        (self.path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        self.plan = matchups.read_plan(self.path)
        for mode in ("sim", "goldfish"):
            with self.subTest(mode):
                self.check(Test(mode, 0, games=2), "The deck file '../../outside' isn't in this matchup's decks folder.")
                self.assertFalse((self.path / "decks" / "goldfish.dck").exists())

    def test_a_linked_decks_folder(self):
        for mode in ("sim", "goldfish"):
            self.run_test(Test(mode, 0, games=2))
        (self.path / "decks" / "goldfish.dck").unlink()
        self.move_out("decks")
        for mode in ("sim", "goldfish"):
            with self.subTest(mode):
                self.check(Test(mode, 0, games=2), "The decks folder in Week 6 is a link, so nothing was run. Move the link "
                                                   "somewhere else.")

    def test_a_linked_goldfish_deck(self):
        self.run_test(Test("goldfish", 0, games=2))
        self.move_out("decks/goldfish.dck")
        self.check(Test("goldfish", 0, games=2), "The deck file 'goldfish.dck' isn't in this matchup's decks folder.")

    def test_a_linked_logs_folder(self):
        self.run_test(Test("sim", 0, 0, games=2))
        self.move_out("logs")
        self.check(Test("sim", 0, 0, games=2),
                   "The logs folder in Week 6 is a link, so nothing was run. Move the link somewhere else.")

    def test_a_linked_log(self):
        for hard in (True, False):
            with self.subTest(hard=hard):
                shutil.rmtree(self.path / "logs", ignore_errors=True)
                self.outside.unlink(missing_ok=True)
                self.run_test(Test("sim", 0, 0, games=100))
                log = self.path / "logs" / "m1_o1_b002.log"
                log.rename(self.outside)
                make_link(log, self.outside, hard)
                self.check(Test("sim", 0, 0, games=100), "m1_o1_b002.log in the logs folder of Week 6 is a link or a "
                                                         "folder, so nothing was run. Rename or move it.")


    def test_a_linked_log_that_only_a_result_of_more_games_has(self):
        self.run_test(Test("sim", 0, 0, games=100))
        log, real, read = self.path / "logs" / "m1_o1_b002.log", Path.read_text, []
        log.rename(self.outside)
        make_link(log, self.outside, hard=True)

        def read_text(file, *args, **kwargs):
            read.append(file.name)
            return real(file, *args, **kwargs)
        with mock.patch.object(Path, "read_text", read_text):
            state = self.look_up(Test("sim", 0, 0, games=50))
        self.assertEqual((state.finished, state.action), (50, "resume"))
        self.assertIn("m1_o1_b001.log", read)
        self.assertNotIn(log.name, read)


class ResumeTest(SimsTest):
    """What was asked for, what is finished, Resume, Start over and Cancel."""
    TEST = Test("sim", 0, 1, games=200, workers=1)

    def stop_after(self, batches):
        """A Forge whose run is cancelled once that many batches are finished."""
        played = []

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return self.play(proc)
            played.append(proc)
            if len(played) > batches and len(set(map(id, played))) > batches:
                self.cancel.set()
                return runs_until_killed(proc)
            return self.play(proc)
        return script

    def test_what_is_asked_for_is_kept_with_everything_else_in_matchup_json(self):
        setup = {"my_pool": "a.csv", "opponent_pool": "b.csv", "notes": "x", "path": "y", "later": [1]}
        (self.path / "matchup.json").write_text(json.dumps(setup), encoding="utf-8")
        self.assertEqual(self.look_up(Test("sim", 0, 1)).test, Test("sim", 0, 1, games=1000))
        self.assertEqual(self.look_up(Test("goldfish", 1)).test, Test("goldfish", 1, games=200))
        self.run_test(self.TEST)
        self.run_test(Test("goldfish", 1, games=3, new_match=True))
        saved = json.loads(self.text("matchup.json"))
        self.assertEqual(saved.pop("tests"), {
            "m1_o2": {"games": 200, "new_match": False}, "goldfish_m2_o1": {"games": 3, "new_match": True}})
        self.assertEqual(saved, setup)
        self.assertEqual(self.look_up(Test("sim", 0, 1)).test, Test("sim", 0, 1, games=200))
        self.assertEqual(self.look_up(Test("goldfish", 1)).test, Test("goldfish", 1, games=3, new_match=True))
        self.assertEqual(self.look_up(Test("sim", 0, 0)).test.games, 1000)

    def test_a_test_and_the_chat_never_touch_each_others_files(self):
        question, reply = {"role": "user", "text": "Why?"}, {"role": "assistant", "text": "Because."}
        matchups.save_setup(self.path, notes="mine")
        chats.save_chat(self.path, [question], [])
        before = self.files()
        for start_over in (False, True):
            self.assertTrue(self.run_test(self.TEST, start_over=start_over))
        after = self.files()
        self.assertEqual([name for name in before if after[name] != before[name]], ["matchup.json"])
        chats.save_chat(self.path, [question, reply], [question])
        last = self.files()
        self.assertEqual([name for name in last if last[name] != after.get(name)], ["chat.json"])
        self.assertEqual((last["chat.lock"], json.loads(last["matchup.json"])["notes"]), (b"", "mine"))

    def test_a_matchup_from_the_command_line_gets_a_matchup_json(self):
        self.run_test(self.TEST)
        self.assertEqual(json.loads(self.text("matchup.json")),
                         {"tests": {"m1_o2": {"games": 200, "new_match": False}}})

    def test_a_damaged_or_linked_matchup_json_stays_and_the_run_goes_on(self):
        file, outside = self.path / "matchup.json", self.dir / "outside.json"
        outside.write_text('{"notes": "mine"}', encoding="utf-8")
        for content in ("{", "[]", "", '{"tests": 3}', '{"tests": ["x"]}', None):
            with self.subTest(content):
                file.unlink(missing_ok=True)
                if content is None:
                    with mock.patch.object(Path, "is_symlink", lambda path: path.name == "matchup.json"):
                        file.write_bytes(outside.read_bytes())
                        self.assertTrue(self.run_test(self.TEST))
                else:
                    file.write_text(content, encoding="utf-8")
                    self.assertTrue(self.run_test(self.TEST))
                self.assertEqual(file.read_text(encoding="utf-8"),
                                 '{"notes": "mine"}' if content is None else content)
                self.assertEqual(self.steps.count(("not kept", None)), 1)
        self.assertTrue(self.rows())

    def test_a_matchup_json_that_cannot_be_written_is_reported_and_the_run_goes_on(self):
        (self.path / "matchup.json").write_text('{"notes": "mine"}', encoding="utf-8")
        for start_over in (False, True):
            with self.subTest(start_over=start_over), self.unwritable("matchup.json"):
                self.cancel.clear()
                self.assertFalse(self.run_test(self.TEST, self.stop_after(1), start_over=start_over))
                self.assertEqual(self.steps.count(("not kept", None)), 1)
                self.assertEqual(len(self.launches), 3)
                self.assertEqual(self.text("matchup.json"), '{"notes": "mine"}')
                self.assertEqual([path.name for path in self.path.glob("matchup.json*")], ["matchup.json"])
                self.assertEqual(self.look_up(self.TEST).finished, 50)

    def test_strange_numbers_in_matchup_json_are_ignored(self):
        for games in (0, -5, True, 1.5, "200", None, 10 ** 9, [1]):
            with self.subTest(games):
                asked = {"m1_o2": {"games": games, "new_match": False}}
                (self.path / "matchup.json").write_text(json.dumps({"tests": asked}), encoding="utf-8")
                self.assertEqual(self.look_up(Test("sim", 0, 1)).test.games, 1000)

    def test_what_an_earlier_version_kept_about_the_result_means_nothing(self):
        test = Test("goldfish", 0, games=2)
        self.run_test(test)
        for saved, left_out in ((False, 1), (True, 2), ("x", "x")):
            with self.subTest(saved=saved, left_out=left_out):
                asked = {"goldfish_m1_o1": {"games": 2, "new_match": False, "saved": saved, "no_first_player": left_out}}
                (self.path / "matchup.json").write_text(json.dumps({"tests": asked}), encoding="utf-8")
                state = self.look_up(Test("goldfish", 0))
                self.assertEqual((state.test.games, state.left_out, state.action), (2, 0, ""))
                self.run_test(test)
                self.assertEqual(json.loads(self.text("matchup.json")),
                                 {"tests": {"goldfish_m1_o1": {"games": 2, "new_match": False}}})

    def test_cancel_keeps_the_finished_batches_and_resume_plays_the_rest(self):
        self.assertFalse(self.run_test(self.TEST, self.stop_after(2)))
        self.assertTrue(all(proc.poll() is not None for proc in self.launches))
        self.assertFalse((self.path / "results.csv").exists())
        state = self.look_up(Test("sim", 0, 1))  # as after a restart: only the files are left
        self.assertEqual((state.finished, state.test.games, state.action), (100, 200, "resume"))
        self.cancel.clear()
        self.assertTrue(self.run_test(self.TEST))
        self.assertEqual([forge_games(proc.cmd) for proc in self.launches], [1, 50, 50])
        self.assertEqual(self.steps[0], ("checking", (100, 0)))
        self.assertEqual([step for step, _ in self.steps[1:]], ["playing"] * 5)
        finished = [counts for _, counts in self.steps[1:]]
        self.assertEqual([done for done, _ in finished], [100, 100, 100, 150, 200])
        self.assertEqual([left for _, left in finished[:3]], [0] * 3)  # nothing was played yet
        state = self.look_up(Test("sim", 0, 1))
        self.assertEqual((state.finished, state.action, sum(state.result[key] for key in ("me", "opp"))), (200, "", 200))

    def test_more_games_go_on_from_the_finished_ones(self):
        self.run_test(self.TEST)
        state = self.look_up(self.TEST._replace(games=300))
        self.assertEqual((state.finished, state.action), (200, "run"))
        self.assertEqual(self.look_up(self.TEST._replace(games=100)).action, "")
        # From the command line nothing tells how many were asked for, but its result has as many.
        (self.path / "matchup.json").unlink()
        self.assertEqual(self.look_up(self.TEST._replace(games=300)).action, "run")
        (self.path / "results.csv").unlink()
        self.assertEqual(self.look_up(self.TEST._replace(games=300)).action, "resume")
        self.assertEqual(self.look_up(self.TEST).action, "resume")  # every game, but no result yet
        self.assertEqual(self.look_up(Test("sim", 1, 1)).action, "run")

    def test_start_over_removes_exactly_this_tests_batch_logs(self):
        for prefix, test in (("", Test("sim", 0, 0, games=100)), ("goldfish_", Test("goldfish", 0, games=100))):
            with self.subTest(prefix):
                shutil.rmtree(self.path / "logs", ignore_errors=True)
                self.run_test(test)
                logs = self.path / "logs"
                mine = [f"{prefix}m1_o1_b{number}.log" for number in ("003", "999", "1000")]
                others = ["m1_o1_b001.log.bak", "m1_o1_b1.log", "m1_o1_b0004.log", "m1_o1_b.log", "m1_o2_b001.log",
                          "m11_o1_b001.log", "xm1_o1_b001.log", "notes.txt", "goldfish_m1_o2_b001.log",
                          "goldfish_m1_o1_b003.log" if not prefix else "m1_o1_b003.log"]
                for name in mine + others:
                    (logs / name).write_text(name, encoding="utf-8")
                (logs / f"{prefix}m1_o1_b005.log").mkdir()
                kept = {name: (logs / name).read_bytes() for name in others}
                self.assertTrue(self.run_test(test, start_over=True))
                self.assertEqual([forge_games(proc.cmd) for proc in self.launches], [1, 50, 50])
                self.assertEqual(self.logs(), sorted([
                    *others, *(f"{prefix}{name}.log" for name in ("m1_o1_b001", "m1_o1_b002", "m1_o1_b005", "probe_m1_o1"))]))
                self.assertEqual({name: (logs / name).read_bytes() for name in others}, kept)

    def test_start_over_keeps_the_saved_result_until_the_new_one_is_finished(self):
        self.run_test(self.TEST)
        before = self.text("results.csv")
        self.assertFalse(self.run_test(self.TEST, self.stop_after(1), start_over=True))
        state = self.look_up(Test("sim", 0, 1))
        self.assertEqual((self.text("results.csv"), state.finished, state.action), (before, 50, "resume"))

    def test_a_result_that_could_not_be_saved_is_made_from_the_logs(self):
        """Also if an older result has as many games, or if only the first of the two files was saved."""
        for test in (self.TEST, Test("goldfish", 0, games=200, workers=1)):
            names = matchups.RESULTS[test.mode]
            self.run_test(test)
            new = [self.text(name) for name in names]
            for broken in names:
                with self.subTest(broken):
                    self.run_test(test, self.lost, start_over=True)
                    old = [self.text(name) for name in names]
                    self.assertFalse(set(old) & set(new))
                    with self.unwritable(broken), self.assertRaises(SimError) as cm:
                        self.run_test(test, start_over=True)
                    self.assertIn("Every game is finished and kept", str(cm.exception))
                    # The .csv that is compared goes last, so it never says more than the .txt.
                    self.assertEqual([self.text(name) for name in names], [old[0], new[1]] if broken == names[0] else old)
                    state = self.look_up(test._replace(games=0))
                    self.assertEqual((state.finished, state.test.games, state.action), (200, 200, "resume"))
                    self.assertTrue(self.run_test(test))
                    self.assertEqual([forge_games(proc.cmd) for proc in self.launches], [1])  # the test game
                    self.assertEqual([self.text(name) for name in names], new)
                    self.assertEqual(self.look_up(test._replace(games=0)).action, "")

    def test_a_game_that_goldfish_csv_does_not_count_is_not_lost_with_its_save(self):
        """The .csv says the same with and without a draw with no logged first player. Only its time tells."""
        for games in (2, 3):
            with self.subTest(games):
                test = Test("goldfish", 0, games=games, new_match=True)
                self.run_test(test._replace(games=games - 1), start_over=True)
                before = [self.text(name) for name in matchups.RESULTS["goldfish"]]
                with self.unwritable("goldfish.txt"), self.assertRaises(SimError):
                    self.run_test(test, lambda proc: draw(1))
                self.assertEqual([self.text(name) for name in matchups.RESULTS["goldfish"]], before)
                for _ in range(2):  # it stays so until the result is saved
                    state = self.look_up(Test("goldfish", 0))
                    self.assertEqual((state.finished, state.test.games, state.action, state.left_out),
                                     (games, games, "resume", 0))
                # The old result is still the right one for the games it has, and for fewer.
                self.assertEqual([self.look_up(test._replace(games=fewer)).action for fewer in range(1, games)],
                                 [""] * (games - 1))
                self.assertTrue(self.run_test(test))
                self.assertEqual(len(self.launches), 1)  # the test game
                self.assertIn("on neither side: 1 games with no logged first player", self.text("goldfish.txt"))
                state = self.look_up(Test("goldfish", 0))
                self.assertEqual((state.finished, state.action, state.left_out), (games, "", 1))

    def test_a_result_older_than_one_of_its_logs_is_made_again_once(self):
        saved = int(datetime(2026, 12, 2).timestamp()) * 10 ** 9
        for test, batches in ((self.TEST, 4), (Test("goldfish", 0, games=200), 4), (Test("goldfish", 1, games=1), 1)):
            result = self.path / matchups.RESULTS[test.mode][0]
            logs = [self.path / "logs" / f"{test.name}_b{number:03d}.log" for number in range(1, batches + 1)]
            for newer in (None, *logs):
                with self.subTest(test.mode, newer=newer and newer.name):
                    self.run_test(test)
                    for file in (result, *logs):
                        os.utime(file, ns=(saved, saved + 100 * (file == newer)))  # 100 is the least that NTFS keeps
                    for games in (test.games, min(test.games, 50)):  # also if it's of more games than are asked for
                        self.assertEqual(self.look_up(test._replace(games=games)).action, "resume" if newer else "")
                    self.assertTrue(self.run_test(test))
                    self.assertEqual([forge_games(proc.cmd) for proc in self.launches], [1])
                    self.assertEqual(self.look_up(test).action, "")

    def test_a_log_after_the_results_own_games_does_not_make_it_older(self):
        for test in (self.TEST, Test("goldfish", 0, games=200, workers=1)):
            with self.subTest(test.mode):
                self.cancel.clear()
                self.run_test(test)
                self.assertFalse(self.run_test(test._replace(games=400), self.stop_after(1)))
                self.assertEqual([self.look_up(test._replace(games=games)).action for games in (50, 200, 400)],
                                 ["", "", "resume"])

    def test_a_file_that_disappears_while_it_is_compared_is_no_error(self):
        self.run_test(self.TEST)
        files, real = self.files(), sims.logged
        for name in ("results.csv", "logs/m1_o2_b001.log", "logs/m1_o2_b004.log"):
            def logged(*args):
                stats = real(*args)
                (self.path / name).unlink(missing_ok=True)
                return stats
            with self.subTest(name), mock.patch.object(sims, "logged", logged):
                state = self.look_up(self.TEST)
                self.assertEqual((state.finished, state.action), (200, "resume"))
            self.assertTrue(self.run_test(self.TEST))
            self.assertEqual(self.files().keys(), files.keys())

    def lost(self, proc):
        """A Forge whose seat 2 wins every game, in round 9."""
        return "".join(game(number, 1, 9, 2) for number in range(1, forge_games(proc.cmd) + 1))

    def test_a_finished_run_is_done_whatever_happens_to_matchup_json(self):
        def script(proc):
            return "".join(draw(number) for number in range(1, forge_games(proc.cmd) + 1))
        for mode, left_out in (("sim", 0), ("goldfish", 2)):  # no game has a logged first player
            test = Test(mode, 0, games=2)
            for name, content, after in (("damaged", "{", 0), ("never saved", "{}", 0), ("saved once", "{}", 1)):
                with self.subTest(name, mode=mode):
                    (self.path / "matchup.json").write_text(content, encoding="utf-8")
                    with self.unwritable("matchup.json", after=after):
                        self.assertTrue(self.run_test(test, script, start_over=True))
                    for _ in range(2):  # and again with the same settings
                        state = self.look_up(test)
                        self.assertEqual((state.finished, state.action, state.left_out), (2, "", left_out))

    def test_a_cancelled_run_that_the_command_line_finishes_is_done(self):
        for test in (self.TEST, Test("goldfish", 1, games=200, workers=1)):
            with self.subTest(test.mode):
                self.cancel.clear()
                self.assertFalse(self.run_test(test, self.stop_after(2)))
                self.run_command(test.mode, "--games", "200")
                state = self.look_up(test._replace(games=0))
                self.assertEqual((state.finished, state.test.games, state.action), (200, 200, ""))

    def test_an_older_result_of_as_many_games_is_never_taken_for_the_new_one(self):
        for test in (self.TEST, Test("goldfish", 0, games=200, workers=1)):
            for broken in matchups.RESULTS[test.mode]:
                with self.subTest(broken):
                    self.run_test(test, self.lost, start_over=True)
                    with self.unwritable("matchup.json", broken), self.assertRaises(SimError):
                        self.run_test(test, start_over=True)
                    state = self.look_up(test._replace(games=0))
                    self.assertEqual((state.finished, state.test.games, state.action), (200, 200, "resume"))

    def test_a_result_with_other_numbers_than_the_logs_is_made_again(self):
        self.run_test(Test("sim", 0, 0, games=100))
        self.run_test(Test("goldfish", 0, games=100))
        same = decided(50, 50, (50, 50), (0, 50))
        for found, action in ((same, ""), (decided(51, 49, (50, 50), (1, 50)), "resume"),
                              (decided(50, 50, (49, 50), (1, 50)), "resume"),
                              (decided(50, 50, (50, 51), (0, 49)), "resume"),
                              (decided(50, 49, (50, 50), (0, 49)) | {"draws": 1}, "resume"),
                              (decided(50, 49, (50, 50), (0, 49)) | {"missing": 1}, "resume")):
            with self.subTest(found):
                self.command_line({(0, 0): found})
                self.assertEqual(self.look_up(Test("sim", 0, 0, games=100)).action, action)
        for tally, action in (({("on_play", True, 6): 50, ("on_draw", False, 9): 50}, ""),  # it has no round of a loss
                              ({("on_play", True, 6): 49, ("on_play", True, 7): 1, ("on_draw", False, 6): 50}, "resume"),
                              ({("on_play", True, 6): 49, ("on_play", True, None): 1, ("on_draw", False, 6): 50}, "resume"),
                              ({("on_play", True, 6): 49, ("on_play", False, 6): 1, ("on_draw", False, 6): 50}, "resume"),
                              ({("on_play", True, 6): 49, ("on_draw", True, 6): 1, ("on_draw", False, 6): 50}, "resume")):
            with self.subTest(tally):
                self.command_line({(0, 0): {"tally": tally}}, goldfish=True)
                self.assertEqual(self.look_up(Test("goldfish", 0, games=100)).action, action)

    def test_a_result_of_more_games_than_asked_for_now(self):
        """It's compared with the logs of as many games as it has itself. matchup.json doesn't tell: it's damaged."""
        def script(proc):
            text, batch = self.play(proc), len(self.launches) - 1  # the first one is the test game
            return text.replace("Turn: Turn 1 (Ai(1)-x)\n", "", 1) if batch in (3, 7) else text
        (self.path / "matchup.json").write_text("{", encoding="utf-8")
        for test, fewer, left_out in ((Test("sim", 0, 0, games=120, workers=1), 100, 0),
                                      (Test("goldfish", 0, games=120, workers=1), 100, 1),
                                      (Test("goldfish", 0, games=7, new_match=True, workers=1), 5, 2)):
            with self.subTest(test):
                self.run_test(test, script, start_over=True)
                state = self.look_up(test._replace(games=fewer))
                self.assertEqual((state.finished, state.action, state.left_out), (fewer, "", left_out))
                # Its own logs are gone after Start over with fewer games, so it isn't theirs.
                with self.unwritable(*matchups.RESULTS[test.mode]), self.assertRaises(SimError):
                    self.run_test(test._replace(games=fewer), start_over=True)
                state = self.look_up(test._replace(games=fewer))
                self.assertEqual((state.finished, state.action, state.left_out), (fewer, "resume", 0))
                self.run_test(test._replace(games=fewer))
                self.assertEqual([forge_games(proc.cmd) for proc in self.launches], [1])
                self.assertEqual(self.look_up(test._replace(games=fewer)).action, "")

    def test_a_result_whose_logs_are_gone_still_shows(self):
        self.run_test(self.TEST)
        shown = self.look_up(self.TEST).result
        shutil.rmtree(self.path / "logs")
        state = self.look_up(self.TEST)
        self.assertEqual((state.finished, state.action, state.result), (0, "run", shown))

    def test_a_saved_result_that_is_gone_or_of_fewer_games_is_made_again(self):
        self.run_test(self.TEST)
        with mock.patch("sys.stdout", new_callable=io.StringIO):  # as the command line does for --games 100
            sealed_sim.report(self.plan, {(0, 1): stats((25, 50), (25, 50))}, self.path)
        self.assertEqual(self.look_up(Test("sim", 0, 1)).action, "resume")
        (self.path / "results.csv").unlink()
        self.assertEqual(self.look_up(Test("sim", 0, 1)).action, "resume")

    def test_start_over_removes_nothing_until_the_test_game_has_passed(self):
        self.run_test(self.TEST)
        (self.path / "logs" / "probe_m1_o2.log").unlink()  # each run writes this one again
        before = self.files()

        def cancelled(proc):
            self.cancel.set()
            return runs_until_killed(proc)
        for name, test_game in (("it fails", lambda proc: ""), ("cancelled", cancelled)):
            with self.subTest(name):
                self.cancel.clear()
                test = self.TEST._replace(games=300)
                try:
                    self.assertFalse(self.run_test(test, test_game, start_over=True))
                except SimError as error:
                    self.assertIn("did not report a game result", str(error))
                self.assertEqual([(forge_games(proc.cmd), proc.poll() is None) for proc in self.launches], [(1, False)])
                self.assertEqual(self.steps, [("checking", (0, 0))])
                (self.path / "logs" / "probe_m1_o2.log").unlink(missing_ok=True)
                self.assertEqual(self.files(), before)  # also matchup.json: the old games are still what it's about
                state = self.look_up(Test("sim", 0, 1))
                self.assertEqual((state.finished, state.test.games, state.action), (200, 200, ""))
                self.assertEqual(self.look_up(test).action, "run")  # more games, not a stopped run of 300

    def test_start_over_counts_from_zero_and_saves_what_was_asked_for(self):
        self.run_test(self.TEST)
        self.assertTrue(self.run_test(self.TEST._replace(games=100), start_over=True))
        self.assertEqual([(step, finished) for step, (finished, _) in self.steps],
                         [("checking", 0), ("playing", 0), ("playing", 50), ("playing", 100)])
        self.assertEqual(self.look_up(Test("sim", 0, 1)).test.games, 100)

    def test_a_log_that_cannot_be_removed_stops_start_over(self):
        self.run_test(self.TEST)
        real = Path.unlink

        def unlink(path, *args, **kwargs):
            if path.name == "m1_o2_b002.log":
                raise PermissionError(13, "Permission denied", str(path))
            real(path, *args, **kwargs)
        asked = self.text("matchup.json")
        with mock.patch.object(Path, "unlink", unlink), self.assertRaises(SimError) as cm:
            self.run_test(self.TEST._replace(games=300), start_over=True)
        self.assertEqual([(forge_games(proc.cmd), proc.poll()) for proc in self.launches], [(1, 0)])  # no batch
        self.assertEqual(self.text("matchup.json"), asked)
        self.assertEqual(str(cm.exception), "The test couldn't start over, because an old log can't be removed.\n"
                                  "Can't open m1_o2_b002.log: Permission denied.")

    def test_start_over_without_logs_just_runs(self):
        self.assertTrue(self.run_test(self.TEST, start_over=True))

    def test_logs_that_are_links_or_folders_are_never_written_to(self):
        outside, logs = self.dir / "outside.log", self.path / "logs"
        outside.write_text("mine", encoding="utf-8")
        for name in ("m1_o2_b002.log", "probe_m1_o2.log"):
            for kind in ("folder", "hard link"):
                for start_over in (False, True):
                    with self.subTest(name, kind=kind, start_over=start_over):
                        shutil.rmtree(logs, ignore_errors=True)
                        logs.mkdir()
                        if kind == "folder":
                            (logs / name).mkdir()
                        else:
                            make_link(logs / name, outside, hard=True)
                        self.assertEqual(self.refused(self.TEST, start_over=start_over),
                                         f"{name} in the logs folder of Week 6 is a link or a folder, so nothing was "
                                         "run. Rename or move it.")
                        self.assertEqual((outside.read_text(encoding="utf-8"), self.logs()), ("mine", [name]))

    def test_a_linked_logs_folder_is_not_used(self):
        outside = self.dir / "outside"
        outside.mkdir()
        (outside / "m1_o2_b001.log").write_text("mine", encoding="utf-8")
        make_link(self.path / "logs", outside)
        for start_over in (False, True):
            self.assertEqual(self.refused(self.TEST, start_over=start_over),
                             "The logs folder in Week 6 is a link, so nothing was run. Move the link somewhere else.")
        self.assertEqual([file.name for file in outside.iterdir()], ["m1_o2_b001.log"])

    def test_cancel_before_the_test_game_starts_nothing(self):
        self.cancel.set()
        self.assertFalse(self.run_test(self.TEST))
        self.assertEqual(self.launches, [])

    def test_a_failed_run_writes_no_result(self):
        with self.assertRaises(SimError) as cm:
            self.run_test(self.TEST, lambda proc: "Card Glorpbat not found\n")
        self.assertIn("Card Glorpbat not found", str(cm.exception))
        self.assertFalse((self.path / "results.csv").exists())

    def test_games_without_a_result_are_played_again_by_resume(self):
        def script(proc):
            text = self.play(proc)
            return text.replace(win(2), "") if first_deck(proc.cmd).startswith("opp") else text
        self.assertTrue(self.run_test(self.TEST, script))
        state = self.look_up(Test("sim", 0, 1))
        self.assertEqual((state.finished, state.action, state.result["missing"]), (100, "resume", 2))

    def test_a_goldfish_run_with_only_draws_still_ends(self):
        def script(proc):
            return "".join(draw(number) for number in range(1, forge_games(proc.cmd) + 1))
        self.assertTrue(self.run_test(Test("goldfish", 0, games=2), script))
        self.assertTrue(self.run_test(Test("sim", 0, 0, games=2), script))
        self.assertIsNone(sims.headline(self.look_up().results[0, 0]))
        for test, left_out in ((Test("goldfish", 0), 2), (Test("sim", 0, 0), 0)):  # no game had a logged first player
            state = self.look_up(test)
            self.assertEqual((state.finished, state.action, state.left_out), (2, "", left_out))

    def test_goldfish_games_with_no_logged_first_player_are_finished_too(self):
        def script(proc):
            return self.play(proc).replace("Turn: Turn 1 (Ai(1)-x)\n", "", 1)  # in the first game of each batch
        test = Test("goldfish", 0, games=100)
        self.run_test(test, script)
        self.assertIn("on neither side: 2 games with no logged first player", self.text("goldfish.txt"))
        self.assertEqual([row["games"] for row in self.rows("goldfish.csv")[:2]], ["49", "49"])
        state = self.look_up(Test("goldfish", 0))
        self.assertEqual((state.finished, state.action, state.left_out), (100, "", 2))
        self.assertEqual(self.look_up(test._replace(games=50)).action, "")
        self.assertEqual(self.look_up(test._replace(games=150)).action, "run")
        # Another deck's run changes nothing. After the command line's, nothing tells what the result leaves out.
        self.run_test(Test("goldfish", 1, games=2))
        self.assertEqual(self.look_up(Test("goldfish", 0)).left_out, 2)
        self.command_line({(0, 0): {"tally": {("on_play", True, 6): 40, (None, True, 6): 10}}}, goldfish=True)
        state = self.look_up(Test("goldfish", 0))
        self.assertEqual((state.action, state.left_out), ("resume", 0))


class ForgeTest(SimsTest):
    def problem(self, forge, java="java"):
        with mock.patch.object(sims.shutil, "which", lambda name: java if name == "java" else None):
            return sims.forge_problem(str(forge))

    def test_forge_and_java_that_are_there_are_no_problem(self):
        jar = self.dir / "forge.JAR"
        jar.write_text("", encoding="utf-8")
        self.assertEqual((self.problem(jar), self.problem(self.forge, java=None)), ("", ""))
        self.assertEqual(self.problem(f"  {jar} "), "")

    def test_what_is_missing_is_named(self):
        works = "Full sim and goldfish need it. Draw sim works without it."
        self.assertEqual(self.problem(" "), f"No Forge file is chosen\nChoose it in the settings. {works}")
        for gone in (self.dir / "gone.jar", self.dir, "a\0b", "~nobody-here/forge.jar"):
            self.assertEqual(self.problem(gone), f"Forge wasn't found\nThere's no file at {gone}. {works}")
        jar = self.dir / "forge.jar"
        jar.write_text("", encoding="utf-8")
        self.assertEqual(self.problem(jar, java=None),
                         "Java wasn't found\nForge needs Java 17 or newer. Install it, then restart the app. Full sim and "
                         "goldfish need it. Draw sim works without it.")

    def test_nothing_is_started_or_changed_without_forge(self):
        before = self.files()
        self.forge.unlink()
        message = self.refused(Test("goldfish", 0, games=2))
        self.assertEqual(message, sims.forge_problem(str(self.forge)))
        state = self.look_up()
        self.assertEqual((state.problem, state.finished, state.test.games), (message, 0, 1000))
        self.assertEqual(self.files(), before)

    def test_an_error_from_the_system_when_forge_starts_is_plain(self):
        with mock.patch.object(sealed_sim.subprocess, "Popen", side_effect=PermissionError(13, "Permission denied")), \
                mock.patch("sys.stdout", new_callable=io.StringIO), self.assertRaises(OSError) as cm:
            sims.run(self.path, self.plan, Test("sim", 0, 0, games=2), str(self.forge), False, self.cancel, mock.Mock())
        self.assertEqual(matchups.explain(cm.exception), "Can't open a file: Permission denied.")


class DrawSimTest(SimsTest):
    CARDS = {"Serra Angel": ("Creature — Angel", "{3}{W}{W}", 5), "Healer's Hawk": ("Creature — Bird", "{W}", 1)}

    def setUp(self):
        super().setUp()
        self.file = self.plan["mine"][0]["file"]
        self.cache({name.lower(): {"name": name, "type": kind, "cost": cost, "mv": mv, "colors": "W"}
                    for name, (kind, cost, mv) in self.CARDS.items()})
        self.deck("[Main]\n2 Serra Angel\n1 Healer's Hawk|M21\n14 Plains\n[Sideboard]\n3 Island\n")

    def cache(self, by_name):
        (self.path / "card_cache.json").write_text(json.dumps({"by_id": {}, "by_name": by_name}), encoding="utf-8")

    def deck(self, text):
        (self.path / "decks" / self.file).write_text(text, encoding="utf-8")

    def refused(self):
        with self.assertRaises(SimError) as cm:
            sims.draw_sim(self.path, self.file)
        return str(cm.exception)

    def test_both_sides_are_10_000_shuffles_of_the_main_deck(self):
        with mock.patch.object(sims.drawsim, "simulate", side_effect=lambda deck, by_name, **options: {
                "spells": {"Serra Angel": {}}, "deck": sorted(deck), **options}) as simulate:
            play, on_draw, costs = sims.draw_sim(self.path, self.file)
        self.assertEqual(play["deck"], [(1, "Healer's Hawk"), (2, "Serra Angel"), (14, "Plains")])
        self.assertEqual((play["on_play"], on_draw["on_play"], costs), (True, False, {"Serra Angel": "{3}{W}{W}"}))
        self.assertEqual([call.kwargs["games"] for call in simulate.call_args_list], [10_000] * 2)

    def test_the_real_draw_sim_reads_the_matchups_files(self):
        with mock.patch.object(sims, "SHUFFLES", 20):
            play, _, _ = sims.draw_sim(self.path, self.file)
        self.assertEqual({name: spell["copies"] for name, spell in play["spells"].items()},
                         {"Serra Angel": 2, "Healer's Hawk": 1})

    def test_what_is_wrong_is_explained(self):
        self.deck("[Main]\n2 Serra Angel\n1 Glorpbat\n37 Plains\n")
        self.assertEqual(self.refused(), "The draw sim doesn't know these cards, because card_cache.json in Week 6 has no "
                                         "text for them: Glorpbat.")
        for deck in ("", "[Main]\n4 Plains\n"):
            self.deck(deck)
            self.assertEqual(self.refused(), "This deck has fewer than 7 cards, so it can't draw an opening hand.")
        self.deck("[Main]\n2 Serra Angel\n38 Plains\n")
        damaged = "The draw sim needs the card text in card_cache.json in Week 6, and that file is missing or damaged."
        for by_name in (None, [], {"serra angel": {}}, {"serra angel": {"type": 3}},
                        {"serra angel": {"name": "Serra Angel", "type": "Creature", "cost": "{W}", "mv": "x"}}):
            with self.subTest(by_name):
                self.cache(by_name)
                self.assertEqual(self.refused(), damaged)
        (self.path / "card_cache.json").unlink()
        self.assertEqual(self.refused(), damaged)
        (self.path / "decks" / self.file).unlink()
        self.assertIn(f"Can't open {self.file}: ", self.refused())


class TimeTextTest(unittest.TestCase):
    def test_the_time_left_reads_like_the_design(self):
        for seconds, text in ((1, "less than a minute left"), (45, "about 1 minute left"), (60, "about 1 minute left"),
                              (720, "about 12 minutes left"), (3599, "about 1 hour left"),
                               (5400, "about 1 hour and 30 minutes left"),
                              (7260, "about 2 hours and 1 minute left")):
            self.assertEqual(sims.time_left(seconds), text)


class OwnFilesTest(MatchupsTest):
    def test_the_result_files_cannot_be_a_pool(self):
        path = self.built()
        for name in ("results.csv", "results.txt", "goldfish.csv", "goldfish.txt"):
            with self.subTest(name):
                (path / name).write_text("1 Shock", encoding="utf-8")
                with self.assertRaises(SimError) as cm:
                    matchups.check_pool(path / name, path)
                self.assertIn(f"it's the same file as {name} in Week 6", str(cm.exception))

    def test_the_list_gives_decks_with_the_same_name_their_own_result(self):
        path = self.built()
        plan = json.loads((path / "plan.json").read_text(encoding="utf-8"))
        for deck in plan["mine"]:
            deck["label"] = "Me"
        (path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        self.at(path / "plan.json", 2026, 12, 1)
        self.add_results(path, {(0, 0): decided(9, 1), (1, 0): decided(7, 3)}, [("m1_o1_b001.log", 9)])
        self.assertEqual(self.listed()["Week 6"].win_rate, 0.9)


if __name__ == "__main__":
    unittest.main()
