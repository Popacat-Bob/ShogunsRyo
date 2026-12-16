"""
Things drawn on top of the screen: outlines (where the bot would click, what a box covers) and the
'draw a box' picker. Plain tkinter, and every function must be called from the GUI thread.
"""
from __future__ import annotations

import tkinter as tk


def _screen_size(root) -> tuple[int, int]:
    return root.winfo_screenwidth(), root.winfo_screenheight()


def show_rects(root, rects: list[tuple[int, int, int, int]], seconds: float = 1.5, color: str = "#00ff66", label: str = "") -> tk.Toplevel | None:
    """Outline rectangles (screen pixels) on a see-through, click-through window that closes itself."""
    if not rects:
        return None
    w, h = _screen_size(root)
    top = tk.Toplevel(root)
    top.overrideredirect(True)
    top.geometry(f"{w}x{h}+0+0")
    top.attributes("-topmost", True)
    try:
        top.attributes("-transparentcolor", "black")      # Windows: black pixels are see-through and let clicks pass
    except tk.TclError:
        top.attributes("-alpha", 0.5)
    canvas = tk.Canvas(top, width=w, height=h, bg="black", highlightthickness=0)
    canvas.pack()
    for (x0, y0, x1, y1) in rects:
        canvas.create_rectangle(x0, y0, x1, y1, outline=color, width=3)
        canvas.create_rectangle(x0 - 2, y0 - 2, x1 + 2, y1 + 2, outline="#000001", width=1)
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        canvas.create_line(cx - 8, cy, cx + 8, cy, fill=color, width=2)
        canvas.create_line(cx, cy - 8, cx, cy + 8, fill=color, width=2)
    if label:
        x0, y0 = rects[0][0], rects[0][1]
        canvas.create_text(x0, max(12, y0 - 12), text=label, fill=color, anchor="w", font=("Arial", 11, "bold"))
    top.after(int(seconds * 1000), top.destroy)
    return top


def pick_region(root, on_done) -> None:
    """
    Dims the screen; drag a rectangle with the mouse. on_done((x0, y0, x1, y1)) gets screen pixels,
    or on_done(None) if cancelled (Escape or a tiny box).
    """
    w, h = _screen_size(root)
    top = tk.Toplevel(root)
    top.overrideredirect(True)
    top.geometry(f"{w}x{h}+0+0")
    top.attributes("-topmost", True)
    top.attributes("-alpha", 0.30)
    top.configure(bg="black", cursor="crosshair")
    canvas = tk.Canvas(top, width=w, height=h, bg="black", highlightthickness=0, cursor="crosshair")
    canvas.pack()
    canvas.create_text(w // 2, 40, text="Drag a box around what you want to check.  Esc cancels.", fill="white", font=("Arial", 18, "bold"))
    state = {"x": 0, "y": 0, "rect": None}

    def finish(result):
        top.destroy()
        on_done(result)

    def press(e):
        state["x"], state["y"] = e.x, e.y
        state["rect"] = canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#00ff66", width=3)

    def drag(e):
        if state["rect"] is not None:
            canvas.coords(state["rect"], state["x"], state["y"], e.x, e.y)

    def release(e):
        x0, x1 = sorted((state["x"], e.x))
        y0, y1 = sorted((state["y"], e.y))
        finish((x0, y0, x1, y1) if (x1 - x0 >= 4 and y1 - y0 >= 4) else None)

    canvas.bind("<ButtonPress-1>", press)
    canvas.bind("<B1-Motion>", drag)
    canvas.bind("<ButtonRelease-1>", release)
    top.bind("<Escape>", lambda e: finish(None))
    top.focus_force()
