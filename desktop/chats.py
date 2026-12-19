"""A matchup's chat with Claude about its decks. Without PySide6, so plain Python can test it.

A chat is a list of messages, each {"role": "user" or "assistant", "text": ...}. The matchup's chat.json holds it as
{"messages": [...]}.
"""
import json
import os
import re

import sealed_sim
from desktop import matchups
from sealed_sim import SimError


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
        return messages
    except FileNotFoundError:
        return []
    except (SimError, OSError) as error:
        problem = matchups.explain(error)
    except Exception:  # it isn't JSON, or has another shape
        problem = "This matchup's chat.json is damaged or isn't a chat of this app."
    raise SimError(f"{problem} Move or rename it, then open the matchup again to chat.")


def save_chat(path, messages):
    """Save the whole chat. SimError, and the file stays as it is, if it has anything that isn't in these messages."""
    file = path / "chat.json"
    with matchups.written(file, json.dumps({"messages": messages}, indent=2).encode()) as new:
        saved = read_chat(path)
        if saved != messages[:len(saved)]:
            raise SimError("This matchup's chat.json has messages that aren't on this page, for example from another "
                           "window of the app. To see them, copy what you need from this page, then open the matchup "
                           "again.")
        os.replace(new, file)


def clean_question(text):
    """A typed question as the app shows, saves and sends it: without the API key, should it have been pasted in."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    return (text.replace(key, "[removed]") if key else text).strip()


def system_text(path):
    """The chat's system prompt, from the matchup's files as they are now. SimError if one of them can't be read."""
    plan = matchups.read_plan(path)
    for deck in plan["mine"] + plan["theirs"]:
        deck["cards"] = [(count, name) for _, cards in matchups.read_cards(path, deck["file"])
                         for count, name, _ in cards]
    try:
        pools = matchups.read_json(path / "pools.json")
        return sealed_sim.chat_system_prompt(pools["mine"], pools["theirs"], plan)
    except Exception:  # it isn't there, isn't JSON, or has another shape
        raise SimError("This matchup's pools.json is missing or damaged, so Claude can't see the pools.")


def ask(path, messages, model, progress):
    """Have Claude reply to the last of the messages, a question. Returns (the reply, why it isn't saved or "").

    The question is saved first: progress("saved", None) says when. If that fails, or a file can't be read, nothing is
    sent. The reply is saved here too, so it's kept even if nobody looks at the chat anymore."""
    try:
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise SimError("ANTHROPIC_API_KEY is not set. Set it, then restart the app.")
        system = system_text(path)
        save_chat(path, messages)
    except (SimError, OSError) as error:
        raise SimError(f"Nothing was sent to Claude. {matchups.explain(error)}")
    progress("saved", None)
    history = [{"role": message["role"], "content": message["text"]} for message in messages]
    try:
        reply, _ = sealed_sim.chat_turn(history, system, model, api_key)
    except SimError as error:
        raise SimError(plain_error(str(error)))
    if not reply.strip():  # it can't be in the history: the API refuses an empty message
        raise SimError("Claude's reply was empty.")
    try:
        save_chat(path, [*messages, {"role": "assistant", "text": reply}])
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
