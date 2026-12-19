"""Smoke tests for the desktop app. They run offscreen, on a throwaway settings file, and skip without PySide6."""
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # before any Qt import: no test may open a real window

try:
    from PySide6.QtCore import QObject, QSettings
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel
except ModuleNotFoundError:
    raise unittest.SkipTest("PySide6 isn't installed")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import sealed_sim  # noqa: E402
from desktop import window as desktop_window  # noqa: E402

FAKE_KEY = "sk-ant-fake-key-for-tests"


def setUpModule():
    global app  # Qt needs the one QApplication to stay alive
    app = QApplication.instance() or QApplication([])


class DesktopTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.ini = self.dir / "settings.ini"
        self.window = desktop_window.MainWindow(self.saved())
        self.window.show()
        self.addCleanup(self.window.close)

    def saved(self):
        return QSettings(str(self.ini), QSettings.Format.IniFormat)

    def open_dialog(self):
        self.window.settings_action.trigger()
        dialog = app.activeModalWidget()
        self.assertIsInstance(dialog, desktop_window.SettingsDialog)
        self.addCleanup(dialog.close)
        return dialog

    def press(self, dialog, button):
        dialog.findChild(QDialogButtonBox).button(button).click()
        self.assertFalse(dialog.isVisible())

    def shown(self):
        return [self.window.forge_jar.text(), self.window.matchup_folder.text(), self.window.model.text()]

    def test_defaults_when_nothing_is_saved(self):
        self.assertTrue(self.window.isVisible())
        self.assertEqual(self.shown(), ["Not set", "Not set", sealed_sim.DEFAULT_MODEL])
        dialog = self.open_dialog()
        self.assertEqual([dialog.forge_jar.text(), dialog.matchup_folder.text(), dialog.model.currentText()],
                         ["", "", sealed_sim.DEFAULT_MODEL])
        self.assertEqual([dialog.forge_jar_note.text(), dialog.matchup_folder_note.text()], ["", ""])
        self.assertEqual([dialog.model.itemText(i) for i in range(dialog.model.count())],
                         [sealed_sim.DEFAULT_MODEL, "claude-sonnet-5-5"])

    def test_each_field_has_a_label(self):
        dialog = self.open_dialog()
        labelled = [label.buddy() for label in dialog.findChildren(QLabel)]
        for field in (dialog.forge_jar, dialog.matchup_folder, dialog.model):
            self.assertIn(field, labelled)

    def test_ok_saves_and_a_new_window_shows_the_saved_settings(self):
        jar, folder = self.dir / "forge, new é.jar", self.dir / "matchups"
        jar.touch()
        folder.mkdir()
        dialog = self.open_dialog()
        dialog.forge_jar.setText(str(jar))
        dialog.matchup_folder.setText(str(folder))
        dialog.model.setCurrentText("claude-sonnet-5-5")
        self.assertEqual([dialog.forge_jar_note.text(), dialog.matchup_folder_note.text()], ["", ""])
        self.press(dialog, QDialogButtonBox.StandardButton.Ok)
        expected = [str(jar), str(folder), "claude-sonnet-5-5"]
        self.assertEqual(self.shown(), expected)
        self.window.settings.sync()
        self.window = desktop_window.MainWindow(self.saved())
        self.assertEqual(self.shown(), expected)
        dialog = self.open_dialog()
        self.assertEqual([dialog.forge_jar.text(), dialog.matchup_folder.text(), dialog.model.currentText()], expected)

    def test_cancel_changes_nothing(self):
        dialog = self.open_dialog()
        dialog.forge_jar.setText("C:/Forge/forge.jar")
        dialog.matchup_folder.setText("C:/matchups")
        dialog.model.setCurrentText("claude-sonnet-5-5")
        self.press(dialog, QDialogButtonBox.StandardButton.Cancel)
        self.assertEqual(self.shown(), ["Not set", "Not set", sealed_sim.DEFAULT_MODEL])
        self.assertEqual(self.saved().allKeys(), [])

    def test_blank_model_falls_back_to_the_default(self):
        self.window.settings.setValue("model", "claude-sonnet-5-5")
        dialog = self.open_dialog()
        dialog.model.setCurrentText("  ")
        self.press(dialog, QDialogButtonBox.StandardButton.Ok)
        self.assertEqual(self.saved().value("model"), sealed_sim.DEFAULT_MODEL)
        self.assertEqual(self.window.model.text(), sealed_sim.DEFAULT_MODEL)

    def test_a_typed_model_is_not_completed_to_a_longer_one(self):
        dialog = self.open_dialog()
        dialog.model.setFocus()
        app.processEvents()  # Qt only completes in a field that has focus
        dialog.model.lineEdit().clear()
        QTest.keyClicks(dialog.model.lineEdit(), "claude-sonnet-5")
        self.press(dialog, QDialogButtonBox.StandardButton.Ok)
        self.assertEqual(self.window.model.text(), "claude-sonnet-5")

    def test_a_missing_path_shows_its_note_and_still_saves(self):
        dialog = self.open_dialog()
        dialog.forge_jar.setText(str(self.dir))  # a folder isn't a jar
        dialog.matchup_folder.setText(str(self.dir / "missing"))
        self.assertIn("doesn't exist", dialog.forge_jar_note.text())
        self.assertIn("doesn't exist", dialog.matchup_folder_note.text())
        self.press(dialog, QDialogButtonBox.StandardButton.Ok)
        self.assertEqual(self.shown()[:2], [str(self.dir), str(self.dir / "missing")])
        dialog = self.open_dialog()  # the note is there from the start for a saved path
        self.assertIn("doesn't exist", dialog.matchup_folder_note.text())
        dialog.matchup_folder.clear()
        self.assertEqual(dialog.matchup_folder_note.text(), "")

    def test_browse_fills_the_field_and_cancelling_it_keeps_the_text(self):
        dialog = self.open_dialog()
        with mock.patch.object(desktop_window.QFileDialog, "getOpenFileName", return_value=("C:/a/forge.jar", "")), \
                mock.patch.object(desktop_window.QFileDialog, "getExistingDirectory", return_value="C:/matchups"):
            dialog.forge_jar_browse.click()
            dialog.matchup_folder_browse.click()
        with mock.patch.object(desktop_window.QFileDialog, "getOpenFileName", return_value=("", "")), \
                mock.patch.object(desktop_window.QFileDialog, "getExistingDirectory", return_value=""):
            dialog.forge_jar_browse.click()
            dialog.matchup_folder_browse.click()
        self.assertEqual([dialog.forge_jar.text(), dialog.matchup_folder.text()], ["C:/a/forge.jar", "C:/matchups"])

    def test_the_api_key_is_never_shown_or_saved(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": FAKE_KEY}):
            dialog = self.open_dialog()
            self.assertEqual(dialog.api_key.text(), "ANTHROPIC_API_KEY is set")
            for obj in [self.window, *self.window.findChildren(QObject)]:  # the dialog is the window's child
                meta = obj.metaObject()
                for i in range(meta.propertyCount()):
                    name = meta.property(i).name()
                    self.assertNotIn(FAKE_KEY, str(obj.property(name)), f"{meta.className()}.{name}")
            self.press(dialog, QDialogButtonBox.StandardButton.Ok)
        self.window.settings.sync()
        self.assertNotIn(FAKE_KEY, self.ini.read_text(encoding="utf-8"))
        self.assertEqual(sorted(self.saved().allKeys()), ["forge_jar", "matchup_folder", "model"])

    def test_a_missing_api_key_is_reported(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            self.assertIn("ANTHROPIC_API_KEY is not set", self.open_dialog().api_key.text())

    def test_python_m_desktop_shows_the_main_window(self):
        self.window.close()
        visible = []

        def run_loop():
            visible.extend(w for w in app.topLevelWidgets() if w.isVisible())
            return 0
        fake_app = mock.Mock(**{"exec.side_effect": run_loop})
        with mock.patch("PySide6.QtWidgets.QApplication", return_value=fake_app), \
                mock.patch("PySide6.QtCore.QSettings", return_value=self.saved()), \
                self.assertRaises(SystemExit) as done:
            runpy.run_module("desktop", run_name="__main__")
        self.assertEqual(done.exception.code, 0)
        self.assertEqual([type(w) for w in visible], [desktop_window.MainWindow])


class EngineTest(unittest.TestCase):
    def test_the_engine_imports_without_pyside6(self):
        code = "import sys; sys.modules['PySide6'] = None; import sealed_sim, drawsim"  # None makes its import fail
        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
