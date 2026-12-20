"""The Test tab of a matchup: full sims and goldfish games in Forge, and the draw sim."""
import threading

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout, QPlainTextEdit,
                               QProgressBar, QPushButton, QRadioButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from desktop import look, sims
from desktop.matchup_page import Task, add_row, heading, line

MODES = (("sim", "Full sim", "My deck against one of theirs"),
         ("goldfish", "Goldfish", "My deck against one that does nothing"),
         ("draw", "Draw sim", "Opening hands and draws, no Forge"))
TITLES = {mode: title for mode, title, _ in MODES}
SIDES = tuple(zip(sims.SIDES, ("On the play", "On the draw")))
NOT_KEPT = "The number of games can't be kept"


class Run(Task):
    """A test that is running. It belongs to the window, so it goes on whatever page is open."""

    def __init__(self, path, plan, test):
        super().__init__()
        self.path, self.plan, self.test, self.cancel = path, plan, test, threading.Event()
        self.playing, self.done, self.seconds = False, 0, 0  # seconds left, or 0 if nothing tells yet
        self.kept = True  # whether the number of games is kept in matchup.json
        self.step.connect(self.note)

    def note(self, step, counts):
        if step == "not kept":
            self.kept = False
            return
        self.playing = step == "playing"
        self.done, self.seconds = counts

    def text(self):
        games = f"{self.done:,} of {self.test.games:,} games"
        if self.cancel.is_set():
            return f"{games}. Forge is being stopped."
        if not self.playing:
            return f"{games}. Checking that Forge runs and can load the decks."
        return f"{games}, {sims.time_left(self.seconds)}" if self.seconds else games


def percent(rate):
    return f"{rate[0]:.1%}"


def range_text(rate):
    return f"{rate[1]:.0%} to {rate[2]:.0%}"


def counted(count, what):
    return f"{count:,} {what}{'s' if count != 1 else ''}"


def undecided(stats):
    """The draws and the games with no result, or "" if there are none."""
    parts = [counted(stats["draws"], "draw")] if stats["draws"] else []
    if stats["missing"]:
        parts.append(f"{counted(stats['missing'], 'game')} with no result")
    return " and ".join(parts)


def no_first_player(state):
    return f"{counted(state.left_out, 'game')} with no logged first player"


def column(*widgets, spacing=2, margins=(0, 0, 0, 0)):
    """The widgets below each other, as high as they need."""
    part = QWidget()
    layout = QVBoxLayout(part, spacing=spacing)
    layout.setContentsMargins(*margins)
    for widget in widgets:
        layout.addWidget(widget)
    return part


def table(name, titles, rows, widths):
    """A table. Its first column names the rows, and the others are on the right. A cell is a text, a (text, small
    text) pair or a widget. A screen reader says the row's name and the column before each text."""
    part = QWidget(accessibleName=name)
    grid = QGridLayout(part, horizontalSpacing=0, verticalSpacing=0)
    grid.setContentsMargins(0, 0, 0, 0)
    for i, width in enumerate(widths):
        grid.setColumnStretch(i, width)
    for i, row in enumerate([titles, *rows]):
        row_name = row[0].accessibleName() if isinstance(row[0], QWidget) else row[0]
        for j, content in enumerate(row):
            cell = QFrame()
            if i < len(rows):
                cell.setProperty("look", "underlined")
            layout = QVBoxLayout(cell, spacing=0)
            layout.setContentsMargins(12 if j else 0, 8 if i else 6, 12 if j < len(row) - 1 else 0, 8 if i else 6)
            if isinstance(content, QWidget):
                layout.addWidget(content)
            else:
                for text, kind in zip([content] if isinstance(content, str) else content, (None, "small")):
                    label = look.plain_label(text, kind if i else "column")
                    if j:
                        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                        if i:
                            title = titles[j] if isinstance(titles[j], str) else titles[j][0]
                            label.setAccessibleName(f"{row_name}, {title.replace('\n', ' ')}: {text}")
                    layout.addWidget(label)
            grid.addWidget(cell, i, j)
    return part


