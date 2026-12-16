"""Looking at what the bot looks at: grab a box from the screen and read it with the OCR."""
from __future__ import annotations

import threading

import numpy as np


def ref_to_screen(box, sx: float, sy: float) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    return round(x0 * sx), round(y0 * sy), round(x1 * sx), round(y1 * sy)


def screen_to_ref(box, sx: float, sy: float) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    return round(x0 / sx), round(y0 / sy), round(x1 / sx), round(y1 / sy)


def grab_screen(box):
    """A PIL image of a screen rectangle (screen pixels). Uses its own capture object, so any thread may call it."""
    import mss
    from PIL import Image
    x0, y0, x1, y1 = box
    with mss.mss() as sct:
        shot = sct.grab({"left": x0, "top": y0, "width": max(1, x1 - x0), "height": max(1, y1 - y0)})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


class OcrService:
    """Reads text from a picture with the same OCR the bot uses. Built on first use (it takes a while to load)."""

    def __init__(self):
        self._te = None
        self._lock = threading.Lock()

    def use_existing(self, te) -> None:
        self._te = te

    @property
    def ready(self) -> bool:
        return self._te is not None

    def _build(self):
        from shogunsryo.main import build_ocr
        from shogunsryo.utils.TextExtractor import TextExtractor
        return TextExtractor(build_ocr())

    def text_extractor(self):
        """The reader the bot uses (built on first use)."""
        with self._lock:
            if self._te is None:
                self._te = self._build()
            return self._te

    def read(self, pil_image) -> str:
        with self._lock:
            if self._te is None:
                self._te = self._build()
            bgr = np.array(pil_image.convert("RGB"))[:, :, ::-1].copy()
            return self._te.extractFromImg(bgr).strip()
