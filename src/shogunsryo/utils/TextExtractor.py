import cv2
from paddleocr import PaddleOCR
from numpy import ndarray


class TextExtractor:
    def __init__(self, model: PaddleOCR):
        self.model = model

    def extractFromImg(
        self,
        img: ndarray,
        scale: int = 3,
    ) -> str:

        if img.shape[2] == 4:
            img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR) 
        
        h, w = img.shape[:2]
        if max(h, w) < 300:
            img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

        res = self.model.predict(img)
        if not res: return ""

        return " ".join(res[0].json["res"]["rec_texts"])

    def read_lines(self, img: ndarray, scale: int = 2) -> list[dict]:
        """
        OCR with positions. Returns one dict per detected text box:
        {"text", "x1", "y1", "x2", "y2", "cy"} in the coordinates of the image that was passed in.
        The image is enlarged first (small text reads better); positions are scaled back.
        """
        if img.ndim == 3 and img.shape[2] == 4:
            img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
        big = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC) if scale != 1 else img

        res = self.model.predict(big)
        if not res:
            return []
        data = res[0].json["res"]
        texts = data.get("rec_texts") or []
        boxes, polys = data.get("rec_boxes"), data.get("rec_polys")
        lines = []
        for i, t in enumerate(texts):
            if boxes is not None and len(boxes) > i:
                x1, y1, x2, y2 = (float(v) for v in boxes[i])
            elif polys is not None and len(polys) > i:
                xs = [float(p[0]) for p in polys[i]]
                ys = [float(p[1]) for p in polys[i]]
                x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
            else:
                continue
            lines.append({"text": t, "x1": x1 / scale, "y1": y1 / scale, "x2": x2 / scale,
                          "y2": y2 / scale, "cy": (y1 + y2) / 2 / scale})
        return lines
