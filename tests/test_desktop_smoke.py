"""Smoke tests for the desktop app. They run offscreen, on a throwaway settings file, and skip without PySide6."""
import os
import runpy
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # before any Qt import: no test may open a real window

try:
    from PySide6.QtCore import QObject, QSettings
    from PySide6.QtGui import QAccessible
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLabel, QMenu
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":  # a broken install must fail, not skip
        raise
    raise unittest.SkipTest("PySide6 isn't installed")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import sealed_sim  # noqa: E402
from desktop import window as desktop_window  # noqa: E402

FAKE_KEY = "sk-ant-fake-key-for-tests"
OK, CANCEL = QDialogButtonBox.StandardButton.Ok, QDialogButtonBox.StandardButton.Cancel


class FailingSettings(QSettings):
    """A store that takes the values but reports that they couldn't be written."""

    def status(self):
        return QSettings.Status.AccessError


def setUpModule():
    global app  # Qt needs the one QApplication to stay alive
    app = QApplication.instance() or QApplication([])


class DesktopTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.ini = self.dir / "settings.ini"
        self.settings_class = QSettings
        self.open_window()

    def saved(self):
        return self.settings_class(str(self.ini), QSettings.Format.IniFormat)

    def on_disk(self):
        """What the next start of the app would read. From a copy, or Qt could answer from memory."""
        copy = self.dir / f"copy{len(list(self.dir.iterdir()))}.ini"
        shutil.copyfile(self.ini, copy)
        settings = QSettings(str(copy), QSettings.Format.IniFormat)
        return {key: settings.value(key) for key in settings.allKeys()}

    def open_window(self):
        self.window = desktop_window.MainWindow(self.saved)
        self.window.show()
        self.addCleanup(self.window.close)

    def open_dialog(self):
        self.window.settings_action.trigger()
        dialog = app.activeModalWidget()
        self.assertIsInstance(dialog, desktop_window.SettingsDialog)
        self.addCleanup(dialog.close)
        return dialog

    def press(self, dialog, button, closes=True):
        dialog.findChild(QDialogButtonBox).button(button).click()
        self.assertEqual(dialog.isVisible(), not closes)

    def fields(self, dialog):
        return [dialog.forge_jar.text(), dialog.matchup_folder.text(), dialog.model.currentText()]

    def fill(self, dialog, forge_jar, matchup_folder, model):
        dialog.forge_jar.setText(forge_jar)
        dialog.matchup_folder.setText(matchup_folder)
        dialog.model.setCurrentText(model)

    def shown(self):
        return [self.window.forge_jar.text(), self.window.matchup_folder.text(), self.window.model.text()]

    def test_defaults_when_nothing_is_saved(self):
        self.assertTrue(self.window.isVisible())
        self.assertEqual(self.shown(), ["Not set", "Not set", sealed_sim.DEFAULT_MODEL])
        dialog = self.open_dialog()
        self.assertEqual(self.fields(dialog), ["", "", sealed_sim.DEFAULT_MODEL])
        self.assertEqual([dialog.model.itemText(i) for i in range(dialog.model.count())],
                         [sealed_sim.DEFAULT_MODEL, "claude-sonnet-5-5"])

    def test_settings_is_in_the_file_menu(self):
        menus = [m.title() for m in self.window.findChildren(QMenu) if self.window.settings_action in m.actions()]
        self.assertEqual(menus, ["&File"])

    def test_each_field_has_a_label(self):
        dialog = self.open_dialog()
        labelled = [label.buddy() for label in dialog.findChildren(QLabel)]
        for field in (dialog.forge_jar, dialog.matchup_folder, dialog.model):
            self.assertIn(field, labelled)

    def test_ok_saves_and_a_new_window_shows_the_saved_settings(self):
        new = ["C:/Forge, new/é.jar", "C:/matchups", "claude-sonnet-5-5"]
        dialog = self.open_dialog()
        self.fill(dialog, *new)
        self.press(dialog, OK)
        self.assertEqual(self.shown(), new)
        self.assertEqual(self.on_disk(), dict(zip(("forge_jar", "matchup_folder", "model"), new)))
        self.open_window()
        self.assertEqual(self.shown(), new)
        self.assertEqual(self.fields(self.open_dialog()), new)

    def test_paths_are_saved_as_typed_without_looking_for_them(self):
        typed = [" C:/no such folder/forge.jar ", "//offline-server/matchups"]  # looking there could freeze the window
        with mock.patch("os.path.isfile") as isfile, mock.patch("os.path.isdir") as isdir:
            dialog = self.open_dialog()
            self.fill(dialog, *typed, sealed_sim.DEFAULT_MODEL)
            self.press(dialog, OK)
        isfile.assert_not_called()
        isdir.assert_not_called()
        self.assertEqual(self.shown()[:2], typed)

    def test_cancel_changes_nothing(self):
        dialog = self.open_dialog()
        self.fill(dialog, "C:/Forge/forge.jar", "C:/matchups", "claude-sonnet-5-5")
        self.press(dialog, CANCEL)
        self.assertEqual(self.shown(), ["Not set", "Not set", sealed_sim.DEFAULT_MODEL])
        self.assertEqual(self.saved().allKeys(), [])

    def save_old_jar(self):
        """Only the jar is saved before the failure: the other two must end up not saved again."""
        self.saved().setValue("forge_jar", "C:/old.jar")
        self.assertEqual(self.on_disk(), {"forge_jar": "C:/old.jar"})
        self.open_window()

    def check_failed_save(self):
        old, new = ["C:/old.jar", "Not set", sealed_sim.DEFAULT_MODEL], ["C:/new.jar", "C:/new", "claude-sonnet-5-5"]
        dialog = self.open_dialog()
        self.fill(dialog, *new)
        accepted = mock.Mock()
        dialog.accepted.connect(accepted)
        with mock.patch.object(QAccessible, "updateAccessibility") as announce:
            self.press(dialog, OK, closes=False)
        accepted.assert_not_called()
        self.assertIn("couldn't be saved", dialog.save_error.text())
        self.assertEqual(announce.call_args.args[0].message(), dialog.save_error.text())
        app.processEvents()  # lets the dialog grow for the message
        self.assertEqual(dialog.save_error.size().expandedTo(dialog.save_error.sizeHint()), dialog.save_error.size())
        self.assertEqual(self.fields(dialog), new)
        self.assertEqual(self.shown(), old)
        self.press(dialog, CANCEL)
        self.open_window()
        self.assertEqual(self.shown(), old)
        dialog = self.open_dialog()
        self.assertEqual(self.fields(dialog), ["C:/old.jar", "", sealed_sim.DEFAULT_MODEL])
        self.assertEqual(dialog.save_error.text(), "")

    def test_a_save_that_fails_is_reported_and_undone(self):
        self.save_old_jar()
        self.settings_class = FailingSettings
        self.open_window()
        self.check_failed_save()
        self.saved().sync()
        self.assertEqual(self.on_disk(), {"forge_jar": "C:/old.jar"})

    def test_a_save_to_a_read_only_file_is_reported_and_undone(self):
        self.save_old_jar()
        self.ini.chmod(stat.S_IREAD)
        if os.access(self.ini, os.W_OK):
            self.skipTest("this user can write to read-only files")
        self.check_failed_save()
        self.ini.chmod(stat.S_IREAD | stat.S_IWRITE)
        self.saved().sync()  # a later automatic save must not bring the rejected values back
        self.assertEqual(self.on_disk(), {"forge_jar": "C:/old.jar"})

    def test_ok_works_again_after_a_failed_save(self):
        self.save_old_jar()
        dialog = self.open_dialog()
        self.fill(dialog, "C:/new.jar", "C:/new", "claude-sonnet-5-5")
        self.settings_class = FailingSettings
        self.press(dialog, OK, closes=False)
        self.press(dialog, OK, closes=False)
        self.settings_class = QSettings
        self.press(dialog, OK)
        self.assertEqual(self.shown(), ["C:/new.jar", "C:/new", "claude-sonnet-5-5"])
        self.assertEqual(self.on_disk(), {"forge_jar": "C:/new.jar", "matchup_folder": "C:/new",
                                          "model": "claude-sonnet-5-5"})

    def test_blank_model_falls_back_to_the_default(self):
        self.saved().setValue("model", "claude-sonnet-5-5")
        dialog = self.open_dialog()
        dialog.model.setCurrentText("  ")
        self.press(dialog, OK)
        self.assertEqual(self.saved().value("model"), sealed_sim.DEFAULT_MODEL)
        self.assertEqual(self.window.model.text(), sealed_sim.DEFAULT_MODEL)

    def test_a_typed_model_is_not_completed_to_a_longer_one(self):
        dialog = self.open_dialog()
        dialog.model.setFocus()
        app.processEvents()  # Qt only completes in a field that has focus
        dialog.model.lineEdit().clear()
        QTest.keyClicks(dialog.model.lineEdit(), "claude-sonnet-5")
        self.press(dialog, OK)
        self.assertEqual(self.window.model.text(), "claude-sonnet-5")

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
            self.open_window()
            dialog = self.open_dialog()
            self.assertEqual(dialog.api_key.text(), "ANTHROPIC_API_KEY is set")
            for obj in [self.window, *self.window.findChildren(QObject)]:  # the dialog is the window's child
                meta = obj.metaObject()
                for i in range(meta.propertyCount()):
                    name = meta.property(i).name()
                    self.assertNotIn(FAKE_KEY, str(obj.property(name)), f"{meta.className()}.{name}")
            self.press(dialog, OK)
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
                mock.patch("PySide6.QtCore.QSettings", side_effect=lambda *names: self.saved()) as opened, \
                self.assertRaises(SystemExit) as done:
            runpy.run_module("desktop", run_name="__main__")
        self.assertEqual(done.exception.code, 0)
        self.assertEqual([type(w) for w in visible], [desktop_window.MainWindow])
        opened.assert_called_with("mtg_sim", "mtg_sim")


if __name__ == "__main__":
    unittest.main()
