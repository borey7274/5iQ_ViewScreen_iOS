"""'5iQ ViewScreen iOS' - web based multi-iPhone viewer (Qt WebEngine + local MJPEG server)."""
from __future__ import annotations

import importlib
import threading
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QDialog, QFileDialog, QVBoxLayout

import ios_backend

_HTML = Path(__file__).with_name("index.html")


class WebScreenDialog(QDialog):
    _pick_ipas_sig = Signal(object)
    _pick_files_sig = Signal(object)
    _open_url_sig = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setWindowTitle("5iQ ViewScreen iOS v1.0")
        self.resize(1500, 900)
        importlib.reload(ios_backend)
        self.hub = ios_backend.IosStreamHub()
        self._pick_ipas_sig.connect(self._on_pick_ipas_ui, Qt.ConnectionType.QueuedConnection)
        self._pick_files_sig.connect(self._on_pick_files_ui, Qt.ConnectionType.QueuedConnection)
        self._open_url_sig.connect(lambda u: QDesktopServices.openUrl(QUrl(u)), Qt.ConnectionType.QueuedConnection)
        self.hub.pick_apks_cb = self._pick_ipas_blocking
        self.hub.pick_files_cb = self._pick_files_blocking
        self.hub.open_url_cb = lambda u: self._open_url_sig.emit(u)
        self._srv = ios_backend.make_server(self.hub, _HTML)
        threading.Thread(target=self._srv.serve_forever, daemon=True, name="WebScreenIOSHTTP").start()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.view = QWebEngineView(self)
        lay.addWidget(self.view)
        self.view.settings().setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
        self.view.page().fullScreenRequested.connect(self._on_fullscreen)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.view.setZoomFactor(1.0)
        self._zoom_guard = QTimer(self)
        self._zoom_guard.timeout.connect(self._reset_zoom)
        self._zoom_guard.start(300)
        self.view.load(QUrl(f"http://127.0.0.1:{self._srv.server_address[1]}/?theme=black_gold"))

    def _pick_ipas_blocking(self) -> list[str]:
        ev = threading.Event()
        box: dict = {"paths": []}
        self._pick_ipas_sig.emit((ev, box))
        ev.wait(120)
        return box["paths"]

    def _on_pick_ipas_ui(self, payload) -> None:
        ev, box = payload
        try:
            paths, _ = QFileDialog.getOpenFileNames(self, "Select IPA(s) to Install", "", "iOS Apps (*.ipa)")
            box["paths"] = list(paths or [])
        except Exception:
            box["paths"] = []
        finally:
            ev.set()

    def _pick_files_blocking(self) -> list[str]:
        ev = threading.Event()
        box: dict = {"paths": []}
        self._pick_files_sig.emit((ev, box))
        ev.wait(120)
        return box["paths"]

    def _on_pick_files_ui(self, payload) -> None:
        ev, box = payload
        try:
            paths, _ = QFileDialog.getOpenFileNames(self, "Select File(s) to Push", "", "All Files (*.*)")
            box["paths"] = list(paths or [])
        except Exception:
            box["paths"] = []
        finally:
            ev.set()

    def _reset_zoom(self) -> None:
        if abs(self.view.zoomFactor() - 1.0) > 0.001:
            self.view.setZoomFactor(1.0)

    def _on_fullscreen(self, req) -> None:
        req.accept()
        if req.toggleOn():
            self.showFullScreen()
        else:
            self.showNormal()

    def closeEvent(self, event) -> None:
        self._zoom_guard.stop()
        try:
            self.hub.stop_all()
            self._srv.shutdown()
            self._srv.server_close()
        except Exception:
            pass
        super().closeEvent(event)
