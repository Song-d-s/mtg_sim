#!/usr/bin/env python3
"""
sealed_sim.py - Predict sealed decks with Claude, then test them in Forge.

  build   Read both pools, fetch card text from Scryfall, ask Claude for 2-3
          decks per pool, check them against the pools, write Forge .dck files.
          With --manual it skips the API: it writes prompt.md for you to paste
          into a Claude chat, and you load the reply with the import command.
  import  Load a JSON reply pasted from a Claude chat (after build --manual).
  sim     Play every (my deck x their deck) matchup in Forge's headless
          simulator and print a win-rate table.
  all     build, then sim.
  goldfish
          Play each of my decks against 40 Plains that do nothing, and report
          how many turns each takes to win, on the play and on the draw.

Only the Python standard library is used. Needs Python 3.15+, and Java for Forge.
"""
import argparse
import csv
import hashlib
import http.client
import json
import math
import os
import re
import signal
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import weakref
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

BASICS = {"plains", "island", "swamp", "mountain", "forest", "wastes"}
SCRYFALL_COLLECTION = "https://api.scryfall.com/cards/collection"
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-opus-5-5"
USER_AGENT = "sealed-sim/1.0 (personal sealed deckbuilding script)"

# Forge prints these lines in sim mode (forge-gui-desktop/.../SimulateMatch.java).
# Players are named "Ai(1)-<deck name>" and "Ai(2)-<deck name>" in the order given.
RESULT_RE = re.compile(r"Game Result: Game (\d+) ended in (\d+) ms\. Ai\((\d+)\)-.*? has won!")
DRAW_RE = re.compile(r"Game Result: Game (\d+) ended in a Draw")
# Forge's full output (no -q) names each game's first player only here, and its length in rounds.
FIRST_RE = re.compile(r"Turn: Turn 1 \(Ai\((\d+)\)-")
ROUNDS_RE = re.compile(r"Game Outcome: Turn (\d+)")
# The only lines of Forge's output a batch log keeps.
KEEP_RE = re.compile(r"Turn: Turn 1 \(|Game Outcome:|Match Result:|Game Result:|" + DRAW_RE.pattern)
# Per-pair totals from run_sim. on_play/on_draw count only decided games whose first player was logged.
# run_sim also adds "tally": a Counter of (side, won, rounds) per game with a result; side is None when no
# first player was logged, and a draw counts as not won.
EMPTY_STATS = dict.fromkeys(("me", "opp", "draws", "missing", "on_play_wins", "on_play_games",
                             "on_draw_wins", "on_draw_games"), 0)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


class SimError(Exception):
    """A user-readable error. main() turns it into an exit; other callers can show it.
    problems lists what is wrong with the decks, when that is the error."""

    def __init__(self, message, problems=()):
        super().__init__(message)
        self.problems = list(problems)


# --------------------------------------------------------------------------- pools

def load_pool(path):
    """Read a pool file. Accepts a CSV export with Quantity/Name/Set code/
    Collector number/Scryfall ID columns, or a plain list like '2 Horta'.
    A file that can't be read as one is a SimError that names it."""
    name = Path(path).name or path
    try:
        entries = parse_pool(path)
    except OSError as err:
        raise SimError(f"Can't open {name}: {err.strerror or type(err).__name__}.")
    except UnicodeDecodeError:
        raise SimError(f"{name} isn't plain text (UTF-8).\nSave it again as a CSV or text file.")
    except csv.Error as err:
        raise SimError(f"{name} can't be read as a pool.\nIts CSV is broken: {err}.")
    except ValueError:
        raise SimError(f"{name} can't be read as a pool.\nCheck that every quantity is a whole number.")
    if not entries:
        raise SimError(f"No cards found in {path}")
    return entries


def parse_pool(path):
    text = Path(path).read_text(encoding="utf-8-sig")
    lines = [l for l in text.splitlines() if l.strip()]
    entries = []
    if lines and "," in lines[0] and "name" in lines[0].lower():
        reader = csv.DictReader(lines)
        for row in reader:
            if None in row:
                raise SimError(f"{Path(path).name} can't be read as a pool.\nThis line has more columns than the first "
                               f"line: {lines[reader.line_num - 1][:80]}")
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            name = row.get("name")
            if not name:
                continue
            entries.append({
                "qty": int(row.get("quantity") or row.get("count") or row.get("qty") or 1),
                "name": name,
                "set": row.get("set code") or row.get("set") or "",
                "number": row.get("collector number") or "",
                "id": row.get("scryfall id") or "",
            })
    else:
        for line in lines:
            line = line.strip()
            if line.startswith(("#", "//")) or line.lower() in ("deck", "sideboard"):
                continue
            m = re.match(r"^(\d+)\s*x?\s+(.+?)(?:\s+\((\w+)\)(?:\s+(\S+))?)?$", line)
            if m:
                entries.append({"qty": int(m.group(1)), "name": m.group(2).strip(),
                                "set": m.group(3) or "", "number": m.group(4) or "", "id": ""})
            else:
                entries.append({"qty": 1, "name": line, "set": "", "number": "", "id": ""})
    return entries


def http_json(url, payload=None, headers=None, timeout=60):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {},
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def net_error(err):
    """(reason, billed) for a network error that isn't an HTTP error. Never the request itself.
    billed says how a call that was probably billed failed: "timed out", "was cut off" or ""."""
    if isinstance(err, http.client.IncompleteRead):
        return "reply cut off", "was cut off"  # never err.partial: it's part of the reply
    cause = err.reason if isinstance(err, urllib.error.URLError) else err
    return str(cause), "timed out" if isinstance(cause, TimeoutError) else ""


def error_detail(err, limit):
    """": <start of the HTTP error's body>", or "" when the body is empty or reading it fails too."""
    try:
        detail = err.read().decode(errors="replace")[:limit]
    except (OSError, http.client.IncompleteRead):
        return ""
    return f": {detail}" if detail else ""


def slim_card(card):
    faces = card.get("card_faces") or [card]
    text = " // ".join(f.get("oracle_text", "") for f in faces).replace("\n", " / ")
    cost = card.get("mana_cost") or " // ".join(f.get("mana_cost", "") for f in faces if f.get("mana_cost"))
    pts = [f"{f['power']}/{f['toughness']}" for f in faces if "power" in f]
    name = card["name"]
    if card.get("layout") in ("transform", "modal_dfc", "flip", "adventure"):
        name = faces[0]["name"]  # Forge looks these up by front face
    return {
        "name": name,
        "cost": cost,
        "mv": card.get("cmc", 0),
        "type": card.get("type_line", ""),
        "pt": " // ".join(pts),
        "rarity": card.get("rarity", ""),
        "colors": "".join(card.get("color_identity", [])) or "C",
        "text": text,
    }


