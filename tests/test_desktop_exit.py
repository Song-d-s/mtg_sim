"""Leaving the desktop app during a build, in a process of its own: it must end, and end well. Skipped without PySide6.

Its own module, because the other test modules block subprocesses.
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
import sys, time
from pathlib import Path
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
from desktop import look, matchups
from desktop.window import MainWindow

def build(mine, opp, out_dir, model, notes, progress):
    while True:
        progress("building", None)
        time.sleep(float(sys.argv[2]))

def close():
    window.close()
    app.activeModalWidget().button(QMessageBox.StandardButton.Close).click()

root = Path(sys.argv[1])
(root / "pool.txt").write_text("1 Shock", encoding="utf-8")
(root / "Week 6").mkdir()
matchups.save_setup(root / "Week 6", my_pool=str(root / "pool.txt"), opponent_pool=str(root / "pool.txt"), notes="")
app = QApplication(sys.argv[:1])
look.apply(app)
window = MainWindow(lambda: QSettings(str(root / "settings.ini"), QSettings.Format.IniFormat), build)
window.show()
window.start_build(root / "Week 6")
QTimer.singleShot(300, close)
code = app.exec()
print("left", bool(window.building), flush=True)
sys.exit(code)
"""


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "PySide6 isn't installed")
class ExitTest(unittest.TestCase):
    def test_leaving_during_a_build_ends_the_app_at_once_without_a_crash(self):
        for name, pause in (("waiting for a reply", 600), ("busy", 0.001)):
            with self.subTest(name), tempfile.TemporaryDirectory() as folder:
                done = subprocess.run([sys.executable, "-c", APP, folder, str(pause)], cwd=ROOT, capture_output=True,
                                      text=True, timeout=60, env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "left True\n", ""))


if __name__ == "__main__":
    unittest.main()
