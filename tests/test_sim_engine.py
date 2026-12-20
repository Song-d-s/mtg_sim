"""What the desktop app's tests need of the engine: counting finished games, the time left and the goldfish's parts.
No test starts Forge."""
import argparse
import io
import json
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import sealed_sim  # noqa: E402
from test_sealed_sim import (TempDirTest, draw, fake_forge, forge_games, game_results, setUpModule,  # noqa: E402, F401
                             tearDownModule, win)


class EngineTest(TempDirTest):
    def setUp(self):
        super().setUp()
        (self.dir / "decks").mkdir()
        for name in ("me1.dck", "opp1.dck", "opp2.dck"):
            (self.dir / "decks" / name).write_text(f"[Main]\n40 {name}\n", encoding="utf-8")
        self.write("forge.jar", "")
        self.plan = {"mine": [{"label": "Me1", "file": "me1.dck"}],
                     "theirs": [{"label": "Opp1", "file": "opp1.dck"}, {"label": "Opp2", "file": "opp2.dck"}]}
        self.args = argparse.Namespace(out=str(self.dir), forge=str(self.dir / "forge.jar"), java_mem="2g", games=10,
                                       batch=2, workers=1, format="constructed", game_timeout=300, fresh=False)
        self.launches = []

    def run_sim(self, script=None, pairs=((0, 0),), **options):
        with fake_forge(script or (lambda proc: game_results(forge_games(proc.cmd))), self.launches), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            return sealed_sim.run_sim(self.plan, list(pairs), self.args, **options)

    def finished(self, pairs=((0, 0),), **options):
        """How many games count as finished. Nothing may start Forge: Popen is refused outside fake_forge."""
        stats = sealed_sim.finished_stats(self.plan, list(pairs), self.args, **options)
        return stats and sum(pair[key] for pair in stats.values() for key in ("me", "opp", "draws", "missing"))


class FinishedGamesTest(EngineTest):
    def test_only_the_games_a_run_would_take_from_its_logs_count(self):
        self.assertEqual(self.finished(), 0)  # not even a logs folder yet
        self.assertFalse((self.dir / "logs").exists())
        self.run_sim()
        self.assertEqual((self.finished(), self.finished([(0, 0), (0, 1)])), (10, 10))
        logs = self.dir / "logs"
        (logs / "m1_o1_b002.log").unlink()
        short = logs / "m1_o1_b003.log"
        short.write_text(short.read_text(encoding="utf-8").replace(win(2), ""), encoding="utf-8")
        self.assertEqual(self.finished(), 6)
        # The same number that a run then takes from its logs.
        self.launches.clear()
        self.run_sim()
        self.assertEqual([forge_games(proc.cmd) for proc in self.launches], [1, 2, 2])

    def test_the_logs_say_the_same_as_the_run_that_wrote_them(self):
        lines = ["Turn: Turn 1 (Ai(1)-x)\nGame Outcome: Turn 6\n" + win(1, 1), win(1, 2), draw(1),
                 "Turn: Turn 1 (Ai(2)-x)\nGame Outcome: Turn 9\n" + win(1, 1), "Turn: Turn 1 (Ai(2)-x)\n" + draw(1)]
        self.args.batch = 1
        pairs = [(0, 0), (0, 1)]
        played = self.run_sim(lambda proc: lines[len(self.launches) % len(lines)], pairs)
        self.assertEqual(sealed_sim.finished_stats(self.plan, pairs, self.args), played)
        self.assertGreater(len(played[0, 0]["tally"]), 3)
        # A pair without logs has no games.
        self.assertEqual(sealed_sim.finished_stats(self.plan, pairs, self.args, "goldfish_"),
                         dict.fromkeys(pairs, sealed_sim.EMPTY_STATS | {"tally": {}}))

    def test_more_games_keep_the_finished_batches_and_a_changed_deck_forge_or_batch_does_not(self):
        self.run_sim()
        self.args.games = 13
        self.assertEqual(self.finished(), 10)
        self.args.batch = 1
        self.assertEqual(self.finished(), 0)
        self.args.batch = 2
        self.write("other.jar", "")
        with mock.patch.object(self.args, "forge", str(self.dir / "other.jar")):
            self.assertEqual(self.finished(), 0)
        (self.dir / "decks" / "opp1.dck").write_text("[Main]\n40 Forest\n", encoding="utf-8")
        self.assertEqual(self.finished(), 0)

    def test_goldfish_logs_and_sims_are_counted_apart(self):
        self.run_sim(log_prefix="goldfish_")
        self.assertEqual((self.finished(), self.finished(log_prefix="goldfish_")), (0, 10))

    def test_a_missing_forge_is_a_plain_error(self):
        self.args.forge = str(self.dir / "gone.jar")
        with self.assertRaises(sealed_sim.SimError):
            self.finished()


