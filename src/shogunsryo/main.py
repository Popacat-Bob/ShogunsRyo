import time
import logging
import os

from rapidocr import RapidOCR
from google import genai
from pynput.keyboard import KeyCode, Listener as KListener

from shogunsryo.Controller import Controller
from shogunsryo.DocCore import DocCore
from shogunsryo.utils.ProcessControls import PC
from shogunsryo.utils.ScreenCapture import ScreenCapture
from shogunsryo.utils.TextExtractor import TextExtractor
from shogunsryo.DecisionModel import GenAIModel, GroqModel, GenAIClient, GroqClient, UnifiedDecisionModel


logging.basicConfig(level=logging.INFO)

REFER_INTENTS = {
    "wants a samurai punished",
    "wants a death sentence lifted",
    "wants to visit the shogun",
    "wants to speak to the shogun",
    "wants the tax rate changed",
    "wants a prisoner set free",
    "wants a domain boundary restored",
    "wants leave to carry a sword",
    "wants a priest appointed to the temple",
}

_REFER_LIST = "\n".join(f'- "{i}"' for i in sorted(REFER_INTENTS))

DEFAULT_INITIAL_PROMPT = f"""
After this message you will only receive JSON data produced by OCR on game screenshots.

The JSON has four keys:
- "narrative": OCR lines of the letter: the sender ("From ..."), the intent (e.g. "Wants ..."), the body, and the seal color ("<Color> seal, from the head of ...").
- "meta": OCR lines with "This letter Signed on day N", "Times they wrote before N" and "Today is day N".
- "domains": already parsed per domain, as {{name: {{"seal_color", "ryo", "head", "houses"}}}}. Trust this structure. Do NOT re-pair or re-order its values. A domain missing from here was not visible, so rely on the narrative or meta for claims about it if possible.
- "questions": the three claims to verify, in order.

Verify each claim in "questions" independently, using only the JSON.

IMPORTANT:
- Treat the JSON as the source of truth. Do not assume a claim is true because it sounds plausible.
- The text is OCR output, so correct obvious OCR errors using context (e.g. "day o" means "day 0", a stray lone digit or letter is noise, names may be slightly misspelled). Do not interpret OCR mistakes literally when the intended value is obvious.
- Claims about the letter's content (days of seed, road width, amounts, etc.) are checked against the "narrative" body.
- Claims about a domain's head, houses, ryo or seal color are checked against that domain's entry in "domains". Match the domain by name, ignoring a leading "The" and small OCR errors.
- "Times they wrote before" is how many times the sender has written during the current season, before this letter. 0 means they have NOT written this season.
- "Signed on" is the day the letter was signed and "Today is" is the current day. Compare them for claims about timing.
- Perform arithmetic explicitly. For "X more than Y", calculate the difference from the relevant numbers.
- For seal claims, the letter's seal color is in "narrative". A seal belongs to a domain if its color matches that domain's "seal_color" (correcting OCR errors).
- If a claim names a thing that cannot be found in the JSON at all, treat the claim as false.

Then decide the verdict:
1. If ANY claim is false, the verdict is "REJECT".
2. Otherwise, find the letter's intent in "narrative" (the "Wants ..." line, which may contain OCR errors or truncation). If it matches one of these intents, the verdict is "REFER":
{_REFER_LIST}
3. Otherwise, the verdict is "ACCEPT".

Send ONLY a JSON object with the keys claim1, claim2, claim3 (Booleans, one per claim in order) and verdict (one of "ACCEPT", "REJECT", "REFER").

Do not include any explanation, markdown, code fences, or additional text.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "claim1": {"type": "boolean"},
        "claim2": {"type": "boolean"},
        "claim3": {"type": "boolean"},
        "verdict": {"type": "string", "enum": ["ACCEPT", "REJECT", "REFER"]},
    },
    "required": ["claim1", "claim2", "claim3", "verdict"],
}

GROQ_MODEL_IDS = [
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "moonshotai/kimi-k2-instruct-0905",
    "qwen/qwen3-32b",
    "llama-3.3-70b-versatile",
]

def build_te() -> TextExtractor:
    # Settings mirror your old PaddleOCR thresholds. The parameter names are from
    # memory and vary between RapidOCR versions, so fall back to defaults if rejected.
    try:
        engine = RapidOCR(params={
            "Det.thresh": 0.2,
            "Det.box_thresh": 0.4,
            "Det.unclip_ratio": 2.0,
            "Global.text_score": 0.3,   # drop only very low-confidence text
            "Global.use_cls": False,    # same as use_textline_orientation=False
        })
    except Exception as e:
        print(f"WARN: RapidOCR rejected custom params ({e!r}), using defaults")
        engine = RapidOCR()
    return TextExtractor(engine)


def build_umo() -> UnifiedDecisionModel:
    groq_client = GroqClient()  # one shared client for all Groq models
    groq_models = [GroqModel(client=groq_client, model=m) for m in GROQ_MODEL_IDS]
    genai_model = GenAIModel(client=GenAIClient(), model="gemini-3.5-flash-lite")

    all_models = [*groq_models, genai_model]
    for model in all_models:
        model.setSystemRules(prompt=DEFAULT_INITIAL_PROMPT, schema=SCHEMA)

    return UnifiedDecisionModel(models=all_models)


def main():
    from shogunsryo.Gui import run
    run(build_te, build_umo)


if __name__ == "__main__":
    main()