def fetch_card_data(entries, cache_path):
    """Look up every non-basic card on Scryfall (75 per request) and cache it."""
    cache = {"by_id": {}, "by_name": {}}
    if cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))

    def known(e):
        return (e["id"] and e["id"] in cache["by_id"]) or e["name"].lower() in cache["by_name"]

    todo, seen = [], set()
    for e in entries:
        k = e["id"] or e["name"].lower()
        if e["name"].lower() in BASICS or known(e) or k in seen:
            continue
        seen.add(k)
        todo.append(e)

    for i in range(0, len(todo), 75):
        batch = todo[i:i + 75]
        ids = []
        for e in batch:
            if e["id"]:
                ids.append({"id": e["id"]})
            elif e["set"] and e["number"]:
                ids.append({"set": e["set"].lower(), "collector_number": e["number"]})
            else:
                ids.append({"name": e["name"]})
        print(f"  Scryfall: looking up {len(ids)} cards...")
        for attempt in range(2):
            try:
                resp = http_json(SCRYFALL_COLLECTION, {"identifiers": ids},
                                 {"User-Agent": USER_AGENT, "Accept": "application/json",
                                  "Content-Type": "application/json"})
                break
            except urllib.error.HTTPError as err:
                raise SimError(f"Scryfall error {err.code}{error_detail(err, 300)}")
            except (OSError, http.client.IncompleteRead) as err:  # dropped, DNS, timeout or cut-off reply
                reason, _ = net_error(err)
                if attempt:
                    raise SimError(f"Couldn't reach Scryfall ({reason}); check your connection and try again.")
                print(f"  Network error ({reason}), retrying in 5s...")
                time.sleep(5)
        for card in resp.get("data", []):
            s = slim_card(card)
            cache["by_id"][card["id"]] = s
            cache["by_name"][s["name"].lower()] = s
            cache["by_name"][card["name"].lower()] = s
        for nf in resp.get("not_found", []):
            print(f"  WARNING: Scryfall could not find {nf}")
        time.sleep(0.15)  # Scryfall asks for ~10 requests/second at most

    cache_path.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    return cache


def build_pool(entries, cache):
    """Combine duplicate rows into {name: {"qty": n, "card": info}}; basics are skipped."""
    pool = {}
    for e in entries:
        if e["name"].lower() in BASICS:
            continue
        info = (e["id"] and cache["by_id"].get(e["id"])) or cache["by_name"].get(e["name"].lower())
        if info is None:
            info = {"name": e["name"], "cost": "?", "mv": 0, "type": "?", "pt": "", "rarity": "",
                    "colors": "?", "text": "(card text not found)"}
        name = info["name"]
        pool.setdefault(name, {"qty": 0, "card": info})
        pool[name]["qty"] += e["qty"]
    return pool


def pool_to_text(pool, title):
    rows = sorted(pool.values(), key=lambda p: (p["card"]["colors"], p["card"]["mv"], p["card"]["name"]))
    total = sum(p["qty"] for p in rows)
    out = [f"=== {title}: {total} cards, plus unlimited basic lands ==="]
    for p in rows:
        c = p["card"]
        bits = [f"{p['qty']}x {c['name']}", c["cost"] or "no cost", c["type"]]
        if c["pt"]:
            bits.append(c["pt"])
        bits += [c["rarity"], c["text"]]
        out.append(" | ".join(b for b in bits if b))
    return "\n".join(out)


# --------------------------------------------------------------------------- Claude

SYSTEM_PROMPT = """You are an expert Magic: The Gathering Limited player helping with a sealed league.
Each player registers a deck of at least 40 cards from their own pool plus any number of basic lands.

Build like a strong sealed player:
- Usually two colors, with a light splash only for a bomb or premium removal backed by fixing.
- About 16-17 lands, or 16 when the deck has landcyclers or very few expensive cards. Count lands
  you play as part of the 40, and list basic lands explicitly in the deck.
- About 14-17 creatures, a curve with enough 2- and 3-drops, few cards costing 6+.
- Priorities: bombs, then efficient removal, then evasion and solid creatures, then synergy.
- Split basics by the colored mana symbols the deck needs; double-pip costs need more sources.

For the opponent, predict the decks a competent player would most likely register from their pool,
not decks built to beat this player. Give each opponent deck a likelihood; together they should sum to
about 1. For the user's own pool, give the 2-3 strongest distinct builds (likelihood 0).

Use only cards from the right pool and never more copies than the pool has. Use exact card names.
Write your analysis first, then submit the decks with the submit_decks tool."""

DECK_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "Short label, e.g. 'RG Landfall'"},
        "colors": {"type": "string", "description": "e.g. 'RG' or 'BR splash G'"},
        "likelihood": {"type": "number",
                       "description": "Opponent decks: probability (0-1) they register it. Own decks: 0."},
        "plan": {"type": "string", "description": "2-4 sentences: how it wins, key cards, weaknesses."},
        "main": {
            "type": "array",
            "description": "Every card in the 40+, including basic lands.",
            "items": {
                "type": "object",
                "properties": {"count": {"type": "integer"}, "name": {"type": "string"}},
                "required": ["count", "name"],
                "additionalProperties": False,
            },
        },
        "sideboard_notes": {"type": "string", "description": "Optional swaps worth considering."},
    },
    "required": ["name", "colors", "likelihood", "plan", "main"],
    "additionalProperties": False,
}

SUBMIT_TOOL = {
    "name": "submit_decks",
    "description": "Submit the user's recommended builds and the opponent's predicted builds.",
    "strict": True,  # input must match input_schema; kept out of it, so --manual's prompt.md never shows it
    "input_schema": {
        "type": "object",
        "properties": {
            "analysis": {"type": "string",
                         "description": "Brief analysis of both pools: deepest colors, bombs, removal."},
            "my_decks": {"type": "array", "items": DECK_SCHEMA},
            "opponent_decks": {"type": "array", "items": DECK_SCHEMA},
        },
        "required": ["analysis", "my_decks", "opponent_decks"],
        "additionalProperties": False,
    },
}


def build_user_prompt(my_pool, opp_pool, notes):
    parts = [pool_to_text(my_pool, "MY POOL"), "", pool_to_text(opp_pool, "OPPONENT'S POOL"), ""]
    if notes:
        parts += ["Extra notes from the user:", notes, ""]
    parts.append("Build 2-3 decks for MY POOL and predict the opponent's 2-3 most likely decks.")
    return "\n".join(parts)


SUBMIT_TOOLS = [SUBMIT_TOOL]
SUBMIT_CHOICE = {"type": "auto"}  # the default model rejects a forced tool_choice ("tool" or "any")


