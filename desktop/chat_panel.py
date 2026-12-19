"""The chat with Claude on a matchup's page, and the requests it makes."""
import math

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument, QTextFormat
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
                               QTextEdit, QVBoxLayout, QWidget)

import sealed_sim
from desktop import chats, look
from desktop.matchup_page import Task, has_key, heading, key_notice
from sealed_sim import SimError

HINT = "Ask why a card is in or out, how a deck wins, how to play it, or what to bring in after game 1."
MARKDOWN = QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML


class Chat(QObject):
    """A matchup's chat while the app runs. It belongs to the window: a request goes on when its page closes, and the
    page that opens next knows about it, so nothing is asked and paid for twice."""
    changed = Signal()

    def __init__(self, path, messages, new_settings):
        super().__init__()
        self.path, self.messages, self.new_settings = path, messages, new_settings
        self.saved = True  # whether chat.json has all the messages
        self.request = None  # the Task that waits for Claude's reply; only one at a time
        self.error = ""  # why the last question has no reply, or why the last reply isn't saved

    def ask(self, question=""):
        """Send a new question, or without one the last question again."""
        if self.request:
            return
        if question:
            self.messages.append({"role": "user", "text": question})
            self.saved = False
        self.error = ""
        self.request = Task()
        self.request.step.connect(self.question_saved)
        self.request.finished.connect(self.finish)
        model = self.new_settings().value("model", sealed_sim.DEFAULT_MODEL, str)
        self.request.start(chats.ask, self.path, list(self.messages), model, self.request.step.emit)
        self.changed.emit()

    def question_saved(self):
        self.saved = True

    def finish(self):
        request, self.request = self.request, None
        self.error = request.error
        if not request.error:
            reply, self.error = request.result
            self.messages.append({"role": "assistant", "text": reply})
            self.saved = not self.error
        self.changed.emit()


class Chats:
    """The chats that were opened since the app started."""

    def __init__(self, new_settings):
        self.new_settings = new_settings
        self.chats = {}  # {matchup folder: its Chat}

    def panel(self, path, building):
        """The chat panel for a matchup's page."""
        if building or not (path / "plan.json").exists():
            return ChatPanel(None, look.plain_label("You can chat once the decks are built.", "secondary"))
        try:
            return ChatPanel(self.open(path))
        except SimError as error:
            return ChatPanel(None, problem("The chat is off", str(error)))

    def open(self, path):
        """The matchup's chat as chat.json has it, or the one the app has if that isn't saved yet."""
        key = path.resolve()
        chat = self.chats.get(key)
        if chat and chat.request:
            return chat
        messages = chats.read_chat(path)
        if not chat or messages != (chat.messages if chat.saved else chat.messages[:len(messages)]):
            chat = self.chats[key] = Chat(path, messages, self.new_settings)
        return chat


def set_markdown(document, text):
    """Show Markdown, with HTML as plain characters. Images become their descriptions and links plain text, before
    anything lays the document out: that would load the images, and a link's title is shown as a tooltip, which can
    have images too. One from \\\\host\\share would even send the user's Windows credentials there."""
    document.setMarkdown("\n" + text, MARKDOWN)  # without the new line, Qt leaves out what's between two --- at the top
    while not (image := document.find("\N{OBJECT REPLACEMENT CHARACTER}")).isNull():
        image.insertText(image.charFormat().property(QTextFormat.Property.ImageAltText) or "", QTextCharFormat())
    plain, wrapped = QTextCharFormat(), QTextBlockFormat()
    plain.setAnchor(False)
    plain.setAnchorHref("")
    plain.setToolTip("")
    wrapped.setNonBreakableLines(False)  # or code would be cut off at the panel's edge
    everything = QTextCursor(document)
    everything.select(QTextCursor.SelectionType.Document)
    everything.mergeCharFormat(plain)
    everything.mergeBlockFormat(wrapped)


