"""Tests for the desktop app's matchup folders. They run on plain Python, in throwaway folders."""
import contextlib
import io
import itertools
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sealed_sim  # noqa: E402
from desktop import matchups  # noqa: E402
from sealed_sim import SimError  # noqa: E402

NOW = datetime(2026, 12, 19, 15, 0)
CARDS = {"Serra Angel": ("Creature — Angel", "{3}{W}{W}", 5), "Healer's Hawk": ("Creature — Bird", "{W}", 1),
         "Air Elemental": ("Creature — Elemental", "{3}{U}{U}", 5), "Pacifism": ("Enchantment — Aura", "{1}{W}", 2),
         "Azorius Guildgate": ("Land — Gate", "", 0), "Dryad Arbor": ("Land Creature — Forest Dryad", "", 0),
         "Fire // Ice": ("Instant // Instant", "{1}{R} // {1}{U}", 4),
         "Shatterskull Smashing": ("Sorcery // Land", "{X}{R}{R}", 2)}


def make_link(path, target, hard=False):
    """A link to a file or folder. To a folder on Windows it's a junction, which needs no special rights."""
    try:
        if hard:
            os.link(target, path)
        elif os.name == "nt" and target.is_dir():
            import _winapi
            _winapi.CreateJunction(str(target), str(path))
        else:
            path.symlink_to(target)
    except FileExistsError:
        raise  # the test's own mistake
    except OSError:
        raise unittest.SkipTest("This user can't make links")


def decided(wins, losses, play=None, draw=None):
    """A pair's stats for sealed_sim.report. play and draw are (wins, games) with a known first player."""
    stats = dict(sealed_sim.EMPTY_STATS, me=wins, opp=losses)
    for side, score in (("on_play", play), ("on_draw", draw)):
        if score:
            stats[side + "_wins"], stats[side + "_games"] = score
    return stats


class MatchupsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def at(self, path, *when):
        stamp = datetime(*when).timestamp()
        os.utime(path, (stamp, stamp))

    def matchup(self, name, **files):
        """A folder with the given JSON files, e.g. matchup={...} for matchup.json."""
        path = self.dir / name
        path.mkdir()
        for stem, value in files.items():
            (path / f"{stem}.json").write_text(json.dumps(value), encoding="utf-8")
        return path

    def built(self, name="Week 6", mine=("WU Flyers", "GW Tokens"), theirs=("BR Aggro", "BG Value")):
        """A folder with decks, written by the engine."""
        path = self.matchup(name)

        def decks(names):
            return [{"name": deck, "colors": deck.split()[0], "likelihood": 1, "plan": f"{deck} wins.",
                     "main": [{"count": 40, "name": "Forest"}]} for deck in names]
        sealed_sim.write_decks({"analysis": "Deep in white.", "my_decks": decks(mine),
                                "opponent_decks": decks(theirs)}, path)
        for file in (path / "plan.json", *(path / "decks").iterdir()):
            self.at(file, 2026, 12, 1)
        return path

    def add_results(self, path, stats, logs=()):
        """Adds the engine's results for the (my deck, their deck) pairs, then logs given as (file name, hour)."""
        plan = json.loads((path / "plan.json").read_text(encoding="utf-8"))
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            sealed_sim.report(plan, stats, path)
        self.at(path / "results.csv", 2026, 12, 2)
        (path / "logs").mkdir(exist_ok=True)
        for name, hour in logs:
            (path / "logs" / name).write_text("log", encoding="utf-8")
            self.at(path / "logs" / name, 2026, 12, 1, hour)
        return path

    def listed(self):
        return {row.path.name: row for row in matchups.list_matchups(self.dir, NOW)}


