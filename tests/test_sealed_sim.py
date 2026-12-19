"""Characterization tests: they pin how sealed_sim.py behaves today, before any refactor."""
import _thread
import argparse
import contextlib
import csv
import http.client
import io
import itertools
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sealed_sim  # noqa: E402

REAL_HTTP_JSON = sealed_sim.http_json  # setUpModule swaps it out

_patches = []


def setUpModule():
    # No test may reach the network or launch Forge.
    def refuse(*args, **kwargs):
        raise AssertionError("tests must stub network and Forge calls")
    _patches.extend([mock.patch.object(sealed_sim, "http_json", refuse),
                     mock.patch.object(sealed_sim.subprocess, "run", refuse),
                     mock.patch.object(sealed_sim.subprocess, "Popen", refuse)])
    for p in _patches:
        p.start()


def tearDownModule():
    for p in _patches:
        p.stop()
    _patches.clear()


class TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name, text, encoding="utf-8"):
        path = self.dir / name
        path.write_text(text, encoding=encoding)
        return path


class LoadPoolTest(TempDirTest):
    def test_csv_export_with_bom(self):
        path = self.write("pool.csv",
                          "Quantity,Name,Set code,Collector number,Scryfall ID\n"
                          "2,Horta,STX,12,abc-123\n"
                          ",,,,\n"
                          "1,Plains,STX,250,\n",
                          encoding="utf-8-sig")
        self.assertEqual(sealed_sim.load_pool(path), [
            {"qty": 2, "name": "Horta", "set": "STX", "number": "12", "id": "abc-123"},
            {"qty": 1, "name": "Plains", "set": "STX", "number": "250", "id": ""},
        ])

    def test_csv_count_column_and_missing_quantity(self):
        path = self.write("pool.csv", "Count,Name\n3,Horta\n,Island\n")
        self.assertEqual([(e["qty"], e["name"]) for e in sealed_sim.load_pool(path)],
                         [(3, "Horta"), (1, "Island")])

    def test_text_list(self):
        path = self.write("pool.txt",
                          "# comment\n// also a comment\nDeck\n2 Horta\n1x Lightning Bolt\n\n"
                          "3 Island (M21) 263\nSideboard\nLlanowar Elves\n")
        self.assertEqual(sealed_sim.load_pool(path), [
            {"qty": 2, "name": "Horta", "set": "", "number": "", "id": ""},
            {"qty": 1, "name": "Lightning Bolt", "set": "", "number": "", "id": ""},
            {"qty": 3, "name": "Island", "set": "M21", "number": "263", "id": ""},
            # Cards after a "Sideboard" line still count as pool cards.
            {"qty": 1, "name": "Llanowar Elves", "set": "", "number": "", "id": ""},
        ])

    def test_empty_file_raises_sim_error(self):
        for text in ("", "\n# only a comment\n"):
            with self.subTest(text=text):
                path = self.write("empty.txt", text)
                with self.assertRaises(sealed_sim.SimError) as cm:
                    sealed_sim.load_pool(path)
                # GUI workers catch Exception, so SimError must not be a SystemExit.
                self.assertIsInstance(cm.exception, Exception)
                self.assertEqual(str(cm.exception), f"No cards found in {path}")

    def test_a_file_that_cannot_be_read_as_a_pool_is_a_plain_error(self):
        path = self.dir / "pool.csv"
        for content, part in ((None, "Can't open pool.csv: "),
                              ("2 Æther Vial".encode("cp1252"), "pool.csv isn't plain text (UTF-8)"),
                              (b"PK\x03\x04\xff\xfe", "pool.csv isn't plain text (UTF-8)"),
                              (b"Quantity,Name\ntwo,Horta\n", "Check that every quantity is a whole number"),
                              (b"Quantity,Name\n1.5,Horta\n", "Check that every quantity is a whole number"),
                              (b"9" * 5000 + b" Horta\n", "Check that every quantity is a whole number"),
                              (b"Quantity,Name\n1,Bolt\n1,Horta,extra\n", "than the first line: 1,Horta,extra"),
                              (b"Quantity,Name\n1,Horta,\n", "than the first line: 1,Horta,"),
                              (b"Quantity,Name\n1," + b"x" * 200_000, "Its CSV is broken: ")):
            with self.subTest((content or b"missing")[:40]):
                if content is not None:
                    path.write_bytes(content)
                with self.assertRaises(sealed_sim.SimError) as cm:
                    sealed_sim.load_pool(path)
                self.assertIn(part, str(cm.exception))
                self.assertIn("pool.csv", str(cm.exception))
        with self.assertRaises(sealed_sim.SimError) as cm:
            sealed_sim.load_pool(self.dir)  # a folder
        self.assertTrue(str(cm.exception).startswith(f"Can't open {self.dir.name}: "), cm.exception)


class SimErrorTest(TempDirTest):
    def test_cli_prints_message_and_exits_1_on_empty_pool(self):
        path = self.write("empty.txt", "")
        argv = ["sealed_sim.py", "build", "--mine", str(path), "--opp", str(path),
                "--manual", "--out", str(self.dir / "run")]
        with mock.patch.object(sys, "argv", argv), self.assertRaises(SystemExit) as cm:
            sealed_sim.main()
        # A string exit code is printed to stderr and exits with status 1.
        self.assertEqual(cm.exception.code, f"No cards found in {path}")

    def test_other_engine_errors_raise_sim_error(self):
        self.write("pools.json", '{"mine": [], "theirs": []}')
        reply = self.write("reply.txt", "no json here")
        no_decks = self.write("no_decks.json", "{}")
        cases = {
            "forge_command": (lambda: sealed_sim.forge_command(self.dir / "missing.jar", "2g"),
                              f"Forge not found at {(self.dir / 'missing.jar').resolve()}"),
            "find_tool_use": (lambda: sealed_sim.find_tool_use({"content": [{"type": "text"}]}),
                              "Claude's reply did not contain decks:\n" + json.dumps(
                                  {"content": [{"type": "text"}]})),
            "cmd_sim": (lambda: sealed_sim.cmd_sim(argparse.Namespace(out=str(self.dir))),
                        f"No {self.dir / 'plan.json'}; run build (or import) first."),
            "cmd_import": (lambda: sealed_sim.cmd_import(
                argparse.Namespace(out=str(self.dir), reply=str(reply))),
                           "No JSON object found in the reply file."),
            "cmd_import_bad_decks": (lambda: sealed_sim.cmd_import(
                argparse.Namespace(out=str(self.dir), reply=str(no_decks))),
                                     "Ask Claude to fix the problems above, then import again."),
            "cmd_import_no_pools": (lambda: sealed_sim.cmd_import(
                argparse.Namespace(out=str(self.dir / "empty"), reply=str(reply))),
                                    f"No pools.json in {self.dir / 'empty'}; run build --manual first."),
        }
        for name, (call, message) in cases.items():
            with self.subTest(name):
                with self.assertRaises(sealed_sim.SimError) as cm:
                    call()
                self.assertEqual(str(cm.exception), message)


class SimArgsTest(unittest.TestCase):
    def parse(self, *extra):
        argv = ["sealed_sim.py", "sim", "--forge", "x", *extra]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(sealed_sim, "cmd_sim") as cmd_sim:
            sealed_sim.main()
        return cmd_sim.call_args[0][0]

    def test_games_batch_and_workers_below_1_are_parser_errors(self):
        for option in ("--games", "--batch", "--workers"):
            for value in ("0", "-1"):
                with self.subTest(option=option, value=value):
                    stderr = io.StringIO()
                    with mock.patch.object(sys, "stderr", stderr), self.assertRaises(SystemExit) as cm:
                        self.parse(option, value)
                    self.assertEqual(cm.exception.code, 2)
                    self.assertIn(f"argument {option}: must be at least 1", stderr.getvalue())

    def test_1_and_the_defaults_are_accepted_as_ints(self):
        args = self.parse("--games", "1", "--batch", "1", "--workers", "1")
        self.assertEqual((args.games, args.batch, args.workers), (1, 1, 1))
        args = self.parse()
        self.assertEqual((args.games, args.batch, args.workers), (1000, 50, 2))

    def test_goldfish_takes_sims_forge_options_with_the_same_defaults_and_checks(self):
        def parsed(command, *extra):
            argv = ["sealed_sim.py", command, "--forge", "x", *extra]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(sealed_sim, "cmd_" + command) as cmd:
                sealed_sim.main()
            return vars(cmd.call_args[0][0])
        self.assertEqual(parsed("goldfish"), parsed("sim") | {"command": "goldfish"})
        options = ("--out", "o", "--games", "3", "--batch", "1", "--workers", "4", "--format", "sealed",
                   "--game-timeout", "60", "--java-mem", "4g", "--fresh")
        self.assertEqual(parsed("goldfish", *options), parsed("sim", *options) | {"command": "goldfish"})
        with mock.patch.object(sys, "stderr", io.StringIO()) as stderr, self.assertRaises(SystemExit) as cm:
            parsed("goldfish", "--games", "0")
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("argument --games: must be at least 1", stderr.getvalue())


class CutOffReply:
    """A stub response whose read() stops part way, as http.client reports a cut-off reply."""
    PARTIAL = b'{"content": "half of a reply'

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        raise http.client.IncompleteRead(self.PARTIAL, 100)


class BrokenBody(io.BytesIO):
    """An HTTP error body whose read() fails with the given error."""
    def __init__(self, error):
        super().__init__()
        self.error = error

    def read(self, *args):
        raise self.error


class NetworkErrorTest(unittest.TestCase):
    """Network failures that aren't HTTP errors are retried, then end in a plain SimError."""
    KEY = "sk-ant-fake-test-key"

    def setUp(self):
        self.calls, self.sleeps, self.errors, self.out = [], [], [], io.StringIO()
        for p in (mock.patch.object(sealed_sim, "http_json", self.fake_http_json),
                  mock.patch.object(sealed_sim.time, "sleep", self.sleeps.append),
                  mock.patch.object(sys, "stdout", self.out)):
            p.start()
            self.addCleanup(p.stop)

    def fake_http_json(self, url, payload=None, headers=None, timeout=60):
        self.calls.append((url, timeout))
        if not self.errors:
            return {"data": [], "not_found": []}
        error = self.errors.pop(0)
        if isinstance(error, CutOffReply):  # run the real http_json on the stub response
            with mock.patch.object(sealed_sim.urllib.request, "urlopen", return_value=error):
                return REAL_HTTP_JSON(url, payload, headers, timeout)
        raise error

    def network_errors(self, errors):
        self.calls.clear()
        self.sleeps.clear()
        self.errors = list(errors)
        for error in self.errors:
            if isinstance(error, urllib.error.HTTPError):
                # Unclosed, it warns whenever garbage collection reaches it, even inside a later test's stderr.
                self.addCleanup(error.close)

    def claude(self):
        return sealed_sim.call_claude([{"role": "user", "content": "hi"}], "model", self.KEY)

    def scryfall(self):
        entries = [{"qty": 1, "name": "Horta", "set": "", "number": "", "id": ""}]
        with tempfile.TemporaryDirectory() as tmp:
            return sealed_sim.fetch_card_data(entries, Path(tmp) / "card_cache.json")

    def test_claude_retries_a_dropped_connection_then_answers(self):
        self.network_errors([urllib.error.URLError(ConnectionResetError("reset")), ConnectionResetError("reset")])
        self.assertEqual(self.claude(), {"data": [], "not_found": []})
        self.assertEqual(self.calls, [(sealed_sim.ANTHROPIC_URL, 600)] * 3)
        self.assertEqual(self.sleeps, [10, 20])
        self.assertIn("(reset), retrying in 10s...", self.out.getvalue())

    def test_claude_gives_up_after_5_tries_without_the_key_in_the_message(self):
        self.network_errors([urllib.error.URLError(ConnectionRefusedError("refused"))] * 5)
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.claude()
        self.assertEqual(str(cm.exception),
                         "Couldn't reach the Claude API (refused); check your connection and try again.")
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.sleeps, [10, 20, 30, 40])
        self.assertNotIn(self.KEY, str(cm.exception) + self.out.getvalue())

    def test_claude_retries_a_timeout_only_once(self):
        timeouts = [TimeoutError("timed out"), urllib.error.URLError(TimeoutError("timed out"))]
        for i, timeout in enumerate(timeouts):
            with self.subTest(i):
                self.network_errors([timeout] * 5)
                with self.assertRaises(sealed_sim.SimError) as cm:
                    self.claude()
                self.assertEqual(str(cm.exception), "Claude API request timed out twice; try again later.")
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(self.sleeps, [10])

    def test_claude_counts_timeouts_apart_from_dropped_connections(self):
        self.network_errors([TimeoutError("timed out"), ConnectionResetError("reset"), TimeoutError("timed out")])
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.claude()
        self.assertEqual(str(cm.exception), "Claude API request timed out twice; try again later.")
        self.assertEqual(len(self.calls), 3)

    def test_claude_retries_a_busy_api_then_a_dropped_connection_then_answers(self):
        busy = urllib.error.HTTPError(sealed_sim.ANTHROPIC_URL, 429, "Too Many Requests", {}, io.BytesIO(b"busy"))
        self.network_errors([busy, ConnectionResetError("reset")])
        self.assertEqual(self.claude(), {"data": [], "not_found": []})
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.sleeps, [10, 20])

    def test_claude_stops_after_5_calls_whatever_the_mix_of_errors(self):
        busy = [urllib.error.HTTPError(sealed_sim.ANTHROPIC_URL, 429, "Too Many Requests", {}, io.BytesIO(b"busy"))
                for _ in range(2)]
        self.network_errors([ConnectionResetError("reset"), busy[0], ConnectionResetError("reset"), busy[1],
                             CutOffReply()])
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.claude()  # a sixth call would get an answer, so no SimError
        self.assertEqual(str(cm.exception),
                         "Couldn't reach the Claude API (reply cut off); check your connection and try again.")
        self.assertEqual(self.calls, [(sealed_sim.ANTHROPIC_URL, 600)] * 5)
        self.assertEqual(self.sleeps, [10, 20, 30, 40])

    def test_a_cut_off_reply_is_retried_without_showing_it(self):
        for call, wait in ((self.claude, 10), (self.scryfall, 5)):
            with self.subTest(call.__name__):
                self.network_errors([CutOffReply()])
                call()
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(self.sleeps[0], wait)
                self.assertIn(f"Network error (reply cut off), retrying in {wait}s...", self.out.getvalue())
                self.assertNotIn("half of a reply", self.out.getvalue())

    def test_claude_shares_its_one_retry_between_timeouts_and_cut_off_replies(self):
        # Both calls were probably billed, so together they get one retry.
        cases = (([TimeoutError("timed out"), CutOffReply()], 2,
                  "Claude API request timed out, then was cut off; try again later."),
                 ([CutOffReply(), TimeoutError("timed out")], 2,
                  "Claude API request was cut off, then timed out; try again later."),
                 ([CutOffReply(), ConnectionResetError("reset"), CutOffReply()], 3,
                  "Claude API request was cut off twice; try again later."))
        for errors, attempts, message in cases:
            with self.subTest(message):
                self.network_errors(errors)
                with self.assertRaises(sealed_sim.SimError) as cm:
                    self.claude()
                self.assertEqual(str(cm.exception), message)
                self.assertEqual(len(self.calls), attempts)
                self.assertNotIn("half of a reply", self.out.getvalue())

    def test_scryfall_retries_once_after_5s(self):
        self.network_errors([TimeoutError("timed out")])
        self.scryfall()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps[0], 5)

    def test_scryfall_gives_up_after_one_retry(self):
        for error, reason in ((urllib.error.URLError(socket.gaierror("getaddrinfo failed")), "getaddrinfo failed"),
                              (TimeoutError("timed out"), "timed out"),
                              (CutOffReply(), "reply cut off")):
            with self.subTest(reason):
                self.network_errors([error] * 3)
                with self.assertRaises(sealed_sim.SimError) as cm:
                    self.scryfall()
                self.assertEqual(str(cm.exception),
                                 f"Couldn't reach Scryfall ({reason}); check your connection and try again.")
                self.assertEqual(len(self.calls), 2)
                self.assertEqual(self.sleeps, [5])
                self.assertNotIn("half of a reply", self.out.getvalue())

    def test_http_errors_are_not_retried_as_network_errors(self):
        def http_error(url):
            return urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b"bad"))
        for call, url, message in ((self.claude, sealed_sim.ANTHROPIC_URL, "Claude API error 400: bad"),
                                   (self.scryfall, sealed_sim.SCRYFALL_COLLECTION, "Scryfall error 400: bad")):
            with self.subTest(message):
                self.network_errors([http_error(url)])
                with self.assertRaises(sealed_sim.SimError) as cm:
                    call()
                self.assertEqual(str(cm.exception), message)
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(self.sleeps, [])

    def test_an_empty_or_unreadable_error_body_still_shows_the_status(self):
        # With a body the message is "... error 400: <body>" (see the test above).
        for call, url, message in ((self.claude, sealed_sim.ANTHROPIC_URL, "Claude API error 400"),
                                   (self.scryfall, sealed_sim.SCRYFALL_COLLECTION, "Scryfall error 400")):
            for body in (io.BytesIO(b""), BrokenBody(TimeoutError("timed out")),
                         BrokenBody(ConnectionResetError("reset")),
                         BrokenBody(http.client.IncompleteRead(b"partial"))):
                with self.subTest(message, body=getattr(body, "error", "empty")):
                    self.network_errors([urllib.error.HTTPError(url, 400, "Bad Request", {}, body)])
                    with self.assertRaises(sealed_sim.SimError) as cm:
                        call()
                    self.assertEqual(str(cm.exception), message)
                    self.assertEqual(len(self.calls), 1)
                    self.assertEqual(self.sleeps, [])

    def test_claude_backs_off_a_busy_api_whose_error_body_fails(self):
        busy = urllib.error.HTTPError(sealed_sim.ANTHROPIC_URL, 429, "Too Many Requests", {},
                                      BrokenBody(ConnectionResetError("reset")))
        self.network_errors([busy])
        self.assertEqual(self.claude(), {"data": [], "not_found": []})
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps, [10])


