"""A matchup's chat with Claude about its decks. Without PySide6, so plain Python can test it.

A chat is a list of messages, each {"role": "user" or "assistant", "text": ...}. The matchup's chat.json holds it as
{"messages": [...]}. The empty chat.lock beside it keeps two windows of the app from saving it at the same time.
"""
import contextlib
import json
import os
import re
import time

import sealed_sim
from desktop import matchups
from sealed_sim import SimError

if os.name == "nt":
    import msvcrt
else:
    import fcntl

LOCK_WAIT = 2  # seconds. Another window has the lock only while it replaces a small file
CHANGED = "Something else moved or changed this matchup's chat.json, for example another window of the app."


def without_key(text):
    """Text without the API key, should it have been pasted in somewhere. All text that gets into the chat comes through
    here: questions, replies, errors, and what the matchup's files say."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    return text.replace(key, "[removed]") if key else text


def read_chat(path):
    """The messages in a matchup's chat.json, [] if there is none. SimError if the app can't use the file."""
    file = path / "chat.json"
    try:
        if file.is_symlink():
            raise SimError("This matchup's chat.json is a link.")
        chat = matchups.read_json(file)
        messages = [{"role": message["role"], "text": message["text"]} for message in chat["messages"]]
        # Saving replaces the whole file, so anything else in it would be lost. The API refuses the other cases.
        if (chat != {"messages": messages} or messages and messages[0]["role"] != "user"
                or any(message["role"] not in ("user", "assistant") or not message["text"].strip()
                       for message in messages)):
            raise ValueError("not a chat")
        return [message | {"text": without_key(message["text"])} for message in messages]
    except FileNotFoundError:
        return []
    except (SimError, OSError) as error:
        problem = matchups.explain(error)
    except Exception:  # it isn't JSON, or has another shape
        problem = "This matchup's chat.json is damaged or isn't a chat of this app."
    raise SimError(f"{problem} Move or rename it, then open the matchup again to chat.")


@contextlib.contextmanager
def locked(path):
    """Keep every other window of the app out of here for this matchup. SimError if one of them doesn't leave soon.
    The system ends the lock of an app that dies. The file stays: without it, two windows could lock two files."""
    file = path / "chat.lock"
    if file.is_symlink():  # opening it could make a file where it leads
        raise SimError("This matchup's chat.lock is a link. Move or rename it.")
    lock = os.open(file, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o666)  # never written to
    try:
        end = time.monotonic() + LOCK_WAIT
        while True:
            try:
                if os.name == "nt":
                    msvcrt.locking(lock, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (BlockingIOError, PermissionError):  # what the two say if another window has it
                if time.monotonic() > end:
                    raise SimError("Another window of the app is saving this matchup's chat. Try again in a moment.")
                time.sleep(0.02)
        yield
    finally:
        os.close(lock)


def save_chat(path, messages, saved):
    """Save the whole chat. saved is what the app last read from chat.json or wrote to it, [] if there was none.
    SimError, and the file stays as it is, if it has anything else now."""
    file = path / "chat.json"
    with locked(path), matchups.written(file, json.dumps({"messages": messages}, indent=2).encode()) as new:
        if read_chat(path) != saved:
            raise SimError(CHANGED)
        os.replace(new, file)


def clean_question(text):
    """A typed question as the app shows, saves and sends it."""
    return without_key(text).strip()


def system_text(path):
    """The chat's system prompt, from the matchup's files as they are now. SimError if one of them can't be read."""
    plan = matchups.read_plan(path)
    for deck in plan["mine"] + plan["theirs"]:
        deck["cards"] = [(count, name) for _, cards in matchups.read_cards(path, deck["file"])
                         for count, name, _ in cards]
    try:
        pools = matchups.read_json(path / "pools.json")
        return without_key(sealed_sim.chat_system_prompt(pools["mine"], pools["theirs"], plan))
    except Exception:  # it isn't there, isn't JSON, or has another shape
        raise SimError("This matchup's pools.json is missing or damaged, so Claude can't see the pools.")


def ask(path, messages, saved, model, progress):
    """Have Claude reply to the last of the messages, a question. Returns (the reply, why it isn't saved or "").

    The question is saved first, over what the app last saw in chat.json: progress("saved", None) says when. If that
    fails, or a file can't be read, nothing is sent. The reply is saved here too, so it's kept even if nobody looks at
    the chat anymore."""
    try:
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise SimError("ANTHROPIC_API_KEY is not set. Set it, then restart the app.")
        system = system_text(path)
        save_chat(path, messages, saved)
    except (SimError, OSError) as error:
        raise SimError(without_key(f"Nothing was sent to Claude. {matchups.explain(error)}"))
    progress("saved", None)
    history = [{"role": message["role"], "content": message["text"]} for message in messages]
    try:
        reply, _ = sealed_sim.chat_turn(history, system, model, api_key)
    except SimError as error:
        raise SimError(without_key(plain_error(str(error))))
    reply = without_key(reply)
    if not reply.strip():  # it can't be in the history: the API refuses an empty message
        raise SimError("Claude's reply was empty.")
    try:
        save_chat(path, [*messages, {"role": "assistant", "text": reply}], messages)
    except Exception as error:  # whatever it is, the reply is paid for
        return reply, matchups.explain(error)
    return reply, ""


def plain_error(text):
    """An API error with only the message from its JSON, if that can be read."""
    error = re.fullmatch(r"(Claude API error \d+: )(\{.*)", text, re.DOTALL)
    try:
        return error[1] + json.loads(error[2])["error"]["message"]
    except (TypeError, KeyError, ValueError):  # no JSON, a part of it, or another shape
        return text
