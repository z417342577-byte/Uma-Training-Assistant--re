"""Shared high-performance primitives for paginated image lists.

New image paging views should use ``PagedThumbnailService`` together with
``FixedCardPool`` so widget reuse, single-worker decoding, LRU memory caching,
bounded disk caching, two-stage rendering and idle adjacent-page prefetch stay
consistent across the application.
"""

from __future__ import annotations

import tkinter as tk
import queue
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import ttk
from typing import Any, Callable

from PIL import Image, ImageOps

from uma_assistant.ui.scroll_utils import CoalescedCanvasScroll
from uma_assistant.ui.theme import COLORS


def _thumbnail_source_rgb(image: Image.Image) -> Image.Image:
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (243, 232, 219))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


@dataclass(slots=True)
class CardViewItem:
    key: str
    title: str
    subtitle: str
    badge: str = ""
    image_path: Path | None = None
    raw: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)
    thumbnail_key: str = ""


@dataclass(slots=True)
class _PageThumbnailContext:
    generation: int
    callback: Callable[[CardViewItem, tk.PhotoImage], None]
    groups: dict[str, list[CardViewItem]]
    sources: dict[str, Path | None]
    targets: dict[str, Path]


class PagedThumbnailService:
    """Single-worker thumbnail pipeline with LRU memory cache and idle prefetch."""

    def __init__(
        self,
        master: tk.Misc,
        cache_dir: str | Path,
        *,
        size: tuple[int, int],
        cache_subdir: str,
        max_memory_items: int = 90,
        prefetch_delay_ms: int = 160,
    ) -> None:
        self.master = master
        self.cache_dir = Path(cache_dir) / str(cache_subdir or "thumbnails")
        self.size = (max(16, int(size[0])), max(16, int(size[1])))
        self.max_memory_items = max(16, int(max_memory_items))
        self.prefetch_delay_ms = max(0, int(prefetch_delay_ms))
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uma-paged-thumbnail")
        self._memory: OrderedDict[str, tk.PhotoImage] = OrderedDict()
        self._results: queue.Queue[tuple[int, str, Path, bool]] = queue.Queue()
        self._queued_jobs: set[tuple[int, str]] = set()
        self._delivery_queue: list[tuple[int, str]] = []
        self._generation = 0
        self._worker_generation = 0
        self._context: _PageThumbnailContext | None = None
        self._poll_job: str | None = None
        self._delivery_job: str | None = None
        self._prefetch_job: str | None = None
        self._closed = False

    @staticmethod
    def _safe_key(value: str) -> str:
        return "".join(char if char.isalnum() or char in "-_" else "_" for char in value)[:80] or "item"

    @staticmethod
    def _thumbnail_key(item: CardViewItem) -> str:
        return str(item.thumbnail_key or item.key)

    def _target_path(self, item: CardViewItem) -> Path:
        return self.cache_dir / f"{self._safe_key(self._thumbnail_key(item))}.png"

    @staticmethod
    def _target_is_fresh(source: Path | None, target: Path) -> bool:
        try:
            if not target.is_file():
                return False
            if source is None:
                return True
            return target.stat().st_mtime_ns >= source.stat().st_mtime_ns
        except OSError:
            return False

    def _cancel_job(self, job_id: str | None) -> None:
        if job_id is None:
            return
        try:
            self.master.after_cancel(job_id)
        except tk.TclError:
            pass

    def _memory_get(self, key: str) -> tk.PhotoImage | None:
        photo = self._memory.pop(key, None)
        if photo is not None:
            self._memory[key] = photo
        return photo

    def _memory_put(self, key: str, photo: tk.PhotoImage) -> None:
        self._memory.pop(key, None)
        self._memory[key] = photo
        while len(self._memory) > self.max_memory_items:
            self._memory.popitem(last=False)

    def _photo_from_file(self, key: str, target: Path) -> tk.PhotoImage | None:
        cached = self._memory_get(key)
        if cached is not None:
            return cached
        try:
            photo = tk.PhotoImage(master=self.master, file=str(target))
        except tk.TclError:
            return None
        self._memory_put(key, photo)
        return photo

    def cached_photo(self, item: CardViewItem) -> tk.PhotoImage | None:
        return self._memory_get(self._thumbnail_key(item))

    def load_page(
        self,
        items: list[CardViewItem],
        page: int,
        page_size: int,
        callback: Callable[[CardViewItem, tk.PhotoImage], None],
    ) -> int:
        if self._closed:
            return self._generation
        self._generation += 1
        generation = self._generation
        self._worker_generation = generation
        self._cancel_job(self._prefetch_job)
        self._cancel_job(self._delivery_job)
        self._prefetch_job = None
        self._delivery_job = None
        self._delivery_queue = []
        start = max(0, int(page)) * max(1, int(page_size))
        page_items = items[start : start + max(1, int(page_size))]
        groups: dict[str, list[CardViewItem]] = {}
        sources: dict[str, Path | None] = {}
        targets: dict[str, Path] = {}
        for item in page_items:
            key = self._thumbnail_key(item)
            groups.setdefault(key, []).append(item)
            source = item.image_path if item.image_path and item.image_path.is_file() else None
            sources.setdefault(key, source)
            targets.setdefault(key, self._target_path(item))
        context = _PageThumbnailContext(generation, callback, groups, sources, targets)
        self._context = context
        for key, group in groups.items():
            target = targets[key]
            source = sources[key]
            if self._memory_get(key) is not None or self._target_is_fresh(source, target):
                self._delivery_queue.append((generation, key))
                continue
            if source is not None:
                self._submit(generation, key, source, target)
        if self._delivery_queue:
            self._schedule_delivery()
        if self.prefetch_delay_ms >= 0 and len(items) > page_size:
            self._prefetch_job = self.master.after(
                self.prefetch_delay_ms,
                lambda: self._prefetch_adjacent(generation, items, page, page_size),
            )
        return generation

    def _schedule_delivery(self) -> None:
        if self._delivery_job is None and not self._closed:
            try:
                self._delivery_job = self.master.after(1, self._deliver_cached)
            except tk.TclError:
                self._closed = True

    def _deliver_cached(self) -> None:
        self._delivery_job = None
        context = self._context
        if self._closed or context is None or context.generation != self._generation:
            return
        processed = 0
        while self._delivery_queue and processed < 6:
            generation, key = self._delivery_queue.pop(0)
            processed += 1
            if generation != self._generation or key not in context.groups:
                continue
            target = context.targets[key]
            photo = self._memory_get(key)
            source = context.sources[key]
            if photo is None and self._target_is_fresh(source, target):
                photo = self._photo_from_file(key, target)
            if photo is None:
                if source is not None:
                    self._submit(generation, key, source, target)
                continue
            for item in context.groups[key]:
                context.callback(item, photo)
        if self._delivery_queue:
            self._schedule_delivery()

    def _submit(self, generation: int, key: str, source: Path, target: Path) -> None:
        job = (generation, key)
        if job in self._queued_jobs or self._closed:
            return
        self._queued_jobs.add(job)
        self._executor.submit(self._decode_thumbnail, generation, key, source, target)
        if self._poll_job is None:
            try:
                self._poll_job = self.master.after(30, self._poll_results)
            except tk.TclError:
                self._closed = True

    def _decode_thumbnail(self, generation: int, key: str, source: Path, target: Path) -> None:
        if generation != self._worker_generation:
            self._results.put((generation, key, target, False))
            return
        try:
            if not self._target_is_fresh(source, target):
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(f".{target.stem}.tmp.png")
                with Image.open(source) as image:
                    thumbnail = ImageOps.fit(
                        _thumbnail_source_rgb(image),
                        self.size,
                        method=Image.Resampling.LANCZOS,
                    )
                    thumbnail.save(temporary, format="PNG", compress_level=3)
                temporary.replace(target)
            self._results.put((generation, key, target, True))
        except Exception:
            self._results.put((generation, key, target, False))

    def _poll_results(self) -> None:
        self._poll_job = None
        while True:
            try:
                generation, key, target, ok = self._results.get_nowait()
            except queue.Empty:
                break
            self._queued_jobs.discard((generation, key))
            if (
                not ok
                or generation != self._generation
                or self._context is None
                or self._context.generation != generation
                or key not in self._context.groups
                or not target.is_file()
            ):
                continue
            self._delivery_queue.append((generation, key))
        if self._delivery_queue:
            self._schedule_delivery()
        if self._queued_jobs and not self._closed:
            try:
                self._poll_job = self.master.after(30, self._poll_results)
            except tk.TclError:
                self._closed = True

    def _prefetch_adjacent(self, generation: int, items: list[CardViewItem], page: int, page_size: int) -> None:
        self._prefetch_job = None
        if self._closed or generation != self._generation:
            return
        count = max(1, (len(items) + page_size - 1) // page_size)
        for neighbor in (page + 1, page - 1):
            if neighbor not in range(count):
                continue
            start = neighbor * page_size
            for item in items[start : start + page_size]:
                key = self._thumbnail_key(item)
                target = self._target_path(item)
                source = item.image_path if item.image_path and item.image_path.is_file() else None
                if self._memory_get(key) is not None or self._target_is_fresh(source, target):
                    continue
                if source is not None:
                    self._submit(generation, key, source, target)

    def cancel_pending(self) -> None:
        self._generation += 1
        self._worker_generation = self._generation
        self._cancel_job(self._prefetch_job)
        self._cancel_job(self._delivery_job)
        self._prefetch_job = None
        self._delivery_job = None
        self._delivery_queue = []
        self._context = None

    def destroy(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.cancel_pending()
        self._cancel_job(self._poll_job)
        self._poll_job = None
        self._memory.clear()
        self._context = None
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass


class FixedCardPool:
    """Reusable fixed-size card widgets for paginated image grids."""

    def __init__(self, parent: tk.Misc, capacity: int, columns: int, factory: Callable[[tk.Misc, int], Any]) -> None:
        self.parent = parent
        self.columns = max(1, int(columns))
        self.cards = [factory(parent, index) for index in range(max(1, int(capacity)))]

    def render(
        self,
        items: list[Any],
        update: Callable[[Any, Any, int], None],
        clear: Callable[[Any], None],
        *,
        padx: int = 4,
        pady: int = 4,
    ) -> None:
        for index, card in enumerate(self.cards):
            if index < len(items):
                row, column = divmod(index, self.columns)
                card.frame.grid(row=row, column=column, padx=padx, pady=pady, sticky="nsew")
                update(card, items[index], index)
            else:
                clear(card)
                card.frame.grid_remove()

    def clear_all(self, clear: Callable[[Any], None]) -> None:
        for card in self.cards:
            clear(card)
            card.frame.grid_remove()

    def update_range(
        self,
        items: list[Any],
        start: int,
        end: int,
        update: Callable[[Any, Any, int], None],
        *,
        padx: int = 4,
        pady: int = 4,
    ) -> None:
        for index in range(max(0, int(start)), min(len(self.cards), int(end), len(items))):
            card = self.cards[index]
            row, column = divmod(index, self.columns)
            card.frame.grid(row=row, column=column, padx=padx, pady=pady, sticky="nsew")
            update(card, items[index], index)


class _SupportCardCell:
    RARITY_COLORS = {"SSR": "#D9A441", "SR": "#C876B8", "R": "#7F9CB8"}

    def __init__(self, parent: tk.Misc, owner: "CardGridView", slot_index: int) -> None:
        self.owner = owner
        self.slot_index = slot_index
        self.item: CardViewItem | None = None
        self._photo: tk.PhotoImage | None = None
        self.frame = tk.Frame(
            parent,
            bg=COLORS["surface"],
            width=owner.card_width,
            height=owner.card_height,
            highlightbackground=COLORS["border"],
            highlightcolor=COLORS["accent"],
            highlightthickness=1,
            cursor="hand2",
        )
        self.frame.grid_propagate(False)
        self.image_label = tk.Label(
            self.frame,
            text="",
            bg="#8A7F73",
            fg="white",
            font=("Microsoft YaHei UI", 10, "bold"),
            width=6,
            height=2,
            cursor="hand2",
        )
        self.image_label.pack(padx=5, pady=(5, 2))
        self.name_label = tk.Label(
            self.frame,
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=("Microsoft YaHei UI", owner.title_font_size, "bold"),
            wraplength=max(40, owner.card_width - 12),
            justify="center",
            height=owner.title_lines,
            anchor="n",
            cursor="hand2",
        )
        self.name_label.pack(fill="x", padx=3)
        self.subtitle_label = tk.Label(
            self.frame,
            bg=COLORS["surface"],
            fg=COLORS["muted"],
            font=("Microsoft YaHei UI", owner.subtitle_font_size),
            height=1,
            cursor="hand2",
        )
        self.subtitle_label.pack(pady=(1, 2))
        for widget in (self.frame, self.image_label, self.name_label, self.subtitle_label):
            widget.bind("<Button-1>", self._clicked)
            widget.bind("<MouseWheel>", owner._scroll_mousewheel)

    def _clicked(self, _event=None) -> None:
        if self.item is not None:
            self.owner._toggle(self.item.key)

    def update(self, item: CardViewItem, selected: bool) -> None:
        self.item = item
        self._photo = None
        rarity = str(item.badge or item.metadata.get("rarity", "")).upper()
        accent = self.RARITY_COLORS.get(rarity, "#8A7F73")
        missing_image = str(item.metadata.get("image_state") or "") == "missing"
        self.image_label.configure(
            image="",
            text="未匹配\n资料库" if missing_image else f"{rarity or '?'}\n加载中",
            width=6,
            height=2,
            bg="#D8D0C8" if missing_image else accent,
            fg=COLORS["text"] if missing_image else "white",
        )
        max_title_chars = max(10, int(self.owner.card_width / 4.8))
        title = item.title if len(item.title) <= max_title_chars else item.title[: max_title_chars - 1] + "…"
        self.name_label.configure(text=title)
        self.subtitle_label.configure(text=item.subtitle)
        self.frame.configure(
            highlightbackground=COLORS["accent"] if selected else COLORS["border"],
            highlightthickness=3 if selected else 1,
        )

    def set_image(self, photo: tk.PhotoImage) -> None:
        self._photo = photo
        self.image_label.configure(
            image=photo,
            text="",
            width=photo.width(),
            height=photo.height(),
            bg=COLORS["surface"],
        )

    def clear(self) -> None:
        self.item = None
        self._photo = None


class CardGridView(tk.Frame):
    """Paginated card grid using reusable widgets, async thumbnails and idle prefetch."""

    RARITY_COLORS = _SupportCardCell.RARITY_COLORS

    def __init__(
        self,
        parent,
        cache_dir: str | Path,
        *,
        page_size: int = 12,
        columns: int = 6,
        on_selection_change: Callable[[], None] | None = None,
        on_item_activate: Callable[[CardViewItem], None] | None = None,
        selection_mode: str = "multiple",
        card_width: int = 132,
        card_height: int = 184,
        image_size: tuple[int, int] = (84, 112),
        cache_subdir: str = "support_cards",
        title_font_size: int = 8,
        subtitle_font_size: int = 7,
        title_lines: int = 2,
        show_search: bool = True,
        search_var: tk.StringVar | None = None,
        viewport_height: int = 140,
        max_memory_images: int = 90,
        prefetch_delay_ms: int = 160,
    ) -> None:
        super().__init__(parent, bg=COLORS["background"])
        self.cache_dir = Path(cache_dir)
        self.page_size = max(1, int(page_size))
        self.columns = max(1, int(columns))
        self.on_selection_change = on_selection_change
        self.on_item_activate = on_item_activate
        self.selection_mode = "single" if selection_mode == "single" else "multiple"
        self.card_width = max(64, int(card_width))
        self.card_height = max(96, int(card_height))
        self.image_size = (max(24, int(image_size[0])), max(24, int(image_size[1])))
        self.cache_subdir = str(cache_subdir or "support_cards")
        self.title_font_size = max(6, int(title_font_size))
        self.subtitle_font_size = max(6, int(subtitle_font_size))
        self.title_lines = max(1, int(title_lines))
        self._items: list[CardViewItem] = []
        self._filtered: list[CardViewItem] = []
        self._page = 0
        self._selected: set[str] = set()
        self._cards: dict[str, tuple[tk.Frame, tk.Label, tk.Label]] = {}
        self._visible_cells: dict[str, _SupportCardCell] = {}
        self._images: dict[str, tk.PhotoImage] = {}
        self._debounce_id: str | None = None
        self._scroll_job: str | None = None
        self._loading_enabled = True

        controls = tk.Frame(self, bg=COLORS["surface"], highlightbackground=COLORS["border"], highlightthickness=1)
        controls.pack(fill="x", pady=(0, 4))
        self.search_var = search_var if search_var is not None else tk.StringVar()
        self.search_entry: ttk.Entry | None = None
        if show_search:
            ttk.Label(controls, text="搜索", style="Card.TLabel").pack(side="left", padx=(10, 5), pady=4)
            self.search_entry = ttk.Entry(controls, textvariable=self.search_var, width=28)
            self.search_entry.pack(side="left", padx=(0, 10))
            self.search_var.trace_add("write", lambda *_args: self._schedule_filter())
        self.page_label = ttk.Label(controls, text="0 / 0", style="CardMuted.TLabel")
        self.page_label.pack(side="left", padx=10, pady=4)
        self.next_button = ttk.Button(controls, text="下一页", style="Compact.TButton", command=lambda: self._change_page(1))
        self.next_button.pack(side="right", padx=(4, 10))
        self.prev_button = ttk.Button(controls, text="上一页", style="Compact.TButton", command=lambda: self._change_page(-1))
        self.prev_button.pack(side="right", padx=4)
        self.selection_label = ttk.Label(controls, text="已选 0 张", style="CardMuted.TLabel")
        self.selection_label.pack(side="right", padx=10, pady=4)

        self.viewport = tk.Frame(self, bg=COLORS["background"])
        self.viewport.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(
            self.viewport,
            bg=COLORS["background"],
            highlightthickness=0,
            height=max(80, int(viewport_height)),
        )
        self._canvas_scroll = CoalescedCanvasScroll(self, self.canvas)
        self.scrollbar = ttk.Scrollbar(
            self.viewport,
            orient="vertical",
            command=self._canvas_scroll.yview,
        )
        self.scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.body = tk.Frame(self.canvas, bg=COLORS["background"])
        self._body_window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._on_body_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<MouseWheel>", self._scroll_mousewheel)
        self.body.bind("<MouseWheel>", self._scroll_mousewheel)
        for column in range(self.columns):
            self.body.grid_columnconfigure(column, weight=1)
        self._pool = FixedCardPool(
            self.body,
            self.page_size,
            self.columns,
            lambda parent, index: _SupportCardCell(parent, self, index),
        )
        self._thumbs = PagedThumbnailService(
            self,
            cache_dir,
            size=self.image_size,
            cache_subdir=self.cache_subdir,
            max_memory_items=max_memory_images,
            prefetch_delay_ms=prefetch_delay_ms,
        )

    def set_items(self, items: list[CardViewItem]) -> None:
        self._items = list(items)
        valid = {item.key for item in self._items}
        self._selected.intersection_update(valid)
        self._page = 0
        self._apply_filter()

    def set_loading_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._loading_enabled == enabled:
            return
        self._loading_enabled = enabled
        if enabled:
            self._render()
        else:
            self._thumbs.cancel_pending()

    def selected_items(self) -> list[CardViewItem]:
        return [item for item in self._items if item.key in self._selected]

    def clear_selection(self) -> None:
        self._selected.clear()
        self._refresh_selection_styles()

    def _schedule_filter(self) -> None:
        self._thumbs.cancel_pending()
        if self._debounce_id is not None:
            try:
                self.after_cancel(self._debounce_id)
            except tk.TclError:
                pass
        self._debounce_id = self.after(250, self._apply_filter)

    def _apply_filter(self) -> None:
        if self._debounce_id is not None:
            try:
                self.after_cancel(self._debounce_id)
            except tk.TclError:
                pass
        self._debounce_id = None
        query = "".join(self.search_var.get().casefold().split())
        if not query:
            self._filtered = list(self._items)
        else:
            self._filtered = [
                item
                for item in self._items
                if query
                in "".join([item.key, item.title, item.subtitle, item.badge])
                .casefold()
                .replace(" ", "")
            ]
        self._page = min(self._page, max(0, self._page_count() - 1))
        self._render()

    def _page_count(self) -> int:
        return max(1, (len(self._filtered) + self.page_size - 1) // self.page_size)

    def _change_page(self, delta: int) -> None:
        count = self._page_count()
        new_page = max(0, min(count - 1, self._page + delta))
        if new_page != self._page:
            self._page = new_page
            self._render()

    def _render(self) -> None:
        if self._scroll_job is not None:
            try:
                self.after_cancel(self._scroll_job)
            except tk.TclError:
                pass
            self._scroll_job = None
        self._cards.clear()
        self._visible_cells.clear()
        self._images.clear()
        count = self._page_count()
        self.page_label.configure(text=f"{self._page + 1 if self._filtered else 0} / {count if self._filtered else 0}")
        self.prev_button.configure(state="normal" if self._page > 0 else "disabled")
        self.next_button.configure(state="normal" if self._page + 1 < count else "disabled")
        start = self._page * self.page_size
        page_items = self._filtered[start : start + self.page_size]
        self._pool.render(page_items, self._update_cell, lambda cell: cell.clear(), padx=5, pady=5)
        if self._loading_enabled and page_items:
            self._thumbs.load_page(self._filtered, self._page, self.page_size, self._on_thumbnail)
        else:
            self._thumbs.cancel_pending()
        self._scroll_job = self.after_idle(self._finish_page_layout)

    def _update_cell(self, cell: _SupportCardCell, item: CardViewItem, _slot: int) -> None:
        cell.update(item, item.key in self._selected)
        photo = self._thumbs.cached_photo(item)
        if photo is not None:
            cell.set_image(photo)
        self._cards[item.key] = (cell.frame, cell.image_label, cell.name_label)
        self._visible_cells[item.key] = cell

    def _on_thumbnail(self, item: CardViewItem, photo: tk.PhotoImage) -> None:
        cell = self._visible_cells.get(item.key)
        if cell is None or cell.item is None or cell.item.key != item.key:
            return
        cell.set_image(photo)
        self._images[item.key] = photo

    def _refresh_scrollregion(self) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _finish_page_layout(self) -> None:
        self._scroll_job = None
        try:
            self._refresh_scrollregion()
            self.canvas.yview_moveto(0.0)
        except tk.TclError:
            pass

    def _on_body_configure(self, _event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event) -> None:
        self.canvas.itemconfigure(self._body_window, width=event.width)

    def _scroll_mousewheel(self, event):
        return self._canvas_scroll.mousewheel(event)

    def _toggle(self, key: str) -> None:
        item = next((candidate for candidate in self._items if candidate.key == key), None)
        if self.selection_mode == "single":
            self._selected = {key}
        elif key in self._selected:
            self._selected.remove(key)
        else:
            self._selected.add(key)
        self._refresh_selection_styles()
        if item is not None and self.on_item_activate is not None:
            self.on_item_activate(item)
        if self.on_selection_change is not None:
            self.on_selection_change()

    def _refresh_selection_styles(self) -> None:
        for key, cell in self._visible_cells.items():
            selected = key in self._selected
            cell.frame.configure(
                highlightbackground=COLORS["accent"] if selected else COLORS["border"],
                highlightthickness=3 if selected else 1,
            )
        self.selection_label.configure(text=f"已选 {len(self._selected)} 张")

    def destroy(self) -> None:
        if self._debounce_id is not None:
            try:
                self.after_cancel(self._debounce_id)
            except tk.TclError:
                pass
            self._debounce_id = None
        if self._scroll_job is not None:
            try:
                self.after_cancel(self._scroll_job)
            except tk.TclError:
                pass
            self._scroll_job = None
        if hasattr(self, "_canvas_scroll"):
            self._canvas_scroll.destroy()
        self._thumbs.destroy()
        super().destroy()


class TreeThumbnailLoader:
    """Attach thumbnails to visible ``ttk.Treeview`` rows with one worker.

    Treeview keeps every image it is given, so eagerly attaching hundreds of
    ``PhotoImage`` objects makes scrolling expensive.  This helper decodes only
    the rows around the current viewport, stores the result in a disk cache, and
    releases UI image objects again after they leave the viewport.
    """

    def __init__(
        self,
        tree: ttk.Treeview,
        cache_dir: str | Path,
        *,
        size: tuple[int, int] = (36, 48),
        cache_subdir: str = "support_cards_list",
    ) -> None:
        self.tree = tree
        self.cache_dir = Path(cache_dir) / cache_subdir
        self.size = (max(1, int(size[0])), max(1, int(size[1])))
        self._items: dict[str, CardViewItem] = {}
        self._visible: set[str] = set()
        self._images: dict[str, tk.PhotoImage] = {}
        self._queued: set[tuple[int, str]] = set()
        self._queue: queue.Queue[tuple[int, str, str, Path]] = queue.Queue()
        self._generation = 0
        self._in_flight = 0
        self._polling = False
        self._refresh_id: str | None = None
        self._closed = False
        self._enabled = True
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uma-list-thumbnail")
        for event_name in (
            "<MouseWheel>",
            "<Button-4>",
            "<Button-5>",
            "<ButtonRelease-1>",
            "<KeyRelease>",
            "<Configure>",
        ):
            self.tree.bind(event_name, self._schedule_refresh, add="+")
        self.tree.bind("<Destroy>", self._on_destroy, add="+")

    def set_items(self, items: list[CardViewItem]) -> None:
        self._generation += 1
        self._items = {str(index): item for index, item in enumerate(items)}
        self._visible.clear()
        self._clear_attached_images()
        self._schedule_refresh()

    def refresh(self) -> None:
        self._schedule_refresh()

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._enabled == enabled:
            return
        self._enabled = enabled
        if not enabled:
            self._visible.clear()
            self._clear_attached_images()
            return
        self._schedule_refresh()

    def _thumbnail_path(self, key: str) -> Path:
        safe_key = "".join(char if char.isalnum() or char in "-_" else "_" for char in key)[:80]
        return self.cache_dir / f"{safe_key or 'card'}.png"

    def _schedule_refresh(self, _event=None) -> None:
        if self._closed or not self._enabled or self._refresh_id is not None:
            return
        try:
            self._refresh_id = self.tree.after(35, self._refresh_visible)
        except tk.TclError:
            self._closed = True

    def _visible_row_range(self) -> tuple[int, int]:
        count = len(self._items)
        if count == 0:
            return 0, 0
        try:
            top_fraction = float(self.tree.yview()[0])
            configured_rows = max(1, int(self.tree.cget("height")))
            style_name = str(self.tree.cget("style") or "Treeview")
            row_height = max(1, int(ttk.Style(self.tree).lookup(style_name, "rowheight") or 32))
            pixel_rows = max(1, (max(0, self.tree.winfo_height()) - 32) // row_height + 2)
        except (tk.TclError, TypeError, ValueError):
            top_fraction, configured_rows, pixel_rows = 0.0, 10, 10
        rows = max(configured_rows, pixel_rows)
        start = max(0, min(count - 1, int(top_fraction * count) - 1))
        return start, min(count, start + rows + 4)

    def _refresh_visible(self) -> None:
        self._refresh_id = None
        if self._closed or not self._enabled:
            return
        start, end = self._visible_row_range()
        self._visible = {str(index) for index in range(start, end)}
        for iid in list(self._images):
            if iid not in self._visible:
                self._remove_image(iid)
        for iid in sorted(self._visible, key=int):
            if iid in self._images:
                continue
            item = self._items.get(iid)
            if item is None:
                continue
            target = self._thumbnail_path(item.key)
            if target.is_file() and self._attach_image(iid, target):
                continue
            source = item.image_path
            if source is None or not source.is_file():
                continue
            queued_key = (self._generation, item.key)
            if queued_key in self._queued:
                continue
            self._queued.add(queued_key)
            self._in_flight += 1
            self._executor.submit(
                self._load_thumbnail,
                self._generation,
                iid,
                item.key,
                source,
                target,
            )
        if self._in_flight and not self._polling:
            self._polling = True
            try:
                self.tree.after(50, self._poll_results)
            except tk.TclError:
                self._closed = True

    def _load_thumbnail(self, generation: int, iid: str, key: str, source: Path, target: Path) -> None:
        try:
            if not target.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.with_name(f".{target.stem}.{target.suffix[1:] or 'png'}.tmp.png")
                with Image.open(source) as image:
                    thumbnail = ImageOps.fit(
                        _thumbnail_source_rgb(image),
                        self.size,
                        method=Image.Resampling.LANCZOS,
                    )
                    thumbnail.save(temporary, format="PNG", optimize=True)
                temporary.replace(target)
            self._queue.put((generation, iid, key, target))
        except Exception:
            self._queue.put((generation, iid, key, Path()))

    def _poll_results(self) -> None:
        while True:
            try:
                generation, iid, key, target = self._queue.get_nowait()
            except queue.Empty:
                break
            self._in_flight = max(0, self._in_flight - 1)
            self._queued.discard((generation, key))
            if generation != self._generation or not target.is_file():
                continue
            if iid in self._visible and iid in self._items:
                self._attach_image(iid, target)
        if self._in_flight > 0 and not self._closed:
            try:
                self.tree.after(50, self._poll_results)
            except tk.TclError:
                self._closed = True
        else:
            self._polling = False

    def _attach_image(self, iid: str, target: Path) -> bool:
        try:
            photo = tk.PhotoImage(master=self.tree, file=str(target))
            self.tree.item(iid, image=photo)
        except tk.TclError:
            return False
        self._images[iid] = photo
        return True

    def _remove_image(self, iid: str) -> None:
        try:
            self.tree.item(iid, image="")
        except tk.TclError:
            pass
        self._images.pop(iid, None)

    def _clear_attached_images(self) -> None:
        for iid in list(self._images):
            self._remove_image(iid)

    def _on_destroy(self, event) -> None:
        if event.widget is self.tree:
            self.destroy()

    def destroy(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._generation += 1
        if self._refresh_id is not None:
            try:
                self.tree.after_cancel(self._refresh_id)
            except tk.TclError:
                pass
            self._refresh_id = None
        self._images.clear()
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
