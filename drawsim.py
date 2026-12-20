"""
drawsim.py - A quick check of how a sealed deck draws, before spending Forge time.

Shuffles the deck with a fixed seed many times and reports how often it
mulligans, hits its land drops on turns 2-5, has the colors for each spell and
can cast it on curve. It measures mana only: whether a spell was drawn doesn't
matter. Card data is the by_name dict of the engine's card_cache.json.

Only the Python standard library is used. The desktop app's Test tab calls
simulate().
"""
import random
import re

BASIC_LANDS = {"plains": "W", "island": "U", "swamp": "B", "mountain": "R", "forest": "G", "wastes": "C"}
BASIC_LANDS |= {"snow-covered " + name: color for name, color in BASIC_LANDS.items()}
MANA = {"W", "U", "B", "R", "G", "C"}
MAX_TURNS = 12


def card_info(name, by_name):
    """What the sim needs of a card: land colors ("" for a spell), mana value and colored pips.

    Returns None when the card isn't in the cache. Basic lands never need it.
    """
    basic = BASIC_LANDS.get(name.lower())
    if basic:
        return {"name": name, "land": basic, "mv": 0, "pips": ()}
    card = by_name.get(name.lower())
    if card is None:
        return None
    if "Land" in card["type"].split(" // ")[0]:
        # shortcut: fetch lands and other indirect fixing count as colorless; upgrade if the cache ever stores produced_mana
        return {"name": card["name"], "land": card["colors"], "mv": 0, "pips": ()}
    cost = card["cost"]
    # The cache holds a split card's combined mana value; on curve means the front half.
    mv = mana_value(cost.split(" // ")[0]) if " // " in cost else int(card["mv"])
    return {"name": card["name"], "land": "", "mv": mv, "pips": cost_pips(cost)}


def mana_value(cost):
    """A cost's mana value: {3} counts 3, {X} 0, {2/W} 2, any other symbol 1."""
    total = 0
    for symbol in re.findall(r"\{([^}]*)\}", cost):
        first = symbol.split("/")[0]
        if first.isdigit():
            total += int(first)
        elif symbol not in ("X", "Y", "Z"):
            total += 1
    return total


def cost_pips(cost):
    """The front face's colored pips, each as the colors that can pay it ("GW" for {G/W})."""
    found = []
    for symbol in re.findall(r"\{([^}]*)\}", cost.split(" // ")[0]):
        parts = symbol.split("/")
        # {G/P} (Phyrexian), {2/W}, {X} and generic mana need no particular color.
        if all(part in MANA for part in parts):
            found.append("".join(parts))
    return tuple(found)


def colors_met(lands, pips):
    """True when every pip gets its own land of a color it accepts (augmenting-path matching)."""
    payer = {}  # land index -> the pip it pays

    def assign(pip, tried):
        for i, land in enumerate(lands):
            if i not in tried and any(color in land for color in pips[pip]):
                tried.add(i)
                if i not in payer or assign(payer[i], tried):
                    payer[i] = pip
                    return True
        return False

    return len(pips) <= len(lands) and all(assign(pip, set()) for pip in range(len(pips)))


def bottom(hand, n):
    """Take n cards out of the hand for the bottom of the library, and return them.

    Excess lands go while the hand has more than 4, otherwise the highest-mana-value spell.
    """
    out = []
    for _ in range(n):
        lands = [i for i, card in enumerate(hand) if card["land"]]
        if len(lands) > 4:
            i = lands[-1]
        else:
            i = max((i for i, card in enumerate(hand) if not card["land"]), key=lambda i: hand[i]["mv"])
        out.append(hand.pop(i))
    return out


def play_game(library, rng, turns, on_play):
    """Shuffle, London mulligan (7, then 6, then 5), then play one land a turn.

    Returns (mulligans, lands in play on each turn indexed from 0, land colors in play order).
    """
    for mulligans in range(3):
        rng.shuffle(library)
        hand = library[:7]
        put_back = bottom(hand, mulligans)
        if mulligans == 2 or 2 <= sum(1 for card in hand if card["land"]) <= 5:
            break
    order = hand + library[7:] + put_back
    played = 0
    in_play = [0]
    for turn in range(1, turns + 1):
        seen = len(hand) + (turn - 1 if on_play else turn)
        lands_seen = sum(1 for card in order[:seen] if card["land"])
        # shortcut: no smart land choice; upgrade if color results look pessimistic
        played = min(played + 1, lands_seen)
        in_play.append(played)
    return mulligans, in_play, [card["land"] for card in order if card["land"]]


def simulate(deck, by_name, games=10000, seed=0, on_play=True):
    """Draw the deck `games` times and report mulligans, land drops, colors and castable spells.

    deck is a list of (count, name); by_name is card_cache.json's by_name dict.
    spells[name]["copies"] is a count and castable_on_curve is the copies-weighted
    mean of the spells' on_curve; everything else is a share of games (0.0-1.0).
    Raises ValueError naming any card missing from the cache, for a negative
    count, or when games is under 1.
    """
    if games < 1:
        raise ValueError(f"games must be at least 1, not {games}.")
    cards, missing = {}, []
    for count, name in deck:
        if count < 0:
            raise ValueError(f"A card count can't be negative: {count} {name}.")
        card = card_info(name, by_name)
        if card is None:
            missing.append(name)
        else:
            cards.setdefault(card["name"], [0, card])[0] += count
    if missing:
        raise ValueError("These cards aren't in the card cache: " + ", ".join(missing))

    library = [card for count, card in cards.values() for _ in range(count)]
    spells = {name: entry for name, entry in cards.items() if not entry[1]["land"]}
    turns = min(MAX_TURNS, max([5] + [card["mv"] for _, card in spells.values()]))
    rng = random.Random(seed)
    mulligans = to_five = 0
    drops = dict.fromkeys(range(2, 6), 0)
    colors_hits = dict.fromkeys(spells, 0)
    curve_hits = dict.fromkeys(spells, 0)
    for _ in range(games):
        mulls, in_play, lands = play_game(library, rng, turns, on_play)
        mulligans += mulls > 0
        to_five += mulls == 2
        for turn in drops:
            drops[turn] += in_play[turn] >= turn
        for name, (_, card) in spells.items():
            # shortcut: mana values above 12 are checked on turn 12, where on curve can't happen
            down = in_play[min(card["mv"], turns)]
            if colors_met(lands[:down], card["pips"]):
                colors_hits[name] += 1
                curve_hits[name] += down >= card["mv"]

    report = {name: {"copies": count, "colors_by_mv": colors_hits[name] / games,
                     "on_curve": curve_hits[name] / games}
              for name, (count, _) in spells.items()}
    copies = sum(r["copies"] for r in report.values())
    return {
        "mulligan_rate": mulligans / games,
        "mulligan_to_5": to_five / games,
        "land_drops": {turn: hits / games for turn, hits in drops.items()},
        "spells": report,
        "castable_on_curve": sum(r["on_curve"] * r["copies"] for r in report.values()) / max(copies, 1),
    }