# Fake keys. http.client shows a key with a line break in its error, so none of these may reach it.
UNUSABLE_KEYS = ("sk-ant-fake-key\n", "sk-ant-fake-key\r", "sk-ant-fake-key\r\n", "sk-ant-\nfake-key",
                 "\u201csk-ant-fake-key\u201d", "sk-ant-fake-key\xa0", "sk-ant-fake-key\t", "sk-ant-\x1bfake-key",
                 "sk-ant-fake-key\x7f")
UNUSABLE_KEY_ERROR = ("ANTHROPIC_API_KEY contains a line break or another character that can't be in a key. "
                      "Copy the key again and set it without extra characters.")


class ChatCallTest(unittest.TestCase):
    """Deck building offers the strict submit_decks tool; a chat turn sends its own prompt and no tools."""
    KEY = "sk-ant-dummy-chat-key"
    HEADERS = {"x-api-key": KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"}

    def setUp(self):
        self.calls, self.errors, self.sleeps = [], [], []
        self.out, self.err = io.StringIO(), io.StringIO()
        self.reply = {"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1, "output_tokens": 1}}
        for p in (mock.patch.object(sealed_sim, "http_json", self.fake_http_json),
                  mock.patch.object(sealed_sim.time, "sleep", self.sleeps.append),
                  mock.patch.object(sys, "stdout", self.out),
                  mock.patch.object(sys, "stderr", self.err)):
            p.start()
            self.addCleanup(p.stop)

    def fake_http_json(self, url, payload=None, headers=None, timeout=60):
        # The body as http_json would send it: json.dumps keeps key order, so this is byte for byte.
        self.calls.append((url, json.dumps(payload), headers, timeout))
        if self.errors:
            raise self.errors.pop(0)
        return self.reply

    def test_deck_building_offers_strict_submit_decks_with_tool_choice_auto(self):
        # The default model rejects a forced tool_choice ("tool" or "any") with a 400.
        messages = [{"role": "user", "content": "Build the decks."}]
        sealed_sim.call_claude(messages, "model", self.KEY)
        tool = {"name": "submit_decks", "description": sealed_sim.SUBMIT_TOOL["description"], "strict": True,
                "input_schema": sealed_sim.SUBMIT_TOOL["input_schema"]}
        expected = {"model": "model", "max_tokens": 16000, "system": sealed_sim.SYSTEM_PROMPT,
                    "tools": [tool], "tool_choice": {"type": "auto"}, "messages": messages}
        self.assertEqual(self.calls, [(sealed_sim.ANTHROPIC_URL, json.dumps(expected), self.HEADERS, 600)])

    def test_submit_decks_schema_meets_the_strict_tool_rules(self):
        # Strict tool use rejects these keywords; "strict" belongs on the tool, never in its schema.
        unsupported = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
                       "minLength", "maxLength", "maxItems", "uniqueItems", "oneOf", "not", "strict"}
        objects = []

        def walk(node):
            if isinstance(node, list):
                for item in node:
                    walk(item)
            elif isinstance(node, dict):
                self.assertFalse(unsupported & node.keys(), node)
                self.assertIn(node.get("minItems", 0), (0, 1), node)
                self.assertIs(node.get("additionalProperties", False), False, node)
                if node.get("type") == "object":
                    objects.append(node)
                    self.assertIn("additionalProperties", node)
                for value in node.values():
                    walk(value)

        walk(sealed_sim.SUBMIT_TOOL["input_schema"])
        self.assertEqual(len(objects), 5)  # the input, then a deck and its card entries, for each side

    def test_none_leaves_tools_or_tool_choice_out_of_the_request(self):
        messages = [{"role": "user", "content": "hi"}]
        cases = (({"tools": None, "tool_choice": None}, ["model", "max_tokens", "system", "messages"]),
                 ({"tool_choice": None}, ["model", "max_tokens", "system", "tools", "messages"]))
        for kwargs, keys in cases:
            with self.subTest(**{k: "None" for k in kwargs}):
                self.calls.clear()
                sealed_sim.call_claude(messages, "model", self.KEY, system="Just chat.", **kwargs)
                body = json.loads(self.calls[0][1])
                self.assertEqual(list(body), keys)
                self.assertEqual(body["system"], "Just chat.")

    def test_custom_tools_and_tool_choice_reach_the_request(self):
        tool = {"name": "take_note", "description": "Save a note.", "input_schema": {"type": "object"}}
        choice = {"type": "none"}  # not the default, so it proves a custom choice reaches the request
        sealed_sim.call_claude([{"role": "user", "content": "hi"}], "model", self.KEY, system="S",
                               tools=[tool], tool_choice=choice)
        body = json.loads(self.calls[0][1])
        self.assertEqual((body["tools"], body["tool_choice"]), ([tool], choice))

    def test_chat_turn_sends_the_chat_prompt_no_tools_and_the_history_in_order(self):
        history = [{"role": "user", "content": "Which of my decks is faster?"},
                   {"role": "assistant", "content": "Me1."},
                   {"role": "user", "content": "Why?"}]
        sealed_sim.chat_turn(history, "CHAT PROMPT", "model", self.KEY)
        self.assertEqual(len(self.calls), 1)
        url, body, headers, timeout = self.calls[0]
        self.assertEqual(json.loads(body), {
            "model": "model", "max_tokens": 4096,
            "system": [{"type": "text", "text": "CHAT PROMPT", "cache_control": {"type": "ephemeral"}}],
            "messages": history})
        self.assertEqual((url, headers, timeout), (sealed_sim.ANTHROPIC_URL, self.HEADERS, 600))

    def test_chat_turn_returns_the_reply_text_and_usage(self):
        usage = {"input_tokens": 900, "output_tokens": 12, "cache_read_input_tokens": 850}
        self.reply = {"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "Curve out, "},
                                  {"type": "text", "text": "then swing."}], "usage": usage}
        self.assertEqual(sealed_sim.chat_turn([{"role": "user", "content": "How?"}], "S", "model", self.KEY),
                         ("Curve out, then swing.", usage))

    def test_chat_turn_retries_like_deck_building_and_keeps_the_key_in_the_header(self):
        self.errors = [ConnectionResetError("reset")]
        sealed_sim.chat_turn([{"role": "user", "content": "hi"}], "S", "model", self.KEY)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps, [10])
        self.assertIn("retrying in 10s", self.out.getvalue())
        for url, body, headers, timeout in self.calls:
            self.assertEqual(headers["x-api-key"], self.KEY)
            self.assertNotIn(self.KEY, url + body)
        self.assertNotIn(self.KEY, self.out.getvalue() + self.err.getvalue())

    def test_an_unusable_key_is_refused_before_any_request_and_never_shown(self):
        history = [{"role": "user", "content": "hi"}]
        for name, call in (("call_claude", lambda key: sealed_sim.call_claude(history, "model", key)),
                           ("chat_turn", lambda key: sealed_sim.chat_turn(history, "S", "model", key))):
            for key in UNUSABLE_KEYS:
                with self.subTest(name, key=key):
                    self.calls.clear()
                    with self.assertRaises(sealed_sim.SimError) as cm:
                        call(key)
                    self.assertEqual(cm.exception.args, (UNUSABLE_KEY_ERROR,))
                    # A chained exception could still hold the key.
                    self.assertIsNone(cm.exception.__cause__)
                    self.assertIsNone(cm.exception.__context__)
                    self.assertEqual((self.calls, self.sleeps), ([], []))
        self.assertEqual(self.out.getvalue() + self.err.getvalue(), "")

    def test_a_key_of_any_printable_ascii_characters_is_sent_unchanged(self):
        key = "".join(map(chr, range(0x20, 0x7f)))  # starts with a space
        sealed_sim.call_claude([{"role": "user", "content": "hi"}], "model", key)
        self.assertEqual([headers for _, _, headers, _ in self.calls], [{**self.HEADERS, "x-api-key": key}])

    def chat_plan(self):
        """A plan.json as write_decks saves it, plus stray keys the prompt must leave out."""
        return {"analysis": "Green is deep.", "player": "alice@example.com",
                "mine": [{"label": "Me1 RG Landfall", "file": "me1_RG-Landfall.dck", "likelihood": 0,
                          "colors": "RG", "plan": "Ramp and stomp.", "owner": "alice"}],
                "theirs": [{"label": "Opp1 WU Fliers", "file": "opp1_WU-Fliers.dck", "likelihood": 0.75,
                            "colors": "WU", "plan": "Fly over."},
                           {"label": "Opp2 B Removal", "file": "opp2_B-Removal.dck", "likelihood": 0.25,
                            "colors": "B", "plan": "Kill everything."}]}

    def test_chat_prompt_has_both_pools_every_deck_and_plan_and_the_analysis(self):
        opp_pool = {"Lightning Bolt": POOL["Lightning Bolt"]}
        prompt = sealed_sim.chat_system_prompt(POOL, opp_pool, self.chat_plan())
        self.assertTrue(prompt.startswith(sealed_sim.CHAT_ROLE))
        for text in (sealed_sim.pool_to_text(POOL, "MY POOL"), sealed_sim.pool_to_text(opp_pool, "OPPONENT'S POOL"),
                     "Green is deep.", "## Me1 RG Landfall (RG)\nRamp and stomp.",
                     "## Opp1 WU Fliers (WU) - likelihood 75%\nFly over.",
                     "## Opp2 B Removal (B) - likelihood 25%\nKill everything."):
            self.assertIn(text, prompt)

    def test_chat_prompt_holds_no_user_details_or_file_names_and_is_stable(self):
        plan = self.chat_plan()
        before = json.dumps(plan)
        prompt = sealed_sim.chat_system_prompt(POOL, POOL, plan)
        for text in ("alice", "@", ".dck"):
            self.assertNotIn(text, prompt)
        self.assertEqual(json.dumps(plan), before)
        self.assertEqual(sealed_sim.chat_system_prompt(POOL, POOL, plan), prompt)  # same bytes keep the cache warm

    def test_chat_turn_never_sends_emails_or_handles_from_included_text(self):
        plan = self.chat_plan()
        plan["analysis"] = "Built for player@example.invalid. Green is deep."
        plan["mine"][0]["plan"] = "Ramp and stomp, says @someone"
        plan["theirs"][0]["label"] = "Opp1 WU Fliers by @rival"
        plan["theirs"][1]["plan"] = "Kill everything. Ask rival@ or @"
        # A card Scryfall didn't know keeps the name typed in the pool file.
        entry = {"qty": 1, "name": "Card from owner@example.invalid", "set": "", "number": "", "id": ""}
        opp_pool = sealed_sim.build_pool([entry], {"by_id": {}, "by_name": {}})
        prompt = sealed_sim.chat_system_prompt(POOL, opp_pool, plan)
        sealed_sim.chat_turn([{"role": "user", "content": "hi"}], prompt, "model", self.KEY)
        sent = json.loads(self.calls[0][1])["system"][0]["text"]
        self.assertNotIn("@", sent)
        for text in ("Built for [removed] Green is deep.", "Ramp and stomp, says [removed]",
                     "## Opp1 WU Fliers by [removed] (WU)", "Kill everything. Ask [removed] or [removed]",
                     "1x Card from [removed] |"):
            self.assertIn(text, sent)

    def test_chat_prompt_keeps_long_words_and_the_spacing_around_a_removed_one(self):
        long_word = "x" * 50_000  # an unanchored "@" pattern takes quadratic time on this
        plan = self.chat_plan()
        plan["analysis"] = f"{long_word}\nBuilt for player@example.invalid today"
        prompt = sealed_sim.chat_system_prompt(POOL, POOL, plan)
        self.assertIn(f"=== ANALYSIS ===\n{long_word}\nBuilt for [removed] today\n", prompt)


