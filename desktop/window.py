"""The desktop app's main window with the list of matchups, and its dialogs."""
from datetime import datetime

from PySide6.QtCore import QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFrame, QHBoxLayout, QHeaderView, QLineEdit, QMainWindow, QMessageBox,
                               QPlainTextEdit, QPushButton, QSizePolicy, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

import sealed_sim
from desktop import look, matchups, sim_tab, sims
from desktop.chat_panel import Chats
from desktop.matchup_page import MatchupPage, Task, add_row, has_key, heading, key_notice
from sealed_sim import SimError


class FormDialog(QDialog):
    """A dialog with a heading, fields, an error message, and a bar with the main button and Cancel."""

    def __init__(self, title, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(title)
        self.resize(600, 0)  # not a minimum width: that would keep the dialog from growing for an error
        layout = QVBoxLayout(self, spacing=0)
        layout.setContentsMargins(0, 0, 0, 0)
        self.form = QVBoxLayout(spacing=16)
        self.form.setContentsMargins(24, 20, 24, 20)
        layout.addLayout(self.form)
        self.form.addWidget(look.Heading(title))
        self.error = look.ErrorLabel()
        self.error.hide()

    def add_path(self, title, path, browse, name=None):
        """Add a path field with a Browse button, which is named after the title or name. Returns both and the row."""
        edit, button = QLineEdit(path), QPushButton("Browse...")
        button.setAccessibleName(f"Browse for {name or title.replace('&', '').rstrip(':')}")
        button.clicked.connect(lambda: edit.setText(browse(edit.text()) or edit.text()))  # "" when cancelled

        line = QHBoxLayout(spacing=8)
        line.addWidget(edit)
        line.addWidget(button)
        return edit, button, add_row(self.form, title, edit, line)

    def finish(self):
        """Add the error message and the buttons, below the fields. Returns the main button."""
        self.form.addWidget(self.error)
        self.form.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        main = buttons.button(QDialogButtonBox.StandardButton.Ok)
        main.setProperty("look", "main")
        buttons.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)  # or the stylesheet's button bar isn't drawn
        buttons.setContentsMargins(24, 16, 24, 16)
        buttons.layout().setSpacing(8)
        self.layout().addWidget(buttons)
        return main


class SettingsDialog(FormDialog):
    """Edits the saved settings: OK saves them, Cancel discards the changes."""

    def __init__(self, new_settings, parent):
        super().__init__("Settings", parent)
        self.new_settings = new_settings
        settings = new_settings()
        self.forge_jar, self.forge_jar_browse, _ = self.add_path(
            "&Forge jar:", settings.value("forge_jar", "", str),
            lambda path: QFileDialog.getOpenFileName(self, "Forge jar", path, "Forge (*.jar *.exe);;All files (*)")[0])
        self.matchup_folder, self.matchup_folder_browse, _ = self.add_path(
            "Matchup f&older:", settings.value("matchup_folder", "", str),
            lambda path: QFileDialog.getExistingDirectory(self, "Matchup folder", path))

        self.model = QComboBox(editable=True)
        self.model.setCompleter(None)  # it would turn a typed claude-sonnet-5 into claude-sonnet-5-5
        self.model.addItems([sealed_sim.DEFAULT_MODEL, "claude-sonnet-5-5"])
        self.model.setCurrentText(settings.value("model", sealed_sim.DEFAULT_MODEL, str))
        add_row(self.form, "Claude &model:", self.model)

        # Only whether the key is set: its value is never shown or saved.
        self.api_key = look.plain_label("ANTHROPIC_API_KEY is set" if has_key() else
                                        "ANTHROPIC_API_KEY is not set. Set it, then restart the app.", "secondary")
        add_row(self.form, "API key:", self.api_key)
        self.finish()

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
        self.error.show_error("Your settings couldn't be saved.\n"
                              "Press OK to try again, or Cancel to discard your changes.")


