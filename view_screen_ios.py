# -*- coding: utf-8 -*-
"""Standalone launcher for 5iQ ViewScreen iOS (Apple / iPhone)."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from web_screen_dialog import WebScreenDialog


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("5iQ ViewScreen iOS")
    app.setApplicationVersion("1.0")
    ico = HERE / "app_icon.ico"
    if ico.is_file():
        app.setWindowIcon(QIcon(str(ico)))

    dlg = WebScreenDialog(parent=None)
    if ico.is_file():
        dlg.setWindowIcon(QIcon(str(ico)))
    dlg.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