class DeckBuildingCliTest(TempDirTest):
    """build through main(): a reply without decks, and the schema --manual writes into prompt.md."""
    KEY = "sk-ant-dummy-build-key"

    def setUp(self):
        super().setUp()
        self.calls, self.out, self.err = [], io.StringIO(), io.StringIO()
        # Horta is cached and basics are never looked up, so Scryfall is not needed.
        (self.dir / "run").mkdir()
        (self.dir / "run" / "card_cache.json").write_text(
            json.dumps({"by_id": {}, "by_name": {"horta": HORTA}}), encoding="utf-8")
        self.pool = self.write("pool.txt", "2 Horta\n8 Forest\n")
        for p in (mock.patch.object(sealed_sim, "http_json", self.fake_http_json),
                  mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": self.KEY}),
                  mock.patch.object(sys, "stdout", self.out),
                  mock.patch.object(sys, "stderr", self.err)):
            p.start()
            self.addCleanup(p.stop)

    def fake_http_json(self, url, payload=None, headers=None, timeout=60):
        self.assertEqual(url, sealed_sim.ANTHROPIC_URL)
        self.calls.append((payload, headers))
        return self.reply

    def run_build(self, *extra):
        argv = ["sealed_sim.py", "build", "--mine", str(self.pool), "--opp", str(self.pool),
                "--out", str(self.dir / "run"), *extra]
        with mock.patch.object(sys, "argv", argv):
            sealed_sim.main()

    def test_a_reply_without_submit_decks_ends_in_sim_error_and_never_shows_the_key(self):
        # With tool_choice auto, Claude may answer in text only.
        self.reply = {"content": [{"type": "text", "text": "Here are my thoughts."}], "stop_reason": "end_turn",
                      "usage": {"input_tokens": 10, "output_tokens": 5}}
        with self.assertRaises(SystemExit) as cm:
            self.run_build()
        self.assertEqual(cm.exception.code, "Claude's reply did not contain decks:\n" + json.dumps(self.reply))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][1]["x-api-key"], self.KEY)  # the key goes in the header only
        written = "".join(p.read_text(encoding="utf-8") for p in self.dir.rglob("*") if p.is_file())
        self.assertNotIn(self.KEY, json.dumps(self.calls[0][0]) + cm.exception.code
                         + self.out.getvalue() + self.err.getvalue() + written)

    def test_an_unusable_key_ends_in_a_plain_message_without_a_request_or_the_key(self):
        self.reply = {"content": []}
        for key in UNUSABLE_KEYS:
            with self.subTest(key=key), mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": key}):
                self.calls.clear()
                with self.assertRaises(SystemExit) as cm:
                    self.run_build()
                self.assertEqual(cm.exception.code, UNUSABLE_KEY_ERROR)
                self.assertEqual(self.calls, [])
        written = "".join(p.read_text(encoding="utf-8") for p in self.dir.rglob("*") if p.is_file())
        shown = self.out.getvalue() + self.err.getvalue() + written
        for part in ("sk-ant-", "fake-key"):
            self.assertNotIn(part, shown)

    def test_manual_prompt_shows_the_strict_schema_but_not_the_strict_flag(self):
        self.run_build("--manual")
        text = (self.dir / "run" / "prompt.md").read_text(encoding="utf-8")
        self.assertIn(json.dumps(sealed_sim.SUBMIT_TOOL["input_schema"], indent=1), text)
        self.assertEqual(text.count('"additionalProperties": false'), 5)
        self.assertNotIn('"strict"', text)
        self.assertEqual(self.calls, [])


