"""The desktop app's main window and its settings dialog."""
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMainWindow, QPushButton, QWidget)

import sealed_sim


class SettingsDialog(QDialog):
    """Edits the saved settings: OK saves them, Cancel discards the changes."""

    def __init__(self, settings, parent):
        super().__init__(parent)
        self.settings = settings
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(560)
        form = QFormLayout(self)

        self.forge_jar, self.forge_jar_browse, self.forge_jar_note = self.add_path(
            form, "&Forge jar:", "forge_jar", os.path.isfile, "This file doesn't exist. You can still save it.",
            lambda path: QFileDialog.getOpenFileName(self, "Forge jar", path, "Forge (*.jar *.exe);;All files (*)")[0])
        self.matchup_folder, self.matchup_folder_browse, self.matchup_folder_note = self.add_path(
            form, "Matchup f&older:", "matchup_folder", os.path.isdir,
            "This folder doesn't exist. You can still save it.",
            lambda path: QFileDialog.getExistingDirectory(self, "Matchup folder", path))

        self.model = QComboBox(editable=True)
        self.model.setCompleter(None)  # it would turn a typed claude-sonnet-5 into claude-sonnet-5-5
        self.model.addItems([sealed_sim.DEFAULT_MODEL, "claude-sonnet-5-5"])
        self.model.setCurrentText(settings.value("model", sealed_sim.DEFAULT_MODEL, str))
        form.addRow("Claude &model:", self.model)

        # Only whether the key is set: its value is never shown or saved.
        self.api_key = QLabel("ANTHROPIC_API_KEY is set" if os.environ.get("ANTHROPIC_API_KEY") else
                              "ANTHROPIC_API_KEY is not set. Set it, then restart the app.")
        form.addRow("API key:", self.api_key)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def add_path(self, form, title, key, exists, missing, browse):
        """Add a path field with a Browse button and, below it, a note for a path that doesn't exist."""
        edit, button, note = QLineEdit(), QPushButton("Browse..."), QLabel()
        label = QLabel(title)
        label.setBuddy(edit)
        button.setAccessibleName(f"Browse for {title.replace('&', '').rstrip(':')}")

        def check(path):
            note.setText(missing if path and not exists(path) else "")
            edit.setAccessibleDescription(note.text())
        edit.textChanged.connect(check)
        edit.setText(self.settings.value(key, "", str))
        button.clicked.connect(lambda: edit.setText(browse(edit.text()) or edit.text()))  # "" when cancelled

        row = QHBoxLayout()
        row.addWidget(edit)
        row.addWidget(button)
        form.addRow(label, row)
        form.addRow("", note)
        return edit, button, note

    def accept(self):
        self.settings.setValue("forge_jar", self.forge_jar.text())
        self.settings.setValue("matchup_folder", self.matchup_folder.text())
        self.settings.setValue("model", self.model.currentText().strip() or sealed_sim.DEFAULT_MODEL)
        super().accept()


class MainWindow(QMainWindow):
    """Shows the saved settings; File > Settings changes them."""

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.setWindowTitle("Sealed deck sim")
        self.setMinimumWidth(560)
        self.settings_action = self.menuBar().addMenu("&File").addAction("&Settings...", self.open_settings)

        body = QWidget()
        form = QFormLayout(body)
        self.forge_jar, self.matchup_folder, self.model = (QLineEdit(readOnly=True) for _ in range(3))
        form.addRow("Forge jar:", self.forge_jar)
        form.addRow("Matchup folder:", self.matchup_folder)
        form.addRow("Claude model:", self.model)
        self.setCentralWidget(body)
        self.show_settings()

    def show_settings(self):
        self.forge_jar.setText(self.settings.value("forge_jar", "", str) or "Not set")
        self.matchup_folder.setText(self.settings.value("matchup_folder", "", str) or "Not set")
        self.model.setText(self.settings.value("model", sealed_sim.DEFAULT_MODEL, str))

    def open_settings(self):
        dialog = SettingsDialog(self.settings, self)
        dialog.accepted.connect(self.show_settings)
        dialog.open()
