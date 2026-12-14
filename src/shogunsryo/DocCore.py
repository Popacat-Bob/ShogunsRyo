import tomllib
from pathlib import Path
import time
import numpy as np
import json
import re
import difflib
from enum import Enum, auto
from shogunsryo.ptypes.Generic import Coords, Dimensions, Bbox
from shogunsryo.utils.ScreenCapture import ScreenCapture
from shogunsryo.utils.ProcessControls import PC
from shogunsryo.utils.TextExtractor import TextExtractor

DEFAULTS = Path(__file__).parent / "config" / "defaults.toml"
OFFSETS = Path(__file__).parent / "config" / "offsets.json"
TEST_DIR = Path(__file__).parent / "test/"
TEST_DIR_S = f"{TEST_DIR}"
SAVE_DEBUG_IMAGES = False  # True = write test_nar/test_q/test_md*.png
DEBUG_PAGES = True         # True = print OCR lines + parsed tokens, and save the images too
HEAD_RE = re.compile(r"^head:\s*(.+)$", re.I)
HOUSES_RE = re.compile(r"(\d+)\s*houses", re.I)
# "Ryo" tolerates 1-2 misread letters (Rvo, Ryc, ...)
RYO_RE = re.compile(
    r"^(?:(?P<name>.+?)\s+)?(?P<color>[A-Za-z]+)\s+(?P<ryo>\d+)\s*R[a-z]{1,2}\.?$",
    re.I,
)

DOMAIN_ORDER = [
    "Shisato", "Kotobe Street", "Farmers Bay",
    "The Market", "The Western Village", "The River Hamlet",
]


def _key(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower().removeprefix("the "))


_KEYS = {_key(d): d for d in DOMAIN_ORDER}


def _canon(line: str) -> str | None:
    """Map an OCR line to a canonical domain name, tolerating small OCR errors."""
    k = _key(line)
    if not k:
        return None
    hit = difflib.get_close_matches(k, _KEYS, n=1, cutoff=0.8)
    return _KEYS[hit[0]] if hit else None


def _blank():
    return {"seal_color": None, "ryo": None, "head": None, "houses": None}


def _tokens(line: str) -> list[tuple[str, object]]:
    """Classify one OCR line into zero or more (KIND, value) tokens."""
    ln = line.strip()
    if not ln or ln.upper() == "RECORDS":
        return []

    m = RYO_RE.match(ln)
    if m:
        toks = []
        name = _canon(m["name"]) if m["name"] else None
        if name:
            toks.append(("NAME", name))
        toks.append(("HEADER", (m["color"], int(m["ryo"]))))
        return toks

    h = HEAD_RE.match(ln)
    if h:
        rest, toks = h[1], []
        hs = HOUSES_RE.search(rest)  # e.g. "head: Sen 4 22 houses"
        if hs:
            rest = rest[:hs.start()]
        head = re.sub(r"[\s\d]+$", "", rest).strip()  # drop stray trailing digits
        if head:
            toks.append(("HEAD", head))
        if hs:
            toks.append(("HOUSES", int(hs[1])))
        return toks

    name = _canon(ln)
    if name:
        return [("NAME", name)]

    hs = HOUSES_RE.search(ln)
    if hs:
        return [("HOUSES", int(hs[1]))]

    return []  # noise


class S(Enum):
    START = auto()
    ORPHAN = auto()
    NAMED = auto()
    IN_DOMAIN = auto()


class DomainFSM:
    def __init__(self):
        self.domains: dict[str, dict] = {}
        self.last = -1  # DOMAIN_ORDER index of the last domain seen

    # -- helpers ------------------------------------------------------------ #
    def _merge(self, name: str, new: dict):
        """Fill only missing fields so a cut-off duplicate never overwrites a complete one."""
        old = self.domains.setdefault(name, _blank())
        for k, v in new.items():
            if v is not None and old[k] is None:
                old[k] = v

    def _release_orphan(self, next_name: str):
        """Orphan lines belong to the domain just before the next one in game order."""
        if self.state is S.ORPHAN:
            i = DOMAIN_ORDER.index(next_name)
            if i > 0:
                self._merge(DOMAIN_ORDER[i - 1], self.orphan)
        self.orphan = _blank()

    def _identify(self, color: str, ryo: int) -> str | None:
        for n, d in self.domains.items():
            if d["ryo"] == ryo and (d["seal_color"] or "").lower() == color.lower():
                return n
        return None

    def _fill(self, field: str, value):
        if self.state in (S.NAMED, S.IN_DOMAIN):
            self._merge(self.name, {field: value})
        else:
            self.orphan[field] = self.orphan[field] or value
            self.state = S.ORPHAN

    # -- token handlers (the transitions) ----------------------------------- #
    def _on_name(self, name):
        self._release_orphan(name)
        self.name, self.state = name, S.NAMED

    def _on_header(self, val):
        color, ryo = val
        if self.state is S.NAMED:
            name = self.name
        else:
            # Name was cropped or unreadable: match a known domain, else next in game order.
            name = self._identify(color, ryo) or DOMAIN_ORDER[min(self.last + 1, len(DOMAIN_ORDER) - 1)]
        self._release_orphan(name)
        self.name, self.state = name, S.IN_DOMAIN
        self.last = DOMAIN_ORDER.index(name)
        self._merge(name, {"seal_color": color, "ryo": ryo})

    def _on_head(self, v):
        self._fill("head", v)

    def _on_houses(self, v):
        self._fill("houses", v)

    # -- driver ------------------------------------------------------------- #
    def feed_page(self, lines: list[str]):
        self.state, self.name, self.orphan = S.START, None, _blank()
        for ln in lines:
            for kind, val in _tokens(ln):
                getattr(self, f"_on_{kind.lower()}")(val)
        # A page with only orphan lines continues the domain the previous page ended on.
        if self.state is S.ORPHAN and self.last >= 0:
            self._merge(DOMAIN_ORDER[self.last], self.orphan)