class CancelTest(EngineTest):
    """A test can have 100,000 batches, so a cancel mustn't wait until all of them were looked at."""

    def setUp(self):
        super().setUp()
        self.args.games, self.args.batch, self.cancel = 500, 1, threading.Event()

    def test_counting_stops_without_a_partial_count(self):
        self.args.games = 5
        self.run_sim()
        self.args.games, real, read = 500, sealed_sim.finished_log, []

        def finished_log(job, fingerprint):
            read.append(job)
            if len(read) == 3:
                self.cancel.set()
            return real(job, fingerprint)
        with mock.patch.object(sealed_sim, "finished_log", finished_log):
            self.assertIsNone(self.finished(cancel=self.cancel))
        self.assertEqual(len(read), 3)
        self.assertEqual(self.finished(cancel=threading.Event()), 5)

    def test_planning_stops(self):
        self.cancel.set()
        jobs, _ = sealed_sim.plan_batches(self.plan, [(0, 0), (0, 1)], self.args, "", self.cancel)
        self.assertEqual(jobs, [])
        self.assertEqual(len(sealed_sim.plan_batches(self.plan, [(0, 0), (0, 1)], self.args, "")[0]), 1000)

    def test_a_run_that_is_cancelled_does_not_line_up_its_batches(self):
        lined_up, real = [], sealed_sim.ThreadPoolExecutor.submit

        def submit(pool, work, job, *args):
            lined_up.append(job)
            return real(pool, work, job, *args)
        with mock.patch.object(sealed_sim.ThreadPoolExecutor, "submit", submit):
            self.assertIsNone(self.run_sim(cancel=self.cancel, ready=self.cancel.set))
        self.assertEqual(len(lined_up), 1)  # the test game


class TimeLeftTest(EngineTest):
    """progress gets the seconds left. Batches taken from earlier logs take no time."""

    def times_left(self):
        """(games done, taken from a log, seconds left) at each step of a run whose every batch takes 60 s."""
        now = [1000.0]
        clock = types.SimpleNamespace(time=lambda: now[0], monotonic=time.monotonic)

        def script(proc):
            now[0] += 60
            return game_results(forge_games(proc.cmd))
        steps = []
        with mock.patch.object(sealed_sim, "time", clock):
            self.run_sim(script, progress=lambda done, total, job, cached, eta: steps.append((done, cached, eta)))
        return steps

    def test_a_whole_run(self):
        self.assertEqual(self.times_left(), [(2, False, 240), (4, False, 180), (6, False, 120), (8, False, 60),
                                             (10, False, 0)])

    def test_after_a_resume_only_the_games_that_were_played_count(self):
        self.args.games = 6
        self.run_sim()
        self.args.games = 10
        steps = self.times_left()
        self.assertEqual(steps[:3], [(2, True, 0), (4, True, 0), (6, True, 0)])  # nothing was played yet
        self.assertEqual(steps[3:], [(8, False, 60), (10, False, 0)])


class ReadyTest(EngineTest):
    def test_ready_is_called_once_when_every_test_game_is_done_and_before_the_batches(self):
        seen = []
        self.run_sim(pairs=[(0, 0), (0, 1)], ready=lambda: seen.append([forge_games(p.cmd) for p in self.launches]),
                     progress=lambda *call: seen.append("batch"))
        self.assertEqual(seen, [[1, 1]] + ["batch"] * 10)

    def test_ready_is_not_called_when_a_test_game_fails_or_the_run_is_cancelled(self):
        ready, cancel = mock.Mock(), threading.Event()
        with self.assertRaises(sealed_sim.SimError):
            self.run_sim(lambda proc: "no result", ready=ready)
        cancel.set()
        self.assertIsNone(self.run_sim(ready=ready, cancel=cancel))
        ready.assert_not_called()


class SharedPartsTest(TempDirTest):
    """The parts of the command line that the app uses too, so both do the same."""

    def test_the_parser_has_the_command_lines_defaults(self):
        args = sealed_sim.parser().parse_args(["sim", "--forge=-odd forge.jar"])
        self.assertEqual(vars(args), {"command": "sim", "out": "run", "forge": "-odd forge.jar", "games": 1000,
                                      "batch": 50, "workers": 2, "format": "constructed", "game_timeout": 300,
                                      "java_mem": "2g", "fresh": False})

    def test_goldfish_writes_the_shared_deck_and_plays_the_shared_plan(self):
        plan = {"analysis": "", "mine": [{"label": "Me1", "file": "me1.dck"}], "theirs": [{"label": "Opp1"}]}
        self.write("plan.json", json.dumps(plan))
        with mock.patch.object(sealed_sim, "run_sim", return_value={}) as run_sim, \
                mock.patch.object(sealed_sim, "goldfish_report"):
            sealed_sim.cmd_goldfish(argparse.Namespace(out=str(self.dir)))
        self.assertEqual((self.dir / "decks" / "goldfish.dck").read_text(encoding="utf-8"), sealed_sim.GOLDFISH_DECK)
        self.assertEqual(run_sim.call_args.args[0], sealed_sim.goldfish_plan(plan))
        self.assertEqual(sealed_sim.goldfish_plan(plan), {
            "mine": plan["mine"], "theirs": [{"label": "Goldfish", "file": "goldfish.dck", "likelihood": 1}]})


if __name__ == "__main__":
    unittest.main()
