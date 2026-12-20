"""A matchup's tests: what was asked for, how much is finished, the results and the runs. Without PySide6, so plain
Python can test it.

The app plays one pair of decks, or one deck against the goldfish, at a time. It uses the command line's logs and result
files, so each can go on with the other's runs. Anything in the folder may be missing, damaged or edited by hand.
"""
import contextlib
import itertools
import math
import os
import re
import shutil
import stat
import tempfile
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import drawsim
import sealed_sim
from desktop import matchups
from sealed_sim import SimError

SIDES = ("on_play", "on_draw")
GAMES = {"sim": 1000, "goldfish": 200}  # asked for if nothing else was
MAX_GAMES = 100_000
SHUFFLES = 10_000  # of the draw sim, on the play and again on the draw
NEEDS_FORGE = "Full sim and goldfish need it. Draw sim works without it."


class Test(NamedTuple):
    """My deck against one of theirs ("sim") or against the goldfish ("goldfish"). The decks are places in the plan."""
    mode: str
    mine: int
    theirs: int = 0  # always 0 against the goldfish
    games: int = 0  # 0: as many as were asked for before
    new_match: bool = False  # for every game
    workers: int = 2

    @property
    def name(self):
        """What its logs' names start with, and its key in matchup.json."""
        return f"{self.prefix}m{self.mine + 1}_o{self.theirs + 1}"

    @property
    def prefix(self):
        return "goldfish_" if self.mode == "goldfish" else ""


class State(NamedTuple):
    """What is known about a test that isn't running."""
    test: Test  # with the number of games
    problem: str  # why Forge can't run: a title and a line below it, or ""
    finished: int  # how many of the games are in logs that a run reuses
    asked: int  # how many games its last run was for, or 0 if nothing tells
    results: dict  # {(my deck, their deck): result} of every pair, or of every deck with their deck 0 for goldfish
    saved: bool  # whether the result is what the logs say about these games, or about more than these
    left_out: int  # how many games the goldfish result leaves out because Forge logged no first player, if logs tell

    @property
    def result(self):
        return self.results.get((self.test.mine, self.test.theirs))

    @property
    def action(self):
        """What a run would do: "run", "resume", or "" if every game is finished and in the result."""
        if self.finished == self.test.games:
            return "" if self.saved else "resume"
        # When all of those are finished, more games were asked for since.
        before = self.asked or (games_in(self.result) + self.left_out if self.result else 0)
        return "run" if not self.finished or before and self.finished >= before else "resume"


# What there is

def look_up(path, plan, test, forge, cancel):
    """The State of a test, or None if it was cancelled."""
    asked, new_match = asked_before(path, test)
    if not test.games:
        test = test._replace(games=asked or GAMES[test.mode], new_match=new_match)
    try:
        results = read_results(path, plan, test.mode)
    except Exception:  # damaged
        results = {}
    state = State(test, forge_problem(forge), 0, asked if new_match == test.new_match else 0, results, False, 0)
    if not state.problem:
        with contextlib.suppress(SimError, OSError):  # a run explains it
            stats = logged(path, plan, test, forge, cancel)
            state = state._replace(finished=games_in(stats))
            if state.result and (games := own_games(path, test, state.result, cancel)):
                if games != test.games:
                    stats = logged(path, plan, test._replace(games=games), forge, cancel)
                if same_numbers(state.result, stats):
                    state = state._replace(saved=games >= test.games, left_out=games_in(stats) - games_in(state.result))
    return None if cancel.is_set() else state


def logged(path, plan, test, forge, cancel):
    """run_sim's stats of the games that a run of the test would take from the logs. No games once it's cancelled."""
    _, call = checked(path, plan, test, forge, cancel)
    stats = sealed_sim.finished_stats(*call, cancel)
    return stats[test.mine, test.theirs] if stats else sealed_sim.new_stats()


def same_numbers(result, stats):
    """Whether a result from its file has the numbers of run_sim's stats, as far as the file keeps them."""
    if "me" in result:
        return all(result[key] == stats[key] for key in sealed_sim.EMPTY_STATS)
    kept = Counter()
    for (side, won, turn), games in stats["tally"].items():
        if side:
            kept[side, won, turn if won else None] += games
    return kept == goldfish_stats(result)["tally"]


