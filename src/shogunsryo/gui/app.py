import atexit
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path

import customtkinter as ctk
import tkinter as tk
from tkinter import messagebox

from shogunsryo.gui import coords, envfile, integrity, keytest, overlay, preview, probe, report
from shogunsryo.gui import session as sessmod
from shogunsryo.gui import state as statemod
from shogunsryo.gui.logcolor import COLORS, classify
from shogunsryo.gui.run_worker import RunOptions, RunWorker

# Ensure we can find the root folder for .env and defaults.toml
# __file__ is src/shogunsryo/gui/app.py -> parents[3] is project root
PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULTS_TOML = Path(__file__).resolve().parents[1] / "config" / "defaults.toml"
ENV_PATH = PROJECT_ROOT / ".env"
SESSIONS = PROJECT_ROOT / "sessions"
BACKUPS = PROJECT_ROOT / "backups"
STUCK_STOP_SECONDS = 20          # how long to wait for the engine to stop before giving up on it
MAX_LOG_LINES = 3000             # the log pane stays light: above this the oldest lines are dropped
TRIM_LINES = 500

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

PHASE_COLORS = {"Idle": "#8b949e", "Waiting": "#d0d7de", "Reading the screen": COLORS["reading"],
                "Reading the result": COLORS["reading"], "AI thinking": COLORS["ai"], "Clicking": COLORS["click"]}


