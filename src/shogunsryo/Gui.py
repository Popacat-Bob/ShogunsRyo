import json
import re
import sys
import time
import tomllib
from pathlib import Path

import tomli_w
from pynput.keyboard import Listener as KListener
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from shogunsryo.Controller import Controller, CONTROLLER_CFG
from shogunsryo.DocCore import DocCore, DEFAULTS, OFFSETS
from shogunsryo.ptypes.Generic import Coords, Bbox
from shogunsryo.utils.ProcessControls import PC

GREEN = QColor(0, 255, 0)
RED = QColor(255, 60, 60)


# --------------------------------------------------------------------------- #
# Config store
# --------------------------------------------------------------------------- #

_NUM_ARRAY = re.compile(r"\[\s*(-?[\d.]+(?:\s*,\s*-?[\d.]+)*)\s*\]")


def _dumps_json(obj) -> str:
    """indent=2, but numeric arrays stay on one line so coordinates remain readable."""
    s = json.dumps(obj, indent=2, ensure_ascii=False)
    return _NUM_ARRAY.sub(lambda m: "[" + re.sub(r"\s+", " ", m.group(1)) + "]", s) + "\n"


def _atomic_write(path: Path, text: str):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _get(root, path):
    for k in path:
        root = root[k]
    return root


def _set(root, path, value):
    for k in path[:-1]:
        root = root[k]
    root[path[-1]] = value


class ConfigStore:
    def __init__(self):
        with open(DEFAULTS, "rb") as f:
            self.toml = tomllib.load(f)
        self.offsets = json.loads(Path(OFFSETS).read_text(encoding="utf-8"))
        self.ctrl = json.loads(Path(CONTROLLER_CFG).read_text(encoding="utf-8"))

    def save(self):
        _atomic_write(OFFSETS, _dumps_json(self.offsets))
        _atomic_write(CONTROLLER_CFG, _dumps_json(self.ctrl))
        _atomic_write(DEFAULTS, tomli_w.dumps(self.toml))


# --------------------------------------------------------------------------- #
# Screen overlay: click for a point, drag for a box
# --------------------------------------------------------------------------- #

