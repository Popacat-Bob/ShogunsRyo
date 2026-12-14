import cv2
from numpy import ndarray
from rapidocr import RapidOCR


class TextExtractor:
    def __init__(self, model: RapidOCR):
        self.model = model

    @staticmethod
    def _prep(img: ndarray, scale: int, pad: int = 25) -> ndarray:
        if img.shape[2] == 4:
            img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)

        h, w = img.shape[:2]
        if scale > 1 and max(h, w) < 300:
            img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

        # RapidOCR's detector returns nothing when text touches the image edge,
        # which happens on tight crops like the verify frame. Add a border.
        return cv2.copyMakeBorder(img, pad, pad, pad, pad, cv2.BORDER_REPLICATE)

    def extractFromImg(self, img: ndarray, scale: int = 3) -> str:
        res = self.model(self._prep(img, scale))
        txts = getattr(res, "txts", None) or ()
        return "\n".join(t.strip() for t in txts if t and t.strip())

    def extractManyFromImgs(self, imgs: list[ndarray], scale: int = 3) -> list[str]:
        """RapidOCR takes one image per call, so this just loops. It keeps the
        interface DocCore already uses, with output formatted like extractFromImg."""
        return [self.extractFromImg(i, scale) for i in imgs]
