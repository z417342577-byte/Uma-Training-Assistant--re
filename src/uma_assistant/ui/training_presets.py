from __future__ import annotations

import copy
import math
import re
import textwrap
import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from uma_assistant.data.preset_catalog import PresetCatalogCandidate
from uma_assistant.data.event_skills import SCENARIO_LABELS
from uma_assistant.data.factor_options import SPECIFIED_FACTOR_OPTIONS, specified_factor_option
from uma_assistant.domain.enums import FactorType
from uma_assistant.domain.models import (
    AlarmSkillPreset,
    EndingSkillPreset,
    InheritanceFactorPreset,
    InheritanceFactorTarget,
    InheritanceStarRequirement,
    SkillPresetRule,
)
from uma_assistant.ui.card_grid import (
    CardViewItem,
    FixedCardPool,
    PagedThumbnailService,
    TreeThumbnailLoader,
)
from uma_assistant.ui.scroll_utils import CoalescedCanvasScroll
from uma_assistant.ui.theme import COLORS

if TYPE_CHECKING:
    from uma_assistant.service import AppService


SKILL_KIND_LABELS = {
    "学习新技能": "purchase",
    "从已有技能进阶": "upgrade",
}
SKILL_KIND_NAMES = {value: label for label, value in SKILL_KIND_LABELS.items()}
SKILL_PRIORITY_LABELS = (
    (1, "第一级（最高）"),
    (2, "第二级"),
    (3, "第三级"),
    (4, "第四级（最低）"),
)
SKILL_PRIORITY_BY_LABEL = {label: level for level, label in SKILL_PRIORITY_LABELS}
SKILL_PRIORITY_LABEL_BY_LEVEL = {level: label for level, label in SKILL_PRIORITY_LABELS}
FACTOR_TYPE_LABELS = {
    "蓝色因子": FactorType.BLUE.value,
    "粉色因子": FactorType.PINK.value,
    "绿色因子": FactorType.GREEN.value,
}


def _normalize_skill_priority(value: object) -> int:
    try:
        level = int(value or 1)
    except (TypeError, ValueError):
        level = 1
    return max(1, min(4, level))


def _skill_priority_label(value: object) -> str:
    return SKILL_PRIORITY_LABEL_BY_LEVEL[_normalize_skill_priority(value)]


def _normalized_skill_rules(
    rules: list[SkillPresetRule],
    *,
    ending: bool = False,
) -> list[SkillPresetRule]:
    """Normalize four priority groups while keeping same-level skills unordered."""

    normalized = list(rules)
    for rule in normalized:
        rule.priority = _normalize_skill_priority(rule.priority)
        if ending:
            # The ending planner uses stage_level as the priority group boundary.
            rule.stage_level = rule.priority
    normalized.sort(key=lambda rule: (rule.priority, str(rule.skill_id or "")))
    return normalized