class RangeChart(QWidget):
    """A win rate and its 95% range on a scale from 30% to 70%, with a line at 50%. Its table has the numbers too."""

    def __init__(self, rate, thick=2):
        text = f"{percent(rate)}, 95% range {range_text(rate)}"
        super().__init__(accessibleName=text, toolTip=text, minimumWidth=140)
        self.setFixedHeight(20)
        self.rate, self.thick = rate, thick

    def x_of(self, rate):
        return 7 + (self.width() - 14) * (rate - 0.3) / 0.4

    def paintEvent(self, event):
        painter, gold, width = QPainter(self), QColor(look.COLORS["gold"]), self.width()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(look.COLORS["track"]), 1))
        painter.drawLine(QPointF(0, 10), QPointF(width, 10))
        painter.setPen(QPen(QColor(look.COLORS["secondary"]), 1.5, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(width / 2, 0), QPointF(width / 2, 20))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gold)
        low, high = (min(max(self.x_of(rate), 0), width) for rate in self.rate[1:])
        painter.drawRect(QRectF(low, 10 - self.thick / 2, high - low, self.thick))
        if 0.3 <= self.rate[0] <= 0.7:
            painter.drawEllipse(QPointF(self.x_of(self.rate[0]), 10), 4 + self.thick / 2, 4 + self.thick / 2)
        else:  # off the scale: an arrow at that end
            tip, back = (0, 10) if self.rate[0] < 0.3 else (width, width - 10)
            painter.drawPolygon([QPointF(tip, 10), QPointF(back, 4), QPointF(back, 16)])


