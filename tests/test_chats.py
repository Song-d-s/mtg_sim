"""Tests for a matchup's chat: what Claude gets and what chat.json holds. They run on plain Python, in throwaway folders.

Claude's replies are stubbed, so nothing here can reach the network.
"""
import contextlib
import errno
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sealed_sim  # noqa: E402
from desktop import chats, matchups  # noqa: E402
from sealed_sim import SimError  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FAKE_KEY = "sk-ant-fake-key-for-tests"
CHANGED = "Something else moved or changed this matchup's chat.json, for example another window of the app."
QUESTION = {"role": "user", "text": "Why is Pacifism in?"}
REPLY = {"role": "assistant", "text": "It's **cheap** removal."}
NEXT = {"role": "user", "text": "What comes in after game 1?"}


def pool(*names):
    """A pool as pools.json has it."""
    return {name: {"qty": 2, "card": {"name": name, "cost": "{W}", "mv": 1, "type": "Creature — Bird", "pt": "1/1",
                                      "rarity": "common", "colors": "W", "text": "Flying"}} for name in names}


def make_matchup(path, mine=("Serra Angel", "Pacifism"), theirs=("Shock",)):
    """A folder with decks, written by the engine."""
    path.mkdir()
    (path / "pools.json").write_text(json.dumps({"mine": pool(*mine), "theirs": pool(*theirs)}), encoding="utf-8")

    def deck(name, **more):
        return {"name": name, "colors": "W", "likelihood": 0.5, "plan": f"{name} wins.", **more}
    sealed_sim.write_decks({
        "analysis": "Deep in white.",
        "my_decks": [deck("Flyers", main=[{"count": 2, "name": "Serra Angel"}, {"count": 38, "name": "Plains"}],
                          sideboard_notes="Bring in Pacifism.")],
        "opponent_decks": [deck("Burn", main=[{"count": 40, "name": "Mountain"}]),
                           deck("Swamps", main=[{"count": 40, "name": "Swamp"}])]}, path)
    return path


class PromptTest(unittest.TestCase):
    """The engine's chat_system_prompt, with each deck's cards."""

    def plan(self, **more):
        deck = {"label": "Me1 Flyers", "colors": "WU", "likelihood": 0, "plan": "Fly over."}
        return {"analysis": "Deep in white.", "mine": [deck | more], "theirs": [deck | {"label": "Opp1 Burn"}]}

    def prompt(self, **more):
        return sealed_sim.chat_system_prompt(pool("Serra Angel"), pool("Shock"), self.plan(**more))

    def test_a_decks_cards_and_sideboard_notes_come_after_its_plan(self):
        prompt = self.prompt(cards=[(2, "Serra Angel"), (15, "Plains")], sideboard_notes="Bring in Pacifism.")
        self.assertIn("## Me1 Flyers (WU)\nFly over.\nMain deck:\n2 Serra Angel\n15 Plains\n"
                      "Sideboard notes: Bring in Pacifism.\n\n=== OPPONENT'S LIKELY DECKS ===", prompt)

    def test_a_plan_without_cards_or_notes_makes_the_same_prompt_as_before(self):
        prompt = self.prompt()
        self.assertTrue(prompt.endswith(
            "=== ANALYSIS ===\nDeep in white.\n\n=== MY DECKS ===\n\n## Me1 Flyers (WU)\nFly over.\n\n"
            "=== OPPONENT'S LIKELY DECKS ===\n\n## Opp1 Burn (WU) - likelihood 0%\nFly over."), prompt)
        self.assertEqual(self.prompt(cards=[], sideboard_notes=""), prompt)

    def test_emails_and_handles_in_cards_and_notes_are_removed(self):
        prompt = self.prompt(cards=[(1, "Card by owner@example.invalid")], sideboard_notes="Ask @someone about it.")
        self.assertNotIn("@", prompt)
        self.assertIn("1 Card by [removed]\nSideboard notes: Ask [removed] about it.", prompt)


class ChatsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = make_matchup(Path(tmp.name) / "Week 6")
        self.file = self.path / "chat.json"
        self.requests, self.steps = [], []
        self.answer = lambda: {"content": [{"type": "text", "text": REPLY["text"]}]}
        for p in (mock.patch.object(sealed_sim, "http_json", self.http_json),
                  mock.patch.object(sealed_sim, "time", mock.Mock()),  # its sleeps
                  mock.patch.object(sys, "stdout", io.StringIO()),
                  mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": FAKE_KEY})):
            p.start()
            self.addCleanup(p.stop)

    def http_json(self, url, payload=None, headers=None, timeout=60):
        self.requests.append((url, payload, headers))
        return self.answer()

    def ask(self, *messages, saved=None):
        """(the reply, what went wrong) as the app shows them. saved is what it last saw in chat.json, if that isn't
        what is there now."""
        if saved is None:
            saved = []
            with contextlib.suppress(SimError):
                saved = chats.read_chat(self.path)
        try:
            return chats.ask(self.path, list(messages), saved, "model", lambda step, _: self.steps.append(step))
        except Exception as error:
            return None, matchups.explain(error)

    def sent(self):
        """The messages of the last request."""
        return self.requests[-1][1]["messages"]

    def files(self):
        """What is in the matchup, without the lock: that stays, empty, after the first try to save."""
        return {str(file.relative_to(self.path)): file.read_bytes() for file in self.path.rglob("*")
                if file.is_file() and file.name != "chat.lock"}

    def save(self, *messages):
        self.file.write_text(json.dumps({"messages": messages}), encoding="utf-8")

    def make_link(self, target, name="chat.json"):
        try:
            (self.path / name).symlink_to(target)
        except OSError:
            self.skipTest("This user can't make links")


class FileTest(ChatsTest):
    def test_no_chat_json_is_an_empty_chat(self):
        self.assertEqual(chats.read_chat(self.path), [])

    def test_what_is_saved_is_read_back(self):
        messages = [QUESTION, REPLY, {"role": "user", "text": "Æther?\n\u2028\U0001f600 <b>\"quoted\"</b> \ud800"}]
        chats.save_chat(self.path, messages, [])
        self.assertEqual(chats.read_chat(self.path), messages)
        self.assertEqual(json.loads(self.file.read_bytes()), {"messages": messages})
        chats.save_chat(self.path, [*messages, REPLY], messages)
        self.assertEqual(chats.read_chat(self.path), [*messages, REPLY])
        self.assertEqual({file.name for file in self.path.glob("chat*")}, {"chat.json", "chat.lock"})

    UNUSABLE = {
        "not JSON": b'{"messages": [', "empty": b"", "not UTF-8": b'{"messages": ["\xff"]}', "a list": [QUESTION],
        "no messages": {}, "messages that aren't a list": {"messages": "x"}, "a null": {"messages": None},
        "another key": {"messages": [QUESTION], "version": 2},
        "another key in a message": {"messages": [QUESTION | {"time": 1}]},
        "a message without text": {"messages": [{"role": "user"}]},
        "another role": {"messages": [QUESTION, {"role": "system", "text": "x"}]},
        "text that isn't text": {"messages": [{"role": "user", "text": 5}]},
        "a blank message": {"messages": [QUESTION, {"role": "assistant", "text": " \n"}]},
        "a reply first": {"messages": [REPLY, QUESTION]}}

    def test_a_file_the_app_cannot_use_is_never_replaced_and_nothing_is_sent(self):
        for name, content in self.UNUSABLE.items():
            with self.subTest(name):
                self.file.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
                before = self.files()
                with self.assertRaises(SimError) as cm:
                    chats.read_chat(self.path)
                self.assertEqual(str(cm.exception), "This matchup's chat.json is damaged or isn't a chat of this app. "
                                                    "Move or rename it, then open the matchup again to chat.")
                reply, error = self.ask(QUESTION)
                self.assertEqual((reply, error), (None, f"Nothing was sent to Claude. {cm.exception}"))
                self.assertEqual((self.files(), self.requests), (before, []))

    def test_a_folder_with_the_name_is_left_alone(self):
        self.file.mkdir()
        reply, error = self.ask(QUESTION)
        self.assertIn("Can't open chat.json: ", error)
        self.assertIn("Move or rename it", error)
        self.assertEqual((reply, self.file.is_dir(), self.requests), (None, True, []))

    def test_a_link_is_never_followed_or_replaced(self):
        target = self.path.parent / "mine.json"
        self.make_link(target)
        for content in (None, json.dumps({"messages": [QUESTION]}).encode()):  # first its target isn't there
            if content:
                target.write_bytes(content)
            reply, error = self.ask(QUESTION)
            self.assertIn("This matchup's chat.json is a link. Move or rename it", error)
            self.assertEqual((reply, self.requests, self.file.is_symlink()), (None, [], True))
            self.assertEqual(target.read_bytes() if target.exists() else None, content)

    def test_only_what_the_app_last_saw_is_ever_replaced(self):
        for there, saved, question in (([QUESTION, REPLY, NEXT], [], QUESTION), ([QUESTION, REPLY], [QUESTION], NEXT),
                                       ([QUESTION], [QUESTION, REPLY], NEXT), ([], [QUESTION, REPLY], NEXT),
                                       ([NEXT], [QUESTION, REPLY], NEXT)):
            with self.subTest(there=there, saved=saved):
                self.file.unlink(missing_ok=True)
                if there:
                    self.save(*there)
                before = self.files()
                self.assertEqual(self.ask(*saved, question, saved=saved),
                                 (None, f"Nothing was sent to Claude. {CHANGED}"))
                self.assertEqual((self.files(), self.requests, self.steps), (before, [], []))

    def test_a_question_sent_again_is_checked_too(self):
        self.save(QUESTION, REPLY)
        self.assertEqual(self.ask(QUESTION, saved=[QUESTION]), (None, f"Nothing was sent to Claude. {CHANGED}"))
        self.assertEqual((chats.read_chat(self.path), self.requests), ([QUESTION, REPLY], []))

    def test_a_pool_can_not_be_chat_json(self):
        self.file.write_text("1 Shock\n", encoding="utf-8")
        with self.assertRaises(SimError) as cm:
            matchups.count_cards(self.file, self.path)
        self.assertTrue(str(cm.exception).startswith("chat.json can't be a pool"))


class LockTest(ChatsTest):
    """Two windows of the app, with the same matchup."""
    BUSY = "Another window of the app is saving this matchup's chat. Try again in a moment."

    def test_two_windows_never_replace_each_others_messages(self):
        at_replace, refused, go = threading.Event(), threading.Event(), threading.Event()
        replace, results = os.replace, {}

        def slow_replace(*args):
            if not at_replace.is_set():  # only the first window's first one
                at_replace.set()
                go.wait(30)
            replace(*args)

        def sleep(seconds):  # on every system, locked() does this only when another window has the lock
            refused.set()
            time.sleep(seconds)

        def window(name, question):
            results[name] = self.ask(question, saved=[])
        first, second = (threading.Thread(target=window, args=args) for args in (("A", QUESTION), ("B", NEXT)))
        with mock.patch.object(os, "replace", slow_replace), mock.patch.object(chats, "LOCK_WAIT", 30), \
                mock.patch.object(chats, "time", mock.Mock(wraps=time, sleep=sleep)):
            first.start()
            self.assertTrue(at_replace.wait(30))
            second.start()
            overlapped = refused.wait(10)
            go.set()  # also if they didn't, or the first would go on waiting
            first.join(30)
            second.join(30)
        self.assertEqual(results, {"A": (REPLY["text"], ""), "B": (None, f"Nothing was sent to Claude. {CHANGED}")})
        self.assertEqual([body["messages"][0]["content"] for _, body, _ in self.requests], [QUESTION["text"]])
        self.assertEqual(chats.read_chat(self.path), [QUESTION, REPLY])
        self.assertTrue(overlapped, "the second window never met the first one's lock")

    def test_another_windows_lock_is_waited_for_only_briefly(self):
        self.save(QUESTION, REPLY)
        before = self.files()
        with mock.patch.object(chats, "LOCK_WAIT", 0.1), chats.locked(self.path):
            self.assertEqual(self.ask(QUESTION, REPLY, NEXT), (None, f"Nothing was sent to Claude. {self.BUSY}"))
        self.assertEqual((self.files(), self.requests), (before, []))

    def test_a_reply_that_meets_a_lock_is_still_shown(self):
        with contextlib.ExitStack() as other, mock.patch.object(chats, "LOCK_WAIT", 0.1):
            def answer():
                other.enter_context(chats.locked(self.path))  # it's free during a request
                return {"content": [{"type": "text", "text": REPLY["text"]}]}
            self.answer = answer
            self.assertEqual(self.ask(QUESTION), (REPLY["text"], self.BUSY))
        self.assertEqual(chats.read_chat(self.path), [QUESTION])

    def test_the_lock_works_between_processes_and_ends_with_an_app_that_dies(self):
        app = ("import os, sys\nfrom pathlib import Path\nfrom desktop import chats\n"
               "with chats.locked(Path(sys.argv[1])):\n    print('locked', flush=True)\n    input()\n    os._exit(1)")
        with subprocess.Popen([sys.executable, "-c", app, str(self.path)], cwd=ROOT, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as other:
            self.assertEqual(other.stdout.readline(), "locked\n")
            with mock.patch.object(chats, "LOCK_WAIT", 0.1):
                self.assertEqual(self.ask(QUESTION), (None, f"Nothing was sent to Claude. {self.BUSY}"))
            other.communicate("\n", timeout=30)
        self.assertEqual(self.ask(QUESTION), (REPLY["text"], ""))

    def test_the_lock_never_writes_to_a_link_or_a_file_that_is_there(self):
        lock, target = self.path / "chat.lock", self.path.parent / "mine.txt"
        self.make_link(target, "chat.lock")
        for content in (None, b"mine"):  # first its target isn't there
            if content:
                target.write_bytes(content)
            self.assertEqual(self.ask(QUESTION), (None, "Nothing was sent to Claude. This matchup's chat.lock is a "
                                                        "link. Move or rename it."))
            self.assertEqual(target.read_bytes() if target.exists() else None, content)
        lock.unlink()
        lock.write_bytes(b"mine")
        self.assertEqual(self.ask(QUESTION), (REPLY["text"], ""))
        self.assertEqual(lock.read_bytes(), b"mine")

    def test_without_a_lock_nothing_is_sent(self):
        (self.path / "chat.lock").mkdir()
        reply, error = self.ask(QUESTION)
        self.assertIn("Nothing was sent to Claude. Can't open chat.lock: ", error)
        self.assertEqual((reply, self.file.exists(), self.requests), (None, False, []))


class AskTest(ChatsTest):
    def test_claude_gets_the_pools_the_decks_and_the_whole_chat(self):
        self.assertEqual(self.ask(QUESTION, REPLY, NEXT), (REPLY["text"], ""))
        (url, body, headers), = self.requests
        self.assertEqual(url, sealed_sim.ANTHROPIC_URL)
        self.assertEqual(body["model"], "model")
        self.assertEqual(body["messages"], [{"role": "user", "content": QUESTION["text"]},
                                            {"role": "assistant", "content": REPLY["text"]},
                                            {"role": "user", "content": NEXT["text"]}])
        system, = body["system"]
        for part in (sealed_sim.CHAT_ROLE, "2x Serra Angel | {W} |", "2x Shock | {W} |", "Deep in white.",
                     "## Me1 Flyers (W)\nFlyers wins.\nMain deck:\n2 Serra Angel\n38 Plains\n"
                     "Sideboard notes: Bring in Pacifism.", "Burn wins.\nMain deck:\n40 Mountain", "40 Swamp"):
            self.assertIn(part, system["text"])
        self.assertNotIn(".dck", system["text"])
        self.assertEqual(headers["x-api-key"], FAKE_KEY)
        self.assertNotIn(FAKE_KEY, json.dumps(body))

    def test_the_question_is_saved_before_the_request_and_the_reply_after_it(self):
        during = []

        def answer():
            during.append((chats.read_chat(self.path), list(self.steps)))
            return {"content": [{"type": "text", "text": REPLY["text"]}]}
        self.answer = answer
        self.ask(QUESTION)
        self.assertEqual(during, [([QUESTION], ["saved"])])
        self.assertEqual(chats.read_chat(self.path), [QUESTION, REPLY])
        self.assertNotIn(FAKE_KEY.encode(), b"".join(self.files().values()))

    def test_each_question_gets_the_files_as_they_are_now(self):
        self.ask(QUESTION)
        (self.path / "decks" / "me1_Flyers.dck").write_text("[Main]\n3 New Card|M21\n", encoding="utf-8")
        plan = json.loads((self.path / "plan.json").read_bytes())
        (self.path / "plan.json").write_text(json.dumps(plan | {"analysis": "Edited."}), encoding="utf-8")
        self.ask(QUESTION, REPLY, NEXT)
        text = self.requests[-1][1]["system"][0]["text"]
        self.assertIn("Main deck:\n3 New Card\nSideboard notes:", text)
        self.assertIn("=== ANALYSIS ===\nEdited.\n", text)

    def test_a_plan_without_notes_or_odds_still_works(self):
        (self.path / "plan.json").write_text(json.dumps(
            {"mine": [], "theirs": [{"label": "Opp1", "file": "opp1_Burn.dck"}]}), encoding="utf-8")
        self.assertEqual(self.ask(QUESTION), (REPLY["text"], ""))
        self.assertIn("## Opp1 () - likelihood 0%\n\nMain deck:\n40 Mountain", self.requests[0][1]["system"][0]["text"])

    def test_a_question_without_a_reply_can_be_sent_again_or_followed_by_another(self):
        self.answer = mock.Mock(side_effect=sealed_sim.urllib.error.URLError("no route"))
        reply, error = self.ask(QUESTION)
        self.assertEqual((reply, error), (None, "Couldn't reach the Claude API (no route); check your connection and "
                                                "try again."))
        self.assertEqual(chats.read_chat(self.path), [QUESTION])
        self.answer = lambda: {"content": [{"type": "text", "text": REPLY["text"]}]}
        self.assertEqual(self.ask(QUESTION), (REPLY["text"], ""))
        self.assertEqual(self.sent(), [{"role": "user", "content": QUESTION["text"]}])  # no second copy
        self.assertEqual(chats.read_chat(self.path), [QUESTION, REPLY])
        self.ask(QUESTION, REPLY, NEXT, QUESTION)
        self.assertEqual([message["content"] for message in self.sent()[2:]], [NEXT["text"], QUESTION["text"]])

    def test_an_api_error_is_shown_without_its_json(self):
        body = {"type": "error", "error": {"type": "invalid_request_error", "message": "Your credit is too low."}}
        part = json.dumps(body)[:60]
        for content, message in ((json.dumps(body), "Your credit is too low."), ("<html>", "<html>"), (part, part),
                                 ('{"a": 1}', '{"a": 1}'), ("[]", "[]")):
            with self.subTest(content):
                self.answer = mock.Mock(side_effect=lambda: self.http_error(400, content))
                self.assertEqual(self.ask(QUESTION), (None, f"Claude API error 400: {message}"))

    def http_error(self, code, content):
        error = sealed_sim.urllib.error.HTTPError(sealed_sim.ANTHROPIC_URL, code, "x", {}, io.BytesIO(content.encode()))
        self.addCleanup(error.close)
        raise error

    def test_an_empty_reply_is_a_failure(self):
        for content in ([], [{"type": "text", "text": " \n"}], [{"type": "thinking", "thinking": "Hm."}]):
            self.answer = lambda: {"content": content}
            self.assertEqual(self.ask(QUESTION), (None, "Claude's reply was empty."))
            self.assertEqual(chats.read_chat(self.path), [QUESTION])

    def test_nothing_is_saved_or_sent_if_a_file_cannot_be_read(self):
        pools, plan, deck = (self.path / name for name in ("pools.json", "plan.json", "decks/opp1_Burn.dck"))
        card = {"qty": 2, "card": {"name": "Shock"}}  # without its text
        part = {pools: "pools.json is missing or damaged", plan: "plan.json is missing or damaged",
                deck: "Can't open opp1_Burn.dck: "}
        for file, content in ((pools, None), (pools, "{"), (pools, "[]"), (pools, '{"mine": {}}'),
                              (pools, json.dumps({"mine": {"Shock": card}, "theirs": {}})),
                              (pools, json.dumps({"mine": pool("Shock"), "theirs": {"Shock": 1}})),
                              (plan, None), (plan, "{"), (deck, None)):
            with self.subTest(file.name, content=content):
                saved = file.read_bytes()
                file.unlink() if content is None else file.write_text(content, encoding="utf-8")
                before = self.files()
                reply, error = self.ask(QUESTION)
                self.assertIn(part[file], error)
                self.assertTrue(error.startswith("Nothing was sent to Claude. "), error)
                self.assertEqual((reply, self.files(), self.requests, self.steps), (None, before, [], []))
                file.write_bytes(saved)

    def test_nothing_is_sent_if_the_question_cannot_be_saved(self):
        self.save(QUESTION, REPLY)
        before = self.files()
        with mock.patch.object(os, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            reply, error = self.ask(QUESTION, REPLY, NEXT)
        self.assertEqual((reply, error), (None, "Nothing was sent to Claude. Can't open chat.json: No space left on "
                                                "device."))
        self.assertEqual((self.files(), self.requests, self.steps), (before, [], []))

    def test_a_reply_that_cannot_be_saved_is_still_shown(self):
        def full():
            full_disk = mock.patch.object(os, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device"))
            full_disk.start()
            self.addCleanup(full_disk.stop)

        def changed():
            self.save(QUESTION, {"role": "assistant", "text": "Another answer."})

        def damaged():
            self.file.write_text("{", encoding="utf-8")
        for happens, part in ((changed, CHANGED), (self.file.unlink, CHANGED),
                              (damaged, "This matchup's chat.json is damaged"), (full, "No space left on device")):
            with self.subTest(part):
                self.file.unlink(missing_ok=True)
                after = {}

                def answer():
                    happens()
                    after.update(self.files())
                    return {"content": [{"type": "text", "text": REPLY["text"]}]}
                self.answer = answer
                reply, error = self.ask(QUESTION)
                self.assertEqual(reply, REPLY["text"])
                self.assertIn(part, error)
                self.assertEqual(self.files(), after)

    def test_a_chat_moved_away_during_a_request_never_comes_back(self):
        self.save(QUESTION, REPLY)

        def answer():
            self.file.rename(self.path / "old.json")
            return {"content": [{"type": "text", "text": "Nothing."}]}
        self.answer = answer
        self.assertEqual(self.ask(QUESTION, REPLY, NEXT), ("Nothing.", CHANGED))
        self.assertFalse(self.file.exists())
        self.answer = lambda: {"content": [{"type": "text", "text": REPLY["text"]}]}
        self.assertEqual(self.ask(QUESTION), (REPLY["text"], ""))
        self.assertEqual(self.sent(), [{"role": "user", "content": QUESTION["text"]}])
        self.assertEqual(chats.read_chat(self.path), [QUESTION, REPLY])

    def test_without_the_key_nothing_is_saved_or_sent(self):
        os.environ.pop("ANTHROPIC_API_KEY")  # setUp's patch puts the environment back
        before = self.files()
        self.assertEqual(self.ask(QUESTION), (None, "Nothing was sent to Claude. ANTHROPIC_API_KEY is not set. Set it, "
                                                    "then restart the app."))
        self.assertEqual((self.files(), self.requests), (before, []))

    def test_a_key_typed_into_a_question_is_taken_out(self):
        self.assertEqual(chats.clean_question(f" Is {FAKE_KEY} my key?\n\nNo?\n"), "Is [removed] my key?\n\nNo?")
        for key in ("", " "):
            with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": key}):
                self.assertEqual(chats.clean_question(" a b "), "a b")

    def test_a_key_in_the_matchups_files_is_never_sent_or_saved_again(self):
        plan = json.loads((self.path / "plan.json").read_bytes())
        plan["analysis"] = f"Analysis {FAKE_KEY}."
        plan["mine"][0] |= {"sideboard_notes": f"Notes {FAKE_KEY}.", "plan": f"Plan {FAKE_KEY}."}
        (self.path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        (self.path / "pools.json").write_text(json.dumps({"mine": pool(f"Pool {FAKE_KEY}"), "theirs": {}}),
                                              encoding="utf-8")
        (self.path / "decks" / "me1_Flyers.dck").write_text(f"[Main]\n3 Card {FAKE_KEY}\n", encoding="utf-8")
        self.save({"role": "user", "text": f"Old {FAKE_KEY}?"}, {"role": "assistant", "text": f"Reply {FAKE_KEY}."})
        old = chats.read_chat(self.path)
        self.assertEqual([message["text"] for message in old], ["Old [removed]?", "Reply [removed]."])
        self.assertEqual(self.ask(*old, NEXT), (REPLY["text"], ""))
        (_, body, headers), = self.requests
        for part in ("Analysis", "Notes", "Plan", "2x Pool", "3 Card"):
            self.assertIn(f"{part} [removed]", body["system"][0]["text"])
        self.assertEqual([message["content"] for message in body["messages"]],
                         ["Old [removed]?", "Reply [removed].", NEXT["text"]])
        self.assertEqual((FAKE_KEY in json.dumps(body), headers["x-api-key"]), (False, FAKE_KEY))
        self.assertNotIn(FAKE_KEY, self.file.read_text(encoding="utf-8"))

    def test_a_key_in_a_reply_is_taken_out_before_it_is_shown_or_saved(self):
        self.answer = lambda: {"content": [{"type": "text", "text": f"It's {FAKE_KEY[:9]}"},
                                           {"type": "text", "text": f"{FAKE_KEY[9:]}."}]}
        self.assertEqual(self.ask(QUESTION), ("It's [removed].", ""))
        self.assertEqual(json.loads(self.file.read_bytes())["messages"][1]["text"], "It's [removed].")

    def test_a_key_in_an_error_is_taken_out(self):
        escaped = FAKE_KEY.replace("-", "\\u002d")
        for content in (json.dumps({"error": {"message": f"Bad {FAKE_KEY}."}}), f"Bad {FAKE_KEY}.",
                        f'{{"error": {{"message": "Bad {escaped}."}}}}'):
            with self.subTest(content):
                self.answer = lambda: self.http_error(400, content)
                self.assertEqual(self.ask(QUESTION), (None, "Claude API error 400: Bad [removed]."))
        plan = json.loads((self.path / "plan.json").read_bytes())
        plan["mine"][0]["file"] = f"../{FAKE_KEY}"
        (self.path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        reply, error = self.ask(QUESTION)
        self.assertIn("The deck file '../[removed]' isn't in this matchup's decks folder.", error)


if __name__ == "__main__":
    unittest.main()
