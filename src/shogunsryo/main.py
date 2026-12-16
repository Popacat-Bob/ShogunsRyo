import os
import sys
import time
from pathlib import Path

# --- Windows setup (the only additions to this file) ---------------------------------------
os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")  # skip a slow start-up check


def _add_nvidia_dll_dirs() -> None:
    """Let PaddlePaddle find the CUDA libraries installed with pip (nvidia-cudnn-cu12 etc.)."""
    if sys.platform != "win32":
        return
    roots = [Path(sys.prefix) / "Lib" / "site-packages"]
    found = [str(d) for r in roots for d in (r / "nvidia").glob("*/bin")]
    for d in found:
        try:
            os.add_dll_directory(d)
        except OSError:
            pass
    if found:
        os.environ["PATH"] = os.pathsep.join(found) + os.pathsep + os.environ.get("PATH", "")


_add_nvidia_dll_dirs()  # must run before paddle is imported

import numpy as np
from paddleocr import PaddleOCR
from google import genai
from pynput.keyboard import KeyCode, Listener as KListener

from shogunsryo.Controller import Controller
from shogunsryo.DocCore import DocCore
from shogunsryo.utils.ProcessControls import PC
from shogunsryo.utils.ScreenCapture import ScreenCapture
from shogunsryo.utils.TextExtractor import TextExtractor
from shogunsryo.utils.FastReader import FastReader
from shogunsryo.utils import Boost
from shogunsryo.DecisionModel import (
    GenAIModel, GroqChatModel, MistralModel, GenAIClient, UnifiedDecisionModel,
)

DEFAULT_INITIAL_PROMPT = """
You receive JSON about ONE letter sent to the Petitions Desk. Decide:
1. Is each of the three "Claims" true?
2. Is the request one that must be referred to the Shogun?

The data: "Letter" has From (the sender village), Intent, Body, and the seal: "Seal Color", "Seal Says It Is From", "Seal Village" (the village whose colour equals the seal colour, or "none") and "Seal Matches Sender". "Meta" has "Signed On" (a day), "Times Written" (0 = never) and "Today". "Villages" lists Color, Ryo (tax paid), Head and Houses for the villages that matter here, in the game's order.

Rules:
- The records settle two claims. The third is about the red words in the letter: check it against Body.
- The JSON is the truth. A claim is TRUE only if the data supports it, FALSE if the data contradicts it.
- The text came from OCR: ignore small typos and fix obvious ones from context.
- Seal claims: use "Seal Village". Ignore capital letters in colour words.
- Do arithmetic carefully. "The next village" is the one listed after the sender in "Villages".
- Judge each claim on its own. A claim is not true just because it sounds plausible.
- refer = true if the request is too big for you: freeing a prisoner, changing the tax rate, punishing a samurai, seeing the Shogun, or any other matter only the Shogun can decide (sentences, borders, appointments, carrying a sword). refer = false for ordinary help: cancelling or reducing one village's tax, repairs, a permit, digging a well.

Reply with ONLY a JSON object: claim1, claim2, claim3, refer (booleans).
"""


SCHEMA = {
    "type": "object",
    "properties": {
        "claim1": {"type": "boolean"},
        "claim2": {"type": "boolean"},
        "claim3": {"type": "boolean"},
        "refer": {"type": "boolean"},
    },
    "required": ["claim1", "claim2", "claim3", "refer"],
}


# A request containing one of these words is "too big for you" and gets Refer (when all 3 claims are true).
# The model also decides this itself ("refer"); either one is enough.
REFER_INTENTS = {
    "prisoner",
    "punish",
    "shogun",
    "tax rate",
    "sentence",
    "boundary",
    "sword",
    "priest",
}


def build_ocr() -> PaddleOCR:
    """
    The author's PaddleOCR settings, unchanged. Only the device is chosen here: the GPU if it
    works, otherwise the CPU. Set OCR_DEVICE=cpu to force the CPU.
    """
    settings = dict(
        lang="en",
        enable_mkldnn=False,
        text_det_box_thresh=0.4,
        text_det_thresh=0.2,
        text_det_unclip_ratio=2.0,
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
    )
    if os.environ.get("OCR_DEVICE", "auto").strip().lower() != "cpu":
        try:
            ocr = PaddleOCR(**settings, device="gpu:0")
            list(ocr.predict(np.full((64, 256, 3), 255, dtype=np.uint8)))  # fails here, not mid-run
            print("INFO: PaddleOCR is running on the GPU")
            ocr.device_str = "gpu:0"
            return ocr
        except Exception as e:
            first = (str(e).strip().splitlines() or [""])[0][:160]
            print(f"WARN: GPU not usable ({type(e).__name__}: {first}); using the CPU")
    ocr = PaddleOCR(**settings, device="cpu")
    print("INFO: PaddleOCR is running on the CPU")
    ocr.device_str = "cpu"
    return ocr