class MatchupDialog(FormDialog):
    """Asks for a matchup's name, pools and notes. Build decks saves them in its folder: then that is self.path, and
    self.setup what was saved. For a matchup that has its folder already, path is that folder and the name is fixed."""

    def __init__(self, folder, path, parent):
        super().__init__("Change pools or notes" if path else "New matchup", parent)
        self.folder, self.path = folder, path
        self.reads = {}  # {pool field: the Task that reads its file now}
        self.waiting = False  # whether Build decks waits for the reads
        setup = matchups.read_setup(path) if path else matchups.SETUP
        if not has_key():
            self.form.addWidget(key_notice())
        self.name = QLineEdit(path.name if path else "", readOnly=bool(path))
        add_row(self.form, "&Name", self.name).addWidget(look.plain_label("Also the name of its folder", "small"))
        self.my_pool, self.my_count = self.add_pool("My &pool", "my pool", setup["my_pool"])
        self.opponent_pool, self.opponent_count = self.add_pool("&Opponent's pool", "the opponent's pool",
                                                                setup["opponent_pool"])
        self.notes = QPlainTextEdit(setup["notes"], tabChangesFocus=True)
        self.notes.setFixedHeight(76)
        self.status = look.plain_label("", "small")  # always there, so the dialog doesn't grow for it
        add_row(self.form, "No&tes for Claude (optional)", self.notes).addWidget(self.status)
        self.build_button = self.finish()
        self.build_button.setText("Build decks")
        self.build_button.setEnabled(has_key())
        self.problems = dict.fromkeys((self.name, self.my_pool, self.opponent_pool), "")
        for field in (*self.problems, self.notes):
            field.textChanged.connect(self.stop_waiting)  # Build decks goes on only with what it was pressed for
        if path:
            self.read_pools(self.my_pool, self.opponent_pool)

    def add_pool(self, title, name, path):
        edit, button, row = self.add_path(title, path, lambda path: QFileDialog.getOpenFileName(
            self, title.replace("&", ""), path, "Pools (*.csv *.txt);;All files (*)")[0], name)
        edit.setPlaceholderText("CSV export or a list like 2 Serra Angel")
        count = look.plain_label("", "small")
        row.addWidget(count)
        edit.textChanged.connect(lambda: self.forget(edit, count))
        edit.editingFinished.connect(lambda: self.read_pools(edit))
        button.clicked.connect(lambda: self.read_pools(edit))  # after add_path's own, which fills the field
        return edit, count

    def forget(self, field, count):
        """A pool field changed: what is known about its file, or still being read, is about another one."""
        self.reads.pop(field, None)
        self.problems[field] = ""
        count.clear()

    def read_pools(self, *fields):
        """Read these fields' files in the background, so a slow drive can't freeze the window. No file is fine."""
        for field in fields:
            if field.text():
                read = self.reads[field] = Task()
                read.finished.connect(self.show_pools)
                read.start(matchups.count_cards, field.text(), self.path)
        if not any(field.text() for field in fields):
            self.show_pools()
        elif self.waiting:
            self.status.setText("Reading the pools...")
            look.announce(self.status, self.status.text())

    def show_pools(self):
        """Show how many cards each pool that was read has, or what's wrong with it. Then Build decks can go on."""
        if QApplication.mouseButtons():  # a message makes the dialog grow, and that would move what is being clicked
            QTimer.singleShot(50, self, self.show_pools)
            return
        for field, count in ((self.my_pool, self.my_count), (self.opponent_pool, self.opponent_count)):
            if field in self.reads and self.reads[field].error is not None:
                read = self.reads.pop(field)
                self.problems[field] = read.error
                count.setText("" if read.error else matchups.cards(read.result))
        waited = self.waiting
        if waited:
            if self.reads:
                return
            self.stop_waiting()
            if not any(self.problems.values()):
                self.save()
            if not any(self.problems.values()):
                super().accept()
                return
        message = "\n".join(filter(None, self.problems.values()))
        if waited or message != self.error.text():
            self.error.show_error(message)
        if waited:
            next(field for field, problem in self.problems.items() if problem).setFocus()

    def accept(self):
        """Build decks: check everything, with both files read again because they may have changed since."""
        self.problems = {self.name: "", self.my_pool: "" if self.my_pool.text() else "Choose your pool.",
                         self.opponent_pool: "" if self.opponent_pool.text() else "Choose the opponent's pool."}
        if not self.path:
            try:
                matchups.new_path(self.folder, self.name.text())
            except SimError as error:
                self.problems[self.name] = str(error)
        self.waiting = True
        self.build_button.setEnabled(False)
        self.read_pools(self.my_pool, self.opponent_pool)

    def stop_waiting(self):
        self.waiting = False
        self.status.clear()
        self.build_button.setEnabled(has_key())

    def reject(self):
        self.stop_waiting()  # or a read that ends before the dialog is gone would still start the build
        super().reject()

    def save(self):
        """Save the values in the matchup's folder. A new matchup gets its folder now."""
        self.setup = {"my_pool": self.my_pool.text(), "opponent_pool": self.opponent_pool.text(),
                      "notes": self.notes.toPlainText()}
        try:
            if self.path:
                matchups.check_free(self.path)  # they keep the pools and notes they were built with
            else:
                path = matchups.new_path(self.folder, self.name.text())
                path.mkdir()
                self.path = path
                self.name.setReadOnly(True)  # if saving fails below, the next try uses this folder
            matchups.save_setup(self.path, **self.setup)
        except (SimError, OSError) as error:
            self.problems[self.name] = matchups.explain(error)


