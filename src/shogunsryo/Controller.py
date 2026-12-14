from pynput.keyboard import KeyCode
from enum import Enum
from pathlib import Path
from datetime import datetime
from contextlib import contextmanager
from collections import defaultdict
import re
import time
import tomllib
import json

from shogunsryo.DocCore import DocCore
from shogunsryo.utils.ProcessControls import PC
from shogunsryo.ptypes.Generic import Coords, Bbox
from shogunsryo.DecisionModel import UnifiedDecisionModel, AllModelsFailedError

DEFAULTS = Path(__file__).parent / "config" / "defaults.toml"
CONTROLLER_CFG = Path(__file__).parent / "config" / "controller.json"
MAX_WAIT = 120  # seconds; if models need longer than this, disable the bot


class Verdict(Enum):
    ACCEPT = 0
    REJECT = 1
    REFER = 2


class Controller:
    def __init__(
        self,
        dc: DocCore,
        pc: PC,
        umo: UnifiedDecisionModel,
        path=DEFAULTS,
        cfg_path=CONTROLLER_CFG,
    ):
        self.dc = dc
        self.pc = pc
        self.umo = umo
        self.enabled = False

        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)

        self.step_delay: float = cfg["timing"]["step_delay"]
        self.cycle_delay: float = cfg["timing"]["cycle_delay"]
        self.interact_key = KeyCode.from_char(cfg["keys"]["interact"])

        self.start_pt = Coords(*cfg["points"]["start_button"])
        self.disable_pt = Coords(*cfg["points"]["disable_button"])

        self.claim_pts = [
            {
                True: Coords(*b["true"]),
                False: Coords(*b["false"]),
            }
            for b in cfg["claim_buttons"]
        ]
        self.verdict_pts = {
            Verdict[name]: Coords(*pt)
            for name, pt in cfg["verdict_buttons"].items()
        }

        self.success_strings: set[str] = set(cfg["success_strings"])

        self.log_dir = Path(__file__).parent / "log"
        self.log_dir.mkdir(parents=True, exist_ok=True)

        self.log_file = self.log_dir / cfg["log"]["file"]
        if self.log_file.exists():
            self.log_file.unlink()

        # --- timing ---
        self.timing_file = self.log_dir / "timing.jsonl"
        self._cycle_times: dict[str, float] = {}
        self._totals: dict[str, float] = defaultdict(float)
        self._counts: dict[str, int] = defaultdict(int)

        with open(path, "rb") as f:
            data = tomllib.load(f)

        self.resf = Bbox(
            *[
                Coords(*data["Frames"]["result"][i:i + 2])
                for i in range(0, 4, 2)
            ]
        )

    @staticmethod
    def _norm(s: str) -> str:
        """Lowercase and keep letters only, so spacing/punctuation OCR glitches don't matter."""
        return re.sub(r"[^a-z]", "", s.lower())

    def _sleep(self):
        time.sleep(self.step_delay)

    def _disable(self):
        self.pc.move_to(self.disable_pt)
        self._sleep()
        self.pc.click()
        self.enabled = False

    def _wait_interruptibly(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while self.enabled and time.monotonic() < end:
            time.sleep(0.5)

    # ---------- timing helpers ----------

    @contextmanager
    def _timed(self, stage: str):
        t = time.perf_counter()
        try:
            yield
        finally:
            dt = time.perf_counter() - t
            self._cycle_times[stage] = self._cycle_times.get(stage, 0.0) + dt
            self._totals[stage] += dt
            self._counts[stage] += 1

    def _report_cycle(self, outcome: str):
        total = sum(self._cycle_times.values())
        parts = " | ".join(f"{k} {v:.2f}s" for k, v in self._cycle_times.items())
        print(f"TIMING [{outcome}] {parts} | total {total:.2f}s")

        avgs = " | ".join(
            f"{k} {self._totals[k] / self._counts[k]:.2f}s"
            for k in self._totals
        )
        print(f"AVG    {avgs}")

        with open(self.timing_file, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "timestamp": datetime.now().isoformat(),
                "outcome": outcome,
                "stages": self._cycle_times,
                "total": total,
            }) + "\n")

        self._cycle_times = {}

    # ---------- core ----------

    def log(self, docFrame, claims, verdict, ltype):
        entry = {
            "timestamp": datetime.now().isoformat(),
            "log_type": str(ltype),
            "claims": claims,
            "verdict": verdict.value,
            "docFrame": docFrame,
        }

        with open(self.log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def isSuccess(self) -> bool:
        res_img = self.dc.SC.screenshot(self.resf)

        res_str = self.dc.extractField(
            self.dc.SC.toArray(res_img)
        ).strip().upper()

        print(res_str)

        return bool(self.success_strings & set(res_str.split()))

    def answer(self, claims: list[bool], v: Verdict):
        print("INFO: Commenced Answering")

        for value, pts in zip(claims, self.claim_pts):
            self.pc.move_to(pts[bool(value)])
            self._sleep()
            self.pc.click()
            self._sleep()

        self.pc.move_to(self.verdict_pts[v])
        self.pc.click()

    def toggle_enabled(self):
        self.enabled = not self.enabled

    def loop(self):
        if not self.enabled:
            return

        self._cycle_times = {}
        self.pc.focus()

        # Start sequence. Includes isReadingDocs(), which probably screenshots + OCRs.
        with self._timed("start"):
            while not self.dc.isReadingDocs():
                if not self.enabled:
                    return

                print("INFO: Attempted to commence.")

                self._sleep()
                self.pc.ktap(self.interact_key)
                self._sleep()
                self.pc.move_to(self.start_pt)
                self._sleep()
                self.pc.click()
                self._sleep()

        # Read the document (screenshot + OCR)
        with self._timed("ocr"):
            docFrame = self.dc.getDocJson()
        print(docFrame)

        # 1. Get the decision
        try:
            docData = json.loads(docFrame)
            with self._timed("llm"):
                result = json.loads(self.umo.request(docData))
            claim_values = [result["claim1"], result["claim2"], result["claim3"]]
            verdict = Verdict[str(result["verdict"]).strip().upper()]
        except AllModelsFailedError as e:
            wait = self.umo.seconds_until_available()
            if wait > MAX_WAIT:
                print(f"ERROR: models unavailable for {wait:.0f}s. DISABLING\n{e}")
                self._disable()
                self._report_cycle("disabled:models")
            else:
                print(f"WARN: all models cooling down, retrying in {wait + 1:.0f}s")
                with self._timed("rate_wait"):
                    self._wait_interruptibly(wait + 1)
                self._report_cycle("retry")
            return
        except Exception as e:
            print(f"ERROR parsing decision: {e!r}\nDISABLING")
            self._disable()
            self._report_cycle("disabled:parse")
            return

        # 2. Act on it
        ok = False
        try:
            print(f"CLAIMS: {claim_values} | VERDICT: {verdict.name}")
            with self._timed("input"):
                self.answer(claim_values, verdict)
                self._sleep()
            with self._timed("verify"):  # screenshot + OCR of the result
                ok = self.isSuccess()
            if not ok:
                self.log(docData, claim_values, verdict, "Error")
        except Exception as e:
            print(f"ERROR during input: {e!r}\nDISABLING")
            self._disable()
            self._report_cycle("disabled:input")
            return

        with self._timed("cycle_delay"):
            time.sleep(self.cycle_delay)

        self._report_cycle("ok" if ok else "wrong")
