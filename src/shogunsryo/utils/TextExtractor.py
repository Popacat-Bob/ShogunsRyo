import cv2
from paddleocr import PaddleOCR
from numpy import ndarray


class TextExtractor:
    def __init__(self, model: PaddleOCR):
        self.model = model

    @staticmethod
    def _prep(img: ndarray, scale: int) -> ndarray:
        if img.shape[2] == 4:
            img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)

        h, w = img.shape[:2]
        if scale > 1 and max(h, w) < 300:
            img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        return img

    @staticmethod
    def _join(res) -> str:
        return "\n".join(
            t.strip() for t in res.json["res"]["rec_texts"] if t.strip()
        )

    def extractFromImg(self, img: ndarray, scale: int = 3) -> str:
        res = self.model.predict(self._prep(img, scale))
        if not res:
            return ""
        return self._join(res[0])

    def extractManyFromImgs(self, imgs: list[ndarray], scale: int = 3) -> list[str]:
        """OCR several images in one predict() call. Returns one string per image,
        in the same order, formatted exactly like extractFromImg."""
        if not imgs:
            return []

        prepped = [self._prep(i, scale) for i in imgs]
        res = self.model.predict(prepped)

        # If the result count doesn't match, don't guess which is which: fall back.
        if not res or len(res) != len(prepped):
            return [self.extractFromImg(i, scale) for i in imgs]

        return [self._join(r) for r in res]
