"""Tests for the desktop app's chat panel, offscreen, on throwaway settings and folders. Skipped without PySide6.

A fake Claude answers each request when the test says so, so nothing here can reach the network.
"""
import errno
import json
import os
import queue
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_desktop_matchups as screens  # noqa: E402  (first: it skips without PySide6, and sets Qt to offscreen)
from test_chats import CHANGED, FAKE_KEY, NEXT, QUESTION, REPLY, make_matchup  # noqa: E402
from test_desktop_look import contrast, rgb  # noqa: E402

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QTextCursor, QTextDocument  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QProgressBar, QPushButton, QTextEdit, QWidget  # noqa: E402

import sealed_sim  # noqa: E402
from desktop import chat_panel, look, matchups  # noqa: E402
from sealed_sim import SimError  # noqa: E402

Key = Qt.Key
setUpModule = screens.setUpModule
HINT = "Ask why a card is in or out, how a deck wins, how to play it, or what to bring in after game 1."
UNSAVED = "\nThe app tries to save it again with your next question. Copy the reply if you want to keep it."
LOST_REPLY = ["This reply isn't saved", f"{CHANGED} So the reply isn't in the chat above. Copy it if you want to keep "
                                        "it: it stays here only until you close the app."]
NOT_SENT = ["This question wasn't sent", f"{CHANGED} To ask the question in the chat above, copy it and send it. It "
                                         "stays here only until you close the app."]


class FakeClaude:
    """Stands in for sealed_sim.http_json. Each request waits on its own thread for the test's next answer."""

    def __init__(self):
        self.requests, self.answers = [], queue.Queue()

    def __call__(self, url, payload=None, headers=None, timeout=60):
        self.requests.append(payload)
        answer = self.answers.get(timeout=30)
        if isinstance(answer, Exception):
            raise answer
        return {"content": [{"type": "text", "text": answer}]}

    def asked(self):
        """The messages of each request."""
        return [[message["content"] for message in request["messages"]] for request in self.requests]


class ChatTest(screens.ScreensTest):
    def setUp(self):
        super().setUp()
        self.claude = FakeClaude()
        for p in (mock.patch.object(sealed_sim, "http_json", self.claude),
                  mock.patch.object(sealed_sim, "time", mock.Mock())):  # its sleeps
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.end_requests)

    def close(self, window):
        super().close(window)
        window.deleteLater()  # or its many widgets would get every later test's stylesheet and fonts

    def end_requests(self):
        """No request may outlive its test: the next one's fake would answer it."""
        for chat in self.window.chats.chats.values():
            if chat.request:
                self.claude.answers.put(SimError("The test is over."))
        self.end_waiting()

    def matchup(self, *messages, name="Week 6"):
        """A matchup with decks and, if there are messages, a chat."""
        path = make_matchup(self.folder / name)
        if messages:
            self.save(path, *messages)
        return path

    def save(self, path, *messages):
        (path / "chat.json").write_text(json.dumps({"messages": messages}), encoding="utf-8")

    def saved(self, path):
        return json.loads((path / "chat.json").read_text(encoding="utf-8"))["messages"]

    def open_chat(self, *messages):
        """The chat panel of a new matchup in a new window."""
        self.path = self.matchup(*messages)
        self.open()
        self.open_row()
        self.window.resize(1280, 760)  # at first it's no larger than the screen, and here that's small
        self.settle()
        return self.chat

    @property
    def chat(self):
        return self.window.page.chat

    def settle(self):
        """Let Qt show and place what is new, and delete what is gone. One round of it can ask for the next."""
        for _ in range(5):
            QApplication.processEvents()
            QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)  # only app.exec() does this itself

    def shown(self):
        """What the history says from top to bottom: messages, other texts, and buttons."""
        self.settle()
        found, history = [], self.chat.history.widget()
        for widget in history.findChildren(QWidget):
            if widget.isVisible() and isinstance(widget, (chat_panel.Message, QLabel, QPushButton)):
                text = widget.toPlainText() if isinstance(widget, chat_panel.Message) else widget.text()
                found += [(widget.mapTo(history, QPoint(0, 0)).y(), text)] if text else []
        return [text for _, text in sorted(found, key=lambda place: place[0])]

    def message(self, which=-1):
        return [m for m in self.chat.history.widget().findChildren(chat_panel.Message) if m.isVisible()][which]

    def button(self):
        """Try again, or None."""
        return next((b for b in self.chat.history.widget().findChildren(QPushButton) if b.isVisible()), None)

    def type(self, text):
        self.chat.question.setFocus()
        QTest.keyClicks(self.chat.question, text)

    def ask(self, text):
        """Type a question, send it, and wait until Claude has it."""
        before = len(self.claude.requests)
        self.type(text)
        QTest.keyClick(self.chat.question, Key.Key_Return)
        self.wait(lambda: len(self.claude.requests) > before)

    def answer(self, answer):
        """Let Claude answer, and wait until the app has it."""
        self.claude.answers.put(answer)
        self.end_waiting()

    def end_waiting(self):
        self.wait(lambda: not any(chat.request for chat in self.window.chats.chats.values()))
        self.settle()


