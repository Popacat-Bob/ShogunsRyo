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
HEAD_RE = re.compile(r"^head:\s*(.+)$", re.I)
HOUSES_RE = re.compile(r"(\d+)\s*houses", re.I)
RYO_RE = re.compile(r"^(?:(?P<name>.+?)\s+)?(?P<color>[A-Za-z]+)\s+(?P<ryo>\d+)\s*Ryo$", re.I)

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

    def _lines(self, img) -> list[str]:
        text = self.extractField(self.SC.toArray(img))
        return [ln.strip() for ln in text.splitlines() if ln.strip()]

    def isReadingDocs(self):
        vf_img = self.SC.screenshot(self.vf)
        return self.extractField(self.SC.toArray(vf_img)).upper() == "LETTER"

    def getDocJson(self):
        print("INFO: Commenced doc analysis")

        nar_img = q_img = None
        md_imgs = []

        for i, clicks in enumerate(self.md_clicks):
            self.PC.scroll(clicks=clicks, c=self.md_b.mid)
            time.sleep(self.scroll_delay)

            # narrative/questions don't scroll; capture once after the first scroll
            if i == 0:
                nar_img = self.SC.screenshot(self.n_b, o_dir=TEST_DIR_S, file_name="test_nar")
                q_img = self.SC.screenshot(self.q_b, o_dir=TEST_DIR_S, file_name="test_q")

            md_imgs.append(
                self.SC.screenshot(self.md_b, o_dir=TEST_DIR_S, file_name=f"test_md{i}")
            )

        pages = [self._lines(img) for img in md_imgs]

        return json.dumps(
            {
                "narrative": self._lines(nar_img),
                "meta": pages[0],
                "domains": parse_domains(pages),
                "questions": self._lines(q_img),
            },
            indent=2,
            ensure_ascii=False,
        )
