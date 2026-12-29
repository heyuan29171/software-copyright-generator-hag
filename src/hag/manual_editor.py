"""Six editable chapters for the desktop Word draft."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from .layout import MANUAL_REQUIRED_CHAPTERS
from .manual import chapter_number


class ManualEditor(ttk.Frame):
    """Keep each chapter exactly as entered, including paragraph breaks."""

    def __init__(self, parent: ttk.Notebook, export: Callable[[], None]) -> None:
        super().__init__(parent, padding=10)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        self._active = 0
        self._bodies = [""] * len(MANUAL_REQUIRED_CHAPTERS)
        self._saved = self._bodies.copy()
        self.title = ttk.Label(self, text="一、说明")
        self.title.grid(row=0, column=1, sticky="w", pady=(0, 6))
        ttk.Label(self, text="章节").grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.chapters = tk.Listbox(
            self, width=22, height=6, exportselection=False, activestyle="none",
            borderwidth=1, relief="solid", highlightthickness=0,
        )
        self.chapters.grid(row=1, column=0, sticky="nsew", padx=(0, 12))
        for i, title in enumerate(MANUAL_REQUIRED_CHAPTERS, start=1):
            self.chapters.insert("end", f"{chapter_number(i)}、{title}")
        self.chapters.selection_set(0)
        self.chapters.bind("<<ListboxSelect>>", self._change_chapter)

        self.body = tk.Text(self, wrap="word", height=6, width=40, undo=True, padx=8, pady=6)
        self.body.grid(row=1, column=1, sticky="nsew")
        scrollbar = ttk.Scrollbar(self, command=self.body.yview)
        scrollbar.grid(row=1, column=2, sticky="ns")
        self.body.configure(yscrollcommand=scrollbar.set)
        ttk.Label(
            self,
            text="正文按原文排版。保存配置会一并保存六章内容，分享前请检查隐私。",
            foreground="#555555", wraplength=490,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(10, 0))
        self.export_button = ttk.Button(self, text="导出 Word 草稿…", command=export)
        self.export_button.grid(row=2, column=1, columnspan=2, sticky="e", pady=(10, 0))

    def _change_chapter(self, _event=None) -> None:
        chosen = self.chapters.curselection()
        if not chosen or chosen[0] == self._active:
            return
        self._bodies[self._active] = self.body.get("1.0", "end-1c")
        self._show(chosen[0])

    def _show(self, position: int) -> None:
        self._active = position
        self.title.configure(text=self.chapters.get(position))
        self.body.delete("1.0", "end")
        self.body.insert("1.0", self._bodies[position])
        # Undo must not restore prose from another chapter or another profile.
        self.body.edit_reset()
        self.body.mark_set("insert", "1.0")
        self.body.see("1.0")

    def select(self, position: int) -> None:
        self.chapters.selection_clear(0, "end")
        self.chapters.selection_set(position)
        self.chapters.activate(position)
        self.chapters.see(position)
        self._change_chapter()
        self.body.focus_set()

    def values(self) -> list[str]:
        self._bodies[self._active] = self.body.get("1.0", "end-1c")
        return self._bodies.copy()

    def mark_saved(self) -> None:
        self._saved = self.values()

    @property
    def dirty(self) -> bool:
        return self.values() != self._saved

    def load(self, bodies: list[str]) -> None:
        self._bodies = bodies.copy()
        self._saved = bodies.copy()
        self.chapters.selection_clear(0, "end")
        self.chapters.selection_set(0)
        self.chapters.activate(0)
        self._show(0)

    def outline(self) -> list[dict[str, str]]:
        return [
            {"title": title, "body": body}
            for title, body in zip(MANUAL_REQUIRED_CHAPTERS, self.values(), strict=True)
        ]