class Overlay(QWidget):
    """Shows a screenshot fitted to the screen. Emitted coordinates are absolute screen pixels."""
    picked = Signal(object)
    cancelled = Signal()

    def __init__(self, pix: QPixmap, origin: QPoint, mode: str, guides, hint: str):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

        pix.setDevicePixelRatio(1.0)  # work purely in physical pixels
        self.pix = pix
        self.origin = origin
        self.mode = mode
        self.guides = guides
        self.hint = hint
        self.start_w: QPointF | None = None
        self.cur: QPointF | None = None
        self._done = False

    def open_on(self, screen):
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.showFullScreen()
        self.activateWindow()
        self.setFocus()

    # -- coordinate mapping ------------------------------------------------- #
    def _fit(self):
        pw, ph = self.pix.width(), self.pix.height()
        s = min(self.width() / pw, self.height() / ph)
        return s, (self.width() - pw * s) / 2, (self.height() - ph * s) / 2

    def _to_w(self, x, y) -> QPointF:
        s, ox, oy = self._fit()
        return QPointF((x - self.origin.x()) * s + ox, (y - self.origin.y()) * s + oy)

    def _to_abs(self, p: QPointF) -> QPoint:
        s, ox, oy = self._fit()
        x = min(max((p.x() - ox) / s, 0), self.pix.width() - 1)
        y = min(max((p.y() - oy) / s, 0), self.pix.height() - 1)
        return QPoint(self.origin.x() + round(x), self.origin.y() + round(y))

    # -- painting ----------------------------------------------------------- #
    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0))
        s, ox, oy = self._fit()
        p.drawPixmap(
            QRectF(ox, oy, self.pix.width() * s, self.pix.height() * s),
            self.pix,
            QRectF(self.pix.rect()),
        )

        for rect, color in self.guides:
            p.setPen(QPen(color, 2, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(
                self._to_w(rect.x(), rect.y()),
                self._to_w(rect.x() + rect.width(), rect.y() + rect.height()),
            ))

        if self.cur is not None:
            p.setPen(QPen(RED, 1))
            if self.mode == "point":
                p.drawLine(0, int(self.cur.y()), self.width(), int(self.cur.y()))
                p.drawLine(int(self.cur.x()), 0, int(self.cur.x()), self.height())
            elif self.start_w is not None:
                p.setBrush(QColor(255, 0, 0, 50))
                p.drawRect(QRectF(self.start_w, self.cur).normalized())

            a = self._to_abs(self.cur)
            p.setPen(QColor(255, 255, 0))
            p.drawText(int(self.cur.x()) + 14, int(self.cur.y()) - 10, f"{a.x()}, {a.y()}")

        p.fillRect(0, 0, self.width(), 30, QColor(0, 0, 0, 180))
        p.setPen(QColor(255, 255, 255))
        p.drawText(10, 20, f"{self.hint}     (Esc / right-click to cancel)")

    # -- input -------------------------------------------------------------- #
    def mouseMoveEvent(self, e):
        self.cur = e.position()
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            return self._cancel()
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self.mode == "point":
            a = self._to_abs(e.position())
            self._emit((a.x(), a.y()))
        else:
            self.start_w = e.position()
            self.cur = e.position()
            self.update()

    def mouseReleaseEvent(self, e):
        if self.mode != "box" or self.start_w is None or e.button() != Qt.MouseButton.LeftButton:
            return
        a, b = self._to_abs(self.start_w), self._to_abs(e.position())
        self.start_w = None
        x1, x2 = sorted((a.x(), b.x()))
        y1, y2 = sorted((a.y(), b.y()))
        if x2 - x1 < 2 or y2 - y1 < 2:  # accidental click
            self.update()
            return
        self._emit((x1, y1, x2, y2))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self._cancel()

    def _emit(self, value):
        self._done = True
        self.picked.emit(value)
        self.close()

    def _cancel(self):
        self._done = True
        self.cancelled.emit()
        self.close()

    def closeEvent(self, e):
        if not self._done:
            self.cancelled.emit()
        super().closeEvent(e)


# --------------------------------------------------------------------------- #
# Generic "name | numbers... | pick button" table
# --------------------------------------------------------------------------- #

class PickTable(QTableWidget):
    pick = Signal(int)

    def __init__(self, val_headers, btn_text):
        headers = ["Name"] + list(val_headers) + [""]
        super().__init__(0, len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.btn_text = btn_text
        self._spins: list[list[QSpinBox]] = []

        self.verticalHeader().setVisible(False)
        self.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        hh = self.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in range(1, len(headers)):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)

    def reset(self):
        self.setRowCount(0)
        self._spins.clear()

    def add_row(self, label, vals):
        r = self.rowCount()
        self.insertRow(r)
        item = QTableWidgetItem(label)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.setItem(r, 0, item)

        spins = []
        for i, v in enumerate(vals):
            sp = QSpinBox()
            sp.setRange(0, 99999)
            sp.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            sp.setValue(int(v))
            self.setCellWidget(r, 1 + i, sp)
            spins.append(sp)
        self._spins.append(spins)

        btn = QPushButton(self.btn_text)
        btn.clicked.connect(lambda _=False, row=r: self.pick.emit(row))
        self.setCellWidget(r, 1 + len(vals), btn)

    def values(self, r) -> list[int]:
        return [sp.value() for sp in self._spins[r]]

    def set_values(self, r, vals):
        for sp, v in zip(self._spins[r], vals):
            sp.setValue(int(v))


# --------------------------------------------------------------------------- #
# Bot engine (runs in a worker thread so the GUI never blocks)
# --------------------------------------------------------------------------- #

class EngineWorker(QThread):
    status = Signal(str)
    running = Signal(bool)

    def __init__(self, build_te, build_umo):
        super().__init__()
        self.build_te = build_te
        self.build_umo = build_umo
        self.control: Controller | None = None
        self._te = None
        self._umo = None
        self._start_requested = False
        self._user_stopped = False
        self._quit = False

    def is_running(self) -> bool:
        return self.control is not None and self.control.enabled

    def toggle(self):
        if self.is_running():
            self._user_stopped = True
            self.control.enabled = False
            self.running.emit(False)
            self.status.emit("Stopped")
        elif not self._start_requested:
            self._start_requested = True
            self.status.emit("Starting…")

    def shutdown(self):
        if self.control:
            self.control.enabled = False
        self._quit = True
        self.wait(10000)

    def _start(self):
        try:
            if self._te is None:
                self.status.emit("Loading OCR…")
                self._te = self.build_te()
            if self._umo is None:
                self.status.emit("Loading decision models…")
                self._umo = self.build_umo()

            # Fresh DocCore/Controller each start so saved config edits are picked up.
            self.control = Controller(
                dc=DocCore(te=self._te),
                pc=PC(),
                umo=self._umo,
            )
            self._user_stopped = False
            self.control.enabled = True
            self.running.emit(True)
            self.status.emit("Running")
        except Exception as e:
            self.running.emit(False)
            self.status.emit(f"Startup failed: {e}")

    def run(self):
        while not self._quit:
            if self._start_requested:
                self._start_requested = False
                self._start()
                continue

            c = self.control
            if c is not None and c.enabled:
                try:
                    c.loop()
                except Exception as e:
                    c.enabled = False
                    self.status.emit(f"Crashed: {e}")
                if not c.enabled:
                    self.running.emit(False)
                    if not self._user_stopped:
                        self.status.emit("Disabled after an error (see console)")
            else:
                self.msleep(50)


# --------------------------------------------------------------------------- #
# Main window
# --------------------------------------------------------------------------- #

class MainWindow(QMainWindow):
    hotkey = Signal()

    def __init__(self, worker: EngineWorker):
        super().__init__()
        self.setWindowTitle("Shogunsryo")
        self.resize(760, 640)

        self.worker = worker
        self.store = ConfigStore()
        self._pc: PC | None = None
        self._pending = None
        self._overlay: Overlay | None = None

        # -- top bar -------------------------------------------------------- #
        self.start_btn = QPushButton("Start (P)")
        self.start_btn.setMinimumHeight(36)
        self.start_btn.clicked.connect(self.toggle_engine)
        self.status_lbl = QLabel("Idle")
        save_btn = QPushButton("Save")
        save_btn.clicked.connect(lambda: self.save())
        reload_btn = QPushButton("Reload from disk")
        reload_btn.clicked.connect(self.reload)

        top = QHBoxLayout()
        top.addWidget(self.start_btn)
        top.addWidget(self.status_lbl, 1)
        top.addWidget(save_btn)
        top.addWidget(reload_btn)

        # -- tables --------------------------------------------------------- #
        self.pt_tbl = PickTable(["X", "Y"], "Click")
        self.fr_tbl = PickTable(["x1", "y1", "x2", "y2"], "Drag")
        self.pt_tbl.pick.connect(self.pick_point)
        self.fr_tbl.pick.connect(self.pick_frame)

        # -- scroll tab ----------------------------------------------------- #
        scroll_w = QWidget()
        form = QFormLayout(scroll_w)
        self.clicks_edit = QLineEdit()
        self.delay_edit = QLineEdit()
        test_btn = QPushButton("Run scroll sequence on the game now")
        test_btn.clicked.connect(self.test_scroll)
        form.addRow("Scroll clicks, one per misc-details page (e.g. 4, -2, -2):", self.clicks_edit)
        form.addRow("Delay after each scroll (seconds):", self.delay_edit)
        form.addRow(test_btn)

        tabs = QTabWidget()
        tabs.addTab(self.pt_tbl, "Points (click)")
        tabs.addTab(self.fr_tbl, "Frames (drag)")
        tabs.addTab(scroll_w, "Scroll")

        # -- capture options ------------------------------------------------ #
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(100, 5000)
        self.delay_spin.setValue(600)
        self.delay_spin.setSuffix(" ms")
        opts = QHBoxLayout()
        opts.addWidget(QLabel("Hide-window delay:"))
        opts.addWidget(self.delay_spin)
        opts.addStretch(1)

        root = QVBoxLayout()
        root.addLayout(top)
        root.addWidget(tabs, 1)
        root.addLayout(opts)
        central = QWidget()
        central.setLayout(root)
        self.setCentralWidget(central)

        self.populate()

        # -- engine + hotkey ------------------------------------------------ #
        worker.status.connect(self.status_lbl.setText)
        worker.running.connect(self._on_running)
        self.hotkey.connect(self._on_hotkey)
        self.listener = KListener(on_press=self._on_key)
        self.listener.start()

    # ---------------------------------------------------------------- engine #
    def _on_key(self, key):  # pynput thread
        if getattr(key, "char", None) == "p":
            self.hotkey.emit()

    def _on_hotkey(self):
        # Ignore 'p' while this GUI has focus so typing never toggles the bot.
        if QApplication.activeWindow() is None:
            self.toggle_engine()

    def toggle_engine(self, *_):
        if not self.worker.is_running():
            if not self.save(quiet=True):  # edits take effect on start
                return
            self.start_btn.setEnabled(False)
            self.start_btn.setText("Starting…")
        self.worker.toggle()
        print(f"Toggled {'Off' if not self.worker.is_running() else 'On'}")

    def _on_running(self, running: bool):
        self.start_btn.setEnabled(True)
        self.start_btn.setText("Stop (P)" if running else "Start (P)")

    # ---------------------------------------------------------------- config #
    def populate(self):
        s = self.store
        for t in (self.pt_tbl, self.fr_tbl):
            t.reset()

        # Points (controller.json)
        self.pt_paths = []

        def add_pt(label, path):
            self.pt_tbl.add_row(label, _get(s.ctrl, path))
            self.pt_paths.append(path)

        for k in s.ctrl["points"]:
            add_pt(k, ("points", k))
        for i in range(len(s.ctrl["claim_buttons"])):
            for state in ("true", "false"):
                add_pt(f"claim {i + 1} = {state}", ("claim_buttons", i, state))
        for k in s.ctrl["verdict_buttons"]:
            add_pt(f"verdict {k}", ("verdict_buttons", k))

        # Frames (defaults.toml)
        self.fr_paths = []
        self.fr_row = {}
        for i, (k, v) in enumerate(s.toml["Frames"].items()):
            self.fr_tbl.add_row(k, v)
            self.fr_paths.append(("Frames", k))
            self.fr_row[k] = i

        # Scroll
        self.clicks_edit.setText(", ".join(str(c) for c in s.offsets["scroll"]["md_clicks"]))
        self.delay_edit.setText(str(s.offsets["scroll"]["delay"]))

    def collect(self):
        s = self.store
        for r, p in enumerate(self.pt_paths):
            _set(s.ctrl, p, self.pt_tbl.values(r))
        for r, p in enumerate(self.fr_paths):
            _set(s.toml, p, self.fr_tbl.values(r))
        s.offsets["scroll"]["md_clicks"] = self._parse_clicks()
        s.offsets["scroll"]["delay"] = self._parse_delay()

    def save(self, quiet=False) -> bool:
        try:
            self.collect()
            self.store.save()
        except Exception as e:
            QMessageBox.critical(self, "Save failed", str(e))
            return False
        if not quiet:
            self.status_lbl.setText("Saved. Changes apply on the next Start.")
        return True

    def reload(self, *_):
        self.store = ConfigStore()
        self.populate()
        self.status_lbl.setText("Reloaded from disk")

    def _parse_clicks(self) -> list[int]:
        parts = [p for p in re.split(r"[,\s]+", self.clicks_edit.text().strip()) if p]
        if not parts:
            raise ValueError("Scroll clicks must contain at least one integer.")
        try:
            return [int(p) for p in parts]
        except ValueError:
            raise ValueError("Scroll clicks must be integers separated by commas.")

    def _parse_delay(self) -> float:
        try:
            return float(self.delay_edit.text().strip())
        except ValueError:
            raise ValueError("Scroll delay must be a number.")

    # --------------------------------------------------------------- scrolling #
    def _get_pc(self) -> PC:
        if self._pc is None:
            self._pc = PC()
        return self._pc

    def _frame_bbox(self, key: str) -> Bbox:
        x1, y1, x2, y2 = self.fr_tbl.values(self.fr_row[key])
        return Bbox(Coords(x1, y1), Coords(x2, y2))

    def test_scroll(self, *_):
        try:
            clicks, delay = self._parse_clicks(), self._parse_delay()
            mid = self._frame_bbox("misc_details").mid
            pc = self._get_pc()
            pc.focus()
            time.sleep(0.3)
            for c in clicks:
                pc.scroll(clicks=c, c=mid)
                time.sleep(delay)
        except Exception as e:
            QMessageBox.warning(self, "Scroll test failed", str(e))

    # ---------------------------------------------------------------- picking #
    def pick_point(self, row):
        x, y = self.pt_tbl.values(row)
        self.capture(
            "point",
            lambda v: self.pt_tbl.set_values(row, v),
            guides=[(QRect(x - 8, y - 8, 16, 16), GREEN)],
            hint=f"Click: {self.pt_tbl.item(row, 0).text()}",
        )

    def pick_frame(self, row):
        x1, y1, x2, y2 = self.fr_tbl.values(row)
        self.capture(
            "box",
            lambda v: self.fr_tbl.set_values(row, v),
            guides=[(QRect(x1, y1, x2 - x1, y2 - y1), GREEN)],
            hint=f"Drag the frame: {self.fr_tbl.item(row, 0).text()}",
        )

    def capture(self, mode, on_done, guides=(), hint=""):
        self._pending = (mode, on_done, list(guides), hint)
        self.hide()
        QTimer.singleShot(self.delay_spin.value(), self._do_capture)

    def _do_capture(self):
        mode, on_done, guides, hint = self._pending
        try:
            screen = QGuiApplication.primaryScreen()
            pix = screen.grabWindow(0)
        except Exception as e:
            self._restore()
            QMessageBox.warning(self, "Capture failed", str(e))
            return

        self._overlay = Overlay(pix, QPoint(0, 0), mode, guides, hint)
        self._overlay.picked.connect(lambda v: (self._restore(), on_done(v)))
        self._overlay.cancelled.connect(self._restore)
        self._overlay.open_on(screen)

    def _restore(self):
        self.show()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------------ close #
    def closeEvent(self, e):
        self.listener.stop()
        self.worker.shutdown()
        super().closeEvent(e)


def run(build_te, build_umo):
    app = QApplication(sys.argv)
    worker = EngineWorker(build_te, build_umo)
    win = MainWindow(worker)
    worker.start()
    win.show()
    sys.exit(app.exec())
