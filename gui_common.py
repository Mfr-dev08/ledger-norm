"""Desktop app helpers: bundled-file lookup, window base class, and widgets."""

from __future__ import annotations

import contextlib
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from types import TracebackType


def resource_path(relative: str) -> Path:
    """Locate a bundled file in the source tree or a PyInstaller build.

    One-file builds unpack their data to a temporary folder named by
    ``sys._MEIPASS``. It is deleted on exit, so treat it as read-only.
    """
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parent
    return root / relative


class AppWindow(tk.Tk):
    """Main window that shows unexpected errors instead of hiding them."""

    def __init__(self, title: str) -> None:
        _enable_sharp_text()
        super().__init__()
        self.title(title)
        self.minsize(760, 560)
        self.columnconfigure(0, weight=1)

    def report_callback_exception(
        self,
        exc: type[BaseException],
        val: BaseException,
        tb: TracebackType | None,
    ) -> None:
        """Show errors that a windowed app has no console to print to."""
        messagebox.showerror("Unexpected error", f"{exc.__name__}: {val}", parent=self)


class OutputBox(ScrolledText):
    """Read-only text area."""

    def __init__(self, master: tk.Misc, height: int) -> None:
        super().__init__(
            master, height=height, wrap="word", font="TkFixedFont", state="disabled"
        )

    def show(self, text: str) -> None:
        """Replace the displayed text."""
        self.configure(state="normal")
        self.delete("1.0", "end")
        self.insert("1.0", text)
        self.configure(state="disabled")

    def text(self) -> str:
        """Return the displayed text."""
        return self.get("1.0", "end-1c")


def add_note(master: tk.Misc, text: str) -> ttk.Label:
    """Create a wrapped line of explanatory text."""
    return ttk.Label(master, text=text, wraplength=720, justify="left")


def _enable_sharp_text() -> None:
    """Ask Windows not to scale the window as a blurry bitmap."""
    if sys.platform == "win32":
        import ctypes

        with contextlib.suppress(AttributeError, OSError):
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
