"""Closing the desktop app while Claude replies, in a process of its own: it must end, and end well. Skipped without
PySide6.

Its own module, because the other test modules block subprocesses.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = """
import sys, time
from pathlib import Path
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication
import sealed_sim
from desktop import look
from desktop.window import MainWindow

asked = []

def http_json(*args, **options):
    asked.append(True)
    time.sleep(600)

def close():
    if not asked:
        QTimer.singleShot(10, close)
        return
    window.close()
    print("open", window.isVisible(), flush=True)

sealed_sim.http_json = http_json
root = Path(sys.argv[1])
app = QApplication(sys.argv[:1])
look.apply(app)
window = MainWindow(lambda: QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat))
window.show()
window.open_matchup(root / "Week 6")
window.page.chat.chat.ask("Why?")
close()
sys.exit(app.exec())
"""


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 isn't installed")
class ExitTest(unittest.TestCase):
    def test_closing_while_claude_replies_ends_the_app_at_once_and_keeps_the_question(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Week 6"
            path.mkdir()
            (path / "plan.json").write_text('{"mine": [], "theirs": []}', encoding="utf-8")
            (path / "pools.json").write_text('{"mine": {}, "theirs": {}}', encoding="utf-8")
            done = subprocess.run([sys.executable, "-c", APP, folder], cwd=ROOT, capture_output=True, text=True,
                                  timeout=60, env=dict(os.environ, QT_QPA_PLATFORM="offscreen",
                                                       ANTHROPIC_API_KEY="sk-ant-fake-key-for-tests"))
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "open False\n", ""))
            self.assertEqual(json.loads((path / "chat.json").read_bytes()),
                             {"messages": [{"role": "user", "text": "Why?"}]})


if __name__ == "__main__":
    unittest.main()
