# Sealed deck sim

`sealed_sim.py` reads your pool and your opponent's pool, has Claude build your 2–3 best decks and predict their 2–3 most likely decks, then plays every matchup in Forge on your computer.

## One-time setup

1. **Python 3.15+** (the latest stable release). The script uses only the standard library, so there's nothing to pip install.
2. **Forge.** Download the latest release from https://github.com/Card-Forge/forge/releases and unzip it. Use a recent build so the Star Trek cards are included. Forge needs **Java 17 or newer**. Find the file named like `forge-gui-desktop-<version>-jar-with-dependencies.jar` in the Forge folder; that's what `--forge` points to.
3. **Either** an API key from the Claude Console (set it as `ANTHROPIC_API_KEY`), **or** skip the Claude API and use `--manual` to paste a prompt into a Claude chat.

## Run it

Pool files can be the CSV export you already use, or a plain list like `2 Horta`.

**With an API key** (one command does everything):

```
# Windows (PowerShell)
$env:ANTHROPIC_API_KEY = "sk-ant-..."
python sealed_sim.py all --mine my_pool.csv --opp opp_pool.csv --forge "C:\Forge\forge-gui-desktop-2.0.xx-jar-with-dependencies.jar" --games 1000

# Mac / Linux
export ANTHROPIC_API_KEY="sk-ant-..."
python3 sealed_sim.py all --mine my_pool.csv --opp opp_pool.csv --forge ~/Forge/forge-gui-desktop-2.0.xx-jar-with-dependencies.jar --games 1000
```

**Step by step** (lets you read and edit the decks before simulating):

```
python sealed_sim.py build --mine my_pool.csv --opp opp_pool.csv
#   -> review run/decks.md; edit any run/decks/*.dck by hand if you like
python sealed_sim.py sim --forge <path to Forge jar> --games 1000
```

**Without an API key**:

```
python sealed_sim.py build --mine my_pool.csv --opp opp_pool.csv --manual
#   -> paste run/prompt.md into a Claude chat, save its JSON reply as reply.json
python sealed_sim.py import --reply reply.json
python sealed_sim.py sim --forge <path to Forge jar> --games 1000
```

**Goldfish** (how fast each of your decks wins on its own, after build or import):

```
python sealed_sim.py goldfish --forge <path to Forge jar> --games 200
```

It writes `decks/goldfish.dck` (40 Plains that do nothing) and plays each of your decks in `plan.json` against it in Forge. `goldfish.txt` and `goldfish.csv` show, on the play and on the draw, the median Forge round in which your deck won, the middle half of its winning rounds (the quartiles) and how many wins came in each round. The round is Forge's game turn (`Game Outcome: Turn N`): usually your deck's Nth turn, but on the draw your deck can win in round N after only N-1 turns of its own, if the goldfish loses during its own turn (e.g. by running out of cards). Games your deck didn't win (a loss, e.g. running out of cards, or a draw) are counted on the same line; games with no result or no logged first player are counted on neither side. A deck that wins consistently is usually on the draw after game 1, because Forge has the previous game's loser play first. `--batch 1` starts a new match for each game, which reduces that skew but doesn't force an even split, and each game then waits about 15 s for Forge to start. `sim` and its results are unchanged.

## Desktop app

