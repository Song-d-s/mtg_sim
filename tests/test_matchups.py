"""Tests for the desktop app's matchup folders. They run on plain Python, in throwaway folders."""
import io
import json
import os
import sys
import tempfile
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


def make_link(path, target):
    """A link to a file or folder. To a folder on Windows it's a junction, which needs no special rights."""
    try:
        if os.name == "nt" and target.is_dir():
            import _winapi
            _winapi.CreateJunction(str(target), str(path))
        else:
            path.symlink_to(target)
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
        (path / "logs" / "m1_o2_b001.log").write_text("log", encoding="utf-8")  # newer than the results
        self.assertEqual(self.row(), ("Tested", None, ""))
        self.add_results(path, {(0, 1): decided(8, 2)})
        self.assertEqual(self.row(), ("Tested", 0.8, "Me1 WU Flyers against Opp2 BG Value"))  # the only one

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


class LinkTest(MatchupsTest):
    def refused(self, act, *args, **kwargs):
        with self.assertRaises(SimError) as cm:
            act(*args, **kwargs)
        return str(cm.exception)

    def test_a_link_out_of_the_matchup_is_refused_and_nothing_is_written(self):
        outside = self.dir / "outside"
        outside.mkdir()
        for name in ("matchup.json", "card_cache.json", "pools.json", "claude_reply.json", "decks.md", "plan.json",
                     "decks", "decks/me1_A.dck"):
            for there in (True, False):  # a link to something that isn't there would create it
                with self.subTest(name, there=there):
                    path = self.matchup(f"{Path(name).name} {there}")
                    target = outside / f"{there} {Path(name).name}"
                    target.mkdir() if name == "decks" else target.write_text("{}", encoding="utf-8")
                    (path / name).parent.mkdir(exist_ok=True)
                    make_link(path / name, target)
                    if not there:
                        target.rmdir() if name == "decks" else target.unlink()
                    message = self.refused(matchups.check_links, path)
                    self.assertIn(f"{Path(name).name} is a link", message)
                    self.assertEqual(self.refused(matchups.save_setup, path, my_pool="a"), message)
                    self.assertEqual(target.exists(), there)
                    if there:
                        self.assertEqual(list(target.iterdir()) if name == "decks" else target.read_text("utf-8"),
                                         [] if name == "decks" else "{}")
                    if name != "matchup.json":
                        self.assertFalse((path / "matchup.json").exists())

    def test_the_matchup_folder_itself_may_be_a_link(self):
        self.built("Real")
        make_link(self.dir / "Week 6", self.dir / "Real")
        matchups.check_links(self.dir / "Week 6")
        matchups.save_setup(self.dir / "Week 6", my_pool="a", opponent_pool="b", notes="")
        self.assertEqual(matchups.read_setup(self.dir / "Real")["my_pool"], "a")

    def test_a_link_that_stays_in_the_matchup_is_fine(self):
        path = self.matchup("Week 6", real={})
        make_link(path / "matchup.json", path / "real.json")
        matchups.save_setup(path, my_pool="a", opponent_pool="b", notes="")
        self.assertIn('"a"', (path / "real.json").read_text(encoding="utf-8"))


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
