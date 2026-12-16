import os
import queue
import sys
import threading
import time
import traceback
import types
from dataclasses import dataclass
from datetime import datetime

from shogunsryo.gui.guard import AbortRun, ClickGuard
from shogunsryo.gui.stats import RunStats, classify_result
from shogunsryo.gui.watchdog import Watchdog


@dataclass
class RunOptions:
    dry_run: bool = False            # show where clicks would go, don't click
    confirm: bool = False            # ask before each answer is clicked
    watchdog_seconds: float = 30.0   # 0 = off


class _QueueWriter:
    """Stands in for sys.stdout while the engine runs: every printed line goes to the log pane."""

    def __init__(self, emit):
        self._emit = emit
        self._buf = ""

    def write(self, s):
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._emit(line.rstrip("\r"))
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False


class RunWorker(threading.Thread):
    def __init__(self, log_queue: queue.Queue, stop_event: threading.Event, ui_queue: queue.Queue | None = None,
                 options: RunOptions | None = None, session=None):
        super().__init__(daemon=True)
        self.log_queue = log_queue
        self.stop_event = stop_event
        self.ui_queue = ui_queue or queue.Queue()
        self.options = options or RunOptions()
        self.session = session
        self.controller = None
        self.engine = None
        self.stats = RunStats(dry_run=self.options.dry_run)
        self.last_trace = ""
        self.stop_reason = ""
        self.zip_path = None
        self.finished = threading.Event()
        self._skip_flag = False
        self._real_out = None
        self.watchdog = Watchdog(self.options.watchdog_seconds, self._on_stuck)

    # ---- output ------------------------------------------------------------------------
    @property
    def dry_run(self) -> bool:
        return self.options.dry_run

    def _emit(self, line: str):
        self.log_queue.put(line)
        if self.session:
            self.session.log(line)
        if line.startswith("ERROR"):
            self.stats.record_error(line)

    def log(self, message: str):
        self._emit(message)

    def _set_phase(self, text: str):
        self.ui_queue.put(("phase", text))

    def _highlight(self, rects, label="", seconds=0.9):
        self.ui_queue.put(("overlay", list(rects), seconds, label))

    def _alert(self, title: str, text: str):
        self.ui_queue.put(("alert", title, text))

    # ---- watchdog ----------------------------------------------------------------------
    def _on_stuck(self, phase: str, elapsed: float):
        self.stop_reason = f"watchdog: '{phase}' took longer than {self.options.watchdog_seconds:g}s"
        self.log(f"ALERT: '{phase}' has taken {elapsed:.0f}s (limit {self.options.watchdog_seconds:g}s). Aborting the run to avoid hanging.")
        self._alert("Stuck", f"'{phase}' has taken {elapsed:.0f} seconds, longer than the {self.options.watchdog_seconds:g}s limit.\n"
                             "The run is being stopped safely. If it stays stuck, restart the program.")
        self.stop_event.set()

    # ---- building the engine -----------------------------------------------------------
    def _load_engine(self):
        """Imported here so the window opens instantly, and an import problem is logged instead of crashing the GUI."""
        from shogunsryo.main import build_ocr, build_models, rotation_size, REFER_INTENTS
        from shogunsryo.Controller import Controller
        from shogunsryo.DocCore import DocCore
        from shogunsryo.utils.ProcessControls import PC
        from shogunsryo.utils.TextExtractor import TextExtractor
        from shogunsryo.utils.FastReader import FastReader
        from shogunsryo.utils import Boost
        from shogunsryo.DecisionModel import UnifiedDecisionModel

        if os.environ.get("BOOST", "1") == "1":
            self.log("INFO: Boost: " + Boost.apply())
        ocr = build_ocr()
        te = TextExtractor(ocr)
        dc = DocCore(te=te)
        if os.environ.get("OCR_FAST", "0") == "1":
            dc.fast = FastReader.create(te, ocr, getattr(ocr, "device_str", "cpu"))
        models = build_models()
        umo = UnifiedDecisionModel(models=models, rotate=rotation_size(len(models)))
        self.log(f"INFO: the first {umo.rotate} of {len(models)} models take turns")
        pc = PC()
        controller = Controller(dc=dc, pc=pc, umo=umo, refer_intents=REFER_INTENTS)
        return types.SimpleNamespace(controller=controller, dc=dc, umo=umo, pc=pc, te=te)

    def _screen_fn(self):
        from shogunsryo.utils import Scale
        return Scale.SCREEN_W, Scale.SCREEN_H

    def _scale_fn(self):
        from shogunsryo.utils import Scale
        return Scale.SX, Scale.SY

    def _make_guard(self, inner):
        return ClickGuard(inner, screen_fn=self._screen_fn, scale_fn=self._scale_fn, stop_event=self.stop_event,
                          dry_run_fn=lambda: self.dry_run, highlight_fn=self._highlight, log=self.log)

    # ---- instrumenting the engine -------------------------------------------------------
    def _phased(self, label, fn):
        def wrapper(*a, **k):
            self._set_phase(label)
            try:
                with self.watchdog.phase(label):
                    result = fn(*a, **k)
            finally:
                self._set_phase("Waiting")
            if self.stop_event.is_set():      # Stop (or the watchdog) was pressed while this was running
                raise AbortRun()
            return result
        return wrapper

    def _confirm(self, text: str, rects) -> str:
        """Asks you (in the window) and waits. Returns 'yes', 'no' or 'stop'."""
        holder = {"event": threading.Event(), "answer": None}
        self.ui_queue.put(("confirm", text, list(rects), holder))
        while not holder["event"].wait(0.2):
            if self.stop_event.is_set():
                return "stop"
        return holder["answer"] or "stop"

    def _instrument(self, engine):
        ctrl, dc, umo = engine.controller, engine.dc, engine.umo
        guard = self._make_guard(engine.pc)
        ctrl.pc = guard
        dc.PC = self._make_guard(dc.PC)

        dc.getDocJson = self._phased("Reading the screen", dc.getDocJson)
        dc.read_status = self._phased("Reading the result", dc.read_status)
        umo.request = self._phased("AI thinking", umo.request)

        orig_answer = ctrl.answer

        def answer(c1, c2, c3, verdict):
            if self.options.confirm and not self.dry_run:
                pts = [(ctrl.true_x if v else ctrl.false_x, y) for y, v in zip(ctrl.claim_y, (c1, c2, c3))]
                pts.append(ctrl.verdict_pt[verdict])
                rects = [guard.rect_around(*guard.to_screen(p)) for p in pts]
                text = f"Claims: {[c1, c2, c3]}\nVerdict: {verdict.name}\n\nClick these answers now?"
                self.log("CONFIRM: waiting for you to confirm the answer...")
                decision = self._confirm(text, rects)
                if decision == "stop":
                    raise AbortRun()
                if decision == "no":
                    self.log("CONFIRM: skipped by you, nothing was clicked")
                    self._skip_flag = True
                    return None
            self._set_phase("Clicking")
            try:
                return orig_answer(c1, c2, c3, verdict)
            finally:
                self._set_phase("Waiting")

        ctrl.answer = answer

        orig_log_round = ctrl.log_round

        def log_round(doc, claims, refer, verdict, status, timings, missing, model="", usage=None):
            result = orig_log_round(doc, claims, refer, verdict, status, timings, missing, model, usage)
            left = status[0] if status else ""
            if self.dry_run or self._skip_flag:
                outcome = "skipped"
            else:
                outcome = {"success": "success", "failed": "failed"}.get(classify_result(left), "unknown")
            self._skip_flag = False
            self.stats.record_letter(outcome, model, usage)
            if self.session:
                self.session.save_letter(ctrl.log_dir)
                self.session.write_summary(self.stats.to_dict())
            self.ui_queue.put(("stats", self.stats.summary_line()))
            return result

        ctrl.log_round = log_round

    # ---- the run -----------------------------------------------------------------------
    def run(self):
        self._real_out = (sys.stdout, sys.stderr)
        writer = _QueueWriter(self._emit)
        sys.stdout = sys.stderr = writer
        status = "finished"
        try:
            self.log("--- Starting ShogunsRyo Engine ---" + ("  [DRY RUN: no clicks]" if self.dry_run else ""))
            try:
                self.log("Loading OCR and Models (this may take a minute)...")
                self.engine = self._load_engine()
                self.controller = self.engine.controller
                self._instrument(self.engine)
                self.controller.enabled = True
                self.log("Engine loaded successfully. Starting loop.")
            except Exception as e:
                self.last_trace = traceback.format_exc()
                self.log(f"CRITICAL ERROR while loading: {e}")
                self.stop_reason = f"could not load: {e}"
                status = "failed"
                return

            self.watchdog.start()
            self._set_phase("Waiting")
            while not self.stop_event.is_set():
                try:
                    self.controller.loop()
                except AbortRun:
                    self.stop_event.set()      # also when it was the Stop choice of the confirm dialog
                    break
                except Exception as e:
                    self.last_trace = traceback.format_exc()
                    self.log(f"ERROR in loop: {e}")
                    time.sleep(1)
                if not self.controller.enabled and not self.stop_event.is_set():
                    self.stop_reason = self.stop_reason or "the engine disabled itself after an error (see the log)"
                    self.log(f"ALERT: {self.stop_reason}")
                    status = "failed"
                    break
            if self.stop_event.is_set() and not self.stop_reason:
                self.stop_reason = "stopped by you"
        finally:
            self.watchdog.stop()
            if self.controller:
                self.controller.enabled = False
            self.log("--- Engine Stopped ---")
            self.stats.ended = datetime.now().isoformat(timespec="seconds")
            self.stats.stop_reason = self.stop_reason
            if self.session:
                try:
                    self.zip_path = self.session.close(self.stats.to_dict(), "stopped" if status == "finished" else status)
                except Exception as e:  # never let bookkeeping hide the real result
                    self.log(f"WARN: could not close the session folder: {e}")
            sys.stdout, sys.stderr = self._real_out
            self._set_phase("Idle")
            self.finished.set()
            self.ui_queue.put(("done", self.stats, self.zip_path))

    def stop(self):
        self.stop_event.set()
        if self.controller:
            self.controller.enabled = False
