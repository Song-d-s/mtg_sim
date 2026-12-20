"""Matchup folders: what the desktop app lists, reads and saves. Without PySide6, so plain Python can test it.

A matchup is a folder in the layout of the command line's --out, plus matchup.json: the two pool files and the notes,
and chat.json: the chat about the decks (chats.py).
Anything in a folder may be missing, damaged or edited by hand.
"""
import contextlib
import csv
import json
import ntpath
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import sealed_sim
from sealed_sim import SimError

SETUP = {"my_pool": "", "opponent_pool": "", "notes": ""}  # matchup.json's keys; it may hold others
# A build's files besides plan.json and the decks. A later build replaces them.
FILES = ("card_cache.json", "pools.json", "claude_reply.json", "decks.md")
RESULTS = {"sim": ("results.csv", "results.txt"), "goldfish": ("goldfish.csv", "goldfish.txt")}  # a test's files
LOG_RE = re.compile(r"m(\d+)_o(\d+)_b\d+\.log")  # a batch log of sim, not of a test game or of goldfish


class Matchup(NamedTuple):
    path: Path
    status: str
    win_rate: float | None  # of the pair tested last; None for a tested matchup if nothing tells which pair that is
    pair: str
    changed: str


def explain(error):
    """Any error as a message for the user. An unexpected one's own text can hold the API key, so it's left out."""
    if isinstance(error, SimError):
        # Deck problems get a line each, below what the message says before it lists them.
        return "\n• ".join([str(error).partition(":\n")[0], *error.problems]) if error.problems else str(error)
    if isinstance(error, OSError):
        return f"Can't open {Path(str(error.filename or 'a file')).name}: {error.strerror or type(error).__name__}."
    return f"Something unexpected went wrong ({type(error).__name__})."


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


# The list

def list_matchups(folder, now):
    """Every matchup in the folder, the one changed last first. SimError if the folder can't be read."""
    try:
        paths = [path for path in Path(folder).iterdir()
                 if any((path / name).is_file() for name in ("matchup.json", "plan.json", "pools.json"))]
    except OSError as error:
        raise SimError(explain(error))
    changed = {path: last_changed(path) for path in paths}
    return [read_matchup(path, date_text(changed[path], now))
            for path in sorted(paths, key=changed.get, reverse=True)]


def read_matchup(path, changed):
    if not (path / "plan.json").exists():
        return Matchup(path, "Decks not built", None, "", changed)
    try:
        result = latest_result(path)
    except Exception:  # whatever is wrong with its files, the matchup stays in the list
        result = None
    if result is None:
        return Matchup(path, "Decks built", None, "", changed)
    return Matchup(path, "Tested", *result, changed)


def latest_result(path):
    """(win rate, pair) of the pair tested last: the one with the newest batch log that results.csv can include.
    (None, "") if several are tested and no log tells, or None if the decks as they are now have no result."""
    tested = {}  # by the pair's numbers in its log names
    for (i, j), row in pair_rows(path, read_plan(path)).items():
        if int(row["my_wins"]) + int(row["opp_wins"]) > 0:
            rate = float(row.get("blend_win_pct") or row["win_pct"])
            if not 0 <= rate <= 1:
                raise ValueError("not a win rate")
            tested[i + 1, j + 1] = rate, f"{row['my_deck']} against {row['opponent_deck']}"
    if len(tested) < 2:
        return next(iter(tested.values()), None)
    saved, played = (path / "results.csv").stat().st_mtime, {}
    for log in (path / "logs").glob("m*.log"):
        m = LOG_RE.fullmatch(log.name)
        pair = m and (int(m[1]), int(m[2]))
        when = log.stat().st_mtime
        if pair in tested and when <= saved:  # a newer log is from a run that was stopped before its results
            played[pair] = max(played.get(pair, when), when)
    latest = [pair for pair, when in played.items() if when == max(played.values())]
    return tested[latest[0]] if len(latest) == 1 else (None, "")


def pair_rows(path, plan):
    """{(my deck, their deck): its row in results.csv}, by the decks' places in the plan. See read_rows."""
    return read_rows(path, "results.csv", ("my_deck", "opponent_deck"), {
        (i, j): ((me["label"], opp["label"]), [me["file"], opp["file"]])
        for i, me in enumerate(plan["mine"]) for j, opp in enumerate(plan["theirs"])})