class Message(QTextEdit):
    """Text to read, select and copy, as high as it needs to be."""

    def __init__(self, text, name, markdown=False):
        super().__init__(readOnly=True, accessibleName=name,
                         horizontalScrollBarPolicy=Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
                         verticalScrollBarPolicy=Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                     | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # or Tab would stop at every message before the question field
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.ensurePolished()  # the stylesheet's font
        document = QTextDocument(self)
        document.setDefaultFont(self.font())
        document.setDocumentMargin(0)
        document.setIndentWidth(24)  # of a list, half of Qt's: the panel is narrow
        if markdown:
            set_markdown(document, text)
        else:
            document.setPlainText(text)
        self.setDocument(document)
        self.ruler = document.clone(self)  # to measure other widths without a change to what is shown
        self.heights = {}  # {width: height}. Qt asks for the same ones many times, and a long chat would open slowly

    def heightForWidth(self, width):
        if width not in self.heights:
            self.ruler.setTextWidth(width)
            self.heights[width] = math.ceil(self.ruler.size().height())
        return self.heights[width]

    def sizeHint(self):
        return QSize(0, 0)  # its height comes from its width

    minimumSizeHint = sizeHint

    def wheelEvent(self, event):
        event.ignore()  # the history scrolls


def question_row(text):
    """My question in a bubble at the right, as wide as its text but with some space at its left."""
    message = Message(text, "My question")
    bubble = QFrame()
    bubble.setProperty("look", "question")
    layout = QVBoxLayout(bubble)
    layout.setContentsMargins(12, 8, 12, 8)
    layout.addWidget(message)
    bubble.setMaximumWidth(math.ceil(message.document().idealWidth()) + 26)  # its sides and lines
    row = QWidget()
    layout = QHBoxLayout(row, spacing=0)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addStretch(12)
    layout.addWidget(bubble, 88)
    return row


def reply_row(text):
    row = QWidget()
    layout = QVBoxLayout(row, spacing=6)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(look.plain_label("Claude", "claude"))
    layout.addWidget(Message(text, "Claude's reply", markdown=True))
    return row


def problem(title, text, button=None):
    """What went wrong, in a red box. Its text can be long and without spaces, like an API error."""
    box = QFrame()
    box.setProperty("look", "problem")
    layout = QVBoxLayout(box, spacing=0)
    layout.setContentsMargins(0, 0, 0, 12)
    layout.addWidget(look.ErrorLabel(title))
    below = QVBoxLayout(spacing=10)
    below.setContentsMargins(42, 0, 14, 0)
    if text:
        below.addWidget(Message(text, title))
    if button:
        below.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
    layout.addLayout(below)
    return box


class Question(QPlainTextEdit):
    """The field for a question. Enter sends it, and Shift+Enter starts a new line."""
    sent = Signal()

    def keyPressEvent(self, event):
        shift = event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not shift:
            self.sent.emit()
        else:
            super().keyPressEvent(event)


class ChatPanel(QFrame):
    """The messages of a chat, what Claude is doing, and the field for the next question. Without a chat it's off, and
    reason is a widget that says why."""

    def __init__(self, chat, reason=None):
        super().__init__(accessibleName="Chat about the decks")
        self.setProperty("look", "panel")
        self.setMinimumWidth(340)
        self.chat = chat
        self.shown = 0  # how many of the chat's messages
        self.status = self.newest = None  # what is below the messages, and what was added last
        layout = QVBoxLayout(self, spacing=0)
        layout.setContentsMargins(0, 0, 0, 0)

        top = QFrame()
        top.setProperty("look", "underlined")
        row = QVBoxLayout(top)
        row.setContentsMargins(16, 11, 16, 11)
        row.addWidget(heading("Chat about the decks", "chat"))
        layout.addWidget(top)

        messages = QWidget()
        self.rows = QVBoxLayout(messages, spacing=16)
        self.rows.setContentsMargins(14, 12, 14, 14)
        self.rows.addStretch()
        self.history = QScrollArea(accessibleName="Messages", widgetResizable=True,
                                   horizontalScrollBarPolicy=Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.history.setProperty("look", "history")
        self.history.setWidget(messages)
        layout.addWidget(self.history, 1)

        bottom = QFrame()
        bottom.setProperty("look", "overlined")
        form = QVBoxLayout(bottom, spacing=12)
        form.setContentsMargins(16, 12, 16, 16)
        if chat and not has_key():
            notice = key_notice("Chatting")
            notice.setWordWrap(True)
            form.addWidget(notice)
        self.question = Question(tabChangesFocus=True)
        self.question.setFixedHeight(60)  # two lines
        self.question.setEnabled(bool(chat and has_key()))
        self.send_button = QPushButton("Send")
        self.send_button.setProperty("look", "main")
        label = look.plain_label("Your question", "small")
        label.setBuddy(self.question)
        field = QVBoxLayout(spacing=4)
        field.addWidget(label)
        row = QHBoxLayout(spacing=8)
        row.addWidget(self.question)
        row.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignBottom)
        field.addLayout(row)
        form.addLayout(field)
        layout.addWidget(bottom)

        self.question.textChanged.connect(self.allow_sending)
        self.question.sent.connect(self.send_button.click)  # which does nothing while it's off
        self.send_button.clicked.connect(lambda: self.ask(chats.clean_question(self.question.toPlainText())))
        bar = self.history.verticalScrollBar()
        self.follow = True  # whether the newest message stays in view, until the user scrolls
        bar.actionTriggered.connect(self.stop_following)
        bar.rangeChanged.connect(self.scroll)
        if chat:
            chat.changed.connect(self.show_news)
            self.refresh()
        else:
            self.newest = self.add(reason)
            self.allow_sending()

    def sizeHint(self):
        return QSize(340, super().sizeHint().height())

    def hasHeightForWidth(self):
        return False  # its history takes any height, so below the decks it gets its share and not all of it

    def allow_sending(self):
        self.send_button.setEnabled(self.question.isEnabled() and not self.chat.request
                                    and bool(self.question.toPlainText().strip()))

    def ask(self, question=""):
        """Send the question in the field, or without one the last question again."""
        self.question.setFocus()  # the button that was pressed goes off or away
        if question:
            self.question.clear()
        self.chat.ask(question)

    # The history

    def add(self, row):
        self.rows.insertWidget(self.rows.count() - 1, row)  # above the stretch
        return row

    def refresh(self):
        """Show the messages that are new, and what came of the last question."""
        bar = self.history.verticalScrollBar()
        self.follow = bool(self.chat.request or self.follow or bar.value() == bar.maximum())
        if self.status:
            self.status.hide()
            self.status.deleteLater()  # not now: its button may have been the click that brought us here
        for message in self.chat.messages[self.shown:]:
            self.newest = self.add((question_row if message["role"] == "user" else reply_row)(message["text"]))
        self.shown = len(self.chat.messages)
        self.status = self.status_row()
        if self.status:
            self.add(self.status)
            for button in self.status.findChildren(QPushButton):
                QWidget.setTabOrder(self.history, button)
            if not self.shown or self.chat.messages[-1]["role"] == "user":
                self.newest = self.status
        if self.follow:
            bar.setValue(bar.maximum())  # scroll() does the rest, unless the new rows happen to be as high as the old
        self.allow_sending()

    def status_row(self):
        """What is below the messages: what to ask, that Claude is replying, or what went wrong. Or None."""
        chat = self.chat
        if chat.request:
            row = QWidget()
            layout = QVBoxLayout(row, spacing=8)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(look.plain_label("Claude is replying", "secondary"))
            layout.addWidget(QProgressBar(maximum=0, accessibleName="Claude is replying"))
            return row
        if not chat.messages:
            return look.plain_label(HINT, "secondary")
        if chat.messages[-1]["role"] == "user":
            button = QPushButton("Try again", enabled=has_key())
            button.clicked.connect(lambda: self.ask())
            return problem(*self.trouble(), button)
        return problem(*self.trouble()) if chat.error else None

    def trouble(self):
        """What went wrong, as a title and a text."""
        if self.chat.messages[-1]["role"] == "user":
            return "No reply", self.chat.error
        return "This reply isn't saved", (f"{self.chat.error}\nThe app tries to save it again with your next question. "
                                          "Copy the reply if you want to keep it.")

    def show_news(self):
        """Show what changed in the chat, and have a screen reader say it."""
        self.refresh()
        if self.chat.request:
            look.announce(self.history, "Claude is replying")
            return
        said = self.trouble() if self.status else ()
        if self.chat.messages[-1]["role"] == "assistant":
            said = (f"Claude replied: {self.newest.findChild(Message).toPlainText()}", *said)
        look.announce(self.history, "\n".join(said))

    def stop_following(self):
        self.follow = False

    def scroll(self):
        """Keep the newest message in view, from its start if it's longer than the view."""
        if self.follow:
            bar = self.history.verticalScrollBar()
            bar.setValue(min(bar.maximum(), self.newest.y() - self.rows.contentsMargins().top()))