class BuildCommandTest(TempDirTest):
    """The build command end to end: its requests byte for byte, the files it writes and what it prints."""
    KEY = "sk-ant-dummy-build-key"

    def setUp(self):
        super().setUp()
        self.run_dir = self.dir / "run"
        self.mine = self.write("mine.csv", "Quantity,Name,Scryfall ID\n2,Horta,id-1\n8,Forest,\n")
        self.opp = self.write("opp.txt", "1 Lightning Bolt\n")
        self.calls, self.replies, self.out = [], [], io.StringIO()
        for p in (mock.patch.object(sealed_sim, "http_json", self.fake_http_json),
                  mock.patch.object(sealed_sim.time, "sleep"),
                  mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": self.KEY}),
                  mock.patch.object(sys, "stdout", self.out)):
            p.start()
            self.addCleanup(p.stop)

    def fake_http_json(self, url, payload=None, headers=None, timeout=60):
        self.calls.append((url, json.dumps(payload), headers, timeout))  # as sent: the messages grow afterwards
        if url == sealed_sim.SCRYFALL_COLLECTION:
            card = {"cmc": 4, "type_line": "Creature", "rarity": "common", "color_identity": ["G"],
                    "oracle_text": "Trample", "power": "4", "toughness": "4"}
            return {"data": [dict(card, id="id-1", name="Horta", mana_cost="{3}{G}"),
                             dict(card, id="id-2", name="Lightning Bolt", mana_cost="{R}")]}
        n = len(self.calls)
        return {"content": [{"type": "text", "text": f"Thoughts {n}"},
                            {"type": "tool_use", "id": f"call-{n}", "name": "submit_decks",
                             "input": self.replies.pop(0)}],
                "usage": {"input_tokens": 100 * n, "output_tokens": n}}

    def result(self, my_card="horta", hortas=2, opp_forests=39):
        """Claude's decks. The pool writes the card "Horta": the deck check corrects my_card to that."""
        def deck(name, count, card, forests, **more):
            return {"name": name, "colors": "G", "likelihood": 0.5, "plan": f"{name} wins.",
                    "main": [{"count": count, "name": card}, {"count": forests, "name": "Forest"}], **more}
        return {"analysis": "Green is deep.",
                "my_decks": [deck("Stompy", hortas, my_card, 38, sideboard_notes="More Hortas.")],
                "opponent_decks": [deck(name, 1, "Lightning Bolt", opp_forests) for name in ("Burn", "Bolts")]}

    def build(self, *extra):
        argv = ["sealed_sim.py", "build", "--mine", str(self.mine), "--opp", str(self.opp),
                "--out", str(self.run_dir), "--model", "some-model", "--notes", "They like red.", *extra]
        with mock.patch.object(sys, "argv", argv):
            sealed_sim.main()

    def check_requests(self, *fixes):
        """One Scryfall lookup, then one Claude request and one more for each (result sent back, its problems)."""
        self.assertEqual(self.calls[0], (
            sealed_sim.SCRYFALL_COLLECTION,
            json.dumps({"identifiers": [{"id": "id-1"}, {"name": "Lightning Bolt"}]}),
            {"User-Agent": sealed_sim.USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"},
            60))
        prompt = ("=== MY POOL: 2 cards, plus unlimited basic lands ===\n"
                  "2x Horta | {3}{G} | Creature | 4/4 | common | Trample\n\n"
                  "=== OPPONENT'S POOL: 1 cards, plus unlimited basic lands ===\n"
                  "1x Lightning Bolt | {R} | Creature | 4/4 | common | Trample\n\n"
                  "Extra notes from the user:\nThey like red.\n\n"
                  "Build 2-3 decks for MY POOL and predict the opponent's 2-3 most likely decks.")
        messages = [{"role": "user", "content": prompt}]
        for n, (result, problems) in enumerate(fixes, 2):
            messages += [
                {"role": "assistant", "content": [
                    {"type": "text", "text": f"Thoughts {n}"},
                    {"type": "tool_use", "id": f"call-{n}", "name": "submit_decks", "input": result}]},
                {"role": "user", "content": [{
                    "type": "tool_result", "tool_use_id": f"call-{n}", "is_error": True,
                    "content": "These decks break the pool rules:\n- " + "\n- ".join(problems)
                               + "\nFix them and call submit_decks again with all decks."}]}]
        expected = [(sealed_sim.ANTHROPIC_URL,
                     json.dumps({"model": "some-model", "max_tokens": 16000, "system": sealed_sim.SYSTEM_PROMPT,
                                 "tools": [sealed_sim.SUBMIT_TOOL], "tool_choice": {"type": "auto"},
                                 "messages": messages[:1 + 2 * i]}),
                     {"x-api-key": self.KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                     600) for i in range(len(fixes) + 1)]
        self.assertEqual(self.calls[1:], expected)

    def files(self):
        return {p.relative_to(self.run_dir).as_posix(): p.read_text(encoding="utf-8")
                for p in self.run_dir.rglob("*") if p.is_file()}

    START = ("Fetching card text from Scryfall...\n  Scryfall: looking up 2 cards...\n"
             "Asking some-model to build the decks (this can take a minute or two)...\n")

    def finish_text(self):
        return ("\nAnalysis:\nGreen is deep.\n\nWrote 1 of your decks and 2 opponent decks to "
                f"{self.run_dir / 'decks'}\nRead {self.run_dir / 'decks.md'} to review them before simulating.\n")

    def test_a_clean_build(self):
        self.replies = [self.result()]
        self.build()
        self.check_requests()
        self.assertEqual(self.out.getvalue(), self.START + "  tokens used: 200 in, 2 out\n" + self.finish_text())
        files = self.files()
        self.assertEqual(sorted(files), ["card_cache.json", "claude_reply.json", "decks.md", "decks/me1_Stompy.dck",
                                         "decks/opp1_Burn.dck", "decks/opp2_Bolts.dck", "plan.json", "pools.json"])
        self.assertEqual(json.loads(files["claude_reply.json"]), self.result())
        self.assertEqual({side: {name: card["qty"] for name, card in pool.items()}
                          for side, pool in json.loads(files["pools.json"]).items()},
                         {"mine": {"Horta": 2}, "theirs": {"Lightning Bolt": 1}})
        self.assertEqual(files["decks/me1_Stompy.dck"],
                         "[metadata]\nName=Me1-Stompy\n[Main]\n2 Horta\n38 Forest\n[Sideboard]\n")
        plan = json.loads(files["plan.json"])
        self.assertEqual([d["label"] for d in plan["mine"] + plan["theirs"]], ["Me1 Stompy", "Opp1 Burn", "Opp2 Bolts"])
        self.assertNotIn(self.KEY, "".join(files.values()) + self.out.getvalue())

    def test_a_build_fixed_on_the_second_try(self):
        self.replies = [self.result(hortas=3), self.result()]
        self.build()
        problem = "My deck 'Stompy': 3x \"Horta\" but the pool only has 2"
        self.check_requests((self.result("Horta", hortas=3), [problem]))
        self.assertEqual(self.out.getvalue(),
                         self.START + "  tokens used: 200 in, 2 out\n  Fixing deck problems:\n    " + problem
                         + "\n  tokens used: 300 in, 3 out\n" + self.finish_text())
        files = self.files()
        self.assertEqual(json.loads(files["claude_reply.json"]), self.result())
        self.assertIn("\n2 Horta\n", files["decks/me1_Stompy.dck"])

    def test_a_build_that_fails_three_times(self):
        self.replies = [self.result(opp_forests=38) for _ in range(3)]
        problems = [f"Opponent deck '{name}': only 39 cards (needs at least 40)" for name in ("Burn", "Bolts")]
        with self.assertRaises(SystemExit) as cm:
            self.build()
        self.assertEqual(cm.exception.code,
                         "Claude's decks still had problems after two fixes:\n  " + "\n  ".join(problems))
        self.check_requests(*[(self.result("Horta", opp_forests=38), problems)] * 2)
        fixing = "  Fixing deck problems:\n    " + "\n    ".join(problems) + "\n"
        self.assertEqual(self.out.getvalue(), self.START + "  tokens used: 200 in, 2 out\n" + fixing
                         + "  tokens used: 300 in, 3 out\n" + fixing + "  tokens used: 400 in, 4 out\n")
        self.assertEqual(sorted(self.files()), ["card_cache.json", "claude_reply.json", "pools.json"])

    def test_a_pool_that_cannot_be_read_is_a_message_and_nothing_is_fetched(self):
        self.mine.write_text("Quantity,Name\n1,Horta,extra\n", encoding="utf-8")
        for path in (self.mine, self.dir / "gone.csv"):
            self.mine = path
            with self.subTest(path.name), self.assertRaises(SystemExit) as cm:
                self.build()
            self.assertIn(path.name, str(cm.exception.code))
        self.assertEqual(self.calls, [])

    def old_decks(self, name):
        path = self.run_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old", encoding="utf-8")

    def test_the_command_line_replaces_decks(self):
        for name in ("plan.json", "decks/me1_Stompy.dck"):
            self.old_decks(name)
        self.replies = [self.result()]
        self.build()
        self.check_requests()
        self.assertNotIn("old", self.files().values())

    def test_without_replace_decks_that_are_there_stop_the_build_before_anything_is_fetched(self):
        for name in ("plan.json", "decks/me1_Old.dck"):  # decks without a plan: their save was cut off halfway
            with self.subTest(name):
                self.old_decks(name)
                steps, error = self.build_decks(replace=False)
                self.assertEqual(str(error), "run already has deck files, so nothing was built. Make a new matchup for "
                                             "new decks.")
                self.assertEqual((steps, self.calls, self.files()), ([], [], {name: "old"}))
                (self.run_dir / name).unlink()
        self.replies = [self.result()]
        self.assertIsNone(self.build_decks(replace=False)[1])
        self.assertIn("plan.json", self.files())

    def test_without_replace_decks_that_turn_up_during_the_request_stay(self):
        for name in ("plan.json", "decks/me1_Stompy.dck"):
            with self.subTest(name):
                self.replies = [self.result()]

                def http_json(url, *args, **kwargs):
                    if url == sealed_sim.ANTHROPIC_URL:
                        self.old_decks(name)
                    return self.fake_http_json(url, *args, **kwargs)
                with mock.patch.object(sealed_sim, "http_json", http_json):
                    error = self.build_decks(replace=False)[1]
                self.assertEqual(str(error), "run already has deck files, so the new decks weren't saved. Claude's "
                                             "reply is still in claude_reply.json.")
                files = self.files()
                self.assertEqual(json.loads(files["claude_reply.json"]), self.result())
                self.assertEqual({file: text for file, text in files.items() if "deck" in file or "plan" in file},
                                 {name: "old"})
                (self.run_dir / name).unlink()

    def build_decks(self, **options):
        """The same build through the function the desktop app calls. Returns (progress steps, SimError or None)."""
        steps, error = [], None
        try:
            sealed_sim.build_decks(self.mine, self.opp, self.run_dir, "some-model", "They like red.",
                                   progress=lambda *step: steps.append((*step, len(self.calls))), **options)
        except sealed_sim.SimError as err:
            error = err
        return steps, error

    def test_progress_tells_each_step_as_it_is_reached(self):
        self.replies = [self.result(hortas=3), self.result()]
        steps, error = self.build_decks()
        self.assertIsNone(error)
        # Each with the requests made so far: the step is told before the wait it's about. My 8 Forests count.
        self.assertEqual(steps, [("pools", (10, 1), 0), ("cards", None, 1), ("building", None, 1),
                                 ("building", None, 2), ("checked", None, 3)])
        self.check_requests(
            (self.result("Horta", hortas=3), ["My deck 'Stompy': 3x \"Horta\" but the pool only has 2"]))
        self.assertIn("plan.json", self.files())

    def test_the_error_after_two_fixes_also_lists_the_problems(self):
        self.replies = [self.result(opp_forests=38) for _ in range(3)]
        steps, error = self.build_decks()
        self.assertEqual(error.problems, [f"Opponent deck '{name}': only 39 cards (needs at least 40)"
                                          for name in ("Burn", "Bolts")])
        self.assertEqual(str(error), "Claude's decks still had problems after two fixes:\n  "
                         + "\n  ".join(error.problems))
        self.assertEqual([name for name, *_ in steps], ["pools", "cards"] + ["building"] * 3)
        self.assertEqual(sealed_sim.SimError("Other").problems, [])

    def test_a_missing_key_stops_before_claude_is_asked_and_manual_needs_none(self):
        with mock.patch.dict(os.environ):
            del os.environ["ANTHROPIC_API_KEY"]
            with self.assertRaises(SystemExit) as cm:
                self.build()
            self.assertEqual(cm.exception.code, "Set the ANTHROPIC_API_KEY environment variable, or use --manual.")
            self.assertEqual(sorted(self.files()), ["card_cache.json", "pools.json"])
            self.out.truncate(0)
            self.out.seek(0)
            self.build("--manual")
        self.assertEqual([url for url, *_ in self.calls], [sealed_sim.SCRYFALL_COLLECTION])  # the second time: cached
        self.assertEqual(sorted(self.files()), ["card_cache.json", "pools.json", "prompt.md"])
        self.assertEqual(self.out.getvalue(), (
            "Fetching card text from Scryfall...\n"
            f"\nWrote {self.run_dir / 'prompt.md'}. Paste it into a Claude chat, save the JSON reply as "
            f"a file, then run:\n  python sealed_sim.py import --out {self.run_dir} --reply reply.json\n"))


class SlimCardTest(unittest.TestCase):
    def test_single_faced_card(self):
        card = {"name": "Horta", "mana_cost": "{3}{G}", "cmc": 4.0,
                "type_line": "Creature — Horta", "oracle_text": "Trample\nWard {2}",
                "power": "4", "toughness": "4", "rarity": "common", "color_identity": ["G"]}
        self.assertEqual(sealed_sim.slim_card(card), {
            "name": "Horta", "cost": "{3}{G}", "mv": 4.0, "type": "Creature — Horta",
            "pt": "4/4", "rarity": "common", "colors": "G", "text": "Trample / Ward {2}"})

    def test_transform_card_uses_front_face_name(self):
        card = {"name": "Delver of Secrets // Insectile Aberration", "layout": "transform",
                "cmc": 1.0, "type_line": "Creature — Human Wizard // Creature — Human Insect",
                "rarity": "common", "color_identity": ["U"],
                "card_faces": [
                    {"name": "Delver of Secrets", "mana_cost": "{U}",
                     "oracle_text": "Look at the top card.", "power": "1", "toughness": "1"},
                    {"name": "Insectile Aberration", "mana_cost": "",
                     "oracle_text": "Flying", "power": "3", "toughness": "2"}]}
        slim = sealed_sim.slim_card(card)
        self.assertEqual(slim["name"], "Delver of Secrets")
        self.assertEqual(slim["cost"], "{U}")
        self.assertEqual(slim["pt"], "1/1 // 3/2")
        self.assertEqual(slim["text"], "Look at the top card. // Flying")

    def test_split_card_keeps_full_name_and_colorless_is_c(self):
        card = {"name": "Fire // Ice", "layout": "split", "mana_cost": "{1}{R} // {1}{U}",
                "cmc": 4.0, "type_line": "Instant // Instant", "rarity": "uncommon",
                "color_identity": [],
                "card_faces": [{"name": "Fire", "mana_cost": "{1}{R}", "oracle_text": "Deal 2."},
                               {"name": "Ice", "mana_cost": "{1}{U}", "oracle_text": "Tap."}]}
        slim = sealed_sim.slim_card(card)
        self.assertEqual(slim["name"], "Fire // Ice")
        self.assertEqual(slim["cost"], "{1}{R} // {1}{U}")
        self.assertEqual(slim["colors"], "C")
        self.assertEqual(slim["pt"], "")


HORTA = {"name": "Horta", "cost": "{3}{G}", "mv": 4, "type": "Creature", "pt": "4/4",
         "rarity": "common", "colors": "G", "text": "Trample"}


class BuildPoolTest(unittest.TestCase):
    def test_combines_rows_skips_basics_and_marks_unknown_cards(self):
        entries = [
            {"qty": 2, "name": "Horta", "set": "", "number": "", "id": "id-1"},
            {"qty": 1, "name": "horta", "set": "", "number": "", "id": ""},
            {"qty": 5, "name": "Forest", "set": "", "number": "", "id": ""},
            {"qty": 1, "name": "Mystery Card", "set": "", "number": "", "id": ""},
        ]
        # A distinct by-name record proves the first row's ID lookup wins.
        cache = {"by_id": {"id-1": HORTA}, "by_name": {"horta": dict(HORTA, text="By-name record")}}
        self.assertEqual(sealed_sim.build_pool(entries, cache), {
            "Horta": {"qty": 3, "card": HORTA},
            "Mystery Card": {"qty": 1, "card": {
                "name": "Mystery Card", "cost": "?", "mv": 0, "type": "?", "pt": "",
                "rarity": "", "colors": "?", "text": "(card text not found)"}},
        })


POOL = {"Horta": {"qty": 2, "card": HORTA},
        "Lightning Bolt": {"qty": 1, "card": dict(HORTA, name="Lightning Bolt")}}


def deck(*items, name="Test"):
    return {"name": name, "main": [{"count": c, "name": n} for c, n in items]}


class ValidateDeckTest(unittest.TestCase):
    def test_legal_deck_normalises_names(self):
        d = deck((2, "horta"), (1, "Lightning Bolt"), (37, "Forest"))
        self.assertEqual(sealed_sim.validate_deck(d, POOL), [])
        self.assertEqual(d["main"][0]["name"], "Horta")

    def test_reports_each_problem(self):
        d = deck((2, "Horta"), (1, "HORTA"), (1, "Black Lotus"), (30, "forest"))
        self.assertEqual(sealed_sim.validate_deck(d, POOL), [
            '"Black Lotus" is not in this pool',
            '3x "Horta" but the pool only has 2',
            "only 34 cards (needs at least 40)",
        ])

    def test_validate_all_flags_missing_side_and_labels_errors(self):
        # Only my pool has Black Lotus, so swapping the pools would hide the opponent error.
        my_pool = {**POOL, "Black Lotus": {"qty": 40, "card": dict(HORTA, name="Black Lotus")}}
        result = {"my_decks": [], "opponent_decks": [deck((40, "Black Lotus"), name="Bad")]}
        self.assertEqual(sealed_sim.validate_all(result, my_pool, POOL), [
            "My decks: none submitted",
            "Opponent deck 'Bad': \"Black Lotus\" is not in this pool",
        ])

    def test_validate_all_checks_my_decks_against_my_pool(self):
        # Only the opponent pool has Black Lotus, so checking my decks against it would hide my error.
        opp_pool = {**POOL, "Black Lotus": {"qty": 40, "card": dict(HORTA, name="Black Lotus")}}
        result = {"my_decks": [deck((40, "Black Lotus"), name="Mine")], "opponent_decks": []}
        self.assertEqual(sealed_sim.validate_all(result, POOL, opp_pool), [
            "My deck 'Mine': \"Black Lotus\" is not in this pool",
            "Opponent decks: none submitted",
        ])


class SlugTest(unittest.TestCase):
    def test_slug(self):
        self.assertEqual(sealed_sim.slug("Me1 RG Landfall!"), "Me1-RG-Landfall")
        self.assertEqual(sealed_sim.slug("Opp2 W/U Fliers"), "Opp2-W-U-Fliers")
        self.assertEqual(sealed_sim.slug("!!!"), "deck")
        self.assertEqual(sealed_sim.slug("a" * 50), "a" * 40)


class ParseLogTest(unittest.TestCase):
    def test_counts_wins_by_seat_and_draws(self):
        text = ("java -jar forge.jar sim ...\n\n"
                "Game Result: Game 1 ended in 12345 ms. Ai(1)-Me1-RG-Landfall has won!\n"
                "Game Result: Game 2 ended in 2345 ms. Ai(2)-Opp1-WU-Fliers has won!\n"
                "Game Result: Game 3 ended in 999 ms. Ai(1)-Me1-RG-Landfall has won!\n"
                "Game Result: Game 4 ended in a Draw\n")
        self.assertEqual(sealed_sim.parse_log(text), ({1: 2, 2: 1}, 1))

    def test_no_results(self):
        self.assertEqual(sealed_sim.parse_log("Exception in thread main"), ({1: 0, 2: 0}, 0))


def win(game, seat=1):
    return f"Game Result: Game {game} ended in 10 ms. Ai({seat})-Deck{seat} has won!\n"


def draw(game):
    return f"Game Result: Game {game} ended in a Draw\n"


def game_results(n):
    return "".join(win(g) for g in range(1, n + 1))


def forge_games(cmd):
    """The number of games a Forge command asks for (its -n value)."""
    return int(cmd[cmd.index("-n") + 1])


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "forge"


def fixture(name):
    """A Forge 2.0.16 sample from issue #9 (full output, no -q); read_text takes an LF or CRLF checkout alike."""
    return (FIXTURES / name).read_text(encoding="utf-8")


class ParseGamesTest(unittest.TestCase):
    """Each game's first player, rounds and winner, by seat, from Forge's full output."""

    def test_the_play_order_spike_samples(self):
        # (seat that played first, rounds, winning seat) for games 1-5 of each sample.
        expected = {
            "sim_green_vs_red.txt": [(1, 11, 1), (2, 8, 1), (2, 11, 1), (2, 11, 1), (2, 9, 1)],
            "sim_red_vs_green.txt": [(1, 11, 2), (1, 9, 2), (1, 14, 2), (1, 11, 2), (1, 25, 2)],
            # A mirror: both players have the same deck name, so only the seat tells them apart.
            "sim_green_vs_green.txt": [(1, 18, 2), (1, 34, 1), (2, 34, 2), (1, 34, 1), (2, 34, 2)],
            "sim_green_vs_lands.txt": [(2, 5, 1), (2, 6, 1), (2, 6, 1), (2, 6, 1), (2, 6, 1)],
            "sim_lands_vs_red.txt": [(2, 6, 2), (1, 6, 2), (1, 5, 2), (1, 6, 2), (1, 5, 2)],
        }
        for name, games in expected.items():
            text = fixture(name)
            for newline in ("\n", "\r\n"):
                with self.subTest(name, newline=repr(newline)):
                    parsed = sealed_sim.parse_games(text.replace("\n", newline))
                    self.assertEqual([(g["first"], g["rounds"], g["winner"]) for g in parsed], games)

    def test_a_game_with_no_first_player_line_and_a_draw(self):
        text = ("Turn: Turn 1 (Ai(2)-Opp)\nTurn: Turn 10 (Ai(1)-Me)\nGame Outcome: Turn 7\n" + win(1, seat=1)
                + draw(2) + "Turn: Turn 1 (Ai(1)-Me)\nGame Outcome: Turn 9\n" + win(3, seat=2))
        self.assertEqual(sealed_sim.parse_games(text), [
            {"first": 2, "rounds": 7, "winner": 1},
            {"first": None, "rounds": None, "winner": None},  # as in a log from Forge's -q mode
            {"first": 1, "rounds": 9, "winner": 2},
        ])


class BrokenStderr(io.StringIO):
    """A stderr nobody reads any more (a closed pipe): every write fails."""

    def write(self, text):
        raise BrokenPipeError(32, "Broken pipe")


class FakeForge:
    """Stands in for subprocess.Popen. script(proc) returns Forge's stdout, or (stdout, stderr).

    A script plays a Forge still running by raising TimeoutExpired; proc.timeouts[-1] is the wait asked for.
    kill() sets kill_tried and killed; ending the whole process tree (kill_tree) sets tree_killed too. With
    kill_denied set, the OS won't end it: kill() raises PermissionError. hung records a wait() that would never
    return.
    """
    pids = itertools.count(1000)

    def __init__(self, cmd, script, **kwargs):
        self.cmd, self.script, self.kwargs = cmd, script, kwargs
        self.timeouts, self.killed, self.returncode = [], threading.Event(), None
        self.tree_killed, self.pid, self.kill_denied, self.hung = threading.Event(), next(self.pids), False, False
        self.kill_tried = threading.Event()

    def communicate(self, timeout=None):
        self.timeouts.append(timeout)
        if len(self.timeouts) > 50:
            raise AssertionError("Forge was never ended")  # fail rather than spin forever
        output = self.script(self)
        if self.returncode is None:
            self.returncode = 0
        return output if isinstance(output, tuple) else (output, "")

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:  # still running
            if timeout is None:
                self.hung = True
                raise AssertionError("wait() without a timeout on a running Forge would never return")
            raise subprocess.TimeoutExpired(self.cmd, timeout)
        return self.returncode

    def kill(self):
        self.kill_tried.set()
        if self.kill_denied:
            raise PermissionError(5, "Access is denied")
        self.killed.set()
        if self.returncode is None:
            self.returncode = -9


def runs_until_killed(proc, output=""):
    """Play a Forge still running: each wait times out until kill(), which closes its pipes."""
    if not proc.killed.wait(proc.timeouts[-1]):
        raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])
    return output


