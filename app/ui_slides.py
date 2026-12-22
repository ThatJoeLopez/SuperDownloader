"""The slide picker: one small picture per photo or video in an Instagram carousel.

Every slide starts ticked. Clicking anywhere on a picture ticks or unticks it.
"""

from __future__ import annotations

import io
import logging
import tkinter as tk
from typing import Callable

import customtkinter as ctk

from . import theme
from .engine import human_duration
from .instagram import Slide
from .ui_common import MUTED, link_label

log = logging.getLogger(__name__)

TILE = 78        # picture size
COLUMNS = 5      # fits the window's minimum width
ROWS_SHOWN = 2   # longer posts scroll
_DIM = 0.72      # how far an unticked slide fades into the background


def square_thumbnail(data: bytes | None):
    """The middle of the image as a square PIL image (twice the tile size, for sharp screens), or
    None if it can't be read. Safe to call from a background thread."""
    if not data:
        return None
    from PIL import Image, ImageOps
    try:
        with Image.open(io.BytesIO(data)) as img:
            return ImageOps.fit(img.convert("RGB"), (TILE * 2, TILE * 2))
    except Exception as e:  # noqa: BLE001 - a missing preview is cosmetic
        log.debug("Could not read a slide preview: %s", e)
        return None


class _Tile:
    def __init__(self, master, slide: Slide, on_toggle: Callable[[], None]):
        self.slide = slide
        self.selected = True
        self.enabled = True
        self._on_toggle = on_toggle
        self._images: tuple[ctk.CTkImage, ctk.CTkImage] | None = None  # (ticked, unticked)
        self.frame = ctk.CTkFrame(master, width=TILE + 6, height=TILE + 6, corner_radius=6, border_width=2,
                                  fg_color=theme.SURFACE_2)
        # Until the picture arrives, and if it never does, the tile shows its number.
        self.picture = ctk.CTkLabel(self.frame, text=str(slide.number), width=TILE, height=TILE, text_color=MUTED,
                                    fg_color=theme.SURFACE_2, cursor="hand2")
        self.picture.place(x=3, y=3)
        self.mark = ctk.CTkLabel(self.frame, text="✓", width=20, height=20, corner_radius=4, cursor="hand2",
                                 text_color=theme.ACCENT_TEXT, font=ctk.CTkFont(size=13, weight="bold"))
        self.mark.place(relx=1, x=-6, y=6, anchor="ne")
        clickable = [self.frame, self.picture, self.mark]
        if not slide.is_photo:
            length = human_duration(slide.duration)
            badge = ctk.CTkLabel(self.frame, text=f"▶ {length}".strip(), height=16, corner_radius=4, cursor="hand2",
                                 fg_color=theme.BACKGROUND, font=ctk.CTkFont(size=11))
            badge.place(x=6, rely=1, y=-6, anchor="sw")
            clickable.append(badge)
        for w in clickable:
            w.bind("<Button-1>", lambda _e: self.toggle())
        self._refresh()

    def set_picture(self, square) -> None:
        from PIL import Image
        faded = Image.blend(square, Image.new("RGB", square.size, theme.BACKGROUND), _DIM)
        size = (TILE, TILE)
        self._images = (ctk.CTkImage(light_image=square, dark_image=square, size=size),
                        ctk.CTkImage(light_image=faded, dark_image=faded, size=size))
        self._refresh()

    def toggle(self) -> None:
        if self.enabled:
            self.set_selected(not self.selected)
            self._on_toggle()

    def set_selected(self, selected: bool) -> None:
        self.selected = selected
        self._refresh()

    def _refresh(self) -> None:
        self.frame.configure(border_color=theme.ACCENT if self.selected else theme.BORDER)
        self.mark.configure(text="✓" if self.selected else "", fg_color=theme.ACCENT if self.selected
                            else theme.BACKGROUND)
        if self._images:
            self.picture.configure(image=self._images[0 if self.selected else 1], text="")


class SlidePicker:
    """Fills ``master`` (a section of the main window) with the slides of a post."""

    def __init__(self, master: ctk.CTkFrame):
        self._master = master
        master.grid_columnconfigure(0, weight=1)
        self.count_label = ctk.CTkLabel(master, text="", anchor="w")
        self.count_label.grid(row=0, column=0, sticky="w")
        self.all_link = link_label(master, "", self.toggle_all)
        self.all_link.grid(row=0, column=1, sticky="e")
        self._area: tk.Misc | None = None
        self.tiles: list[_Tile] = []

    def show(self, slides: tuple[Slide, ...]) -> None:
        self.clear()
        rows = -(-len(slides) // COLUMNS)
        if rows > ROWS_SHOWN:
            # Half a row extra, so it's clear that there's more below.
            self._area = ctk.CTkScrollableFrame(self._master, fg_color="transparent",
                                                height=int((TILE + 12) * (ROWS_SHOWN + 0.5)))
        else:
            self._area = ctk.CTkFrame(self._master, fg_color="transparent")
        self._area.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        for i, slide in enumerate(slides):
            tile = _Tile(self._area, slide, self._refresh)
            tile.frame.grid(row=i // COLUMNS, column=i % COLUMNS, padx=(0, 6), pady=(0, 6))
            self.tiles.append(tile)
        self._refresh()

    def clear(self) -> None:
        # The labels go first: one that outlives its image fails on every later change.
        if self._area is not None:
            self._area.destroy()
            self._area = None
        self.tiles = []

    def set_picture(self, number: int, square) -> None:
        for tile in self.tiles:
            if tile.slide.number == number:
                tile.set_picture(square)

    @property
    def selected(self) -> tuple[int, ...]:
        return tuple(t.slide.number for t in self.tiles if t.selected)

    def select(self, numbers) -> None:
        for tile in self.tiles:
            tile.set_selected(tile.slide.number in numbers)
        self._refresh()

    def toggle_all(self) -> None:
        if self.tiles and self.tiles[0].enabled:
            everything = len(self.selected) == len(self.tiles)
            self.select(() if everything else [t.slide.number for t in self.tiles])

    def set_enabled(self, enabled: bool) -> None:
        for tile in self.tiles:
            tile.enabled = enabled

    def _refresh(self) -> None:
        chosen, total = len(self.selected), len(self.tiles)
        self.count_label.configure(text=f"{chosen} of {total} slides selected")
        self.all_link.configure(text="Select none" if chosen == total else "Select all")