def own_games(path, test, result, cancel):
    """How many games a result is of, or 0 if the logs don't tell. goldfish.csv doesn't count those with no logged first
    player, so this counts the games in the logs, from the first one on, until they have all of the result's. A log that
    is newer than the .csv isn't in it: the .csv is replaced after the last game, unless it couldn't be saved."""
    games, left = 0, games_in(result)
    with contextlib.suppress(FileNotFoundError):
        saved = (path / matchups.RESULTS[test.mode][0]).stat().st_mtime_ns
        for number in itertools.count(1):
            if cancel.is_set():
                break
            file = path / "logs" / f"{test.name}_b{number:03d}.log"
            check_log(path, file)
            found = sealed_sim.parse_games(file.read_text(encoding="utf-8", errors="replace"))
            counted = len(found) if test.mode == "sim" else sum(game["first"] in (1, 2) for game in found)
            if counted > left or file.stat().st_mtime_ns > saved:
                break
            games, left = games + len(found), left - counted
    return games


def forge_problem(forge):
    """Why this Forge can't run: a title and a line below it. "" if it looks fine."""
    if not forge.strip():
        return f"No Forge file is chosen\nChoose it in the settings. {NEEDS_FORGE}"
    try:
        file = Path(forge.strip()).expanduser()
        found = file.is_file()
    except (OSError, RuntimeError, ValueError):  # RuntimeError: the ~user has no home folder
        found = False
    if not found:
        return f"Forge wasn't found\nThere's no file at {forge}. {NEEDS_FORGE}"
    if file.suffix.lower() == ".jar" and not shutil.which("java"):
        return f"Java wasn't found\nForge needs Java 17 or newer. Install it, then restart the app. {NEEDS_FORGE}"
    return ""


def engine_call(path, plan, test, forge):
    """run_sim's plan, pairs, args and log_prefix for a test, with the command line's defaults."""
    args = sealed_sim.parser().parse_args([test.mode, f"--forge={forge.strip()}", f"--out={path}",
                                           f"--games={test.games}", f"--workers={test.workers}",
                                           *(["--batch=1"] if test.new_match else [])])
    plan = sealed_sim.goldfish_plan(plan) if test.mode == "goldfish" else plan
    return plan, [(test.mine, test.theirs)], args, test.prefix


def asked_before(path, test):
    """(games, whether each is a new match) of the test's last run, or (0, False)."""
    try:
        asked = matchups.read_own(path / "matchup.json")["tests"][test.name]
        games, new_match = asked["games"], asked["new_match"]
    except (KeyError, TypeError):
        return 0, False
    return (games, new_match is True) if type(games) is int and 0 < games <= MAX_GAMES else (0, False)


def save_asked(path, test):
    """Keep the number of games in matchup.json. False if it can't be saved: damaged or a link, it stays as it is."""
    file = path / "matchup.json"
    with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
        saved = {}
        if file.is_symlink():
            return False
        with contextlib.suppress(FileNotFoundError):
            saved = matchups.read_json(file)
        tests = saved.get("tests", {}) | {test.name: {"games": test.games, "new_match": test.new_match}}
        matchups.save_setup(path, **saved | {"tests": tests})
        return True
    return False


# The results

def read_results(path, plan, mode):
    """State.results from the files, without what is older than the decks. Raises any error if a file is damaged."""
    if mode == "sim":
        return {pair: pair_stats(row) for pair, row in matchups.pair_rows(path, plan).items()}
    places = {(i, side): ((deck["label"], side), [deck["file"]])
              for i, deck in enumerate(plan["mine"]) for side in SIDES}
    rows = matchups.read_rows(path, "goldfish.csv", ("my_deck", "side"), places)
    return {(i, 0): {side: goldfish_side(rows[i, side]) for side in SIDES}
            for i in range(len(plan["mine"])) if all((i, side) in rows for side in SIDES)}


def pair_stats(row):
    """run_sim's stats for a pair, from its row in results.csv."""
    names = {"me": "my_wins", "opp": "opp_wins", "missing": "no_result"}
    stats = {key: int(row.get(names.get(key, key)) or 0) for key in sealed_sim.EMPTY_STATS}
    won = [stats[f"{side}_wins"] for side in SIDES]
    lost = [stats[f"{side}_games"] - wins for side, wins in zip(SIDES, won)]
    if min(*stats.values(), *lost) < 0 or sum(won) > stats["me"] or sum(lost) > stats["opp"] or \
            max(stats.values()) > 10 ** 9:
        raise ValueError("not a result")
    return stats


def goldfish_side(row):
    """A deck's games on one side, from its row in goldfish.csv."""
    rounds = {int(turn): int(wins) for turn, wins in (item.split(":") for item in row["turn_counts"].split())}
    games, wins = int(row["games"]), int(row["wins"])
    if not 0 <= sum(rounds.values()) <= wins <= games <= 10 ** 9 or min(rounds.values(), default=1) < 1 or \
            not all(0 < turn < 1000 for turn in rounds):
        raise ValueError("not a goldfish result")
    return {"games": games, "wins": wins, "rounds": rounds, "median": row["median_turns"],
            "middle": (row["q1_turns"], row["q3_turns"])}


