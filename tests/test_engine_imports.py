"""The engine runs on plain Python. Its own module, because test_sealed_sim.py blocks subprocesses."""
import subprocess
import sys
import unittest
from pathlib import Path


class EngineImportTest(unittest.TestCase):
    def test_the_engine_and_the_matchup_folders_import_without_pyside6(self):
        code = ("import sys; sys.modules['PySide6'] = None; "  # None makes its import fail
                "import sealed_sim, drawsim, desktop.matchups")
        done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
