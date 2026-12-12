from pynput.keyboard import KeyCode
from enum import Enum
from pathlib import Path
from datetime import datetime
import re
import time
import tomllib
import json

from shogunsryo.DocCore import DocCore
from shogunsryo.utils.ProcessControls import PC
from shogunsryo.ptypes.Generic import Coords, Bbox
from shogunsryo.DecisionModel import UnifiedDecisionModel

DEFAULTS = Path(__file__).parent / "config" / "defaults.toml"
CONTROLLER_CFG = Path(__file__).parent / "config" / "controller.json"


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

        self.pc.focus()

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

        docFrame = self.dc.getDocJson()
        print(docFrame)
        try:
            docData = json.loads(docFrame)
            result = json.loads(self.umo.request(docData))

            claim_values = [
                result["claim1"],
                result["claim2"],
                result["claim3"],
            ]
            verdict = Verdict[str(result["verdict"]).strip().upper()]

            print(f"CLAIMS: {claim_values} | VERDICT: {verdict.name}")

            self.answer(claim_values, verdict)
            self._sleep()

            if not self.isSuccess():
                self.log(docData, claim_values, verdict, "Error")

        except Exception as e:
            print(f"ERROR: {e}\nDISABLING")

            self.pc.move_to(self.disable_pt)
            self._sleep()
            self.pc.click()
            self.enabled = False

        time.sleep(self.cycle_delay)