class ListTest(MatchupsTest):
    def row(self, name="Week 6"):
        row = self.listed()[name]
        return row.status, row.win_rate, row.pair

    def test_only_direct_subfolders_with_a_matchups_files_are_listed(self):
        self.matchup("App", matchup={})
        self.matchup("Command line", pools={"mine": {}, "theirs": {}})
        self.matchup("Plan", plan={"mine": [], "theirs": []})
        (self.matchup("Other") / "notes.txt").write_text("x", encoding="utf-8")
        (self.matchup("Outer") / "Inner").mkdir()
        (self.dir / "Outer" / "Inner" / "plan.json").write_text("{}", encoding="utf-8")
        (self.dir / "plan.json").write_text("{}", encoding="utf-8")
        self.assertEqual(set(self.listed()), {"App", "Command line", "Plan"})

    def test_a_matchup_folder_that_cannot_be_read_is_a_plain_error(self):
        with self.assertRaises(SimError) as cm:
            matchups.list_matchups(self.dir / "gone", NOW)
        self.assertTrue(str(cm.exception).startswith("Can't open gone: "), cm.exception)

    def test_status_without_results(self):
        self.matchup("New", matchup={})
        self.built("Built")
        self.assertEqual(self.row("New"), ("Decks not built", None, ""))
        self.assertEqual(self.row("Built"), ("Decks built", None, ""))

    def test_a_tested_pair_shows_its_blend_and_names(self):
        self.add_results(self.built(), {(0, 0): decided(60, 50, (50, 100), (10, 10))})
        self.assertEqual(self.row(), ("Tested", 0.75, "Me1 WU Flyers against Opp1 BR Aggro"))

    def test_a_pair_without_a_blend_shows_the_rate_of_all_its_games(self):
        self.add_results(self.built(), {(0, 1): decided(30, 10)})
        self.assertEqual(self.row(), ("Tested", 0.75, "Me1 WU Flyers against Opp2 BG Value"))

    def test_the_latest_pair_is_the_tested_one_with_the_newest_batch_log(self):
        stats = {(0, 0): decided(9, 1), (0, 1): decided(8, 2), (1, 0): decided(7, 3)}
        path = self.add_results(self.built(), stats, [
            ("m1_o1_b001.log", 9), ("m1_o2_b001.log", 8), ("m1_o2_b012.log", 11), ("m2_o1_b001.log", 10),
            # None of these count: a pair with no games, a test game, a goldfish run and another file.
            ("m2_o2_b001.log", 12), ("probe_m1_o1.log", 13), ("goldfish_m1_o1_b001.log", 14),
            ("m1_o1_b001.log.bak", 15)])
        self.assertEqual(self.row(), ("Tested", 0.8, "Me1 WU Flyers against Opp2 BG Value"))
        self.at(path / "logs" / "m2_o1_b001.log", 2026, 12, 1, 16)
        self.assertEqual(self.row(), ("Tested", 0.7, "Me2 GW Tokens against Opp1 BR Aggro"))

    def test_logs_newer_than_the_results_do_not_count(self):
        # A new run that was stopped leaves logs, but its games aren't in results.csv yet.
        path = self.add_results(self.built(), {(0, 0): decided(9, 1), (0, 1): decided(8, 2)},
                                [("m1_o1_b001.log", 9), ("m1_o2_b001.log", 8), ("m1_o2_b002.log", 8)])
        self.at(path / "logs" / "m1_o2_b001.log", 2026, 12, 3)
        self.assertEqual(self.row(), ("Tested", 0.9, "Me1 WU Flyers against Opp1 BR Aggro"))
        self.at(path / "logs" / "m1_o2_b002.log", 2026, 12, 2)  # the same moment is old enough
        self.assertEqual(self.row(), ("Tested", 0.8, "Me1 WU Flyers against Opp2 BG Value"))

    def test_without_a_usable_log_the_latest_of_several_pairs_is_not_guessed(self):
        path = self.add_results(self.built(), {(0, 0): decided(9, 1), (0, 1): decided(8, 2)})
        self.assertEqual(self.row(), ("Tested", None, ""))
        (path / "logs" / "m1_o2_b001.log").write_text("log", encoding="utf-8")
        self.at(path / "logs" / "m1_o2_b001.log", 2026, 12, 3)  # newer than the results
        self.assertEqual(self.row(), ("Tested", None, ""))
        self.add_results(path, {(0, 1): decided(8, 2)})
        self.assertEqual(self.row(), ("Tested", 0.8, "Me1 WU Flyers against Opp2 BG Value"))  # the only one

    def test_two_pairs_with_the_same_newest_log_time_are_not_guessed_either(self):
        stats = {(0, 0): decided(9, 1), (0, 1): decided(8, 2), (1, 0): decided(7, 3)}
        path = self.add_results(self.built(), stats, [
            ("m1_o1_b001.log", 9), ("m1_o2_b001.log", 9), ("m1_o2_b002.log", 9), ("m2_o1_b001.log", 8)])
        glob = Path.glob
        for backwards in (False, True):  # the order a folder lists its files in
            with self.subTest(backwards=backwards), mock.patch.object(
                    Path, "glob", lambda folder, pattern: sorted(glob(folder, pattern), reverse=backwards)):
                self.assertEqual(self.row(), ("Tested", None, ""))
                self.at(path / "logs" / "m1_o2_b002.log", 2026, 12, 1, 10)
                self.assertEqual(self.row(), ("Tested", 0.8, "Me1 WU Flyers against Opp2 BG Value"))
                self.at(path / "logs" / "m1_o2_b002.log", 2026, 12, 1, 9)

    def test_a_pair_counts_only_while_both_its_decks_are_as_tested(self):
        stats = {(0, 0): decided(9, 1), (1, 0): decided(7, 3), (1, 1): decided(6, 4)}
        path = self.add_results(self.built(), stats, [("m1_o1_b001.log", 9), ("m2_o1_b001.log", 8),
                                                      ("m2_o2_b001.log", 7)])
        decks = path / "decks"
        self.at(decks / "me1_WU-Flyers.dck", 2026, 12, 2)  # the same moment is old enough
        self.assertEqual(self.row()[1], 0.9)
        self.at(decks / "me1_WU-Flyers.dck", 2026, 12, 3)  # edited since
        self.assertEqual(self.row(), ("Tested", 0.7, "Me2 GW Tokens against Opp1 BR Aggro"))
        (decks / "opp1_BR-Aggro.dck").unlink()
        self.assertEqual(self.row(), ("Tested", 0.6, "Me2 GW Tokens against Opp2 BG Value"))
        plan = json.loads((path / "plan.json").read_text(encoding="utf-8"))
        (decks / "opp2_BG-Value.dck").rename(path / "opp2.dck")  # there and old enough, but not in decks
        plan["theirs"][1]["file"] = "../opp2.dck"
        (path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        self.at(path / "plan.json", 2026, 12, 1)
        self.assertEqual(self.row(), ("Decks built", None, ""))

    def test_results_from_before_the_decks_do_not_count(self):
        path = self.add_results(self.built(), {(0, 0): decided(9, 1)})
        self.at(path / "plan.json", 2026, 12, 3)
        self.assertEqual(self.row(), ("Decks built", None, ""))
        self.at(path / "plan.json", 2026, 12, 2)  # the same moment is new enough
        self.assertEqual(self.row()[0], "Tested")

    def test_results_for_decks_no_longer_in_the_plan_do_not_count(self):
        path = self.add_results(self.built(), {(0, 0): decided(9, 1)})
        results = (path / "results.csv").read_text(encoding="utf-8")
        self.built("New decks", mine=("UG Ramp",))
        (self.dir / "New decks" / "results.csv").write_text(results, encoding="utf-8")
        self.assertEqual(self.row("New decks"), ("Decks built", None, ""))

    def test_a_pair_with_no_decided_games_is_not_a_result(self):
        self.add_results(self.built(), {(0, 0): dict(sealed_sim.EMPTY_STATS, draws=3, missing=2)},
                    [("m1_o1_b001.log", 9)])
        self.assertEqual(self.row(), ("Decks built", None, ""))

    def test_damaged_files_never_hide_the_other_matchups(self):
        good = {(0, 0): decided(9, 1)}
        self.add_results(self.built("Good"), good)
        damage = {"not json": "{", "empty": "", "a list": "[]", "wrong types": '{"mine": 3, "theirs": [null]}',
                  "deep": "[" * 100_000, "not text": b"\xff\xfe\x00",
                  "huge number": '{"theirs": [], "mine": [{"label": "a", "file": "b", "likelihood": 1%s}]}' % (
                      "0" * 400)}
        for name, content in damage.items():
            path = self.add_results(self.built(name), good)
            (path / "plan.json").write_bytes(content if isinstance(content, bytes) else content.encode())
            self.at(path / "plan.json", 2026, 12, 1)
        for name, content in {"csv empty": "", "csv columns": "a,b\n1,2\n", "csv not text": b"\xff\xfe\x00",
                              "csv numbers": "my_deck,opponent_deck,my_wins,opp_wins,win_pct\n"
                                             "Me1 WU Flyers,Opp1 BR Aggro,x,1,0.5\n",
                              "csv rate": "my_deck,opponent_deck,my_wins,opp_wins,win_pct\n"
                                          "Me1 WU Flyers,Opp1 BR Aggro,1,1,nan\n"}.items():
            path = self.built(name)
            (path / "results.csv").write_bytes(content if isinstance(content, bytes) else content.encode())
        self.matchup("damaged setup")
        (self.dir / "damaged setup" / "matchup.json").write_text("{", encoding="utf-8")
        rows = self.listed()
        self.assertEqual(len(rows), 14)
        self.assertEqual(rows["Good"].win_rate, 0.9)
        self.assertEqual({row.status for name, row in rows.items() if name not in ("Good", "damaged setup")},
                         {"Decks built"})
        self.assertEqual(rows["damaged setup"].status, "Decks not built")

    def test_last_changed_is_the_newest_of_four_files_and_sorts_the_list(self):
        for day, name in enumerate(("matchup", "plan", "results", "claude_reply"), 2):
            path = self.matchup(name, matchup={}, plan={"mine": [], "theirs": []}, claude_reply={})
            (path / "results.csv").write_text("", encoding="utf-8")
            for file in path.iterdir():
                self.at(file, 2026, 12, 1)
            self.at(path / ("results.csv" if name == "results" else f"{name}.json"), 2026, 12, day)
            (path / "pools.json").write_text("{}", encoding="utf-8")  # newer, but not one of the four
        rows = matchups.list_matchups(self.dir, NOW)
        self.assertEqual([(row.path.name, row.changed) for row in rows],
                         [("claude_reply", "5 December"), ("results", "4 December"), ("plan", "3 December"),
                          ("matchup", "2 December")])
        for file in ("matchup.json", "plan.json", "results.csv", "claude_reply.json"):
            (self.dir / "plan" / file).unlink()
        self.assertEqual(self.listed()["plan"].changed, "")  # only pools.json is left

    def test_dates_read_like_the_design(self):
        for when, text in (((2026, 12, 19, 14, 20), "Today, 14:20"), ((2026, 12, 19, 0, 5), "Today, 00:05"),
                           ((2026, 12, 18, 23, 59), "18 December"), ((2025, 11, 9, 12, 0), "9 November 2025")):
            self.assertEqual(matchups.date_text(datetime(*when).timestamp(), NOW), text)
        self.assertEqual(matchups.date_text(-11644473600, NOW), "")  # a year 1601 file: Windows can't convert it


class NameTest(MatchupsTest):
    def refused(self, name):
        with self.assertRaises(SimError) as cm:
            matchups.new_path(self.dir, name)
        return str(cm.exception)

    def test_names_that_work_everywhere(self):
        for name in ("Week 6", "Week 4 rematch", "Émile's pool", "第6週", "a.b", "Console", "{x} & (y)", "🐉"):
            with self.subTest(name):
                self.assertEqual(matchups.new_path(self.dir, name), self.dir / name)
        self.assertEqual(list(self.dir.iterdir()), [])  # only checked: the folder is made when the build starts

    def test_names_that_fail_somewhere_are_refused(self):
        self.assertEqual(self.refused(""), "Give the matchup a name.")
        self.assertEqual(self.refused("   "), "Give the matchup a name.")
        for name in ("a/b", "a\\b", "C:x", "C:\\x", "../x", "..\\x", "/x", "a*", "a?", 'a"', "<b>", "a|b",
                     "a\nb", "a\x00b", "a\x7f", "a\x85", "a\u202eb", "\ud800"):
            with self.subTest(name):
                self.assertIn("can't contain", self.refused(name))
        for name in (".", "..", "Week 6.", "Week 6 ", "..."):
            with self.subTest(name):
                self.assertIn("can't end with a dot or a space", self.refused(name))
        for name in ("CON", "con", "nul.txt", "COM1", "lpt9", "AUX .x"):
            with self.subTest(name):
                self.assertIn("Windows reserves", self.refused(name))
        self.assertIn("too long", self.refused("é" * 200))

    def test_a_name_that_is_taken_is_refused(self):
        self.matchup("Week 6")
        (self.dir / "file").write_text("x", encoding="utf-8")
        for name in ("Week 6", "file"):
            self.assertIn("already has", self.refused(name))


class SetupTest(MatchupsTest):
    def test_the_pools_and_notes_are_saved_and_read(self):
        path = self.matchup("Week 6")
        setup = {"my_pool": "C:/mine.csv", "opponent_pool": "C:/opp é.csv", "notes": "<b>They</b>\nlike red \ud800"}
        matchups.save_setup(path, **setup)
        self.assertEqual(matchups.read_setup(path), setup)

    def test_saving_again_keeps_keys_this_version_does_not_know(self):
        path = self.matchup("Week 6", matchup={"games": 500, "notes": "Old"})
        matchups.save_setup(path, my_pool="a", opponent_pool="b", notes="New")
        self.assertEqual(json.loads((path / "matchup.json").read_text(encoding="utf-8")),
                         {"games": 500, "my_pool": "a", "opponent_pool": "b", "notes": "New"})

    def test_a_missing_or_damaged_file_reads_as_empty_and_can_be_saved_again(self):
        empty = {"my_pool": "", "opponent_pool": "", "notes": ""}
        path = self.matchup("Week 6")
        self.assertEqual(matchups.read_setup(path), empty)
        for content in (b"{", b"[]", b"\xff", b"[" * 100_000, b'{"my_pool": null, "notes": 3}'):
            with self.subTest(content[:20]):
                (path / "matchup.json").write_bytes(content)
                self.assertEqual({type(value) for value in matchups.read_setup(path).values()}, {str})
                matchups.save_setup(path, my_pool="a", opponent_pool="b", notes="")
                self.assertEqual(matchups.read_setup(path), dict(empty, my_pool="a", opponent_pool="b"))


class Faults:
    """Counts the file-system steps that this thread makes after start() and lets one of them fail, or also all after
    it. A write that fails has written half."""
    EVENTS = {"open", "os.link", "os.listdir", "os.mkdir", "os.remove", "os.rename", "os.rmdir", "os.scandir"}

    def __init__(self):
        self.thread = None  # whose steps are counted
        sys.addaudithook(lambda event, args: self.step(event, *args) if event in self.EVENTS else None)

    def start(self, step, rest):
        self.left, self.rest, self.thread, self.removed = step, rest, threading.get_ident(), []

    def step(self, event=None, name=None, *args):
        if self.thread != threading.get_ident():
            return
        if event in ("os.remove", "os.rmdir"):
            self.removed.append(str(name))
        self.left -= 1
        if self.left == 0 or self.left < 0 and self.rest:
            raise OSError(5, "Input/output error", "some file")

    def stat(self, real):
        def stat(*args, **kwargs):
            self.step()
            return real(*args, **kwargs)
        return stat

    def open(self, file, mode):
        class HalfFile(io.FileIO):
            def write(new, data):
                try:
                    self.step()
                except OSError:
                    super().write(data[:len(data) // 2])
                    raise
                return super().write(data)
        return HalfFile(file, mode.replace("b", ""))

    @contextlib.contextmanager
    def patched(self):
        with mock.patch.object(matchups, "open", self.open, create=True), \
                mock.patch.object(os, "stat", self.stat(os.stat)), mock.patch.object(os, "lstat", self.stat(os.lstat)):
            yield


FAULTS = Faults()  # only one: an audit hook can't be removed


class SaveSetupTest(MatchupsTest):
    """matchup.json gets a new file each time, so what it was linked to keeps its content."""

    def test_a_linked_matchup_json_is_replaced_and_the_other_file_stays(self):
        theirs = {"my_pool": "their pool", "opponent_pool": "their other pool", "notes": "their notes", "games": 500}
        empty = {"my_pool": "", "opponent_pool": "", "notes": ""}
        for name, hard in (("symlink", False), ("hard link", True)):
            for inside in (False, True):
                with self.subTest(name, inside=inside):
                    path = self.matchup(f"{name} {inside}")
                    other = (path if inside else self.dir) / f"{name}.json"
                    other.write_text(json.dumps(theirs), encoding="utf-8")
                    make_link(path / "matchup.json", other, hard)
                    # A link's content isn't the matchup's. A hard link can't be told from a file of its own.
                    self.assertEqual(matchups.read_setup(path), {key: theirs[key] for key in empty} if hard else empty)
                    matchups.save_setup(path, notes="Mine")
                    self.assertEqual(other.read_text(encoding="utf-8"), json.dumps(theirs))
                    self.assertFalse((path / "matchup.json").is_symlink())
                    self.assertEqual(json.loads((path / "matchup.json").read_text(encoding="utf-8")),
                                     theirs | {"notes": "Mine"} if hard else {"notes": "Mine"})

    def test_a_save_that_fails_keeps_the_old_file_and_leaves_no_other(self):
        path = self.matchup("Week 6", matchup={"notes": "Old"})
        with mock.patch("os.replace", side_effect=PermissionError(13, "Permission denied", "matchup.json")), \
                self.assertRaises(PermissionError):
            matchups.save_setup(path, notes="New")
        self.assertEqual([file.name for file in path.iterdir()], ["matchup.json"])
        self.assertEqual(matchups.read_setup(path)["notes"], "Old")

    def test_the_matchup_folder_itself_may_be_a_link(self):
        self.matchup("Real")
        make_link(self.dir / "Week 6", self.dir / "Real")
        matchups.save_setup(self.dir / "Week 6", my_pool="a", opponent_pool="b", notes="")
        self.assertEqual(matchups.read_setup(self.dir / "Real")["my_pool"], "a")


class BuildTest(MatchupsTest):
    """Building decks into a matchup, with the engine's own build_decks and a stubbed network."""
    CACHE = '{"by_id": {}, "by_name": {}}'
    MOVE = "To build in Week 6, move its decks folder somewhere else, or make a new matchup."
    NO_PLAN = f"Week 6 has a decks folder with files in it, but no plan.json. {MOVE}"
    BUILT = ["card_cache.json", "claude_reply.json", "decks.md", "decks/me1_WU-Flyers.dck", "decks/opp1_BR-Aggro.dck",
             "plan.json", "pools.json"]

    def setUp(self):
        super().setUp()
        self.requests, self.during = [], lambda: None  # what else happens while Claude works
        self.angels = 2
        for p in (mock.patch.object(sealed_sim, "http_json", self.http_json),
                  mock.patch.object(sealed_sim, "time", mock.Mock()),  # its sleeps
                  mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-dummy"}),
                  mock.patch.object(sys, "stdout", io.StringIO())):
            p.start()
            self.addCleanup(p.stop)
        self.mine, self.opp = self.dir / "mine.csv", self.dir / "opp.txt"
        self.mine.write_text("Quantity,Name\n2,Serra Angel\n", encoding="utf-8")
        self.opp.write_text("1 Shock\n", encoding="utf-8")
        self.path = self.matchup("Week 6", matchup={"notes": ""})

    def http_json(self, url, payload=None, headers=None, timeout=60):
        self.requests.append("cards" if url == sealed_sim.SCRYFALL_COLLECTION else "decks")
        if url == sealed_sim.SCRYFALL_COLLECTION:
            return {"data": [{"id": name, "name": name, "type_line": "Creature", "cmc": 1, "mana_cost": "{W}"}
                             for name in ("Serra Angel", "Shock")]}
        self.during()
        deck = {"name": "WU Flyers", "colors": "WU", "plan": "Fly.", "likelihood": 1,
                "main": [{"count": self.angels, "name": "Serra Angel"}, {"count": 38, "name": "Plains"}]}
        other = deck | {"name": "BR Aggro", "main": [{"count": 40, "name": "Swamp"}]}
        return {"content": [{"type": "tool_use", "id": "1", "name": "submit_decks",
                             "input": {"analysis": "Fly.", "my_decks": [deck], "opponent_decks": [other]}}]}

    def build(self, path=None, mine=None):
        """Returns the error's message, or ""."""
        setup = {"my_pool": str(mine or self.mine), "opponent_pool": str(self.opp), "notes": ""}
        try:
            matchups.build(sealed_sim.build_decks, path or self.path, setup, "some-model", lambda *step: None)
        except (SimError, OSError) as error:
            return matchups.explain(error)
        return ""

    def files(self, path=None):
        """{name: content} of everything in a matchup, without the folders of builds."""
        path = path or self.path
        return {name: file.is_file() and file.read_bytes() for file in path.rglob("*")
                if not (name := file.relative_to(path).as_posix()).startswith("build-") and name != "decks"}

    def temporary(self):
        return list(self.path.glob("build-*"))

    def put(self, name, text="other"):
        (self.path / name).parent.mkdir(exist_ok=True)
        (self.path / name).write_text(text, encoding="utf-8")

    def no_plan(self, kept):
        """NO_PLAN when this folder seems to have finished decks."""
        return self.NO_PLAN.replace(self.MOVE, f"The folder {kept.name} in it may have the finished decks of an earlier "
                                               f"build: move it into the matchup folder to use them. {self.MOVE}")

    def check_kept(self, message, before):
        """The matchup is as it was, and the new decks are complete in the folder the message names."""
        self.assertEqual(self.files(), before)
        kept, = self.temporary()
        self.assertIn(kept.name, message)
        self.assertEqual(sorted(self.files(kept)), self.BUILT)
        kept.rename(self.dir / "Kept")
        self.assertEqual(self.listed()["Kept"].status, "Decks built")
        self.assertEqual(matchups.read_plan(self.dir / "Kept")["mine"][0]["label"], "Me1 WU Flyers")

    def half_written(self, name, nth=1):
        """The nth time the engine writes this file, the disk is full halfway."""
        write, times = Path.write_text, itertools.count(1)

        def write_text(file, data, **kwargs):
            if file.name == name and next(times) == nth:
                write(file, data[:len(data) // 2], **kwargs)
                raise OSError(28, "No space left on device", str(file))
            return write(file, data, **kwargs)
        return mock.patch.object(Path, "write_text", write_text)

    def again(self):
        """A fresh matchup for the next subtest."""
        for old in (self.dir / "Week 6", self.dir / "Kept"):
            if old.exists():
                old.rename(Path(tempfile.mkdtemp(dir=self.dir)) / "Old")
        self.requests.clear()
        self.during = lambda: None
        self.path = self.matchup("Week 6", matchup={"notes": ""})

    def test_a_build_leaves_what_the_command_line_leaves(self):
        with mock.patch.object(sys, "argv", ["sealed_sim.py", "build", "--mine", str(self.mine), "--opp",
                                             str(self.opp), "--out", str(self.dir / "run"), "--model", "some-model"]):
            sealed_sim.main()
        self.assertEqual(self.requests, ["cards", "decks"])
        for empty in (False, True):  # an empty decks folder may be there
            with self.subTest(empty=empty):
                self.again()
                if empty:
                    (self.path / "decks").mkdir()
                self.assertEqual(self.build(), "")
                self.assertEqual(self.requests, ["cards", "decks"])
                files = self.files()
                self.assertEqual(json.loads(files.pop("matchup.json")), {"notes": ""})
                self.assertEqual(sorted(files), self.BUILT)
                self.assertEqual(files, self.files(self.dir / "run"))
                self.assertEqual(self.temporary(), [])

    def test_decks_that_are_there_or_may_be_there_stop_the_build_before_anything_is_fetched(self):
        outside = self.dir / "outside"
        outside.mkdir()

        def unreadable(real):
            def listing(folder=".", *args):
                if Path(folder).name == "decks":
                    raise PermissionError(13, "Permission denied", str(folder))
                return real(folder, *args)
            return listing
        cases = {"plan": (lambda: self.put("plan.json"), "Week 6 already has deck files"),
                 "deck": (lambda: self.put("decks/me1_Old.dck"), self.NO_PLAN),
                 "any file": (lambda: self.put("decks/notes.txt"), self.NO_PLAN),
                 "link": (lambda: make_link(self.path / "decks", outside), "The decks folder in Week 6 is a link"),
                 "dead plan link": (lambda: (self.path / "plan.json").symlink_to(self.dir / "gone"),
                                    "Week 6 already has deck files"),
                 "a file": (lambda: self.put("decks"), "Can't open decks: "),
                 "unreadable": (lambda: self.put("decks/me1_Old.dck"), "Can't open decks: Permission denied.")}
        for name, (prepare, message) in cases.items():
            with self.subTest(name):
                self.again()
                try:
                    prepare()
                except OSError:
                    self.skipTest("This user can't make links")
                before = self.files()
                with contextlib.ExitStack() as stack:
                    if name == "unreadable":
                        for call in ("listdir", "scandir"):
                            stack.enter_context(mock.patch.object(os, call, unreadable(getattr(os, call))))
                    error = self.build()
                    with self.assertRaises(SimError) as cm:  # what the dialog checks before it saves
                        matchups.check_free(self.path)
                self.assertTrue(error.startswith(message), error)
                self.assertEqual(str(cm.exception), error)
                self.assertEqual((self.requests, self.files(), self.temporary()), ([], before, []))
        self.assertEqual((list(outside.iterdir()), (self.dir / "gone").exists()), ([], False))

    def test_decks_that_turn_up_during_the_request_stay_and_the_new_ones_are_kept(self):
        outside = self.dir / "outside"
        outside.mkdir()

        def other_build():
            for name in self.BUILT:
                self.put(name)
        for name, happens in {"plan": lambda: self.put("plan.json"),
                              "same deck": lambda: self.put("decks/me1_WU-Flyers.dck"),
                              "other deck": lambda: self.put("decks/me1_Other.dck"), "a build": other_build,
                              "link": lambda: make_link(self.path / "decks", outside),
                              "dead plan link": lambda: make_link(self.path / "plan.json", self.dir / "gone")}.items():
            with self.subTest(name):
                self.again()
                for file in ("pools.json", "claude_reply.json", "decks.md"):  # of an earlier build that failed
                    self.put(file, "old")
                before = {}

                def during():
                    happens()
                    before.update(self.files())
                self.during = during
                error = self.build()
                self.assertTrue(error.startswith("Week 6 got other deck files during the build"), error)
                self.check_kept(error, before)
        self.assertEqual((list(outside.iterdir()), (self.dir / "gone").exists()), ([], False))

    def test_decks_that_turn_up_while_the_new_ones_are_put_in_place_stay(self):
        real_open, link = open, os.link
        first, plan = "decks/me1_WU-Flyers.dck", "plan.json"
        for when, theirs in (("before the first deck", [first]), ("before the plan", [plan]),
                             ("after the first deck", [first, plan])):
            for links in (True, False):  # whether the drive has hard links
                with self.subTest(when, links=links):
                    self.again()
                    for file in ("pools.json", "claude_reply.json", "decks.md"):
                        self.put(file, "old")
                    before = self.files() | {file: b"other" for file in theirs}

                    class NewFile(io.FileIO):
                        def close(new):
                            if not new.closed:
                                super().close()
                                if when == "after the first deck" and Path(new.name) == self.path / first:
                                    self.put("other")
                                    os.replace(self.path / "other", self.path / first)

                    def open_new(file, mode):
                        if Path(file) == self.path / (first if when == "before the first deck" else plan):
                            self.put(Path(file).relative_to(self.path))
                        return NewFile(file, "x") if mode == "xb" else real_open(file, mode)

                    def link_new(source, target):
                        if when != "before the first deck":
                            self.put(plan)
                        if not links:
                            raise OSError(22, "The request is not supported", str(source), None, str(target))
                        link(source, target)
                    with mock.patch.object(matchups, "open", open_new, create=True), \
                            mock.patch.object(os, "link", link_new):
                        error = self.build()
                    self.assertTrue(error.startswith("Week 6 got other deck files during the build"), error)
                    for deck in {first, "decks/opp1_BR-Aggro.dck"} - {*theirs}:  # new ones may have got there before
                        (self.path / deck).unlink(missing_ok=True)
                    self.check_kept(error, before)

    def test_a_folder_with_the_name_of_a_file_the_build_makes_stays_with_everything_in_it(self):
        for name in ("card_cache.json", "pools.json", "claude_reply.json", "decks.md", "plan.json", "decks"):
            problem = {"plan.json": "already has deck files", "decks": self.NO_PLAN}.get(name, f"{name} in Week 6 isn't")
            with self.subTest(name, during=False):
                self.again()
                self.put(f"{name}/mine.txt", "mine")
                before = self.files()
                self.assertIn(problem, self.build())
                self.assertEqual((self.requests, self.files(), self.temporary()), ([], before, []))
            with self.subTest(name, during=True):
                self.again()
                self.during = lambda: self.put(f"{name}/mine.txt", "mine")
                error = self.build()
                self.assertIn(problem if name not in ("plan.json", "decks") else "got other deck files", error)
                self.check_kept(error, {"matchup.json": b'{"notes": ""}', f"{name}/mine.txt": b"mine",
                                        **({} if name == "decks" else {name: False})})

    def test_a_link_to_no_file_is_not_replaced_either(self):
        (self.dir / "folder").mkdir()
        for name in ("card_cache.json", "pools.json", "claude_reply.json", "decks.md"):
            for target in (self.dir / "folder", self.dir / "gone"):
                with self.subTest(name, target=target.name):
                    self.again()
                    make_link(self.path / name, target)
                    self.assertIn(f"{name} in Week 6 isn't a file", self.build())
                    self.assertEqual((self.requests, self.temporary()), ([], []))
                    self.assertTrue(os.path.lexists(self.path / name))

    def test_a_file_that_cannot_be_replaced_is_named_and_the_decks_are_there(self):
        replace = os.replace

        def replace_unless_locked(source, target):
            if Path(target).name == "pools.json":
                raise PermissionError(13, "Permission denied", str(source), None, str(target))
            return replace(source, target)
        with mock.patch.object(os, "replace", replace_unless_locked):
            error = self.build()
        kept, = self.temporary()
        self.assertEqual(error, "The new decks are in Week 6, but not everything else could be saved. Can't open "
                                "pools.json: Permission denied.\n"
                                f"The whole build is in the folder {kept.name} in Week 6.")
        self.assertEqual(sorted(self.files(kept)), self.BUILT)
        self.assertEqual(sorted(self.files()), ["card_cache.json", *self.BUILT[3:5], "matchup.json", "plan.json"])
        self.assertEqual(self.listed()["Week 6"].status, "Decks built")
        self.put("plan.json", "{}")  # as a command-line build does
        self.assertNotEqual(self.files(kept)["plan.json"], b"{}")

    def test_decks_that_cannot_all_be_put_there_are_kept_and_the_message_says_how_to_go_on(self):
        iterdir = Path.iterdir
        for backwards in (False, True):  # the order the drive lists files in
            with self.subTest(backwards=backwards):
                self.again()
                newer = self.path / "build-newer"  # of an earlier build: its decks aren't the new ones
                sealed_sim.build_decks(self.mine, self.opp, newer)
                self.at(newer / "plan.json", 2099, 1, 1)
                made = []

                def open_first(file, mode):
                    if Path(file).parent == self.path / "decks":
                        made.append(Path(file).name)
                        if len(made) == 2:
                            raise OSError(28, "No space left on device", str(file))
                    return open(file, mode)
                with mock.patch.object(matchups, "open", open_first, create=True), mock.patch.object(
                        Path, "iterdir", lambda folder: iter(sorted(iterdir(folder), reverse=backwards))):
                    error = self.build()
                self.assertEqual([file.name for file in (self.path / "decks").iterdir()], made[:1])
                self.assertEqual(made, sorted(made, reverse=backwards))
                kept, = {*self.temporary()} - {newer}
                self.assertEqual(error, f"The new decks couldn't be put in Week 6. Can't open {made[1]}: No space "
                                        f"left on device.\nThe new decks are complete in the folder {kept.name} in "
                                        f"Week 6. Move it into the matchup folder to use them.\n{self.MOVE}")
                self.assertEqual(sorted(self.files(kept)), self.BUILT)
                self.requests.clear()
                self.assertEqual((self.build(), self.requests), (self.no_plan(newer), []))
                (self.path / "decks").rename(self.dir / f"My decks {backwards}")
                self.assertEqual(self.build(), "")

    def test_half_a_plan_on_a_drive_without_hard_links_keeps_its_decks(self):
        class HalfPlan(io.FileIO):
            def write(new, data):
                if Path(new.name) == self.path / "plan.json":
                    super().write(data[:len(data) // 2])
                    raise OSError(28, "No space left on device", new.name)
                return super().write(data)
        with mock.patch.object(os, "link", side_effect=OSError(22, "The request is not supported")), \
                mock.patch.object(matchups, "open", lambda file, mode: HalfPlan(file, "x"), create=True):
            error = self.build()
        kept, = self.temporary()
        self.assertEqual(error, "The new decks couldn't be put in Week 6. Can't open plan.json: No space left on "
                                f"device.\nThe new decks are complete in the folder {kept.name} in Week 6. Move it into "
                                "the matchup folder to use them.")
        files, whole = self.files(), self.files(kept)
        self.assertEqual(sorted(whole), self.BUILT)
        for deck in self.BUILT[3:5]:
            self.assertEqual(files[deck], whole[deck])
        self.assertTrue(whole["plan.json"].startswith(files["plan.json"]) and files["plan.json"] != whole["plan.json"])
        self.requests.clear()
        self.assertIn("Week 6 already has deck files", self.build())
        self.assertEqual((self.requests, self.files()), ([], files))

    def test_files_without_a_plan_name_the_newest_folder_that_has_all_its_decks(self):
        self.put("decks/notes.txt", "mine")
        old, new, half, lacking, empty = (self.path / f"build-{name}" for name in (
            "old", "new", "half", "lacking", "empty"))
        for folder in (old, new, half, lacking, empty):
            sealed_sim.build_decks(self.mine, self.opp, folder)
        (half / "plan.json").write_text('{"mine": [', encoding="utf-8")  # the app was closed while it was written
        (lacking / "decks" / "opp1_BR-Aggro.dck").unlink()
        (empty / "plan.json").write_text('{"mine": [], "theirs": []}', encoding="utf-8")
        for folder in (half, lacking, empty):
            self.at(folder / "plan.json", 2099, 1, 1)
        self.requests.clear()

        def locked(real):
            def listing(folder=".", *args):
                if Path(folder) == self.path:
                    raise PermissionError(13, "Permission denied", str(folder))
                return real(folder, *args)
            return listing
        with mock.patch.object(os, "listdir", locked(os.listdir)), mock.patch.object(os, "scandir", locked(os.scandir)):
            self.assertEqual(self.build(), self.NO_PLAN)  # the refusal comes also when it can't look
        for newest, other in ((new, old), (old, new)):
            self.at(newest / "plan.json", 2026, 12, 3)
            self.at(other / "plan.json", 2026, 12, 2)
            self.assertEqual(self.build(), self.no_plan(newest))
        for folder in (old, new):
            (folder / "plan.json").unlink()
        self.assertEqual(self.build(), self.NO_PLAN)
        self.assertEqual((self.requests, (self.path / "decks" / "notes.txt").read_text(encoding="utf-8")), ([], "mine"))

    def test_links_that_turn_up_while_the_decks_are_put_there_are_not_followed(self):
        outside = self.dir / "outside"
        outside.mkdir()
        mkdir, link = os.mkdir, os.link

        def mkdir_after(folder, *args):
            if name == "decks" and folder == self.path / "decks":
                make_link(folder, outside)
            mkdir(folder, *args)

        def link_after(source, target):
            if name == "plan.json":
                make_link(Path(target), self.dir / "gone")
            if not links:
                raise OSError(22, "The request is not supported")
            link(source, target)
        for name, links in (("decks", True), ("plan.json", True), ("plan.json", False)):
            with self.subTest(name, links=links):
                self.again()
                with mock.patch.object(os, "mkdir", mkdir_after), mock.patch.object(os, "link", link_after):
                    self.assertIn("got other deck files", self.build())
                self.assertEqual((list(outside.iterdir()), (self.dir / "gone").exists()), ([], False))

    def test_the_plan_is_put_there_whole_also_without_hard_links(self):
        with mock.patch.object(os, "link", side_effect=OSError(22, "The request is not supported")) as link:
            self.assertEqual(self.build(), "")
        link.assert_called_once()
        self.assertEqual(sorted(self.files()), sorted([*self.BUILT, "matchup.json"]))
        self.assertEqual(self.listed()["Week 6"].status, "Decks built")

    def test_the_plan_keeps_its_decks_when_the_next_step_fails(self):
        def fails_once_there(real):
            def call(file, *args, **kwargs):
                if file == self.path / "plan.json" and os.path.lexists(file):
                    raise OSError(5, "Input/output error", str(file))
                return real(file, *args, **kwargs)
            return call
        with mock.patch.object(os, "stat", fails_once_there(os.stat)), \
                mock.patch.object(os, "unlink", fails_once_there(os.unlink)), \
                mock.patch.object(os, "replace", side_effect=OSError(5, "Input/output error")):
            error = self.build()
        self.assertTrue(error.startswith("The new decks are in Week 6, but"), error)
        kept = self.files(*self.temporary())
        self.assertEqual(self.files(), {"matchup.json": b'{"notes": ""}', "plan.json": kept["plan.json"],
                                        **{name: kept[name] for name in self.BUILT[3:5]}})

    def test_whatever_step_of_saving_a_build_fails_nothing_is_lost(self):
        engine, theirs = sealed_sim.build_decks, {"notes.txt": "mine", "old/notes.txt": "mine", "pools.json": "old"}

        no_links = mock.patch.object(os, "link", side_effect=OSError(22, "The request is not supported"))
        try:
            os.link(self.mine, self.dir / "link")
            drive_has_links = True
        except OSError:
            drive_has_links = False

        def build(kind, step, rest=False, links=True):
            """Returns the error after the kind of build where this step of saving it fails, with rest every later one
            too. FAULTS.left is above 0 if it has fewer steps."""
            def build_then_count(*args):
                try:
                    with self.half_written("decks.md") if kind == "only decks.md fails" else contextlib.nullcontext():
                        engine(*args)
                finally:
                    FAULTS.start(step, rest)
            self.angels = 3 if kind == "wrong decks" else 2
            try:
                with FAULTS.patched(), mock.patch.object(sealed_sim, "build_decks", build_then_count), \
                        contextlib.nullcontext() if links else no_links:
                    return self.build()
            finally:
                FAULTS.thread, self.angels = None, 2
        # empty: an empty decks folder is there. rest: every step after it fails too. links: the drive has hard links
        for kind, empty, rest, links in (
                ("built", False, False, True), ("built", True, True, True), ("only decks.md fails", False, False, False),
                ("wrong decks", False, False, True)):
            self.again()
            build(kind, 1000)
            paid = {name: content for name, content in self.files().items()
                    if (name in ("card_cache.json", "claude_reply.json") if kind == "wrong decks" else
                        name == "plan.json" or name.startswith("decks/"))}
            for step in itertools.count(1):
                with self.subTest(kind, empty=empty, rest=rest, links=links, step=step):
                    self.again()
                    for name, text in theirs.items():
                        self.put(name, text)
                    if empty:
                        (self.path / "decks").mkdir()
                    before = self.files()
                    error, after = build(kind, step, rest, links), self.files()
                    complete = paid.items() <= after.items()
                    self.assertEqual(before | {"pools.json": after["pools.json"]},
                                     {name: after.get(name) for name in before})
                    self.assertIn(after["pools.json"][-1:], (b"d", b"}"))  # the old one or a whole new one
                    self.assertTrue((self.path / "decks").is_dir() or not empty)
                    self.assertEqual([name for name in FAULTS.removed if Path(name).parent in (
                        self.path, self.path / "decks") and not re.search(r"\.[0-9a-f]{32}$|[\\/]build-\w+$", name)], [])
                    if "plan.json" in after and not (links and drive_has_links):  # then half of it can stay
                        self.assertLessEqual(paid.items(), (after | {"plan.json": paid["plan.json"]}).items())
                        self.assertTrue(paid["plan.json"].startswith(after["plan.json"]))
                    elif "plan.json" in after:
                        self.assertTrue(complete)
                        self.assertNotIn("couldn't be put", error)
                    if not complete:
                        kept, = self.temporary()
                        self.assertLessEqual(paid.items(), self.files(kept).items())
                        self.assertIn(kept.name, error)
                    self.requests.clear()
                    kept, again = self.temporary(), self.build()
                    if "plan.json" in after:
                        self.assertIn("already has deck files", again)
                    elif again:
                        self.assertEqual(again, self.no_plan(*kept))
                        self.assertTrue(self.MOVE in error or rest)  # it said so before, if it could look
                    self.assertTrue(not again or not self.requests)
                if FAULTS.left > 0:
                    break
            self.assertGreater(step, 5)

    def test_linked_files_outside_the_matchup_never_change(self):
        for name in ("card_cache.json", "pools.json", "claude_reply.json", "decks.md"):
            for hard in (False, True):
                for during in (False, True):  # whether the link is there before the build or made while Claude works
                    with self.subTest(name, hard=hard, during=during):
                        self.again()
                        other = self.dir / f"{hard} {during} {name}"
                        other.write_text(self.CACHE, encoding="utf-8")
                        if during:
                            self.during = lambda: make_link(self.path / name, other, hard)
                        else:
                            make_link(self.path / name, other, hard)
                        self.assertEqual(self.build(), "")
                        self.assertEqual(other.read_text(encoding="utf-8"), self.CACHE)
                        self.assertFalse((self.path / name).is_symlink())
                        self.assertEqual(sorted(self.files()), sorted([*self.BUILT, "matchup.json"]))

    def test_a_failed_build_keeps_the_cards_and_claudes_reply_for_the_next_one(self):
        self.angels = 3
        self.assertIn('• My deck \'WU Flyers\': 3x "Serra Angel" but the pool only has 2', self.build())
        self.assertEqual(self.requests, ["cards", "decks", "decks", "decks"])
        files = self.files()
        self.assertEqual(sorted(files), ["card_cache.json", "claude_reply.json", "matchup.json", "pools.json"])
        self.assertIn(b'"count": 3,', files["claude_reply.json"])
        self.assertEqual(self.temporary(), [])
        self.requests.clear()
        self.angels = 2
        self.assertEqual(self.build(), "")
        self.assertEqual(self.requests, ["decks"])  # the cards weren't fetched again
        self.assertNotIn(b'"count": 3,', self.files()["claude_reply.json"])

    def test_half_a_plan_is_not_put_in_the_matchup(self):
        with self.half_written("plan.json"):
            self.assertEqual(self.build(), "Can't open plan.json: No space left on device.")
        self.assertEqual(sorted(self.files()), ["card_cache.json", "claude_reply.json", "matchup.json", "pools.json"])
        self.assertEqual((self.temporary(), (self.path / "decks").exists()), ([], False))
        self.assertEqual(self.build(), "")
        self.assertEqual(self.listed()["Week 6"].status, "Decks built")

    def test_decks_are_kept_when_only_decks_md_fails_but_not_half_of_that(self):
        read_text = Path.read_text

        def read_unless_locked(file, *args, **kwargs):
            if file.name == "decks.md":
                raise PermissionError(13, "Permission denied", str(file))
            return read_text(file, *args, **kwargs)
        for read in (read_text, read_unless_locked):
            with self.subTest(read.__name__):
                self.again()
                with self.half_written("decks.md"), mock.patch.object(Path, "read_text", read):
                    self.assertEqual(self.build(), "Can't open decks.md: No space left on device.")
                self.assertEqual(sorted(self.files()), sorted({*self.BUILT, "matchup.json"} - {"decks.md"}))
                self.assertEqual((self.temporary(), self.listed()["Week 6"].status), ([], "Decks built"))

    def test_half_a_card_cache_does_not_replace_a_good_one(self):
        good = '{"by_id": {}, "by_name": {"old card": {}}}'
        for nth in (1, 2):  # taken over from the matchup, and saved with the new cards
            with self.subTest(nth=nth):
                self.again()
                self.put("card_cache.json", good)
                with self.half_written("card_cache.json", nth):
                    self.assertEqual(self.build(), "Can't open card_cache.json: No space left on device.")
                self.assertEqual(self.files(), {"matchup.json": b'{"notes": ""}', "card_cache.json": good.encode()})
                self.assertEqual(self.temporary(), [])
                self.assertEqual(self.build(), "")
                self.assertIn(b"old card", self.files()["card_cache.json"])

    def test_a_damaged_card_cache_is_fetched_again(self):
        for damaged in ("", "{", "[]", "5", '{"by_id": {}}', '{"by_id": [], "by_name": []}', "\x00"):
            with self.subTest(damaged):
                self.again()
                self.put("card_cache.json", damaged)
                self.assertEqual(self.build(), "")
                self.assertEqual(self.requests, ["cards", "decks"])
                self.assertEqual(sorted(json.loads(self.files()["card_cache.json"])), ["by_id", "by_name"])

    def test_the_content_of_a_linked_card_cache_never_gets_into_the_matchup(self):
        for content in ("my secret", '{"my secret": 1}', '{"by_id": {}, "by_name": {"my secret": {}}}'):
            for ending in ("built", "kept", "failed"):
                with self.subTest(content, ending=ending):
                    self.again()
                    outside = self.dir / "outside.json"
                    outside.write_text(content, encoding="utf-8")
                    make_link(self.path / "card_cache.json", outside)
                    self.angels = 3 if ending == "failed" else 2
                    if ending == "kept":
                        self.during = lambda: self.put("plan.json")
                    self.assertEqual(not self.build(), ending == "built")
                    self.assertEqual((self.requests[0], outside.read_text(encoding="utf-8")), ("cards", content))
                    self.assertEqual([file for file in self.path.rglob("*") if file.is_file() and not file.is_symlink()
                                      and b"my secret" in file.read_bytes()], [])
                    self.assertEqual(len(self.temporary()), ending == "kept")

    def test_a_failed_build_does_not_touch_decks_that_turned_up(self):
        self.angels = 3
        self.put("pools.json", "old")
        self.during = lambda: self.put("plan.json")
        error = self.build()
        self.assertIn("the pool only has 2", error)
        self.assertEqual({name: self.files()[name] for name in ("pools.json", "plan.json")},
                         {"pools.json": b"old", "plan.json": b"other"})
        kept, = self.temporary()
        self.assertIn(kept.name, error)
        self.assertTrue((kept / "claude_reply.json").exists())

    def test_a_matchup_whose_build_was_stopped_halfway_can_still_be_built(self):
        # What a closed app or a power cut leaves: the matchup as it is while Claude works.
        self.during = lambda: shutil.copytree(self.path, self.dir / "Stopped")
        self.assertEqual(self.build(), "")
        self.during = lambda: None
        self.assertEqual(self.listed()["Stopped"].status, "Decks not built")
        self.assertEqual(self.build(self.dir / "Stopped"), "")
        self.assertEqual(self.listed()["Stopped"].status, "Decks built")

    def test_a_matchup_whose_folder_was_removed_is_made_again(self):
        self.assertEqual(self.build(self.dir / "Gone"), "")
        self.assertEqual(self.listed()["Gone"].status, "Decks built")

    def test_a_temporary_folder_that_cannot_be_removed_is_no_error(self):
        def during():
            file = open(self.temporary()[0] / "pools.json", "rb")  # on Windows this keeps it from being removed
            self.addCleanup(file.close)
        self.during = during
        self.assertEqual(self.build(), "")
        self.assertEqual(sorted(self.files()), sorted([*self.BUILT, "matchup.json"]))

    def test_a_pool_that_is_a_file_the_app_writes_is_refused(self):
        pool = b"Quantity,Name\n2,Serra Angel\n"
        for name in ("matchup.json", "card_cache.json", "pools.json", "claude_reply.json", "decks.md"):
            for link in ("symlink", "hard link", "the file itself"):
                with self.subTest(name, link=link):
                    self.again()
                    (self.path / name).unlink(missing_ok=True)
                    mine = self.path / (name if link == "the file itself" else "mine.csv")
                    mine.write_bytes(pool)
                    if link != "the file itself":
                        make_link(self.path / name, mine, hard=link == "hard link")
                    before = self.files()
                    error = self.build(mine=mine)
                    self.assertTrue(error.startswith(f"{mine.name} can't be a pool"), error)
                    with self.assertRaises(SimError) as cm:
                        matchups.count_cards(mine, self.path)
                    self.assertEqual(str(cm.exception), error)
                    self.assertEqual((self.requests, self.files(), self.temporary()), ([], before, []))
        self.assertEqual(matchups.count_cards(self.mine, self.path), 2)


class CountCardsTest(MatchupsTest):
    def test_counts_every_copy_the_file_lists(self):
        path = self.dir / "pool.csv"
        for content, count in ((b"Quantity,Name\n2,Horta\n1,Forest\n,Bolt\n", 4),
                               ("2 Æther Vial\nHorta\n".encode("utf-8-sig"), 3)):
            path.write_bytes(content)
            self.assertEqual(matchups.count_cards(path), count)


class DecksTest(MatchupsTest):
    def deck_file(self, text, file="me1.dck", encoding="utf-8"):
        path = self.matchup("Week 6", pools={
            "mine": {name: {"qty": 2, "card": {"name": name, "type": kind, "cost": cost, "mv": mv}}
                     for name, (kind, cost, mv) in CARDS.items()},
            "theirs": {"Shock": {"qty": 1, "card": {"name": "Shock", "type": "Instant", "cost": "{R}", "mv": 1}}}})
        (path / "decks").mkdir()
        (path / "decks" / file).write_text(text, encoding=encoding)
        return path

    def test_the_plan_is_read_with_every_deck(self):
        path = self.built()
        plan = matchups.read_plan(path)
        self.assertEqual(plan["analysis"], "Deep in white.")
        self.assertEqual(plan["mine"][0], {"label": "Me1 WU Flyers", "file": "me1_WU-Flyers.dck", "likelihood": 1,
                                           "colors": "WU", "plan": "WU Flyers wins.", "sideboard_notes": ""})
        self.assertEqual([deck["likelihood"] for deck in plan["theirs"]], [0.5, 0.5])
        self.assertEqual(matchups.read_cards(path, plan["mine"][0]["file"]), [
            ("Creatures", []), ("Other spells", []), ("Lands", [(40, "Forest", "")])])

    def test_a_plan_from_before_sideboard_notes_shows_none(self):
        path = self.matchup("Old", plan={"mine": [{"label": "Me1 A", "file": "a.dck"}], "theirs": []})
        self.assertEqual(matchups.read_plan(path), {"analysis": "", "theirs": [], "mine": [
            {"label": "Me1 A", "file": "a.dck", "likelihood": 0, "colors": "", "plan": "", "sideboard_notes": ""}]})

    def test_a_damaged_plan_is_a_plain_error(self):
        path = self.matchup("Bad", plan={"mine": [{"label": "No file"}], "theirs": []})
        with self.assertRaises(SimError) as cm:
            matchups.read_plan(path)
        self.assertIn("plan.json", str(cm.exception))

    def test_cards_are_grouped_and_sorted_with_their_costs(self):
        path = self.deck_file("[metadata]\nName=Me1\n[Main]\n7 Island\n1 Azorius Guildgate\n2 serra angel\n"
                              "1 Air Elemental\n1 Healer's Hawk\n9 Plains\n2 Pacifism\n1 Dryad Arbor\n1 Fire // Ice\n"
                              "1 Shatterskull Smashing\n1 Shock\n1 Mystery <b>Card</b>\n[Sideboard]\n1 Duress\n")
        self.assertEqual(matchups.read_cards(path, "me1.dck"), [
            ("Creatures", [(1, "Healer's Hawk", "{W}"), (1, "Air Elemental", "{3}{U}{U}"),
                           (2, "serra angel", "{3}{W}{W}")]),
            ("Other spells", [(1, "Mystery <b>Card</b>", ""), (1, "Shock", "{R}"), (2, "Pacifism", "{1}{W}"),
                              (1, "Shatterskull Smashing", "{X}{R}{R}"), (1, "Fire // Ice", "{1}{R} // {1}{U}")]),
            ("Lands", [(9, "Plains", ""), (7, "Island", ""), (1, "Azorius Guildgate", ""), (1, "Dryad Arbor", "")])])

    def test_a_deck_edited_by_hand_still_reads(self):
        path = self.deck_file("[MAIN]\r\n\r\n2 Pacifism|M21|1\r\nSerra Angel\r\n  3  Plains \r\n", encoding="utf-8-sig")
        self.assertEqual(matchups.read_cards(path, "me1.dck"), [
            ("Creatures", [(1, "Serra Angel", "{3}{W}{W}")]), ("Other spells", [(2, "Pacifism", "{1}{W}")]),
            ("Lands", [(3, "Plains", "")])])

    def test_without_pools_json_the_names_still_show(self):
        path = self.deck_file("[Main]\n2 Pacifism\n38 Plains\n")
        for content in (b"{", b'{"mine": {"Pacifism": 3}}', None):
            with self.subTest(content):
                (path / "pools.json").write_bytes(content) if content else (path / "pools.json").unlink()
                self.assertEqual(matchups.read_cards(path, "me1.dck"), [
                    ("Creatures", []), ("Other spells", [(2, "Pacifism", "")]), ("Lands", [(38, "Plains", "")])])

    def test_a_deck_file_outside_the_decks_folder_is_never_read(self):
        path = self.deck_file("[Main]\n40 Plains\n")
        for file in (path / "secret.dck", self.dir / "secret.dck"):
            file.write_text("[Main]\n1 Secret\n", encoding="utf-8")
        (path / "decks" / "sub").mkdir()
        (path / "decks" / "sub" / "deck.dck").write_text("[Main]\n1 Secret\n", encoding="utf-8")
        names = ["../secret.dck", "..\\secret.dck", "../../secret.dck", str(self.dir / "secret.dck"), "sub/deck.dck",
                 "//server/share/deck.dck", "", ".", "..", "a\x00b"]
        try:
            (path / "decks" / "link.dck").symlink_to(self.dir / "secret.dck")
            names.append("link.dck")
        except OSError:
            pass  # Windows only lets some users make links
        for name in names:
            with self.subTest(name), self.assertRaises(SimError) as cm:
                matchups.read_cards(path, name)
            self.assertIn("isn't in this matchup's decks folder", str(cm.exception))

    def test_a_missing_deck_file_is_a_plain_error(self):
        path = self.deck_file("[Main]\n40 Plains\n")
        with self.assertRaises(SimError) as cm:
            matchups.read_cards(path, "gone.dck")
        self.assertTrue(str(cm.exception).startswith("Can't open gone.dck: "))


class ExplainTest(unittest.TestCase):
    def test_known_errors_keep_their_words_and_unexpected_ones_never_show_theirs(self):
        self.assertEqual(matchups.explain(SimError("Claude API error 529:\nbusy")), "Claude API error 529:\nbusy")
        self.assertEqual(matchups.explain(SimError("Still wrong:\n  a\n  b", ["a", "b"])), "Still wrong\n• a\n• b")
        self.assertEqual(matchups.explain(PermissionError(13, "Permission denied", "C:/private/plan.json")),
                         "Can't open plan.json: Permission denied.")
        self.assertEqual(matchups.explain(OSError(28, "No space left on device")),
                         "Can't open a file: No space left on device.")
        # http.client puts the key in the message when it can't send it.
        for error in (ValueError("Invalid header value b'sk-ant-dummy\\n'"), KeyError("sk-ant-dummy"),
                      SystemExit("sk-ant-dummy")):
            message = matchups.explain(error)
            self.assertNotIn("sk-ant", message)
            self.assertIn(type(error).__name__, message)


if __name__ == "__main__":
    unittest.main()