def read_rows(path, name, columns, places):
    """{place: row} of a results file, for every place whose decks are still as they were when it was written.

    places is {place: (what its row has in these columns, its deck files)}, in the order the engine writes them, which
    tells decks with the same name apart. Rows that don't fit them are left out. A damaged file raises any error."""
    file, rows, named = path / name, {}, {}
    if not file.exists():
        return {}
    saved = file.stat().st_mtime
    if saved < (path / "plan.json").stat().st_mtime:
        return {}
    with open(file, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            rows.setdefault(tuple(row[column] for column in columns), []).append(row)
    for place, (names, _) in places.items():
        named.setdefault(names, []).append(place)
    return {place: row for names, same in named.items() if len(rows.get(names, ())) == len(same)
            for place, row in zip(same, rows[names])
            if all(unchanged_since(saved, path, deck) for deck in places[place][1])}


def unchanged_since(when, path, file):
    """Whether a deck file is there and wasn't edited after that time."""
    try:
        return deck_path(path, file).stat().st_mtime <= when
    except (OSError, SimError):
        return False


def last_changed(path):
    times = [0]
    for name in ("matchup.json", "plan.json", "results.csv", "claude_reply.json"):
        try:
            times.append((path / name).stat().st_mtime)
        except OSError:
            pass  # not there yet
    return max(times)


def date_text(timestamp, now):
    """"Today, 14:20", "12 December" or, for another year, "12 December 2025". "" for 0: none of the files is there."""
    if not timestamp:
        return ""
    try:
        when = datetime.fromtimestamp(timestamp)
    except (OSError, OverflowError, ValueError):  # a date this computer can't show
        return ""
    if when.date() == now.date():
        return f"Today, {when:%H:%M}"
    return f"{when.day} {when:%B}" + (f" {when.year}" if when.year != now.year else "")


def cards(count):
    return "1 card" if count == 1 else f"{count} cards"


# A new matchup

def new_path(folder, name):
    """The folder for a new matchup. SimError unless the name is free and works on Windows, Mac and Linux."""
    if not name.strip():
        raise SimError("Give the matchup a name.")
    if set(name) & set('\\/:*?"<>|') or not name.isprintable():
        raise SimError('The name can\'t contain \\ / : * ? " < > | or hidden characters.')
    if name[-1] in ". ":
        raise SimError("The name can't end with a dot or a space.")
    if ntpath.isreserved(name):
        raise SimError(f"Windows reserves the name {name}. Choose another one.")
    if len(name.encode()) > 100:  # also leaves room for the deck files: Windows limits a whole path to 260 characters
        raise SimError("The name is too long.")
    path = Path(folder) / name
    if path.exists():
        raise SimError(f"The matchup folder already has {name}. Choose another name.")
    return path


def read_own(file):
    """The JSON object in a matchup's file. {} if it's missing, damaged or a link, whose content isn't the matchup's."""
    try:
        return {} if file.is_symlink() else dict(read_json(file))
    except Exception:
        return {}


def read_setup(path):
    """matchup.json's pool files and notes, "" where it has none."""
    saved = read_own(path / "matchup.json")
    return {key: str(saved.get(key) or "") for key in SETUP}


def save_setup(path, /, **setup):
    """Save the pool files and notes, or other keys, in matchup.json. Keys this version doesn't know stay."""
    file = path / "matchup.json"
    replace_file(file, json.dumps(read_own(file) | setup, indent=2).encode())


def count_cards(pool, path=None):
    """How many cards a pool file lists. SimError if it can't be read, or can't be a pool of the matchup in path."""
    if path:
        check_pool(pool, path)
    return sum(entry["qty"] for entry in sealed_sim.load_pool(pool))


def check_pool(pool, path):
    """SimError if a pool is a file that the app writes in this matchup, under any name: it would be lost."""
    for name in ("matchup.json", "chat.json", *FILES, "plan.json", *RESULTS["sim"], *RESULTS["goldfish"]):
        with contextlib.suppress(OSError, ValueError):  # one of them isn't there
            if os.path.samefile(pool, path / name):
                raise SimError(f"{Path(pool).name} can't be a pool: it's the same file as {name} in {path.name}, which "
                               "the app writes.\nChoose another file, or a copy of it.")


# Writing files. Another program may work in the same folder, and any name in it may be a link.

def create_file(file, data):
    """Write a new file. FileExistsError if its name is taken. If it can't be written to its end, a part stays."""
    if os.path.lexists(file):  # on Windows, "x" would follow a link whose target isn't there
        raise FileExistsError(17, "File exists", str(file))
    with open(file, "xb") as new:
        new.write(data)


@contextlib.contextmanager
def written(file, data):
    """A whole new file beside this one, with a random name, to give it this one's name in one step."""
    new = file.with_name(f"{file.name}.{uuid.uuid4().hex}")
    try:
        create_file(new, data)
        yield new
    except OSError as error:
        error.filename = str(file)  # the name the user knows
        raise
    finally:
        with contextlib.suppress(OSError):  # it has the other name now
            new.unlink()


def replace_file(file, data):
    """Give a name a new file. What was there, or what that links to, isn't written to."""
    with written(file, data) as new:
        os.replace(new, file)


def add_file(file, data):
    """Write a new file in one step, so that there's never a part of it. FileExistsError if its name is taken.
    Only on a drive without hard links, a part stays if it can't be written to its end."""
    with written(file, data) as new:
        try:
            os.link(new, file)
        except OSError:  # the drive has no hard links, or the name is taken: then this fails too
            create_file(file, data)


# Building the decks

class HasDecks(SimError):
    """The matchup has decks, or may have."""


def check_free(path):
    """SimError if the matchup has decks, or may have, or has no place for the build's files.
    Only a decks folder that is empty or not there has no decks."""
    decks = path / "decks"
    try:
        with contextlib.suppress(FileNotFoundError):
            (path / "plan.json").lstat()
            raise HasDecks(f"{path.name} already has deck files, so nothing was built. Make a new matchup for new "
                           "decks.")
        if is_link(decks):
            raise HasDecks(f"The decks folder in {path.name} is a link, so nothing was built. Move the link "
                           "somewhere else.")
        with contextlib.suppress(FileNotFoundError):
            if any(decks.iterdir()):
                raise HasDecks(f"{path.name} has a decks folder with files in it, but no plan.json. "
                               f"{finished_decks(path)}{move_decks(path)}")
    except OSError as error:
        raise SimError(explain(error))
    check_names(path)


def move_decks(path):
    """How to go on. Never to delete anything: the decks folder can hold the user's own files."""
    return f"To build in {path.name}, move its decks folder somewhere else, or make a new matchup."


def finished_decks(path):
    """A sentence about the newest build folder in the matchup that has a whole plan.json and all its decks, or ""."""
    found = []
    for folder in path.glob("build-*"):
        with contextlib.suppress(SimError, OSError):  # it isn't finished, or can't be read
            plan = read_plan(folder)
            decks = plan["mine"] + plan["theirs"]
            if decks and all(deck_path(folder, deck["file"]).is_file() for deck in decks):
                found.append(((folder / "plan.json").stat().st_mtime, folder.name))
    return (f"The folder {max(found)[1]} in it may have the finished decks of an earlier build: move it into the "
            "matchup folder to use them. ") if found else ""


def check_names(path):
    """SimError if something other than a file, or a link to one, has the name of a file that the build replaces."""
    for name in FILES:
        if os.path.lexists(path / name) and not (path / name).is_file():
            raise SimError(f"{name} in {path.name} isn't a file, so the build can't save its own {name} there. "
                           "Rename or move it.")


def is_link(folder):
    return folder.is_symlink() or folder.is_junction()


def build(engine, path, setup, model, progress):
    """Have the engine's build_decks build into a temporary folder in the matchup, then put the result in place.

    The request to Claude takes minutes. Whatever turns up in the matchup until it ends stays as it is. If anything
    can't be put in place, the temporary folder stays, and the SimError names it."""
    check_free(path)
    for key in ("my_pool", "opponent_pool"):
        check_pool(setup[key], path)
    path.mkdir(parents=True, exist_ok=True)  # it may have been removed since its page opened
    work, error = Path(tempfile.mkdtemp(prefix="build-", dir=path)), None
    try:
        cache = read_own(path / "card_cache.json")
        if all(isinstance(cache.get(part), dict) for part in ("by_id", "by_name")):  # or the cards are fetched again
            (work / "card_cache.json").write_text(json.dumps(cache, indent=1), encoding="utf-8")
        engine(setup["my_pool"], setup["opponent_pool"], work, model, setup["notes"], progress)
    except BaseException as failed:
        error = failed
    problem = put_in_place(work, path, finished=not error)
    if problem:
        raise SimError(f"{explain(error)}\n{problem}" if error else problem)
    shutil.rmtree(work, ignore_errors=True)
    if error:
        raise error


def put_in_place(work, path, finished):
    """Put a build's files in the matchup, or of one that failed those that are whole. Nothing there is ever removed.
    Returns "", or what went wrong and which folder has the build."""
    folder = f"in the folder {work.name} in {path.name}."
    kept, decks = f"What this build got so far is {folder}", False
    try:
        # Half of decks.md looks like a whole one. A whole plan.json has all its decks.
        names = [name for name in FILES if finished or name != "decks.md" and is_json(work / name)]
        decks = finished or is_json(work / "plan.json")
        if decks:
            kept = f"The new decks are complete {folder} Move it into the matchup folder to use them."
        if decks or names:
            check_free(path)
        if decks:
            put_decks(work, path)
    except (HasDecks, FileExistsError):
        return f"{path.name} got other deck files during the build, and those stay.\n{kept}"
    except (SimError, OSError) as error:
        if not decks:
            return kept
        problem = f"The new decks couldn't be put in {path.name}. {explain(error)}\n{kept}"
        with contextlib.suppress(OSError):
            if any((path / "decks").iterdir()) and not os.path.lexists(path / "plan.json"):
                problem += f"\n{move_decks(path)}"  # a part of them is there
        return problem
    try:
        for name in names:
            replace_file(path / name, (work / name).read_bytes())
    except OSError as error:
        return (f"The new decks are in {path.name}, but not everything else could be saved. {explain(error)}\n"
                f"The whole build is {folder}") if decks else kept
    return ""


def is_json(file):
    """Whether a file was written to its end. An OSError doesn't tell, so then the build's folder must stay."""
    try:
        read_json(file)
    except (FileNotFoundError, ValueError):
        return False
    return True


def put_decks(work, path):
    """Put a build's decks in the matchup, and then its plan.json. FileExistsError if the matchup has decks."""
    decks = path / "decks"
    try:
        decks.mkdir()
    except FileExistsError:
        if is_link(decks) or any(decks.iterdir()):
            raise
    for deck in (work / "decks").iterdir():
        create_file(decks / deck.name, deck.read_bytes())
    add_file(path / "plan.json", (work / "plan.json").read_bytes())


# The decks

def read_plan(path):
    """plan.json, with every deck's keys filled in. SimError if it can't be read."""
    try:
        plan = read_json(path / "plan.json")
        decks = {side: [{"label": str(deck["label"]), "file": str(deck["file"]),
                         "likelihood": float(deck.get("likelihood") or 0),
                         **{key: str(deck.get(key) or "") for key in ("colors", "plan", "sideboard_notes")}}
                        for deck in plan[side]] for side in ("mine", "theirs")}
        return {"analysis": str(plan.get("analysis") or ""), **decks}
    except Exception:  # it isn't there, isn't JSON, or has another shape
        raise SimError("This matchup's plan.json is missing or damaged, so its decks can't be shown.")


def deck_path(path, file):
    """A deck file that plan.json names. SimError if it isn't in the decks folder."""
    decks = (path / "decks").resolve()
    if set(file) & set("/\\\0") or (decks / file).resolve().parent != decks:
        raise SimError(f"The deck file {file!r} isn't in this matchup's decks folder.")
    return decks / file


def read_cards(path, file):
    """The main deck in a .dck file: ("Creatures", [(count, name, mana cost), ...]), then Other spells and Lands.

    Types and costs come from pools.json. A card that isn't there is an other spell with no cost.
    """
    file = deck_path(path, file)
    try:
        text = file.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as error:
        raise SimError(explain(error))
    known = card_info(path)
    groups = {"Creatures": [], "Other spells": [], "Lands": []}
    section = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line.lower()
        elif line and section == "[main]":
            m = re.match(r"(?:(\d{1,4})\s+)?([^|]+)", line)  # Forge also writes "2 Pacifism|M21"
            if not m:
                continue
            count, name = int(m[1] or 1), m[2].strip()
            kind, cost, value = known.get(name.lower(), ("", "", 0))
            types = kind.partition("//")[0].partition("—")[0].split()  # the front face's, without its subtypes
            if "Land" in types or name.lower() in sealed_sim.BASICS:
                groups["Lands"].append(((-count, name), (count, name, cost)))
            else:
                group = "Creatures" if "Creature" in types else "Other spells"
                groups[group].append(((value, name), (count, name, cost)))
    return [(title, [card for _, card in sorted(cards)]) for title, cards in groups.items()]


def card_info(path):
    """{name in lower case: (type, mana cost, mana value)} for both pools, or {} if pools.json can't be read."""
    try:
        return {name.lower(): (str(entry["card"]["type"]), str(entry["card"]["cost"]), float(entry["card"]["mv"]))
                for pool in read_json(path / "pools.json").values() for name, entry in pool.items()}
    except Exception:  # missing or damaged: the decks still show by name
        return {}
