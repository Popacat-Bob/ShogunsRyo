from pynput.keyboard import KeyCode
from enum import Enum
from pathlib import Path
from datetime import datetime
import copy
import os
import re
import time
import tomllib
import json

from shogunsryo.DocCore import DocCore
from shogunsryo.utils.ProcessControls import PC
from shogunsryo.ptypes.Generic import Coords
from shogunsryo.DecisionModel import UnifiedDecisionModel

DEFAULTS = Path(__file__).parent / "config" / "defaults.toml"


class Verdict(Enum):
    ACCEPT = 0   # "Grant"
    REJECT = 1   # "Deny"
    REFER = 2    # "Refer"


class Controller:
    def __init__(
        self,
        dc: DocCore,
        pc: PC,
        umo: UnifiedDecisionModel,
        refer_intents: set[str],
        path=DEFAULTS,
    ):
        self.dc = dc
        self.pc = pc
        self.umo = umo
        self.enabled = False
        # lower-case keywords: a request containing one of them is "too big for you" (Refer)
        self.refer_intents = {k.lower() for k in refer_intents}

        self.log_dir = Path(__file__).parent / "log"
        self.log_dir.mkdir(parents=True, exist_ok=True)

        log_file = self.log_dir / "logs.jsonl"
        if log_file.exists():
            log_file.unlink()

        with open(path, "rb") as f:
            P = tomllib.load(f)["Points"]
        self.claim_y = list(P["claim_y"])
        self.false_x, self.true_x = P["false_x"], P["true_x"]
        self.verdict_pt = {
            Verdict.ACCEPT: Coords(*P["grant"]),
            Verdict.REJECT: Coords(*P["deny"]),
            Verdict.REFER: Coords(*P["refer"]),
        }
        self.start_pt = Coords(*P["start"])

        self.last_letter = None      # the letter we already answered
        self._closed_polls = 0
        self._waiting_since = None
        self._last_wait_note = float("-inf")
        self.rounds = 0
        self.session_tokens = 0
        self.scoreboard: dict[str, list[int]] = {}   # model -> [letters answered right, letters counted]
        # SEND_ALL_VILLAGES=1 sends all six villages' records; by default only the ones a letter can be about
        self.send_all_villages = os.environ.get("SEND_ALL_VILLAGES", "").strip().lower() in ("1", "true", "yes")

    # ---- logging -----------------------------------------------------------------------
    def log(self, docFrame, claims, verdict, ltype):
        entry = {
            "timestamp": datetime.now().isoformat(),
            "log_type": str(ltype),
            "claims": claims,
            "verdict": verdict.value,
            "docFrame": docFrame,
        }
        with open(self.log_dir / "logs.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def log_round(self, doc, claims, refer, verdict, status, timings, missing, model="", usage=None):
        """One line per letter in log/rounds.jsonl (kept between runs)."""
        try:
            entry = {
                "timestamp": datetime.now().isoformat(),
                "letter": self.rounds,
                "claims_text": doc.get("Claims"),
                "answers": claims,
                "refer": refer,
                "verdict": verdict.name,
                "intent": doc.get("Letter", {}).get("Intent"),
                "seal_village": doc.get("Letter", {}).get("Seal Village"),
                "status": status,
                "model": model,
                "tokens": usage or {},
                "unreadable": missing,
                "timings": {k: round(v, 2) for k, v in timings.items()},
            }
            with open(self.log_dir / "rounds.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception as e:
            print(f"WARN: could not write rounds.jsonl: {e!r}")

    # ---- decisions ---------------------------------------------------------------------
    def determine_verdict(self, docFrame, claims, refer_flag: bool = False) -> Verdict:
        """Deny if any claim is false. Otherwise Refer if the request is too big for you, else Grant."""
        if not all(claims):
            return Verdict.REJECT
        intent = (docFrame.get("Letter", {}).get("Intent") or "").lower()
        if refer_flag or any(k in intent for k in self.refer_intents):
            return Verdict.REFER
        return Verdict.ACCEPT

    def slim_doc(self, doc: dict) -> dict:
        """
        Only the villages a claim can be about: the sender, the village on the seal, villages named in the claims,
        and the sender's neighbours in the list (for "N Ryo more than the next village"). The other villages' records
        can't change any answer, and every token counts against the free limits.
        """
        names = list(doc.get("Villages", {}))
        letter = doc.get("Letter", {})
        sender = letter.get("From")
        if self.send_all_villages or sender not in names:
            return doc
        keep = {sender}
        i = names.index(sender)
        keep.update(names[max(0, i - 1): i + 2])
        keep.add(letter.get("Seal Says It Is From"))
        keep.update(str(letter.get("Seal Village", "")).split(", "))
        claims = " ".join(doc.get("Claims", [])).lower()
        for n in names:
            if n.lower() in claims or n.lower().removeprefix("the ") in claims:
                keep.add(n)
        out = copy.copy(doc)
        out["Villages"] = {n: v for n, v in doc["Villages"].items() if n in keep}
        return out

    def wait_result(self, max_wait: float = 3.0) -> tuple[str, str]:
        """The result line takes a moment to appear after the verdict is clicked; wait for it to change."""
        t_end = time.monotonic() + max_wait
        left = right = ""
        while True:
            time.sleep(0.5)
            left, right = self.dc.read_status()
            if left and not left.lower().startswith(("check", "mark each")):   # the claims label / the hint are not a result
                break
            if time.monotonic() > t_end:
                break
        return left, right

    def _score(self, model: str, left: str, right: str) -> str:
        """Count right/wrong verdicts per model from the game's result line ("Correct. Deny was right." / "Wrong...")."""
        low = (left or "").strip().lower()
        ok = True if low.startswith("correct") else False if low.startswith("wrong") else None
        if ok is None or not model:
            return ""
        row = self.scoreboard.setdefault(model, [0, 0])
        row[0] += int(ok)
        row[1] += 1
        return " | ".join(f"{m.split('/')[-1]} {r[0]}/{r[1]}" for m, r in self.scoreboard.items())

    # ---- doing it ----------------------------------------------------------------------
    def answer(self, c1: bool, c2: bool, c3: bool, verdict: Verdict):
        for y, value in zip(self.claim_y, (c1, c2, c3)):
            self.pc.click(Coords(self.true_x if value else self.false_x, y))
            time.sleep(0.25)
        time.sleep(0.3)  # the Grant/Deny/Refer buttons only switch on once all three are marked
        self.pc.click(self.verdict_pt[verdict])

    def toggle_enabled(self):
        self.enabled = not self.enabled

    def _note_waiting(self, what):
        """what: text, or a function giving the text (only called when a note is actually printed)."""
        now = time.monotonic()
        if self._waiting_since is None:
            self._waiting_since = now
        if now - self._last_wait_note > 20:
            self._last_wait_note = now
            print(f"INFO: {what() if callable(what) else what} ({now - self._waiting_since:.0f}s)")

    def _closed_reason(self) -> str:
        try:
            s = self.dc.state_scores()
            return (f"the Petitions Desk is not open or not recognised (title match {s['letter']:.2f} needs 0.60, "
                    f"banner brightness {s['banner_brightness']:.0f} needs under 110). Is the game in fullscreen at 1920x1080?")
        except Exception:
            return "the Petitions Desk is not open"

    # ---- the main loop (called over and over by main.py) --------------------------------
    def loop(self):
        if not self.enabled:
            time.sleep(0.1)
            return

        state = self.dc.screen_state()

        # 1) the "How to check a letter" screen: press Start. (Start sits exactly where "Refer" is on a
        #    letter, so this is only ever clicked after the start screen was positively recognised.)
        if state == "start":
            print("INFO: Start screen found; clicking Start")
            self.pc.focus()
            self.pc.click(self.start_pt)
            self.last_letter = None
            self._closed_polls = 0
            time.sleep(1.2)
            return

        # 2) no desk on screen: try to open it with E (not on every poll)
        if state == "closed":
            self._closed_polls += 1
            self._note_waiting(self._closed_reason)
            if self._closed_polls % 6 == 1:
                self.pc.focus()
                self.pc.ktap(KeyCode.from_char("e"))
            time.sleep(0.5)
            return
        self._closed_polls = 0

        # 3) a letter is open. If it is the one we already answered, wait for the next one.
        now_letter = self.dc.current_letter()
        if self.dc.same_letter(self.last_letter, now_letter):
            self._note_waiting("waiting for the next letter")
            time.sleep(0.4)
            return
        self._waiting_since = None

        # 4) a new letter: read it, ask the model, click the answers
        self.rounds += 1
        print("INFO: New letter: reading")
        timings = {}
        try:
            self.pc.focus()
            t0 = time.perf_counter()
            docJson = self.dc.getDocJson()
            timings["read"] = time.perf_counter() - t0
            doc = json.loads(docJson)
            missing = self.dc.missing_fields(doc)
            if missing:
                print(f"WARN: could not read: {missing[:6]}{' ...' if len(missing) > 6 else ''}")
            self.dc.save_modal(self.log_dir / "last_letter.png")

            t0 = time.perf_counter()
            reply = json.loads(self.umo.request(self.slim_doc(doc)))
            timings["model"] = time.perf_counter() - t0
            model = getattr(self.umo, "last_model", "")
            usage = getattr(self.umo, "last_usage", {}) or {}
            self.session_tokens += int(usage.get("total", 0) or 0)
            claims = [bool(reply["claim1"]), bool(reply["claim2"]), bool(reply["claim3"])]
            refer = bool(reply.get("refer", False))
            verdict = self.determine_verdict(doc, claims, refer)
            print(f"CLAIMS: {claims} | REFER: {refer} | VERDICT: {verdict.name} | intent: {doc['Letter']['Intent']!r}")
            print(f"MODEL: {model} | tokens in {usage.get('in', '?')} out {usage.get('out', '?')} | session {self.session_tokens:,} over {self.rounds} letters")

            t0 = time.perf_counter()
            self.answer(*claims, verdict)
            timings["answer"] = time.perf_counter() - t0
            self.last_letter = now_letter

            left, right = self.wait_result()
            self.dc.save_modal(self.log_dir / "last_result.png")
            print(f"RESULT: {left!r} | {right!r}")
            score = self._score(model, left, right)
            if score:
                print(f"SCORE (right verdicts per model): {score}")
            self.log_round(doc, claims, refer, verdict, [left, right], timings, missing, model, usage)
            print(f"TIMING: read {timings['read']:.1f}s | model {timings['model']:.1f}s | answer {timings['answer']:.1f}s")
        except Exception as e:
            print(f"ERROR: {e}")
            print("DISABLING")
            self.enabled = False
