"""
Shows what the program sees on the screen RIGHT NOW. Run it with ui_probe.bat while the Petitions Desk
is open (a letter, or the "How to check a letter" start screen).

It clicks nothing. The only thing it does with the mouse is scroll the records list, to read it.
It saves  debug/ui_screen.png  (the whole screen as the program captured it)  and
          debug/ui_probe.txt   (what it recognised and read).
Send Claude those two files if anything is read wrong.
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cv2

from shogunsryo import main as M
from shogunsryo.DocCore import DocCore
from shogunsryo.utils.FastReader import FastReader
from shogunsryo.utils.TextExtractor import TextExtractor

LOG: list[str] = []


def out(*a) -> None:
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    LOG.append(s)


def main() -> int:
    delay = int(os.environ.get("PROBE_DELAY", "6") or 0)
    if delay:
        print(f"Switch to Roblox now (fullscreen, with the Petitions Desk open). Reading starts in {delay} seconds.")
        for i in range(delay, 0, -1):
            print(f"  {i:2d} ...", end="\r", flush=True)
            time.sleep(1)
        print(" " * 20)

    ocr = M.build_ocr()
    te = TextExtractor(ocr)
    dc = DocCore(te=te)
    if os.environ.get("OCR_FAST", "0").strip().lower() in ("1", "true", "yes"):
        dc.fast = FastReader.create(te, ocr, getattr(ocr, "device_str", "cpu"))

    Path("debug").mkdir(exist_ok=True)
    cv2.imwrite("debug/ui_screen.png", dc.grab((0, 0, 1920, 1080))[:, :, :3])

    scores = dc.state_scores()
    state = dc.screen_state()
    out(f"Screen recognised as: {state.upper()}   (scores: {', '.join(f'{k} {v:.2f}' for k, v in scores.items())})")
    if state == "start":
        out('This is the "How to check a letter" screen. The bot would click Start here.')
    elif state == "closed":
        out("No Petitions Desk recognised. Open it in the game (or send Claude debug/ui_screen.png).")
    else:
        t0 = time.perf_counter()
        letter = dc.read_letter()
        out(f"\nLetter boxes (read in {time.perf_counter() - t0:.1f}s):")
        for k, v in letter.items():
            out(f"  {k:13} {v!r}")
        t0 = time.perf_counter()
        rec = dc.read_records()
        out(f"\nRecords list (read in {time.perf_counter() - t0:.1f}s, one notch = {dc.px_per_notch if dc.px_per_notch is None else round(dc.px_per_notch)} px):")
        out(f"  meta: {rec.meta}")
        for name, v in rec.villages.items():
            out(f"  {name:20} {v}")
        doc = dc.build_doc(letter, rec)
        out("\nWhat the language model would receive:")
        out(json.dumps(doc, indent=2, ensure_ascii=False))
        missing = dc.missing_fields(doc)
        out(f"\nCould not read: {missing if missing else 'nothing, everything was read'}")
        out(f"Status line: {dc.read_status()}")
    Path("debug/ui_probe.txt").write_text("\n".join(LOG), encoding="utf-8")
    out("\nSaved debug/ui_probe.txt and debug/ui_screen.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