def _center_dialog(window: tk.Toplevel, parent: tk.Misc, width: int, height: int) -> None:
    window.update_idletasks()
    screen_width = max(1, int(window.winfo_screenwidth()))
    screen_height = max(1, int(window.winfo_screenheight()))
    width = min(max(320, int(width)), max(320, screen_width - 32))
    height = min(max(240, int(height)), max(240, screen_height - 96))
    min_width, min_height = window.minsize()
    window.minsize(min(int(min_width), width), min(int(min_height), height))
    owner = parent.winfo_toplevel()
    x = owner.winfo_rootx() + max(0, (owner.winfo_width() - width) // 2)
    y = owner.winfo_rooty() + max(0, (owner.winfo_height() - height) // 2)
    max_x = max(8, screen_width - width - 16)
    max_y = max(24, screen_height - height - 72)
    x = min(max(8, x), max_x)
    y = min(max(24, y), max_y)
    window.geometry(f"{width}x{height}+{x}+{y}")


class _ScrollableDialogBody(tk.Frame):
    """Vertically scrollable dialog content that never pushes footer actions out."""

    def __init__(self, parent: tk.Misc, *, background: str) -> None:
        super().__init__(parent, bg=background)
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(
            self,
            bg=background,
            highlightthickness=0,
            width=1,
            height=1,
            yscrollincrement=24,
        )
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self.content = tk.Frame(self.canvas, bg=background)
        self._window = self.canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.content.bind("<Configure>", self._sync_scroll_region, add="+")
        self.canvas.bind("<Configure>", self._sync_canvas_width, add="+")

    def _sync_canvas_width(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=max(1, int(event.width)))
        self._sync_scrollbar()

    def _sync_scroll_region(self, _event=None) -> None:
        bbox = self.canvas.bbox("all")
        self.canvas.configure(scrollregion=bbox or (0, 0, 1, 1))
        self._sync_scrollbar()

    def _sync_scrollbar(self) -> None:
        try:
            content_height = self.content.winfo_reqheight()
            viewport_height = self.canvas.winfo_height()
            if content_height > viewport_height + 1:
                self.scrollbar.grid()
            else:
                self.scrollbar.grid_remove()
                self.canvas.yview_moveto(0.0)
        except tk.TclError:
            return

    def bind_mousewheel(self) -> None:
        self._bind_mousewheel_tree(self.content)

    def _bind_mousewheel_tree(self, widget: tk.Misc) -> None:
        if not isinstance(widget, ttk.Treeview):
            widget.bind("<MouseWheel>", self._on_mousewheel, add="+")
        for child in widget.winfo_children():
            self._bind_mousewheel_tree(child)

    def _on_mousewheel(self, event) -> str:
        delta = int(getattr(event, "delta", 0) or 0)
        if delta:
            self.canvas.yview_scroll(-1 if delta > 0 else 1, "units")
            return "break"
        return ""


def _catalog_asset_maps(service: "AppService", preset_kind: str):
    candidates = service.preset_catalog.list_candidates(preset_kind)
    images = {
        candidate.internal_id: service.catalog_local_image(candidate.metadata or {})
        for candidate in candidates
    }
    names = {candidate.internal_id: candidate.display_name for candidate in candidates}
    return images, names


class _SkillCardCell:
    CARD_HEIGHT = 108

    @staticmethod
    def _fixed_lines(value: str, width: int, max_lines: int) -> str:
        lines = textwrap.wrap(str(value or ""), width=width, break_long_words=True, break_on_hyphens=False)
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            lines[-1] = lines[-1][: max(1, width - 1)] + "…"
        return "\n".join(lines)

    def __init__(self, parent: tk.Misc, owner: "PresetCatalogPickerDialog", slot_index: int) -> None:
        self.owner = owner
        self.slot_index = slot_index
        self.candidate: PresetCatalogCandidate | None = None
        self._photo: tk.PhotoImage | None = None
        self._disabled = False
        self._price_base = "—Pt"
        background = "#F0EDF8"
        self.frame = tk.Canvas(
            parent,
            bg=background,
            width=1,
            height=self.CARD_HEIGHT,
            highlightbackground="#D3CBE6",
            highlightthickness=2,
            highlightcolor=COLORS["accent"],
            relief="flat",
            borderwidth=0,
            cursor="hand2",
        )
        self.image_item = self.frame.create_image(34, 34, anchor="center", state="hidden")
        self.placeholder_item = self.frame.create_text(
            34,
            34,
            text="技",
            fill=COLORS["accent_dark"],
            font=("Microsoft YaHei UI", 15, "bold"),
        )
        self.name_item = self.frame.create_text(
            64,
            9,
            text="",
            anchor="nw",
            fill=COLORS["text"],
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.price_item = self.frame.create_text(
            390,
            9,
            text="—Pt",
            anchor="ne",
            fill="#5B4B45",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.effect_item = self.frame.create_text(
            64,
            31,
            text="",
            anchor="nw",
            fill=COLORS["text"],
            font=("Microsoft YaHei UI", 8),
        )
        self.restriction_item = self.frame.create_text(
            64,
            70,
            text="",
            anchor="nw",
            fill=COLORS["accent_dark"],
            font=("Microsoft YaHei UI", 8, "bold"),
        )
        self.frame.bind("<Button-1>", self._clicked)
        self.frame.bind("<Configure>", self._resize)

    def _resize(self, event) -> None:
        self.frame.coords(self.price_item, max(220, int(event.width) - 10), 9)

    def _clicked(self, _event=None) -> None:
        if self.candidate is not None and not self._disabled:
            self.owner._toggle_selection(self.candidate.internal_id)

    def update(
        self,
        candidate: PresetCatalogCandidate,
        selected: bool,
        *,
        disabled: bool = False,
    ) -> None:
        self.candidate = candidate
        self._photo = None
        self._disabled = bool(disabled)
        if self._disabled:
            background, border = "#E9E6E3", "#C8C2BD"
            name_color = "#8E8884"
            detail_color = "#9A9490"
            accent_color = "#AAA39E"
            placeholder_text = "已"
            cursor = "arrow"
        else:
            background, border = self.owner._skill_card_colors(candidate)
            name_color = COLORS["text"]
            detail_color = COLORS["text"]
            accent_color = COLORS["accent_dark"]
            placeholder_text = "技"
            cursor = "hand2"
        self.frame.configure(
            bg=background,
            highlightbackground=COLORS["accent"] if selected else border,
            highlightthickness=3 if selected else 2,
            cursor=cursor,
        )
        self.frame.itemconfigure(self.image_item, state="hidden")
        self.frame.itemconfigure(
            self.placeholder_item,
            state="normal",
            text=placeholder_text,
            fill=accent_color,
        )
        display_name = candidate.display_name
        if len(display_name) > 24:
            display_name = display_name[:23] + "…"
        self.frame.itemconfigure(self.name_item, text=display_name, fill=name_color)
        point_value = (candidate.metadata or {}).get("need_skill_point")
        self._price_base = f"{int(point_value)}Pt" if point_value is not None else "—Pt"
        self.frame.itemconfigure(
            self.price_item,
            text="已添加" if self._disabled else (f"{self._price_base}  ✓" if selected else self._price_base),
            fill=detail_color if self._disabled else "#5B4B45",
        )
        effect, restrictions = self.owner._skill_effect_and_restrictions(candidate.metadata)
        self.frame.itemconfigure(
            self.effect_item,
            text=self._fixed_lines(f"效果：{effect}", width=31, max_lines=3),
            fill=detail_color,
        )
        self.frame.itemconfigure(
            self.restriction_item,
            text=self._fixed_lines(restrictions, width=31, max_lines=2),
            fill=accent_color,
        )

    def set_image(self, photo: tk.PhotoImage) -> None:
        self._photo = photo
        if self._disabled:
            return
        self.frame.itemconfigure(self.image_item, image=photo, state="normal")
        self.frame.itemconfigure(self.placeholder_item, state="hidden")

    def set_selected(self, selected: bool) -> None:
        if self.candidate is None or self._disabled:
            return
        _background, border = self.owner._skill_card_colors(self.candidate)
        self.frame.configure(
            highlightbackground=COLORS["accent"] if selected else border,
            highlightthickness=3 if selected else 2,
        )
        self.frame.itemconfigure(
            self.price_item,
            text=f"{self._price_base}  ✓" if selected else self._price_base,
        )

    def clear(self) -> None:
        self.candidate = None
        self._photo = None
        self._disabled = False


class PresetCatalogPickerDialog(tk.Toplevel):
    """Searchable reader for the reserved catalog-to-editor data interface."""

    PAGE_SIZE = 30

    def __init__(
        self,
        parent: tk.Misc,
        service: "AppService",
        preset_kind: str,
        title: str,
        *,
        multiple: bool = True,
        scenario_id: str = "",
        learnable_scope: dict | None = None,
        existing_skill_ids: Iterable[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.preset_kind = preset_kind
        self.existing_skill_ids = frozenset(
            str(skill_id or "").strip()
            for skill_id in (existing_skill_ids or ())
            if str(skill_id or "").strip()
        )
        self._show_images = preset_kind in {"alarm_skill", "ending_skill"}
        self.multiple = bool(multiple)
        self.scenario_id = str(scenario_id or "").strip()
        self.learnable_scope = (
            dict(learnable_scope)
            if learnable_scope is not None and self._show_images
            else None
        )
        self.result: list[PresetCatalogCandidate] = []
        self.only_learnable_var = tk.BooleanVar(value=self.learnable_scope is not None)
        self.character_owned_source_var = tk.BooleanVar(value=True)
        self.character_event_source_var = tk.BooleanVar(value=True)
        self.support_source_var = tk.BooleanVar(value=True)
        self.white_factor_source_var = tk.BooleanVar(value=True)
        self.scenario_source_var = tk.BooleanVar(value=True)
        self._all_candidates = self._fetch_candidates()
        self._filtered: list[PresetCatalogCandidate] = []
        self._selected_ids: set[str] = set()
        self._page = 0
        self._page_count = 1
        self._filter_job: str | None = None
        self._scroll_job: str | None = None
        self._page_visible_items: list[PresetCatalogCandidate] = []
        self._page_thumbnail_items: list[CardViewItem] = []
        self._card_frames: dict[str, tk.Frame] = {}
        self._visible_cells: dict[str, _SkillCardCell] = {}
        self._view_items: list[CardViewItem] = []
        self._card_pool: FixedCardPool | None = None
        self._thumbnails: PagedThumbnailService | None = None
        self._empty_label: tk.Label | None = None
        self.title(title)
        self.configure(bg=COLORS["background"])
        self.transient(parent.winfo_toplevel())
        self.minsize(720, 480)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Escape>", lambda _event: self._cancel())

        header = tk.Frame(self, bg=COLORS["surface"], highlightbackground=COLORS["border"], highlightthickness=1)
        header.pack(fill="x")
        tk.Label(
            header,
            text=title,
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=("Microsoft YaHei UI", 14, "bold"),
        ).pack(anchor="w", padx=16, pady=(12, 8))

        filters = tk.Frame(self, bg=COLORS["background"])
        filters.pack(fill="x", padx=16, pady=(12, 6))
        ttk.Label(filters, text="搜索", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        self.search_var = tk.StringVar()
        entry = ttk.Entry(filters, textvariable=self.search_var)
        entry.pack(side="left", fill="x", expand=True)
        self.count_label = ttk.Label(filters, text="", style="Muted.TLabel")
        self.count_label.pack(side="right", padx=(8, 0))
        self.search_var.trace_add("write", lambda *_args: self._schedule_populate())

        if self._show_images:
            self._build_scope_filters()

        actions = tk.Frame(self, bg=COLORS["background"])
        self.actions_frame = actions
        actions.pack(side="bottom", fill="x", padx=16, pady=12)
        if self._show_images:
            self._prev_button = ttk.Button(actions, text="上一页", command=lambda: self._change_page(-1))
            self._prev_button.pack(side="left")
            self._page_label = ttk.Label(actions, text="1 / 1", style="Muted.TLabel")
            self._page_label.pack(side="left", padx=8)
            self._next_button = ttk.Button(actions, text="下一页", command=lambda: self._change_page(1))
            self._next_button.pack(side="left")
        self._confirm_button = ttk.Button(actions, text="添加所选", style="Accent.TButton", command=self._confirm)
        self._confirm_button.pack(side="right")
        ttk.Button(actions, text="取消", command=self._cancel).pack(side="right", padx=8)

        body = tk.Frame(self, bg=COLORS["surface"], highlightbackground=COLORS["border"], highlightthickness=1)
        body.pack(fill="both", expand=True, padx=16)
        self.tree: ttk.Treeview | None = None
        self._canvas: tk.Canvas | None = None
        self._cards_frame: tk.Frame | None = None
        self._canvas_scroll: CoalescedCanvasScroll | None = None
        if self._show_images:
            self._build_card_view(body)
        else:
            self._build_tree_view(body)

        self._populate()
        _center_dialog(self, parent, 940, 700)
        entry.focus_set()
        self.grab_set()

    def _build_scope_filters(self) -> None:
        bar = tk.Frame(
            self,
            bg=COLORS["surface"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        bar.pack(fill="x", padx=16, pady=(0, 8))
        scope = self.learnable_scope
        if self.existing_skill_ids:
            ttk.Label(
                bar,
                text="当前方案已添加的技能以灰色显示，不能再次选择。",
                style="CardMuted.TLabel",
            ).pack(anchor="w", padx=10, pady=(6, 0))
        if scope is None:
            ttk.Label(
                bar,
                text="尚未扫描当前配置：当前显示全部技能。扫描后可参考育成马娘、支援卡、继承白色因子与剧本提供技能筛选。",
                style="CardMuted.TLabel",
            ).pack(side="left", padx=10, pady=8)
            return
        support_count = len(scope.get("support_card_ids") or [])
        factor_count = len(scope.get("white_factor_ids") or [])
        factor_note = ""
        if scope.get("white_factor_source") == "saved_snapshot":
            factor_note = "（历史快照）"
        character_label = str(scope.get("character_name") or "未选择").strip()
        scenario_id = str(scope.get("scenario_id") or self.scenario_id or "").strip()
        scenario_label = SCENARIO_LABELS.get(scenario_id, scenario_id or "未选择")
        summary = tk.Frame(bar, bg=COLORS["surface"])
        summary.pack(fill="x", padx=10, pady=(6, 2))
        ttk.Label(
            summary,
            text=(
                f"当前配置参考：马娘 {character_label} · 支援卡 {support_count} 张 · "
                f"白色通用因子 {factor_count} 个{factor_note} · 剧本提供 {scenario_label}"
            ),
            style="Card.TLabel",
        ).pack(side="left")
        ttk.Checkbutton(
            summary,
            text="仅显示当前配置可学技能",
            variable=self.only_learnable_var,
            command=self._reload_candidates,
        ).pack(side="right")
        sources = tk.Frame(bar, bg=COLORS["surface"])
        sources.pack(fill="x", padx=10, pady=(0, 6))
        ttk.Label(sources, text="参考来源", style="CardMuted.TLabel").pack(side="left", padx=(0, 10))
        for label, variable in (
            ("育成马娘自带", self.character_owned_source_var),
            ("育成马娘事件", self.character_event_source_var),
            (f"支援卡携带（{support_count}）", self.support_source_var),
            (f"继承白色因子（{factor_count}）", self.white_factor_source_var),
            (f"剧本提供（{scenario_label}）", self.scenario_source_var),
        ):
            ttk.Checkbutton(
                sources,
                text=label,
                variable=variable,
                command=self._reload_candidates,
            ).pack(side="left", padx=(0, 12))

    def _fetch_candidates(self) -> list[PresetCatalogCandidate]:
        if self.learnable_scope is None or not self.only_learnable_var.get():
            return self.service.preset_catalog.list_candidates(self.preset_kind)
        selected_sources: list[str] = []
        if self.character_owned_source_var.get():
            selected_sources.append("character_owned")
        if self.character_event_source_var.get():
            selected_sources.append("character_event")
        if self.support_source_var.get():
            selected_sources.append("support_card")
        if self.white_factor_source_var.get():
            selected_sources.append("white_factor")
        if self.scenario_source_var.get():
            selected_sources.append("scenario_event")
        scope = dict(self.learnable_scope)
        scope["sources"] = selected_sources
        if self.scenario_id:
            scope["scenario_id"] = self.scenario_id
        return self.service.preset_catalog.list_candidates(
            self.preset_kind,
            filters={"learnable_scope": scope},
        )

    def _reload_candidates(self) -> None:
        self._all_candidates = self._fetch_candidates()
        available_ids = {candidate.internal_id for candidate in self._all_candidates}
        self._selected_ids.intersection_update(available_ids)
        self._page = 0
        self._populate()

    def _build_tree_view(self, body: tk.Frame) -> None:
        self.tree = ttk.Treeview(
            body,
            columns=("id", "name", "detail"),
            show="headings",
            selectmode="extended" if self.multiple else "browse",
        )
        self.tree.heading("id", text="内部 ID")
        self.tree.heading("name", text="名称")
        self.tree.heading("detail", text="说明")
        self.tree.column("id", width=170, minwidth=100, stretch=False)
        self.tree.column("name", width=330, minwidth=180, stretch=True)
        self.tree.column("detail", width=140, minwidth=90, stretch=False)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda _event: self._confirm())

    def _build_card_view(self, body: tk.Frame) -> None:
        self._canvas = tk.Canvas(body, bg=COLORS["surface"], highlightthickness=0)
        self._canvas_scroll = CoalescedCanvasScroll(self, self._canvas)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self._canvas_scroll.yview)
        self._canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)
        self._cards_frame = tk.Frame(self._canvas, bg=COLORS["surface"])
        self._cards_window = self._canvas.create_window((0, 0), window=self._cards_frame, anchor="nw")
        self._cards_frame.bind(
            "<Configure>",
            lambda _event: self._canvas.configure(scrollregion=self._canvas.bbox("all")),
        )
        self._canvas.bind(
            "<Configure>",
            lambda event: self._canvas.itemconfigure(self._cards_window, width=event.width),
        )
        self._cards_frame.grid_columnconfigure(0, weight=1, uniform="skill_card")
        self._cards_frame.grid_columnconfigure(1, weight=1, uniform="skill_card")
        self._empty_label = tk.Label(
            self._cards_frame,
            text="没有符合条件的技能",
            bg=COLORS["surface"],
            fg=COLORS["muted"],
            font=("Microsoft YaHei UI", 10),
        )
        self._card_pool = FixedCardPool(
            self._cards_frame,
            self.PAGE_SIZE,
            2,
            lambda parent, index: _SkillCardCell(parent, self, index),
        )
        self._thumbnails = PagedThumbnailService(
            self,
            self.service.paths.cache_dir,
            size=(52, 52),
            cache_subdir="preset_skill_icons",
            max_memory_items=96,
            prefetch_delay_ms=160,
        )
        self.bind("<MouseWheel>", self._on_mousewheel, add="+")

    def _schedule_populate(self) -> None:
        if self._thumbnails is not None:
            self._thumbnails.cancel_pending()
        if self._filter_job is not None:
            try:
                self.after_cancel(self._filter_job)
            except tk.TclError:
                pass
        self._filter_job = self.after(220, self._run_scheduled_populate)

    def _run_scheduled_populate(self) -> None:
        self._filter_job = None
        self._populate()

    def _on_mousewheel(self, event) -> str:
        if self._canvas is None or self._canvas_scroll is None:
            return "break"
        return self._canvas_scroll.mousewheel(event)

    @staticmethod
    def _skill_effect_and_restrictions(metadata: dict | None) -> tuple[str, str]:
        metadata = metadata or {}
        description = str(metadata.get("description") or "").replace("\\n", "\n").strip()
        raw_restrictions: list[str] = []
        for match in re.findall(r"[<＜]([^>＞]+)[>＞]", description):
            cleaned = match.strip()
            if cleaned and cleaned not in raw_restrictions:
                raw_restrictions.append(cleaned)
        effect = re.sub(r"[<＜][^>＞]+[>＞]", "", description)
        effect = "　".join(part.strip() for part in effect.splitlines() if part.strip())

        strategy_terms = {"逃げ", "先行", "差し", "追込"}
        distance_terms = {"短距離", "マイル", "中距離", "長距離"}
        surface_terms = {"芝", "ダート"}
        formatted: list[str] = []
        for raw in raw_restrictions:
            tokens = [
                token.strip()
                for token in re.split(r"[・/／、]", raw)
                if token.strip() and token.strip() != "作戦"
            ]
            strategies = [token for token in tokens if token in strategy_terms]
            distances = [token for token in tokens if token in distance_terms]
            surfaces = [token for token in tokens if token in surface_terms]
            others = [
                token
                for token in tokens
                if token not in strategy_terms and token not in distance_terms and token not in surface_terms
            ]
            categories: list[str] = []
            if strategies:
                categories.append("作战：" + "/".join(strategies))
            if distances:
                categories.append("距离：" + "/".join(distances))
            if surfaces:
                categories.append("场地：" + "/".join(surfaces))
            if others:
                categories.append("其他：" + "/".join(others))
            if not categories:
                continue
            if len(categories) > 1:
                formatted.append("复合限制（" + "；".join(categories) + "）")
            else:
                formatted.append(categories[0])
        restriction_text = " / ".join(formatted) if formatted else "无"
        return effect or "暂无技能效果说明", f"限制条件：{restriction_text}"

    @staticmethod
    def _skill_card_colors(candidate: PresetCatalogCandidate) -> tuple[str, str]:
        rarity = int((candidate.metadata or {}).get("rarity_id") or 1)
        if rarity == 2:
            return "#FFF0B8", "#E4C45B"
        if rarity in {5, 6}:
            return "#FFE5CC", "#E6A56B"
        return "#F0EDF8", "#D3CBE6"

    def _candidate_view_item(self, candidate: PresetCatalogCandidate) -> CardViewItem:
        metadata = dict(candidate.metadata or {})
        icon_id = metadata.get("icon_id")
        thumbnail_key = f"skill_icon_{icon_id}" if icon_id is not None else candidate.internal_id
        return CardViewItem(
            key=candidate.internal_id,
            title=candidate.display_name,
            subtitle=candidate.detail,
            image_path=self.service.catalog_local_image(metadata),
            metadata=metadata,
            thumbnail_key=str(thumbnail_key),
        )

    def _update_skill_cell(
        self,
        cell: _SkillCardCell,
        candidate: PresetCatalogCandidate,
        _slot: int,
    ) -> None:
        disabled = candidate.internal_id in self.existing_skill_ids
        selected = candidate.internal_id in self._selected_ids and not disabled
        cell.update(candidate, selected, disabled=disabled)
        if _slot < len(self._page_thumbnail_items) and self._thumbnails is not None:
            photo = self._thumbnails.cached_photo(self._page_thumbnail_items[_slot])
            if photo is not None:
                cell.set_image(photo)
        self._card_frames[candidate.internal_id] = cell.frame
        self._visible_cells[candidate.internal_id] = cell

    def _on_thumbnail(self, item: CardViewItem, photo: tk.PhotoImage) -> None:
        cell = self._visible_cells.get(item.key)
        if cell is None or cell.candidate is None or cell.candidate.internal_id != item.key:
            return
        cell.set_image(photo)

    def _toggle_selection(self, candidate_id: str) -> None:
        if candidate_id in self.existing_skill_ids:
            return
        if candidate_id in self._selected_ids:
            self._selected_ids.remove(candidate_id)
        elif self.multiple:
            self._selected_ids.add(candidate_id)
        else:
            self._selected_ids = {candidate_id}
        for item_id in self._card_frames:
            self._update_card_selection(item_id)
        self._update_confirm_label()

    def _update_card_selection(self, candidate_id: str) -> None:
        cell = self._visible_cells.get(candidate_id)
        if cell is not None:
            cell.set_selected(candidate_id in self._selected_ids)

    def _update_confirm_label(self) -> None:
        if not self._show_images:
            return
        count = len(self._selected_ids)
        self._confirm_button.configure(text=f"添加所选（{count}）" if count else "添加所选")

    def _change_page(self, delta: int) -> None:
        target = max(0, min(self._page_count - 1, self._page + int(delta)))
        if target == self._page:
            return
        self._page = target
        self._populate_cards()
        if self._canvas is not None:
            self._canvas.yview_moveto(0.0)

    def _populate(self) -> None:
        if self._filter_job is not None:
            try:
                self.after_cancel(self._filter_job)
            except tk.TclError:
                pass
            self._filter_job = None
        query = "".join(self.search_var.get().casefold().split())
        self._filtered = [
            candidate
            for candidate in self._all_candidates
            if not query
            or query
            in "".join(
                [candidate.internal_id, candidate.display_name, candidate.detail, *candidate.aliases]
            ).casefold().replace(" ", "")
        ]
        if self._show_images:
            self._page_count = max(1, math.ceil(len(self._filtered) / self.PAGE_SIZE))
            self._page = min(self._page, self._page_count - 1)
            self._view_items = [self._candidate_view_item(candidate) for candidate in self._filtered]
            self._populate_cards()
            self.count_label.configure(
                text=f"命中 {len(self._filtered)} / 共 {len(self._all_candidates)} · 第 {self._page + 1} / {self._page_count} 页"
            )
            self._update_confirm_label()
            return
        assert self.tree is not None
        display = self._filtered[:250]
        self.tree.delete(*self.tree.get_children())
        for index, candidate in enumerate(display):
            self.tree.insert(
                "",
                "end",
                iid=str(index),
                values=(candidate.internal_id, candidate.display_name, candidate.detail),
            )
        suffix = "，仅显示前 250 条" if len(self._filtered) > len(display) else ""
        self.count_label.configure(text=f"命中 {len(self._filtered)} / 共 {len(self._all_candidates)} 条{suffix}")

    def _populate_cards(self) -> None:
        if self._cards_frame is None or self._card_pool is None or self._thumbnails is None:
            return
        self._card_frames = {}
        self._visible_cells = {}
        start = self._page * self.PAGE_SIZE
        page_items = self._filtered[start : start + self.PAGE_SIZE]
        self._page_visible_items = page_items
        self._page_thumbnail_items = self._view_items[start : start + self.PAGE_SIZE]
        if not page_items:
            self._card_pool.render([], self._update_skill_cell, lambda cell: cell.clear(), padx=5, pady=5)
            if self._empty_label is not None:
                self._empty_label.grid(row=0, column=0, columnspan=2, pady=40)
            self._thumbnails.cancel_pending()
        else:
            if self._empty_label is not None:
                self._empty_label.grid_remove()
            self._card_pool.render(
                page_items,
                self._update_skill_cell,
                lambda cell: cell.clear(),
                padx=5,
                pady=5,
            )
            self._thumbnails.load_page(
                self._view_items,
                self._page,
                self.PAGE_SIZE,
                self._on_thumbnail,
            )
        if hasattr(self, "_page_label"):
            self._page_label.configure(text=f"{self._page + 1} / {self._page_count}")
            self._prev_button.configure(state="normal" if self._page > 0 else "disabled")
            self._next_button.configure(state="normal" if self._page + 1 < self._page_count else "disabled")
        if self._canvas is not None:
            if self._scroll_job is not None:
                try:
                    self.after_cancel(self._scroll_job)
                except tk.TclError:
                    pass
            self._scroll_job = self.after_idle(self._finish_page_layout)

    def _finish_page_layout(self) -> None:
        self._scroll_job = None
        if self._canvas is not None:
            try:
                self._canvas.yview_moveto(0.0)
            except tk.TclError:
                pass

    def _confirm(self) -> None:
        if self._show_images:
            selected = [candidate for candidate in self._all_candidates if candidate.internal_id in self._selected_ids]
            if not selected:
                messagebox.showwarning("选择数据", "请先点击至少一张技能卡片。", parent=self)
                return
            self.result = selected if self.multiple else selected[:1]
            self.destroy()
            return
        assert self.tree is not None
        selected: list[PresetCatalogCandidate] = []
        for iid in self.tree.selection():
            try:
                selected.append(self._filtered[int(iid)])
            except (IndexError, ValueError):
                continue
        if not selected:
            messagebox.showwarning("选择数据", "请先选择至少一项。", parent=self)
            return
        self.result = selected if self.multiple else selected[:1]
        self.destroy()

    def _cancel(self) -> None:
        self.result = []
        self.destroy()

    def destroy(self) -> None:
        if self._filter_job is not None:
            try:
                self.after_cancel(self._filter_job)
            except tk.TclError:
                pass
            self._filter_job = None
        if self._scroll_job is not None:
            try:
                self.after_cancel(self._scroll_job)
            except tk.TclError:
                pass
            self._scroll_job = None
        if self._thumbnails is not None:
            self._thumbnails.destroy()
            self._thumbnails = None
        if self._canvas_scroll is not None:
            self._canvas_scroll.destroy()
            self._canvas_scroll = None
        super().destroy()


class SkillRuleEditDialog(tk.Toplevel):
    def __init__(self, parent: tk.Misc, rule: SkillPresetRule, *, ending: bool) -> None:
        super().__init__(parent)
        self.service = getattr(parent, "service", None)
        self.scenario_id = str(getattr(parent, "scenario_id", "") or "")
        self.learnable_scope = getattr(parent, "learnable_scope", None)
        self.rule = copy.deepcopy(rule)
        self.result: SkillPresetRule | None = None
        self.ending = bool(ending)
        self.title("编辑结局技能规则" if ending else "编辑闹钟技能规则")
        self.configure(bg=COLORS["background"])
        self.transient(parent.winfo_toplevel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        body = tk.Frame(self, bg=COLORS["surface"], highlightbackground=COLORS["border"], highlightthickness=1)
        body.pack(fill="both", expand=True, padx=16, pady=16)
        tk.Label(
            body,
            text=rule.display_name_snapshot or rule.skill_id,
            bg=COLORS["surface"],
            fg=COLORS["text"],
            font=("Microsoft YaHei UI", 12, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=14, pady=(14, 4))
        tk.Label(
            body,
            text=rule.skill_id,
            bg=COLORS["surface"],
            fg=COLORS["muted"],
            font=("Microsoft YaHei UI", 9),
        ).grid(row=1, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 10))

        row = 2
        self.priority_var = tk.StringVar(value=_skill_priority_label(rule.priority))
        ttk.Label(body, text="优先级别（1 最高）", style="Card.TLabel").grid(
            row=row, column=0, sticky="w", padx=14, pady=6
        )
        ttk.Combobox(
            body,
            textvariable=self.priority_var,
            values=[label for _level, label in SKILL_PRIORITY_LABELS],
            state="readonly",
            width=18,
        ).grid(row=row, column=1, sticky="w", pady=6)
        row += 1
        if ending:
            self.kind_var = tk.StringVar(value=SKILL_KIND_NAMES.get(rule.kind, "学习新技能"))
            ttk.Label(body, text="处理方式", style="Card.TLabel").grid(row=row, column=0, sticky="w", padx=14, pady=6)
            self.kind_combo = ttk.Combobox(
                body,
                textvariable=self.kind_var,
                values=list(SKILL_KIND_LABELS),
                state="readonly",
                width=16,
            )
            self.kind_combo.grid(
                row=row, column=1, sticky="w", pady=6
            )
            self.kind_combo.bind("<<ComboboxSelected>>", self._on_kind_selected)
            row += 1
            self.upgrade_from_var = tk.StringVar(value=rule.upgrade_from_id)
            ttk.Label(body, text="进阶前技能 ID（原技能）", style="Card.TLabel").grid(row=row, column=0, sticky="w", padx=14, pady=6)
            upgrade_row = tk.Frame(body, bg=COLORS["surface"])
            upgrade_row.grid(row=row, column=1, sticky="ew", pady=6, padx=(0, 14))
            upgrade_row.grid_columnconfigure(0, weight=1)
            ttk.Entry(upgrade_row, textvariable=self.upgrade_from_var, width=28).grid(
                row=0, column=0, sticky="ew"
            )
            ttk.Button(
                upgrade_row,
                text="匹配单圈",
                style="Compact.TButton",
                command=self._match_upgrade_source,
            ).grid(row=0, column=1, padx=(4, 0))
            ttk.Button(
                upgrade_row,
                text="选择原技能",
                style="Compact.TButton",
                command=self._choose_upgrade_source,
            ).grid(row=0, column=2, padx=(4, 0))
            row += 1
            self.reserve_var = tk.BooleanVar(value=bool(rule.reserve_first))
            ttk.Checkbutton(body, text="优先为后续技能预留技能点", variable=self.reserve_var).grid(
                row=row, column=1, sticky="w", pady=6
            )
            row += 1
        else:
            self.kind_var = None
            self.kind_combo = None
            self.upgrade_from_var = None
            self.reserve_var = None
        self.enabled_var = tk.BooleanVar(value=bool(rule.enabled))
        ttk.Checkbutton(body, text="启用此规则", variable=self.enabled_var).grid(row=row, column=1, sticky="w", pady=6)
        body.grid_columnconfigure(1, weight=1)

        actions = tk.Frame(self, bg=COLORS["background"])
        actions.pack(fill="x", padx=16, pady=(0, 14))
        ttk.Button(actions, text="确定", style="Accent.TButton", command=self._confirm).pack(side="right")
        ttk.Button(actions, text="取消", command=self._cancel).pack(side="right", padx=8)
        _center_dialog(self, parent, 680, 340 if ending else 230)
        self.grab_set()

    def _on_kind_selected(self, _event=None) -> None:
        if self.ending and self.kind_var is not None and self.kind_var.get() == "从已有技能进阶":
            if not str(self.upgrade_from_var.get() or "").strip():
                self._match_upgrade_source()

    def _match_upgrade_source(self) -> None:
        if self.service is None:
            messagebox.showinfo("无法匹配", "当前编辑上下文无法访问技能目录。", parent=self)
            return
        paired = self.service.paired_circle_skill_id(self.rule.skill_id)
        if not paired:
            messagebox.showinfo(
                "没有对应单圈",
                "当前目标技能不是可配对的双圈◎技能，请确认目标技能或手工选择原技能。",
                parent=self,
            )
            return
        self.upgrade_from_var.set(paired)

    def _choose_upgrade_source(self) -> None:
        if self.service is None:
            messagebox.showinfo("无法选择", "当前编辑上下文无法访问技能库。", parent=self)
            return
        dialog = PresetCatalogPickerDialog(
            self,
            self.service,
            "ending_skill",
            "选择进阶前技能",
            multiple=False,
            scenario_id=self.scenario_id,
            learnable_scope=self.learnable_scope,
        )
        self.wait_window(dialog)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        if dialog.result:
            self.upgrade_from_var.set(dialog.result[0].internal_id)

    def _confirm(self) -> None:
        priority = SKILL_PRIORITY_BY_LABEL.get(self.priority_var.get())
        if priority not in range(1, 5):
            messagebox.showerror("优先级别无效", "优先级别必须在第一级至第四级之间。", parent=self)
            return
        rule = copy.deepcopy(self.rule)
        rule.priority = priority
        rule.stage_level = priority
        rule.enabled = bool(self.enabled_var.get())
        if self.ending:
            rule.kind = SKILL_KIND_LABELS.get(self.kind_var.get(), "purchase") if self.kind_var else "purchase"
            rule.upgrade_from_id = str(self.upgrade_from_var.get() or "").strip() if self.upgrade_from_var else ""
            rule.reserve_first = bool(self.reserve_var.get()) if self.reserve_var else False
            if rule.kind == "upgrade" and not rule.upgrade_from_id:
                messagebox.showwarning("缺少原技能", "技能进阶规则必须填写进阶前的技能 ID。", parent=self)
                return
        self.result = rule
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()


class AlarmSkillPresetDialog(tk.Toplevel):
    POLICY_LABELS = {"没有可学习技能时跳过并继续重赛": "continue_retry"}

    def __init__(
        self,
        parent,
        service: "AppService",
        account_id: str,
        on_changed=None,
        *,
        scenario_id: str = "",
        learnable_scope: dict | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.account_id = account_id
        self.on_changed = on_changed
        self.scenario_id = str(scenario_id or "").strip()
        self.learnable_scope = dict(learnable_scope) if learnable_scope is not None else None
        self._preset_map: dict[str, str] = {}
        self._loaded_id: str | None = None
        self._rules: list[SkillPresetRule] = []
        self._skill_image_paths, _skill_names = _catalog_asset_maps(service, "alarm_skill")
        self.title("闹钟技能方案")
        self.configure(bg=COLORS["background"])
        self.transient(parent.winfo_toplevel())
        self.minsize(780, 560)
        self.protocol("WM_DELETE_WINDOW", self._close)

        tk.Label(self, text="闹钟技能方案", bg=COLORS["background"], fg=COLORS["text"], font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w", padx=20, pady=(16, 2))
        tk.Label(
            self,
            text="比赛失败后按第一级至第四级优先度选择技能，同级内优先提示等级 Lv5、Lv4；同一级内的技能不分先后。",
            bg=COLORS["background"],
            fg=COLORS["muted"],
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", padx=20, pady=(0, 10))

        bar = tk.Frame(self, bg=COLORS["surface"], highlightbackground=COLORS["border"], highlightthickness=1)
        bar.pack(fill="x", padx=20, pady=(0, 10))
        ttk.Label(bar, text="已保存方案", style="Card.TLabel").pack(side="left", padx=(12, 6), pady=9)
        self.preset_combo = ttk.Combobox(bar, state="readonly", width=38)
        self.preset_combo.pack(side="left")
        self.preset_combo.bind("<<ComboboxSelected>>", lambda _event: self._load_selected())
        ttk.Button(bar, text="新建", style="Compact.TButton", command=self._new_preset).pack(side="left", padx=(8, 2))
        ttk.Button(bar, text="删除", style="Compact.Danger.TButton", command=self._delete_selected).pack(side="left", padx=2)

        self.detail_scroll = _ScrollableDialogBody(self, background=COLORS["background"])
        self.detail_scroll.pack(fill="both", expand=True, padx=20)
        detail = tk.Frame(
            self.detail_scroll.content,
            bg=COLORS["surface"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        detail.pack(fill="x")
        identity = tk.Frame(detail, bg=COLORS["surface"])
        identity.pack(fill="x", padx=12, pady=(12, 8))
        ttk.Label(identity, text="方案名称", style="Card.TLabel").pack(side="left")
        self.name_var = tk.StringVar(value="闹钟技能方案")
        ttk.Entry(identity, textvariable=self.name_var, width=30).pack(side="left", padx=(6, 16))
        self.enabled_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(identity, text="启用此方案", variable=self.enabled_var).pack(side="left")
        ttk.Label(identity, text="无可学技能", style="Card.TLabel").pack(side="left", padx=(16, 6))
        self.policy_var = tk.StringVar(value="没有可学习技能时暂停")
        ttk.Combobox(identity, textvariable=self.policy_var, values=list(self.POLICY_LABELS), state="readonly", width=26).pack(side="left")

        priority_bar = tk.Frame(detail, bg=COLORS["surface"])
        priority_bar.pack(fill="x", padx=12, pady=(0, 5))
        ttk.Label(priority_bar, text="新技能加入级别", style="Card.TLabel").pack(side="left")
        self.add_priority_var = tk.StringVar(value=SKILL_PRIORITY_LABELS[0][1])
        ttk.Combobox(
            priority_bar,
            textvariable=self.add_priority_var,
            values=[label for _level, label in SKILL_PRIORITY_LABELS],
            state="readonly",
            width=16,
        ).pack(side="left", padx=(6, 12))
        ttk.Label(
            priority_bar,
            text="1 级最高、4 级最低；同一级内技能不分先后",
            style="CardMuted.TLabel",
        ).pack(side="left")

        toolbar = tk.Frame(detail, bg=COLORS["surface"])
        toolbar.pack(fill="x", padx=12, pady=(0, 5))
        ttk.Button(toolbar, text="从技能库添加", style="Compact.Accent.TButton", command=self._add_from_catalog).pack(side="left")
        ttk.Button(toolbar, text="手动添加 ID", style="Compact.TButton", command=self._manual_add).pack(side="left", padx=(6, 0))
        ttk.Button(toolbar, text="编辑", style="Compact.TButton", command=self._edit_selected).pack(side="left", padx=(6, 0))
        ttk.Button(toolbar, text="移除", style="Compact.Danger.TButton", command=self._remove_selected).pack(side="left", padx=(6, 0))
        ttk.Button(toolbar, text="提高一级", style="Compact.TButton", command=lambda: self._change_selected_priority(-1)).pack(side="left", padx=(6, 0))
        ttk.Button(toolbar, text="降低一级", style="Compact.TButton", command=lambda: self._change_selected_priority(1)).pack(side="left", padx=(6, 0))
        self.rules_tree = ttk.Treeview(
            detail,
            columns=("level", "name", "state"),
            show=("tree", "headings"),
            height=10,
            selectmode="browse",
        )
        self.rules_tree.heading("#0", text="技能图像")
        self.rules_tree.column("#0", width=52, minwidth=48, stretch=False, anchor="center")
        for key, label, width in (("level", "优先级别", 125), ("name", "技能名称", 330), ("state", "状态", 70)):
            self.rules_tree.heading(key, text=label)
            self.rules_tree.column(key, width=width, anchor="center" if key in {"level", "state"} else "w")
        self.rules_tree.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self.rules_tree.bind("<<TreeviewSelect>>", self._on_rule_selected)
        self._rule_loader = TreeThumbnailLoader(
            self.rules_tree,
            service.paths.cache_dir,
            size=(24, 24),
            cache_subdir="preset_skill_icons",
        )
        ttk.Label(
            detail,
            text="方案保存四级优先度与无可学技能策略；同一优先级别组中的技能没有先后顺序。",
            style="CardMuted.TLabel",
        ).pack(anchor="w", padx=12, pady=(0, 8))

        self.detail_scroll.bind_mousewheel()
        actions = tk.Frame(self, bg=COLORS["background"])
        self.actions_frame = actions
        actions.pack(fill="x", padx=20, pady=12)
        self.save_button = ttk.Button(actions, text="保存方案", style="Accent.TButton", command=self._save)
        self.save_button.pack(side="left")
        self.status_label = ttk.Label(actions, text="", style="Muted.TLabel")
        self.status_label.pack(side="left", padx=10)
        ttk.Button(actions, text="关闭", command=self._close).pack(side="right")
        self._reload_presets()
        _center_dialog(self, parent, 860, 630)
        self.grab_set()

    def _reload_presets(self, select_id: str | None = None) -> None:
        presets = self.service.alarm_skill_presets.list(self.account_id)
        self._preset_map = {f"{item.name} · {item.preset_id[-6:]}": item.preset_id for item in presets}
        self.preset_combo.configure(values=list(self._preset_map))
        if select_id:
            label = next((key for key, value in self._preset_map.items() if value == select_id), "")
            if label:
                self.preset_combo.set(label)
                self._load_selected()
                return
        if self._preset_map:
            self.preset_combo.set(next(iter(self._preset_map)))
            self._load_selected()
        else:
            self.preset_combo.set("")
            self._new_preset()

    def _load_selected(self) -> None:
        preset_id = self._preset_map.get(self.preset_combo.get())
        preset = self.service.alarm_skill_presets.get(preset_id) if preset_id else None
        if preset is None:
            return
        self._loaded_id = preset.preset_id
        self.name_var.set(preset.name)
        self.enabled_var.set(bool(preset.enabled))
        self.policy_var.set(next((label for label, value in self.POLICY_LABELS.items() if value == preset.no_match_policy), "没有可学习技能时跳过并继续重赛"))
        self._rules = _normalized_skill_rules(copy.deepcopy(preset.rules))
        self.add_priority_var.set(SKILL_PRIORITY_LABELS[0][1])
        self._refresh_tree()

    def _new_preset(self) -> None:
        self._loaded_id = None
        self.name_var.set("闹钟技能方案")
        self.enabled_var.set(False)
        self.policy_var.set("没有可学习技能时跳过并继续重赛")
        self._rules = []
        self.add_priority_var.set(SKILL_PRIORITY_LABELS[0][1])
        self._refresh_tree()
        self.status_label.configure(text="正在新建方案")

    def _refresh_tree(self) -> None:
        self.rules_tree.delete(*self.rules_tree.get_children())
        if not self._rules:
            self.rules_tree.insert("", "end", iid="empty", text="", values=("—", "尚未添加技能", "—"))
            self._rule_loader.set_items([])
            return
        for index, rule in enumerate(self._rules):
            self.rules_tree.insert(
                "",
                "end",
                iid=str(index),
                text="",
                values=(_skill_priority_label(rule.priority), rule.display_name_snapshot or rule.skill_id, "启用" if rule.enabled else "停用"),
            )
        self._rule_loader.set_items(
            [
                CardViewItem(
                    key=rule.skill_id,
                    title=rule.display_name_snapshot,
                    subtitle="",
                    image_path=self._skill_image_paths.get(rule.skill_id),
                )
                for rule in self._rules
            ]
        )

    def _add_candidates(self, candidates: list[PresetCatalogCandidate]) -> None:
        existing = {rule.skill_id for rule in self._rules}
        priority = SKILL_PRIORITY_BY_LABEL.get(self.add_priority_var.get(), 1)
        for candidate in candidates:
            if candidate.internal_id in existing:
                continue
            self._rules.append(
                SkillPresetRule(
                    skill_id=candidate.internal_id,
                    display_name_snapshot=candidate.display_name,
                    priority=priority,
                    metadata={"source_category": candidate.category},
                )
            )
            existing.add(candidate.internal_id)
        self._rules = _normalized_skill_rules(self._rules)
        self._refresh_tree()

    def _add_from_catalog(self) -> None:
        dialog = PresetCatalogPickerDialog(
            self,
            self.service,
            "alarm_skill",
            "从技能库添加闹钟技能",
            scenario_id=self.scenario_id,
            learnable_scope=self.learnable_scope,
            existing_skill_ids=(rule.skill_id for rule in self._rules),
        )
        self.wait_window(dialog)
        self._add_candidates(dialog.result)

    def _manual_add(self) -> None:
        skill_id = simpledialog.askstring("手动添加技能", "技能内部 ID：", parent=self)
        if not skill_id or not skill_id.strip():
            return
        self._add_candidates([PresetCatalogCandidate(skill_id.strip(), skill_id.strip(), "skill")])

    def _selected_index(self) -> int | None:
        selection = self.rules_tree.selection()
        if not selection or not selection[0].isdigit():
            return None
        index = int(selection[0])
        return index if 0 <= index < len(self._rules) else None

    def _edit_selected(self) -> None:
        index = self._selected_index()
        if index is None:
            return
        dialog = SkillRuleEditDialog(self, self._rules[index], ending=False)
        self.wait_window(dialog)
        if dialog.result is not None:
            self._rules[index] = dialog.result
            self._rules = _normalized_skill_rules(self._rules)
            self._refresh_tree()

    def _remove_selected(self) -> None:
        index = self._selected_index()
        if index is not None:
            self._rules.pop(index)
            self._refresh_tree()

    def _on_rule_selected(self, _event=None) -> None:
        index = self._selected_index()
        if index is not None:
            self.add_priority_var.set(_skill_priority_label(self._rules[index].priority))

    def _change_selected_priority(self, delta: int) -> None:
        index = self._selected_index()
        if index is None:
            return
        rule = self._rules[index]
        priority = _normalize_skill_priority(int(rule.priority or 1) + int(delta))
        if priority == rule.priority:
            return
        skill_id = rule.skill_id
        rule.priority = priority
        self._rules = _normalized_skill_rules(self._rules)
        self._refresh_tree()
        target = next((i for i, item in enumerate(self._rules) if item.skill_id == skill_id), None)
        if target is not None:
            self.rules_tree.selection_set(str(target))
            self.add_priority_var.set(_skill_priority_label(priority))

    def _save(self) -> None:
        preset_id = self._loaded_id or f"alarm_skill_{uuid.uuid4().hex[:12]}"
        self._rules = _normalized_skill_rules(self._rules)
        existing = self.service.alarm_skill_presets.get(preset_id) if self._loaded_id else None
        preset = AlarmSkillPreset(
            preset_id=preset_id,
            account_id=self.account_id,
            name=self.name_var.get().strip(),
            enabled=bool(self.enabled_var.get()),
            rules=copy.deepcopy(self._rules),
            preferred_hint_levels=list(existing.preferred_hint_levels) if existing else [5, 4],
            no_match_policy=self.POLICY_LABELS.get(self.policy_var.get(), "continue_retry"),
            metadata=dict(existing.metadata) if existing else {},
        )
        errors = self.service.validate_alarm_skill_preset(preset)
        if errors:
            messagebox.showwarning("方案无效", "\n".join(f"· {item}" for item in errors), parent=self)
            return
        self.service.alarm_skill_presets.save(preset)
        self._loaded_id = preset_id
        self.status_label.configure(text=f"已保存：{preset.name}")
        self._reload_presets(select_id=preset_id)
        if self.on_changed is not None:
            self.on_changed()

    def _delete_selected(self) -> None:
        preset_id = self._preset_map.get(self.preset_combo.get())
        if not preset_id or not messagebox.askyesno("删除方案", "确定删除选中的闹钟技能方案吗？", parent=self):
            return
        self.service.alarm_skill_presets.delete(preset_id)
        self._loaded_id = None
        self._reload_presets()
        if self.on_changed is not None:
            self.on_changed()

    def _close(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


class EndingSkillPresetDialog(tk.Toplevel):
    def __init__(
        self,
        parent,
        service: "AppService",
        account_id: str,
        on_changed=None,
        *,
        scenario_id: str = "",
        learnable_scope: dict | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.account_id = account_id
        self.on_changed = on_changed
        self.scenario_id = str(scenario_id or "").strip()
        self.learnable_scope = dict(learnable_scope) if learnable_scope is not None else None
        self._preset_map: dict[str, str] = {}
        self._loaded_id: str | None = None
        self._rules: list[SkillPresetRule] = []
        self._skill_image_paths, self._skill_names = _catalog_asset_maps(service, "ending_skill")
        self.title("结局技能方案")
        self.configure(bg=COLORS["background"])
        self.transient(parent.winfo_toplevel())
        self.minsize(820, 560)
        self.protocol("WM_DELETE_WINDOW", self._close)

        tk.Label(self, text="结局技能方案", bg=COLORS["background"], fg=COLORS["text"], font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w", padx=20, pady=(16, 2))
        tk.Label(
            self,
            text="按第一级至第四级优先度处理学习与已有技能进阶（含 ○→◎ 双圈升级），并为尚未购买的高优先级技能预留点数；同一级内技能不分先后。",
            bg=COLORS["background"],
            fg=COLORS["muted"],
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", padx=20, pady=(0, 10))

        bar = tk.Frame(self, bg=COLORS["surface"], highlightbackground=COLORS["border"], highlightthickness=1)
        bar.pack(fill="x", padx=20, pady=(0, 10))
        ttk.Label(bar, text="已保存方案", style="Card.TLabel").pack(side="left", padx=(12, 6), pady=9)
        self.preset_combo = ttk.Combobox(bar, state="readonly", width=38)
        self.preset_combo.pack(side="left")
        self.preset_combo.bind("<<ComboboxSelected>>", lambda _event: self._load_selected())
        ttk.Button(bar, text="新建", style="Compact.TButton", command=self._new_preset).pack(side="left", padx=(8, 2))
        ttk.Button(bar, text="删除", style="Compact.Danger.TButton", command=self._delete_selected).pack(side="left", padx=2)

        self.detail_scroll = _ScrollableDialogBody(self, background=COLORS["background"])
        self.detail_scroll.pack(fill="both", expand=True, padx=20)
        detail = tk.Frame(
            self.detail_scroll.content,
            bg=COLORS["surface"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        detail.pack(fill="x")
        identity = tk.Frame(detail, bg=COLORS["surface"])
        identity.pack(fill="x", padx=12, pady=(12, 8))
        ttk.Label(identity, text="方案名称", style="Card.TLabel").pack(side="left")
        self.name_var = tk.StringVar(value="结局技能方案")
        ttk.Entry(identity, textvariable=self.name_var, width=32).pack(side="left", padx=(6, 16))
        self.enabled_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(identity, text="启用此方案", variable=self.enabled_var).pack(side="left")

        priority_bar = tk.Frame(detail, bg=COLORS["surface"])
        priority_bar.pack(fill="x", padx=12, pady=(0, 5))
        ttk.Label(priority_bar, text="新技能加入级别", style="Card.TLabel").pack(side="left")
        self.add_priority_var = tk.StringVar(value=SKILL_PRIORITY_LABELS[0][1])
        ttk.Combobox(
            priority_bar,
            textvariable=self.add_priority_var,
            values=[label for _level, label in SKILL_PRIORITY_LABELS],
            state="readonly",
            width=16,
        ).pack(side="left", padx=(6, 12))
        ttk.Label(
            priority_bar,
            text="1 级最高、4 级最低；同一级内技能不分先后",
            style="CardMuted.TLabel",
        ).pack(side="left")

        toolbar = tk.Frame(detail, bg=COLORS["surface"])
        toolbar.pack(fill="x", padx=12, pady=(0, 5))
        ttk.Button(toolbar, text="从技能库添加", style="Compact.Accent.TButton", command=self._add_from_catalog).pack(side="left")
        ttk.Button(toolbar, text="手动添加 ID", style="Compact.TButton", command=self._manual_add).pack(side="left", padx=(6, 0))
        ttk.Button(
            toolbar,
            text="生成双圈升级",
            style="Compact.TButton",
            command=self._generate_upgrade_rules,
        ).pack(side="left", padx=(6, 0))
        ttk.Button(toolbar, text="编辑规则", style="Compact.TButton", command=self._edit_selected).pack(side="left", padx=(6, 0))
        ttk.Button(toolbar, text="移除", style="Compact.Danger.TButton", command=self._remove_selected).pack(side="left", padx=(6, 0))
        ttk.Button(toolbar, text="提高一级", style="Compact.TButton", command=lambda: self._change_selected_priority(-1)).pack(side="left", padx=(6, 0))
        ttk.Button(toolbar, text="降低一级", style="Compact.TButton", command=lambda: self._change_selected_priority(1)).pack(side="left", padx=(6, 0))
        self.rules_tree = ttk.Treeview(
            detail,
            columns=("level", "kind", "name", "upgrade", "reserve"),
            show=("tree", "headings"),
            height=10,
            selectmode="browse",
        )
        self.rules_tree.heading("#0", text="技能图像")
        self.rules_tree.column("#0", width=52, minwidth=48, stretch=False, anchor="center")
        columns = (
            ("level", "优先级别", 125),
            ("kind", "处理", 100),
            ("name", "技能名称", 250),
            ("upgrade", "进阶来源", 150),
            ("reserve", "预留", 52),
        )
        for key, label, width in columns:
            self.rules_tree.heading(key, text=label)
            self.rules_tree.column(key, width=width, anchor="center" if key in {"level", "reserve"} else "w")
        self.rules_tree.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self.rules_tree.bind("<<TreeviewSelect>>", self._on_rule_selected)
        self._rule_loader = TreeThumbnailLoader(
            self.rules_tree,
            service.paths.cache_dir,
            size=(24, 24),
            cache_subdir="preset_skill_icons",
        )
        ttk.Label(
            detail,
            text="方案保存四级优先度、处理方式与预留标记；技能价格、提示等级和可购买状态在育成运行时读取。",
            style="CardMuted.TLabel",
        ).pack(anchor="w", padx=12, pady=(0, 8))

        self.detail_scroll.bind_mousewheel()
        actions = tk.Frame(self, bg=COLORS["background"])
        self.actions_frame = actions
        actions.pack(fill="x", padx=20, pady=12)
        self.save_button = ttk.Button(actions, text="保存方案", style="Accent.TButton", command=self._save)
        self.save_button.pack(side="left")
        self.status_label = ttk.Label(actions, text="", style="Muted.TLabel")
        self.status_label.pack(side="left", padx=10)
        ttk.Button(actions, text="关闭", command=self._close).pack(side="right")
        self._reload_presets()
        _center_dialog(self, parent, 920, 630)
        self.grab_set()

    def _reload_presets(self, select_id: str | None = None) -> None:
        presets = self.service.ending_skill_presets.list(self.account_id)
        self._preset_map = {f"{item.name} · {item.preset_id[-6:]}": item.preset_id for item in presets}
        self.preset_combo.configure(values=list(self._preset_map))
        if select_id:
            label = next((key for key, value in self._preset_map.items() if value == select_id), "")
            if label:
                self.preset_combo.set(label)
                self._load_selected()
                return
        if self._preset_map:
            self.preset_combo.set(next(iter(self._preset_map)))
            self._load_selected()
        else:
            self.preset_combo.set("")
            self._new_preset()

    def _load_selected(self) -> None:
        preset_id = self._preset_map.get(self.preset_combo.get())
        preset = self.service.ending_skill_presets.get(preset_id) if preset_id else None
        if preset is None:
            return
        self._loaded_id = preset.preset_id
        self.name_var.set(preset.name)
        self.enabled_var.set(bool(preset.enabled))
        self._rules = _normalized_skill_rules(copy.deepcopy(preset.rules), ending=True)
        self.add_priority_var.set(SKILL_PRIORITY_LABELS[0][1])
        self._refresh_tree()

    def _new_preset(self) -> None:
        self._loaded_id = None
        self.name_var.set("结局技能方案")
        self.enabled_var.set(False)
        self._rules = []
        self.add_priority_var.set(SKILL_PRIORITY_LABELS[0][1])
        self._refresh_tree()
        self.status_label.configure(text="正在新建方案")

    def _refresh_tree(self) -> None:
        self.rules_tree.delete(*self.rules_tree.get_children())
        if not self._rules:
            self.rules_tree.insert("", "end", iid="empty", text="", values=("—", "尚未添加技能", "—", "—", "—"))
            self._rule_loader.set_items([])
            return
        for index, rule in enumerate(self._rules):
            self.rules_tree.insert(
                "",
                "end",
                iid=str(index),
                text="",
                values=(
                    _skill_priority_label(rule.priority),
                    SKILL_KIND_NAMES.get(rule.kind, rule.kind),
                    rule.display_name_snapshot or "—",
                    self._skill_names.get(rule.upgrade_from_id, rule.upgrade_from_id or "—"),
                    "是" if rule.reserve_first else "否",
                ),
            )
        self._rule_loader.set_items(
            [
                CardViewItem(
                    key=rule.skill_id,
                    title=rule.display_name_snapshot,
                    subtitle="",
                    image_path=self._skill_image_paths.get(rule.skill_id),
                )
                for rule in self._rules
            ]
        )

    def _add_candidates(self, candidates: list[PresetCatalogCandidate]) -> None:
        existing = {rule.skill_id for rule in self._rules}
        priority = SKILL_PRIORITY_BY_LABEL.get(self.add_priority_var.get(), 1)
        for candidate in candidates:
            if candidate.internal_id in existing:
                continue
            self._rules.append(
                SkillPresetRule(
                    skill_id=candidate.internal_id,
                    display_name_snapshot=candidate.display_name,
                    priority=priority,
                    stage_level=priority,
                    kind="purchase",
                    metadata={"source_category": candidate.category},
                )
            )
            existing.add(candidate.internal_id)
        self._rules = _normalized_skill_rules(self._rules, ending=True)
        self._refresh_tree()

    def _add_from_catalog(self) -> None:
        dialog = PresetCatalogPickerDialog(
            self,
            self.service,
            "ending_skill",
            "从技能库添加结局技能",
            scenario_id=self.scenario_id,
            learnable_scope=self.learnable_scope,
            existing_skill_ids=(rule.skill_id for rule in self._rules),
        )
        self.wait_window(dialog)
        self._add_candidates(dialog.result)

    def _manual_add(self) -> None:
        skill_id = simpledialog.askstring("手动添加技能", "技能内部 ID：", parent=self)
        if not skill_id or not skill_id.strip():
            return
        self._add_candidates([PresetCatalogCandidate(skill_id.strip(), skill_id.strip(), "skill")])

    def _generate_upgrade_rules(self) -> None:
        existing = {rule.skill_id for rule in self._rules}
        added = 0
        for rule in list(self._rules):
            if rule.kind != "purchase":
                continue
            name = str(self._skill_names.get(rule.skill_id) or rule.display_name_snapshot or "").strip()
            if not name.endswith(("○", "〇")):
                continue
            paired_id = self.service.paired_circle_skill_id(rule.skill_id)
            if not paired_id or paired_id in existing:
                continue
            paired_name = str(self._skill_names.get(paired_id) or paired_id)
            self._rules.append(
                SkillPresetRule(
                    skill_id=paired_id,
                    display_name_snapshot=paired_name,
                    priority=rule.priority,
                    stage_level=rule.priority,
                    kind="upgrade",
                    upgrade_from_id=rule.skill_id,
                    enabled=rule.enabled,
                )
            )
            existing.add(paired_id)
            added += 1
        self._rules = _normalized_skill_rules(self._rules, ending=True)
        self._refresh_tree()
        if added:
            self.status_label.configure(text=f"已生成 {added} 条双圈升级规则，请检查并保存")
        else:
            self.status_label.configure(text="没有可新增的双圈升级规则")

    def _selected_index(self) -> int | None:
        selection = self.rules_tree.selection()
        if not selection or not selection[0].isdigit():
            return None
        index = int(selection[0])
        return index if 0 <= index < len(self._rules) else None

    def _edit_selected(self) -> None:
        index = self._selected_index()
        if index is None:
            return
        dialog = SkillRuleEditDialog(self, self._rules[index], ending=True)
        self.wait_window(dialog)
        if dialog.result is not None:
            self._rules[index] = dialog.result
            self._rules = _normalized_skill_rules(self._rules, ending=True)
            self._refresh_tree()

    def _remove_selected(self) -> None:
        index = self._selected_index()
        if index is not None:
            self._rules.pop(index)
            self._refresh_tree()

    def _on_rule_selected(self, _event=None) -> None:
        index = self._selected_index()
        if index is not None:
            self.add_priority_var.set(_skill_priority_label(self._rules[index].priority))

    def _change_selected_priority(self, delta: int) -> None:
        index = self._selected_index()
        if index is None:
            return
        rule = self._rules[index]
        priority = _normalize_skill_priority(int(rule.priority or 1) + int(delta))
        if priority == rule.priority:
            return
        skill_id = rule.skill_id
        rule.priority = priority
        rule.stage_level = priority
        self._rules = _normalized_skill_rules(self._rules, ending=True)
        self._refresh_tree()
        target = next((i for i, item in enumerate(self._rules) if item.skill_id == skill_id), None)
        if target is not None:
            self.rules_tree.selection_set(str(target))
            self.add_priority_var.set(_skill_priority_label(priority))

    def _save(self) -> None:
        preset_id = self._loaded_id or f"ending_skill_{uuid.uuid4().hex[:12]}"
        self._rules = _normalized_skill_rules(self._rules, ending=True)
        existing = self.service.ending_skill_presets.get(preset_id) if self._loaded_id else None
        preset = EndingSkillPreset(
            preset_id=preset_id,
            account_id=self.account_id,
            name=self.name_var.get().strip(),
            enabled=bool(self.enabled_var.get()),
            rules=copy.deepcopy(self._rules),
            metadata=dict(existing.metadata) if existing else {},
        )
        errors = self.service.validate_ending_skill_preset(preset)
        if errors:
            messagebox.showwarning("方案无效", "\n".join(f"· {item}" for item in errors), parent=self)
            return
        self.service.ending_skill_presets.save(preset)
        self._loaded_id = preset_id
        self.status_label.configure(text=f"已保存：{preset.name}")
        self._reload_presets(select_id=preset_id)
        if self.on_changed is not None:
            self.on_changed()

    def _delete_selected(self) -> None:
        preset_id = self._preset_map.get(self.preset_combo.get())
        if not preset_id or not messagebox.askyesno("删除方案", "确定删除选中的结局技能方案吗？", parent=self):
            return
        self.service.ending_skill_presets.delete(preset_id)
        self._loaded_id = None
        self._reload_presets()
        if self.on_changed is not None:
            self.on_changed()

    def _close(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


class FactorTargetEditDialog(tk.Toplevel):
    def __init__(self, parent: tk.Misc, target: InheritanceFactorTarget) -> None:
        super().__init__(parent)
        self.target = copy.deepcopy(target)
        self.result: InheritanceFactorTarget | None = None
        self.title("编辑因子目标")
        self.configure(bg=COLORS["background"])
        self.transient(parent.winfo_toplevel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        body = tk.Frame(self, bg=COLORS["surface"], highlightbackground=COLORS["border"], highlightthickness=1)
        body.pack(fill="both", expand=True, padx=16, pady=16)
        tk.Label(body, text=target.display_name_snapshot or target.factor_id, bg=COLORS["surface"], fg=COLORS["text"], font=("Microsoft YaHei UI", 12, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", padx=14, pady=(14, 2))
        tk.Label(body, text=target.factor_id, bg=COLORS["surface"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9)).grid(row=1, column=0, columnspan=2, sticky="w", padx=14, pady=(0, 10))
        self.priority_var = tk.StringVar(value=str(target.priority))
        self.count_var = tk.StringVar(value=str(target.min_count))
        self.level_var = tk.StringVar(value=str(target.min_level))
        for row, (label, variable, low, high) in enumerate(
            (
                ("优先级（1 最高）", self.priority_var, 1, 4),
                ("最低数量", self.count_var, 1, 9),
                ("最低等级", self.level_var, 1, 5),
            ),
            start=2,
        ):
            ttk.Label(body, text=label, style="Card.TLabel").grid(row=row, column=0, sticky="w", padx=14, pady=6)
            tk.Spinbox(body, from_=low, to=high, textvariable=variable, width=10, relief="flat", bg="white").grid(row=row, column=1, sticky="w", pady=6)
        self.enabled_var = tk.BooleanVar(value=bool(target.enabled))
        ttk.Checkbutton(body, text="启用此因子目标", variable=self.enabled_var).grid(row=5, column=1, sticky="w", pady=6)
        actions = tk.Frame(self, bg=COLORS["background"])
        actions.pack(fill="x", padx=16, pady=(0, 14))
        ttk.Button(actions, text="确定", style="Accent.TButton", command=self._confirm).pack(side="right")
        ttk.Button(actions, text="取消", command=self._cancel).pack(side="right", padx=8)
        _center_dialog(self, parent, 480, 320)
        self.grab_set()

    def _confirm(self) -> None:
        try:
            priority = int(self.priority_var.get())
            count = int(self.count_var.get())
            level = int(self.level_var.get())
        except ValueError:
            messagebox.showerror("数值无效", "优先级、数量和等级必须是整数。", parent=self)
            return
        if priority not in range(1, 5) or count < 1 or level not in range(1, 6):
            messagebox.showwarning("数值范围无效", "优先级须为 1～4，数量须大于 0，等级须为 1～5。", parent=self)
            return
        target = copy.deepcopy(self.target)
        target.priority = priority
        target.min_count = count
        target.min_level = level
        target.enabled = bool(self.enabled_var.get())
        self.result = target
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()


class StarRequirementEditDialog(tk.Toplevel):
    def __init__(self, parent: tk.Misc, requirement: InheritanceStarRequirement) -> None:
        super().__init__(parent)
        self.requirement = copy.deepcopy(requirement)
        self.result: InheritanceStarRequirement | None = None
        self.title("编辑星级要求")
        self.configure(bg=COLORS["background"])
        self.transient(parent.winfo_toplevel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        body = tk.Frame(self, bg=COLORS["surface"], highlightbackground=COLORS["border"], highlightthickness=1)
        body.pack(fill="both", expand=True, padx=16, pady=16)
        type_names = {
            FactorType.BLUE.value: "蓝色因子",
            FactorType.PINK.value: "粉色因子",
            FactorType.GREEN.value: "绿色因子",
        }
        self._type_map = {label: value for value, label in type_names.items()}
        self.type_var = tk.StringVar(value=type_names.get(requirement.factor_type.value, "粉色因子"))
        self.stars_var = tk.StringVar(value=str(requirement.min_stars))
        self.factor_var = tk.StringVar(value=requirement.factor_id)
        ttk.Label(body, text="因子类型", style="Card.TLabel").grid(row=0, column=0, sticky="w", padx=14, pady=(14, 6))
        ttk.Combobox(body, textvariable=self.type_var, values=list(self._type_map), state="readonly", width=18).grid(row=0, column=1, sticky="w", pady=(14, 6), padx=(0, 14))
        ttk.Label(body, text="最低星级", style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=14, pady=6)
        tk.Spinbox(body, from_=0, to=9, textvariable=self.stars_var, width=10, relief="flat", bg="white").grid(row=1, column=1, sticky="w", pady=6)
        ttk.Label(body, text="指定因子 ID（可选）", style="Card.TLabel").grid(row=2, column=0, sticky="w", padx=14, pady=6)
        ttk.Entry(body, textvariable=self.factor_var, width=28).grid(row=2, column=1, sticky="ew", pady=6, padx=(0, 14))
        actions = tk.Frame(self, bg=COLORS["background"])
        actions.pack(fill="x", padx=16, pady=(0, 14))
        ttk.Button(actions, text="确定", style="Accent.TButton", command=self._confirm).pack(side="right")
        ttk.Button(actions, text="取消", command=self._cancel).pack(side="right", padx=8)
        _center_dialog(self, parent, 480, 260)
        self.grab_set()

    def _confirm(self) -> None:
        try:
            stars = int(self.stars_var.get() or "0")
        except ValueError:
            messagebox.showerror("星级无效", "最低星级必须是 0～9 的整数。", parent=self)
            return
        if stars not in range(10):
            messagebox.showwarning("星级无效", "最低星级必须在 0～9 之间。", parent=self)
            return
        requirement = copy.deepcopy(self.requirement)
        requirement.factor_type = FactorType(self._type_map.get(self.type_var.get(), FactorType.PINK.value))
        requirement.min_stars = stars
        requirement.factor_id = self.factor_var.get().strip()
        self.result = requirement
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()


class ConfigurationScanSnapshotDialog(tk.Toplevel):
    """Browse saved configuration scans and curate effective white factors."""

    def __init__(
        self,
        parent,
        service: "AppService",
        account_id: str,
        *,
        selected_id: str = "",
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.account_id = account_id
        self.result: str | None = None
        self._snapshot_map: dict[str, str] = {}
        self._loaded_id: str | None = None
        self._factor_ids: list[str] = []
        factor_models = service.catalog.list_models("white_factor")
        self._factor_names = {item.internal_id: item.canonical_name for item in factor_models}

        self.title("扫描白因子快照")
        self.configure(bg=COLORS["background"])
        self.transient(parent.winfo_toplevel())
        self.minsize(760, 520)
        self.protocol("WM_DELETE_WINDOW", self._close)

        tk.Label(
            self,
            text="扫描白因子快照",
            bg=COLORS["background"],
            fg=COLORS["text"],
            font=("Microsoft YaHei UI", 15, "bold"),
        ).pack(anchor="w", padx=20, pady=(14, 2))
        tk.Label(
            self,
            text="选择历史扫描结果作为技能学习范围；可补充或移除识别遗漏的白因子。",
            bg=COLORS["background"],
            fg=COLORS["muted"],
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", padx=20, pady=(0, 8))

        bar = tk.Frame(
            self,
            bg=COLORS["surface"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        bar.pack(fill="x", padx=20, pady=(0, 8))
        ttk.Label(bar, text="历史快照", style="Card.TLabel").pack(
            side="left", padx=(12, 6), pady=8
        )
        self.snapshot_combo = ttk.Combobox(bar, state="readonly", width=46)
        self.snapshot_combo.pack(side="left")
        self.snapshot_combo.bind("<<ComboboxSelected>>", lambda _event: self._load_selected())
        ttk.Button(
            bar,
            text="刷新",
            style="Compact.TButton",
            command=lambda: self._reload_snapshots(self._loaded_id),
        ).pack(side="left", padx=(8, 2))
        ttk.Button(
            bar,
            text="删除快照",
            style="Compact.Danger.TButton",
            command=self._delete_selected,
        ).pack(side="left", padx=2)

        detail = tk.Frame(
            self,
            bg=COLORS["surface"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        detail.pack(fill="both", expand=True, padx=20, pady=(0, 8))
        identity = tk.Frame(detail, bg=COLORS["surface"])
        identity.pack(fill="x", padx=12, pady=(10, 4))
        ttk.Label(identity, text="快照名称", style="Card.TLabel").pack(side="left")
        self.name_var = tk.StringVar()
        self.name_entry = ttk.Entry(identity, textvariable=self.name_var, width=42)
        self.name_entry.pack(side="left", padx=(6, 10))
        self.summary_label = ttk.Label(identity, text="", style="CardMuted.TLabel")
        self.summary_label.pack(side="left")

        factor_bar = tk.Frame(detail, bg=COLORS["surface"])
        factor_bar.pack(fill="x", padx=12, pady=(4, 4))
        ttk.Label(factor_bar, text="有效白因子", style="Section.TLabel").pack(side="left")
        ttk.Button(
            factor_bar,
            text="从白因子库添加",
            style="Compact.Accent.TButton",
            command=self._add_factors,
        ).pack(side="left", padx=(12, 4))
        ttk.Button(
            factor_bar,
            text="移除选中",
            style="Compact.Danger.TButton",
            command=self._remove_selected_factor,
        ).pack(side="left", padx=4)

        self.factor_tree = ttk.Treeview(
            detail,
            columns=("id", "name", "source"),
            show="headings",
            height=12,
            selectmode="extended",
        )
        for key, label, width in (
            ("id", "因子 ID", 190),
            ("name", "因子名称", 330),
            ("source", "来源", 240),
        ):
            self.factor_tree.heading(key, text=label)
            self.factor_tree.column(key, width=width, anchor="w")
        self.factor_tree.pack(fill="both", expand=True, padx=12, pady=(0, 8))

        actions = tk.Frame(self, bg=COLORS["background"])
        actions.pack(fill="x", padx=20, pady=(0, 12))
        ttk.Button(
            actions,
            text="保存修改",
            style="Compact.TButton",
            command=lambda: self._save_snapshot(silent=False),
        ).pack(side="left")
        ttk.Button(
            actions,
            text="应用于技能预设",
            style="Accent.TButton",
            command=self._apply_selected,
        ).pack(side="left", padx=(8, 0))
        self.status_label = ttk.Label(actions, text="", style="Muted.TLabel")
        self.status_label.pack(side="left", padx=10)
        ttk.Button(actions, text="关闭", command=self._close).pack(side="right")

        self._reload_snapshots(selected_id)
        _center_dialog(self, parent, 860, 620)
        self.grab_set()

    def _reload_snapshots(self, select_id: str | None = None) -> None:
        snapshots = self.service.list_configuration_scan_snapshots(self.account_id)
        self._snapshot_map = {
            f"{item.name} · {len(item.effective_white_factor_ids)} 白因子": item.snapshot_id
            for item in snapshots
        }
        self.snapshot_combo.configure(values=list(self._snapshot_map))
        target_id = str(select_id or self._loaded_id or "").strip()
        label = next(
            (key for key, value in self._snapshot_map.items() if value == target_id),
            "",
        )
        if not label and self._snapshot_map:
            label = next(iter(self._snapshot_map))
        self.snapshot_combo.set(label)
        self._load_selected()

    def _load_selected(self) -> None:
        snapshot_id = self._snapshot_map.get(self.snapshot_combo.get(), "")
        snapshot = self.service.get_configuration_scan_snapshot(snapshot_id)
        if snapshot is None:
            self._loaded_id = None
            self.name_var.set("")
            self._factor_ids = []
            self.summary_label.configure(text="暂无历史扫描，请先执行“扫描当前配置”")
            self.name_entry.configure(state="disabled")
            self._refresh_factor_tree()
            return
        self._loaded_id = snapshot.snapshot_id
        self.name_var.set(snapshot.name)
        self.name_entry.configure(state="normal")
        self._factor_ids = list(snapshot.effective_white_factor_ids)
        parent_names = [
            str(parent.get("display_name") or parent.get("avatar_hint") or "").strip()
            for parent in snapshot.parents[:2]
            if isinstance(parent, dict)
        ]
        parent_text = " × ".join(name for name in parent_names if name) or "无亲本信息"
        scanned_at = snapshot.scanned_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        self.summary_label.configure(text=f"{scanned_at} · {parent_text}")
        self._refresh_factor_tree()

    def _factor_sources(self, snapshot_id: str | None) -> dict[str, str]:
        snapshot = self.service.get_configuration_scan_snapshot(snapshot_id or "")
        if snapshot is None:
            return {}
        result: dict[str, str] = {}
        for item in (snapshot.metadata or {}).get("white_factors") or []:
            if not isinstance(item, dict):
                continue
            factor_id = str(item.get("factor_id") or "").strip()
            if not factor_id:
                continue
            sources = [str(source) for source in item.get("sources") or [] if str(source).strip()]
            result[factor_id] = "、".join(sources)
        return result

    def _refresh_factor_tree(self) -> None:
        self.factor_tree.delete(*self.factor_tree.get_children())
        if not self._factor_ids:
            self.factor_tree.insert(
                "",
                "end",
                iid="empty",
                values=("—", "尚未识别或添加白因子", "—"),
            )
            return
        sources = self._factor_sources(self._loaded_id)
        for index, factor_id in enumerate(self._factor_ids):
            self.factor_tree.insert(
                "",
                "end",
                iid=str(index),
                values=(
                    factor_id,
                    self._factor_names.get(factor_id, factor_id),
                    sources.get(factor_id) or "手动确认",
                ),
            )

    def _add_factors(self) -> None:
        if not self._loaded_id:
            return
        dialog = PresetCatalogPickerDialog(
            self,
            self.service,
            "inheritance_factor",
            "添加白因子",
        )
        self.wait_window(dialog)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        existing = set(self._factor_ids)
        for candidate in dialog.result:
            if candidate.internal_id not in existing:
                self._factor_ids.append(candidate.internal_id)
                existing.add(candidate.internal_id)
        self._refresh_factor_tree()
        self.status_label.configure(text="白因子已修改，尚未保存")

    def _remove_selected_factor(self) -> None:
        indices = sorted(
            (int(item) for item in self.factor_tree.selection() if str(item).isdigit()),
            reverse=True,
        )
        for index in indices:
            if 0 <= index < len(self._factor_ids):
                self._factor_ids.pop(index)
        if indices:
            self._refresh_factor_tree()
            self.status_label.configure(text="白因子已修改，尚未保存")

    def _save_snapshot(self, *, silent: bool = False) -> bool:
        if not self._loaded_id:
            if not silent:
                messagebox.showinfo("没有快照", "当前没有可保存的历史扫描快照。", parent=self)
            return False
        name = self.name_var.get().strip()
        if not name:
            messagebox.showwarning("名称无效", "快照名称不能为空。", parent=self)
            return False
        try:
            updated = self.service.update_configuration_scan_snapshot(
                self._loaded_id,
                name=name,
                white_factor_ids=self._factor_ids,
            )
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
            return False
        self.status_label.configure(
            text=f"已保存：{updated.name}（{len(updated.effective_white_factor_ids)} 白因子）"
        )
        self._reload_snapshots(updated.snapshot_id)
        return True

    def _apply_selected(self) -> None:
        if not self._loaded_id or not self._save_snapshot(silent=True):
            return
        self.result = self._loaded_id
        self._close()

    def _delete_selected(self) -> None:
        if not self._loaded_id:
            return
        if not messagebox.askyesno(
            "删除扫描快照",
            "确定删除当前扫描快照吗？已经保存的技能方案不会改变。",
            parent=self,
        ):
            return
        self.service.delete_configuration_scan_snapshot(self._loaded_id)
        self._loaded_id = None
        self._reload_snapshots()
        self.status_label.configure(text="扫描快照已删除")

    def _close(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


class InheritanceFactorPresetDialog(tk.Toplevel):
    COMPLETION_LABELS = {"最接近目标的一组": "closest", "必须完全满足目标": "exact"}
    SPECIFIED_NONE_LABEL = "不指定"

    def __init__(self, parent, service: "AppService", account_id: str, on_changed=None) -> None:
        super().__init__(parent)
        self.service = service
        self.account_id = account_id
        self.on_changed = on_changed
        self._preset_map: dict[str, str] = {}
        self._loaded_id: str | None = None
        self._targets: list[InheritanceFactorTarget] = []
        self._star_requirements: list[InheritanceStarRequirement] = []
        self._specified_choice_map: dict[str, tuple[str, str]] = {
            self.SPECIFIED_NONE_LABEL: ("", "")
        }
        for option in SPECIFIED_FACTOR_OPTIONS:
            self._specified_choice_map[option.display_label] = (
                option.factor_id,
                option.factor_type.value,
            )
        self.title("继承因子预设")
        self.configure(bg=COLORS["background"])
        self.transient(parent.winfo_toplevel())
        self.minsize(900, 690)
        self.protocol("WM_DELETE_WINDOW", self._close)

        tk.Label(self, text="继承因子预设", bg=COLORS["background"], fg=COLORS["text"], font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w", padx=20, pady=(14, 2))
        tk.Label(
            self,
            text="维护白色因子优先级、最低数量／等级、粉绿蓝星级要求与两顺位指定因子。",
            bg=COLORS["background"],
            fg=COLORS["muted"],
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", padx=20, pady=(0, 8))

        bar = tk.Frame(self, bg=COLORS["surface"], highlightbackground=COLORS["border"], highlightthickness=1)
        bar.pack(fill="x", padx=20, pady=(0, 8))
        ttk.Label(bar, text="已保存预设", style="Card.TLabel").pack(side="left", padx=(12, 6), pady=8)
        self.preset_combo = ttk.Combobox(bar, state="readonly", width=36)
        self.preset_combo.pack(side="left")
        self.preset_combo.bind("<<ComboboxSelected>>", lambda _event: self._load_selected())
        ttk.Button(bar, text="新建", style="Compact.TButton", command=self._new_preset).pack(side="left", padx=(8, 2))
        ttk.Button(bar, text="删除", style="Compact.Danger.TButton", command=self._delete_selected).pack(side="left", padx=2)

        self.detail_scroll = _ScrollableDialogBody(self, background=COLORS["background"])
        self.detail_scroll.pack(fill="both", expand=True, padx=20)
        detail = tk.Frame(
            self.detail_scroll.content,
            bg=COLORS["surface"],
            highlightbackground=COLORS["border"],
            highlightthickness=1,
        )
        detail.pack(fill="x")
        identity = tk.Frame(detail, bg=COLORS["surface"])
        identity.pack(fill="x", padx=12, pady=(10, 4))
        ttk.Label(identity, text="预设名称", style="Card.TLabel").pack(side="left")
        self.name_var = tk.StringVar(value="继承因子预设")
        ttk.Entry(identity, textvariable=self.name_var, width=26).pack(side="left", padx=(6, 12))
        self.enabled_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(identity, text="启用", variable=self.enabled_var).pack(side="left")
        ttk.Label(identity, text="完成策略", style="Card.TLabel").pack(side="left", padx=(12, 5))
        self.completion_var = tk.StringVar(value="最接近目标的一组")
        ttk.Combobox(identity, textvariable=self.completion_var, values=list(self.COMPLETION_LABELS), state="readonly", width=18).pack(side="left")

        specified = tk.Frame(detail, bg=COLORS["surface"])
        specified.pack(fill="x", padx=12, pady=(2, 5))
        specified.grid_columnconfigure(1, weight=1)
        ttk.Label(specified, text="第一顺位指定因子", style="Card.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=3
        )
        self.specified_id_var = tk.StringVar(value=self.SPECIFIED_NONE_LABEL)
        self.specified_combo = ttk.Combobox(
            specified,
            textvariable=self.specified_id_var,
            values=list(self._specified_choice_map),
            state="readonly",
            width=30,
        )
        self.specified_combo.grid(row=0, column=1, sticky="w", pady=3)
        ttk.Label(specified, text="第二顺位指定因子", style="Card.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 8), pady=3
        )
        self.specified_id_secondary_var = tk.StringVar(value=self.SPECIFIED_NONE_LABEL)
        self.specified_secondary_combo = ttk.Combobox(
            specified,
            textvariable=self.specified_id_secondary_var,
            values=list(self._specified_choice_map),
            state="readonly",
            width=30,
        )
        self.specified_secondary_combo.grid(row=1, column=1, sticky="w", pady=3)
        tk.Label(
            specified,
            text="下拉菜单包含全部蓝色基础能力因子与粉色适性因子；第一顺位粉色因子的适应性未达到 A 时，结算选择会自动改用第二顺位。",
            bg=COLORS["surface"],
            fg=COLORS["muted"],
            font=("Microsoft YaHei UI", 9),
            wraplength=760,
            justify="left",
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 0))

        ttk.Label(detail, text="目标白色因子", style="Section.TLabel").pack(anchor="w", padx=12, pady=(6, 2))
        target_bar = tk.Frame(detail, bg=COLORS["surface"])
        target_bar.pack(fill="x", padx=12, pady=(0, 3))
        ttk.Button(target_bar, text="从白因子库添加", style="Compact.Accent.TButton", command=self._add_targets_from_catalog).pack(side="left")
        ttk.Button(target_bar, text="手动添加 ID", style="Compact.TButton", command=self._manual_add_target).pack(side="left", padx=(6, 0))
        ttk.Button(target_bar, text="编辑", style="Compact.TButton", command=self._edit_target).pack(side="left", padx=(6, 0))
        ttk.Button(target_bar, text="移除", style="Compact.Danger.TButton", command=self._remove_target).pack(side="left", padx=(6, 0))
        ttk.Button(target_bar, text="上移", style="Compact.TButton", command=lambda: self._move_target(-1)).pack(side="left", padx=(6, 0))
        ttk.Button(target_bar, text="下移", style="Compact.TButton", command=lambda: self._move_target(1)).pack(side="left", padx=(6, 0))
        self.target_tree = ttk.Treeview(detail, columns=("priority", "id", "name", "count", "level", "state"), show="headings", height=6, selectmode="browse")
        for key, label, width in (("priority", "优先级", 62), ("id", "因子 ID", 160), ("name", "名称快照", 300), ("count", "最低数量", 78), ("level", "最低等级", 78), ("state", "状态", 64)):
            self.target_tree.heading(key, text=label)
            self.target_tree.column(key, width=width, anchor="center" if key in {"priority", "count", "level", "state"} else "w")
        self.target_tree.pack(fill="both", expand=True, padx=12, pady=(0, 5))

        star_header = tk.Frame(detail, bg=COLORS["surface"])
        star_header.pack(fill="x", padx=12, pady=(3, 2))
        ttk.Label(star_header, text="星级要求", style="Section.TLabel").pack(side="left")
        ttk.Button(star_header, text="新增要求", style="Compact.TButton", command=self._add_star_requirement).pack(side="right")
        ttk.Button(star_header, text="编辑", style="Compact.TButton", command=self._edit_star_requirement).pack(side="right", padx=(0, 4))
        ttk.Button(star_header, text="移除", style="Compact.Danger.TButton", command=self._remove_star_requirement).pack(side="right", padx=(0, 4))
        self.star_tree = ttk.Treeview(detail, columns=("type", "stars", "factor"), show="headings", height=3, selectmode="browse")
        for key, label, width in (("type", "因子类型", 120), ("stars", "最低星级", 90), ("factor", "指定因子 ID", 250)):
            self.star_tree.heading(key, text=label)
            self.star_tree.column(key, width=width, anchor="center" if key in {"type", "stars"} else "w")
        self.star_tree.pack(fill="x", padx=12, pady=(0, 7))

        self.detail_scroll.bind_mousewheel()
        actions = tk.Frame(self, bg=COLORS["background"])
        self.actions_frame = actions
        actions.pack(fill="x", padx=20, pady=10)
        self.save_button = ttk.Button(actions, text="保存预设", style="Accent.TButton", command=self._save)
        self.save_button.pack(side="left")
        self.status_label = ttk.Label(actions, text="", style="Muted.TLabel")
        self.status_label.pack(side="left", padx=10)
        ttk.Button(actions, text="关闭", command=self._close).pack(side="right")
        self._reload_presets()
        _center_dialog(self, parent, 980, 760)
        self.grab_set()

    def _reload_presets(self, select_id: str | None = None) -> None:
        presets = self.service.inheritance_factor_presets.list(self.account_id)
        self._preset_map = {f"{item.name} · {item.preset_id[-6:]}": item.preset_id for item in presets}
        self.preset_combo.configure(values=list(self._preset_map))
        if select_id:
            label = next((key for key, value in self._preset_map.items() if value == select_id), "")
            if label:
                self.preset_combo.set(label)
                self._load_selected()
                return
        if self._preset_map:
            self.preset_combo.set(next(iter(self._preset_map)))
            self._load_selected()
        else:
            self.preset_combo.set("")
            self._new_preset()

    def _specified_factor_label(self, factor_id: object, factor_type: object) -> str:
        raw_id = str(factor_id or "").strip()
        if not raw_id:
            return self.SPECIFIED_NONE_LABEL
        option = specified_factor_option(raw_id)
        if option is not None:
            return option.display_label
        raw_type = str(factor_type or "").strip()
        type_label = {"blue": "蓝色因子", "pink": "粉色因子"}.get(raw_type, "未知类型")
        label = f"原值（{type_label}）：{raw_id}"
        self._specified_choice_map[label] = (raw_id, raw_type)
        return label

    def _set_specified_factor(
        self,
        variable: tk.StringVar,
        factor_id: object,
        factor_type: object,
    ) -> None:
        label = self._specified_factor_label(factor_id, factor_type)
        values = list(self._specified_choice_map)
        self.specified_combo.configure(values=values)
        self.specified_secondary_combo.configure(values=values)
        variable.set(label)

    def _selected_specified_factor(self, variable: tk.StringVar) -> tuple[str, str]:
        return self._specified_choice_map.get(variable.get(), ("", ""))

    def _load_selected(self) -> None:
        preset_id = self._preset_map.get(self.preset_combo.get())
        preset = self.service.inheritance_factor_presets.get(preset_id) if preset_id else None
        if preset is None:
            return
        self._loaded_id = preset.preset_id
        self.name_var.set(preset.name)
        self.enabled_var.set(bool(preset.enabled))
        self.completion_var.set(next((label for label, value in self.COMPLETION_LABELS.items() if value == preset.completion_mode), "最接近目标的一组"))
        self._set_specified_factor(
            self.specified_id_var,
            preset.specified_factor_id,
            preset.specified_factor_type,
        )
        self._set_specified_factor(
            self.specified_id_secondary_var,
            preset.specified_factor_id_secondary,
            preset.specified_factor_type_secondary,
        )
        self._targets = copy.deepcopy(preset.targets)
        self._star_requirements = copy.deepcopy(preset.star_requirements)
        self._refresh_trees()

    def _new_preset(self) -> None:
        self._loaded_id = None
        self.name_var.set("继承因子预设")
        self.enabled_var.set(False)
        self.completion_var.set("最接近目标的一组")
        self._set_specified_factor(self.specified_id_var, "", "")
        self._set_specified_factor(self.specified_id_secondary_var, "", "")
        self._targets = []
        self._star_requirements = []
        self._refresh_trees()
        self.status_label.configure(text="正在新建预设")

    @staticmethod
    def _factor_type_label(value: FactorType) -> str:
        return {FactorType.BLUE: "蓝色因子", FactorType.PINK: "粉色因子", FactorType.GREEN: "绿色因子"}.get(value, value.value)

    def _refresh_trees(self) -> None:
        self.target_tree.delete(*self.target_tree.get_children())
        if not self._targets:
            self.target_tree.insert("", "end", iid="empty", values=("—", "尚未添加因子目标", "—", "—", "—", "—"))
        else:
            for index, target in enumerate(self._targets):
                self.target_tree.insert("", "end", iid=str(index), values=(target.priority, target.factor_id, target.display_name_snapshot or "—", target.min_count, target.min_level, "启用" if target.enabled else "停用"))
        self.star_tree.delete(*self.star_tree.get_children())
        if not self._star_requirements:
            self.star_tree.insert("", "end", iid="empty", values=("—", "—", "—"))
        else:
            for index, requirement in enumerate(self._star_requirements):
                self.star_tree.insert("", "end", iid=str(index), values=(self._factor_type_label(requirement.factor_type), requirement.min_stars, requirement.factor_id or "—"))

    def _append_targets(self, candidates: list[PresetCatalogCandidate]) -> None:
        existing = {target.factor_id for target in self._targets}
        for candidate in candidates:
            if candidate.internal_id in existing:
                continue
            self._targets.append(
                InheritanceFactorTarget(
                    factor_id=candidate.internal_id,
                    display_name_snapshot=candidate.display_name,
                    priority=min(4, len(self._targets) + 1),
                    metadata={"source_category": candidate.category},
                )
            )
            existing.add(candidate.internal_id)
        self._refresh_trees()

    def _add_targets_from_catalog(self) -> None:
        dialog = PresetCatalogPickerDialog(self, self.service, "inheritance_factor", "从白因子库添加目标")
        self.wait_window(dialog)
        self._append_targets(dialog.result)

    def _manual_add_target(self) -> None:
        factor_id = simpledialog.askstring("手动添加因子", "白色因子内部 ID：", parent=self)
        if not factor_id or not factor_id.strip():
            return
        self._append_targets([PresetCatalogCandidate(factor_id.strip(), factor_id.strip(), "white_factor")])

    def _selected_target_index(self) -> int | None:
        selection = self.target_tree.selection()
        if not selection or not selection[0].isdigit():
            return None
        index = int(selection[0])
        return index if 0 <= index < len(self._targets) else None

    def _edit_target(self) -> None:
        index = self._selected_target_index()
        if index is None:
            return
        dialog = FactorTargetEditDialog(self, self._targets[index])
        self.wait_window(dialog)
        if dialog.result is not None:
            self._targets[index] = dialog.result
            self._refresh_trees()

    def _remove_target(self) -> None:
        index = self._selected_target_index()
        if index is not None:
            self._targets.pop(index)
            self._refresh_trees()

    def _move_target(self, delta: int) -> None:
        index = self._selected_target_index()
        if index is None:
            return
        target = index + int(delta)
        if target not in range(len(self._targets)):
            return
        self._targets[index], self._targets[target] = self._targets[target], self._targets[index]
        self._refresh_trees()
        self.target_tree.selection_set(str(target))

    def _selected_star_index(self) -> int | None:
        selection = self.star_tree.selection()
        if not selection or not selection[0].isdigit():
            return None
        index = int(selection[0])
        return index if 0 <= index < len(self._star_requirements) else None

    def _add_star_requirement(self) -> None:
        dialog = StarRequirementEditDialog(self, InheritanceStarRequirement(FactorType.PINK, 0))
        self.wait_window(dialog)
        if dialog.result is not None:
            self._star_requirements.append(dialog.result)
            self._refresh_trees()

    def _edit_star_requirement(self) -> None:
        index = self._selected_star_index()
        if index is None:
            return
        dialog = StarRequirementEditDialog(self, self._star_requirements[index])
        self.wait_window(dialog)
        if dialog.result is not None:
            self._star_requirements[index] = dialog.result
            self._refresh_trees()

    def _remove_star_requirement(self) -> None:
        index = self._selected_star_index()
        if index is not None:
            self._star_requirements.pop(index)
            self._refresh_trees()

    def _save(self) -> None:
        preset_id = self._loaded_id or f"inheritance_factor_{uuid.uuid4().hex[:12]}"
        existing = self.service.inheritance_factor_presets.get(preset_id) if self._loaded_id else None
        specified_factor_id, specified_factor_type = self._selected_specified_factor(
            self.specified_id_var
        )
        specified_secondary_id, specified_secondary_type = self._selected_specified_factor(
            self.specified_id_secondary_var
        )
        preset = InheritanceFactorPreset(
            preset_id=preset_id,
            account_id=self.account_id,
            name=self.name_var.get().strip(),
            enabled=bool(self.enabled_var.get()),
            targets=copy.deepcopy(self._targets),
            star_requirements=copy.deepcopy(self._star_requirements),
            completion_mode=self.COMPLETION_LABELS.get(self.completion_var.get(), "closest"),
            specified_factor_type=specified_factor_type,
            specified_factor_id=specified_factor_id,
            specified_factor_type_secondary=specified_secondary_type,
            specified_factor_id_secondary=specified_secondary_id,
            metadata=dict(existing.metadata) if existing else {},
        )
        errors = self.service.validate_inheritance_factor_preset(preset)
        if errors:
            messagebox.showwarning("预设无效", "\n".join(f"· {item}" for item in errors), parent=self)
            return
        self.service.inheritance_factor_presets.save(preset)
        self._loaded_id = preset_id
        self.status_label.configure(text=f"已保存：{preset.name}")
        self._reload_presets(select_id=preset_id)
        if self.on_changed is not None:
            self.on_changed()

    def _delete_selected(self) -> None:
        preset_id = self._preset_map.get(self.preset_combo.get())
        if not preset_id or not messagebox.askyesno("删除预设", "确定删除选中的继承因子预设吗？", parent=self):
            return
        self.service.inheritance_factor_presets.delete(preset_id)
        self._loaded_id = None
        self._reload_presets()
        if self.on_changed is not None:
            self.on_changed()

    def _close(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