def goldfish_stats(sides):
    """run_sim's stats for goldfish_report. goldfish.csv doesn't have the games without a side or a result."""
    tally = Counter()
    for side, games in sides.items():
        tally.update({(side, True, turn): wins for turn, wins in games["rounds"].items()})
        tally[side, True, None] = games["wins"] - sum(games["rounds"].values())
        tally[side, False, None] = games["games"] - games["wins"]
    return {"tally": +tally}  # without the zeros


def games_in(result):
    """How many games a result is of."""
    if "me" in result:
        return sum(result[key] for key in ("me", "opp", "draws", "missing"))
    return sum(result[side]["games"] for side in SIDES)


def rates(stats):
    """A pair's (title, decided games, (win rate, low, high) or None) for the blend, each side and all games."""
    play, draw = ((stats[f"{side}_wins"], stats[f"{side}_games"]) for side in SIDES)
    every = stats["me"], stats["me"] + stats["opp"]

    def rate(wins, games):
        return (wins / games, *sealed_sim.wilson(wins, games)) if games else None
    return [("50/50 blend", play[1] + draw[1], sealed_sim.blend(*play, *draw)), ("On the play", play[1], rate(*play)),
            ("On the draw", draw[1], rate(*draw)), ("All games", every[1], rate(*every))]


def headline(stats):
    """The pair's (win rate, low, high): the blend, or all games if there's none, as in results.txt. None if no game was
    decided: then the pair counts as not run."""
    blend, _, _, every = rates(stats)
    return blend[2] or every[2]


def expected(plan, results, mine):
    """My deck's win rate weighted by the chance of each of their decks, or None until it has played them all."""
    found = [results.get((mine, j)) for j in range(len(plan["theirs"]))]
    found = [stats and headline(stats) for stats in found]
    if not all(found):
        return None
    return math.fsum(rate[0] * deck["likelihood"] for rate, deck in zip(found, plan["theirs"]))


# A run

def run(path, plan, test, forge, start_over, cancel, progress):
    """Play a test and save its result. False if it was cancelled; then, as after an error, the finished games stay.

    progress("checking", (finished games, 0)) comes before the test game and progress("playing", (finished games,
    seconds left)) after it and after each batch. The seconds are 0 until there's something to go by.
    progress("not kept", None) comes if matchup.json can't be saved. The run goes on."""
    if problem := forge_problem(forge):
        raise SimError(problem)
    decks, call = checked(path, plan, test, forge, cancel)
    if cancel.is_set():
        return False
    if test.mode == "goldfish":
        put_goldfish(path)

    def keep():
        if not save_asked(path, test):
            progress("not kept", None)
    if not start_over:
        keep()
    stats = None if start_over else sealed_sim.finished_stats(*call, cancel)
    if cancel.is_set():
        return False
    finished = games_in(stats[test.mine, test.theirs]) if stats else 0
    progress("checking", (finished, 0))

    def ready():
        if start_over:  # only now: if the test game fails or is cancelled, the old games are still there
            remove_logs(path, test, cancel)
            if cancel.is_set():
                return
            keep()
        progress("playing", (finished, 0))

    def show(done_games, total_games, job, cached, seconds):
        nonlocal finished
        finished += 0 if cached else job["games"]
        progress("playing", (finished, seconds))
    stats = sealed_sim.run_sim(*call[:3], show, cancel, test.prefix, ready)
    if stats is None:
        return False
    try:
        changed = deck_files(path, plan, test) != decks
    except (SimError, OSError):
        changed = True
    if changed:
        raise SimError(f"The decks of {path.name} changed during the test, so its result wasn't saved. Run it again "
                       "for the decks as they are now.")
    try:
        save_result(path, plan, test, stats)
    except OSError as error:
        raise SimError("Every game is finished and kept, but the result couldn't be saved.\n" + matchups.explain(error))
    return True


def checked(path, plan, test, forge, cancel):
    """(what is in the test's deck files, its engine_call), once everything that a run reads or writes is known to be in
    the matchup. Else SimError or OSError. It writes nothing. After a cancel, not everything was checked."""
    decks = deck_files(path, plan, test)
    if test.mode == "goldfish":
        check_goldfish(path)
    call = engine_call(path, plan, test, forge)
    check_folder(path, "logs")
    for jobs in sealed_sim.plan_batches(*call, cancel):
        for job in jobs:
            if cancel.is_set():
                break
            check_log(path, job["log"])
    return decks, call


