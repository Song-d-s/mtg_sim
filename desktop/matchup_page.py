"""The page of one matchup: its decks, the build that makes them, or why there are none yet."""
import os
import re
import threading
import traceback

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QTabWidget,
                               QVBoxLayout, QWidget)

from desktop import look, matchups
from sealed_sim import SimError

STEPS = (  # what each build step is called before, during and after it
    ("Read both pools", "Reading both pools", "Read both pools"),
    ("Get the card text from Scryfall", "Getting the card text from Scryfall", "Got the card text from Scryfall"),
    ("Have Claude build the decks", "Claude is building the decks", "Claude built the decks"),
    ("Check every deck against its pool", "Checking every deck against its pool",
     "Checked every deck against its pool"))
REACHED = {"": 0, "pools": 1, "cards": 2, "building": 2, "checked": 4}  # how many steps the engine's progress means
MARKS = (("○", "Not started", "secondary"), ("●", "In progress", "active"), ("✓", "Done", "done"))


def has_key():
    """Whether the API key is set. The app never shows or saves its value."""
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def key_notice(use="Building decks"):
    return look.NoticeLabel(f"ANTHROPIC_API_KEY is not set\n{use} needs it. Set it, then restart the app.")


class Task(QObject):
    """Work on its own thread. It's a daemon thread, so leaving the app never waits for Claude or a slow drive."""
    step = Signal(str, object)  # a build's progress
    finished = Signal()
    result = None  # what the work returned
    error = None  # None until it's done, then what went wrong or ""

    def start(self, work, *args):
        threading.Thread(target=self.run, args=(work, args), daemon=True).start()

    def run(self, work, args):
        message = ""
        try:
            self.result = work(*args)
        except BaseException as error:  # SystemExit too: a thread that just ends would leave the window waiting
            message = matchups.explain(error)
            if not isinstance(error, (SimError, OSError)):
                traceback.print_tb(error.__traceback__)  # only where: the error's own text can hold the API key
        self.error = message
        self.finished.emit()


def add_row(form, title, field, line=None):
    """Add a field with its label above it. line is the layout the field is in, if it shares its line.
    Returns the row's layout, for anything below the field."""
    label = QLabel(title, textFormat=Qt.TextFormat.PlainText)
    label.setBuddy(field)
    row = QVBoxLayout(spacing=4)
    row.addWidget(label)
    if line:
        row.addLayout(line)
    else:
        row.addWidget(field)
    form.addLayout(row)
    return row


def line(*widgets, spacing=8):
    """The widgets side by side, at the left."""
    row = QWidget()
    layout = QHBoxLayout(row, spacing=spacing)
    layout.setContentsMargins(0, 0, 0, 0)
    for widget in widgets:
        layout.addWidget(widget)
    layout.addStretch()
    return row


def heading(text, place):
    label = look.Heading(text)
    label.setProperty("look", place)
    return label


def deck_mana(colors):
    """The symbols for a deck's colors: B, R and G for "BR splash G"."""
    letters = dict.fromkeys("".join(re.findall(r"\b[WUBRGC]+\b", colors)))
    return look.ManaCost("".join(f"{{{letter}}}" for letter in letters))


def card_table(title, cards):
    table = QWidget()
    grid = QGridLayout(table, horizontalSpacing=8, verticalSpacing=8)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setColumnMinimumWidth(0, 24)
    grid.setColumnStretch(1, 1)
    top = QFrame()
    top.setProperty("look", "underlined")
    row = QHBoxLayout(top, spacing=6)
    row.setContentsMargins(0, 0, 0, 4)
    row.addWidget(heading(title, "group"))
    row.addWidget(look.plain_label(str(sum(count for count, *_ in cards)), "secondary"), 1)
    grid.addWidget(top, 0, 0, 1, 3)
    for i, (count, name, cost) in enumerate(cards, 1):
        grid.addWidget(look.plain_label(str(count), "secondary"), i, 0, Qt.AlignmentFlag.AlignRight)
        grid.addWidget(look.plain_label(name), i, 1)
        if cost:
            grid.addWidget(look.ManaCost(cost), i, 2, Qt.AlignmentFlag.AlignRight)
    return table


