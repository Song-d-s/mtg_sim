"""Matchup folders: what the desktop app lists, reads and saves. Without PySide6, so plain Python can test it.

A matchup is a folder in the layout of the command line's --out, plus matchup.json: the two pool files and the notes.
Anything in a folder may be missing, damaged or edited by hand.
"""
import csv
import json
import ntpath
import re
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import sealed_sim
from sealed_sim import SimError

SETUP = {"my_pool": "", "opponent_pool": "", "notes": ""}  # matchup.json's keys; it may hold others
LOG_RE = re.compile(r"m(\d+)_o(\d+)_b\d+\.log")  # a batch log of sim, not of a test game or of goldfish


class Matchup(NamedTuple):
    path: Path
    status: str
    win_rate: float | None  # of the pair tested last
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
    """(win rate, pair) of the tested pair with the newest batch log, or None if the current decks have no result."""
    results = path / "results.csv"
    if not results.exists() or results.stat().st_mtime < (path / "plan.json").stat().st_mtime:
        return None
    plan = read_plan(path)
    mine, theirs = ([deck["label"] for deck in plan[side]] for side in ("mine", "theirs"))
    tested = {}  # by the pair's numbers in its log names
    with open(results, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            me, opp = row["my_deck"], row["opponent_deck"]
            if me in mine and opp in theirs and int(row["my_wins"]) + int(row["opp_wins"]) > 0:
                rate = float(row.get("blend_win_pct") or row["win_pct"])
                if not 0 <= rate <= 1:
                    raise ValueError("not a win rate")
                tested[mine.index(me) + 1, theirs.index(opp) + 1] = rate, f"{me} against {opp}"
    played = dict.fromkeys(tested, 0)
    for log in (path / "logs").glob("m*.log"):
        m = LOG_RE.fullmatch(log.name)
        pair = m and (int(m[1]), int(m[2]))
        if pair in played:
            played[pair] = max(played[pair], log.stat().st_mtime)
    return tested[max(played, key=played.get)] if tested else None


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
    file.write_text(json.dumps(saved | setup, indent=2), encoding="utf-8")


def count_cards(path):
    """How many cards a pool file lists. SimError if it can't be read."""
    name = Path(path).name
    try:
        return sum(entry["qty"] for entry in sealed_sim.load_pool(path))
    except OSError as error:
        raise SimError(explain(error))
    except UnicodeDecodeError:
        raise SimError(f"{name} isn't plain text (UTF-8).\nSave it again as a CSV or text file.")
    except (ValueError, csv.Error):
        raise SimError(f"{name} can't be read as a pool.\nCheck that every quantity is a whole number.")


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


def read_cards(path, file):
    """The main deck in a .dck file: ("Creatures", [(count, name, mana cost), ...]), then Other spells and Lands.

    Types and costs come from pools.json. A card that isn't there is an other spell with no cost.
    """
    decks = (path / "decks").resolve()
    if set(file) & set("/\\\0") or (decks / file).resolve().parent != decks:
        raise SimError(f"The deck file {file!r} isn't in this matchup's decks folder.")
    try:
        text = (decks / file).read_text(encoding="utf-8-sig", errors="replace")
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