def pipes_held(proc):
    """Play a Forge whose pipes stay open even after kill(), as when a wrapper's Java outlives it.

    Like POSIX, each TimeoutExpired carries the raw bytes read so far.
    """
    timeout = proc.timeouts[-1]
    if timeout is None:
        raise AssertionError("communicate() without a timeout would hang here")
    time.sleep(min(timeout, 0.05))
    raise subprocess.TimeoutExpired(proc.cmd, timeout, output=b"Forge starting\n",
                                    stderr=b"Exception in thread main\n")


def jumping_clock():
    """Patch sealed_sim's monotonic clock so each reading is 1000 s later: a batch's deadline passes at once."""
    clock = itertools.count(0, 1000)
    return mock.patch.object(sealed_sim, "time", types.SimpleNamespace(time=time.time, monotonic=lambda: next(clock)))


def assert_wait_budgets(test, proc):
    """Forge's whole process tree was ended; each wait before that took _POLL_SECS, the drain after it _DRAIN_SECS."""
    test.assertTrue(proc.tree_killed.is_set())
    test.assertEqual(proc.timeouts, [sealed_sim._POLL_SECS] * (len(proc.timeouts) - 1) + [sealed_sim._DRAIN_SECS])


def first_deck(cmd):
    """The deck a Forge command seats first (after -d)."""
    return cmd[cmd.index("-d") + 1]


@contextlib.contextmanager
def fake_forge(script, launches, taskkill=None):
    """Patch subprocess.Popen with FakeForge; each process started is appended to launches.

    kill_tree is replaced by ends_tree. Given taskkill, the real kill_tree runs its Windows path instead,
    and taskkill(proc) plays taskkill.exe on the FakeForge with that PID.
    """
    def popen(cmd, **kwargs):
        proc = FakeForge(cmd, script, **kwargs)
        launches.append(proc)
        return proc

    def run(cmd, **kwargs):
        taskkill(next(p for p in launches if str(p.pid) == cmd[-1]))
        return subprocess.CompletedProcess(cmd, 0)
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(sealed_sim.subprocess, "Popen", popen))
        if taskkill:
            stack.enter_context(mock.patch.object(sealed_sim, "_WINDOWS", True))
            stack.enter_context(mock.patch.object(sealed_sim.subprocess, "run", run))
        else:
            stack.enter_context(mock.patch.object(sealed_sim, "kill_tree", ends_tree))
        yield


def ends_tree(proc):
    """What taskkill /F /T does to a FakeForge: end it and its whole tree, unless the OS won't."""
    if not proc.kill_denied:
        proc.tree_killed.set()
        proc.kill()


class KillTreeTest(unittest.TestCase):
    """kill_tree ends a Forge launch and every process it started (a java launcher's real Java, a wrapper's
    Java), then the launch itself. It never raises: the process may already be gone."""

    def kill_tree(self, windows, error=None, system_root=r"D:\Win", kill_error=None, running=True):
        """Run kill_tree on a fake process 4321; return the calls it made, in order. What it printed is in self.err.

        error is raised by taskkill or killpg, kill_error by proc.kill(); running is whether the process is
        still running when kill_tree checks.
        """
        calls = mock.Mock()
        calls.run.return_value = subprocess.CompletedProcess([], 128)  # taskkill's "not found" is ignored
        calls.run.side_effect = calls.killpg.side_effect = error
        calls.proc.pid = 4321
        calls.proc.kill.side_effect = kill_error
        calls.proc.poll.return_value = None if running else 1
        calls.proc.wait.side_effect = subprocess.TimeoutExpired("forge", 1) if running else None
        with mock.patch.object(sealed_sim, "_WINDOWS", windows), mock.patch.dict(os.environ), \
                mock.patch.object(sealed_sim.subprocess, "run", calls.run), \
                mock.patch.object(sealed_sim.os, "killpg", calls.killpg, create=True), \
                mock.patch.object(sealed_sim.signal, "SIGKILL", 9, create=True), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as self.err:
            os.environ.pop("SystemRoot", None)
            if system_root:
                os.environ["SystemRoot"] = system_root
            sealed_sim.kill_tree(calls.proc)
        return calls.mock_calls

    def test_windows_ends_the_tree_with_system32_taskkill_as_a_list_without_a_shell(self):
        # An absolute path, so no taskkill.exe in the current folder or on PATH runs in its place.
        for root, taskkill in ((r"D:\Win", r"D:\Win\System32\taskkill.exe"),
                               (None, r"C:\Windows\System32\taskkill.exe")):
            with self.subTest(SystemRoot=root):
                self.assertEqual(self.kill_tree(windows=True, system_root=root), [
                    mock.call.run([taskkill, "/F", "/T", "/PID", "4321"], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=sealed_sim._DRAIN_SECS),
                    mock.call.proc.kill()])

    def test_windows_taskkill_missing_or_stuck_raises_nothing_and_still_kills_the_launch(self):
        for error in (FileNotFoundError("taskkill.exe"), subprocess.TimeoutExpired("taskkill.exe", 10)):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self.kill_tree(windows=True, error=error)[-1], mock.call.proc.kill())

    def test_posix_kills_the_process_group(self):
        self.assertEqual(self.kill_tree(windows=False), [mock.call.killpg(4321, 9), mock.call.proc.kill()])

    def test_posix_group_gone_or_denied_raises_nothing_and_still_kills_the_launch(self):
        for error in (ProcessLookupError(), PermissionError()):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self.kill_tree(windows=False, error=error),
                                 [mock.call.killpg(4321, 9), mock.call.proc.kill()])

    def test_posix_still_kills_the_group_after_the_launch_exited(self):
        # A forge.sh that exited can leave its Java in the group, holding the pipes; the group ID isn't
        # reused while that Java lives, and an empty group only raises ProcessLookupError.
        self.assertEqual(self.kill_tree(windows=False, running=False),
                         [mock.call.killpg(4321, 9), mock.call.proc.kill()])

    def test_a_launch_the_os_wont_end_is_named_on_stderr_without_raising(self):
        warning = "Couldn't stop Forge (process 4321); end it yourself.\n"
        for windows in (True, False):
            # Not running: kill() was refused because it was already dying, as right after a taskkill.
            for running, printed in ((True, warning), (False, "")):
                with self.subTest(windows=windows, running=running):
                    # Every stage denied: taskkill exits with an error (or killpg raises), then kill() raises.
                    self.kill_tree(windows, error=None if windows else PermissionError(),
                                   kill_error=PermissionError(5, "Access is denied"), running=running)
                    self.assertEqual(self.err.getvalue(), printed)


class RunBatchResumeTest(TempDirTest):
    """Re-running sim reuses a batch log only if it matches this batch and has every game."""
    GAMES = 4

    def setUp(self):
        super().setUp()
        self.decks = self.dir / "decks"
        self.decks.mkdir()
        for name in ("me1.dck", "opp1.dck"):
            (self.decks / name).write_text(f"[metadata]\nName={name}\n[Main]\n40 Forest\n", encoding="utf-8")
        self.job = {"i": 0, "j": 0, "games": self.GAMES, "me_seat": 1,
                    "first": "me1.dck", "second": "opp1.dck", "log": self.dir / "m1_o1_b001.log"}

    def run_batch(self, results=GAMES, game_timeout=None, fresh=False, script=None):
        """Run the batch against a fake Forge that reports `results` games; return its commands."""
        self.launches, self.live, self.halt = [], [], mock.Mock()
        args = argparse.Namespace(fresh=fresh, format="constructed", game_timeout=game_timeout)
        with fake_forge(script or (lambda proc: game_results(results)), self.launches):
            self.result = sealed_sim.run_batch(self.job, ["forge"], self.dir, self.decks, args,
                                               lambda: False, self.live, self.halt)
        return [proc.cmd for proc in self.launches]

    def rewrite_results(self, results):
        """Keep the log's fingerprint and command lines; replace Forge's output with `results`."""
        log = self.job["log"]
        head = log.read_text(encoding="utf-8").splitlines()[:2]
        log.write_text("\n".join(head) + "\n\n" + results, encoding="utf-8")

    def test_matching_complete_log_is_reused(self):
        self.assertEqual(len(self.run_batch()), 1)
        self.assertEqual(self.live, [], "a finished Forge process stayed in live")
        first, command = self.job["log"].read_text(encoding="utf-8").splitlines()[:2]
        self.assertRegex(first, r"^fingerprint: [0-9a-f]{64}$")
        self.assertTrue(command.startswith("forge sim -D "), command)
        self.assertEqual(self.run_batch(), [])

    def test_mixed_complete_log_is_reused_with_its_results(self):
        self.run_batch()
        self.rewrite_results(win(1, seat=1) + win(2, seat=2) + draw(3) + win(4, seat=1))
        self.assertEqual(self.run_batch(), [])
        _, wins, draws, _, cached, games = self.result
        self.assertEqual((wins, draws, cached), ({1: 2, 2: 1}, 1, True))
        self.assertEqual([g["winner"] for g in games], [1, 2, None, 1])

    def test_forge_runs_without_q_and_a_log_from_the_old_q_command_runs_again(self):
        old = ["forge", "sim", "-D", str(self.decks.resolve()), "-d", "me1.dck", "opp1.dck",
               "-n", str(self.GAMES), "-f", "constructed", "-q"]
        self.job["log"].write_text(sealed_sim.batch_fingerprint(old, self.decks, self.job) + "\n" + " ".join(old)
                                   + "\n\n" + game_results(self.GAMES), encoding="utf-8")
        calls = self.run_batch()
        self.assertEqual(len(calls), 1)
        self.assertNotIn("-q", calls[0])

    def test_the_log_keeps_only_each_games_lines_and_a_rerun_reads_the_same_games(self):
        self.job["games"] = 5
        sample = fixture("sim_green_vs_green.txt")
        self.run_batch(script=lambda proc: (sample, "card warning\n"))
        kept = [line for line in sample.splitlines()
                if line.startswith(("Turn: Turn 1 (", "Game Outcome:", "Match Result:", "Game Result:"))]
        log = self.job["log"].read_text(encoding="utf-8").splitlines()
        self.assertRegex(log[0], r"^fingerprint: [0-9a-f]{64}$")
        self.assertEqual(log[2:], [""] + kept + ["", "--- stderr ---", "card warning"])
        self.assertEqual(len(kept), 5 * 7)  # per game: Turn 1, four Game Outcome lines, Match and Game Result
        _, wins, draws, _, cached, games = self.result
        self.assertEqual((wins, draws, cached), ({1: 2, 2: 3}, 0, False))
        self.assertEqual(games, sealed_sim.parse_games(sample))
        self.assertEqual(self.run_batch(), [])  # resumed from the kept lines alone
        self.assertEqual(self.result[1:], ({1: 2, 2: 3}, 0, 0.0, True, games))

    def test_a_batch_short_of_results_also_keeps_the_end_of_forges_output(self):
        noise = "".join(f"Phase: step {k}\n" for k in range(500))  # far more than 2,500 characters
        self.run_batch(script=lambda proc: (win(1) + noise + "java.lang.OutOfMemoryError\n", "stderr text\n"))
        log = self.job["log"].read_text(encoding="utf-8")
        self.assertTrue(log.endswith("Phase: step 499\njava.lang.OutOfMemoryError\n\n--- stderr ---\nstderr text\n"),
                        log[-200:])
        self.assertNotIn("Phase: step 0\n", log)
        self.assertLess(len(log), 3200)
        self.assertEqual(self.result[1:3], ({1: 1, 2: 0}, 0))

    def test_log_without_each_game_exactly_once_runs_again(self):
        cases = {
            "game repeated, game 4 missing": win(1) + win(2) + win(2) + win(3),
            "win and draw for one game": win(1) + win(2) + win(3) + draw(3),
            "extra game 5": game_results(self.GAMES) + win(5),
            "extra game 0": win(0) + game_results(self.GAMES),
            # parse_log only scores seats 1 and 2, so a seat-3 winner is a missing game.
            "winner in seat 3": win(1) + win(2, seat=2) + draw(3) + win(4, seat=3),
        }
        for name, results in cases.items():
            with self.subTest(name):
                self.run_batch()
                self.rewrite_results(results)
                calls = self.run_batch()
                self.assertEqual(len(calls), 1)
                self.assertFalse(self.result[4], "run_batch reported a cache hit")
                # The whole batch runs again, not just the missing games.
                cmd = calls[0]
                self.assertEqual(cmd[cmd.index("-n") + 1], str(self.GAMES))

    def test_fresh_ignores_a_matching_log(self):
        self.run_batch()
        self.assertEqual(len(self.run_batch(fresh=True)), 1)

    def test_changed_deck_runs_again(self):
        for name in ("opp1.dck", "me1.dck"):
            with self.subTest(name):
                self.run_batch()
                (self.decks / name).write_text("[metadata]\nName=x\n[Main]\n40 Island\n", encoding="utf-8")
                self.assertEqual(len(self.run_batch()), 1)

    def test_changed_forge_command_runs_again(self):
        self.run_batch()
        self.assertEqual(len(self.run_batch(game_timeout=60)), 1)

    def test_short_batch_runs_again(self):
        self.run_batch(results=self.GAMES - 1)
        self.assertEqual(len(self.run_batch()), 1)

    def test_old_log_without_fingerprint_runs_again(self):
        self.job["log"].write_text("forge sim -D decks -d me1.dck opp1.dck -n 4 -f constructed -q\n\n"
                                   + game_results(self.GAMES), encoding="utf-8")
        self.assertEqual(len(self.run_batch()), 1)

    def test_missing_deck_still_runs_forge_every_time(self):
        # Forge reports the missing deck, so sim still ends with its usual error message.
        (self.decks / "opp1.dck").unlink()
        self.assertEqual(len(self.run_batch()), 1)
        self.assertEqual(self.job["log"].read_text(encoding="utf-8").splitlines()[0],
                         "fingerprint: unavailable")
        self.assertEqual(len(self.run_batch()), 1)

    def test_unreadable_deck_still_runs_forge(self):
        # A folder where the deck file should be cannot be read as a file.
        (self.decks / "opp1.dck").unlink()
        (self.decks / "opp1.dck").mkdir()
        self.assertEqual(len(self.run_batch()), 1)

    def test_forge_is_launched_with_list_args_no_shell_and_ended_at_the_batch_deadline(self):
        def script(proc):
            if not proc.killed.is_set():
                raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])  # still running
            return ""
        for game_timeout, deadline in ((None, self.GAMES * 300 + 600), (60, self.GAMES * 60 + 600)):
            for wall_jump in (10 ** 6, -10 ** 6):  # the wall clock leaps; only the monotonic clock may count
                with self.subTest(game_timeout=game_timeout, wall_jump=wall_jump):
                    readings = iter([0, deadline - 1, deadline + 1])
                    clock = types.SimpleNamespace(time=itertools.count(0, wall_jump).__next__,
                                                  monotonic=lambda: next(readings, deadline + 1))
                    with mock.patch.object(sealed_sim, "time", clock):
                        self.run_batch(game_timeout=game_timeout, fresh=True, script=script)
                    proc = self.launches[0]
                    self.assertIsInstance(proc.cmd, list)
                    # Its own session on Mac/Linux, so kill_tree can end its process group (Windows ignores it).
                    self.assertEqual(proc.kwargs, {"cwd": self.dir, "stdout": subprocess.PIPE,
                                                   "stderr": subprocess.PIPE, "text": True, "errors": "replace",
                                                   "start_new_session": True})
                    # Still running a second before the deadline, killed a second after: two waits, then the drain.
                    assert_wait_budgets(self, proc)
                    self.assertEqual(len(proc.timeouts), 3, proc.timeouts)

    def test_timed_out_batch_is_killed_and_logged_with_its_output(self):
        def script(proc):
            if not proc.killed.is_set():
                raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])  # still running
            return win(1), "java.lang.OutOfMemoryError\n"
        with jumping_clock():
            self.run_batch(script=script)
        self.assertTrue(self.launches[0].tree_killed.is_set())
        self.assertTrue(self.job["log"].read_text(encoding="utf-8").endswith(
            win(1) + "\n--- stderr ---\njava.lang.OutOfMemoryError\n\n--- batch timed out ---"))
        # Short of results, the log also keeps the end of Forge's output; its result line still counts once.
        _, wins, draws, _, cached, games = self.result
        self.assertEqual((wins, draws, cached, len(games)), ({1: 1, 2: 0}, 0, False, 1))
        self.assertEqual(self.live, [])

    def test_batch_past_its_deadline_is_ended_even_if_its_pipes_stay_open(self):
        # The launch itself exited (a launcher or wrapper), but Java it left holds the pipes.
        with jumping_clock():
            self.run_batch(script=pipes_held)
        assert_wait_budgets(self, self.launches[0])
        # What the drain read before it gave up, stderr included, is kept, and the run goes on.
        self.assertTrue(self.job["log"].read_text(encoding="utf-8").endswith(
            "Forge starting\n\n--- stderr ---\nException in thread main\n\n--- batch timed out ---"))
        self.assertEqual(self.live, [])
        self.halt.assert_not_called()