def call_claude(messages, model, api_key, max_tokens=16000, system=SYSTEM_PROMPT, tools=SUBMIT_TOOLS,
                tool_choice=SUBMIT_CHOICE):
    """The defaults build decks: the strict submit_decks tool with tool_choice auto, so a reply may
    still lack the call (find_tool_use raises SimError then). system is a string or a list of content
    blocks; tools=None or tool_choice=None leaves that key out of the request. To turn tools off, pass
    both as None."""
    # http.client shows a header value it refuses in its error, so a bad key must never reach it.
    if not (api_key.isascii() and api_key.isprintable()):
        raise SimError("ANTHROPIC_API_KEY contains a line break or another character that can't be in a key. "
                       "Copy the key again and set it without extra characters.")
    body = {"model": model, "max_tokens": max_tokens, "system": system}
    if tools is not None:
        body["tools"] = tools
    if tool_choice is not None:
        body["tool_choice"] = tool_choice
    body["messages"] = messages  # last, so the deck-building body keeps its key order byte for byte
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01",
               "content-type": "application/json"}
    billed = ""  # how the one retried, probably billed call failed
    for attempt in range(5):
        try:
            return http_json(ANTHROPIC_URL, body, headers, timeout=600)
        except urllib.error.HTTPError as err:
            detail = error_detail(err, 500)
            if err.code in (429, 500, 502, 503, 529) and attempt < 4:
                wait = 10 * (attempt + 1)
                print(f"  API busy ({err.code}), retrying in {wait}s...")
                time.sleep(wait)
                continue
            raise SimError(f"Claude API error {err.code}{detail}")
        except (OSError, http.client.IncompleteRead) as err:  # dropped, DNS, timeout or cut-off reply
            reason, failed = net_error(err)
            if failed:
                # Retry a timeout or cut-off reply only once, together: those calls are probably billed.
                if billed:
                    raise SimError(f"Claude API request {failed} twice; try again later." if billed == failed
                                   else f"Claude API request {billed}, then {failed}; try again later.")
                billed = failed
            if attempt == 4:
                raise SimError(f"Couldn't reach the Claude API ({reason}); check your connection and try again.")
            wait = 10 * (attempt + 1)
            print(f"  Network error ({reason}), retrying in {wait}s...")
            time.sleep(wait)
    raise SimError("Claude API kept failing; try again later.")


CHAT_ROLE = """You are an expert Magic: The Gathering Limited player helping with a sealed league.
Answer questions about the two card pools below, the decks built from them, and how to play those
decks against each other. You can't change the decks; if asked for changes, describe them in words."""


def chat_system_prompt(my_pool, opp_pool, plan):
    """The chat's system prompt from both pools and plan.json. Only card lists and deck text go in,
    no file names. A deck's own cards go in if the caller adds them to it: "cards": [(count, name), ...].
    Any word with an "@" (emails, @handles) becomes "[removed]"; a plain username
    without "@" can't be told apart from deck text, so callers must keep those out of plan.json
    and the pool's card names."""
    parts = [CHAT_ROLE, "", pool_to_text(my_pool, "MY POOL"), "", pool_to_text(opp_pool, "OPPONENT'S POOL"),
             "", "=== ANALYSIS ===", plan.get("analysis", "")]
    for side, title in (("mine", "MY DECKS"), ("theirs", "OPPONENT'S LIKELY DECKS")):
        parts += ["", f"=== {title} ==="]
        for d in plan[side]:
            odds = f" - likelihood {d['likelihood']:.0%}" if side == "theirs" else ""
            parts += ["", f"## {d['label']} ({d.get('colors', '')}){odds}", d.get("plan", "")]
            if d.get("cards"):
                parts += ["Main deck:", *(f"{count} {name}" for count, name in d["cards"])]
            if d.get("sideboard_notes"):
                parts.append(f"Sideboard notes: {d['sideboard_notes']}")
    # Anchored at word starts: unanchored, a long word without "@" takes quadratic time.
    return re.sub(r"(?<!\S)\S*@\S*", "[removed]", "\n".join(parts))


def chat_turn(history, system_text, model, api_key):
    """Send one chat turn with the same retries as deck building. Returns (reply text, usage)."""
    system = [{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}]
    resp = call_claude(history, model, api_key, max_tokens=4096, system=system, tools=None, tool_choice=None)
    text = "".join(b["text"] for b in resp.get("content", []) if b.get("type") == "text")
    return text, resp.get("usage", {})


def find_tool_use(response):
    for block in response.get("content", []):
        if block.get("type") == "tool_use" and block.get("name") == "submit_decks":
            return block
    raise SimError("Claude's reply did not contain decks:\n" + json.dumps(response)[:1000])


# --------------------------------------------------------------------------- validation

def validate_deck(deck, pool):
    lookup = {n.lower(): n for n in pool}
    errors, total, used = [], 0, {}
    for item in deck.get("main", []):
        name, count = str(item.get("name", "")).strip(), int(item.get("count", 0))
        total += count
        if name.lower() in BASICS:
            continue
        real = lookup.get(name.lower())
        if real is None:
            errors.append(f'"{name}" is not in this pool')
            continue
        item["name"] = real  # normalise capitalisation
        used[real] = used.get(real, 0) + count
    for real, count in used.items():
        if count > pool[real]["qty"]:
            errors.append(f'{count}x "{real}" but the pool only has {pool[real]["qty"]}')
    if total < 40:
        errors.append(f"only {total} cards (needs at least 40)")
    return errors


def validate_all(result, my_pool, opp_pool):
    problems = []
    for side, pool, key in (("My", my_pool, "my_decks"), ("Opponent", opp_pool, "opponent_decks")):
        if not result.get(key):
            problems.append(f"{side} decks: none submitted")
        for deck in result.get(key, []):
            for err in validate_deck(deck, pool):
                problems.append(f"{side} deck '{deck.get('name')}': {err}")
    return problems


# --------------------------------------------------------------------------- deck files

def slug(text):
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")[:40] or "deck"