def parse_domains(pages: list[list[str]]) -> dict:
    fsm = DomainFSM()
    for page in pages:
        fsm.feed_page(page)
    return fsm.domains


class DocCore:
    def __init__(self, te: TextExtractor, path=DEFAULTS, offsets_path=OFFSETS):
        with open(path, "rb") as f:
            data = tomllib.load(f)

        with open(offsets_path, "r", encoding="utf-8") as f:
            scroll = json.load(f)["scroll"]

        self.md_clicks: list[int] = scroll["md_clicks"]
        self.scroll_delay: float = scroll["delay"]

        self.sd = Dimensions(*data["Screen"]["resolution"])
        self.n_b = Bbox(*[Coords(*data["Frames"]["narrative"][i:i+2]) for i in range(0, 4, 2)])
        self.md_b = Bbox(*[Coords(*data["Frames"]["misc_details"][i:i+2]) for i in range(0, 4, 2)])
        self.q_b = Bbox(*[Coords(*data["Frames"]["questions"][i:i+2]) for i in range(0, 4, 2)])
        self.vf = Bbox(*[Coords(*data["Frames"]["verify_frame"][i:i+2]) for i in range(0, 4, 2)])

        self.SC = ScreenCapture(self.sd)
        self.PC = PC()
        self.TE = te

    def extractField(self, img: np.ndarray) -> str:
        return self.TE.extractFromImg(img).strip()

    @staticmethod
    def _split_lines(text: str) -> list[str]:
        return [ln.strip() for ln in text.strip().splitlines() if ln.strip()]

    def _lines(self, img) -> list[str]:
        return self._split_lines(self.extractField(self.SC.toArray(img)))

    def _shot(self, bbox, name: str):
        if SAVE_DEBUG_IMAGES or DEBUG_PAGES:
            return self.SC.screenshot(bbox, o_dir=TEST_DIR_S, file_name=name)
        return self.SC.screenshot(bbox)

    def _lines_many(self, imgs: list) -> list[list[str]]:
        """OCR several screenshots. Uses a batch method on TextExtractor if it has one
        (extractManyFromImgs: list[np.ndarray] -> list[str]), else one call per image."""
        arrays = [self.SC.toArray(i) for i in imgs]
        batch = getattr(self.TE, "extractManyFromImgs", None)
        if batch is not None:
            texts = batch(arrays)
        else:
            texts = [self.TE.extractFromImg(a) for a in arrays]
        return [self._split_lines(t) for t in texts]

    def isReadingDocs(self):
        vf_img = self.SC.screenshot(self.vf, o_dir=TEST_DIR_S, file_name="test_vf")
        text = self.extractField(self.SC.toArray(vf_img))
        print(f"VF text: {text!r}")
        return text.upper() == "LETTER"

    @staticmethod
    def _debug_dump(pages: list[list[str]], domains: dict):
        for i, page in enumerate(pages):
            print(f"--- misc_details page {i} (test_md{i}.png) ---")
            for ln in page:
                print(f"  {ln!r:60} -> {_tokens(ln)}")
        missing = {
            name: [k for k, v in d.items() if v is None]
            for name, d in domains.items()
            if any(v is None for v in d.values())
        }
        absent = [n for n in DOMAIN_ORDER if n not in domains]
        if missing:
            print(f"WARN: incomplete domains (missing fields): {missing}")
        if absent:
            print(f"WARN: domains never seen: {absent}")
        if not missing and not absent:
            print("DEBUG: all domains complete")

    def getDocJson(self):
        print("INFO: Commenced doc analysis")

        # ---- 1. capture everything (scrolling + screenshots, no OCR) ----
        t0 = time.perf_counter()
        nar_img = q_img = None
        md_imgs = []

        for i, clicks in enumerate(self.md_clicks):
            self.PC.scroll(clicks=clicks, c=self.md_b.mid)
            time.sleep(self.scroll_delay)

            # narrative/questions don't scroll; capture once after the first scroll
            if i == 0:
                nar_img = self._shot(self.n_b, "test_nar")
                q_img = self._shot(self.q_b, "test_q")

            md_imgs.append(self._shot(self.md_b, f"test_md{i}"))
        t1 = time.perf_counter()

        # ---- 2. OCR everything in one go ----
        all_lines = self._lines_many([nar_img, q_img, *md_imgs])
        t2 = time.perf_counter()

        narrative, questions, pages = all_lines[0], all_lines[1], all_lines[2:]

        # ---- 3. parse ----
        domains = parse_domains(pages)
        if DEBUG_PAGES:
            self._debug_dump(pages, domains)

        doc = json.dumps(
            {
                "narrative": narrative,
                "meta": pages[0],
                "domains": domains,
                "questions": questions,
            },
            indent=2,
            ensure_ascii=False,
        )
        t3 = time.perf_counter()

        n_img = 2 + len(md_imgs)
        print(
            f"DOC TIMING: capture {t1 - t0:.2f}s "
            f"(of which scroll sleeps {self.scroll_delay * len(self.md_clicks):.2f}s) | "
            f"ocr {t2 - t1:.2f}s for {n_img} images "
            f"({(t2 - t1) / n_img:.2f}s each) | parse {t3 - t2:.2f}s"
        )
        return doc
