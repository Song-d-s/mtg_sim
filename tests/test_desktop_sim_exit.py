"""Leaving the desktop app during a test, in a process of its own: Forge must end first, and then the app, without a
crash. Skipped without PySide6.

Its own module, because the other test modules block subprocesses. A fake Forge runs in that process.
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = """
import sys
from pathlib import Path
sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
from desktop import look
from desktop.sims import Test
from desktop.window import MainWindow
from test_desktop_matchups import write_result
from test_sealed_sim import fake_forge, forge_games, runs_until_killed, win

def play(proc):
    return win(1) if forge_games(proc.cmd) == 1 else runs_until_killed(proc)

def close():
    if len(launches) == 3:  # the test game, and a batch for each of the two workers
        timer.stop()
        window.close()
        app.activeModalWidget().button(QMessageBox.StandardButton.Close).click()
        print("still open", window.isVisible())

root, launches = Path(sys.argv[1]), []
(root / "Week 6").mkdir()
write_result(root / "Week 6")
(root / "forge.exe").touch()
app = QApplication(sys.argv[:1])
look.apply(app)
settings = QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat)
settings.setValue("forge_jar", str(root / "forge.exe"))
window = MainWindow(lambda: settings)
window.show()
window.open_matchup(root / "Week 6")
timer = QTimer(interval=10)
timer.timeout.connect(close)
timer.start()
with fake_forge(play, launches):
    window.start_test(Test("sim", 0, 0, 1000), False)
    code = app.exec()
print("left", window.testing, [proc.poll() for proc in launches], len(list((root / "Week 6" / "logs").iterdir())))
sys.exit(code)
"""


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 isn't installed")
class SimExitTest(unittest.TestCase):
    def test_closing_during_a_test_ends_forge_and_then_the_app(self):
        with tempfile.TemporaryDirectory() as folder:
            done = subprocess.run([sys.executable, "-c", APP, folder], cwd=ROOT, capture_output=True, text=True,
                                  timeout=60, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
        self.assertNotIn("Traceback", done.stderr)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines()[-2:], ["still open True", "left None [0, -9, -9] 1"])


if __name__ == "__main__":
    unittest.main()