def scale(most):
    """(step, top) of an axis that goes up to at least this many in at most four steps."""
    step = next(step for power in range(20) for step in (10 ** power, 2 * 10 ** power, 5 * 10 ** power)
                if 4 * step >= most)
    return step, max(1, -(-most // step)) * step


class WinsChart(QWidget):
    """A bar for each round with the number of games won in it. Its name has the numbers as text."""
    LEFT, TOP, HEIGHT = 44, 8, 150

    def __init__(self, wins, rounds, step, top):
        numbers = ", ".join(f"round {turn}: {count:,}" for turn, count in sorted(wins.items())).capitalize()
        super().__init__(accessibleName=f"Wins in each round. {numbers}", toolTip=numbers, minimumWidth=200)
        self.setFixedHeight(self.TOP + self.HEIGHT + 22)
        self.wins, self.rounds, self.step, self.top = wins, rounds, step, top

    def bar(self, turn):
        slot = (self.width() - self.LEFT) / len(self.rounds)
        width, height = min(24, 0.8 * slot), self.HEIGHT * self.wins.get(turn, 0) / self.top
        middle = self.LEFT + slot * (turn - self.rounds[0] + 0.5)
        return QRectF(middle - width / 2, self.TOP + self.HEIGHT - height, width, height)

    def paintEvent(self, event):
        painter, bottom = QPainter(self), self.TOP + self.HEIGHT
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = self.font()
        font.setPixelSize(12)
        painter.setFont(font)
        center = Qt.AlignmentFlag.AlignCenter
        for count in range(0, self.top + 1, self.step):
            y = bottom - self.HEIGHT * count / self.top
            painter.setPen(QColor(look.COLORS["track"]))
            painter.drawLine(QPointF(self.LEFT, y), QPointF(self.width(), y))
            painter.setPen(QColor(look.COLORS["secondary"]))
            painter.drawText(QRectF(0, y - 8, self.LEFT - 8, 16), Qt.AlignmentFlag.AlignRight | center, f"{count:,}")
        # Only as many round numbers as there's room for.
        slot, room = (self.width() - self.LEFT) / len(self.rounds), painter.fontMetrics().horizontalAdvance("0000")
        for turn in self.rounds[::int(room / slot) + 1]:
            x = self.bar(turn).center().x()
            painter.drawText(QRectF(x - room, bottom + 4, 2 * room, 16), center, str(turn))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(look.COLORS["gold"]))
        for turn in self.wins:
            painter.drawRect(self.bar(turn))


class SimTab(QWidget):
    """The choices on the left, and what is known about the chosen test on the right."""
    start = Signal(object, bool)  # the sims.Test to run, and whether to start over
    open_settings = Signal()

    def __init__(self, path, plan, forge, run, last):
        """plan is the one the page shows, with at least one of my decks. forge returns the saved path of Forge. run is
        the Run in the window, of any matchup, or None. last is the last run's (sims.Test, error, Run.kept), or None."""
        super().__init__()
        self.path, self.plan, self.forge, self.run = path, plan, forge, run
        self.state = None  # the sims.State of the chosen test, once it was read
        self.typed = False  # whether the fields have this test's number of games, and not one that is still to be read
        self.reading = None  # the Task that reads it. Setting its cancel stops it.
        self.drawing, self.draws = None, None  # the Task of the draw sim, and what it returned
        self.error, self.kept = last[1:] if last else ("", True)
        self.bar = self.progress = self.cancel_button = self.settings_button = None  # only while they are there

        layout = QHBoxLayout(self, spacing=14)
        layout.setContentsMargins(16, 14, 16, 16)
        self.setup = QScrollArea(widgetResizable=True, focusPolicy=Qt.FocusPolicy.NoFocus)
        self.setup.setFixedWidth(312)  # room for both buttons beside a scroll bar
        self.view = QScrollArea(accessibleName="Result", widgetResizable=True)
        for panel in (self.setup, self.view):
            panel.setProperty("look", "panel")
        layout.addWidget(self.setup)
        layout.addWidget(self.view, 1)
        self.add_choices(last[0] if last else None)
        if self.own_run():
            self.choose(run.test)
            self.follow(run)
        self.typed = bool(self.own_run() or not self.kept)  # then the file may have another number, or none

    # The choices

    def add_choices(self, test):
        """Add the fields, set to the given test or to the first choice."""
        self.choices = QWidget()
        form = QVBoxLayout(self.choices, spacing=16)
        form.setContentsMargins(0, 0, 0, 0)
        self.modes = {}
        options = QVBoxLayout(spacing=10)
        form.addLayout(options)
        for mode, title, about in MODES:
            self.modes[mode] = button = QRadioButton(title, accessibleDescription=about)
            text = look.plain_label(about, "small")
            text.setIndent(32)  # below the title
            options.addWidget(column(button, text, spacing=0))
        # The buttons have parents of their own, so nothing else makes them exclude each other.
        self.mode_group = QButtonGroup(self)
        for button in self.modes.values():
            self.mode_group.addButton(button)
        theirs = self.plan["theirs"]
        self.modes["sim"].setEnabled(bool(theirs))
        self.my_deck = QComboBox()
        self.my_deck.addItems([deck["label"] for deck in self.plan["mine"]])
        self.their_deck = QComboBox()
        self.their_deck.addItems([f"{deck['label']}, {deck['likelihood']:.0%} chance" for deck in theirs])
        for decks in (self.my_deck, self.their_deck):  # a long name mustn't make the panel wider
            decks.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.games = QSpinBox(minimum=1, maximum=sims.MAX_GAMES, buttonSymbols=QSpinBox.ButtonSymbols.NoButtons)
        self.workers = QSpinBox(minimum=1, maximum=64, value=2, buttonSymbols=QSpinBox.ButtonSymbols.NoButtons)
        self.new_match = look.CheckBox("New match for every game")
        form.addWidget(self.row("My deck", self.my_deck))
        self.sim_only = self.row("Their deck", self.their_deck)
        numbers = QWidget()
        pair = QHBoxLayout(numbers, spacing=12)
        pair.setContentsMargins(0, 0, 0, 0)
        pair.addWidget(self.row("Games", self.games))
        pair.addWidget(self.row("Forge at once", self.workers))
        self.forge_only = column(numbers, look.plain_label("Each Forge uses about 2 GB of memory.", "small"), spacing=8)
        about = look.plain_label("Splits play and draw more evenly. Each game then waits about 15 seconds for Forge to "
                                 "start.", "small")
        about.setIndent(32)
        self.new_match.setAccessibleDescription(about.text())
        self.goldfish_only = column(self.new_match, about)
        for part in (self.sim_only, self.forge_only, self.goldfish_only):
            form.addWidget(part)

        self.run_button, self.start_over_button = QPushButton(), QPushButton("Start over")
        self.run_button.setProperty("look", "main")
        content = column(self.choices, line(self.run_button, self.start_over_button), spacing=16,
                         margins=(18, 16, 18, 22))
        content.layout().addStretch()
        self.setup.setWidget(content)

        likely = max(range(len(theirs)), key=lambda i: theirs[i]["likelihood"], default=-1)
        self.choose(test or sims.Test("sim" if theirs else "goldfish", 0, likely))
        for field in (self.my_deck, self.their_deck):
            field.currentIndexChanged.connect(lambda index: self.another_test())
        for button in self.modes.values():
            button.toggled.connect(lambda on: on and self.another_test())
        self.games.valueChanged.connect(self.other_games)
        self.new_match.toggled.connect(self.other_games)
        self.run_button.clicked.connect(lambda: self.press_run(False))
        self.start_over_button.clicked.connect(lambda: self.press_run(True))

    def row(self, title, field):
        part = QWidget()
        form = QVBoxLayout(part)
        form.setContentsMargins(0, 0, 0, 0)
        add_row(form, title, field)
        return part

    def choose(self, test):
        self.modes[test.mode].setChecked(True)
        self.my_deck.setCurrentIndex(test.mine)
        if test.mode == "sim":
            self.their_deck.setCurrentIndex(test.theirs)
        self.workers.setValue(test.workers)
        self.set_games(test)

    def set_games(self, test):
        with QSignalBlocker(self.games), QSignalBlocker(self.new_match):  # nothing new to look up
            self.games.setValue(test.games)
            self.new_match.setChecked(test.new_match)

    def mode(self):
        return next(mode for mode, button in self.modes.items() if button.isChecked())

    def chosen(self):
        """The sims.Test that the fields show."""
        mode = self.mode()
        return sims.Test(mode, self.my_deck.currentIndex(), self.their_deck.currentIndex() if mode == "sim" else 0,
                         self.games.value(), mode == "goldfish" and self.new_match.isChecked(), self.workers.value())

    def own_run(self):
        """The Run of this matchup, or None."""
        return self.run if self.run and self.run.path == self.path else None

    def another_test(self):
        """Another test was chosen. Its games are those that were asked for before."""
        self.error, self.state, self.typed, self.drawing, self.draws = "", None, False, None, None
        self.kept = True  # or it isn't about this test
        self.look_up()

    def other_games(self):
        self.typed = True
        self.look_up()

    def look_up(self):
        """Read what is known about the chosen test, on another thread. The right side changes when that is there."""
        self.stop_reading()
        test = self.own_run().test if self.own_run() else self.chosen()
        if test.mode == "draw":
            self.render()
            return
        if not self.typed:
            test = test._replace(games=0)
        self.reading = Task()
        self.reading.cancel = threading.Event()
        self.reading.finished.connect(self.show_read)
        self.reading.start(sims.look_up, self.path, self.plan, test, self.forge(), self.reading.cancel)
        self.show_choices()

    def stop_reading(self):
        """Nothing needs any more what is being read. It can be 100,000 logs."""
        if self.reading:
            self.reading.cancel.set()
            self.reading = None

    def show_read(self):
        if not self.reading or self.reading.error is None:
            return  # about a test that isn't chosen any more
        reading, self.reading = self.reading, None
        if reading.error:
            self.error = reading.error
        else:
            self.state = reading.result
            if not self.typed:
                self.typed = True
                self.set_games(self.state.test)
        self.render()

    def showEvent(self, event):
        super().showEvent(event)
        if not event.spontaneous():  # the tab was opened. Its files may have changed since it was open before.
            self.look_up()

    def hideEvent(self, event):
        super().hideEvent(event)
        if not event.spontaneous():
            self.stop_reading()

    # Runs

    def press_run(self, start_over):
        if self.mode() != "draw":
            self.games.interpretText()  # on a Mac, a click leaves the cursor in the field
            self.workers.interpretText()
            self.start.emit(self.chosen(), start_over)
            return
        self.error, self.draws, self.drawing = "", None, Task()
        self.drawing.finished.connect(self.show_draws)
        self.drawing.start(sims.draw_sim, self.path, self.plan["mine"][self.my_deck.currentIndex()]["file"])
        self.render()
        look.announce(self.view, "The draw sim is running")

    def show_draws(self):
        if not self.drawing or self.drawing.error is None:
            return  # about a deck that isn't chosen any more
        drawing, self.drawing = self.drawing, None
        self.error, self.draws = drawing.error, drawing.result
        self.render()
        look.announce(self.view, self.error or "The draw sim is finished")

    def follow(self, run):
        """Show a run that started in the window: how far it is, or that another matchup is being tested."""
        self.run = run
        if self.own_run():
            self.error, self.kept = "", run.kept
            run.step.connect(self.show_progress)
        self.render()
        if self.cancel_button and self.isVisible():
            self.cancel_button.setFocus()

    def show_progress(self):
        if self.own_run() and self.kept and not self.run.kept:
            self.kept = False
            self.render()
            look.announce(self.view, NOT_KEPT)
        if self.bar and self.run:
            self.bar.setValue(self.run.done)
            self.progress.setText(self.run.text())

    def show_stopping(self):
        """The window cancelled the run. Its button says so until Forge has ended."""
        if self.cancel_button:
            self.cancel_button.setText("Stopping...")
            self.cancel_button.setEnabled(False)
            self.show_progress()
            self.view.setFocus()

    def stop(self):
        if self.run:
            self.run.cancel.set()
            self.show_stopping()
            look.announce(self.view, "Stopping the test")

    def run_ended(self, error):
        """The run in the window ended. error is what went wrong in it."""
        own, self.run = self.own_run(), None
        if own:
            self.error = error
            if self.isVisible():
                self.view.setFocus()  # not a button: a key that was pressed twice mustn't start anything
        self.look_up()

    # What the page shows

    def show_choices(self):
        """Show the fields and buttons of the chosen test. They are off while it runs."""
        mode, run, state = self.mode(), self.own_run(), self.state
        self.choices.setEnabled(not run)
        self.sim_only.setVisible(mode == "sim")
        self.forge_only.setVisible(mode != "draw")
        self.goldfish_only.setVisible(mode == "goldfish")
        action = state.action if state and mode != "draw" and not run else "run"
        ready = not self.drawing if mode == "draw" else \
            bool(state and not state.problem and not self.reading and not self.run)
        self.run_button.setText("Resume" if action == "resume" else f"Run {TITLES[mode].lower()}")
        self.run_button.setVisible(bool(action))
        self.run_button.setEnabled(ready)
        self.start_over_button.setVisible(bool(state and state.finished and mode != "draw" and not run))
        self.start_over_button.setEnabled(ready)

    def render(self):
        self.show_choices()
        # The new widgets take the place of the old ones, so the focus has to go along.
        focused = next((name for name in ("cancel_button", "settings_button")
                        if getattr(self, name) and getattr(self, name).hasFocus()), None)
        self.bar = self.progress = self.cancel_button = self.settings_button = None
        mode = self.mode()
        parts = self.draw_parts() if mode == "draw" else [*self.problems(), *self.forge_parts(mode)]
        content = column(*parts, spacing=20, margins=(22, 16, 22, 24))
        content.layout().addStretch()
        self.view.setWidget(content)
        if focused:
            (getattr(self, focused) or self.view).setFocus()

    def error_parts(self):
        """The error, with Forge's output in a box of its own: it can be long, and its lines too."""
        if not self.error:
            return []
        first, _, rest = self.error.partition("\n\n")
        output, _, last = rest.rpartition("\n\n")
        message = look.ErrorLabel("\n".join(filter(None, (first, last))), wordWrap=True, textInteractionFlags=(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard))
        if not output:
            return [message]
        details = QPlainTextEdit(output, readOnly=True, tabChangesFocus=True,
                                 accessibleName="The end of Forge's output")
        details.setFixedHeight(200)
        return [message, details]

    def problems(self):
        """What is wrong, or keeps a test from running."""
        parts = []
        if self.run and not self.own_run():
            parts.append(look.NoticeLabel(f"{self.run.path.name} is being tested\nOnly one test can run at a time. "
                                          "Draw sim works now too.", wordWrap=True))
        problem = self.state.problem if self.state and not self.own_run() else ""
        if problem:
            self.settings_button = QPushButton("Open settings")
            self.settings_button.clicked.connect(self.open_settings)
            parts.append(column(look.NoticeLabel(problem, wordWrap=True), line(self.settings_button), spacing=10))
        if not self.kept:  # a goldfish run's logs are found again only with both choices
            both = " and set New match for every game as it was" if self.mode() == "goldfish" else ""
            parts.append(look.NoticeLabel(
                f"{NOT_KEPT}\nmatchup.json in {self.path.name} can't be saved. After a restart, or after you choose "
                f"another test, enter the same number again{both} to go on with this one.", wordWrap=True))
        return parts + (self.error_parts() if self.error != problem else [])

    def title(self):
        """What the chosen test is about."""
        test = self.chosen()
        me = self.plan["mine"][test.mine]["label"]
        if test.mode == "sim":
            return f"{me} against {self.plan['theirs'][test.theirs]['label']}"
        return f"How fast {me} wins" if test.mode == "goldfish" else f"Opening hands and draws for {me}"

    def forge_parts(self, mode):
        """A full sim or the goldfish: its run or its result, and every pair so far."""
        run, state, test = self.own_run(), self.state, self.chosen()
        kind, title = TITLES[mode], look.Heading(self.title())
        title.setWordWrap(True)
        parts, result = [title], state and not run and state.result
        show = self.goldfish_result if mode == "goldfish" else self.sim_result
        result = show(result) if result else []
        if run:
            parts += [look.plain_label(f"{kind}, running", "secondary"), self.run_part(run)]
        elif state and state.finished and state.action:
            parts += self.stopped_parts(kind, state, bool(result))
        if not run and state:
            parts += result or ([] if len(parts) > 1 else [look.plain_label(self.not_run(state), "secondary")])
        if state and mode == "sim":
            parts.append(column(heading("Every pair so far", "message"), self.pairs(state.results, run and test),
                                spacing=6))
        if result and mode == "sim":
            parts.append(look.plain_label("Forge's AI plays both decks, so use these numbers to compare decks, not as "
                                          "exact odds.", "secondary"))
        return parts

    def not_run(self, state):
        if state.left_out:
            return f"Not run yet. The last run has no result: {no_first_player(state)}."
        left_out = undecided(state.result) if state.result and "draws" in state.result else ""
        return "Not run yet" + (f". The last run decided no game: {left_out}." if left_out else "")

    def games_bar(self, done, games):
        return QProgressBar(maximum=games, value=done, textVisible=False, maximumWidth=640,
                            accessibleName="Games finished")

    def run_part(self, run):
        self.bar = self.games_bar(run.done, run.test.games)
        self.progress = look.plain_label(run.text())
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.stop)
        about = "The result appears when every game is finished."
        batch = min(sims.engine_call(run.path, run.plan, run.test, "")[2].batch, run.test.games)
        if batch > 1:  # the bar stands still for minutes
            about += f" Games are counted in batches of {batch}."
        part = column(self.bar, self.progress, line(self.cancel_button), look.plain_label(about, "secondary"),
                      spacing=10)
        if run.cancel.is_set():
            self.show_stopping()
        return part

    def stopped_parts(self, kind, state, has_result):
        games = f"{state.finished:,} of {state.test.games:,} games"
        if state.finished == state.test.games and has_result:
            title, text = "", (f"All {state.finished:,} games are finished, but the result below isn't from these "
                               "games. Resume makes theirs.")
        elif state.finished == state.test.games:
            title, text = "no result yet", f"All {state.finished:,} games are finished. Resume makes their result."
        elif has_result or state.action == "run":  # it has one, so this isn't all there is
            title, text = "", f"{games} are finished. A run plays the others."
        else:
            title, text = "stopped", f"Stopped at {games}. Finished games are kept."
        return [look.plain_label(f"{kind}, {title}", "secondary")] * bool(title) + [
            column(self.games_bar(state.finished, state.test.games), look.plain_label(text), spacing=10)]

    def sim_result(self, stats):
        """The result of a pair, or [] if it has no decided games."""
        rate = sims.headline(stats)
        if not rate:
            return []
        rows, (blend, *_) = sims.rates(stats), sims.rates(stats)
        left_out = undecided(stats)
        about = "My win rate, half on the play and half on the draw" if blend[2] else \
            "My win rate in all games. A 50/50 blend needs games on the play and on the draw."
        scale_title = QWidget()
        grid = QGridLayout(scale_title, horizontalSpacing=0, verticalSpacing=2)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(look.plain_label("Win rate and 95% range", "column"), 0, 0, 1, 3)
        for i, (text, side) in enumerate((("30%", Qt.AlignmentFlag.AlignLeft), ("50%", Qt.AlignmentFlag.AlignHCenter),
                                          ("70%", Qt.AlignmentFlag.AlignRight))):
            label = look.plain_label(text, "column")
            label.setAlignment(side)
            grid.addWidget(label, 1, i)
            grid.setColumnStretch(i, 1)
        cells = [[title, percent(found) if found else "n/a", range_text(found) if found else "n/a", f"{games:,}",
                  RangeChart(found, 4 if found is blend[2] else 2) if found else QWidget()]
                 for title, games, found in rows]
        return [look.plain_label(f"Full sim, {counted(sims.games_in(stats), 'game')}"
                                 + (f", {left_out} left out" if left_out else ""), "secondary"),
                column(heading(percent(rate), "number"), look.plain_label(about),
                       look.plain_label(f"95% range {range_text(rate)}", "secondary")),
                table("Full sim result", ["", "Win rate", "95% range", "Games", scale_title], cells,
                      (18, 13, 18, 11, 40))]

    def pairs(self, results, running):
        """My decks against theirs. running is the sims.Test of the pair that runs now, if one does."""
        theirs, rows = self.plan["theirs"], []
        needs = {1: "Needs its pair", 2: "Needs both", 3: "Needs all three"}.get(
            len(theirs), f"Needs all {len(theirs)}")
        for i, me in enumerate(self.plan["mine"]):
            rows.append([me["label"]])
            for j in range(len(theirs)):
                rate = sims.headline(results[i, j]) if (i, j) in results else None
                if running and (running.mine, running.theirs) == (i, j):
                    rows[-1].append("Running")
                else:
                    rows[-1].append((percent(rate), range_text(rate)) if rate else "Not run")
            expected = sims.expected(self.plan, results, i)
            rows[-1].append(needs if expected is None else f"{expected:.1%}")
        titles = [(deck["label"], f"{deck['likelihood']:.0%} chance") for deck in theirs]
        return table("Win rate for every pair so far", ["My deck", *titles, "Expected, weighted\nby chance"], rows,
                     (22, *[19] * len(theirs), 21))

    def goldfish_result(self, sides):
        """The result of a deck against the goldfish, or [] if it has no games."""
        games = sims.games_in(sides)
        if not games:
            return []
        rounds = [turn for side in sides.values() for turn in side["rounds"]]
        axis = scale(max(wins for side in sides.values() for wins in side["rounds"].values())) if rounds else ()
        charts, rows = QWidget(), []
        row = QHBoxLayout(charts, spacing=36)
        row.setContentsMargins(0, 0, 0, 0)
        for key, title in SIDES:
            side = sides[key]
            low, high = side["middle"]
            middle = f"{low} to {high}" if low != high else str(low)
            found = bool(side["rounds"])
            rows.append([title, f"{side['games']:,}", f"{side['wins']:,}", f"{side['games'] - side['wins']:,}",
                         str(side["median"]) if found else "n/a", middle if found else "n/a"])
            parts = [heading(title, "message")]
            if found:
                round_label = look.plain_label("Forge round", "small")
                round_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                parts += [look.plain_label(f"Median win in round {side['median']}. Middle half: "
                                           f"round{'s' if low != high else ''} {middle}."),
                          look.plain_label("Wins in each round", "small"),
                          WinsChart(side["rounds"], range(min(rounds), max(rounds) + 1), *axis), round_label]
            else:
                parts.append(look.plain_label("No wins with a known round.", "secondary"))
            part = column(*parts, spacing=4)
            part.layout().addStretch()
            row.addWidget(part, 1)
        left_out = f", {no_first_player(self.state)} left out" if self.state.left_out else ""
        return [look.plain_label(f"Goldfish, {counted(games, 'game')} against 40 Plains{left_out}", "secondary"), charts,
                table("Goldfish result", ["", "Games", "Won", "Not won", "Median round", "Middle half"], rows,
                      (22, 12, 12, 14, 18, 22)),
                look.plain_label("Round N is usually my deck's Nth turn. Not won means my deck lost, for example by "
                                 "running out of cards, or the game was a draw.", "secondary")]

    def draw_parts(self):
        title = look.Heading(self.title())
        title.setWordWrap(True)
        if self.drawing:
            return [title, look.plain_label("Draw sim, running", "secondary"),
                    QProgressBar(maximum=0, maximumWidth=460, accessibleName="Shuffling the deck")]
        if not self.draws:
            return [*self.error_parts(), title, look.plain_label("Not run yet", "secondary")]
        play, draw, costs = self.draws

        deck = [[title, f"{play[key]:.0%}", f"{draw[key]:.0%}"] for title, key in (
            ("Spells I can cast on curve", "castable_on_curve"), ("Mulligan to 6 or 5", "mulligan_rate"),
            ("Mulligan to 5", "mulligan_to_5"))]
        deck += [[f"{turn} lands by turn {turn}", *(f"{side['land_drops'][turn]:.0%}" for side in (play, draw))]
                 for turn in (3, 4, 5)]
        spells = []
        for name, spell in sorted(play["spells"].items(), key=lambda item: (item[1]["on_curve"], item[0])):
            card = QWidget(accessibleName=name)
            row = QHBoxLayout(card, spacing=8)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(look.plain_label(name), 1)
            row.addWidget(look.ManaCost(costs[name]))
            spells.append([card, str(spell["copies"]), f"{spell['colors_by_mv']:.0%}", f"{spell['on_curve']:.0%}",
                           f"{draw['spells'][name]['on_curve']:.0%}"])
        parts = QWidget()
        layout = QHBoxLayout(parts, spacing=36)
        layout.setContentsMargins(0, 0, 0, 0)
        for name, rows, titles, widths, share in (
                ("Whole deck", deck, ["Share of games", "On the play", "On the draw"], (52, 24, 24), 2),
                ("Each spell", spells, ["Spell", "Copies", "Colors ready,\non the play", "On curve,\non the play",
                                        "On curve,\non the draw"], (41, 9, 18, 16, 16), 3)):
            part = column(heading(name if name == "Whole deck" else "Each spell, hardest to cast first", "message"),
                          table(name, titles, rows, widths), spacing=6)
            part.layout().addStretch()
            layout.addWidget(part, share)
        return [title, look.plain_label(f"Draw sim, {sims.SHUFFLES:,} shuffles each on the play and on the draw",
                                        "secondary"), parts,
                look.plain_label("On curve means castable on the turn that matches its mana value.", "secondary")]