class RunSimTest(TempDirTest):
    """run_sim plays the chosen pairs: one test game per pair first, then the batches."""

    def setUp(self):
        super().setUp()
        (self.dir / "decks").mkdir()
        for name in ("me1.dck", "me2.dck", "opp1.dck", "opp2.dck"):
            (self.dir / "decks" / name).write_text(f"[metadata]\nName={name}\n[Main]\n40 Forest\n", encoding="utf-8")
        self.write("forge.jar", "")
        self.plan = {"mine": [{"label": "Me1 RG", "file": "me1.dck"}, {"label": "Me2 UB", "file": "me2.dck"}],
                     "theirs": [{"label": "Opp1 WU", "file": "opp1.dck"}, {"label": "Opp2 BR", "file": "opp2.dck"}]}
        self.args = argparse.Namespace(out=str(self.dir), forge=str(self.dir / "forge.jar"), java_mem="2g",
                                       games=4, batch=2, workers=2, format="constructed", game_timeout=300,
                                       fresh=False)
        self.launches, self.progress = [], []

    def run_sim(self, pairs, script=None, cancel=None, taskkill=None):
        script = script or (lambda proc: game_results(forge_games(proc.cmd)))
        with fake_forge(script, self.launches, taskkill), mock.patch("sys.stdout", new_callable=io.StringIO):
            return sealed_sim.run_sim(self.plan, pairs, self.args, lambda *call: self.progress.append(call), cancel)

    def logs(self):
        return sorted(p.name for p in (self.dir / "logs").iterdir())

    def test_cancel_before_the_start_runs_nothing(self):
        cancel = threading.Event()
        cancel.set()
        self.assertIsNone(self.run_sim([(0, 0), (1, 1)], cancel=cancel))
        self.assertEqual((self.launches, self.progress, self.logs()), ([], [], []))

    def test_cancel_mid_run_starts_no_new_batch_and_ends_the_running_ones(self):
        self.args.games = 6  # three batches of 2 for the two workers
        cancel, lock, running = threading.Event(), threading.Lock(), []

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return win(1)  # the test game passes
            with lock:
                if proc not in running:
                    running.append(proc)
                    if len(running) == 2:
                        cancel.set()  # Cancel pressed while both workers run a batch
            # Even complete-looking output from a killed batch must not be kept.
            return runs_until_killed(proc, game_results(2))
        self.assertIsNone(self.run_sim([(0, 0)], script, cancel))
        self.assertEqual(len(self.launches), 3, "a batch started after cancel")
        self.assertTrue(all(proc.tree_killed.is_set() for proc in running), "a running Forge was not ended")
        self.assertEqual(self.progress, [])
        self.assertEqual(self.logs(), ["probe_m1_o1.log"])

    def test_cancel_ends_a_batch_whose_pipes_stay_open_promptly(self):
        self.args.workers = 1
        cancel = threading.Event()

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return win(1)
            cancel.set()  # Cancel pressed while the batch runs
            return pipes_held(proc)
        started = time.monotonic()
        self.assertIsNone(self.run_sim([(0, 0)], script, cancel))
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 2], "a batch started after cancel")
        assert_wait_budgets(self, self.launches[1])
        self.assertEqual(self.logs(), ["probe_m1_o1.log"])

    def test_cancel_ends_a_java_launcher_and_its_real_java_promptly(self):
        # `java` can be a launcher (Oracle's javapath on Windows): the real Java it starts holds Forge's pipes
        # until the whole process tree is ended, so killing only the launcher waits out the drain.
        self.args.workers = 1
        cancel = threading.Event()

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return win(1)
            cancel.set()  # Cancel pressed while the batch runs
            if not proc.tree_killed.wait(proc.timeouts[-1]):
                raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])
            return ""
        started = time.monotonic()
        self.assertIsNone(self.run_sim([(0, 0)], script, cancel))
        self.assertLess(time.monotonic() - started, 2)
        self.assertTrue(self.launches[1].tree_killed.is_set())

    def test_a_launch_both_the_run_and_its_worker_stop_is_ended_once(self):
        # On cancel the run's own stop is still inside a slow taskkill when the batch's worker wakes from its
        # poll and sees the run stopping too: only one of them may end the launch.
        self.args.workers = 1
        cancel, taskkill_started, worker_tried = threading.Event(), threading.Event(), threading.Event()
        tree_kills = []

        def taskkill(proc):
            tree_kills.append(proc)
            if len(tree_kills) == 1:
                taskkill_started.set()
                worker_tried.wait(5)  # slow: the worker reaches its next poll timeout meanwhile
            ends_tree(proc)

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return win(1)
            if proc.timeouts[-1] == sealed_sim._POLL_SECS:
                cancel.set()  # Cancel pressed while the batch runs
                taskkill_started.wait(5)  # the run's own stop reaches this Forge first
                raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])
            worker_tried.set()  # the worker is past its own stop and draining the output
            return runs_until_killed(proc)
        started = time.monotonic()
        self.assertIsNone(self.run_sim([(0, 0)], script, cancel, taskkill))
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(tree_kills, [self.launches[1]], "one launch was ended more than once")
        self.assertEqual(self.logs(), ["probe_m1_o1.log"])

    def test_a_forge_the_os_wont_end_is_named_and_the_others_still_end(self):
        # A failed test game stops the run while two others still run, and the OS won't end one of those
        # (taskkill and kill() both denied). The run's own error still surfaces, the other Forge still ends,
        # the stuck one is named on stderr, and no wait without a time limit hangs on it. Naming it is best
        # effort: a stderr that can't be written to changes nothing else.
        self.args.workers = 3
        for stderr in (io.StringIO(), BrokenStderr()):
            with self.subTest(stderr=type(stderr).__name__):
                self.launches.clear()
                all_running = threading.Barrier(3, timeout=5)

                def script(proc):
                    if "opp1.dck" in proc.cmd:
                        proc.kill_denied = True
                    if len(proc.timeouts) == 1:
                        all_running.wait()
                    if "me2.dck" in proc.cmd:
                        return "java.lang.RuntimeException: Card Glorpbat not found\n"
                    if proc.kill_denied:
                        proc.kill_tried.wait(5)  # the run's own stop reaches it first, as it usually does
                        return pipes_held(proc)
                    return runs_until_killed(proc, win(1))
                with mock.patch("sys.stderr", stderr), self.assertRaises(sealed_sim.SimError) as cm:
                    self.run_sim([(0, 0), (0, 1), (1, 1)], script, taskkill=ends_tree)
                self.assertIn("Card Glorpbat not found", str(cm.exception))
                stuck = next(p for p in self.launches if "opp1.dck" in p.cmd)
                other = next(p for p in self.launches if "me1.dck" in p.cmd and "opp2.dck" in p.cmd)
                if not isinstance(stderr, BrokenStderr):
                    self.assertEqual(stderr.getvalue(), f"Couldn't stop Forge (process {stuck.pid}); end it yourself.\n")
                self.assertTrue(other.tree_killed.is_set(), "the other running Forge was not ended")
                self.assertFalse(stuck.hung, "a wait without a time limit hung on the Forge that couldn't be stopped")

    def test_a_batch_past_its_deadline_whose_forge_cant_be_stopped_stops_the_run(self):
        # The run isn't stopping, but the OS won't end a batch's Forge after its time limit (taskkill and kill()
        # both denied). Starting the next batch beside it would pile up Forge processes past --workers, so the
        # run stops with an error naming it. Its two waits are bounded, and no log is kept for it.
        self.args.workers = 1  # games=4, batch=2: two batches after the test game

        def script(proc):
            if forge_games(proc.cmd) == 1:
                return win(1)
            proc.kill_denied = True
            return pipes_held(proc)
        # The error names the command that resumes: goldfish's own, else sim (re-running all would rebuild).
        for command, resume in ((None, "sim"), ("sim", "sim"), ("all", "sim"), ("goldfish", "goldfish")):
            with self.subTest(command=command):
                self.launches.clear()
                if command:
                    self.args.command = command
                started = time.monotonic()
                with jumping_clock(), mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                        self.assertRaises(sealed_sim.SimError) as cm:
                    self.run_sim([(0, 0)], script, taskkill=ends_tree)
                self.assertLess(time.monotonic() - started, 2)
                self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 2],
                                 "a batch started beside the stuck Forge")
                stuck = self.launches[1]
                self.assertIn(f"Forge (process {stuck.pid})", str(cm.exception))
                self.assertIn(f"run {resume} again to resume", str(cm.exception))
                # kill_tree names it once on stderr; the error says why the run stopped and how to resume.
                self.assertEqual(err.getvalue(), f"Couldn't stop Forge (process {stuck.pid}); end it yourself.\n")
                self.assertFalse(stuck.hung)
                self.assertEqual(stuck.timeouts[-1], sealed_sim._DRAIN_SECS)
                self.assertEqual(self.logs(), ["probe_m1_o1.log"])

    def test_a_test_game_error_only_on_stderr_reaches_the_message(self):
        def script(proc):
            if not proc.killed.is_set():
                raise subprocess.TimeoutExpired(proc.cmd, proc.timeouts[-1])  # hangs until its deadline
            return "", "java.lang.RuntimeException: Card Glorpbat not found\n"
        with jumping_clock(), self.assertRaises(sealed_sim.SimError) as cm:
            self.run_sim([(0, 0)], script)
        self.assertIn("Card Glorpbat not found", str(cm.exception))

    def test_a_failed_test_game_ends_the_test_game_still_running(self):
        slow_started = threading.Event()

        def script(proc):
            if "opp1.dck" in proc.cmd:
                slow_started.set()
                return runs_until_killed(proc, win(1))
            slow_started.wait(5)
            return "java.lang.RuntimeException: Card Glorpbat not found\n"
        with self.assertRaises(sealed_sim.SimError):
            self.run_sim([(0, 0), (0, 1)], script)
        self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 1], "a full batch started")
        slow = [p for p in self.launches if "opp1.dck" in p.cmd]
        self.assertTrue(slow[0].tree_killed.is_set(), "the other test game's Forge was not ended")

    def test_ctrl_c_mid_run_exits_130_and_a_rerun_plays_only_the_unfinished_batch(self):
        self.write("plan.json", json.dumps({"mine": self.plan["mine"][:1], "theirs": self.plan["theirs"][:1]}))
        first_log = self.dir / "logs" / "m1_o1_b001.log"

        def script(proc):
            if forge_games(proc.cmd) == 1 or first_deck(proc.cmd) == "me1.dck":
                return game_results(forge_games(proc.cmd))  # the test game and batch 1 finish
            if len(proc.timeouts) == 1:  # batch 2 is running: Ctrl+C once batch 1's log is written
                for _ in range(500):
                    if first_log.exists():
                        break
                    time.sleep(0.01)
                _thread.interrupt_main()
            return runs_until_killed(proc, game_results(2))
        with fake_forge(script, self.launches), mock.patch("sys.stdout", new_callable=io.StringIO), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, self.assertRaises(SystemExit) as cm:
            sealed_sim.cmd_sim(self.args)
        self.assertEqual(cm.exception.code, 130)
        self.assertEqual(err.getvalue(), "Stopped. Finished batches are kept; run sim again to resume.\n")
        batch2 = [p for p in self.launches if forge_games(p.cmd) == 2 and first_deck(p.cmd) == "opp1.dck"]
        self.assertTrue(batch2[0].tree_killed.is_set(), "the running Forge was not ended")
        self.assertEqual(self.logs(), ["m1_o1_b001.log", "probe_m1_o1.log"])
        self.assertFalse((self.dir / "results.txt").exists())

        # Running sim again reuses batch 1's log and plays only batch 2 (after the test game).
        self.launches.clear()
        with fake_forge(lambda proc: game_results(forge_games(proc.cmd)), self.launches), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            sealed_sim.cmd_sim(self.args)
        self.assertEqual([(forge_games(p.cmd), first_deck(p.cmd)) for p in self.launches],
                         [(1, "me1.dck"), (2, "opp1.dck")])
        self.assertIn("(from earlier run)", out.getvalue())
        self.assertTrue((self.dir / "results.txt").exists())

    def test_progress_is_reported_for_every_batch(self):
        pairs = [(0, 0), (1, 0)]
        logs = ("m1_o1_b001.log", "m1_o1_b002.log", "m2_o1_b001.log", "m2_o1_b002.log")
        for cached in (False, True):  # the second run reuses every batch log
            with self.subTest(cached=cached):
                self.progress.clear()
                stats = self.run_sim(pairs)
                self.assertEqual(sorted(done for done, *_ in self.progress), [2, 4, 6, 8])
                self.assertEqual({(total, job["log"].name, was_cached)
                                  for _, total, job, was_cached, _ in self.progress},
                                 {(8, name, cached) for name in logs})
                # The fake Forge always lets seat 1 win, and seats alternate between batches. It logs no
                # first player, so its games count in the totals but not on the play or on the draw.
                self.assertEqual(stats, {pair: {"me": 2, "opp": 2, "draws": 0, "missing": 0,
                                                "on_play_wins": 0, "on_play_games": 0,
                                                "on_draw_wins": 0, "on_draw_games": 0,
                                                "tally": {(None, True, None): 2, (None, False, None): 2}}
                                         for pair in pairs})
        self.assertEqual([forge_games(p.cmd) for p in self.launches].count(1), 4, "one test game per pair per run")
        self.assertEqual(self.logs(), sorted(logs + ("probe_m1_o1.log", "probe_m2_o1.log")))

    def test_on_the_play_and_on_the_draw_come_from_each_games_first_player(self):
        self.args.games, self.args.batch = 10, 5
        samples = {"me1.dck": fixture("sim_green_vs_red.txt"),     # batch 1: my deck in seat 1
                   "opp1.dck": fixture("sim_green_vs_green.txt")}  # batch 2: my deck in seat 2

        def script(proc):
            return win(1) if forge_games(proc.cmd) == 1 else samples[first_deck(proc.cmd)]
        stats = self.run_sim([(0, 0)], script)
        # Batch 1: on the play in game 1 (won), on the draw in games 2-5 (won all four).
        # Batch 2: on the play in games 3 and 5 (won both), on the draw in games 1, 2 and 4 (won game 1).
        # The tally keeps each game as (side, won, rounds), for the goldfish report.
        self.assertEqual(stats, {(0, 0): {"me": 8, "opp": 2, "draws": 0, "missing": 0,
                                          "on_play_wins": 3, "on_play_games": 3,
                                          "on_draw_wins": 5, "on_draw_games": 7,
                                          "tally": {("on_play", True, 11): 1, ("on_play", True, 34): 2,
                                                    ("on_draw", True, 8): 1, ("on_draw", True, 9): 1,
                                                    ("on_draw", True, 11): 2, ("on_draw", True, 18): 1,
                                                    ("on_draw", False, 34): 2}}})

    def test_a_draw_counts_on_neither_side_and_a_one_sided_matchup_falls_back_to_all_games(self):
        self.plan = {"mine": self.plan["mine"][:1], "theirs": self.plan["theirs"][:1]}
        self.args.games = self.args.batch = 2  # one batch, my deck in seat 1
        output = ("Turn: Turn 1 (Ai(1)-Me1)\nGame Outcome: Turn 7\n" + win(1, seat=1)  # I play first and win
                  + "Turn: Turn 1 (Ai(2)-Opp1)\nGame Outcome: Turn 9\n" + draw(2))    # they play first: a draw
        stats = self.run_sim([(0, 0)], lambda proc: win(1) if forge_games(proc.cmd) == 1 else output)
        # The tally keeps the draw, on its side, as a game not won.
        self.assertEqual(stats, {(0, 0): {"me": 1, "opp": 0, "draws": 1, "missing": 0,
                                          "on_play_wins": 1, "on_play_games": 1,
                                          "on_draw_wins": 0, "on_draw_games": 0,
                                          "tally": {("on_play", True, 7): 1, ("on_draw", False, 9): 1}}})
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            sealed_sim.report(self.plan, stats, self.dir)
        text = (self.dir / "results.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(text[4], f"  vs {'Opp1 WU':<32} 100.0%  (21%-100%, 1 games)  all games (play/draw blend n/a)"
                                  "  [1 draws]")
        with open(self.dir / "results.csv", newline="", encoding="utf-8") as fh:
            row = next(csv.DictReader(fh))
        self.assertEqual([row[c] for c in ("draws", "on_play_wins", "on_play_games", "on_draw_games",
                                           "blend_win_pct", "blend_ci_low", "blend_ci_high")],
                         ["1", "1", "1", "0", "", "", ""])

    def test_a_failed_test_game_on_the_second_pair_stops_the_run(self):
        self.args.workers = 1

        def script(proc):
            if "opp2.dck" in proc.cmd:
                return "java.lang.RuntimeException: Card Glorpbat not found\n"
            return game_results(forge_games(proc.cmd))
        with self.assertRaises(sealed_sim.SimError) as cm:
            self.run_sim([(0, 0), (0, 1)], script)
        message = str(cm.exception)
        self.assertTrue(message.startswith("Test game Me1 RG vs Opp2 BR: Forge did not report a game result. "
                                           "End of its output:\n\n"), message)
        self.assertIn("Card Glorpbat not found", message)
        self.assertTrue(message.endswith("every card in the decks exists in your Forge version."), message)
        self.assertEqual([forge_games(p.cmd) for p in self.launches], [1, 1], "a full batch started")
        self.assertEqual(self.logs(), ["probe_m1_o1.log", "probe_m1_o2.log"])


class CmdSimTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.plan = {"mine": [{"label": "Me1", "file": "me1.dck"}, {"label": "Me2", "file": "me2.dck"}],
                     "theirs": [{"label": "Opp1", "file": "opp1.dck"}, {"label": "Opp2", "file": "opp2.dck"}]}
        self.write("plan.json", json.dumps(self.plan))
        self.args = argparse.Namespace(out=str(self.dir))

    def test_runs_every_pair_prints_progress_and_reports(self):
        def fake_run_sim(plan, pairs, args, progress=None, cancel=None):
            self.pairs = pairs
            progress(2, 8, {}, True, 90)
            return {"stats": 1}
        with mock.patch.object(sealed_sim, "run_sim", fake_run_sim), \
                mock.patch.object(sealed_sim, "report") as report, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            sealed_sim.cmd_sim(self.args)
        self.assertEqual(self.pairs, [(0, 0), (0, 1), (1, 0), (1, 1)])
        self.assertEqual(out.getvalue(), "  2/8 games done (from earlier run), about 2 min left\n")
        report.assert_called_once_with(self.plan, {"stats": 1}, self.dir)

    def test_ctrl_c_prints_stopped_and_exits_130_without_a_report(self):
        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt
        with mock.patch.object(sealed_sim, "run_sim", interrupted), \
                mock.patch.object(sealed_sim, "report") as report, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                self.assertRaises(SystemExit) as cm:
            sealed_sim.cmd_sim(self.args)
        self.assertEqual(cm.exception.code, 130)
        self.assertEqual(err.getvalue(), "Stopped. Finished batches are kept; run sim again to resume.\n")
        report.assert_not_called()


GOLDFISH_COLUMNS = ["my_deck", "side", "games", "wins", "not_won", "median_turns", "q1_turns", "q3_turns",
                    "turn_counts"]


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.reader(fh))


class GoldfishTest(TempDirTest):
    """The goldfish command: each of my decks against 40 Plains that do nothing, in Forge."""

    def setUp(self):
        super().setUp()
        (self.dir / "decks").mkdir()
        for name in ("me1.dck", "me2.dck", "opp1.dck"):
            (self.dir / "decks" / name).write_text(f"[metadata]\nName={name}\n[Main]\n40 Forest\n", encoding="utf-8")
        self.write("forge.jar", "")
        self.write("plan.json", json.dumps({
            "mine": [{"label": "Me1 RG", "file": "me1.dck"}, {"label": "Me2 UB", "file": "me2.dck"}],
            "theirs": [{"label": "Opp1 WU", "file": "opp1.dck", "likelihood": 1.0}]}))
        self.launches = []

    def test_cli_plays_each_of_my_decks_against_40_plains_and_reports_turns_to_win(self):
        # Me2's first batch (Me2 in seat 1): on the draw a win on turn 7, a loss (decking) and a draw; then a win
        # with no logged first player, and a fifth game with no result.
        me2 = ("Turn: Turn 1 (Ai(2)-Goldfish)\nGame Outcome: Turn 7\n" + win(1, seat=1)
               + "Turn: Turn 1 (Ai(2)-Goldfish)\nGame Outcome: Turn 30\n" + win(2, seat=2)
               + "Turn: Turn 1 (Ai(2)-Goldfish)\nGame Outcome: Turn 40\n" + draw(3) + win(4, seat=1))
        samples = {"me1.dck": fixture("sim_green_vs_lands.txt"),     # my deck in seat 1
                   "me2.dck": me2,
                   "goldfish.dck": fixture("sim_lands_vs_red.txt")}  # the goldfish in seat 1

        def script(proc):
            return win(1) if forge_games(proc.cmd) == 1 else samples[first_deck(proc.cmd)]
        argv = ["sealed_sim.py", "goldfish", "--forge", str(self.dir / "forge.jar"), "--out", str(self.dir),
                "--games", "10", "--batch", "5", "--workers", "1"]
        with fake_forge(script, self.launches), mock.patch.object(sys, "argv", argv), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            sealed_sim.main()

        self.assertEqual((self.dir / "decks" / "goldfish.dck").read_text(encoding="utf-8"),
                         "[metadata]\nName=Goldfish\n[Main]\n40 Plains\n[Sideboard]\n")
        # Forge still gets a list of arguments, no shell; only my decks and the goldfish play.
        self.assertTrue(all(isinstance(p.cmd, list) and not p.kwargs.get("shell") for p in self.launches))
        played = {tuple(p.cmd[p.cmd.index("-d") + 1:p.cmd.index("-d") + 3]) for p in self.launches}
        self.assertEqual(played, {("me1.dck", "goldfish.dck"), ("goldfish.dck", "me1.dck"),
                                  ("me2.dck", "goldfish.dck"), ("goldfish.dck", "me2.dck")})
        # Its logs are prefixed, so they never overwrite sim's or get reused as them.
        self.assertEqual(sorted(p.name for p in (self.dir / "logs").iterdir()),
                         ["goldfish_m1_o1_b001.log", "goldfish_m1_o1_b002.log", "goldfish_m2_o1_b001.log",
                          "goldfish_m2_o1_b002.log", "goldfish_probe_m1_o1.log", "goldfish_probe_m2_o1.log"])
        self.assertFalse((self.dir / "results.txt").exists())

        # Me1: on the draw in all 5 games of batch 1 (turns 5, 6, 6, 6, 6); in batch 2 on the play in game 1
        # (turn 6), then on the draw (turns 6, 5, 6, 5).
        text = (self.dir / "goldfish.txt").read_text(encoding="utf-8")
        self.assertIn(text, out.getvalue())
        # The number is Forge's round (Game Outcome: Turn N), not a count of my deck's own turns.
        self.assertEqual(text.splitlines()[1], "GOLDFISH: the Forge round in which your deck beat 40 Plains that "
                                               "do nothing (round N is usually your deck's Nth turn)")
        self.assertEqual(text.splitlines()[3:12], [
            "Me1 RG",
            "  on the play: 1 games, 1 won, 0 not won  |  median round 6, middle half 6-6  |  wins by round 6:1",
            "  on the draw: 9 games, 9 won, 0 not won  |  median round 6, middle half 5-6  |  wins by round 5:3 6:6",
            "",
            "Me2 UB",
            "  on the play: 1 games, 1 won, 0 not won  |  median round 6, middle half 6-6  |  wins by round 6:1",
            "  on the draw: 7 games, 5 won, 2 not won  |  median round 6, middle half 5-6  "
            "|  wins by round 5:2 6:2 7:1",
            "  on neither side: 1 games with no logged first player, 1 games with no result",
            "",
        ])
        # The goldfish doesn't always lose (Me2 lost and drew), so the footer doesn't claim it does.
        self.assertEqual(text.splitlines()[12:], [
            "Not won = lost (e.g. ran out of cards) or drawn. Middle half = the middle 50% of the winning rounds.",
            "A deck that wins consistently is usually on the draw after game 1, because Forge has the previous "
            "game's loser play first. --batch 1 starts a new match for each game: that reduces the skew but "
            "doesn't force an even split, and each game then waits about 15 s for Forge to start.",
        ])
        self.assertEqual(read_csv(self.dir / "goldfish.csv"), [
            GOLDFISH_COLUMNS,
            ["Me1 RG", "on_play", "1", "1", "0", "6", "6", "6", "6:1"],
            ["Me1 RG", "on_draw", "9", "9", "0", "6", "5", "6", "5:3 6:6"],
            ["Me2 UB", "on_play", "1", "1", "0", "6", "6", "6", "6:1"],
            ["Me2 UB", "on_draw", "7", "5", "2", "6", "5", "6", "5:2 6:2 7:1"],
        ])

    def test_ctrl_c_exits_130_and_says_to_run_goldfish_again(self):
        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt
        with mock.patch.object(sealed_sim, "run_sim", interrupted), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, self.assertRaises(SystemExit) as cm:
            sealed_sim.cmd_goldfish(argparse.Namespace(out=str(self.dir)))
        self.assertEqual(cm.exception.code, 130)
        self.assertEqual(err.getvalue(), "Stopped. Finished batches are kept; run goldfish again to resume.\n")
        self.assertFalse((self.dir / "goldfish.txt").exists())

    def test_no_plan_json_is_a_plain_error(self):
        (self.dir / "plan.json").unlink()
        with self.assertRaises(sealed_sim.SimError) as cm:
            sealed_sim.cmd_goldfish(argparse.Namespace(out=str(self.dir)))
        self.assertEqual(str(cm.exception), f"No {self.dir / 'plan.json'}; run build (or import) first.")