def deck_files(path, plan, test):
    """What is in the test's deck files. SimError unless the matchup still has the plan that the page shows."""
    if matchups.read_plan(path) != plan:
        raise SimError(f"The decks of {path.name} have changed since you opened it. Open the matchup again.")
    check_folder(path, "decks")
    decks = [plan["mine"][test.mine]] + ([plan["theirs"][test.theirs]] if test.mode == "sim" else [])
    return [matchups.deck_path(path, deck["file"]).read_bytes() for deck in decks]


def put_goldfish(path):
    """Make the goldfish's deck, byte for byte as the command line does. Another file with its name stays."""
    file = path / "decks" / "goldfish.dck"
    with contextlib.suppress(FileExistsError):
        if not file.exists():
            matchups.add_file(file, sealed_sim.GOLDFISH_DECK.replace("\n", os.linesep).encode())
    check_goldfish(path)


def check_goldfish(path):
    """SimError if another file has the name of the goldfish's deck."""
    file = matchups.deck_path(path, "goldfish.dck")
    with contextlib.suppress(FileNotFoundError):
        if file.read_text(encoding="utf-8", errors="replace") != sealed_sim.GOLDFISH_DECK:
            raise SimError(f"goldfish.dck in the decks folder of {path.name} isn't the deck of 40 Plains that the app "
                           "makes, so nothing was run. Rename or move it.")


def check_folder(path, name):
    """SimError if a folder of the matchup is a link: what is in it belongs to something else."""
    if matchups.is_link(path / name):
        raise SimError(f"The {name} folder in {path.name} is a link, so nothing was run. Move the link somewhere else.")


def check_log(path, file):
    """SimError if a log that the run may write is a link: that would change a file somewhere else."""
    with contextlib.suppress(FileNotFoundError):
        info = file.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            raise SimError(f"{file.name} in the logs folder of {path.name} is a link or a folder, so nothing was "
                           "run. Rename or move it.")


def remove_logs(path, test, cancel):
    """Remove the logs of the test's own batches, however many games they were for. Nothing else in the folder."""
    batch = re.compile(rf"{test.name}_b(\d{{3}}|[1-9]\d{{3,}})\.log")  # the names plan_batches gives
    try:
        with contextlib.suppress(FileNotFoundError):
            for file in (path / "logs").iterdir():
                if cancel.is_set():
                    return
                if batch.fullmatch(file.name) and file.is_file(follow_symlinks=False):
                    file.unlink()
    except OSError as error:
        raise SimError("The test couldn't start over, because an old log can't be removed.\n" + matchups.explain(error))


def save_result(path, plan, test, stats):
    """Write the command line's result files: the test's result, and the earlier ones that are still right."""
    try:
        earlier = read_results(path, plan, test.mode)
    except OSError:  # it may be fine, so it must stay
        raise
    except Exception:  # damaged
        earlier = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        if test.mode == "goldfish":
            earlier = {place: goldfish_stats(sides) for place, sides in earlier.items()}
            sealed_sim.goldfish_report(sealed_sim.goldfish_plan(plan), earlier | stats, Path(folder))
        else:
            sealed_sim.report(plan, earlier | stats, Path(folder))
        for name in reversed(matchups.RESULTS[test.mode]):  # the .csv last: look_up takes it as a sign of both
            matchups.replace_file(path / name, (Path(folder) / name).read_bytes())


def time_left(seconds):
    minutes = round(seconds / 60)
    if not minutes:
        return "less than a minute left"
    parts = [f"{count} {unit}{'s' if count > 1 else ''}"
             for count, unit in ((minutes // 60, "hour"), (minutes % 60, "minute")) if count]
    return f"about {' and '.join(parts)} left"


# The draw sim

def draw_sim(path, file):
    """(drawsim's report on the play, the one on the draw, {spell: mana cost}) for a deck file. Nothing is saved."""
    deck = [(count, name) for _, cards in matchups.read_cards(path, file) for count, name, _ in cards]
    if sum(count for count, _ in deck) < 7:
        raise SimError("This deck has fewer than 7 cards, so it can't draw an opening hand.")
    cache = f"card_cache.json in {path.name}"
    try:
        by_name = matchups.read_own(path / "card_cache.json")["by_name"]
        unknown = [name for _, name in deck if not drawsim.card_info(name, by_name)]
        if not unknown:
            play, draw = (drawsim.simulate(deck, by_name, games=SHUFFLES, on_play=on_play) for on_play in (True, False))
            return play, draw, {name: str(by_name[name.lower()]["cost"]) for name in play["spells"]}
    except Exception:  # whatever is wrong with the file
        raise SimError(f"The draw sim needs the card text in {cache}, and that file is missing or damaged.")
    raise SimError(f"The draw sim doesn't know these cards, because {cache} has no text for them: "
                   f"{', '.join(unknown)}.")
