"""Matchup folders: what the desktop app lists, reads and saves. Without PySide6, so plain Python can test it.

A matchup is a folder in the layout of the command line's --out, plus matchup.json: the two pool files and the notes.
Anything in a folder may be missing, damaged or edited by hand.
"""
import contextlib
import csv
import functools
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
REUSED = ("card_cache.json", "pools.json", "claude_reply.json")  # worth keeping from a build that failed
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
    results = path / "results.csv"
    if not results.exists():
        return None
    saved = results.stat().st_mtime
    if saved < (path / "plan.json").stat().st_mtime:
        return None
    plan = read_plan(path)
    mine, theirs = ([deck["label"] if unchanged_since(saved, path, deck["file"]) else None for deck in plan[side]]
                    for side in ("mine", "theirs"))
    tested = {}  # by the pair's numbers in its log names
    with open(results, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            me, opp = row["my_deck"], row["opponent_deck"]
            if me in mine and opp in theirs and int(row["my_wins"]) + int(row["opp_wins"]) > 0:
                rate = float(row.get("blend_win_pct") or row["win_pct"])
                if not 0 <= rate <= 1:
                    raise ValueError("not a win rate")
                tested[mine.index(me) + 1, theirs.index(opp) + 1] = rate, f"{me} against {opp}"
    if len(tested) < 2:
        return next(iter(tested.values()), None)
    played = {}
    for log in (path / "logs").glob("m*.log"):
        m = LOG_RE.fullmatch(log.name)
        pair = m and (int(m[1]), int(m[2]))
        when = log.stat().st_mtime
        if pair in tested and when <= saved:  # a newer log is from a run that was stopped before its results
            played[pair] = max(played.get(pair, when), when)
    latest = [pair for pair, when in played.items() if when == max(played.values())]
    return tested[latest[0]] if len(latest) == 1 else (None, "")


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


def read_setup(path):
    """matchup.json's pool files and notes, "" where it has none."""
    try:
        saved = read_json(path / "matchup.json")
        return {key: str(saved.get(key) or "") for key in SETUP}
    except Exception:  # missing or damaged
        return dict(SETUP)


def save_setup(path, **setup):
    """Save the pool files and notes in matchup.json. Keys this version doesn't know stay."""
    file = path / "matchup.json"
    try:
        saved = dict(read_json(file))
    except Exception:  # missing or damaged
        saved = {}
    replace_file(file, json.dumps(saved | setup, indent=2).encode())


def count_cards(pool, path=None):
    """How many cards a pool file lists. SimError if it can't be read, or can't be a pool of the matchup in path."""
    if path:
        check_pool(pool, path)
    return sum(entry["qty"] for entry in sealed_sim.load_pool(pool))


def check_pool(pool, path):
    """SimError if a pool is a file that the app writes in this matchup, under any name: it would be lost."""
    for name in ("matchup.json", *REUSED, "decks.md", "plan.json"):
        with contextlib.suppress(OSError, ValueError):  # one of them isn't there
            if os.path.samefile(pool, path / name):
                raise SimError(f"{Path(pool).name} can't be a pool: it's the same file as {name} in {path.name}, which "
                               "the app writes.\nChoose another file, or a copy of it.")


# Writing files. Another program may work in the same folder, and any name in it may be a link.

def create_file(file, data):
    """Write a new file, or leave nothing. FileExistsError if its name is taken."""
    if os.path.lexists(file):  # on Windows, "x" would follow a link whose target isn't there
        raise FileExistsError(17, "File exists", str(file))
    new = open(file, "xb")
    try:
        with new:
            new.write(data)
    except BaseException:
        file.unlink(missing_ok=True)
        raise


def replace_file(file, data):
    """Give a name a new file. What was there, or what that links to, isn't written to."""
    new = file.with_name(f"{file.name}.{uuid.uuid4().hex}")
    create_file(new, data)
    try:
        os.replace(new, file)
    except BaseException:
        new.unlink(missing_ok=True)
        raise


# Building the decks

def check_free(path):
    """SimError if the matchup has decks, or may have. Only a decks folder that is empty or not there has none."""
    decks = path / "decks"
    taken = SimError(f"{path.name} already has deck files, so nothing was built. Make a new matchup for new decks.")
    try:
        with contextlib.suppress(FileNotFoundError):
            (path / "plan.json").lstat()
            raise taken
        if is_link(decks):
            raise SimError(f"The decks folder in {path.name} is a link, so nothing was built. Remove the link.")
        with contextlib.suppress(FileNotFoundError):
            if any(decks.iterdir()):
                raise taken
    except OSError as error:
        raise SimError(explain(error))


def is_link(folder):
    return folder.is_symlink() or folder.is_junction()


def build(engine, path, setup, model, progress):
    """Have the engine's build_decks build into a temporary folder in the matchup, then put the result in place.

    The request to Claude takes minutes. Whatever turns up in the matchup until it ends stays as it is: then the
    temporary folder is kept, and the SimError names it."""
    check_free(path)
    for key in ("my_pool", "opponent_pool"):
        check_pool(setup[key], path)
    path.mkdir(parents=True, exist_ok=True)  # it may have been removed since its page opened
    work = Path(tempfile.mkdtemp(prefix="build-", dir=path))
    try:
        if (path / "card_cache.json").exists():
            shutil.copyfile(path / "card_cache.json", work / "card_cache.json")
        engine(setup["my_pool"], setup["opponent_pool"], work, model, setup["notes"], progress)
    except BaseException as error:
        try:
            check_free(path)
            put_in_place(work, path, decks=(work / "plan.json").exists())  # then only decks.md went wrong
        except (SimError, OSError):
            raise SimError(f"{explain(error)}\nWhat this build got so far is in the folder {work.name} in {path.name}.")
        shutil.rmtree(work, ignore_errors=True)
        raise
    kept = f"The new decks are complete in the folder {work.name} in it."
    try:
        put_in_place(work, path, decks=True)
    except FileExistsError:
        raise SimError(f"{path.name} got other deck files during the build, and those stay.\n{kept}")
    except OSError as error:
        raise SimError(f"The new decks couldn't be put in {path.name}. {explain(error)}\n{kept}")
    shutil.rmtree(work, ignore_errors=True)


def put_in_place(work, path, decks):
    """Put a build's files in the matchup: the ones worth keeping, or with decks all of them, plan.json last.
    If anything fails, the matchup gets back what it had. FileExistsError if it has decks."""
    undo = []

    def put(write, file, source):
        write(file, source.read_bytes())
        undo.append(functools.partial(remove_unchanged, file, file.stat()))
    try:
        if decks:
            try:
                (path / "decks").mkdir()
                undo.append((path / "decks").rmdir)
            except FileExistsError:
                if is_link(path / "decks") or any((path / "decks").iterdir()):
                    raise
            for deck in (work / "decks").iterdir():
                put(create_file, path / "decks" / deck.name, deck)
        for name in (*REUSED, "decks.md") if decks else REUSED:
            if (work / name).exists():
                with contextlib.suppress(FileNotFoundError):
                    os.rename(path / name, work / f"old-{name}")  # itself, also if it's a link
                    undo.append(functools.partial(put_back, work / f"old-{name}", path / name))
                put(replace_file, path / name, work / name)
        if decks:
            put(create_file, path / "plan.json", work / "plan.json")
    except BaseException:
        for step in reversed(undo):
            with contextlib.suppress(OSError):
                step()
        raise


def put_back(old, file):
    if not os.path.lexists(file):
        os.rename(old, file)


def remove_unchanged(file, made):
    """Remove a file this build made, unless another program has written to it since."""
    now = file.stat()
    if (now.st_ino, now.st_mtime_ns, now.st_size) == (made.st_ino, made.st_mtime_ns, made.st_size):
        file.unlink()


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