def _open_folder(path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(str(path))                       # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:
        pass


def _roblox_running() -> bool:
    try:
        import psutil
        return any("roblox" in (p.info["name"] or "").lower() for p in psutil.process_iter(["name"]))
    except Exception:
        return False


class ShogunsRyoGUI(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("ShogunsRyo Controller")
        self.geometry("1100x780")

        # State
        self.is_running = False
        self.stop_event = threading.Event()
        self.log_queue = queue.Queue()
        self.ui_queue = queue.Queue()
        self.worker = None
        self.log_lines = deque(maxlen=500)
        self.last_trace = ""
        self._closing = False
        self._forced_finish = False
        self._stop_started = 0.0
        self._run_hash = ""
        self._preview_img = None
        self._coords_built = False

        # Modules
        self.gui_state = statemod.GuiState(PROJECT_ROOT / ".gui_state.json")
        envfile.apply_to_environ(ENV_PATH)
        self.display_mgr = self._make_display_manager()
        self.ocr = preview.OcrService()

        self._build_ui()
        self._check_crash_recovery()
        self._recover_sessions()
        atexit.register(self._restore_display_quietly)

        # Handle closing the window properly
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        # Start polling
        self.after(100, self._poll_queues)

    # ======================================================================================
    # building the window
    # ======================================================================================
    def _make_display_manager(self):
        try:
            from shogunsryo.gui.display import DisplayManager
            return DisplayManager(PROJECT_ROOT)
        except Exception:                      # not Windows
            return None

    def _build_ui(self):
        # Grid layout
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # Tabs
        self.tabview = ctk.CTkTabview(self, command=self._on_tab)
        self.tabview.grid(row=0, column=0, padx=10, pady=(10, 0), sticky="nsew")

        self.tab_run = self.tabview.add("Run")
        self.tab_config = self.tabview.add("Config")
        self.tab_coords = self.tabview.add("Coordinates")
        self.tab_debug = self.tabview.add("Debug")
        self.tab_history = self.tabview.add("History")

        self._build_run_tab()
        self._build_config_tab()
        self._build_coords_tab()
        self._build_debug_tab()
        self._build_history_tab()

        # Bottom Bar (Controls & Status)
        self.bottom_frame = ctk.CTkFrame(self)
        self.bottom_frame.grid(row=1, column=0, padx=10, pady=10, sticky="ew")

        self.btn_start = ctk.CTkButton(self.bottom_frame, text="▶ START", fg_color="green", width=120, command=self.start_run)
        self.btn_start.pack(side="left", padx=10, pady=10)

        self.btn_stop = ctk.CTkButton(self.bottom_frame, text="⏹ STOP", fg_color="red", width=120, state="disabled", command=self.stop_run)
        self.btn_stop.pack(side="left", padx=10, pady=10)

        self.lbl_status = ctk.CTkLabel(self.bottom_frame, text="Status: Idle", font=("Arial", 14, "bold"))
        self.lbl_status.pack(side="left", padx=20)

        ctk.CTkButton(self.bottom_frame, text="Copy error report", width=150, command=self._copy_error_report).pack(side="right", padx=10)

    # ---- Run tab ------------------------------------------------------------------------
    def _build_run_tab(self):
        self.tab_run.grid_columnconfigure(0, weight=1)
        self.tab_run.grid_rowconfigure(2, weight=1)

        top = ctk.CTkFrame(self.tab_run)
        top.grid(row=0, column=0, padx=10, pady=(10, 0), sticky="ew")
        ctk.CTkLabel(top, text="Now:", font=("Arial", 14)).pack(side="left", padx=(10, 4), pady=8)
        self.lbl_phase = ctk.CTkLabel(top, text="Idle", font=("Arial", 16, "bold"), text_color=PHASE_COLORS["Idle"])
        self.lbl_phase.pack(side="left", padx=4)
        self.lbl_mode = ctk.CTkLabel(top, text="", font=("Arial", 13, "bold"), text_color="orange")
        self.lbl_mode.pack(side="left", padx=16)
        self.lbl_stats = ctk.CTkLabel(top, text="", font=("Arial", 13))
        self.lbl_stats.pack(side="right", padx=10)

        opts = ctk.CTkFrame(self.tab_run)
        opts.grid(row=1, column=0, padx=10, pady=8, sticky="ew")
        self.var_dry = ctk.BooleanVar(value=bool(self.gui_state["dry_run"]))
        self.var_confirm = ctk.BooleanVar(value=bool(self.gui_state["confirm"]))
        self.var_safe = ctk.BooleanVar(value=bool(self.gui_state["safe_mode"]))
        ctk.CTkCheckBox(opts, text="Dry run (outline the clicks, don't click)", variable=self.var_dry, command=self._save_choices).pack(side="left", padx=10, pady=8)
        ctk.CTkCheckBox(opts, text="Confirm before click", variable=self.var_confirm, command=self._save_choices).pack(side="left", padx=10)
        ctk.CTkCheckBox(opts, text="Safe mode (dry run first after a config change)", variable=self.var_safe, command=self._save_choices).pack(side="left", padx=10)
        ctk.CTkLabel(opts, text="Watchdog (s, 0 = off):").pack(side="left", padx=(20, 4))
        self.ent_watchdog = ctk.CTkEntry(opts, width=50)
        self.ent_watchdog.insert(0, str(self.gui_state["watchdog_seconds"]))
        self.ent_watchdog.pack(side="left")

        self.txt_log = ctk.CTkTextbox(self.tab_run, font=("Consolas", 12))
        self.txt_log.grid(row=2, column=0, padx=10, pady=10, sticky="nsew")
        for tag, color in COLORS.items():
            self.txt_log.tag_config(tag, foreground=color)
        self.txt_log.configure(state="disabled")

    # ---- Config tab ---------------------------------------------------------------------
    def _build_config_tab(self):
        body = ctk.CTkScrollableFrame(self.tab_config)
        body.pack(fill="both", expand=True, padx=6, pady=6)
        env = envfile.load(ENV_PATH)

        # API keys
        frame = ctk.CTkFrame(body)
        frame.pack(fill="x", padx=10, pady=8)
        ctk.CTkLabel(frame, text="API Keys (saved to .env)", font=("Arial", 16, "bold")).pack(anchor="w", padx=10, pady=5)
        self.key_entries: dict[str, ctk.CTkEntry] = {}
        for env_name, label, provider in envfile.API_KEYS:
            row = ctk.CTkFrame(frame)
            row.pack(fill="x", padx=10, pady=3)
            ctk.CTkLabel(row, text=label, width=70, anchor="w").pack(side="left", padx=6)
            entry = ctk.CTkEntry(row, width=380, show="*")
            entry.insert(0, env.get(env_name, ""))
            entry.pack(side="left", padx=6)
            self.key_entries[env_name] = entry
            result = ctk.CTkLabel(row, text="", anchor="w", width=300)
            show_btn = ctk.CTkButton(row, text="Show", width=60)
            show_btn.configure(command=lambda e=entry, b=show_btn: self._toggle_show(e, b))
            show_btn.pack(side="left", padx=4)
            ctk.CTkButton(row, text="Test key", width=80, command=lambda p=provider, e=entry, r=result: self._test_key(p, e, r)).pack(side="left", padx=4)
            result.pack(side="left", padx=6)

        # Environment toggles
        frame = ctk.CTkFrame(body)
        frame.pack(fill="x", padx=10, pady=8)
        ctk.CTkLabel(frame, text="Settings", font=("Arial", 16, "bold")).pack(anchor="w", padx=10, pady=5)
        self.setting_vars: dict[str, tk.Variable] = {}
        for s in envfile.SETTINGS:
            row = ctk.CTkFrame(frame)
            row.pack(fill="x", padx=10, pady=3)
            value = env.get(s["name"], s["default"])
            if s["kind"] == "bool":
                var = ctk.BooleanVar(value=value.strip().lower() in ("1", "true", "yes"))
                ctk.CTkCheckBox(row, text=s["label"], variable=var, width=330).pack(side="left", padx=6)
            else:
                var = ctk.StringVar(value=value if value in s["choices"] else s["default"])
                ctk.CTkLabel(row, text=s["label"], width=330, anchor="w").pack(side="left", padx=6)
                ctk.CTkOptionMenu(row, values=s["choices"], variable=var, width=110).pack(side="left", padx=6)
            self.setting_vars[s["name"]] = var
            note = s["help"] + ("  (takes effect after restarting this program)" if s["restart"] else "")
            ctk.CTkLabel(row, text=note, anchor="w", text_color="#8b949e").pack(side="left", padx=10)
        ctk.CTkButton(frame, text="Save keys + settings to .env", width=220, command=self._save_config).pack(anchor="w", padx=10, pady=10)

        # Display
        frame = ctk.CTkFrame(body)
        frame.pack(fill="x", padx=10, pady=8)
        ctk.CTkLabel(frame, text="Display Settings", font=("Arial", 16, "bold")).pack(anchor="w", padx=10, pady=5)
        self.var_force = ctk.BooleanVar(value=bool(self.gui_state["force_display"]))
        ctk.CTkCheckBox(frame, text="Force 1920x1080 on Start (restores on Stop / exit)", variable=self.var_force, command=self._save_choices).pack(anchor="w", padx=10, pady=5)
        btns = ctk.CTkFrame(frame)
        btns.pack(anchor="w", padx=10, pady=8)
        ctk.CTkButton(btns, text="Apply Display Now", command=self._manual_apply_display, width=150).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btns, text="Restore Display Now", command=self._manual_restore_display, width=150).pack(side="left")

    # ---- Coordinates tab ----------------------------------------------------------------
    def _build_coords_tab(self):
        top = ctk.CTkFrame(self.tab_coords)
        top.pack(fill="x", padx=10, pady=(10, 4))
        ctk.CTkLabel(top, text="Click points and OCR boxes (1920x1080 reference pixels, from defaults.toml)").pack(side="left", padx=8, pady=6)
        ctk.CTkButton(top, text="Reset to shipped values", width=170, command=self._coords_reset).pack(side="right", padx=4)
        ctk.CTkButton(top, text="Reload", width=80, command=self._coords_reload).pack(side="right", padx=4)
        ctk.CTkButton(top, text="Save", width=80, fg_color="green", command=self._coords_save).pack(side="right", padx=4)
        ctk.CTkButton(top, text="Outline ALL click points", width=170, command=self._highlight_all_points).pack(side="right", padx=4)
        self.coords_body = ctk.CTkScrollableFrame(self.tab_coords)
        self.coords_body.pack(fill="both", expand=True, padx=10, pady=6)
        self.coord_entries: dict[str, dict[str, list]] = {"Boxes": {}, "Points": {}}
        ctk.CTkLabel(self.coords_body, text="Loading the coordinates...", text_color="#8b949e").pack(padx=10, pady=10)

    def _on_tab(self):
        """The coordinates tab has ~130 widgets: build it the first time it is opened, not at start-up."""
        if self.tabview.get() == "Coordinates" and not self._coords_built:
            self._coords_fill()

    def _coords_fill(self):
        self._coords_built = True
        for child in list(self.coords_body.winfo_children()):
            child.destroy()
        self.coord_entries = {"Boxes": {}, "Points": {}}
        try:
            data = coords.load(DEFAULTS_TOML)
        except Exception as e:
            ctk.CTkLabel(self.coords_body, text=f"Could not read defaults.toml: {e}", text_color="#ff6b6b").pack(padx=10, pady=10)
            return
        for section, hint in (("Boxes", "x0, y0, x1, y1"), ("Points", "x, y (or a list / single number)")):
            ctk.CTkLabel(self.coords_body, text=f"{section}   ({hint})", font=("Arial", 15, "bold")).pack(anchor="w", padx=8, pady=(10, 2))
            for key, value in data.get(section, {}).items():
                row = ctk.CTkFrame(self.coords_body)
                row.pack(fill="x", padx=8, pady=2)
                ctk.CTkLabel(row, text=key, width=130, anchor="w").pack(side="left", padx=6)
                vals = value if isinstance(value, list) else [value]
                entries = []
                for v in vals:
                    e = ctk.CTkEntry(row, width=64)
                    e.insert(0, str(v))
                    e.pack(side="left", padx=2)
                    entries.append(e)
                self.coord_entries[section][key] = entries
                if section == "Boxes":
                    ctk.CTkButton(row, text="Outline", width=70, command=lambda k=key: self._outline_box(k)).pack(side="left", padx=(10, 2))
                    ctk.CTkButton(row, text="Read it", width=70, command=lambda k=key: self._capture_named_box(k)).pack(side="left", padx=2)
                else:
                    ctk.CTkButton(row, text="Test click", width=80, command=lambda k=key: self._test_point(k)).pack(side="left", padx=(10, 2))

    def _coords_read(self):
        """The values in the entry fields -> {'Boxes': {...}, 'Points': {...}}; None (after a message) if one is invalid."""
        if not self._coords_built:
            self._coords_fill()
        out: dict[str, dict] = {"Boxes": {}, "Points": {}}
        for section, items in self.coord_entries.items():
            for key, entries in items.items():
                try:
                    vals = [int(float(e.get().strip())) for e in entries]
                except ValueError:
                    messagebox.showerror("Invalid value", f"{section}.{key}: numbers only.")
                    return None
                value = vals if len(vals) > 1 or section == "Boxes" else vals[0]
                problem = coords.validate(section, key, value)
                if problem:
                    messagebox.showerror("Invalid value", f"{section}.{key}: {problem}.")
                    return None
                out[section][key] = value
        return out

    def _coords_save(self):
        updates = self._coords_read()
        if updates is None:
            return
        try:
            coords.ensure_pristine_copy(DEFAULTS_TOML)
            changed = coords.save(DEFAULTS_TOML, updates)
        except Exception as e:
            messagebox.showerror("Could not save", str(e))
            return
        self.log(f"Coordinates: saved {len(changed)} change(s)" + (": " + ", ".join(changed) if changed else " (nothing was different)"))
        if changed:
            messagebox.showinfo("Saved", "Saved. The next run starts with a dry run (Safe mode) so you can check the new positions.")

    def _coords_reload(self):
        self._coords_fill()

    def _coords_reset(self):
        if messagebox.askyesno("Reset", "Put back the coordinates the program shipped with? Your edits are lost (a copy is kept as defaults.toml.bak)."):
            try:
                import shutil
                shutil.copyfile(DEFAULTS_TOML, DEFAULTS_TOML.with_name("defaults.toml.bak"))
                coords.reset(DEFAULTS_TOML)
            except Exception as e:
                messagebox.showerror("Could not reset", str(e))
                return
            self._coords_fill()
            self.log("Coordinates: reset to the shipped values")

    # ---- Debug tab ----------------------------------------------------------------------
    def _build_debug_tab(self):
        body = ctk.CTkScrollableFrame(self.tab_debug)
        body.pack(fill="both", expand=True, padx=6, pady=6)
        try:
            data = coords.load(DEFAULTS_TOML)
        except Exception:
            data = {"Boxes": {}, "Points": {}}

        frame = ctk.CTkFrame(body)
        frame.pack(fill="x", padx=10, pady=8)
        ctk.CTkLabel(frame, text="Preview OCR region", font=("Arial", 16, "bold")).pack(anchor="w", padx=10, pady=5)
        row = ctk.CTkFrame(frame)
        row.pack(fill="x", padx=10, pady=3)
        names = list(data.get("Boxes", {}).keys()) or ["(none)"]
        self.var_box = ctk.StringVar(value=names[0])
        ctk.CTkOptionMenu(row, values=names, variable=self.var_box, width=170).pack(side="left", padx=4)
        ctk.CTkButton(row, text="Outline on screen", width=140, command=lambda: self._outline_box(self.var_box.get())).pack(side="left", padx=4)
        ctk.CTkButton(row, text="Capture + read text", width=150, command=lambda: self._capture_named_box(self.var_box.get())).pack(side="left", padx=4)
        ctk.CTkButton(row, text="Draw a box on screen...", width=170, command=self._draw_box).pack(side="left", padx=12)
        self.lbl_preview = ctk.CTkLabel(frame, text="(the captured picture shows here)", text_color="#8b949e")
        self.lbl_preview.pack(anchor="w", padx=10, pady=6)
        self.txt_preview = ctk.CTkTextbox(frame, height=110, font=("Consolas", 12))
        self.txt_preview.pack(fill="x", padx=10, pady=(0, 8))

        frame = ctk.CTkFrame(body)
        frame.pack(fill="x", padx=10, pady=8)
        ctk.CTkLabel(frame, text="Read the screen now (what the bot sees; nothing is clicked)", font=("Arial", 16, "bold")).pack(anchor="w", padx=10, pady=5)
        ctk.CTkLabel(frame, text="Open the Petitions Desk in the game first. Saves debug/ui_probe.txt and debug/ui_screen.png to send along if something is read wrong.",
                     text_color="#8b949e").pack(anchor="w", padx=10)
        ctk.CTkButton(frame, text="Read the screen now", width=200, command=self._probe_screen).pack(anchor="w", padx=10, pady=6)
        self.txt_probe = ctk.CTkTextbox(frame, height=300, font=("Consolas", 12))
        self.txt_probe.pack(fill="x", padx=10, pady=(0, 8))

        frame = ctk.CTkFrame(body)
        frame.pack(fill="x", padx=10, pady=8)
        ctk.CTkLabel(frame, text="Test click (outline only, nothing is clicked)", font=("Arial", 16, "bold")).pack(anchor="w", padx=10, pady=5)
        row = ctk.CTkFrame(frame)
        row.pack(fill="x", padx=10, pady=3)
        pnames = list(data.get("Points", {}).keys()) or ["(none)"]
        self.var_point = ctk.StringVar(value=pnames[0])
        ctk.CTkOptionMenu(row, values=pnames, variable=self.var_point, width=170).pack(side="left", padx=4)
        ctk.CTkButton(row, text="Outline where it would click", width=210, command=lambda: self._test_point(self.var_point.get())).pack(side="left", padx=4)
        ctk.CTkButton(row, text="Outline ALL click points", width=190, command=self._highlight_all_points).pack(side="left", padx=4)

        frame = ctk.CTkFrame(body)
        frame.pack(fill="x", padx=10, pady=8)
        ctk.CTkLabel(frame, text="Integrity check", font=("Arial", 16, "bold")).pack(anchor="w", padx=10, pady=5)
        ctk.CTkButton(frame, text="Check files, packages and rights", width=240, command=self._run_integrity).pack(anchor="w", padx=10, pady=4)
        self.txt_integrity = ctk.CTkTextbox(frame, height=260, font=("Consolas", 12))
        self.txt_integrity.pack(fill="x", padx=10, pady=(4, 8))

        frame = ctk.CTkFrame(body)
        frame.pack(fill="x", padx=10, pady=8)
        ctk.CTkLabel(frame, text="Bug report", font=("Arial", 16, "bold")).pack(anchor="w", padx=10, pady=5)
        ctk.CTkButton(frame, text="Copy error report to clipboard", width=240, command=self._copy_error_report).pack(anchor="w", padx=10, pady=(4, 10))

    # ---- History tab --------------------------------------------------------------------
    def _build_history_tab(self):
        top = ctk.CTkFrame(self.tab_history)
        top.pack(fill="x", padx=10, pady=(10, 4))
        self.history_runs: list[dict] = []
        self.var_run = ctk.StringVar(value="(no runs yet)")
        self.menu_runs = ctk.CTkOptionMenu(top, values=["(no runs yet)"], variable=self.var_run, width=420, command=self._show_run)
        self.menu_runs.pack(side="left", padx=6, pady=6)
        ctk.CTkButton(top, text="Refresh", width=80, command=self._refresh_history).pack(side="left", padx=4)
        ctk.CTkButton(top, text="Open folder", width=100, command=self._open_run_folder).pack(side="left", padx=4)
        ctk.CTkButton(top, text="Open backups folder", width=150, command=lambda: _open_folder(BACKUPS)).pack(side="left", padx=4)
        self.txt_history = ctk.CTkTextbox(self.tab_history, font=("Consolas", 13))
        self.txt_history.pack(fill="both", expand=True, padx=10, pady=8)
        self._refresh_history()

    def _refresh_history(self):
        self.history_runs = sessmod.list_runs(SESSIONS)
        labels = [self._run_label(r) for r in self.history_runs] or ["(no runs yet)"]
        self.menu_runs.configure(values=labels)
        self.var_run.set(labels[0])
        self._show_run(labels[0])

    @staticmethod
    def _run_label(r: dict) -> str:
        rate = r.get("success_rate")
        return f"{r.get('session', '?')} | {r.get('status', '?')} | {r.get('letters', 0)} answered | {'n/a' if rate is None else f'{rate:.0%}'}"

    def _show_run(self, label):
        run = next((r for r in self.history_runs if self._run_label(r) == label), None)
        self.txt_history.configure(state="normal")
        self.txt_history.delete("1.0", "end")
        self.txt_history.insert("end", sessmod.describe_run(run) if run else "No runs recorded yet. Start the bot once and it shows up here.")
        self.txt_history.configure(state="disabled")

    def _open_run_folder(self):
        run = next((r for r in self.history_runs if self._run_label(r) == self.var_run.get()), None)
        if run:
            _open_folder(run["path"])

    # ======================================================================================
    # small helpers
    # ======================================================================================
    def _save_choices(self):
        self.gui_state["dry_run"] = bool(self.var_dry.get())
        self.gui_state["confirm"] = bool(self.var_confirm.get())
        self.gui_state["safe_mode"] = bool(self.var_safe.get())
        self.gui_state["force_display"] = bool(self.var_force.get())
        try:
            self.gui_state["watchdog_seconds"] = float(self.ent_watchdog.get() or 0)
        except ValueError:
            pass
        self.gui_state.save()

    def run_bg(self, fn, done):
        """Run fn in a thread; done((ok, result_or_traceback)) is called back in the GUI thread."""
        def work():
            try:
                res = (True, fn())
            except Exception:
                res = (False, traceback.format_exc())
            self.ui_queue.put(("callback", done, res))
        threading.Thread(target=work, daemon=True).start()

    def log(self, message):
        self.log_queue.put(message)

    def _append_logs(self, msgs: list):
        """Draw a batch of log lines with ONE redraw of the pane (a redraw per line is what made it slow)."""
        if not msgs:
            return
        self.txt_log.configure(state="normal")
        for msg in msgs:
            self.log_lines.append(msg)
            self.txt_log.insert("end", msg + "\n", classify(msg))
        if int(float(self.txt_log.index("end-1c"))) > MAX_LOG_LINES:
            self.txt_log.delete("1.0", f"{TRIM_LINES + 1}.0")
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _append_log(self, msg: str):
        self._append_logs([msg])

    def _screen_scale(self):
        from shogunsryo.utils import Scale
        Scale.refresh(quiet=True)
        return Scale.SX, Scale.SY, Scale.SCREEN_W, Scale.SCREEN_H

    def _coord_data(self):
        try:
            return coords.load(DEFAULTS_TOML)
        except Exception as e:
            messagebox.showerror("defaults.toml", f"Could not read it: {e}")
            return None

    # ---- keys and settings --------------------------------------------------------------
    def _toggle_show(self, entry, button):
        shown = not getattr(entry, "_ryo_shown", False)       # our own flag: no need to ask the widget
        entry._ryo_shown = shown
        entry.configure(show="" if shown else "*")
        button.configure(text="Hide" if shown else "Show")

    def _test_key(self, provider, entry, label):
        key = entry.get().strip()
        label.configure(text="Testing...", text_color="#d0d7de")
        self.run_bg(lambda: keytest.test_key(provider, key),
                    lambda res, lab=label: lab.configure(text=res[1][1] if res[0] else "Test failed.", text_color=("#7ee787" if res[0] and res[1][0] else "#ff6b6b")))

    def _save_config(self):
        updates: dict[str, str | None] = {}
        for name, entry in self.key_entries.items():
            updates[name] = entry.get().strip() or None
        old = envfile.load(ENV_PATH)
        for s in envfile.SETTINGS:
            v = self.setting_vars[s["name"]].get()
            updates[s["name"]] = ("1" if v else "0") if s["kind"] == "bool" else str(v)
        try:
            envfile.update(ENV_PATH, updates)
        except OSError as e:
            messagebox.showerror("Could not save", str(e))
            return
        for k, v in updates.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._save_choices()
        late = [s["label"] for s in envfile.SETTINGS if s["restart"] and updates[s["name"]] != old.get(s["name"], s["default"])
                and "shogunsryo.utils.ProcessControls" in sys.modules]
        self.log("Config: saved to .env (keys are not shown in the log)")
        msg = "Saved to .env.\n\nBecause settings changed, the next run starts with a dry run (Safe mode)."
        if late:
            msg += "\n\nRestart this program for: " + ", ".join(late) + "."
        messagebox.showinfo("Saved", msg)

    def _apply_settings_to_environ(self) -> str:
        """The engine reads its settings from the environment. Use what the checkboxes show (saved or not)."""
        parts = []
        for s in envfile.SETTINGS:
            v = self.setting_vars[s["name"]].get()
            val = ("1" if v else "0") if s["kind"] == "bool" else str(v)
            os.environ[s["name"]] = val
            parts.append(f"{s['name']}={val}")
        return "  ".join(parts)

    # ---- display ------------------------------------------------------------------------
    def _check_crash_recovery(self):
        """If the app crashed last time, ask the user if they want to restore the resolution."""
        backup_file = PROJECT_ROOT / ".display_backup.json"
        if backup_file.exists() and self.display_mgr:
            ans = messagebox.askyesno(
                "Crash Detected",
                "It looks like the app closed unexpectedly last time. Do you want to restore your original display settings?"
            )
            if ans:
                success, msg = self.display_mgr.restore_original()
                self.log(msg)
            else:
                # They said no, delete the backup so we don't ask again
                backup_file.unlink()

    def _recover_sessions(self):
        try:
            fixed = sessmod.recover_orphans(SESSIONS, BACKUPS)
        except Exception:
            fixed = []
        for name in fixed:
            self.log(f"Session {name} was cut short (the program closed unexpectedly). It was saved to backups/.")

    def _manual_apply_display(self):
        if not self.display_mgr:
            self.log("Display: only available on Windows.")
            return
        success, msg = self.display_mgr.save_original_and_force_1080p()
        self.log(f"Display: {msg}")
        self._screen_scale()

    def _manual_restore_display(self):
        if not self.display_mgr:
            return
        success, msg = self.display_mgr.restore_original()
        self.log(f"Display: {msg}")
        self._screen_scale()

    def _restore_display_quietly(self):
        try:
            if self.display_mgr and self.display_mgr.has_backup():
                self.display_mgr.restore_original()
        except Exception:
            pass

    # ======================================================================================
    # running
    # ======================================================================================
    def start_run(self):
        if self.is_running:
            return
        env = envfile.load(ENV_PATH)
        if not any(env.get(k) or os.environ.get(k) for k, _, _ in envfile.API_KEYS):
            messagebox.showwarning("No API key", "Add at least one API key on the Config tab and press Save first.")
            self.tabview.set("Config")
            return
        self._save_choices()
        try:
            watchdog = float(self.ent_watchdog.get() or 0)
        except ValueError:
            watchdog = 30.0
        force = bool(self.var_force.get())

        # Safe mode: the first run after any config change is a dry run
        cfg_hash = statemod.config_hash(ENV_PATH, DEFAULTS_TOML, force)
        dry = bool(self.var_dry.get())
        safe_forced = bool(self.var_safe.get()) and not dry and cfg_hash != self.gui_state["verified_hash"]
        if safe_forced:
            dry = True
        self._run_hash = cfg_hash

        self.is_running = True
        self._forced_finish = False
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.lbl_status.configure(text="Status: Running", text_color="green")
        self.lbl_mode.configure(text="DRY RUN: no clicks" if dry else "")
        self.lbl_stats.configure(text="")

        # Clear old logs
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")
        self.log_lines.clear()
        if safe_forced:
            self.log("SAFE MODE: the settings or coordinates changed since the last verified run, so this run is a DRY RUN. "
                     "Check the outlines; after one clean dry run the next run is live.")

        # Handle Display
        if force and self.display_mgr:
            success, msg = self.display_mgr.save_original_and_force_1080p()
            self.log(f"Display: {msg}")
        try:
            sx, sy, w, h = self._screen_scale()          # the engine reads the screen size when it is used, so it follows the change
            self.log(f"Screen: {w}x{h} (scale x{sx:.3f}, y{sy:.3f})")
            if (w, h) != (1920, 1080):
                self.log("WARN: the screen is not 1920x1080, so the layout will be off. Tick 'Force 1920x1080' (Config tab) or set it in Windows.")
        except Exception as e:
            self.log(f"WARN: could not read the screen size: {e}")
        self.log("Settings in use: " + self._apply_settings_to_environ())

        self.stop_event = threading.Event()
        session = sessmod.Session(SESSIONS, BACKUPS)
        self.worker = RunWorker(self.log_queue, self.stop_event, self.ui_queue,
                                RunOptions(dry_run=dry, confirm=bool(self.var_confirm.get()), watchdog_seconds=watchdog), session)
        self.worker.start()

    def stop_run(self):
        if not self.is_running:
            return

        self.lbl_status.configure(text="Status: Stopping...", text_color="orange")
        self.stop_event.set()
        if self.worker:
            self.worker.stop()

        # The worker finishes cleanly and tells us ("done"); if it is stuck we give up on it after a while.
        self._stop_started = time.monotonic()
        self.after(500, self._check_worker_dead)

    def _check_worker_dead(self):
        if not self.is_running:
            return
        if self.worker and self.worker.is_alive():
            if time.monotonic() - self._stop_started > STUCK_STOP_SECONDS and not self._forced_finish:
                self._forced_finish = True
                self.log(f"ALERT: the engine did not stop within {STUCK_STOP_SECONDS}s. Its thread may be stuck; if the next run misbehaves, restart this program.")
                self._finish_run(None, None)
                return
            self.after(500, self._check_worker_dead)

    def _finish_run(self, stats, zip_path):
        if not self.is_running:
            return
        self.is_running = False
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        self.lbl_status.configure(text="Status: Idle", text_color="white")
        self.lbl_mode.configure(text="")
        self._set_phase("Idle")
        if self.worker is not None and self.worker.last_trace:
            self.last_trace = self.worker.last_trace

        # Restore Display
        if self.var_force.get() and self.display_mgr:
            success, msg = self.display_mgr.restore_original()
            self.log(f"Display: {msg}")
            try:
                self._screen_scale()
            except Exception:
                pass

        if stats is not None:
            # Safe mode: a clean dry run verifies this configuration
            if stats.dry_run and stats.letters >= 1 and not stats.errors and self._run_hash:
                self.gui_state["verified_hash"] = self._run_hash
                self.gui_state.save()
                self.log("SAFE MODE: this configuration ran cleanly in a dry run. The next run is live.")
            self._refresh_history()
            if not self._closing:
                self._show_summary(stats, zip_path)
        self.worker = None
        if self._closing:
            self._really_close()

    def _show_summary(self, stats, zip_path):
        rate = stats.success_rate
        lines = [
            stats.summary_line(),
            "",
            f"Letters handled: {stats.letters}" + ("   (DRY RUN: nothing was clicked)" if stats.dry_run else ""),
            f"Success rate: {'n/a' if rate is None else f'{rate:.0%}'}",
            f"Tokens: {stats.tokens_in:,} in / {stats.tokens_out:,} out",
        ]
        if stats.stop_reason:
            lines.append(f"Stopped because: {stats.stop_reason}")
        if zip_path:
            lines.append(f"\nSaved to: {zip_path}")
        messagebox.showinfo("Run finished", "\n".join(lines))

    # ---- events from the worker ---------------------------------------------------------
    def _set_phase(self, text):
        self.lbl_phase.configure(text=text, text_color=PHASE_COLORS.get(text, "#d0d7de"))

    def _poll_queues(self):
        """Check for new log messages and events, update the window."""
        lines = []
        try:
            for _ in range(300):
                lines.append(self.log_queue.get_nowait())
        except queue.Empty:
            pass
        self._append_logs(lines)
        try:
            for _ in range(60):
                self._handle_event(self.ui_queue.get_nowait())
        except queue.Empty:
            pass
        finally:
            self.after(100, self._poll_queues)

    def _handle_event(self, ev):
        try:
            kind = ev[0]
            if kind == "phase":
                self._set_phase(ev[1])
            elif kind == "stats":
                self.lbl_stats.configure(text=ev[1])
            elif kind == "overlay":
                overlay.show_rects(self, ev[1], ev[2], label=ev[3])
            elif kind == "confirm":
                self._on_confirm(ev[1], ev[2], ev[3])
            elif kind == "alert":
                messagebox.showwarning(ev[1], ev[2])
            elif kind == "done":
                self._finish_run(ev[1], ev[2])
            elif kind == "callback":
                ev[1](ev[2])
        except Exception:
            self.last_trace = traceback.format_exc()
            self._append_log("ERROR in the window: " + self.last_trace.strip().splitlines()[-1])

    def _on_confirm(self, text, rects, holder):
        top = overlay.show_rects(self, rects, 120, label="about to click")
        answer = messagebox.askyesnocancel("Confirm click", text + "\n\nYes = click   No = skip this letter   Cancel = stop the run")
        if top is not None:
            try:
                top.destroy()
            except Exception:
                pass
        holder["answer"] = "yes" if answer is True else "no" if answer is False else "stop"
        holder["event"].set()

    # ======================================================================================
    # debugging tools
    # ======================================================================================
    def _ref_box(self, name):
        data = self._coord_data()
        return None if data is None else data.get("Boxes", {}).get(name)

    def _outline_box(self, name):
        box = self._ref_box(name)
        if not box:
            return
        sx, sy, _, _ = self._screen_scale()
        overlay.show_rects(self, [preview.ref_to_screen(box, sx, sy)], 3.0, label=name)

    def _capture_named_box(self, name):
        box = self._ref_box(name)
        if box:
            self._capture(list(box), name)

    def _draw_box(self):
        self.iconify()
        self.after(350, lambda: overlay.pick_region(self, self._on_region))

    def _on_region(self, box_screen):
        self.deiconify()
        if not box_screen:
            return
        sx, sy, _, _ = self._screen_scale()
        ref = list(preview.screen_to_ref(box_screen, sx, sy))
        text = f"[{ref[0]}, {ref[1]}, {ref[2]}, {ref[3]}]"
        self.clipboard_clear()
        self.clipboard_append(text)
        self._capture(ref, "your box", extra=f"Reference coordinates {text}  (copied to the clipboard)")

    def _capture(self, ref_box, title, extra=""):
        sx, sy, _, _ = self._screen_scale()
        screen_box = preview.ref_to_screen(ref_box, sx, sy)
        can_ocr = not self.is_running
        if can_ocr and self.worker is None and not self.ocr.ready:
            self._set_preview_text("Loading the OCR the first time can take a minute...")

        def work():
            img = preview.grab_screen(screen_box)
            text = self.ocr.read(img) if can_ocr else None
            return img, text

        def done(res):
            if not res[0]:
                self._set_preview_text("Could not capture/read:\n" + res[1][-600:])
                return
            img, text = res[1]
            w, h = img.size
            k = min(3.0, 640 / max(1, w), 200 / max(1, h)) if max(w, h) < 200 else min(1.0, 640 / max(1, w))
            size = (max(1, int(w * k)), max(1, int(h * k)))
            self._preview_img = ctk.CTkImage(light_image=img, dark_image=img, size=size)
            self.lbl_preview.configure(image=self._preview_img, text="")
            lines = [f"Box: {title}", f"Reference {list(ref_box)}  ->  screen {list(screen_box)}  ({w}x{h} px)"]
            if extra:
                lines.append(extra)
            lines.append("Text read: " + (repr(text) if text is not None else "(not read while the bot is running; stop it to read text)"))
            self._set_preview_text("\n".join(lines))

        self.run_bg(work, done)

    def _set_preview_text(self, text):
        self.txt_preview.configure(state="normal")
        self.txt_preview.delete("1.0", "end")
        self.txt_preview.insert("end", text)
        self.txt_preview.configure(state="disabled")

    def _points_for(self, key, data):
        """Screen-independent reference points to outline for a config key."""
        pts = data.get("Points", {})
        if key in ("claim_y", "false_x", "true_x"):
            return [(pts.get(x), y) for y in pts.get("claim_y", []) for x in ("false_x", "true_x") if pts.get(x) is not None]
        v = pts.get(key)
        if isinstance(v, list) and len(v) == 2:
            return [(v[0], v[1])]
        return []

    def _test_point(self, key):
        data = self._coord_data()
        if data is None:
            return
        sx, sy, w, h = self._screen_scale()
        ref = self._points_for(key, data)
        if not ref:
            messagebox.showinfo("Test click", f"'{key}' is not a click position on its own.")
            return
        rects, off = [], []
        for x, y in ref:
            X, Y = round(x * sx), round(y * sy)
            if not (0 <= X < w and 0 <= Y < h):
                off.append((X, Y))
            rects.append((X - 26, Y - 16, X + 26, Y + 16))
        overlay.show_rects(self, rects, 3.0, label=key)
        if off:
            messagebox.showwarning("Outside the screen", f"These targets are outside the {w}x{h} screen and would be refused: {off}")

    def _highlight_all_points(self):
        data = self._coord_data()
        if data is None:
            return
        sx, sy, w, h = self._screen_scale()
        rects = []
        for key in data.get("Points", {}):
            for x, y in self._points_for(key, data):
                X, Y = round(x * sx), round(y * sy)
                rects.append((X - 26, Y - 16, X + 26, Y + 16))
        overlay.show_rects(self, rects, 4.0, label="click points")

    def _set_probe_text(self, text):
        self.txt_probe.configure(state="normal")
        self.txt_probe.delete("1.0", "end")
        self.txt_probe.insert("end", text)
        self.txt_probe.configure(state="disabled")

    def _probe_screen(self):
        if self.is_running:
            messagebox.showinfo("Stop the bot first", "Reading the screen uses the same OCR as the bot. Press Stop, then try again.")
            return
        self._apply_settings_to_environ()
        self._set_probe_text("Reading... (the first time this loads the OCR, which can take a minute)")
        fast = os.environ.get("OCR_FAST") == "1"

        def work():
            return probe.probe_screen(self.ocr.text_extractor(), PROJECT_ROOT / "debug", fast=fast)

        def done(res):
            text = res[1] if res[0] else "The probe itself failed:\n" + res[1]
            if not res[0]:
                self.last_trace = res[1]
            self._set_probe_text(text)

        self.run_bg(work, done)

    def _run_integrity(self):
        self.txt_integrity.configure(state="normal")
        self.txt_integrity.delete("1.0", "end")
        self.txt_integrity.insert("end", "Checking...")
        self.txt_integrity.configure(state="disabled")

        def work():
            _, _, w, h = self._screen_scale()
            return integrity.format_checks(integrity.run_checks(PROJECT_ROOT, screen=(w, h), roblox_running=_roblox_running()))

        def done(res):
            self.txt_integrity.configure(state="normal")
            self.txt_integrity.delete("1.0", "end")
            self.txt_integrity.insert("end", res[1] if res[0] else "The check itself failed:\n" + res[1])
            self.txt_integrity.configure(state="disabled")

        self.run_bg(work, done)

    def _copy_error_report(self):
        trace = self.last_trace or (self.worker.last_trace if self.worker else "")
        text = report.build_report(
            envfile.load(ENV_PATH),
            {**self.gui_state.data, "running": self.is_running},
            trace,
            list(self.log_lines),
            {"project": str(PROJECT_ROOT), "defaults.toml": str(DEFAULTS_TOML)},
        )
        self.clipboard_clear()
        self.clipboard_append(text)
        messagebox.showinfo("Copied", "The error report (settings with the API keys hidden, the last error and the last 20 log lines) is on your clipboard. Paste it into your message.")

    # ======================================================================================
    # closing
    # ======================================================================================
    def on_close(self):
        """Called when the user clicks the X button."""
        if self.is_running:
            if not messagebox.askyesno("Confirm Exit", "The engine is still running. Stop it and exit?"):
                return
            self._closing = True
            self.stop_run()
            self.after(int((STUCK_STOP_SECONDS + 5) * 1000), self._really_close)    # never hang on exit
            return
        self._really_close()

    def _really_close(self):
        self._save_choices()
        # Always try to restore display on exit if we have a backup
        self._restore_display_quietly()
        try:
            self.destroy()
        except Exception:
            pass


def main():
    app = ShogunsRyoGUI()
    app.mainloop()


if __name__ == "__main__":
    main()