A window for the same tool. It has Claude build the decks from both pools, shows them with Claude's analysis and tests them in Forge. The commands above need no Python packages: only the desktop app uses uv and PySide6.

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/).
2. In this folder, run `uv sync`. It downloads PySide6 (and Python 3.15 if you don't have it) and puts PySide6 in `.venv`.
3. Start the app:

```
uv run python -m desktop
```

**File > Settings** has the Forge jar, the matchup folder (the parent folder that will hold one folder per matchup; pick one outside this repo) and the Claude model. They're kept for your user account, outside the repo (on Windows, in the registry under `HKEY_CURRENT_USER\Software\mtg_sim`). The API key comes from `ANTHROPIC_API_KEY`, so set that before you start the app. The app shows only whether it's set and never saves it.

**New matchup** asks for a name, both pool files and optional notes for Claude. **Build decks** then makes the same Claude requests as the `build` command, billed to your API key. Keep the app open until it's done: closing it during a build loses the decks, and the request may still be billed. If a build fails, the matchup stays in the list, and you can build it again with the same or other pools, as long as it has no `plan.json` and nothing in its `decks` folder. The app never replaces decks that are there, not even ones the command line made; for new ones, make a new matchup. If other decks turn up in the matchup during a build, they stay, and the new ones are kept in a folder in it that the message names. Move that folder into the matchup folder to make it a matchup of its own.

The **Test** tab of a matchup with decks plays one of your decks against one of theirs (full sim) or against the goldfish, one test at a time, with the number of games and Forges at once that you choose. The draw sim there needs no Forge: it shuffles a deck 10,000 times each on the play and on the draw and shows how often you can cast its spells on curve. It isn't saved.

- **Cancel** stops Forge and keeps every finished batch. **Resume** then plays only the missing games, also after you restart the app. If the app says that it can't keep the number of games, enter it again after a restart, and for the goldfish set **New match for every game** as it was too.
- **Start over** deletes the logs of that test's own batches and plays all its games again. Its old result stays until the new one is finished.
- Closing the app during a test asks first. It then stops Forge, keeps the finished batches and closes.
- A finished test updates the matchup's results files. Results of your other decks stay in them, unless those decks have changed since.

**Chat about the decks** is at the right of the decks, or below them in a narrow window. Ask why a card is in or out, how a deck wins, how to play it, or what to bring in after game 1. Enter sends the question, and Shift+Enter starts a new line. Claude answers questions only: the chat never changes the decks. Each question, and each **Try again**, is a request to the Claude model in the settings, billed to your API key. It sends the whole conversation, both pools, Claude's analysis, and every deck with its cards and sideboard notes as they are in the files at that moment. If a request times out or is cut off, the app sends it once more, and you may be billed twice (see [If something goes wrong](#if-something-goes-wrong)). You can leave the matchup while Claude replies. If you close the app, that reply is lost and may still be billed. The conversation is kept in `chat.json` in the matchup's folder. In everything the chat sends to Claude, shows or saves, the app puts `[removed]` in place of the API key that is set now; an older key that is still valid isn't recognized, so never paste an API key into a chat. The current key, if already in `chat.json`, is hidden on the page and not sent, and leaves the file with the next question that is saved. To start a new conversation, move or rename `chat.json` while the matchup is closed. If something else moves or changes that file while you chat, for example a second window of the app, the app doesn't overwrite it. The page then shows the chat that's in the file now and, below it, the question or reply that couldn't be saved. Copy that if you want to keep it: it's gone when you close the app.

A matchup is a folder in the matchup folder, named after it, with the same files as `--out`. So you can edit its `decks/*.dck` by hand, and test it with `sim` and `goldfish` too: the app and the commands go on with each other's finished batches and show each other's results. If a deck's file is newer than the results, for example because you edited it, its old win rate is hidden until the next test:

```
python sealed_sim.py sim --out "<matchup folder>/Week 6" --forge <path to Forge jar> --games 1000
```

The app's two fonts, Cinzel and Cormorant Garamond, are included under the SIL Open Font License (`desktop/fonts`).

## Output (in the `run` folder)

| File | What it is |
|---|---|
| `decks.md` | Every deck with its game plan and, for the opponent, how likely Claude thinks it is |
| `decks/*.dck` | The Forge deck files |
| `plan.json` | What the other commands and the desktop app read: Claude's analysis and, for each deck, its file, colors, likelihood, game plan and sideboard notes |
| `matchup.json` | Desktop app only: where the two pool files are, your notes for Claude, and the number of games each test was last run for. The pool files themselves aren't copied |
| `chat.json` | Desktop app only: your chat with Claude about the decks. The empty `chat.lock` next to it keeps two windows of the app from saving the chat at the same time |
| `results.txt` / `results.csv` | Your win % in each matchup: the headline is the 50/50 blend of your win % on the play and on the draw, with a 95% range. Below it: on the play and on the draw, each with its range and game count, and all games together. If one side has no games, the headline is the all-games % instead, marked as such; that fallback needs at least one decided game, and a matchup with none shows n/a. Plus one number weighted by how likely each opponent deck is; it's n/a while any opponent deck with a likelihood above 0 has no decided games. `results.csv` adds the play, draw and blend columns after the existing ones |
| `decks/goldfish.dck` | `goldfish` only: 40 Plains, the do-nothing deck your decks play against |
| `goldfish.txt` / `goldfish.csv` | `goldfish` only: for each of your decks, on the play and on the draw: games, wins, games not won, the median winning Forge round, the middle half (quartiles) and wins per round. `goldfish.csv` has one row per deck and side, with the columns `my_deck`, `side`, `games`, `wins`, `not_won`, `median_turns`, `q1_turns`, `q3_turns` and `turn_counts` (wins per round, like `5:12 6:30 7:8`); those last four are empty when no win has a logged round. `turn_counts` can add up to fewer than `wins`: a win with no logged round counts as a win, and `goldfish.txt` notes it on its line |
| `logs/` | Forge's per-game lines for every batch (who played first, how long the game ran, who won), plus the end of Forge's output for a batch that's missing results. `goldfish` names its logs `goldfish_*`, so they never mix with `sim`'s |

## Useful options

| Option | Default | Meaning |
|---|---|---|
| `--mine` | | `build` and `all`, required: your pool (CSV export or text list) |
| `--opp` | | `build` and `all`, required: the opponent's pool (CSV export or text list) |
| `--manual` | off | `build` only (`all` rejects it): skip the Claude API (card text still comes from Scryfall) and write `prompt.md` to paste into a Claude chat; load the reply with `import` |
| `--reply` | | `import`, required: the file holding the JSON reply from the Claude chat |
| `--forge` | | `sim`, `all` and `goldfish`, required: path to Forge's `forge-gui-desktop-...-jar-with-dependencies.jar` (or `forge.exe`) |
| `--games` | 1000 | `sim`, `all` and `goldfish`: games per matchup (for `goldfish`, per deck) |
| `--workers` | 2 | `sim`, `all` and `goldfish`: Forge processes at once. Each uses about 2 GB of memory; raise it if your PC has spare cores and RAM |
| `--batch` | 50 | `sim`, `all` and `goldfish`: games per Forge launch. Seats alternate between batches, but Forge decides who plays first in each game, so the results count games on the play and on the draw separately. For `goldfish`, `--batch 1` reduces the skew toward your deck being on the draw, but doesn't force an even split (see above) |
| `--format` | constructed | `sim`, `all` and `goldfish`: Forge game type passed to `-f`; `sealed` also exists |
| `--game-timeout` | 300 | `sim`, `all` and `goldfish`: Forge's per-game time limit passed to `-c` |
| `--java-mem` | 2g | `sim`, `all` and `goldfish`: Java heap per Forge process |
| `--model` | claude-opus-5-5 | `build` and `all`: use `claude-sonnet-5-5` for a cheaper build step |
| `--notes` | | `build` and `all`: extra context for Claude, e.g. `--notes "they played mono-red last week"` |
| `--out` | run | Every command: output folder. Use a new one per opponent |
| `--fresh` | off | `sim`, `all` and `goldfish`: ignore earlier logs. Without it, re-running `sim` (or `goldfish`) reuses a batch only if it finished every game with the same decks and settings; logs from older versions run again once |

## If something goes wrong

- **"Forge did not report a game result"**: the script runs one test game for each matchup first (again on every resume) and shows the Forge output available for the matchup that failed. The usual causes are a wrong path, Java older than 17, or a card your Forge version doesn't have yet (update Forge).
- **Many games with "no result"**: some games hit the time limit. Try `--game-timeout 600`.
- **"Claude API request timed out" or "was cut off"**: the script retries such a call only once, because that retry can be billed again on top of the first call.
- **Deck problems after `import`**: paste the listed problems back into the chat and ask Claude to fix the JSON.
- **Stopping a run**: press Ctrl+C and let it finish stopping; it tries to stop every Forge it started and names any it couldn't, so you can end that process yourself. On Windows, a `java` launcher that has already exited can leave its Java running without a warning. On Mac/Linux, closing the terminal window instead can leave Forge running until its batch ends.