class StatesTest(ChatTest):
    def assert_off(self, *shown):
        self.assertEqual(self.shown(), list(shown))
        self.assertEqual((self.chat.question.isEnabled(), self.chat.send_button.isEnabled()), (False, False))

    def test_the_chat_starts_once_the_decks_are_built(self):
        path = self.folder / "Week 6"
        path.mkdir()
        matchups.save_setup(path, my_pool=str(self.mine), opponent_pool=str(self.opp), notes="")
        self.save(path, QUESTION)
        self.open()
        page = self.open_row()
        self.assert_off("You can chat once the decks are built.")
        page.build_button.click()
        self.assert_off("You can chat once the decks are built.")
        self.build.finish()
        self.end_build()
        self.assertIn(QUESTION["text"], self.shown())
        self.assertTrue(self.chat.question.isEnabled())
        self.assertEqual(self.saved(path), [QUESTION])

    def test_an_empty_chat_says_what_to_ask_and_sends_only_a_question(self):
        self.open_chat()
        self.assertEqual(self.shown(), [HINT])
        self.assertFalse(self.chat.send_button.isEnabled())
        self.type(" ")
        QTest.keyClick(self.chat.question, Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertFalse(self.chat.send_button.isEnabled())
        QTest.keyClick(self.chat.question, Key.Key_Return)
        self.type("x")
        self.assertTrue(self.chat.send_button.isEnabled())
        self.assertEqual((self.shown(), self.claude.requests), ([HINT], []))
        self.assertFalse((self.path / "chat.json").exists())

    def test_a_damaged_chat_turns_it_off_until_the_file_is_moved(self):
        self.path = self.matchup()
        (self.path / "chat.json").write_text("{", encoding="utf-8")
        self.open()
        self.open_row()
        self.assert_off("The chat is off", "This matchup's chat.json is damaged or isn't a chat of this app. Move or "
                                           "rename it, then open the matchup again to chat.")
        self.assertEqual((self.path / "chat.json").read_text(encoding="utf-8"), "{")
        (self.path / "chat.json").rename(self.path / "old.json")
        self.window.page.back_button.click()
        self.open_row()
        self.assertEqual(self.shown(), [HINT])
        self.ask("Why?")
        self.answer("Because.")
        self.assertEqual(len(self.saved(self.path)), 2)

    def test_without_the_key_the_chat_shows_but_sends_nothing(self):
        self.without_key()
        self.open_chat(QUESTION, REPLY, NEXT)
        self.assertEqual(self.shown(), [QUESTION["text"], "Claude", "It's cheap removal.", NEXT["text"], "No reply",
                                        "Try again"])
        self.assertIn("ANTHROPIC_API_KEY is not set\nChatting needs it. Set it, then restart the app.",
                      screens.texts(self.chat))
        self.assertEqual([widget.isEnabled() for widget in (self.chat.question, self.chat.send_button, self.button())],
                         [False] * 3)

    def test_with_the_key_there_is_no_notice(self):
        self.open_chat()
        self.assertFalse(any("ANTHROPIC_API_KEY" in text for text in screens.texts(self.window)))


class TalkTest(ChatTest):
    def test_a_question_and_its_reply(self):
        self.settings().setValue("model", "claude-sonnet-5-5")
        self.open_chat()
        self.ask("Why is <b>Pacifism</b> in?")
        question = "Why is <b>Pacifism</b> in?"
        self.assertEqual(self.shown(), [question, "Claude is replying"])
        bar, = self.chat.findChildren(QProgressBar)
        self.assertEqual((bar.maximum(), screens.spoken(bar)), (0, "Claude is replying"))
        self.assertEqual((self.chat.question.toPlainText(), self.chat.send_button.isEnabled()), ("", False))
        self.assertIs(QApplication.focusWidget(), self.chat.question)
        self.assertEqual(self.saved(self.path), [{"role": "user", "text": question}])
        self.assertIn("Claude is replying", self.announced())
        self.answer("It's **cheap** removal.")
        self.assertEqual(self.shown(), [question, "Claude", "It's cheap removal."])
        self.assertIn("Claude replied: It's cheap removal.", self.announced())
        self.assertEqual(self.claude.requests[0]["model"], "claude-sonnet-5-5")
        self.assertIn("2 Serra Angel", self.claude.requests[0]["system"][0]["text"])
        self.ask("And game 2?")
        self.assertEqual(self.claude.asked()[1], [question, "It's **cheap** removal.", "And game 2?"])
        self.answer("Same.")
        self.assertNotIn(FAKE_KEY, (self.path / "chat.json").read_text(encoding="utf-8"))

    def test_shift_enter_starts_a_new_line_and_the_button_sends(self):
        self.open_chat()
        self.type("One")
        QTest.keyClick(self.chat.question, Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.type("two")
        self.assertEqual(self.claude.requests, [])
        for _ in range(2):  # a double click
            QTest.mouseClick(self.chat.send_button, Qt.MouseButton.LeftButton)
        self.wait(lambda: self.claude.requests)
        self.assertIs(QApplication.focusWidget(), self.chat.question)
        self.assertEqual(self.claude.asked(), [["One\ntwo"]])

    def test_only_one_question_at_a_time(self):
        self.open_chat()
        self.ask("One")
        self.type("Two")  # already typing the next one is fine
        self.assertFalse(self.chat.send_button.isEnabled())
        QTest.keyClick(self.chat.question, Key.Key_Return)
        self.chat.send_button.click()
        self.assertEqual(self.chat.question.toPlainText(), "Two")
        self.answer("1")
        self.assertEqual((self.chat.question.toPlainText(), self.claude.asked()), ("Two", [["One"]]))
        self.assertTrue(self.chat.send_button.isEnabled())

    def test_a_failed_reply_can_be_asked_for_again(self):
        self.open_chat()
        self.ask("Why?")
        self.answer(SimError("Claude API error 529: Overloaded"))
        self.assertEqual(self.shown(), ["Why?", "No reply", "Claude API error 529: Overloaded", "Try again"])
        self.assertIn("No reply\nClaude API error 529: Overloaded", self.announced())
        again = self.button()
        start = chat_panel.Task.start
        with mock.patch.object(chat_panel.Task, "start", autospec=True, side_effect=start) as started:
            again.click()
            again.click()  # a double click: the button is still there until Qt deletes it
        self.assertEqual(started.call_count, 1)
        self.assertEqual(self.shown(), ["Why?", "Claude is replying"])
        self.assertIs(QApplication.focusWidget(), self.chat.question)
        self.answer("Because.")
        self.assertEqual(self.shown(), ["Why?", "Claude", "Because."])
        self.assertEqual(self.claude.asked(), [["Why?"], ["Why?"]])
        self.assertEqual([message["text"] for message in self.saved(self.path)], ["Why?", "Because."])

    def test_another_question_can_follow_one_without_a_reply(self):
        self.open_chat()
        self.ask("Why?")
        self.answer("  ")
        self.assertEqual(self.shown(), ["Why?", "No reply", "Claude's reply was empty.", "Try again"])
        self.ask("How?")
        self.assertEqual(self.shown(), ["Why?", "How?", "Claude is replying"])
        self.answer("So.")
        self.assertEqual(self.claude.asked(), [["Why?"], ["Why?", "How?"]])

    def test_an_unexpected_error_never_shows_the_key(self):
        self.open_chat()
        self.ask("Why?")
        with mock.patch("traceback.print_tb"):
            self.answer(ValueError(f"Invalid header value b'{FAKE_KEY}'"))
        self.assertEqual(self.shown()[1:], ["No reply", "Something unexpected went wrong (ValueError).", "Try again"])
        self.assertNotIn(FAKE_KEY, "".join(self.announced()))

    def test_a_key_from_anywhere_is_never_shown_sent_or_saved(self):
        path = self.matchup({"role": "user", "text": f"Old {FAKE_KEY}?"}, REPLY)
        plan = json.loads((path / "plan.json").read_bytes())
        plan["mine"][0]["sideboard_notes"] = f"Notes {FAKE_KEY}."
        (path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        self.path = path
        self.open()
        self.open_row()
        self.ask("One?")
        self.answer(f"Reply {FAKE_KEY}.")
        self.ask("Two?")
        self.answer(SimError("Claude API error 400: " + json.dumps({"error": {"message": f"Bad {FAKE_KEY}."}})))
        shown = ["Old [removed]?", "Claude", "It's cheap removal.", "One?", "Claude", "Reply [removed].", "Two?",
                 "No reply", "Claude API error 400: Bad [removed].", "Try again"]
        self.assertEqual(self.shown(), shown)
        self.window.close()
        self.open()
        self.open_row()
        self.assertEqual(self.shown(), shown[:8] + shown[9:])
        self.button().click()
        self.wait(lambda: len(self.claude.requests) > 2)
        self.assertIn("Notes [removed].", self.claude.requests[2]["system"][0]["text"])
        for text in (json.dumps(self.claude.requests), (path / "chat.json").read_text(encoding="utf-8"),
                     *self.announced()):
            self.assertNotIn(FAKE_KEY, text)

    def test_a_key_typed_into_a_question_goes_nowhere(self):
        self.open_chat()
        self.ask(f"Is {FAKE_KEY} right?")
        self.assertEqual((self.shown()[0], self.claude.asked()), ("Is [removed] right?", [["Is [removed] right?"]]))
        self.assertEqual(self.saved(self.path), [{"role": "user", "text": "Is [removed] right?"}])


class KeptTest(ChatTest):
    """What stays when the page or the app closes, or a file can't be saved."""

    def back(self):
        """Go to the list and open the matchup again."""
        self.window.page.back_button.click()
        self.assertIsNone(self.window.page)
        self.open_row()

    def full_disk(self):
        full = mock.patch.object(os, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device"))
        full.start()
        return full

    def test_another_start_of_the_app_shows_the_same_conversation(self):
        self.open_chat()
        for question, answer in (("Why?", "*Because*."), ("How?", "1. a\n2. b")):
            self.ask(question)
            self.answer(answer)
        shown = self.shown()
        self.window.close()
        self.open()
        self.open_row()
        self.assertEqual(self.shown(), shown)
        self.ask("And?")
        self.assertEqual(self.claude.asked()[-1], ["Why?", "*Because*.", "How?", "1. a\n2. b", "And?"])

    def test_a_question_left_without_a_reply_can_be_sent_again_after_a_restart(self):
        self.open_chat(QUESTION, REPLY, NEXT)
        self.assertEqual(self.shown()[-3:], [NEXT["text"], "No reply", "Try again"])
        self.button().click()
        self.wait(lambda: self.claude.requests)
        self.answer("Pacifism.")
        self.assertEqual(self.claude.asked(), [[QUESTION["text"], REPLY["text"], NEXT["text"]]])
        self.assertEqual(self.saved(self.path),
                         [QUESTION, REPLY, NEXT, {"role": "assistant", "text": "Pacifism."}])

    def test_a_request_goes_on_when_its_page_closes(self):
        other = self.matchup(name="Week 7")
        self.open_chat()
        os.utime(other / "plan.json", (1, 1))  # the second row
        self.window.page.back_button.click()
        self.open_row()
        self.ask("Why?")
        self.back()
        self.assertEqual(self.shown(), ["Why?", "Claude is replying"])  # never Try again: that would be paid twice
        self.type("More")
        self.assertFalse(self.chat.send_button.isEnabled())
        self.window.page.back_button.click()
        self.open_row(1)
        self.assertEqual((self.window.page.path, self.shown()), (other, [HINT]))
        self.ask("Other?")  # another matchup has its own chat
        self.window.page.back_button.click()
        self.answer("Because.")
        self.assertIsNone(self.window.page)
        for row, path in enumerate((self.path, other)):
            self.assertEqual(len(self.saved(path)), 2)
            self.open_row(row)
            self.assertEqual(self.shown()[1:], ["Claude", "Because."])
            self.window.page.back_button.click()

    def answer(self, answer):
        """The same answer for every request that waits."""
        for chat in self.window.chats.chats.values():
            if chat.request:
                self.claude.answers.put(answer)
        self.end_waiting()

    def test_the_reason_stays_when_the_page_closes(self):
        self.open_chat()
        self.ask("Why?")
        self.window.page.back_button.click()
        self.answer(SimError("Claude API error 529: Overloaded"))
        self.open_row()
        self.assertEqual(self.shown(), ["Why?", "No reply", "Claude API error 529: Overloaded", "Try again"])

    def test_closing_the_app_never_asks_about_a_reply(self):
        self.open_chat()
        self.ask("Why?")
        self.window.close()
        self.assertFalse(self.window.isVisible())
        self.assertIsNone(QApplication.activeModalWidget())
        self.answer("Because.")  # harmless, and still saved
        self.assertEqual(len(self.saved(self.path)), 2)

    def test_a_question_that_cannot_be_saved_is_not_sent_and_not_lost(self):
        self.open_chat()
        full = self.full_disk()
        self.type("Why?")
        QTest.keyClick(self.chat.question, Key.Key_Return)
        self.end_waiting()
        shown = ["Why?", "No reply", "Nothing was sent to Claude. Can't open chat.json: No space left on device.",
                 "Try again"]
        self.assertEqual((self.shown(), self.claude.requests), (shown, []))
        self.back()
        self.assertEqual(self.shown(), shown)
        full.stop()
        self.button().click()
        self.wait(lambda: self.claude.requests)
        self.answer("Because.")
        self.assertEqual([message["text"] for message in self.saved(self.path)], ["Why?", "Because."])

    def test_a_reply_that_cannot_be_saved_is_shown_and_saved_with_the_next_question(self):
        self.open_chat()
        self.ask("Why?")
        full = self.full_disk()
        self.answer("Because.")
        shown = ["Why?", "Claude", "Because.", "This reply isn't saved",
                 "Can't open chat.json: No space left on device." + UNSAVED]
        self.assertEqual(self.shown(), shown)
        self.assertEqual(self.announced()[-1], "Claude replied: Because.\n" + "\n".join(shown[3:]))
        self.back()
        self.assertEqual(self.shown(), shown)
        full.stop()
        self.ask("How?")
        self.assertEqual(self.shown(), shown[:3] + ["How?", "Claude is replying"])
        self.assertEqual([message["text"] for message in self.saved(self.path)], ["Why?", "Because.", "How?"])

    def test_moving_chat_json_away_starts_a_new_chat(self):
        self.open_chat()
        for i, answer in enumerate(("Because.", SimError("Claude API error 529: Overloaded"))):
            self.ask("Why?")
            self.answer(answer)
            (self.path / "chat.json").rename(self.path / f"old {i}.json")
            self.back()
            self.assertEqual(self.shown(), [HINT])

    def test_moving_chat_json_away_during_a_request_starts_a_new_chat_and_keeps_the_reply(self):
        self.open_chat(QUESTION, REPLY)
        self.ask("Why?")
        self.window.page.back_button.click()
        (self.path / "chat.json").rename(self.path / "old.json")
        self.answer("Because.")
        self.assertFalse((self.path / "chat.json").exists())
        self.open_row()
        apart = [*LOST_REPLY, "Why?", "Claude", "Because."]
        self.assertEqual(self.shown(), [HINT, *apart])
        self.ask("New?")
        self.assertEqual(self.shown(), ["New?", "Claude is replying", *apart])
        self.answer("Yes.")
        self.assertEqual(self.claude.asked()[1:], [["New?"]])
        self.assertEqual([message["text"] for message in self.saved(self.path)], ["New?", "Yes."])
        self.back()
        self.assertEqual(self.shown(), ["New?", "Claude", "Yes.", *apart])
        self.window.close()
        self.open()
        self.open_row()
        self.assertEqual(self.shown(), ["New?", "Claude", "Yes."])

    def test_moving_chat_json_away_after_a_reply_was_not_saved_starts_a_new_chat(self):
        self.open_chat()
        self.ask("Why?")
        full = self.full_disk()
        self.answer("Because.")
        full.stop()
        (self.path / "chat.json").rename(self.path / "old.json")
        self.back()
        self.assertEqual(self.shown(), [HINT, *LOST_REPLY, "Why?", "Claude", "Because."])
        self.ask("New?")
        self.assertEqual(self.claude.asked()[1:], [["New?"]])
        self.assertEqual(self.saved(self.path), [{"role": "user", "text": "New?"}])

    def test_a_reply_stays_when_another_window_went_on_with_the_chat(self):
        self.open_chat()
        self.ask("Why?")
        self.window.page.back_button.click()
        others = [{"role": "user", "text": "Why?"}, NEXT]
        self.save(self.path, *others)
        self.answer("Because.")
        for _ in range(2):
            self.open_row()
            self.assertEqual(self.shown(), ["Why?", NEXT["text"], "No reply", "Try again", *LOST_REPLY, "Why?",
                                            "Claude", "Because."])
            self.window.page.back_button.click()
        self.assertEqual((self.saved(self.path), self.claude.asked()), (others, [["Why?"]]))
        self.open_row()
        self.button().click()
        self.wait(lambda: len(self.claude.requests) > 1)
        self.answer("Pacifism.")
        self.assertEqual(self.claude.asked()[1:], [["Why?", NEXT["text"]]])
        self.assertEqual(self.saved(self.path), [*others, {"role": "assistant", "text": "Pacifism."}])

    def test_an_open_page_changes_to_the_files_chat_and_says_so(self):
        self.open_chat(QUESTION, REPLY)
        self.ask("Why?")
        self.save(self.path, NEXT)
        self.answer("Because.")
        shown = [NEXT["text"], "No reply", "Try again", *LOST_REPLY, "Why?", "Claude", "Because."]
        self.assertEqual(self.shown(), shown)
        self.assertEqual(self.announced()[-1], "\n".join(["Claude replied: Because.", *LOST_REPLY]))
        self.save(self.path, QUESTION, REPLY)
        self.type("How?")
        QTest.keyClick(self.chat.question, Key.Key_Return)
        self.end_waiting()
        self.assertEqual(self.shown(), [QUESTION["text"], "Claude", "It's cheap removal.", *shown[3:], *NOT_SENT,
                                        "How?"])
        self.assertEqual(self.announced()[-1], "\n".join(NOT_SENT))
        self.assertEqual((self.saved(self.path), len(self.claude.requests)), ([QUESTION, REPLY], 1))

    def test_a_reply_and_a_question_that_cannot_be_saved_are_both_kept(self):
        self.open_chat()
        self.ask("Why?")
        full = self.full_disk()
        self.answer("Because.")
        full.stop()
        self.save(self.path, NEXT)
        self.type("How?")
        QTest.keyClick(self.chat.question, Key.Key_Return)
        self.end_waiting()
        self.assertEqual(self.shown(), [NEXT["text"], "No reply", "Try again", *LOST_REPLY, "Why?", "Claude",
                                        "Because.", *NOT_SENT, "How?"])
        self.assertEqual((self.saved(self.path), len(self.claude.requests)), ([NEXT], 1))

    def test_an_error_stays_when_chat_json_is_moved_away_during_its_request(self):
        self.open_chat()
        self.ask("Why?")
        (self.path / "chat.json").unlink()
        self.answer(SimError("Claude API error 529: Overloaded"))
        self.assertEqual(self.shown(), ["No reply", "Claude API error 529: Overloaded"])
        self.assertIn("No reply\nClaude API error 529: Overloaded", self.announced())
        self.back()
        self.ask("New?")
        self.assertEqual(self.claude.asked()[1:], [["New?"]])

    def test_a_chat_json_damaged_during_a_request_hides_neither_the_wait_nor_the_reply(self):
        self.open_chat()
        self.ask("Why?")
        (self.path / "chat.json").write_text("{", encoding="utf-8")
        self.back()
        self.assertEqual(self.shown(), ["Why?", "Claude is replying"])
        self.answer("Because.")
        self.assertEqual(self.shown()[1:4], ["Claude", "Because.", "This reply isn't saved"])
        self.assertEqual((self.path / "chat.json").read_text(encoding="utf-8"), "{")
        self.back()
        self.assertEqual(self.shown()[0], "The chat is off")
        (self.path / "chat.json").rename(self.path / "old.json")
        self.back()  # and the app still has the reply
        self.assertEqual(self.shown(), [HINT, *LOST_REPLY, "Why?", "Claude", "Because."])

    def test_messages_from_another_window_stay_and_are_shown(self):
        self.open_chat(QUESTION)
        self.save(self.path, QUESTION, REPLY)
        self.button().click()
        self.end_waiting()
        messages, error = [QUESTION["text"], "Claude", "It's cheap removal."], f"Nothing was sent to Claude. {CHANGED}"
        self.assertEqual(self.shown(), [*messages, "No reply", error])
        self.assertEqual(self.announced()[-1], f"No reply\n{error}")
        self.assertEqual((self.saved(self.path), self.claude.requests), ([QUESTION, REPLY], []))
        self.ask("Why?")
        self.assertEqual(self.shown(), [*messages, "Why?", "Claude is replying"])


class MessageTest(ChatTest):
    """How Claude's replies are shown. They're untrusted: nothing in them may load or open anything."""
    NASTY = ("![local]({file}) ![url](<{url}>) ![](<{url}>) ![*odd* alt](<{file}>)\n\n"
             "![share](//host.invalid/share/x.png) ![back](\\\\\\\\host.invalid\\\\share\\\\x.png) "
             "![web](https://host.invalid/x.png) ![data](data:image/png;base64,iVBORw0KGgo=) &#xfffc;\n\n"
             "[![inner]({file})](https://host.invalid) [titled](https://host.invalid \"<img src='{url}'>\")\n\n"
             "<img src='{url}'><div style=\"background-image: url('{url}')\">\n\n"
             "| a |\n|---|\n| ![cell]({file}) [in a cell](file://host.invalid/x \"<img src='{url}'>\") |\n\n"
             "- ![item][ref]\n\n[ref]: {file} \"<img src='{url}'>\"\n\nhttps://host.invalid/auto")

    def reply(self, text):
        self.open_chat(QUESTION, {"role": "assistant", "text": text})
        return self.message()

    def formats(self, document):
        cursor = QTextCursor(document)
        for position in range(1, document.characterCount()):
            cursor.setPosition(position)
            yield cursor.charFormat()

    def test_a_reply_never_loads_or_opens_anything(self):
        picture = self.dir / "x.png"
        image = QImage(40, 40, QImage.Format.Format_RGB32)
        image.fill(QColor("#12fe34"))
        self.assertTrue(image.save(str(picture)))
        loaded = []

        class Document(QTextDocument):
            def loadResource(self, kind, url):
                loaded.append(url.toString())
                return super().loadResource(kind, url)
        text = self.NASTY.format(file=picture.as_posix(), url=picture.as_uri())
        with mock.patch.object(chat_panel, "QTextDocument", Document), \
                mock.patch("PySide6.QtGui.QDesktopServices.openUrl") as opened:
            message = self.reply(text)
            message.grab()
            for x in range(0, message.width(), 8):
                for y in range(0, message.height(), 8):
                    QTest.mouseClick(message.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(x, y))
                    self.assertEqual(message.anchorAt(QPoint(x, y)), "")
        self.assertIsInstance(message.document(), Document)
        self.assertEqual((loaded, opened.called), ([], False))
        for form in self.formats(message.document()):
            self.assertFalse(form.isImageFormat() or form.isAnchor() or form.anchorHref() or form.toolTip())
        shown = message.toPlainText()
        for part in ("local url ", "odd alt", "share back web data", "inner titled", "<img src=", "cell in a cell",
                     "item", "https://host.invalid/auto"):
            self.assertIn(part, shown)
        self.assertNotIn("\ufffc", shown)
        pixels = message.grab().toImage()
        self.assertNotIn("#12fe34", {pixels.pixelColor(x, y).name() for x in range(0, pixels.width(), 3)
                                     for y in range(0, pixels.height(), 3)})

    def test_markdown_is_formatted_and_html_is_not(self):
        message = self.reply("# Plan\n\nPlay **Serra Angel** and `x`.\n\n- <b>one</b>\n- &amp; two\n\n| a | b |\n"
                             "|---|---|\n| 1 | 2 |")
        self.assertEqual(message.toPlainText().split("\n"),
                         ["Plan", "Play Serra Angel and x.", "<b>one</b>", "& two", "a", "b", "1", "2", ""])
        bold = {message.document().characterAt(i) for i, form in enumerate(self.formats(message.document()))
                if form.fontWeight() > 500}
        self.assertLessEqual(set("SerraAngel"), bold)

    def test_dashes_at_the_start_hide_nothing(self):
        self.assertIn("title: x", self.reply("---\ntitle: x\n---\nbody").toPlainText())

    def test_a_question_is_plain_text(self):
        markup = "**a** <img src='x'> ![b](c.png) &amp; [d](e)\n# f"
        self.open_chat({"role": "user", "text": markup})
        self.assertEqual(self.message().toPlainText(), markup)

    def test_messages_can_be_selected_and_copied(self):
        self.open_chat(QUESTION, REPLY)
        clipboard = QApplication.clipboard()
        for which, text in ((0, QUESTION["text"]), (1, "It's cheap removal.")):
            message = self.message(which)
            QTest.mouseClick(message.viewport(), Qt.MouseButton.LeftButton)
            QTest.keyClick(message, Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClick(message, Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(clipboard.text(), text)
            QTest.keyClicks(message, "x")
            self.assertEqual(message.toPlainText(), text)  # it can't be edited

    def test_every_message_is_as_high_and_wide_as_its_text_needs(self):
        texts = ("Short.", "word " * 80, "x" * 300, "```\n" + "some code " * 30 + "\n```",
                 "|" + " Column name |" * 8 + "\n|" + "---|" * 8 + "\n|" + " A longer cell |" * 8,
                 "- a\n  - b\n    - c\n      - deep", "> > quoted")
        messages = [{"role": role, "text": text} for text in texts for role in ("user", "assistant")]
        self.open_chat(*messages, {"role": "user", "text": "Why?"})
        self.window.chats.chats[self.path.resolve()].error = '{"type":"error",' * 20
        for width in (1280, 900, 560):
            self.window.resize(width, 600)
            self.window.page.back_button.click()
            self.open_row()
            self.wait(lambda: self.chat.history.widget().width() == self.chat.history.viewport().width())
            for message in self.chat.history.widget().findChildren(chat_panel.Message):
                with self.subTest(width=width, text=message.toPlainText()[:20]):
                    size = message.document().size()
                    self.assertLessEqual(size.width(), message.viewport().width() + 2)  # a table's line
                    self.assertLessEqual(message.document().idealWidth(), message.viewport().width() + 2)
                    self.assertTrue(0 <= message.viewport().height() - size.height() < 2, message.size())
                    right = message.mapTo(self.chat.history.widget(), QPoint(message.width(), 0)).x()
                    self.assertLessEqual(right, self.chat.history.viewport().width())

    def test_the_wheel_over_a_message_scrolls_the_chat_and_never_zooms(self):
        self.open_chat(*[QUESTION, REPLY] * 20)
        bar, message = self.chat.history.verticalScrollBar(), self.message(-5)  # in view all the time
        font = message.font().pixelSize(), message.height()
        for modifier in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier):
            before, middle = bar.value(), message.mapTo(self.window, message.rect().center())
            QTest.wheelEvent(self.window.windowHandle(), QPointF(middle), QPoint(0, 120), QPoint(), modifier)
            self.assertLess(bar.value(), before)
            self.assertEqual((message.font().pixelSize(), message.height()), font)


class PanelTest(ChatTest):
    LONG = "\n\n".join(f"Paragraph {i}. " + "More words. " * 12 for i in range(30))

    def bar(self):
        return self.chat.history.verticalScrollBar()

    def assert_at_end(self):
        self.assertGreater(self.bar().maximum(), 0)
        self.assertEqual(self.bar().value(), self.bar().maximum())

    def top(self, widget):
        """Where the widget is in the visible part of the history."""
        return widget.mapTo(self.chat.history.viewport(), QPoint(0, 0)).y()

    def test_the_newest_message_comes_into_view(self):
        self.open_chat(*[QUESTION, REPLY] * 20)
        self.assert_at_end()
        self.ask("Why?")
        self.assert_at_end()
        self.answer("Because.")
        self.assert_at_end()
        self.window.resize(1280, 500)
        QApplication.processEvents()
        self.assert_at_end()

    def test_a_long_reply_is_shown_from_its_start(self):
        self.open_chat(*[QUESTION, REPLY] * 20)
        self.ask("Why?")
        self.answer(self.LONG)
        self.assertLess(self.bar().value(), self.bar().maximum())
        self.assertTrue(0 <= self.top(self.message()) < 60, self.top(self.message()))
        self.window.page.back_button.click()
        self.open_row()  # and so it is when the chat opens
        self.assertTrue(0 <= self.top(self.message()) < 60, self.top(self.message()))

    def test_a_message_that_has_no_place_in_the_chat_comes_into_view_and_fits(self):
        self.open_chat(*[QUESTION, REPLY] * 20)
        self.ask("Why?")
        self.save(self.path, *[QUESTION, REPLY] * 19)
        self.answer(self.LONG)
        for width in (1280, 560):
            self.window.resize(width, 600)
            self.window.page.back_button.click()
            self.open_row()
            self.settle()
            box, = self.chat.boxes
            self.assertTrue(0 <= self.top(box) < 60, self.top(box))
            self.assert_text_fits(box)
            for message in box.findChildren(chat_panel.Message):
                size = message.document().size()
                self.assertLessEqual(size.width(), message.viewport().width() + 2)
                self.assertTrue(0 <= message.viewport().height() - size.height() < 2, message.size())
        self.ask("How?")
        self.answer("So.")
        reply = self.message()  # the box's are older
        self.assertEqual(reply.toPlainText(), "So.")
        self.assertTrue(0 <= self.top(reply) < 60, self.top(reply))

    def test_a_reply_never_moves_what_is_being_read(self):
        self.open_chat(*[QUESTION, REPLY] * 20)
        self.ask("Why?")
        self.chat.history.setFocus()
        QTest.keyClick(self.chat.history, Key.Key_PageUp)
        before = self.bar().value()
        self.assertLess(before, self.bar().maximum())
        self.window.resize(1280, 700)  # the range changes
        self.settle()
        self.answer("Because.")
        self.assertEqual(self.bar().value(), before)
        self.ask("How?")  # sending one's own question does
        self.assert_at_end()

    def test_the_chat_is_beside_the_decks_or_below_them_in_a_narrow_window(self):
        self.open_chat(QUESTION, REPLY, NEXT)
        page = self.window.page
        for width, height in ((1280, 760), (1151, 600), (1000, 600), (700, 500), (560, 500), (1280, 760)):
            with self.subTest(width=width):
                self.window.resize(width, height)
                QApplication.processEvents()
                places = [panel.geometry() for panel in (page.list, page.view, self.chat)]
                decks, view, chat = places
                if self.window.width() == 1280:
                    self.assertEqual((chat.width(), chat.top(), chat.bottom()), (340, view.top(), view.bottom()))
                    self.assertGreater(chat.left(), view.right())
                    self.assertGreaterEqual(view.width(), 480)
                else:
                    self.assertGreater(chat.top(), view.bottom())
                    self.assertEqual((chat.left(), chat.right()), (decks.left(), view.right()))
                self.assertGreaterEqual(min(decks.height(), chat.height()), 100)
                self.assertGreater(self.chat.history.height(), 30)
                for place in places:
                    self.assertTrue(self.chat.parentWidget().rect().contains(place), place)
                for widget in (self.chat.question, self.chat.send_button):
                    self.assertTrue(self.chat.rect().contains(
                        widget.mapTo(self.chat, widget.rect().bottomRight())), widget)

    def test_questions_are_bubbles_at_the_right(self):
        self.open_chat({"role": "user", "text": "Why?"}, REPLY, {"role": "user", "text": "word " * 80})
        short, long = (self.message(which).parentWidget() for which in (0, 2))
        room = self.chat.history.widget().contentsRect().width() - 28
        for bubble in (short, long):
            self.assertEqual(bubble.x() + bubble.width(), room)
        self.assertLess(short.width(), 80)
        self.assertEqual(self.message(0).document().size().height(), self.message(1).document().size().height())
        self.assertAlmostEqual(long.width() / room, 0.88, delta=0.02)

    def test_all_text_fits(self):
        self.without_key()
        self.open_chat(QUESTION, REPLY, NEXT)
        for width in (1280, 560):
            self.window.resize(width, 600)
            self.assert_text_fits(self.chat)

    def test_names_for_screen_readers(self):
        self.open_chat(QUESTION, REPLY, NEXT)
        self.assertEqual([screens.spoken(w) for w in (self.chat, self.chat.history, self.chat.question,
                                                      self.chat.send_button, self.button())],
                         ["Chat about the decks", "Messages", "Your question", "Send", "Try again"])
        self.assertEqual([screens.spoken(self.message(i)) for i in range(3)],
                         ["My question", "Claude's reply", "My question"])
        self.assertEqual(self.announced(), [])  # nothing is new when a chat opens

    def test_tab_goes_from_the_decks_through_the_chat(self):
        self.open_chat(QUESTION, REPLY, NEXT)
        self.type("x")
        self.window.page.list.setFocus()
        reached = []
        for _ in range(5):
            QTest.keyClick(QApplication.focusWidget(), Key.Key_Tab)
            reached.append(QApplication.focusWidget())
        self.assertEqual(reached, [self.window.page.view, self.chat.history, self.button(), self.chat.question,
                                   self.chat.send_button])

    def test_the_chat_has_the_designs_colors(self):
        self.open_chat(QUESTION, REPLY, NEXT)
        image = self.window.grab().toImage()

        def color(widget, x, y):
            point = (QPointF(widget.mapTo(self.window, QPoint(x, y))) + QPointF(0.5, 0.5)) * image.devicePixelRatio()
            return image.pixelColor(int(point.x()), int(point.y())).getRgb()[:3]

        def near(actual, expected):
            self.assertTrue(all(abs(a - b) <= 2 for a, b in zip(actual, QColor(expected).getRgb()[:3])),
                            (actual, expected))
        question, reply = self.message(0), self.message(1)
        near(color(question, -5, 3), look.COLORS["track"])
        near(color(reply, reply.width() - 3, 2), look.COLORS["panel"])
        near(color(self.chat, 40, 5), look.COLORS["panel"])
        near(color(self.chat.question, 20, 4), look.COLORS["field"])
        self.assertGreaterEqual(contrast(rgb(look.COLORS["text"]), rgb(look.COLORS["track"])), 4.5)
        failed = color(self.button().parentWidget(), 20, -6 % self.button().parentWidget().height())
        self.assertGreater(failed[0], QColor(look.COLORS["panel"]).red() + 15)  # the red box

    def test_the_focus_is_visible_on_the_messages(self):
        self.open_chat(QUESTION, REPLY)
        reds = []
        for widget in (self.chat.question, self.chat.history):
            widget.setFocus()
            image = self.chat.history.grab().toImage()
            reds.append(image.pixelColor(0, image.height() // 2).red())
        self.assertGreater(reds[1], reds[0] + 100)


if __name__ == "__main__":
    unittest.main()