class MatchupPage(QWidget):
    """One matchup, as its folder is when the page opens. Its tabs are in self.tabs, and the Decks tab's panels in
    self.panels. error is what went wrong in its last build."""
    back, change = Signal(), Signal()
    build = Signal(object)  # the pools and notes the page shows

    def __init__(self, path, error="", building=False):
        super().__init__()
        self.path = path
        self.plan = None  # what read_plan returned, if there are decks
        self.build_button = self.change_button = None  # only while there are no decks
        self.reached, self.pool_text = None, ""

        self.back_button = QPushButton("‹", enabled=not building, accessibleName="Back to matchups")
        self.back_button.setProperty("look", "back")
        self.back_button.clicked.connect(self.back)
        self.title = heading("", "matchup")
        self.title.ensurePolished()  # so the name is cut to fit in the stylesheet's font
        self.title.setText(self.title.fontMetrics().elidedText(path.name, Qt.TextElideMode.ElideRight, 480))
        self.title.setAccessibleName(path.name)
        top = line(self.back_button, self.title)
        top.layout().setContentsMargins(16, 0, 20, 6)  # level with the tabs, whose underline is below their text
        self.tabs = QTabWidget()
        self.tabs.setCornerWidget(top, Qt.Corner.TopLeftCorner)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabs)

        decks = QWidget()
        column = QVBoxLayout(decks, spacing=14)
        column.setContentsMargins(16, 14, 16, 16)
        self.error = look.ErrorLabel(wordWrap=True)
        self.error.hide()
        column.addWidget(self.error)
        self.panels = QHBoxLayout(spacing=14)
        column.addLayout(self.panels, 1)
        self.list = QListWidget(accessibleName="Decks", verticalScrollMode=QListWidget.ScrollMode.ScrollPerPixel,
                                horizontalScrollBarPolicy=Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setFixedWidth(272)
        self.view = QScrollArea(accessibleName="Open deck", widgetResizable=True)
        for panel in (self.list, self.view):
            panel.setProperty("look", "panel")
        side_by_side = QHBoxLayout(spacing=14)
        side_by_side.addWidget(self.list)
        side_by_side.addWidget(self.view, 1)
        self.panels.addLayout(side_by_side, 1)
        self.tabs.addTab(decks, "Decks")

        self.views = []  # what each row of the list opens
        self.list.currentItemChanged.connect(self.open_row)
        if building:
            self.fill_list({"mine": [], "theirs": []})
            self.show_step()
        elif not (path / "plan.json").exists():
            self.fill_list({"mine": [], "theirs": []})
            self.show_no_decks(error)
        else:
            self.show_decks(error)
        self.setFocusProxy(self.list if self.list.currentItem() else self.view)

    def add_chat(self, panel):
        """Add the chat at the right of the decks. In a narrow window it's below them."""
        self.chat = panel
        self.panels.addWidget(panel)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < 1152  # the open deck would have less than 480 pixels beside the chat
        self.panels.setDirection(QHBoxLayout.Direction.TopToBottom if narrow else QHBoxLayout.Direction.LeftToRight)
        self.panels.setStretch(1, int(narrow))  # below the decks, the chat is as high as they are

    # The deck list

    def show_decks(self, error):
        try:
            plan = matchups.read_plan(self.path)
        except SimError as damaged:
            error = "\n".join(filter(None, (error, str(damaged))))
        else:
            self.plan = plan
            title = "Claude's analysis"
            self.add_row(title, look.plain_label(title), opens=lambda: self.show_view(
                look.Heading(title), self.paragraph(plan["analysis"])))
            self.fill_list(plan)
            self.list.setCurrentRow(2 if plan["mine"] else 0)
        self.error.setText(error)
        self.error.setVisible(bool(error))

    def fill_list(self, plan):
        for side, title in (("mine", "My decks"), ("theirs", "Their likely decks")):
            theirs = side == "theirs"
            self.add_row(title, heading(title, "side"),
                         *([look.plain_label("Chance", "small")] if theirs and plan[side] else []))
            if not plan[side]:
                self.add_row("None yet", look.plain_label("None yet", "secondary"))
            for deck in plan[side]:
                mana, chance = deck_mana(deck["colors"]), f"{deck['likelihood']:.0%}"
                spoken = [deck["label"], theirs and f"{chance} chance", mana.accessibleName()]
                self.add_row(", ".join(filter(None, spoken)), look.plain_label(deck["label"]),
                             *([look.plain_label(chance, "small")] if theirs else []), mana,
                             opens=lambda deck=deck: self.show_deck(deck))

    def add_row(self, spoken, label, *others, opens=None):
        """Add a row to the deck list. Without something to open it's a heading, and the arrow keys skip it."""
        row = QWidget()
        layout = QHBoxLayout(row, spacing=8)
        layout.setContentsMargins(10, 7 if opens else 14, 10, 7 if opens else 4)
        layout.addWidget(label, 1)
        for widget in others:
            widget.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
            layout.addWidget(widget)
        for widget in row.findChildren(QWidget):
            widget.ensurePolished()  # the height below depends on the stylesheet's fonts
        item = QListWidgetItem()
        # As high as its text needs beside a scroll bar, plus the row's border. Without a wrapping label there's no
        # height for a width.
        item.setSizeHint(QSize(0, 2 + max(layout.heightForWidth(238), layout.minimumSize().height())))
        item.setData(Qt.ItemDataRole.AccessibleTextRole, spoken)
        if not opens:
            item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.views.append(opens)
        self.list.addItem(item)
        self.list.setItemWidget(item, row)

    def open_row(self, current, previous):
        for item, role in ((previous, QPalette.ColorRole.WindowText), (current, QPalette.ColorRole.Link)):
            if item:
                self.list.itemWidget(item).findChild(QLabel).setForegroundRole(role)
        if current:
            self.views[self.list.row(current)]()

    # What is open in the middle

    def show_view(self, *widgets):
        content = QWidget()
        layout = QVBoxLayout(content, spacing=16)
        layout.setContentsMargins(20, 16, 20, 22)
        for widget in widgets:
            layout.addWidget(widget)
        layout.addStretch()
        self.view.setWidget(content)

    def paragraph(self, text):
        label = look.plain_label(text)
        label.setMaximumWidth(560)
        return label

    def show_deck(self, deck):
        name = look.Heading(deck["label"])
        name.setWordWrap(True)
        top = [name, deck_mana(deck["colors"])]
        if re.search(r"[^WUBRGC/ ]", deck["colors"]):  # "BR splash G" says more than its symbols
            top.append(look.plain_label(deck["colors"], "secondary"))
        about = [self.paragraph(deck["plan"])] if deck["plan"] else []
        if deck["sideboard_notes"]:
            about.append(self.paragraph(f"Sideboard notes. {deck['sideboard_notes']}"))
        try:
            groups = matchups.read_cards(self.path, deck["file"])
        except SimError as error:
            self.show_view(line(*top), *about, look.ErrorLabel(str(error), wordWrap=True))
            return
        top.append(look.plain_label(matchups.cards(sum(count for _, cards in groups for count, *_ in cards)),
                                    "secondary"))
        tables = [card_table(title, cards) for title, cards in groups if cards]
        columns = QWidget()
        layout = QHBoxLayout(columns, spacing=32)
        layout.setContentsMargins(0, 0, 0, 0)
        for part in (tables[:1], tables[1:]):
            column = QVBoxLayout(spacing=20)
            for table in part:
                column.addWidget(table)
            column.addStretch()
            layout.addLayout(column, 1)
        self.show_view(line(*top), *about, columns)

    def show_no_decks(self, error):
        setup = matchups.read_setup(self.path)
        self.build_button = QPushButton("Build again")
        self.build_button.setProperty("look", "main")
        self.build_button.setEnabled(bool(has_key() and setup["my_pool"] and setup["opponent_pool"]))
        self.build_button.clicked.connect(lambda: self.build.emit(setup))
        self.change_button = QPushButton("Change pools or notes")
        self.change_button.clicked.connect(self.change)
        fields = QWidget(maximumWidth=560)
        form = QVBoxLayout(fields, spacing=12)
        form.setContentsMargins(0, 0, 0, 0)
        for title, pool in (("My pool", setup["my_pool"]), ("Opponent's pool", setup["opponent_pool"])):
            add_row(form, title, QLineEdit(pool, readOnly=True, placeholderText="Not chosen yet"))
        notes = QPlainTextEdit(setup["notes"], readOnly=True, tabChangesFocus=True, placeholderText="None")
        notes.setFixedHeight(76)
        add_row(form, "Notes for Claude", notes)
        self.show_view(look.Heading("No decks yet"),
                       *([look.ErrorLabel(error, wordWrap=True)] if error else []),
                       *([] if has_key() else [key_notice()]),
                       fields,
                       line(self.build_button, self.change_button),
                       look.plain_label("Building again makes a new request to Claude, which is billed to your API "
                                        "key.", "secondary"))

    def show_step(self, step="", counts=None):
        """Show how far the build is. step and counts are the engine's progress; at the start there is none."""
        if self.reached == REACHED[step]:
            return
        self.reached = REACHED[step]
        if counts:
            self.pool_text = "My pool: {}. Their pool: {}.".format(*map(matchups.cards, counts))
        bar = QProgressBar(maximum=0, maximumWidth=460, accessibleName="Building the decks")
        steps = QWidget()
        grid = QGridLayout(steps, horizontalSpacing=12, verticalSpacing=0)
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setColumnStretch(1, 1)
        for i, titles in enumerate(STEPS):
            state = (i <= self.reached) + (i < self.reached)
            text, name, color = MARKS[state]
            mark = look.plain_label(text, color)
            mark.setAccessibleName(name)
            grid.addWidget(mark, 3 * i, 0)
            grid.addWidget(look.plain_label(titles[state], ("secondary", "current", None)[state]), 3 * i, 1)
            detail = self.pool_text if i == 0 else "This can take a minute or two." if i == 2 and state == 1 else ""
            if detail:
                grid.addWidget(look.plain_label(detail, "secondary"), 3 * i + 1, 1)
            grid.setRowMinimumHeight(3 * i + 2, 14)
        self.show_view(look.Heading("Building the decks"), bar, steps)
        if self.reached < len(STEPS):
            look.announce(self.view, STEPS[self.reached][1])