def build_models() -> list:
    """
    The language models. Each has its own free allowance and per-minute limit, so they take turns
    (see UnifiedDecisionModel); when one is rate limited the others carry on and it comes back later.

      GROQ_MODELS     default "openai/gpt-oss-120b,openai/gpt-oss-20b,qwen/qwen3.8-27b"  (all free on Groq,
                      each 200,000 tokens/day and 8,000 tokens/minute, one key)
      GEMINI_MODEL    default "gemini-3.5-flash-lite"
      MISTRAL_MODELS  default "ministral-8b-latest,open-mistral-nemo"  (the two that work on the free plan)
      MODEL_ORDER     default "groq,gemini,mistral" (the order models are listed in, and tried when others fail)
      MODEL_ROTATE    default "all": every model takes turns. A number N makes only the first N take turns and
                      keeps the rest as a safety net (e.g. 4 keeps the two small Mistral models in reserve).

    A model whose API key is missing is skipped.
    """
    groups: dict[str, list] = {"groq": [], "mistral": [], "gemini": []}
    if os.environ.get("GROQ_API_KEY"):
        for name in os.environ.get("GROQ_MODELS", "openai/gpt-oss-120b,openai/gpt-oss-20b,qwen/qwen3.8-27b").split(","):
            if name.strip():
                groups["groq"].append(GroqChatModel(os.environ["GROQ_API_KEY"], name.strip()))
    else:
        print("INFO: no GROQ_API_KEY, so Groq is skipped")
    if os.environ.get("MISTRAL_API_KEY"):
        names = os.environ.get("MISTRAL_MODELS") or os.environ.get("MISTRAL_MODEL") or "ministral-8b-latest,open-mistral-nemo"
        for name in names.split(","):
            if name.strip():
                groups["mistral"].append(MistralModel(os.environ["MISTRAL_API_KEY"], name.strip()))
    else:
        print("INFO: no MISTRAL_API_KEY, so Mistral is skipped")
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        groups["gemini"].append(GenAIModel(client=GenAIClient(),
                                           model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")))
    else:
        print("INFO: no GEMINI_API_KEY, so Gemini is skipped")

    order = [x.strip() for x in os.environ.get("MODEL_ORDER", "groq,gemini,mistral").lower().split(",") if x.strip()]
    for g in groups:  # anything not mentioned goes last
        if g not in order:
            order.append(g)
    models = [m for g in order for m in groups.get(g, [])]
    if not models:
        sys.exit("ERROR: no API keys found. Put GEMINI_API_KEY, GROQ_API_KEY and/or MISTRAL_API_KEY in the .env file.")

    for m in models:
        m.setSystemRules(prompt=DEFAULT_INITIAL_PROMPT, schema=SCHEMA)
    print("INFO: Models: " + "  |  ".join(m.model for m in models))
    return models


def rotation_size(n_models: int) -> int:
    """MODEL_ROTATE: 'all' (default) or a number."""
    v = (os.environ.get("MODEL_ROTATE") or "all").strip().lower()
    if v == "all":
        return n_models
    try:
        return max(1, min(int(v), n_models))
    except ValueError:
        return n_models


def main():
    # Keep Windows from slowing this program down while the game is in front (BOOST=0 turns it off)
    if os.environ.get("BOOST", "1").strip().lower() not in ("0", "false", "no"):
        print("INFO: Boost:", Boost.apply())

    ocr = build_ocr()
    te = TextExtractor(ocr)
    dc = DocCore(te=te)

    # Batched reading of the one-line boxes (OCR_FAST=1, on in run.bat). See utils/FastReader.py.
    if os.environ.get("OCR_FAST", "0").strip().lower() in ("1", "true", "yes"):
        dc.fast = FastReader.create(te, ocr, getattr(ocr, "device_str", "cpu"))

    models = build_models()
    umoz = UnifiedDecisionModel(models=models, rotate=rotation_size(len(models)))
    print(f"INFO: the first {umoz.rotate} of {len(models)} models take turns")

    control = Controller(
        dc=dc,
        pc=PC(),
        umo = umoz,
        refer_intents=REFER_INTENTS,
    )

    def on_p(key):
        if getattr(key, "char", None) == "p":
            control.toggle_enabled()
            print(f"Toggled {'On' if control.enabled else 'Off'}")

    listener = KListener(
        on_press=on_p
    )

    listener.start()
    while True:
        control.loop()

if __name__ == "__main__": main()
