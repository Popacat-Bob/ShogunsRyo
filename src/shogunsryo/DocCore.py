"""
Reads the "Petitions Desk" screen (game version 2.16.9: the desk with the banner on the left).

What is on screen, and how each part is read:
  * which screen is showing (letter / start screen / nothing)  -> title picture + brightness checks, no OCR
  * which letter it is                                         -> a small picture of From/intent/seal caption
  * From / intent / body / seal caption / the three claims      -> OCR of fixed boxes
  * the records list (signed on, times written, today, and each village's colour, Ryo, head and
    houses). It scrolls, so the visible part is read page by page and the text rows are parsed.
    How far one scroll step moves the list is measured, and scrolling stops at the bottom.
Colours are written as words in this version ("Red", "Green seal"), so no pixel sampling is needed.
"""
import json
import os
import re
import time
import tomllib
from difflib import SequenceMatcher, get_close_matches
from pathlib import Path

import cv2
import numpy as np

from shogunsryo.ptypes.Generic import Coords, Dimensions, Bbox
from shogunsryo.utils.ScreenCapture import ScreenCapture
from shogunsryo.utils.ProcessControls import PC
from shogunsryo.utils.TextExtractor import TextExtractor

DEFAULTS = Path(__file__).parent / "config" / "defaults.toml"
UI_DIR = Path(__file__).parent / "config" / "ui"
TEST_DIR = Path(__file__).parent / "test"

VILLAGES = ["Shisato Street", "Kotobe Street", "Farmers Bay", "The Market",
            "The Western Village", "The River Hamlet"]
COLOR_WORDS = ["red", "orange", "yellow", "green", "blue", "purple", "pink", "brown", "white", "black", "grey", "teal"]
COLOR_RGB = {"red": (221, 46, 68), "orange": (255, 172, 51), "yellow": (253, 203, 88),
             "green": (120, 177, 89), "blue": (85, 172, 238), "purple": (170, 142, 214)}

TOP_NOTCHES = 20      # wheel notches up that surely reach the top of the list
MAX_PAGES = 16        # never scroll more than this many pages
MAX_STEP = 8          # most wheel notches per step
FALLBACK_STEP = 2     # notches per step if the size of one notch can't be measured


# ======================================================================================
# Text helpers (plain functions, so they can be tested without a screen)
# ======================================================================================
_LOOKALIKE = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "|": "1", "S": "5", "B": "8", "Z": "2"})


def _norm(s) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def to_int(s) -> int | None:
    """'160' -> 160; 'l2O' -> 120; 'none' -> None."""
    s = (s or "").strip()
    if not s or not all(ch.isdigit() or ch in "OolI|SBZ " for ch in s):
        return None
    digits = re.sub(r"\D", "", s.translate(_LOOKALIKE))
    return int(digits) if digits else None


def match_village(text: str, cutoff: float = 0.78) -> str | None:
    """The known village whose name the text STARTS with (tolerates OCR typos and a missing 'The')."""
    t = _norm(text).lower()
    best, best_r = None, 0.0
    for name in VILLAGES:
        for cand in {name.lower(), name.lower().removeprefix("the ")}:
            r = SequenceMatcher(None, t[: len(cand) + 1].rstrip(), cand).ratio()
            if r > best_r:
                best, best_r = name, r
    return best if best_r >= cutoff else None


def norm_color(word: str) -> str:
    w = re.sub(r"[^a-z]", "", (word or "").lower())
    if not w:
        return ""
    m = get_close_matches(w, COLOR_WORDS, n=1, cutoff=0.7)
    return m[0] if m else w


def nearest_color(rgb) -> str:
    """Fallback: the colour word closest to a pixel colour."""
    return min(COLOR_RGB, key=lambda k: sum((a - b) ** 2 for a, b in zip(COLOR_RGB[k], rgb)))


def parse_day(text: str) -> int | None:
    """'Signed on day 1', 'day o' -> the number after the word 'day' (a bold 0 is often read as 'o')."""
    m = re.search(r"(?<![a-z])day\s*(\S+)", text, re.I)   # not the "day" inside "Today"
    return to_int(m.group(1)) if m else None


def parse_times(text: str) -> int | None:
    """'Times they wrote before none' -> 0; '... 2' -> 2."""
    tail = _norm(text).split()[-1] if _norm(text) else ""
    if SequenceMatcher(None, tail.lower(), "none").ratio() >= 0.6:
        return 0
    return to_int(tail)


