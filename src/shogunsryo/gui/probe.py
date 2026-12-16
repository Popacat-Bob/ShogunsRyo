"""'Read the screen now': what the bot recognises and reads from the screen this very moment (nothing is clicked)."""
from __future__ import annotations

import json
from pathlib import Path


def probe_screen(te, debug_dir: Path, fast: bool = False) -> str:
    import cv2

    from shogunsryo.DocCore import DocCore
    from shogunsryo.utils import Scale

    Scale.refresh(quiet=True)
    dc = DocCore(te=te)
    if fast:
        from shogunsryo.utils.FastReader import FastReader
        dc.fast = FastReader.create(te, te.model, getattr(te.model, "device_str", "cpu"))
    out: list[str] = []
    out.append(f"Screen {Scale.SCREEN_W}x{Scale.SCREEN_H}  (scale x{Scale.SX:.3f}, y{Scale.SY:.3f})"
               + ("" if (Scale.SCREEN_W, Scale.SCREEN_H) == (1920, 1080) else "   <-- NOT 1920x1080: the layout will be off"))
    scores = dc.state_scores()
    state = dc.screen_state()
    out.append(f"Screen recognised as: {state.upper()}   (" + ", ".join(f"{k} {v:.2f}" for k, v in scores.items()) + ")")
    out.append("   a letter needs: title match >= 0.60 and banner brightness < 110")
    debug_dir = Path(debug_dir)
    debug_dir.mkdir(parents=True, exist_ok=True)
    try:
        cv2.imwrite(str(debug_dir / "ui_screen.png"), dc.grab((0, 0, 1920, 1080))[:, :, :3])
        out.append(f"(saved the screen as {debug_dir / 'ui_screen.png'})")
    except Exception as e:
        out.append(f"(could not save the screen picture: {e})")

    if state == "letter":
        letter = dc.read_letter()
        out.append("\nLetter boxes:")
        out += [f"  {k:13} {v!r}" for k, v in letter.items()]
        rec = dc.read_records()
        out.append("\nRecords list:")
        out.append(f"  meta: {rec.meta}")
        out += [f"  {name:20} {v}" for name, v in rec.villages.items()]
        doc = dc.build_doc(letter, rec)
        missing = dc.missing_fields(doc)
        out.append(f"\nCould not read: {missing if missing else 'nothing, everything was read'}")
        out.append("\nWhat the language model would receive:\n" + json.dumps(doc, indent=1, ensure_ascii=False))
    elif state == "closed":
        out.append("\nThe Petitions Desk is not recognised. Open it in the game (fullscreen, 1920x1080) and try again.")
    text = "\n".join(out)
    (debug_dir / "ui_probe.txt").write_text(text, encoding="utf-8")
    return text