def write_decks(result, out_dir):
    deck_dir = out_dir / "decks"
    deck_dir.mkdir(parents=True, exist_ok=True)
    plan = {"analysis": result.get("analysis", ""), "mine": [], "theirs": []}
    summary = ["# Deck plan", "", result.get("analysis", ""), ""]
    for side, key, prefix in (("mine", "my_decks", "Me"), ("theirs", "opponent_decks", "Opp")):
        decks = result[key]
        if side == "theirs":
            total = sum(max(float(d.get("likelihood") or 0), 0) for d in decks)
            for d in decks:
                d["likelihood"] = (max(float(d.get("likelihood") or 0), 0) / total) if total else 1 / len(decks)
        for i, d in enumerate(decks, 1):
            label = f"{prefix}{i} {d['name']}"
            fname = f"{prefix.lower()}{i}_{slug(d['name'])}.dck"
            lines = ["[metadata]", f"Name={slug(label)}", "[Main]"]
            lines += [f"{int(it['count'])} {it['name']}" for it in d["main"]]
            lines += ["[Sideboard]", ""]
            (deck_dir / fname).write_text("\n".join(lines), encoding="utf-8")
            plan[side].append({"label": label, "file": fname, "likelihood": d.get("likelihood", 0),
                               "colors": d.get("colors", ""), "plan": d.get("plan", ""),
                               "sideboard_notes": d.get("sideboard_notes", "")})
            summary += [f"## {label} ({d.get('colors', '')})"
                        + (f" - likelihood {d['likelihood']:.0%}" if side == "theirs" else ""), "",
                        d.get("plan", ""), ""]
            summary += [f"    {int(it['count'])} {it['name']}" for it in d["main"]]
            if d.get("sideboard_notes"):
                summary += ["", f"Sideboard: {d['sideboard_notes']}"]
            summary.append("")
    (out_dir / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    (out_dir / "decks.md").write_text("\n".join(summary), encoding="utf-8")
    return plan


# --------------------------------------------------------------------------- commands

def no_progress(step, counts):
    """build_decks' progress when nobody follows it."""


def prepare_pools(mine, opp, out_dir, progress=no_progress):
    out_dir.mkdir(parents=True, exist_ok=True)
    mine, theirs = load_pool(mine), load_pool(opp)
    progress("pools", tuple(sum(e["qty"] for e in entries) for entries in (mine, theirs)))
    print("Fetching card text from Scryfall...")
    cache = fetch_card_data(mine + theirs, out_dir / "card_cache.json")
    my_pool, opp_pool = build_pool(mine, cache), build_pool(theirs, cache)
    (out_dir / "pools.json").write_text(json.dumps({"mine": my_pool, "theirs": opp_pool}, indent=1),
                                        encoding="utf-8")
    progress("cards", None)
    return my_pool, opp_pool


def finish_decks(result, my_pool, opp_pool, out_dir):
    problems = validate_all(result, my_pool, opp_pool)
    if problems:
        print("Deck problems:\n  " + "\n  ".join(problems))
        return False
    plan = write_decks(result, out_dir)
    print(f"\nWrote {len(plan['mine'])} of your decks and {len(plan['theirs'])} opponent decks to "
          f"{out_dir / 'decks'}")
    print(f"Read {out_dir / 'decks.md'} to review them before simulating.")
    return True


def build_decks(mine, opp, out_dir, model=DEFAULT_MODEL, notes="", progress=no_progress):
    """Have Claude build the decks for two pool files and write them to out_dir. For build and the desktop app.

    progress(step, counts) is called at each step: "pools" once both are read (counts is then how many cards each
    file lists, else None), "cards" once the card text is there, "building" before each request to Claude, and
    "checked" once every deck fits its pool. Decks that still don't after two fixes raise a SimError with problems.
    """
    out_dir = Path(out_dir)
    my_pool, opp_pool = prepare_pools(mine, opp, out_dir, progress)
    prompt = build_user_prompt(my_pool, opp_pool, notes)
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise SimError("Set the ANTHROPIC_API_KEY environment variable, or use --manual.")
    messages = [{"role": "user", "content": prompt}]
    print(f"Asking {model} to build the decks (this can take a minute or two)...")
    for round_no in range(3):
        progress("building", None)
        resp = call_claude(messages, model, api_key)
        block = find_tool_use(resp)
        usage = resp.get("usage", {})
        print(f"  tokens used: {usage.get('input_tokens', '?')} in, {usage.get('output_tokens', '?')} out")
        result = block["input"]
        (out_dir / "claude_reply.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        problems = validate_all(result, my_pool, opp_pool)
        if not problems:
            break
        if round_no == 2:
            raise SimError("Claude's decks still had problems after two fixes:\n  " + "\n  ".join(problems), problems)
        print("  Fixing deck problems:\n    " + "\n    ".join(problems))
        messages += [
            {"role": "assistant", "content": resp["content"]},
            {"role": "user", "content": [{
                "type": "tool_result", "tool_use_id": block["id"], "is_error": True,
                "content": "These decks break the pool rules:\n- " + "\n- ".join(problems)
                           + "\nFix them and call submit_decks again with all decks.",
            }]},
        ]
    progress("checked", None)
    print("\nAnalysis:\n" + result.get("analysis", ""))
    finish_decks(result, my_pool, opp_pool, out_dir)


def cmd_build(args):
    if not args.manual:
        build_decks(args.mine, args.opp, args.out, args.model, args.notes)
        return
    out_dir = Path(args.out)
    prompt = build_user_prompt(*prepare_pools(args.mine, args.opp, out_dir), args.notes)
    schema = json.dumps(SUBMIT_TOOL["input_schema"], indent=1)
    system = SYSTEM_PROMPT.replace("submit the decks with the submit_decks tool",
                                   "give the decks as JSON")
    text = (system + "\n\n" + prompt + "\n\nReply with ONLY a JSON object matching this "
            "schema, in one code block:\n```json\n" + schema + "\n```\n")
    (out_dir / "prompt.md").write_text(text, encoding="utf-8")
    print(f"\nWrote {out_dir / 'prompt.md'}. Paste it into a Claude chat, save the JSON reply as "
          f"a file, then run:\n  python sealed_sim.py import --out {out_dir} --reply reply.json")


def cmd_import(args):
    out_dir = Path(args.out)
    if not (out_dir / "pools.json").exists():
        raise SimError(f"No pools.json in {args.out}; run build --manual first.")
    pools = json.loads((out_dir / "pools.json").read_text(encoding="utf-8"))
    raw = Path(args.reply).read_text(encoding="utf-8")
    m = re.search(r"\{.*\}", raw, re.S)  # tolerate ```json fences and surrounding text
    if not m:
        raise SimError("No JSON object found in the reply file.")
    result = json.loads(m.group(0))
    if not finish_decks(result, pools["mine"], pools["theirs"], out_dir):
        raise SimError("Ask Claude to fix the problems above, then import again.")


def wilson(wins, n, z=1.96):
    if n == 0:
        return 0.0, 0.0
    p = wins / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def blend(play_wins, play_games, draw_wins, draw_games):
    """The 50/50 play/draw win rate and its 95% range, or None if either side has no decided games."""
    if not play_games or not draw_games:
        return None
    p1, p2 = play_wins / play_games, draw_wins / draw_games
    (l1, u1), (l2, u2) = wilson(play_wins, play_games), wilson(draw_wins, draw_games)
    mid = (p1 + p2) / 2
    # MOVER (Zou & Donner): the average's range from each side's Wilson range, so a thin side widens it.
    return mid, max(0.0, mid - math.hypot(p1 - l1, p2 - l2) / 2), min(1.0, mid + math.hypot(u1 - p1, u2 - p2) / 2)


def forge_command(forge_path, java_mem):
    p = Path(forge_path).expanduser().resolve()
    if not p.exists():
        raise SimError(f"Forge not found at {p}")
    if p.suffix.lower() == ".jar":
        return ["java", f"-Xmx{java_mem}", "-jar", str(p)], p.parent
    return [str(p)], p.parent


def parse_log(text):
    wins = {1: 0, 2: 0}
    for m in RESULT_RE.finditer(text):
        seat = int(m.group(3))
        if seat in wins:
            wins[seat] += 1
    return wins, len(DRAW_RE.findall(text))


def parse_games(text):
    """Each game in order as {"first", "rounds", "winner"}: seats and a round count, None where not logged.

    winner is None for a draw. Seats, not deck names: a mirror's players share one name.
    """
    games, first, rounds = [], None, None
    for line in text.splitlines():
        if m := FIRST_RE.search(line):
            first = int(m[1])
        elif m := ROUNDS_RE.search(line):
            rounds = int(m[1])
        elif (m := RESULT_RE.search(line)) or DRAW_RE.search(line):
            games.append({"first": first, "rounds": rounds, "winner": int(m[3]) if m else None})
            first = rounds = None
    return games


def batch_fingerprint(cmd, deck_dir, job):
    """First line of a batch log: changes when the Forge command or either deck file changes.

    None if a deck can't be read: Forge still runs and reports it, but the log is never reused.
    """
    h = hashlib.sha256(json.dumps(cmd).encode("utf-8"))
    try:
        for name in (job["first"], job["second"]):
            h.update(hashlib.sha256((deck_dir / name).read_bytes()).digest())
    except OSError:
        return None
    return "fingerprint: " + h.hexdigest()


def has_every_game(text, games):
    """True if the log has exactly one result (win or draw) for each game 1..games."""
    # Forge numbers the games of each launch from 1.
    numbers = [int(m.group(1)) for regex in (RESULT_RE, DRAW_RE) for m in regex.finditer(text)]
    return sorted(numbers) == list(range(1, games + 1))


def batch_command(job, base_cmd, deck_dir, args):
    cmd = base_cmd + ["sim", "-D", str(deck_dir.resolve()), "-d", job["first"], job["second"],
                      "-n", str(job["games"]), "-f", args.format]
    if args.game_timeout:
        cmd += ["-c", str(args.game_timeout)]
    return cmd


def finished_log(job, fingerprint):
    """The text of the batch's log if a run can reuse it, else None."""
    if fingerprint and job["log"].exists():
        text = job["log"].read_text(encoding="utf-8", errors="replace")
        # Reuse only a log from this exact batch that has a result for every game.
        if text.partition("\n")[0] == fingerprint and has_every_game(text, job["games"]):
            wins, draws = parse_log(text)
            # parse_log scores only seats 1 and 2; any other winner means a game is missing.
            if sum(wins.values()) + draws == job["games"]:
                return text
    return None


# Held while a Forge process starts and while a stopping run ends them, so none is missed.
_LAUNCH_LOCK = threading.Lock()
# How often a wait wakes to check whether the run is stopping (short waits also let Ctrl+C in on Windows).
_POLL_SECS = 0.5
# After ending Forge, how long to wait for the rest of its output (Java a failed tree kill left running can
# hold the pipes); also the most taskkill may take.
_DRAIN_SECS = 10
_WINDOWS = os.name == "nt"
# Launches kill_tree has claimed, so only one thread ends each. Weak, so an ended launch can still be freed.
_KILL_CLAIMED = weakref.WeakSet()
_KILL_CLAIM_LOCK = threading.Lock()


def kill_tree(proc):
    """End a Forge launch and every process it started, then the launch itself. Never raises.

    `java` can be a launcher that starts the real Java, and forge.cmd/forge.sh start Java too: killing
    only proc would leave that Java running, holding Forge's output pipes. Only the first call for a launch
    acts; a later one (the run and a batch's worker both stopping it) returns at once. A launch the OS
    won't end is named on stderr.
    """
    with _KILL_CLAIM_LOCK:
        if proc in _KILL_CLAIMED:
            return
        _KILL_CLAIMED.add(proc)
    if _WINDOWS:
        # An absolute path, so no taskkill.exe in the current folder or on PATH runs in its place.
        taskkill = os.environ.get("SystemRoot", r"C:\Windows") + r"\System32\taskkill.exe"
        try:
            subprocess.run([taskkill, "/F", "/T", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=_DRAIN_SECS)
        except (OSError, subprocess.TimeoutExpired):
            pass  # taskkill missing or stuck: proc.kill() below still tries the launch itself
    else:  # even if proc exited: the group outlives its leader while any member (a wrapper's Java) is alive
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # Forge runs in its own session, so its group is its tree
        except ProcessLookupError:
            pass  # already gone
        except PermissionError:
            pass  # denied: proc.kill() below still tries the launch itself
    try:
        proc.kill()
    except OSError:  # denied, or it was already dying (taskkill doesn't wait for the end)
        try:
            proc.wait(timeout=_POLL_SECS)
        except subprocess.TimeoutExpired:
            try:
                print(f"Couldn't stop Forge (process {proc.pid}); end it yourself.", file=sys.stderr)
            except OSError:
                pass  # best effort: stderr may be a closed pipe


def run_batch(job, base_cmd, cwd, deck_dir, args, stopped, live, halt):
    """Run one batch in Forge, or reuse its log. None if the run stopped before or during the batch.

    Returns (job, wins by seat, draws, seconds, reused log, parse_games list). stopped() turns True when
    the run is ending; each Forge process started is added to live. If Forge can't be stopped after its
    time limit, halt() stops the whole run and SimError is raised.
    """
    log_path = job["log"]
    cmd = batch_command(job, base_cmd, deck_dir, args)
    fingerprint = batch_fingerprint(cmd, deck_dir, job)
    text = None if args.fresh else finished_log(job, fingerprint)
    if text is not None:
        return job, *parse_log(text), 0.0, True, parse_games(text)
    start = time.time()
    with _LAUNCH_LOCK:
        if stopped():
            return None
        # Its own session on Mac/Linux, so kill_tree can end its whole process group (Windows ignores it).
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", start_new_session=True)
        live.append(proc)
    # Monotonic, so a wall-clock change can't shorten or stretch the batch's time limit.
    deadline = time.monotonic() + job["games"] * (args.game_timeout or 300) + 600
    killed = False
    while True:
        try:
            stdout, stderr = proc.communicate(timeout=_POLL_SECS)  # retrying after a timeout loses no output
            break
        except subprocess.TimeoutExpired:
            if stopped() or time.monotonic() > deadline:
                killed = True
                break
    if killed:
        kill_tree(proc)
        try:
            # Bounded, as is its wait for Forge to exit: the OS may refuse to end it.
            stdout, stderr = proc.communicate(timeout=_DRAIN_SECS)
        except subprocess.TimeoutExpired as exc:
            # Something else still holds the pipes: keep what was read (raw bytes on POSIX, none on Windows).
            stdout, stderr = (exc.stdout or b"").decode(errors="replace"), (exc.stderr or b"").decode(errors="replace")
    with _LAUNCH_LOCK:
        live.remove(proc)
    if stopped():
        return None  # it may have been killed part-way, so write no log a resume could reuse
    if killed and proc.poll() is None:
        # Still running: halt before this worker can start another batch beside it.
        halt()
        # Re-running all would rebuild the decks, so it resumes with sim too.
        resume = "goldfish" if getattr(args, "command", "sim") == "goldfish" else "sim"
        raise SimError(f"Forge (process {proc.pid}) ran past its batch time limit and couldn't be stopped, "
                       f"so the run has stopped. Once that process has ended, run {resume} again to resume; "
                       "finished batches are kept.")
    # Forge's full output runs to tens of KB a game: keep only each game's lines.
    kept = "".join(line for line in (stdout or "").splitlines(keepends=True) if KEEP_RE.search(line))
    rest = "\n--- stderr ---\n" + (stderr or "") + ("\n--- batch timed out ---" if killed else "")
    wins, draws = parse_log(kept + rest)
    games = parse_games(kept + rest)
    if sum(wins.values()) + draws < job["games"]:
        # Short of results: keep the end of Forge's output too, which the test game's error message shows.
        kept += "--- end of Forge's output ---\n" + (stdout or "")[-2500:]
    log_path.write_text((fingerprint or "fingerprint: unavailable") + "\n" + " ".join(cmd) + "\n\n" + kept + rest,
                        encoding="utf-8")
    return job, wins, draws, time.time() - start, False, games


def plan_batches(plan, pairs, args, log_prefix, cancel=None):
    """run_sim's batches for the pairs, and the test game of each pair. Not all of them once cancel is set."""
    log_dir = Path(args.out) / "logs"
    # Each matchup is split into batches; seat order alternates so neither deck
    # always sits in the same seat.
    jobs, probes = [], []
    for i, j in pairs:
        me, opp = plan["mine"][i], plan["theirs"][j]
        remaining, k = args.games, 0
        while remaining > 0 and not (cancel and cancel.is_set()):
            n = min(args.batch, remaining)
            me_first = k % 2 == 0
            jobs.append({
                "i": i, "j": j, "games": n, "me_seat": 1 if me_first else 2,
                "first": me["file"] if me_first else opp["file"],
                "second": opp["file"] if me_first else me["file"],
                "log": log_dir / f"{log_prefix}m{i + 1}_o{j + 1}_b{k + 1:03d}.log",
            })
            if k == 0:
                probes.append(dict(jobs[-1], games=1, log=log_dir / f"{log_prefix}probe_m{i + 1}_o{j + 1}.log"))
            remaining -= n
            k += 1
    return jobs, probes


def new_stats():
    """A pair's stats before any game. tally counts the games by (my side, whether I won, rounds)."""
    return dict(EMPTY_STATS, tally=Counter())


def add_batch(s, job, wins, draws, games):
    """Add a batch to its pair's stats. wins, draws and games are what parse_log and parse_games found in its log."""
    me_seat = job["me_seat"]
    s["me"] += wins[me_seat]
    s["opp"] += wins[3 - me_seat]
    s["draws"] += draws
    s["missing"] += max(0, job["games"] - wins[1] - wins[2] - draws)
    # Forge, not the seat order, picks who plays first: read it from each game.
    for g in games:
        side = None
        if g["first"] in (1, 2):
            side = "on_play" if g["first"] == me_seat else "on_draw"
        s["tally"][(side, g["winner"] == me_seat, g["rounds"])] += 1
        if side and g["winner"] in (1, 2):
            s[side + "_games"] += 1
            s[side + "_wins"] += g["winner"] == me_seat


def finished_stats(plan, pairs, args, log_prefix="", cancel=None):
    """run_sim's stats of only the games it can take from earlier logs, for every pair. Never starts Forge.

    Setting the cancel event stops it: then it returns None.
    """
    base_cmd, _ = forge_command(args.forge, args.java_mem)
    cancel = cancel or threading.Event()
    deck_dir, stats = Path(args.out) / "decks", {pair: new_stats() for pair in pairs}
    for job in plan_batches(plan, pairs, args, log_prefix, cancel)[0]:
        if cancel.is_set():
            break
        fingerprint = batch_fingerprint(batch_command(job, base_cmd, deck_dir, args), deck_dir, job)
        text = finished_log(job, fingerprint)
        if text is not None:
            add_batch(stats[job["i"], job["j"]], job, *parse_log(text), parse_games(text))
    return None if cancel.is_set() else stats


def run_sim(plan, pairs, args, progress=None, cancel=None, log_prefix="", ready=None):
    """Play plan["mine"][i] vs plan["theirs"][j] in Forge for each (i, j) in pairs.

    One test game per pair runs first; a pair whose game reports no result raises SimError.
    log_prefix starts every log file name, so another command's logs never overwrite or get reused as sim's.
    ready() is called once all test games have passed, before the first batch.
    progress(done_games, total_games, job, cached, eta_secs) is called after each finished batch. eta_secs is 0
    until a batch was played: one from an earlier log takes no time, so it tells nothing.
    Setting the cancel event stops the run: no new batch starts and the Forge processes it started
    are killed; finished batch logs stay for a resume. Any error or Ctrl+C stops it the same way.
    Returns the stats for report(), or None if cancelled. report() expects stats for every pair in
    the plan: a pair left out shows as 0 games.
    """
    out_dir = Path(args.out)
    deck_dir, log_dir = out_dir / "decks", out_dir / "logs"
    log_dir.mkdir(exist_ok=True)
    base_cmd, cwd = forge_command(args.forge, args.java_mem)
    cancel = cancel or threading.Event()
    jobs, probes = plan_batches(plan, pairs, args, log_prefix, cancel)
    ending, live = threading.Event(), []

    def stopped():
        return cancel.is_set() or ending.is_set()

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        def finished(batch_jobs, batch_args):
            """Yield each batch's run_batch result as it finishes, until the run is cancelled."""
            pending = set()
            for job in batch_jobs:
                if cancel.is_set():
                    break
                pending.add(pool.submit(run_batch, job, base_cmd, cwd, deck_dir, batch_args, stopped, live,
                                        ending.set))
            while pending and not cancel.is_set():
                # Short waits keep the main thread able to receive Ctrl+C on Windows.
                done, pending = wait(pending, timeout=_POLL_SECS, return_when=FIRST_COMPLETED)
                for fut in done:
                    result = fut.result()
                    if result is not None:
                        yield result

        try:
            # One game per matchup first, so a broken setup or deck fails fast instead of after hours.
            print("Checking that Forge runs and can load the decks...")
            slowest = 0.0
            for job, wins, draws, secs, _, _ in finished(probes, argparse.Namespace(**{**vars(args), "fresh": True})):
                if sum(wins.values()) + draws == 0:
                    tail = job["log"].read_text(encoding="utf-8", errors="replace")[-2500:]
                    raise SimError(f"Test game {plan['mine'][job['i']]['label']} vs "
                                   f"{plan['theirs'][job['j']]['label']}: "
                                   "Forge did not report a game result. End of its output:\n\n" + tail +
                                   "\n\nCheck the Forge path, that Java 17+ is installed, and that every card "
                                   "in the decks exists in your Forge version.")
                slowest = max(slowest, secs)
            if cancel.is_set():
                return None
            print(f"  OK - one game (plus Forge start-up) took {slowest:.0f}s.")
            if ready:
                ready()

            total_games = sum(j["games"] for j in jobs)
            print(f"Running {total_games} games in {len(jobs)} batches with {args.workers} worker(s). "
                  f"Logs go to {log_dir}. Stop with Ctrl+C; re-running resumes from finished batches.")

            stats = {}
            done_games, played_games, started = 0, 0, time.time()
            for job, wins, draws, secs, cached, games in finished(jobs, args):
                add_batch(stats.setdefault((job["i"], job["j"]), new_stats()), job, wins, draws, games)
                done_games += job["games"]
                if not cached:
                    played_games += job["games"]
                elapsed = time.time() - started
                eta = elapsed / played_games * (total_games - done_games) if played_games else 0
                if progress:
                    progress(done_games, total_games, job, cached, eta)
            return None if cancel.is_set() else stats
        finally:
            # On cancel, error or Ctrl+C alike: start nothing more and end the Forge processes still running.
            ending.set()
            pool.shutdown(wait=False, cancel_futures=True)
            with _LAUNCH_LOCK:
                for proc in live:
                    if proc.poll() is None:
                        kill_tree(proc)


def cmd_sim(args):
    out_dir = Path(args.out)
    plan_path = out_dir / "plan.json"
    if not plan_path.exists():
        raise SimError(f"No {plan_path}; run build (or import) first.")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))

    def show(done_games, total_games, job, cached, eta):
        note = " (from earlier run)" if cached else ""
        print(f"  {done_games}/{total_games} games done{note}, about {eta / 60:.0f} min left")

    pairs = [(i, j) for i in range(len(plan["mine"])) for j in range(len(plan["theirs"]))]
    try:
        stats = run_sim(plan, pairs, args, show)
    except KeyboardInterrupt:
        # run_sim has already stopped its workers and ended the Forge processes it started.
        print("Stopped. Finished batches are kept; run sim again to resume.", file=sys.stderr)
        sys.exit(130)
    report(plan, stats, out_dir)


def report(plan, stats, out_dir):
    def pct_cols(prefix, values):
        """prefix_win_pct, _ci_low and _ci_high, rounded like the other columns; empty strings for n/a (None)."""
        return dict(zip((prefix + "_win_pct", prefix + "_ci_low", prefix + "_ci_high"),
                        [round(x, 4) for x in values] if values else ["", "", ""]))

    rows, lines = [], ["", "RESULTS (your win % per matchup: 50/50 play/draw blend, 95% range, draws excluded)", ""]
    for i, me in enumerate(plan["mine"]):
        lines.append(me["label"])
        expected, used_all_games, undecided = 0.0, False, []
        for j, opp in enumerate(plan["theirs"]):
            s = stats.get((i, j), EMPTY_STATS)
            n = s["me"] + s["opp"]
            pct = s["me"] / n if n else 0.0
            lo, hi = wilson(s["me"], n)
            sides, split = [], {}
            for side, name in (("on_play", "on the play"), ("on_draw", "on the draw")):
                wins, games = s[side + "_wins"], s[side + "_games"]
                rate = (wins / games, *wilson(wins, games)) if games else None
                split |= {side + "_wins": wins, side + "_games": games, **pct_cols(side, rate)}
                sides.append(f"{name} {rate[0]:.1%} ({rate[1]:.0%}-{rate[2]:.0%}, {games} games)" if rate
                             else f"{name} n/a (0 games)")
            b = blend(s["on_play_wins"], s["on_play_games"], s["on_draw_wins"], s["on_draw_games"])
            head, head_lo, head_hi = b or (pct, lo, hi)
            unknown = n - s["on_play_games"] - s["on_draw_games"]  # decided, but no first player logged
            extra = []
            if s["draws"]:
                extra.append(f"{s['draws']} draws")
            if s["missing"]:
                extra.append(f"{s['missing']} games with no result")
            if not n:
                # No decided games is no evidence, not a loss: leave it out of the expected number.
                if opp.get("likelihood", 0) > 0:
                    undecided.append(opp["label"])
                headline = f"{'n/a':>6}  (0 decided games)"
            else:
                used_all_games = used_all_games or not b
                expected += head * opp.get("likelihood", 0)
                headline = f"{head:6.1%}  ({head_lo:.0%}-{head_hi:.0%}, {n} games"
                if b and unknown:
                    headline += f", {unknown} with no logged first player"
                headline += ")" if b else ")  all games (play/draw blend n/a)"
            lines.append(f"  vs {opp['label']:<32} {headline}" + (f"  [{', '.join(extra)}]" if extra else ""))
            lines.append("      " + "  |  ".join(sides + [f"all games {pct:.1%}" if n else "all games n/a"]))
            rows.append({"my_deck": me["label"], "opponent_deck": opp["label"],
                         "opponent_likelihood": round(opp.get("likelihood", 0), 3),
                         "my_wins": s["me"], "opp_wins": s["opp"], "draws": s["draws"],
                         "no_result": s["missing"], "win_pct": round(pct, 4),
                         "ci_low": round(lo, 4), "ci_high": round(hi, 4), **split, **pct_cols("blend", b)})
        if undecided:
            lines.append("  => expected vs this opponent (weighted by likelihood): "
                         f"n/a (no decided games vs {', '.join(undecided)})")
        else:
            lines.append(f"  => expected vs this opponent (weighted by likelihood): {expected:.1%}"
                         + ("  (all games where the blend is n/a)" if used_all_games else ""))
        lines.append("")
    lines.append("Forge's AI pilots both decks, so use these to compare decks, not as exact odds.")
    text = "\n".join(lines)
    print(text)
    (out_dir / "results.txt").write_text(text, encoding="utf-8")
    with open(out_dir / "results.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nSaved {out_dir / 'results.txt'} and {out_dir / 'results.csv'}")


# The layout write_decks uses.
GOLDFISH_DECK = "[metadata]\nName=Goldfish\n[Main]\n40 Plains\n[Sideboard]\n"


def goldfish_plan(plan):
    """The plan for run_sim that has each of my decks play the goldfish."""
    return {"mine": plan["mine"], "theirs": [{"label": "Goldfish", "file": "goldfish.dck", "likelihood": 1}]}


def cmd_goldfish(args):
    """Play each of my decks against 40 Plains that do nothing, and report the turns each took to win."""
    out_dir = Path(args.out)
    plan_path = out_dir / "plan.json"
    if not plan_path.exists():
        raise SimError(f"No {plan_path}; run build (or import) first.")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    deck_dir = out_dir / "decks"
    deck_dir.mkdir(exist_ok=True)
    (deck_dir / "goldfish.dck").write_text(GOLDFISH_DECK, encoding="utf-8")
    plan = goldfish_plan(plan)

    def show(done_games, total_games, job, cached, eta):
        note = " (from earlier run)" if cached else ""
        print(f"  {done_games}/{total_games} games done{note}, about {eta / 60:.0f} min left")

    pairs = [(i, 0) for i in range(len(plan["mine"]))]
    try:
        stats = run_sim(plan, pairs, args, show, log_prefix="goldfish_")
    except KeyboardInterrupt:
        # run_sim has already stopped its workers and ended the Forge processes it started.
        print("Stopped. Finished batches are kept; run goldfish again to resume.", file=sys.stderr)
        sys.exit(130)
    goldfish_report(plan, stats, out_dir)


def goldfish_report(plan, stats, out_dir):
    """The Forge round in which each of my decks beat the goldfish (stats[(i, 0)]), on the play and on the draw.

    The round is Forge's `Game Outcome: Turn N`, usually but not always my deck's own turn count (the goldfish
    on the play can lose during its turn N before my deck's). The spread is the quartiles from
    statistics.quantiles(method="inclusive"); a single win gives that round for all three. Wins with no logged
    round count as wins but not in the rounds.
    """
    rows = []
    lines = ["", "GOLDFISH: the Forge round in which your deck beat 40 Plains that do nothing "
             "(round N is usually your deck's Nth turn)", ""]
    for i, me in enumerate(plan["mine"]):
        s = stats.get((i, 0), {})
        tally = s.get("tally", {})
        lines.append(me["label"])
        for side, name in (("on_play", "on the play"), ("on_draw", "on the draw")):
            games = wins = 0
            by_turn = Counter()
            for (game_side, won, turn), n in tally.items():
                if game_side == side:
                    games += n
                    if won:
                        wins += n
                        if turn is not None:
                            by_turn[turn] += n
            q1 = median = q3 = counts = ""
            line = f"  {name}: {games} games, {wins} won, {games - wins} not won"
            if by_turn:
                q1, median, q3 = (f"{x:g}" for x in statistics.quantiles(sorted(by_turn.elements()), n=4,
                                                                          method="inclusive"))
                counts = " ".join(f"{turn}:{by_turn[turn]}" for turn in sorted(by_turn))
                line += f"  |  median round {median}, middle half {q1}-{q3}  |  wins by round {counts}"
            if untimed := wins - by_turn.total():
                line += f"  |  {untimed} win{'s' if untimed > 1 else ''} with no logged round"
            lines.append(line)
            rows.append({"my_deck": me["label"], "side": side, "games": games, "wins": wins,
                         "not_won": games - wins, "median_turns": median, "q1_turns": q1, "q3_turns": q3,
                         "turn_counts": counts})
        neither = []
        if unknown := sum(n for (game_side, _, _), n in tally.items() if game_side is None):
            neither.append(f"{unknown} games with no logged first player")
        if s.get("missing"):
            neither.append(f"{s['missing']} games with no result")
        if neither:
            lines.append("  on neither side: " + ", ".join(neither))
        lines.append("")
    lines += ["Not won = lost (e.g. ran out of cards) or drawn. Middle half = the middle 50% of the winning rounds.",
              "A deck that wins consistently is usually on the draw after game 1, because Forge has the previous "
              "game's loser play first. --batch 1 starts a new match for each game: that reduces the skew but "
              "doesn't force an even split, and each game then waits about 15 s for Forge to start."]
    text = "\n".join(lines)
    print(text)
    (out_dir / "goldfish.txt").write_text(text, encoding="utf-8")
    with open(out_dir / "goldfish.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nSaved {out_dir / 'goldfish.txt'} and {out_dir / 'goldfish.csv'}")


def positive_int(text):
    """argparse type for counts that must be at least 1."""
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def parser():
    """The command line's parser. The desktop app takes its tests' options from it, so both play the same games."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    def add_build_args(p):
        p.add_argument("--mine", required=True, help="your pool (CSV export or text list)")
        p.add_argument("--opp", required=True, help="opponent's pool (CSV export or text list)")
        p.add_argument("--model", default=DEFAULT_MODEL, help=f"Claude model (default {DEFAULT_MODEL})")
        p.add_argument("--notes", default="", help="extra context for Claude, e.g. what they played last week")
        p.add_argument("--manual", action="store_true",
                       help="don't call the API; write prompt.md to paste into a Claude chat")

    def add_sim_args(p):
        p.add_argument("--forge", required=True,
                       help="path to Forge's forge-gui-desktop-...-jar-with-dependencies.jar (or forge.exe)")
        p.add_argument("--games", type=positive_int, default=1000, help="games per matchup (default 1000)")
        p.add_argument("--batch", type=positive_int, default=50, help="games per Forge launch (default 50)")
        p.add_argument("--workers", type=positive_int, default=2, help="Forge processes at once (default 2)")
        p.add_argument("--format", default="constructed",
                       help="Forge game type passed to -f (default constructed; 'sealed' also exists)")
        p.add_argument("--game-timeout", type=int, default=300,
                       help="Forge's per-game time limit passed to -c (default 300)")
        p.add_argument("--java-mem", default="2g", help="Java heap per Forge process (default 2g)")
        p.add_argument("--fresh", action="store_true", help="ignore logs from earlier runs")

    for name in ("build", "import", "sim", "all", "goldfish"):
        p = sub.add_parser(name)
        p.add_argument("--out", default="run", help="output folder (default ./run)")
        if name in ("build", "all"):
            add_build_args(p)
        if name in ("sim", "all", "goldfish"):
            add_sim_args(p)
        if name == "import":
            p.add_argument("--reply", required=True, help="file holding the JSON reply from Claude")

    return ap


def main():
    args = parser().parse_args()
    try:
        if args.command == "build":
            cmd_build(args)
        elif args.command == "import":
            cmd_import(args)
        elif args.command == "sim":
            cmd_sim(args)
        elif args.command == "goldfish":
            cmd_goldfish(args)
        else:
            if getattr(args, "manual", False):
                sys.exit("'all' can't use --manual; run build --manual, then import, then sim.")
            cmd_build(args)
            cmd_sim(args)
    except SimError as err:
        sys.exit(str(err))


if __name__ == "__main__":
    main()