def group_rows(lines: list[dict], tol: float = 10.0) -> list[str]:
    """OCR boxes -> one string per visual row (left to right), top to bottom."""
    rows: list[dict] = []
    for it in sorted(lines, key=lambda l: (l["cy"], l["x1"])):
        if rows and abs(it["cy"] - rows[-1]["cy"]) <= tol:
            rows[-1]["items"].append(it)
        else:
            rows.append({"cy": it["cy"], "items": [it]})
    return [_norm(" ".join(i["text"] for i in sorted(r["items"], key=lambda i: i["x1"]))) for r in rows]


def parse_rows(rows: list[str]) -> list[dict]:
    """Text rows of the records list -> events, in order (meta values, village rows, head rows)."""
    events: list[dict] = []
    for row in rows:
        t = row.lower()
        if "signed" in t:
            events.append({"type": "meta", "key": "Signed On", "value": parse_day(row)})
        elif "wrote" in t or t.startswith("times"):
            events.append({"type": "meta", "key": "Times Written", "value": parse_times(row)})
        elif t.startswith("today"):
            events.append({"type": "meta", "key": "Today", "value": parse_day(row)})
        elif "hous" in t or re.match(r"\W*head\b", t):
            h = re.search(r"head\s*[:;.,]?\s*([a-z'\-]+)", t)
            n = re.search(r"(\d[\d oOlI|]{0,4})\s*hous", t)
            events.append({"type": "head", "head": h.group(1).capitalize() if h else None,
                           "houses": to_int(n.group(1)) if n else None})
        else:
            name = match_village(row)
            m = re.search(r"([a-z]{3,8})?[\s:]*(\d[\d oOlI|]{0,6})\s*r[yvu]o", t)   # digits, or letters read for digits
            if name or m:   # a row with a Ryo amount is a village row even if its name was garbled (name=None)
                color = norm_color(m.group(1)) if m and m.group(1) else ""
                events.append({"type": "village", "name": name, "color": color,
                               "ryo": to_int(m.group(2)) if m else None})
    return events


class Records:
    """Collects the records list from several scrolled pages."""

    def __init__(self):
        self.meta: dict = {}
        self.villages: dict[str, dict] = {}
        self._current: str | None = None

    def _next_name(self) -> str | None:
        """The village after the current one in the game's fixed order."""
        if self._current is None:
            return VILLAGES[0]
        i = VILLAGES.index(self._current)
        return VILLAGES[i + 1] if i + 1 < len(VILLAGES) else None

    def _village_target(self, e: dict) -> str | None:
        if e["name"]:
            return e["name"]
        # name unreadable: colour + Ryo identify a village, so a re-read of a known one is recognised ...
        for n, v in self.villages.items():
            if e["color"] and v.get("Color") == e["color"] and e["ryo"] is not None and v.get("Ryo") == e["ryo"]:
                return n
        return self._next_name()          # ... otherwise it is the next one in the list

    def _head_target(self, e: dict) -> str | None:
        for n, v in self.villages.items():   # a re-read of a head row we already have
            if e["head"] and v.get("Head") == e["head"] and (e["houses"] is None or v.get("Houses") == e["houses"]):
                return n
        cur = self._current
        if cur is not None and not ({"Head", "Houses"} & set(self.villages.get(cur, {}))):
            return cur                        # normal case: the line under the village just read
        return self._next_name()              # that village already has its head line: its name row was missed

    def add(self, events: list[dict]) -> None:
        for e in events:
            if e["type"] == "meta":
                if e["value"] is not None:
                    self.meta[e["key"]] = e["value"]
            elif e["type"] == "village":
                name = self._village_target(e)
                if name is None:
                    continue
                v = self.villages.setdefault(name, {})
                if e["color"]:
                    v["Color"] = e["color"]
                if e["ryo"] is not None:
                    v["Ryo"] = e["ryo"]
                self._current = name
            elif e["type"] == "head":
                name = self._head_target(e)
                if name is None:
                    continue
                v = self.villages.setdefault(name, {})
                if e["head"]:
                    v["Head"] = e["head"]
                if e["houses"] is not None:
                    v["Houses"] = e["houses"]
                self._current = name

    def complete(self) -> bool:
        return (len(self.meta) == 3 and len(self.villages) >= len(VILLAGES)
                and all(set(v) >= {"Color", "Ryo", "Head", "Houses"} for v in self.villages.values()))


