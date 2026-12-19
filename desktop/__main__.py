"""Start the desktop app: uv run python -m desktop"""
import sys

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from desktop import look
from desktop.window import MainWindow

if __name__ == "__main__":
    app = QApplication(sys.argv)
    look.apply(app)
    window = MainWindow(lambda: QSettings("mtg_sim", "mtg_sim"))
    window.show()
    sys.exit(app.exec())
