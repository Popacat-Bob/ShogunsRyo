# ShogunsRyo on Windows: the "Petitions Desk" version (game 2.13.1, dark title bar)

This is the project updated for the new game screen. What changed and why:

## The new screen
| Old UI | New UI (Petitions Desk) | What the program does now |
|---|---|---|
| Title "LETTERS", a Start button at one spot | Dialog "Petitions Desk" (white title on a dark bar); a separate "How to check a letter" screen with a dark **Start** button | Recognises which screen is showing from the title picture **and** brightness checks (dark title bar = letter; dark Start button = start screen), so a restyled title alone can't break it. Start is clicked **only** on the start screen, because Start sits exactly where **Refer** is on a letter. |
| Colours were dots (pixels sampled) | Colours are **words** ("Red", "Green seal, from the head of Farmers Bay") | Colours are read as text. `Seal Village` is the village whose colour word matches the seal. |
| Records: fixed crops | A scrolling list with boxed rows and "head:" lines | Scrolls and reads page by page, parses the text rows. The size of one wheel notch is measured, so any scroll speed works; it stops at the bottom. |
| Next letter after a fixed 6 s | "The next letter comes when this one's time is up"; no "Letter N" label any more | After answering it waits until a *different* letter shows (a small picture of the From/intent lines + seal caption, which don't change when the letter is stamped). |
| Refer list of exact request texts | Request wording changed | Refer if the request contains a keyword (`REFER_INTENTS` in `main.py`) **or** the model says so (new `refer` answer). |

All positions are in `config/defaults.toml` (1920x1080 pixels; other resolutions are scaled by `Scale.py`).

## Tools
* `ui_probe.bat`: shows what the program sees right now (recognised screen, every text box, the parsed records, the data the model would get) and saves `debug/ui_screen.png` + `debug/ui_probe.txt`. Clicks nothing.
* `check_models.bat`: tests every language model on a letter with a known answer.
* `check_gpu.bat`, `fix_opencv.bat`, `fix_permissions.bat`: as before.

## Logs (`src/shogunsryo/log/`)
* `rounds.jsonl`: one line per letter (claims, answers, verdict, status line, anything unreadable, timings).
* `last_letter.png` and `last_result.png`: pictures of the dialog before and after answering the latest letter. After a wrong answer, press **P** and keep these two.

## Tokens and models
* Models: `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b` (all three on your one Groq key, each with its own free
  200,000 tokens/day and **8,000 tokens/minute**), `gemini-3.5-flash-lite`, and Mistral `ministral-8b-latest`, `open-mistral-nemo`.
* They **take turns** (`MODEL_ROTATE=all`), so every key is used and no single model's per-minute limit is hit; one that is
  rate limited rests (using the server's own "retry after") while the others carry on.
* Every letter prints `MODEL: <which one answered> | tokens in/out | session total`, and after the game's result
  `SCORE (right verdicts per model): ...`, so you can see which model is accurate and drop the weak ones (`MODEL_ORDER`,
  `GROQ_MODELS`, `MISTRAL_MODELS`, or `MODEL_ROTATE=4` to keep the small Mistral models as a reserve only).
* Fewer tokens per letter: compact JSON, a shorter prompt, only the villages that can matter (sender, its two neighbours in the
  list, the seal's village, villages named in the claims; `SEND_ALL_VILLAGES=1` sends all) and `GROQ_REASONING=low`.
* Groq's Qwen is asked for plain JSON (not a strict schema) with thinking off (`GROQ_QWEN_THINKING=1` leaves it on).

## Settings (set in run.bat)
`MOUSE_SPEED`, `OCR_DEVICE`, `OCR_FAST`, `BOOST`, `RECORDS_SCROLL_STEP`, `GROQ_REASONING`, `MODEL_ROTATE`, `SEND_ALL_VILLAGES`, plus the model
settings: `MODEL_ORDER`, `GROQ_MODELS`, `MISTRAL_MODELS`, `GEMINI_MODEL`.

## Unchanged from the earlier Windows version
Mouse/keyboard layer (`ProcessControls.py`), screen scaling, GPU setup, Boost, model fallback with cooldowns,
the Groq/Gemini/Mistral models and keys (`.env`).

## The GUI (`run_gui.bat`)
Double-click `run_gui.bat` (it asks for administrator rights). Run `uv sync` once first: the window needs `customtkinter`.

* **Run tab:** Start / Stop (replaces the P key), the live colour-coded log, what it is doing right now (Reading / AI thinking / Clicking),
  and the options *Dry run*, *Confirm before click*, *Safe mode* and the *Watchdog* limit.
* **Config tab:** API keys (Show/Hide and Test key; saved to `.env`), the settings (mouse speed, OCR device, fast OCR, Boost,
  Groq reasoning, how many models take turns) and *Force 1920x1080* (restored on Stop and on exit; if the program crashes it offers to restore on the next start).
* **Coordinates tab:** every box and click point of `defaults.toml`, editable. *Outline* / *Test click* draw where it is on your screen.
* **Debug tab:** *Draw a box on screen* (shows what the OCR reads there and copies the coordinates), test-click outlines, the integrity check,
  and *Copy error report*.
* **History tab:** every earlier run (questions answered, models used, success rate).
* **Safe mode:** the first run after you change a setting or a coordinate is a dry run. After one clean dry run, the next run is live.
* **Watchdog:** if reading the screen or waiting for the AI takes longer than the limit, the run is stopped safely.
* **Bounds check:** a click whose target is outside the screen is refused.
* **Sessions:** `sessions/<time>/` mirrors the log and every screenshot as it happens (a crash loses nothing); when you stop, the folder is zipped into `backups/`.
