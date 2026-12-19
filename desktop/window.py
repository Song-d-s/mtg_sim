"""The desktop app's main window and its settings dialog."""
import os

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QMainWindow, QPushButton, QVBoxLayout, QWidget)

import sealed_sim
from desktop import look


def add_row(form, title, field, line=None):
    """Add a field with its label above it. line is the layout the field is in, if it shares its line."""
    label = QLabel(title)
    label.setBuddy(field)
    row = QVBoxLayout(spacing=4)
    row.addWidget(label)
    if line:
        row.addLayout(line)
    else:
        row.addWidget(field)
    form.addLayout(row)


class SettingsDialog(QDialog):
    """Edits the saved settings: OK saves them, Cancel discards the changes."""

    def __init__(self, new_settings, parent):
        super().__init__(parent)
        self.new_settings = new_settings
        settings = new_settings()
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Settings")
        self.resize(600, 0)  # not a minimum width: that would keep the dialog from growing for save_error
        layout = QVBoxLayout(self, spacing=0)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QVBoxLayout(spacing=16)
        form.setContentsMargins(24, 20, 24, 20)
        layout.addLayout(form)
        form.addWidget(look.Heading("Settings"))

        self.forge_jar, self.forge_jar_browse = self.add_path(
            form, "&Forge jar:", settings.value("forge_jar", "", str),
            lambda path: QFileDialog.getOpenFileName(self, "Forge jar", path, "Forge (*.jar *.exe);;All files (*)")[0])
        self.matchup_folder, self.matchup_folder_browse = self.add_path(
            form, "Matchup f&older:", settings.value("matchup_folder", "", str),
            lambda path: QFileDialog.getExistingDirectory(self, "Matchup folder", path))

        self.model = QComboBox(editable=True)
        self.model.setCompleter(None)  # it would turn a typed claude-sonnet-5 into claude-sonnet-5-5
        self.model.addItems([sealed_sim.DEFAULT_MODEL, "claude-sonnet-5-5"])
        self.model.setCurrentText(settings.value("model", sealed_sim.DEFAULT_MODEL, str))
        add_row(form, "Claude &model:", self.model)

        # Only whether the key is set: its value is never shown or saved.
        self.api_key = QLabel("ANTHROPIC_API_KEY is set" if os.environ.get("ANTHROPIC_API_KEY") else
                              "ANTHROPIC_API_KEY is not set. Set it, then restart the app.")
        self.api_key.setProperty("look", "secondary")
        add_row(form, "API key:", self.api_key)

        self.save_error = look.ErrorLabel()
        self.save_error.hide()
        form.addWidget(self.save_error)
        form.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setProperty("look", "main")
        buttons.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)  # or the stylesheet's button bar isn't drawn
        buttons.setContentsMargins(24, 16, 24, 16)
        buttons.layout().setSpacing(8)
        layout.addWidget(buttons)

    def add_path(self, form, title, path, browse):
        """Add a path field with a Browse button."""
        edit, button = QLineEdit(path), QPushButton("Browse...")
        button.setAccessibleName(f"Browse for {title.replace('&', '').rstrip(':')}")
        button.clicked.connect(lambda: edit.setText(browse(edit.text()) or edit.text()))  # "" when cancelled

        line = QHBoxLayout(spacing=8)
        line.addWidget(edit)
        line.addWidget(button)
        add_row(form, title, edit, line)
        return edit, button

    def accept(self):
        settings = self.new_settings()  # a new one for each try: a QSettings never forgets its first error
        values = {"forge_jar": self.forge_jar.text(), "matchup_folder": self.matchup_folder.text(),
                  "model": self.model.currentText().strip() or sealed_sim.DEFAULT_MODEL}
        before = {key: settings.value(key) for key in values}  # None if it wasn't saved yet
        for key, value in values.items():
            settings.setValue(key, value)
        settings.sync()
        if settings.status() == QSettings.Status.NoError:
            super().accept()
            return
        # Qt keeps the values it couldn't write and would save them later, so put the old ones back.
        for key, value in before.items():
            if value is None:
                settings.remove(key)
            else:
                settings.setValue(key, value)
        self.save_error.setText("Your settings couldn't be saved.\n"
                                "Press OK to try again, or Cancel to discard your changes.")
        self.save_error.show()
        QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self.save_error, self.save_error.text()))


class MainWindow(QMainWindow):
    """Shows the saved settings; File > Settings changes them. new_settings opens the settings store."""

    def __init__(self, new_settings):
        super().__init__()
        self.new_settings = new_settings
        self.setWindowTitle("Sealed deck sim")
        self.setMinimumWidth(560)
        self.settings_action = self.menuBar().addMenu("&File").addAction("&Settings...", self.open_settings)

        body, panel = QWidget(), QFrame()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.addWidget(panel)
        panel.setProperty("look", "panel")
        form = QVBoxLayout(panel, spacing=16)
        form.setContentsMargins(20, 16, 20, 22)
        self.forge_jar, self.matchup_folder, self.model = (QLineEdit(readOnly=True) for _ in range(3))
        add_row(form, "Forge jar:", self.forge_jar)
        add_row(form, "Matchup folder:", self.matchup_folder)
        add_row(form, "Claude model:", self.model)
        form.addStretch()
        self.setCentralWidget(body)
        self.show_settings()

    def show_settings(self):
        settings = self.new_settings()
        self.forge_jar.setText(settings.value("forge_jar", "", str) or "Not set")
        self.matchup_folder.setText(settings.value("matchup_folder", "", str) or "Not set")
        self.model.setText(settings.value("model", sealed_sim.DEFAULT_MODEL, str))

    def open_settings(self):
        dialog = SettingsDialog(self.new_settings, self)
        dialog.accepted.connect(self.show_settings)
        dialog.open()