# ======================================================================================
# Picture helpers
# ======================================================================================
def _gray(img: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img


def same_picture(a: np.ndarray, b: np.ndarray, tol: float = 2.0) -> bool:
    if a.shape != b.shape:
        return False
    ga, gb = _gray(a), _gray(b)
    small = lambda g: cv2.resize(g, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA).astype(np.int16)
    return float(np.abs(small(ga) - small(gb)).mean()) < tol


def vertical_shift(prev: np.ndarray, cur: np.ndarray) -> int | None:
    """How many pixels the content moved UP between two captures of the list (None if unsure)."""
    pg, cg = _gray(prev), _gray(cur)
    h = pg.shape[0]
    y0, y1 = int(h * 0.55), int(h * 0.80)
    strip = pg[y0:y1, 12:-12]
    res = cv2.matchTemplate(cg[:, 12:-12], strip, cv2.TM_CCOEFF_NORMED)
    _, score, _, loc = cv2.minMaxLoc(res)
    return int(y0 - loc[1]) if score >= 0.6 else None


def match_score(region_gray: np.ndarray, template_gray: np.ndarray) -> float:
    if region_gray.shape[0] < template_gray.shape[0] or region_gray.shape[1] < template_gray.shape[1]:
        return 0.0
    res = cv2.matchTemplate(region_gray, template_gray, cv2.TM_CCOEFF_NORMED)
    return float(np.nan_to_num(res.max(), nan=0.0))


# ======================================================================================
class DocCore:
    def __init__(self, te: TextExtractor, path=DEFAULTS):
        with open(path, "rb") as f:
            data = tomllib.load(f)
        self.sd = Dimensions(*data["Screen"]["resolution"])
        self.boxes = {k: tuple(v) for k, v in data["Boxes"].items()}
        self.points = data["Points"]
        self.SC = ScreenCapture(self.sd)
        self.PC = PC()
        self.TE = te
        self.fast = None                 # a FastReader, if one was set up (batched one-line reads)
        self.last_ocr_seconds = 0.0
        self.px_per_notch: float | None = None  # how far one wheel notch moves the records list, measured
        self._down_notches = 0                 # how far the list was scrolled down while reading the last letter
        self._tpl = {n: _gray(cv2.imread(str(UI_DIR / f"{n}.png"))) for n in ("title_letter", "title_start", "start_button")}

    # ---- capturing ---------------------------------------------------------------------
    def _bbox(self, name_or_box) -> Bbox:
        x0, y0, x1, y1 = self.boxes[name_or_box] if isinstance(name_or_box, str) else name_or_box
        return Bbox(Coords(x0, y0), Coords(x1, y1))

    def grab(self, name_or_box) -> np.ndarray:
        return self.SC.toArray(self.SC.screenshot(self._bbox(name_or_box)))

    def grab_stable(self, name: str, tries: int = 5, wait: float = 0.1) -> np.ndarray:
        """A capture of something that may still be moving (a scroll animation): wait until it holds still."""
        prev = self.grab(name)
        for _ in range(tries):
            time.sleep(wait)
            cur = self.grab(name)
            if same_picture(prev, cur):
                return cur
            prev = cur
        return prev

    # ---- which screen is showing -------------------------------------------------------
    def _mean_gray(self, name_or_box) -> float:
        return float(_gray(self.grab(name_or_box)).mean())

    def state_scores(self) -> dict:
        region = _gray(self.grab("title"))
        x0, y0, x1, y1 = self.boxes["start_button"]          # a little margin, in case the window is off by a few pixels
        return {
            "letter": match_score(region, self._tpl["title_letter"]),
            "start": match_score(region, self._tpl["title_start"]),
            "start_button": match_score(_gray(self.grab((x0 - 12, y0 - 12, x1 + 12, y1 + 12))), self._tpl["start_button"]),
            "banner_brightness": self._mean_gray("banner"),         # the black banner on the left of a letter screen
            "button_brightness": self._mean_gray("start_inner"),    # the dark Start button of the old start screen
        }

    def screen_state(self) -> str:
        """'letter', 'start' (the old "How to check a letter" screen), or 'closed' (anything else)."""
        s = self.state_scores()
        if s["start"] >= 0.6 and s["start_button"] >= 0.6 and s["button_brightness"] < 110:
            return "start"
        if s["letter"] >= 0.6 and s["banner_brightness"] < 110:
            return "letter"
        return "closed"

    def isReadingDocs(self) -> bool:
        return self.screen_state() == "letter"

    # ---- which letter is it ------------------------------------------------------------
    def letter_signature(self) -> np.ndarray:
        """
        A small picture of the From + intent lines and the seal caption. They don't change when the letter
        gets answered (the stamp lands on the body text), but two different letters never share both.
        """
        x0, y0, _, _ = self.boxes["from"]
        _, _, x1, y1 = self.boxes["intent"]
        top = cv2.resize(_gray(self.grab((x0, y0, x1, y1))), (94, 26), interpolation=cv2.INTER_AREA)
        cap = cv2.resize(_gray(self.grab("seal_caption")), (94, 20), interpolation=cv2.INTER_AREA)
        return np.vstack([top, cap])

    def letter_number(self) -> int | None:
        """"Letter N" if the game shows one (this version doesn't: the box is just the blank title bar)."""
        crop = self.grab("letter_no")
        if float(_gray(crop).std()) < 10:
            return None
        text = self._read_many([crop])[0]
        m = re.search(r"letter\s*(\S+)", text, re.I)
        return to_int(m.group(1)) if m else None

    def current_letter(self) -> dict:
        return {"number": self.letter_number(), "sig": self.letter_signature()}

    @staticmethod
    def same_letter(a: dict | None, b: dict | None) -> bool:
        if a is None or b is None:
            return False
        if a["number"] is not None and b["number"] is not None:
            return a["number"] == b["number"]
        return float(np.abs(a["sig"].astype(np.int16) - b["sig"].astype(np.int16)).mean()) < 6.0

    # ---- reading text ------------------------------------------------------------------
    def _read_many(self, crops: list[np.ndarray]) -> list[str]:
        slow = self.TE.extractFromImg
        if self.fast is not None:
            try:
                return [t.strip() for t in self.fast.read_all(crops, slow)]
            except Exception as e:
                print(f"WARN: batched reading failed ({type(e).__name__}: {str(e)[:80]}); reading one by one")
        return [slow(c).strip() for c in crops]

    def read_letter(self) -> dict:
        names = ["letter_no", "from", "intent", "body", "seal_caption", "claim1", "claim2", "claim3"]
        texts = dict(zip(names, self._read_many([self.grab(n) for n in names])))
        sx, sy = self.points["seal_dot"]
        dot = self.grab((sx - 3, sy - 3, sx + 4, sy + 4))[:, :, :3].reshape(-1, 3).mean(axis=0)
        texts["dot_rgb"] = (int(dot[2]), int(dot[1]), int(dot[0]))
        return texts

    def read_status(self) -> tuple[str, str]:
        left, right = self._read_many([self.grab("status_left"), self.grab("status_right")])
        return left, right

    # ---- the records list --------------------------------------------------------------
    def _clean_panel(self, img: np.ndarray) -> np.ndarray:
        """
        The records "book" has a dashed binding down its middle. It sits in an empty gap, but the text detector
        still picks it up as junk and it confuses the scroll-distance measurement, so it is painted out.
        """
        bx, bw = self.points.get("binding_x"), self.points.get("binding_w", 0)
        if not bx or not bw:
            return img
        px0 = self.boxes["panel"][0]
        a = max(0, int(bx - bw // 2 - px0))
        b = min(img.shape[1], int(bx + (bw + 1) // 2 - px0))
        if b <= a:
            return img
        bgr = np.ascontiguousarray(img[:, :, :3])
        mask = np.zeros(bgr.shape[:2], np.uint8)
        mask[:, a:b] = 255
        out = cv2.inpaint(bgr, mask, 3, cv2.INPAINT_TELEA)
        return np.concatenate([out, img[:, :, 3:4]], axis=2) if img.shape[2] == 4 else out

    def _grab_panel(self) -> np.ndarray:
        return self._clean_panel(self.grab_stable("panel"))

    def _ocr_panel(self, img: np.ndarray) -> list[dict]:
        if hasattr(self.TE, "read_lines"):
            return parse_rows(group_rows(self.TE.read_lines(img, scale=2)))
        return parse_rows([self.TE.extractFromImg(img)])  # a plain reader: one blob, best effort

    def read_records(self, max_seconds: float = 40.0) -> Records:
        """
        Scroll to the top, then page down, reading each page, until everything is found or the bottom is reached.
        After every scroll the real movement is measured; if it was so big that rows may have been skipped, the
        list is scrolled back and a smaller step is used.
        """
        t_end = time.monotonic() + max_seconds
        rec = Records()
        sx, sy = self.points["scroll_at"]
        # Up to the top (this also moves the mouse over the list). The previous letter left the list wherever
        # it was scrolled to, so go back up that far plus a margin; it never goes beyond the top.
        self.PC.scroll(max(TOP_NOTCHES, self._down_notches + 6), Coords(sx, sy))
        self._down_notches = 0
        prev = self._grab_panel()
        rec.add(self._ocr_panel(prev))
        for _ in range(2):   # the top rows (Signed on / Times / Today) missing: the list wasn't really at the top
            if len(rec.meta) == 3:
                break
            self.PC.scroll(TOP_NOTCHES + 10, Coords(sx, sy))
            prev = self._grab_panel()
            rec.add(self._ocr_panel(prev))
        if rec.complete():
            return rec

        height = prev.shape[0]
        forced = int(os.environ.get("RECORDS_SCROLL_STEP", "0") or 0)
        for _ in range(MAX_PAGES + 6):
            if time.monotonic() > t_end:
                print("WARN: records reading took too long; using what was found")
                break
            measuring = self.px_per_notch is None and not forced
            k = forced or (1 if measuring else max(1, min(MAX_STEP, int(0.6 * height / self.px_per_notch))))
            self.PC.scroll(-k)                                 # down, the mouse stays where it is
            self._down_notches += k
            cur = self._grab_panel()
            if same_picture(prev, cur):
                break                                          # the list didn't move: the bottom
            shift = vertical_shift(prev, cur)
            if shift and shift > 0 and not forced:
                first = self.px_per_notch is None
                self.px_per_notch = shift / k
                if first:
                    print(f"INFO: one scroll notch moves the records list about {self.px_per_notch:.0f} px")
            if k > 1 and (shift is None or shift > 0.9 * height):
                self.PC.scroll(k)                              # moved too far: rows may have been skipped. Go back, smaller steps.
                self._down_notches -= k
                self.px_per_notch = 0.6 * height / max(1, k // 2)
                continue
            if measuring:
                if shift is None or shift <= 0:
                    self.px_per_notch = 0.6 * height / FALLBACK_STEP    # can't measure: assume FALLBACK_STEP notches per step
                new_k = max(1, min(MAX_STEP, int(0.6 * height / self.px_per_notch)))
                if new_k > 1:                                  # this 1-notch page overlaps the first one almost entirely
                    prev = cur
                    continue
            rec.add(self._ocr_panel(cur))
            if rec.complete():
                break
            prev = cur
        return rec

    # ---- putting it together -----------------------------------------------------------
    def build_doc(self, letter: dict, rec: Records) -> dict:
        from_text = re.sub(r"^\s*from\s+", "", letter["from"], flags=re.I)
        sender = match_village(from_text) or from_text

        cap = letter["seal_caption"]
        m = re.search(r"([A-Za-z]+)\W+seal\W+from\s+the\s+head\s+of\s+(.+)", cap, re.I)
        seal_color = norm_color(m.group(1)) if m else ""
        seal_from = (match_village(m.group(2)) or _norm(m.group(2))) if m else ""
        if seal_color not in COLOR_WORDS:
            seal_color = nearest_color(letter["dot_rgb"])

        villages = {}
        for name in VILLAGES:
            v = rec.villages.get(name, {})
            villages[name] = {"Color": v.get("Color", ""), "Ryo": v.get("Ryo", ""),
                              "Head": v.get("Head", ""), "Houses": v.get("Houses", "")}
        owners = [n for n, v in villages.items() if v["Color"] == seal_color]
        sender_color = villages.get(sender, {}).get("Color", "")

        return {
            "Meta": {"Signed On": rec.meta.get("Signed On", ""), "Times Written": rec.meta.get("Times Written", ""),
                     "Today": rec.meta.get("Today", "")},
            "Letter": {
                "From": sender,
                "Intent": _norm(letter["intent"]),
                "Body": _norm(letter["body"]),
                "Seal Color": seal_color,
                "Seal Says It Is From": seal_from,
                "Seal Village": ", ".join(owners) if owners else "none",
                "Seal Matches Sender": (seal_color == sender_color) if sender_color else None,
            },
            "Villages": villages,
            "Claims": [_norm(letter["claim1"]), _norm(letter["claim2"]), _norm(letter["claim3"])],
        }

    def getDocJson(self) -> str:
        t0 = time.perf_counter()
        letter = self.read_letter()
        rec = self.read_records()
        doc = self.build_doc(letter, rec)
        self.last_ocr_seconds = time.perf_counter() - t0
        return json.dumps(doc, indent=2, ensure_ascii=False)

    def missing_fields(self, doc: dict) -> list[str]:
        """Fields that could not be read (for the log and for a warning)."""
        bad = [k for k, v in doc["Meta"].items() if v == ""]
        for name, v in doc["Villages"].items():
            bad += [f"{name} {k}" for k, x in v.items() if x == ""]
        bad += [f"claim {i + 1}" for i, c in enumerate(doc["Claims"]) if not c]
        for k in ("From", "Intent", "Body"):
            if not doc["Letter"][k]:
                bad.append(k)
        return bad

    def save_modal(self, path) -> None:
        """Save a picture of the whole dialog (for checking what went wrong later)."""
        try:
            cv2.imwrite(str(path), self.grab("modal")[:, :, :3])
        except Exception as e:
            print(f"WARN: could not save {path}: {e!r}")
