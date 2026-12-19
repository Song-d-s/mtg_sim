"""Tests for a matchup's chat: what Claude gets and what chat.json holds. They run on plain Python, in throwaway folders.

Claude's replies are stubbed, so nothing here can reach the network.
"""
import errno
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sealed_sim  # noqa: E402
from desktop import chats, matchups  # noqa: E402
from sealed_sim import SimError  # noqa: E402

FAKE_KEY = "sk-ant-fake-key-for-tests"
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

    def ask(self, *messages):
        """(the reply, what went wrong) as the app shows them."""
        try:
            return chats.ask(self.path, list(messages), "model", lambda step, _: self.steps.append(step))
        except Exception as error:
            return None, matchups.explain(error)

    def sent(self):
        """The messages of the last request."""
        return self.requests[-1][1]["messages"]

    def files(self):
        return {str(file.relative_to(self.path)): file.read_bytes() for file in self.path.rglob("*") if file.is_file()}

    def save(self, *messages):
        self.file.write_text(json.dumps({"messages": messages}), encoding="utf-8")

    def make_link(self, target):
        try:
            self.file.symlink_to(target)
        except OSError:
            self.skipTest("This user can't make links")


class FileTest(ChatsTest):
    def test_no_chat_json_is_an_empty_chat(self):
        self.assertEqual(chats.read_chat(self.path), [])

    def test_what_is_saved_is_read_back(self):
        messages = [QUESTION, REPLY, {"role": "user", "text": "Æther?\n\u2028\U0001f600 <b>\"quoted\"</b> \ud800"}]
        chats.save_chat(self.path, messages)
        self.assertEqual(chats.read_chat(self.path), messages)
        self.assertEqual(json.loads(self.file.read_bytes()), {"messages": messages})
        chats.save_chat(self.path, [*messages, REPLY])
        self.assertEqual(chats.read_chat(self.path), [*messages, REPLY])
        self.assertEqual([file.name for file in self.path.glob("chat*")], ["chat.json"])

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

    def test_messages_from_elsewhere_are_never_replaced(self):
        self.save(QUESTION, REPLY, NEXT)
        before = self.files()
        for messages in ([QUESTION], [QUESTION, NEXT], [NEXT]):
            reply, error = self.ask(*messages)
            self.assertIn("chat.json has messages that aren't on this page", error)
            self.assertEqual((reply, self.files(), self.requests), (None, before, []))

    def test_a_pool_can_not_be_chat_json(self):
        self.file.write_text("1 Shock\n", encoding="utf-8")
        with self.assertRaises(SimError) as cm:
            matchups.count_cards(self.file, self.path)
        self.assertTrue(str(cm.exception).startswith("chat.json can't be a pool"))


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
        for happens, part in ((changed, "chat.json has messages that aren't on this page"),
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


if __name__ == "__main__":
    unittest.main()