class GoldfishReportTest(TempDirTest):
    def test_quartiles_counts_and_sides_with_no_wins(self):
        plan = {"mine": [{"label": "Me1"}, {"label": "Me2"}, {"label": "Me3"}]}
        stats = {(0, 0): {"missing": 0, "tally": {("on_play", True, 4): 1, ("on_play", True, 5): 1,
                                                  ("on_play", True, 6): 1, ("on_play", True, 8): 1,
                                                  ("on_draw", False, 30): 2}},
                 (1, 0): {"missing": 0, "tally": {("on_draw", True, 7): 1}}}  # Me3: no games at all
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            sealed_sim.goldfish_report(plan, stats, self.dir)
        # statistics.quantiles, method="inclusive"; one win gives that turn for all three.
        self.assertEqual(read_csv(self.dir / "goldfish.csv"), [
            GOLDFISH_COLUMNS,
            ["Me1", "on_play", "4", "4", "0", "5.5", "4.75", "6.5", "4:1 5:1 6:1 8:1"],
            ["Me1", "on_draw", "2", "0", "2", "", "", "", ""],
            ["Me2", "on_play", "0", "0", "0", "", "", "", ""],
            ["Me2", "on_draw", "1", "1", "0", "7", "7", "7", "7:1"],
            ["Me3", "on_play", "0", "0", "0", "", "", "", ""],
            ["Me3", "on_draw", "0", "0", "0", "", "", "", ""],
        ])
        text = (self.dir / "goldfish.txt").read_text(encoding="utf-8").splitlines()
        self.assertIn("  on the play: 4 games, 4 won, 0 not won  |  median round 5.5, middle half 4.75-6.5  "
                      "|  wins by round 4:1 5:1 6:1 8:1", text)
        self.assertIn("  on the draw: 2 games, 0 won, 2 not won", text)

    def test_a_win_with_no_logged_round_counts_as_a_win_and_is_noted(self):
        # A logged opener and winner but no Game Outcome line: parse_games gives rounds=None.
        plan = {"mine": [{"label": "Me1"}, {"label": "Me2"}]}
        stats = {(0, 0): {"missing": 0, "tally": {("on_draw", True, None): 1, ("on_draw", True, 5): 1}},
                 (1, 0): {"missing": 0, "tally": {("on_play", True, None): 2}}}
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            sealed_sim.goldfish_report(plan, stats, self.dir)
        # The CSV keeps its columns: turn_counts can sum to less than wins.
        self.assertEqual(read_csv(self.dir / "goldfish.csv"), [
            GOLDFISH_COLUMNS,
            ["Me1", "on_play", "0", "0", "0", "", "", "", ""],
            ["Me1", "on_draw", "2", "2", "0", "5", "5", "5", "5:1"],
            ["Me2", "on_play", "2", "2", "0", "", "", "", ""],
            ["Me2", "on_draw", "0", "0", "0", "", "", "", ""],
        ])
        text = (self.dir / "goldfish.txt").read_text(encoding="utf-8").splitlines()
        self.assertIn("  on the draw: 2 games, 2 won, 0 not won  |  median round 5, middle half 5-5  "
                      "|  wins by round 5:1  |  1 win with no logged round", text)
        self.assertIn("  on the play: 2 games, 2 won, 0 not won  |  2 wins with no logged round", text)


class WilsonTest(unittest.TestCase):
    def test_known_intervals(self):
        self.assertEqual(sealed_sim.wilson(0, 0), (0.0, 0.0))
        lo, hi = sealed_sim.wilson(50, 100)
        self.assertAlmostEqual(lo, 0.40383, places=4)
        self.assertAlmostEqual(hi, 0.59617, places=4)
        lo, hi = sealed_sim.wilson(10, 10)
        self.assertAlmostEqual(lo, 0.72246, places=4)
        self.assertAlmostEqual(hi, 1.0, places=9)


class BlendTest(unittest.TestCase):
    """The 50/50 play/draw win rate, with a 95% range built from both sides' Wilson ranges (MOVER)."""

    def assert_blend(self, counts, expected):
        for got, want in zip(sealed_sim.blend(*counts), expected, strict=True):
            self.assertAlmostEqual(got, want, places=5)

    def test_even_sides(self):
        # Each side's Wilson range is 0.40383-0.59617 (WilsonTest), so the blend's is sqrt(2)/2 as wide.
        self.assert_blend((50, 100, 50, 100), (0.5, 0.431997, 0.568003))

    def test_a_thin_side_widens_the_range_on_its_side(self):
        self.assert_blend((50, 100, 10, 10), (0.75, 0.603135, 0.798085))
        self.assert_blend((50, 100, 1, 1), (0.75, 0.350368, 0.798085))
        self.assert_blend((9, 10, 0, 1), (0.45, 0.297922, 0.848848))

    def test_all_wins_ends_at_1(self):
        self.assert_blend((1, 1, 4, 4), (1.0, 0.533745, 1.0))

    def test_a_side_with_no_decided_games_has_no_blend(self):
        for counts in ((0, 0, 30, 40), (30, 40, 0, 0), (0, 0, 0, 0)):
            with self.subTest(counts):
                self.assertIsNone(sealed_sim.blend(*counts))


class ReportTest(TempDirTest):
    OLD_COLUMNS = ["my_deck", "opponent_deck", "opponent_likelihood", "my_wins", "opp_wins", "draws",
                   "no_result", "win_pct", "ci_low", "ci_high"]
    NEW_COLUMNS = ["on_play_wins", "on_play_games", "on_play_win_pct", "on_play_ci_low", "on_play_ci_high",
                   "on_draw_wins", "on_draw_games", "on_draw_win_pct", "on_draw_ci_low", "on_draw_ci_high",
                   "blend_win_pct", "blend_ci_low", "blend_ci_high"]

    # My deck won 80% on the play and 80% on the draw.
    EIGHTY = {"me": 16, "opp": 4, "draws": 0, "missing": 0, "on_play_wins": 8, "on_play_games": 10,
              "on_draw_wins": 8, "on_draw_games": 10}

    def setUp(self):
        super().setUp()
        self.report([("Opp1 WU", 0.75), ("Opp2 BR", 0.25)], [
            {"me": 60, "opp": 50, "draws": 2, "missing": 1, "on_play_wins": 50, "on_play_games": 100,
             "on_draw_wins": 10, "on_draw_games": 10},
            # One-sided: my deck was never on the play, and 5 games logged no first player.
            {"me": 33, "opp": 12, "draws": 0, "missing": 0, "on_play_wins": 0, "on_play_games": 0,
             "on_draw_wins": 30, "on_draw_games": 40}])

    def report(self, opponents, stats):
        """Report Me1 RG against each (label, likelihood) with its stats; read back the text and CSV."""
        plan = {"mine": [{"label": "Me1 RG"}],
                "theirs": [{"label": label, "likelihood": lk} for label, lk in opponents]}
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            sealed_sim.report(plan, {(0, j): s for j, s in enumerate(stats)}, self.dir)
        self.text = (self.dir / "results.txt").read_text(encoding="utf-8").splitlines()
        with open(self.dir / "results.csv", newline="", encoding="utf-8") as fh:
            self.header = next(csv.reader(fh))
            fh.seek(0)
            self.rows = list(csv.DictReader(fh))

    def test_no_decided_games_is_n_a_and_leaves_the_expected_number_n_a(self):
        # Only draws and games with no result: missing evidence must not count as losses.
        nothing = dict(sealed_sim.EMPTY_STATS, draws=3, missing=2)
        self.report([("Opp1 WU", 0.5), ("Opp2 BR", 0.5)], [self.EIGHTY, nothing])
        self.assertEqual(self.text[3:9], [
            "Me1 RG",
            f"  vs {'Opp1 WU':<32}  80.0%  (58%-90%, 20 games)",
            "      on the play 80.0% (49%-94%, 10 games)  |  on the draw 80.0% (49%-94%, 10 games)"
            "  |  all games 80.0%",
            f"  vs {'Opp2 BR':<32}    n/a  (0 decided games)  [3 draws, 2 games with no result]",
            "      on the play n/a (0 games)  |  on the draw n/a (0 games)  |  all games n/a",
            "  => expected vs this opponent (weighted by likelihood): n/a (no decided games vs Opp2 BR)",
        ])
        # The CSV is unchanged: the same columns and the same values as before for 0 decided games.
        self.assertEqual([self.rows[1][c] for c in self.OLD_COLUMNS],
                         ["Me1 RG", "Opp2 BR", "0.5", "0", "0", "3", "2", "0.0", "0.0", "0.0"])
        self.assertEqual([self.rows[1][c] for c in self.NEW_COLUMNS], ["0", "0", "", "", "", "0", "0", "", "", "",
                                                                       "", "", ""])

    def test_a_real_0_win_matchup_counts_and_an_unlikely_deck_with_no_games_does_not(self):
        swept = {"me": 0, "opp": 10, "draws": 0, "missing": 0, "on_play_wins": 0, "on_play_games": 5,
                 "on_draw_wins": 0, "on_draw_games": 5}
        self.report([("Opp1 WU", 0.5), ("Opp2 BR", 0.5), ("Opp3 GW", 0)],
                    [swept, self.EIGHTY, dict(sealed_sim.EMPTY_STATS)])
        self.assertEqual(self.text[4], f"  vs {'Opp1 WU':<32}   0.0%  (0%-31%, 10 games)")
        self.assertEqual(self.text[8], f"  vs {'Opp3 GW':<32}    n/a  (0 decided games)")
        # 0.5 x 0.0% + 0.5 x 80.0%; Opp3 GW has likelihood 0, so its missing games don't matter.
        self.assertEqual(self.text[10], "  => expected vs this opponent (weighted by likelihood): 40.0%")

    def test_the_headline_names_decided_games_with_no_logged_first_player(self):
        # One win on the play and one on the draw, plus 8 losses whose first player wasn't logged.
        self.report([("Opp1 WU", 1)], [{"me": 2, "opp": 8, "draws": 0, "missing": 0, "on_play_wins": 1,
                                        "on_play_games": 1, "on_draw_wins": 1, "on_draw_games": 1}])
        self.assertEqual(self.text[4:7], [
            f"  vs {'Opp1 WU':<32} 100.0%  (44%-100%, 10 games, 8 with no logged first player)",
            "      on the play 100.0% (21%-100%, 1 games)  |  on the draw 100.0% (21%-100%, 1 games)"
            "  |  all games 20.0%",
            "  => expected vs this opponent (weighted by likelihood): 100.0%",
        ])

    def test_text_headline_is_the_blend_with_each_side_and_all_games_below(self):
        self.assertEqual(self.text[1], "RESULTS (your win % per matchup: 50/50 play/draw blend, 95% range, "
                                       "draws excluded)")
        self.assertEqual(self.text[3:9], [
            "Me1 RG",
            f"  vs {'Opp1 WU':<32}  75.0%  (60%-80%, 110 games)  [2 draws, 1 games with no result]",
            "      on the play 50.0% (40%-60%, 100 games)  |  on the draw 100.0% (72%-100%, 10 games)"
            "  |  all games 54.5%",
            # No games on the play: the headline is the all-games number, marked as such.
            f"  vs {'Opp2 BR':<32}  73.3%  (59%-84%, 45 games)  all games (play/draw blend n/a)",
            "      on the play n/a (0 games)  |  on the draw 75.0% (60%-86%, 40 games)  |  all games 73.3%",
            # 0.75 x 75.0% (blend) + 0.25 x 73.3% (all games).
            "  => expected vs this opponent (weighted by likelihood): 74.6%  (all games where the blend is n/a)",
        ])

    def test_csv_keeps_every_column_and_adds_the_split_at_the_end(self):
        self.assertEqual(self.header, self.OLD_COLUMNS + self.NEW_COLUMNS)
        self.assertEqual([[row[c] for c in self.OLD_COLUMNS] for row in self.rows], [
            ["Me1 RG", "Opp1 WU", "0.75", "60", "50", "2", "1", "0.5455", "0.4524", "0.6354"],
            ["Me1 RG", "Opp2 BR", "0.25", "33", "12", "0", "0", "0.7333", "0.5896", "0.8404"],
        ])
        self.assertEqual([[row[c] for c in self.NEW_COLUMNS] for row in self.rows], [
            ["50", "100", "0.5", "0.4038", "0.5962", "10", "10", "1.0", "0.7225", "1.0", "0.75", "0.6031", "0.7981"],
            ["0", "0", "", "", "", "30", "40", "0.75", "0.5981", "0.8581", "", "", ""],
        ])


class WriteDecksTest(TempDirTest):
    def result(self, opp_likelihoods):
        land = [{"count": 38, "name": "Forest"}]
        opp = [{"name": f"Opp Deck {i}", "colors": "WU", "likelihood": lk, "plan": "Fly over.",
                "main": [{"count": 2, "name": "Horta"}] + land}
               for i, lk in enumerate(opp_likelihoods, 1)]
        return {"analysis": "Green is deep.",
                "my_decks": [{"name": "RG Landfall", "colors": "RG", "likelihood": 0,
                              "plan": "Ramp and stomp.", "sideboard_notes": "Bring in Bolt.",
                              "main": [{"count": 2, "name": "Horta"}] + land}],
                "opponent_decks": opp}

    def test_writes_dck_plan_and_summary(self):
        plan = sealed_sim.write_decks(self.result([3, 1]), self.dir)

        dck = (self.dir / "decks" / "me1_RG-Landfall.dck").read_text(encoding="utf-8")
        self.assertEqual(dck, "[metadata]\nName=Me1-RG-Landfall\n[Main]\n2 Horta\n38 Forest\n[Sideboard]\n")
        self.assertTrue((self.dir / "decks" / "opp2_Opp-Deck-2.dck").exists())

        self.assertEqual(plan, json.loads((self.dir / "plan.json").read_text(encoding="utf-8")))
        self.assertEqual(plan["analysis"], "Green is deep.")
        self.assertEqual(plan["mine"], [{"label": "Me1 RG Landfall", "file": "me1_RG-Landfall.dck",
                                         "likelihood": 0, "colors": "RG", "plan": "Ramp and stomp.",
                                         "sideboard_notes": "Bring in Bolt."}])
        self.assertEqual([o["sideboard_notes"] for o in plan["theirs"]], ["", ""])  # Claude may leave them out
        self.assertEqual([(o["label"], o["file"], o["likelihood"]) for o in plan["theirs"]], [
            ("Opp1 Opp Deck 1", "opp1_Opp-Deck-1.dck", 0.75),
            ("Opp2 Opp Deck 2", "opp2_Opp-Deck-2.dck", 0.25),
        ])

        summary = (self.dir / "decks.md").read_text(encoding="utf-8")
        for line in ("# Deck plan", "## Me1 RG Landfall (RG)", "    2 Horta",
                     "Sideboard: Bring in Bolt.", "## Opp1 Opp Deck 1 (WU) - likelihood 75%"):
            self.assertIn(line, summary.splitlines())

    def test_zero_likelihoods_split_evenly(self):
        plan = sealed_sim.write_decks(self.result([0, 0]), self.dir)
        self.assertEqual([o["likelihood"] for o in plan["theirs"]], [0.5, 0.5])


if __name__ == "__main__":
    unittest.main()
