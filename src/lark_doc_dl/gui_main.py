"""GUI entry point for Lark Doc Downloader."""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure package is importable from src layout
_SRC_DIR = Path(__file__).resolve().parent.parent
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))


def main() -> None:
    from PySide6.QtWidgets import QApplication
    from lark_doc_dl.gui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("Lark Doc Downloader")
    app.setApplicationDisplayName("飞书文档下载器")

    window = MainWindow()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
