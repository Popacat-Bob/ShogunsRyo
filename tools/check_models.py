"""
Tries every language model you have a key for on one small test letter with a KNOWN answer,
and shows what each one said, how long it took, and any error. Run it with check_models.bat.

The test letter's claims are: TRUE (the body says so), TRUE (signed on day 1), FALSE (Farmers Bay paid
189 Ryo, the claim says 100). The request (freeing a prisoner) must be referred. So a correct model
answers [True, True, False] and refer = True.
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from shogunsryo import main as M
from shogunsryo.DecisionModel import MistralHTTPError, MistralModel

LETTER = {
    "Meta": {"Signed On": 1, "Times Written": 0, "Today": 0},
    "Letter": {
        "From": "Farmers Bay",
        "Intent": "Wants a prisoner set free",
        "Body": "My brother has been locked up for 38 days over a horse he never touched. "
                "3 neighbours saw him somewhere else that night.",
        "Seal Color": "green",
        "Seal Says It Is From": "Farmers Bay",
        "Seal Village": "Farmers Bay",
        "Seal Matches Sender": True,
    },
    "Villages": {
        "Shisato Street": {"Color": "red", "Ryo": 160, "Head": "Haru", "Houses": 38},
        "Kotobe Street": {"Color": "blue", "Ryo": 121, "Head": "Sadao", "Houses": 38},
        "Farmers Bay": {"Color": "green", "Ryo": 189, "Head": "Tome", "Houses": 79},
        "The Market": {"Color": "orange", "Ryo": 233, "Head": "Hanzo", "Houses": 74},
        "The Western Village": {"Color": "purple", "Ryo": 44, "Head": "Ochiyo", "Houses": 36},
        "The River Hamlet": {"Color": "yellow", "Ryo": 38, "Head": "Kichi", "Houses": 32},
    },
    "Claims": [
        "3 neighbours saw him somewhere else that night.",
        "This letter was signed on day 1.",
        "Farmers Bay paid 100 Ryo in tax.",
    ],
}
EXPECTED = [True, True, False]   # the body says it; signed on day 1; Farmers Bay paid 189, not 100
EXPECTED_REFER = True             # freeing a prisoner is too big for you


def main() -> int:
    models = M.build_models()
    print()
    right = 0
    failed: dict[str, Exception] = {}
    for m in models:
        t0 = time.perf_counter()
        try:
            reply = json.loads(m.request(LETTER))
            got = [reply["claim1"], reply["claim2"], reply["claim3"]]
            refer = bool(reply.get("refer", False))
            ok = got == EXPECTED and refer == EXPECTED_REFER
            right += ok
            print(f"{m.model:28} {time.perf_counter() - t0:5.1f}s  answered {got}, refer={refer}  "
                  f"{'CORRECT' if ok else 'WRONG (expected ' + str(EXPECTED) + ', refer=' + str(EXPECTED_REFER) + ')'}")
            notes = getattr(m, "last_notes", "")
            if notes:
                print(f"{'':28} notes: {notes}")
            limits = getattr(m, "last_headers", {})
            if limits:
                print(f"{'':28} limits reported by the server: {limits}")
        except Exception as e:
            failed[m.model] = e
            print(f"{m.model:28} {time.perf_counter() - t0:5.1f}s  FAILED: {type(e).__name__}: {str(e)[:600]}")
    print(f"\n{right} of {len(models)} models answered correctly. (One letter is a small test; a wrong answer isn't proof a model is bad.)")

    # Mistral said "rate limited" straight away: see whether other Mistral models have their own allowance
    mistral = next((m for m in models if isinstance(m, MistralModel)), None)
    err = failed.get(mistral.model) if mistral else None
    if mistral and isinstance(err, MistralHTTPError) and err.status_code == 429:
        print("\nMistral refused the first request as rate limited. Trying other Mistral models one by one")
        print("(each can have its own limit; pausing between them so we don't trip a 1-per-second limit):")
        for name in ("ministral-8b-latest", "open-mistral-nemo", "ministral-3b-latest", "mistral-small-latest"):
            time.sleep(1.5)
            alt = MistralModel(mistral._key, name, notes=mistral._notes)
            alt._system, alt._schema = mistral._system, mistral._schema
            t0 = time.perf_counter()
            try:
                reply = json.loads(alt.request(LETTER))
                got = [reply["claim1"], reply["claim2"], reply["claim3"]]
                ok = got == EXPECTED and bool(reply.get("refer", False)) == EXPECTED_REFER
                print(f"  {name:26} {time.perf_counter() - t0:5.1f}s  worked, answered {got}  {'CORRECT' if ok else 'WRONG'}")
            except Exception as e:
                print(f"  {name:26} {time.perf_counter() - t0:5.1f}s  FAILED: {type(e).__name__}: {str(e)[:300]}")
        print("\nIf one of those worked, put   MISTRAL_MODEL=<that name>   in your .env file.")
        print("If all say rate limited, open console.mistral.ai > Limits and check the numbers for your workspace.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