class MatchupList(QWidget):
    """The first screen: a row for each matchup, or what to do first."""
    opened = Signal(object)  # a matchup's folder

    def __init__(self):
        super().__init__()
        body = QWidget(maximumWidth=1120)
        QHBoxLayout(self).addWidget(body)
        self.layout().setContentsMargins(0, 0, 0, 0)
        layout = QVBoxLayout(body, spacing=16)
        layout.setContentsMargins(24, 16, 24, 32)
        self.new_button = QPushButton("New matchup")
        self.new_button.setProperty("look", "main")
        top = QHBoxLayout()
        top.addWidget(heading("Matchups", "page"))
        top.addStretch()
        top.addWidget(self.new_button)
        layout.addLayout(top)

        self.message = QFrame(sizePolicy=QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum))
        self.message.setProperty("look", "panel")
        self.message_title, self.message_text = heading("", "message"), look.plain_label("")
        self.settings_button = QPushButton("Open settings")
        self.settings_button.setProperty("look", "main")
        column = QVBoxLayout(self.message, spacing=12)
        column.setContentsMargins(32, 28, 32, 28)
        column.addWidget(self.message_title)
        column.addWidget(self.message_text)
        column.addWidget(self.settings_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.message)

        self.paths = []  # each row's folder
        self.table = QTableWidget(0, 4, accessibleName="Matchups", showGrid=False, tabKeyNavigation=False,
                                  editTriggers=QAbstractItemView.EditTrigger.NoEditTriggers,
                                  selectionBehavior=QAbstractItemView.SelectionBehavior.SelectRows,
                                  selectionMode=QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setProperty("look", "panel")
        self.table.setHorizontalHeaderLabels(["Name", "Status", "Latest win rate", "Last changed"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().sectionResized.connect(
            lambda column, old, width: column == 2 and self.fit_rows(width))
        self.table.verticalHeader().hide()
        self.table.cellActivated.connect(lambda row, column: self.opened.emit(self.paths[row]))  # Enter, double-click
        self.table.cellClicked.connect(lambda row, column: column or self.opened.emit(self.paths[row]))  # the name
        layout.addWidget(self.table, 1)
        layout.addStretch()

    def refresh(self, folder):
        """Read the matchup folder again. The same matchup stays selected."""
        rows, title, text = [], "No matchups yet", "Press New matchup to build decks for your first one."
        usable = bool(folder)
        if not folder:
            title = "Choose a matchup folder first"
            text = "Each matchup gets its own folder inside it, with the decks and the results."
        else:
            try:
                rows = matchups.list_matchups(folder, datetime.now())
            except SimError as error:
                usable, title, text = False, "Check the matchup folder", f"{error} Choose another one in the settings."
        self.new_button.setEnabled(usable)
        self.message_title.setText(title)
        self.message_text.setText(text)
        self.settings_button.setVisible(not usable)
        self.message.setVisible(not rows)
        self.table.setVisible(bool(rows))

        selected = self.paths[self.table.currentRow()] if self.table.currentRow() >= 0 else None
        self.paths = [row.path for row in rows]
        self.table.setRowCount(0)
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            missing = "See results.txt" if row.status == "Tested" else "No result"
            for column, value, color in ((0, row.path.name, "bright_gold"), (1, row.status, "text"),
                                         (2, "" if row.pair else missing, "secondary"), (3, row.changed, "text")):
                item = QTableWidgetItem(value)
                item.setForeground(QColor(look.COLORS[color]))
                self.table.setItem(i, column, item)
            if row.pair:
                rate = f"{row.win_rate:.1%}"
                self.table.item(i, 2).setData(Qt.ItemDataRole.AccessibleTextRole, f"{rate}, {row.pair}")
                cell = QWidget()
                lines = QVBoxLayout(cell, spacing=0)
                lines.setContentsMargins(0, 8, 0, 8)
                lines.addWidget(look.plain_label(rate))
                lines.addWidget(look.plain_label(row.pair, "small"))
                self.table.setCellWidget(i, 2, cell)
        self.fit_rows(self.table.columnWidth(2))
        if rows:
            self.table.setCurrentCell(self.paths.index(selected) if selected in self.paths else 0, 0)

    def fit_rows(self, width):
        """Make each row as high as its win rate needs in a column this wide. The pair's names wrap in a narrow one."""
        for i in range(self.table.rowCount()):
            cell = self.table.cellWidget(i, 2)
            # The stylesheet keeps 12 pixels free on both sides of a cell, and one below it for the row's line.
            self.table.setRowHeight(i, cell.layout().heightForWidth(width - 24) + 1 if cell else 37)


class MainWindow(QMainWindow):
    """The list of matchups, or the open matchup. new_settings opens the settings store; build makes the decks."""

    def __init__(self, new_settings, build=sealed_sim.build_decks):
        super().__init__()
        self.new_settings = new_settings
        self.build = build
        self.building = None  # the Task of the build that is running; only one at a time
        self.errors = {}  # {matchup folder: what went wrong in its last build}, while the app runs
        self.testing = None  # the sim_tab.Run that is running; only one at a time
        self.tested = {}  # {matchup folder: (plan, test, error, Run.kept) of its last test}, while the app runs
        self.chats = Chats(new_settings)
        self.leaving = False
        self.setWindowTitle("Sealed deck sim")
        self.setMinimumWidth(560)
        self.resize(QSize(1280, 760).boundedTo(self.screen().availableSize()))
        self.settings_action = self.menuBar().addMenu("&File").addAction("&Settings...", self.open_settings)
        self.page = None  # the open matchup
        self.list = MatchupList()
        self.list.new_button.clicked.connect(lambda: self.edit_matchup(None))
        self.list.settings_button.clicked.connect(self.open_settings)
        self.list.opened.connect(self.open_matchup)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.list)
        self.setCentralWidget(self.stack)
        self.show_list()

    def matchup_folder(self):
        return self.new_settings().value("matchup_folder", "", str).strip()

    def open_settings(self):
        dialog = SettingsDialog(self.new_settings, self)
        dialog.accepted.connect(lambda: self.list.refresh(self.matchup_folder()))
        dialog.accepted.connect(lambda: self.page and self.page.tests and self.page.tests.look_up())
        dialog.open()

    def show_page(self, page):
        """Show a matchup's page, or with None the list."""
        old, self.page = self.page, page
        if page:
            self.stack.addWidget(page)
        self.stack.setCurrentWidget(page or self.list)
        if old:
            self.stack.removeWidget(old)
            old.deleteLater()  # not now: one of its buttons may have been the click that brought us here

    def show_list(self):
        self.list.refresh(self.matchup_folder())
        self.show_page(None)
        self.list.table.setFocus()

    def open_matchup(self, path, building=False):
        page = MatchupPage(path, self.errors.get(path, ""), building)
        page.back.connect(self.show_list)
        page.build.connect(lambda setup: self.start_build(path, setup))
        page.change.connect(lambda: self.edit_matchup(path))
        page.add_chat(self.chats.panel(path, building))
        self.show_page(page)
        self.add_tests(page)  # can hide the chat, which only opens on its newest message if it was laid out before
        page.setFocus()

    def edit_matchup(self, path):
        """Ask for a matchup's pools and notes, then build its decks. path is None for a new matchup."""
        dialog = MatchupDialog(self.matchup_folder(), path, self)
        dialog.accepted.connect(lambda: self.start_build(dialog.path, dialog.setup))
        dialog.open()

    def start_build(self, path, setup):
        """Build a matchup's decks with exactly these pools and notes, whatever its matchup.json says by now."""
        self.errors.pop(path, None)
        self.open_matchup(path, building=True)
        self.building = Task()
        self.building.step.connect(self.page.show_step)
        self.building.finished.connect(self.finish_build)
        model = self.new_settings().value("model", sealed_sim.DEFAULT_MODEL, str)
        self.building.start(matchups.build, self.build, path, setup, model, self.building.step.emit)

    def finish_build(self):
        error, self.building = self.building.error, None
        path = self.page.path  # still the matchup being built: nothing leaves its page during a build
        if error:
            self.errors[path] = error
        self.open_matchup(path)
        look.announce(self.page, error or "The decks are built")

    def add_tests(self, page):
        """Add the Test tab. It's off until there are decks, and open if this matchup is being tested now."""
        run = self.testing if self.testing and self.testing.path == page.path else None
        plan = run.plan if run else page.plan
        page.tests = None
        if plan and plan["mine"]:
            tested, *last = self.tested.get(page.path, (None,))
            page.tests = sim_tab.SimTab(page.path, plan, lambda: self.new_settings().value("forge_jar", "", str),
                                        self.testing, last if tested == plan else None)
            page.tests.start.connect(self.start_test)
            page.tests.open_settings.connect(self.open_settings)
        page.tabs.setTabEnabled(page.tabs.addTab(page.tests or QWidget(), "Test"), bool(page.tests))
        if run:
            page.tabs.setCurrentWidget(page.tests)
            page.setFocusProxy(page.tests.cancel_button)

    def start_test(self, test, start_over):
        tab = self.page.tests
        self.testing = run = sim_tab.Run(tab.path, tab.plan, test)
        run.finished.connect(self.finish_test)
        tab.follow(run)
        run.start(sims.run, run.path, run.plan, test, tab.forge(), start_over, run.cancel, run.step.emit)
        look.announce(self, f"Test started: {tab.title()}")

    def finish_test(self):
        run, self.testing = self.testing, None
        self.tested[run.path] = run.plan, run.test, run.error, run.kept
        if self.leaving:
            self.close()
            return
        if not self.page:
            self.list.refresh(self.matchup_folder())
        elif self.page.tests:
            self.page.tests.run_ended(run.error)
        ended = "is finished" if run.result else "has stopped"
        if run.error:
            ended = f"failed. {run.error.partition('\n')[0]}"
        look.announce(self, f"The test of {run.path.name} {ended}")

    def closeEvent(self, event):
        if not self.testing and (self.leaving or not self.building):
            super().closeEvent(event)
            return
        event.ignore()
        if self.leaving:  # it closes when Forge has ended
            return
        texts, stay = [], "Keep building"
        if self.building:
            texts.append("Claude is still building decks. If you close the app now, the decks are lost, and the "
                         "request to Claude may still be billed to your API key.")
        if self.testing:
            texts.append(f"{self.testing.path.name} is still being tested. If you close the app now, the test stops. "
                         "The finished games are kept, so you can resume it later.")
            stay = "Keep the app open" if self.building else "Keep testing"
        question = QMessageBox(QMessageBox.Icon.Warning, "Close the app?",
                               "\n\n".join(texts),
                               QMessageBox.StandardButton.Close | QMessageBox.StandardButton.Cancel, self)
        question.setTextFormat(Qt.TextFormat.PlainText)  # it can have a matchup's name in it
        question.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        question.button(QMessageBox.StandardButton.Cancel).setText(stay)
        question.setDefaultButton(QMessageBox.StandardButton.Cancel)
        question.button(QMessageBox.StandardButton.Close).clicked.connect(self.leave)
        question.open()

    def leave(self):
        """Close the window during a build or a test. A build's thread is a daemon thread, so it ends with the app.
        A test is stopped first, and finish_test closes the window when Forge has ended."""
        self.leaving = True
        if not self.testing:
            self.close()
            return
        self.testing.cancel.set()
        self.setWindowTitle("Stopping the test...")
        self.stack.setEnabled(False)
        self.menuBar().setEnabled(False)
        if self.page and self.page.tests:
            self.page.tests.show_stopping()
