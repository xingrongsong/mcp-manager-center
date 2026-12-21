from __future__ import annotations

import json
import os
import queue
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from . import __version__
from .discovery import ConfigScanner
from .management import MCPManager, ManagementError
from .models import (
    BASE_CLIENTS,
    CLIENT_LABELS,
    DiscoveryResult,
    MCPServer,
    truncate_middle,
)
from .runtime import detect_servers
from .platform_support import build_open_command


class Theme:
    BG = "#F4F5F9"
    SIDEBAR = "#FFFFFF"
    CARD = "#FFFFFF"
    BORDER = "#E7E9F0"
    TEXT = "#1F2430"
    MUTED = "#7C8497"
    FAINT = "#A8AFBF"
    ORANGE = "#FF6B2C"
    ORANGE_DARK = "#E9581B"
    ORANGE_SOFT = "#FFF1E9"
    GREEN = "#18A058"
    GREEN_SOFT = "#E8F7EF"
    RED = "#D03050"
    RED_SOFT = "#FDECEF"
    BLUE = "#2F6FED"
    BLUE_SOFT = "#EEF4FF"
    YELLOW = "#C88A00"
    YELLOW_SOFT = "#FFF7E2"
    GRAY_SOFT = "#F0F2F6"


if sys.platform.startswith("win"):
    FONT_FAMILY = "Microsoft YaHei UI"
    FONT_MONO = "Cascadia Mono"
elif sys.platform == "darwin":
    FONT_FAMILY = "PingFang SC"
    FONT_MONO = "Menlo"
else:
    FONT_FAMILY = "Noto Sans CJK SC"
    FONT_MONO = "DejaVu Sans Mono"


def configure_fonts(root: tk.Tk) -> None:
    global FONT_FAMILY, FONT_MONO
    import tkinter.font as tkfont

    available = set(tkfont.families(root))
    if sys.platform.startswith("win"):
        families = ("Microsoft YaHei UI", "Segoe UI", "Arial")
        monospace = ("Cascadia Mono", "Consolas", "Courier New")
    elif sys.platform == "darwin":
        families = ("PingFang SC", "Hiragino Sans GB", "Helvetica Neue")
        monospace = ("Menlo", "SF Mono", "Monaco")
    else:
        families = ("Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei", "DejaVu Sans")
        monospace = ("DejaVu Sans Mono", "Liberation Mono", "Noto Sans Mono")
    default_family = tkfont.nametofont("TkDefaultFont", root=root).actual("family")
    default_mono = tkfont.nametofont("TkFixedFont", root=root).actual("family")
    FONT_FAMILY = next((name for name in families if name in available), default_family)
    FONT_MONO = next((name for name in monospace if name in available), default_mono)


def rounded_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, radius: float, **kwargs: Any) -> int:
    radius = min(radius, (x2 - x1) / 2, (y2 - y1) / 2)
    points = [
        x1 + radius, y1,
        x2 - radius, y1,
        x2, y1,
        x2, y1 + radius,
        x2, y2 - radius,
        x2, y2,
        x2 - radius, y2,
        x1 + radius, y2,
        x1, y2,
        x1, y2 - radius,
        x1, y1 + radius,
        x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=20, **kwargs)


def resource_path(relative: str) -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS")) / relative
    project_root = Path(__file__).resolve().parents[2]
    return project_root / relative


def open_path(path: str) -> None:
    if not path:
        return
    target = Path(path)
    if not target.exists():
        return
    opener = None
    if not sys.platform.startswith(("win", "darwin")):
        opener = shutil.which("xdg-open") or shutil.which("gio")
    command = build_open_command(target, opener=opener)
    if command:
        try:
            subprocess.Popen(command)
        except OSError:
            pass
    elif sys.platform.startswith("win") and target.is_dir():
        os.startfile(str(target))


class PlaceholderEntry(tk.Entry):
    def __init__(self, master: tk.Misc, placeholder: str, **kwargs: Any) -> None:
        super().__init__(master, **kwargs)
        self.placeholder = placeholder
        self._has_placeholder = False
        self.bind("<FocusIn>", self._clear_placeholder)
        self.bind("<FocusOut>", self._show_placeholder)
        self._show_placeholder()

    def _show_placeholder(self, _event: tk.Event | None = None) -> None:
        if not self.get():
            self._has_placeholder = True
            self.insert(0, self.placeholder)
            self.configure(fg=Theme.FAINT)

    def _clear_placeholder(self, _event: tk.Event | None = None) -> None:
        if self._has_placeholder:
            self.delete(0, "end")
            self._has_placeholder = False
            self.configure(fg=Theme.TEXT)

    def value(self) -> str:
        return "" if self._has_placeholder else self.get().strip()


class HoverTooltip:
    def __init__(self, widget: tk.Misc, text_provider: Any, delay: int = 350, wraplength: int = 760) -> None:
        self.widget = widget
        self.text_provider = text_provider
        self.delay = delay
        self.wraplength = wraplength
        self._job: str | None = None
        self._tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._destroy, add="+")

    def _schedule(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        self._job = self.widget.after(self.delay, self._show)

    def _cancel(self) -> None:
        if self._job is None:
            return
        try:
            self.widget.after_cancel(self._job)
        except tk.TclError:
            pass
        self._job = None

    def _show(self) -> None:
        self._job = None
        if self._tip is not None:
            return
        text = self.text_provider()
        if not text:
            return
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        try:
            tip.wm_attributes("-topmost", True)
        except tk.TclError:
            pass
        frame = tk.Frame(tip, bg="#1F2430", highlightbackground="#3A4354", highlightthickness=1)
        frame.pack()
        tk.Label(
            frame,
            text=text,
            bg="#1F2430",
            fg="#FFFFFF",
            font=(FONT_MONO, 9),
            justify="left",
            wraplength=self.wraplength,
            padx=10,
            pady=7,
        ).pack(anchor="w")
        tk.Label(
            frame,
            text="单击或右键复制完整内容",
            bg="#1F2430",
            fg="#A8AFBF",
            font=(FONT_FAMILY, 8),
            padx=10,
        ).pack(anchor="w", pady=(0, 6))
        tip.update_idletasks()
        pointer_x = self.widget.winfo_pointerx()
        pointer_y = self.widget.winfo_pointery()
        x = pointer_x + 14
        y = pointer_y + 20
        width = tip.winfo_reqwidth()
        height = tip.winfo_reqheight()
        screen_width = tip.winfo_screenwidth()
        screen_height = tip.winfo_screenheight()
        if x + width > screen_width - 8:
            x = max(8, screen_width - width - 8)
        if y + height > screen_height - 8:
            y = max(8, pointer_y - height - 12)
        tip.geometry(f"+{x}+{y}")
        self._tip = tip

    def _hide(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None

    def _destroy(self, event: tk.Event) -> None:
        if event.widget is self.widget:
            self._hide()


STATUS_COLORS: dict[str, tuple[str, str]] = {
    "online": (Theme.GREEN, Theme.GREEN_SOFT),
    "running": (Theme.GREEN, Theme.GREEN_SOFT),
    "degraded": (Theme.YELLOW, Theme.YELLOW_SOFT),
    "offline": (Theme.RED, Theme.RED_SOFT),
    "missing": (Theme.ORANGE_DARK, Theme.ORANGE_SOFT),
    "on_demand": (Theme.BLUE, Theme.BLUE_SOFT),
    "checking": (Theme.MUTED, Theme.GRAY_SOFT),
}


def status_color(status: str) -> tuple[str, str]:
    return STATUS_COLORS.get(status, (Theme.MUTED, Theme.GRAY_SOFT))


class MCPCenterApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("MCP Center · 本地发现与实时检测")
        self.root.configure(bg=Theme.BG)
        configure_fonts(self.root)
        screen_width = max(1024, self.root.winfo_screenwidth())
        screen_height = max(720, self.root.winfo_screenheight())
        width = min(1420, max(1000, screen_width - 80))
        height = min(850, max(640, screen_height - 120))
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(min(1180, width), min(720, height))
        icon = resource_path("assets/app.ico")
        if icon.exists():
            try:
                self.root.iconbitmap(str(icon))
            except tk.TclError:
                pass
        self.servers: list[MCPServer] = []
        self.discovery: DiscoveryResult | None = None
        self.matrix_clients: list[str] = list(BASE_CLIENTS)
        self.last_refresh: datetime | None = None
        self.refreshing = False
        self.closing = False
        self.auto_job: str | None = None
        self.current_refresh_manual = False
        self._refresh_results: queue.Queue[
            tuple[DiscoveryResult | None, list[MCPServer] | None, str | None]
        ] = queue.Queue()
        self.current_nav = "overview"
        self.filter_mode = "all"
        self.search_var = tk.StringVar()
        self.include_process_var = tk.BooleanVar(value=True)
        self.auto_interval_var = tk.StringVar(value="手动")
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(120, self.start_refresh)
        self._poll_refresh_results()
        self._schedule_auto()

    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Auto.TCombobox",
            fieldbackground=Theme.CARD,
            background=Theme.CARD,
            foreground=Theme.TEXT,
            bordercolor=Theme.BORDER,
            lightcolor=Theme.BORDER,
            darkcolor=Theme.BORDER,
            arrowcolor=Theme.MUTED,
            padding=4,
        )
        style.map("Auto.TCombobox", fieldbackground=[("readonly", Theme.CARD)])
        self._build_sidebar()
        self.main = tk.Frame(self.root, bg=Theme.BG)
        self.main.pack(side="left", fill="both", expand=True)
        self._build_header()
        self._build_stats()
        self._build_toolbar()
        self._build_table()
        self._build_statusbar()

    def _build_sidebar(self) -> None:
        self.sidebar = tk.Frame(self.root, width=214, bg=Theme.SIDEBAR)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        brand = tk.Frame(self.sidebar, bg=Theme.SIDEBAR)
        brand.pack(fill="x", padx=20, pady=(22, 28))
        mark = tk.Canvas(brand, width=40, height=40, bg=Theme.SIDEBAR, highlightthickness=0)
        mark.pack(side="left")
        rounded_rect(mark, 2, 2, 38, 38, 11, fill=Theme.ORANGE, outline="")
        mark.create_text(20, 20, text="M", fill="white", font=(FONT_FAMILY, 16, "bold"))
        title_box = tk.Frame(brand, bg=Theme.SIDEBAR)
        title_box.pack(side="left", padx=(10, 0))
        tk.Label(title_box, text="MCP Center", bg=Theme.SIDEBAR, fg=Theme.TEXT, font=(FONT_FAMILY, 12, "bold")).pack(anchor="w")
        tk.Label(title_box, text="本地发现 · 检测 · 管理", bg=Theme.SIDEBAR, fg=Theme.MUTED, font=(FONT_FAMILY, 8)).pack(anchor="w", pady=(2, 0))
        self.nav_buttons: dict[str, tk.Button] = {}
        nav_items = [
            ("overview", "▦    MCP 总览"),
            ("sources", "⌘    配置来源"),
            ("about", "ⓘ    关于工具"),
        ]
        for key, label in nav_items:
            button = tk.Button(
                self.sidebar,
                text=label,
                anchor="w",
                bg=Theme.SIDEBAR,
                fg=Theme.TEXT,
                activebackground=Theme.ORANGE_SOFT,
                activeforeground=Theme.ORANGE_DARK,
                relief="flat",
                bd=0,
                padx=20,
                pady=11,
                font=(FONT_FAMILY, 10),
                cursor="hand2",
                command=lambda item=key: self.on_nav(item),
            )
            button.pack(fill="x", padx=10, pady=2)
            self.nav_buttons[key] = button
        note = tk.Frame(self.sidebar, bg=Theme.ORANGE_SOFT, highlightbackground="#FFE2D2", highlightthickness=1)
        note.pack(side="bottom", fill="x", padx=14, pady=18)
        tk.Label(note, text="●  本地管理", bg=Theme.ORANGE_SOFT, fg=Theme.ORANGE_DARK, font=(FONT_FAMILY, 9, "bold")).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(note, text="只改 MCP 配置\n不接管代理网关", bg=Theme.ORANGE_SOFT, fg=Theme.MUTED, font=(FONT_FAMILY, 8), justify="left").pack(anchor="w", padx=12, pady=(0, 10))
        self._update_nav_style()

    def _update_nav_style(self) -> None:
        for key, button in self.nav_buttons.items():
            active = key == self.current_nav or (self.current_nav == "overview" and key == "overview")
            button.configure(
                bg=Theme.ORANGE_SOFT if active else Theme.SIDEBAR,
                fg=Theme.ORANGE_DARK if active else Theme.TEXT,
                font=(FONT_FAMILY, 10, "bold" if active else "normal"),
            )

    def _build_header(self) -> None:
        header = tk.Frame(self.main, bg=Theme.BG)
        header.pack(fill="x", padx=26, pady=(20, 12))
        title_box = tk.Frame(header, bg=Theme.BG)
        title_box.pack(side="left")
        tk.Label(title_box, text="MCP 控制台", bg=Theme.BG, fg=Theme.TEXT, font=(FONT_FAMILY, 20, "bold")).pack(anchor="w")
        tk.Label(title_box, text="自动发现、检测并管理客户端配置、CC Switch 清单、Docker MCP 与运行进程", bg=Theme.BG, fg=Theme.MUTED, font=(FONT_FAMILY, 9)).pack(anchor="w", pady=(3, 0))
        actions = tk.Frame(header, bg=Theme.BG)
        actions.pack(side="right")
        tk.Label(actions, text="自动刷新", bg=Theme.BG, fg=Theme.MUTED, font=(FONT_FAMILY, 9)).pack(side="left", padx=(0, 6))
        self.auto_combo = ttk.Combobox(actions, textvariable=self.auto_interval_var, values=["手动", "3 秒", "5 秒", "10 秒", "30 秒", "1 分钟"], state="readonly", width=8, style="Auto.TCombobox")
        self.auto_combo.pack(side="left", padx=(0, 10))
        self.auto_combo.bind("<<ComboboxSelected>>", lambda _event: self._schedule_auto())
        self.add_button = tk.Button(actions, text="＋  配置 MCP", bg=Theme.CARD, fg=Theme.ORANGE_DARK, activebackground=Theme.ORANGE_SOFT, relief="flat", bd=0, highlightbackground=Theme.BORDER, highlightthickness=1, padx=14, pady=8, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=self.show_create_mcp_dialog)
        self.add_button.pack(side="left", padx=(0, 8))
        self.export_button = tk.Button(actions, text="导出报告", bg=Theme.CARD, fg=Theme.TEXT, activebackground=Theme.GRAY_SOFT, relief="flat", bd=0, highlightbackground=Theme.BORDER, highlightthickness=1, padx=14, pady=8, font=(FONT_FAMILY, 9), cursor="hand2", command=self.export_report)
        self.export_button.pack(side="left", padx=(0, 8))
        self.refresh_button = tk.Button(actions, text="↻  立即检测", bg=Theme.ORANGE, fg="white", activebackground=Theme.ORANGE_DARK, activeforeground="white", relief="flat", bd=0, padx=16, pady=8, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=lambda: self.start_refresh(manual=True))
        self.refresh_button.pack(side="left")

    def _build_stats(self) -> None:
        stats = tk.Frame(self.main, bg=Theme.BG)
        stats.pack(fill="x", padx=26, pady=(0, 12))
        for index in range(4):
            stats.grid_columnconfigure(index, weight=1, uniform="stat")
        self.stat_values: dict[str, tk.Label] = {}
        self.stat_notes: dict[str, tk.Label] = {}
        definitions = [
            ("total", "已发现 MCP", "#FF6B2C", "配置与运行进程"),
            ("online", "在线 / 运行中", "#18A058", "实时握手与进程匹配"),
            ("issue", "需要关注", "#D03050", "离线、握手失败或缺少命令"),
            ("sources", "配置来源", "#2F6FED", "已扫描的配置文件与数据库"),
        ]
        for index, (key, title, color, note) in enumerate(definitions):
            card = tk.Frame(stats, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
            card.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 6, 0 if index == 3 else 6))
            tk.Label(card, text=title, bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 9)).pack(anchor="w", padx=16, pady=(12, 2))
            value = tk.Label(card, text="—", bg=Theme.CARD, fg=color, font=(FONT_FAMILY, 22, "bold"))
            value.pack(anchor="w", padx=16)
            note_label = tk.Label(card, text=note, bg=Theme.CARD, fg=Theme.FAINT, font=(FONT_FAMILY, 8))
            note_label.pack(anchor="w", padx=16, pady=(0, 10))
            self.stat_values[key] = value
            self.stat_notes[key] = note_label

    def _build_toolbar(self) -> None:
        toolbar = tk.Frame(self.main, bg=Theme.BG)
        toolbar.pack(fill="x", padx=26, pady=(0, 10))
        search_box = tk.Frame(toolbar, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        search_box.pack(side="left", fill="x", expand=False)
        tk.Label(search_box, text="⌕", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 13)).pack(side="left", padx=(10, 4))
        self.search_entry = PlaceholderEntry(
            search_box,
            "搜索名称、命令或地址",
            bg=Theme.CARD,
            fg=Theme.TEXT,
            relief="flat",
            bd=0,
            width=30,
            font=(FONT_FAMILY, 9),
            insertbackground=Theme.TEXT,
        )
        self.search_entry.pack(side="left", padx=(0, 10), pady=7)
        self.search_entry.bind("<KeyRelease>", lambda _event: self._render_rows())
        self.filter_buttons: dict[str, tk.Button] = {}
        filters = [
            ("all", "全部"),
            ("online", "在线"),
            ("issue", "异常"),
            ("running", "运行中"),
            ("http", "HTTP"),
            ("stdio", "stdio"),
        ]
        for mode, label in filters:
            button = tk.Button(
                toolbar,
                text=label,
                bg=Theme.CARD,
                fg=Theme.MUTED,
                activebackground=Theme.ORANGE_SOFT,
                activeforeground=Theme.ORANGE_DARK,
                relief="flat",
                bd=0,
                highlightbackground=Theme.BORDER,
                highlightthickness=1,
                padx=11,
                pady=6,
                font=(FONT_FAMILY, 9),
                cursor="hand2",
                command=lambda value=mode: self._set_filter(value),
            )
            button.pack(side="left", padx=(8 if mode == "all" else 5, 0))
            self.filter_buttons[mode] = button
        self.include_process_check = tk.Checkbutton(
            toolbar,
            text="包含仅运行进程",
            variable=self.include_process_var,
            bg=Theme.BG,
            fg=Theme.MUTED,
            activebackground=Theme.BG,
            activeforeground=Theme.TEXT,
            selectcolor=Theme.CARD,
            highlightthickness=0,
            bd=0,
            font=(FONT_FAMILY, 9),
            cursor="hand2",
            command=lambda: self.start_refresh(),
        )
        self.include_process_check.pack(side="right")
        self._update_filter_style()

    def _build_table(self) -> None:
        self.table_card = tk.Frame(self.main, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        self.table_card.pack(fill="both", expand=True, padx=26, pady=(0, 8))
        self.table_header = tk.Frame(self.table_card, bg=Theme.CARD, height=42)
        self.table_header.pack(fill="x", padx=14, pady=(8, 2))
        self.table_header.pack_propagate(False)
        body = tk.Frame(self.table_card, bg=Theme.CARD)
        body.pack(fill="both", expand=True, padx=(8, 4), pady=(0, 6))
        self.rows_canvas = tk.Canvas(body, bg=Theme.CARD, highlightthickness=0, bd=0)
        self.rows_scroll = ttk.Scrollbar(body, orient="vertical", command=self.rows_canvas.yview)
        self.rows_canvas.configure(yscrollcommand=self.rows_scroll.set)
        self.rows_scroll.pack(side="right", fill="y")
        self.rows_canvas.pack(side="left", fill="both", expand=True)
        self.rows_inner = tk.Frame(self.rows_canvas, bg=Theme.CARD)
        self.rows_window = self.rows_canvas.create_window((0, 0), window=self.rows_inner, anchor="nw")
        self.rows_inner.bind("<Configure>", lambda _event: self.rows_canvas.configure(scrollregion=self.rows_canvas.bbox("all")))
        self.rows_canvas.bind("<Configure>", lambda event: self.rows_canvas.itemconfigure(self.rows_window, width=event.width))
        self.root.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        self.empty_label: tk.Label | None = None

    def _build_statusbar(self) -> None:
        bar = tk.Frame(self.main, bg=Theme.BG)
        bar.pack(side="bottom", fill="x", padx=26, pady=(0, 12))
        self.status_left = tk.Label(bar, text="准备扫描本机 MCP…", bg=Theme.BG, fg=Theme.MUTED, font=(FONT_FAMILY, 8))
        self.status_left.pack(side="left")
        self.status_right = tk.Label(bar, text=f"本地管理 · v{__version__}", bg=Theme.BG, fg=Theme.FAINT, font=(FONT_FAMILY, 8))
        self.status_right.pack(side="right")

    def _on_mousewheel(self, event: tk.Event) -> None:
        if not hasattr(self, "rows_canvas") or not self.rows_canvas.winfo_exists():
            return
        left = self.rows_canvas.winfo_rootx()
        top = self.rows_canvas.winfo_rooty()
        right = left + self.rows_canvas.winfo_width()
        bottom = top + self.rows_canvas.winfo_height()
        if left <= event.x_root <= right and top <= event.y_root <= bottom:
            self.rows_canvas.yview_scroll(int(-event.delta / 120), "units")

    def _set_filter(self, mode: str) -> None:
        self.filter_mode = mode
        self._update_filter_style()
        self._render_rows()

    def _update_filter_style(self) -> None:
        for mode, button in self.filter_buttons.items():
            active = mode == self.filter_mode
            button.configure(
                bg=Theme.ORANGE_SOFT if active else Theme.CARD,
                fg=Theme.ORANGE_DARK if active else Theme.MUTED,
                font=(FONT_FAMILY, 9, "bold" if active else "normal"),
            )

    def start_refresh(self, manual: bool = False) -> None:
        if self.refreshing:
            return
        self.refreshing = True
        self.current_refresh_manual = manual
        self.refresh_button.configure(state="disabled", text="检测中…")
        self.status_left.configure(text="正在扫描本机配置并执行 MCP 握手检测…")
        include_processes = bool(self.include_process_var.get())
        thread = threading.Thread(target=self._refresh_worker, args=(include_processes,), daemon=True)
        thread.start()

    def _refresh_worker(self, include_processes: bool) -> None:
        try:
            result = ConfigScanner().scan()
            servers = detect_servers(result.servers, include_processes=include_processes)
        except Exception as exc:
            result, servers, error = None, None, f"{type(exc).__name__}: {exc}"
        else:
            error = None
        if self.closing:
            return
        self._refresh_results.put((result, servers, error))

    def _poll_refresh_results(self) -> None:
        if self.closing:
            return
        while True:
            try:
                result, servers, error = self._refresh_results.get_nowait()
            except queue.Empty:
                break
            self._refresh_done(result, servers, error)
        try:
            self.root.after(50, self._poll_refresh_results)
        except tk.TclError:
            pass

    def _refresh_done(self, result: DiscoveryResult | None, servers: list[MCPServer] | None, error: str | None) -> None:
        if self.closing:
            return
        self.refreshing = False
        self.refresh_button.configure(state="normal", text="↻  立即检测")
        if error or result is None or servers is None:
            self.status_left.configure(text=f"检测失败：{error or '未知错误'}")
            if error:
                messagebox.showerror("MCP 检测失败", error, parent=self.root)
            return
        self.discovery = result
        self.servers = servers
        self.last_refresh = datetime.now()
        self._update_matrix_clients()
        self._update_stats()
        self._build_table_header()
        force_render = self.current_refresh_manual
        self.current_refresh_manual = False
        self._render_rows(force=force_render)
        existing_files = sum(1 for item in result.files if item.exists)
        warnings = len(result.errors)
        self.status_left.configure(
            text=f"最后检测 {self.last_refresh.strftime('%H:%M:%S')} · 实际读取 {existing_files} 个位置 · {warnings} 个警告"
        )

    def _update_matrix_clients(self) -> None:
        self.matrix_clients = list(BASE_CLIENTS)

    def _update_stats(self) -> None:
        total = len(self.servers)
        configured = sum(1 for server in self.servers if server.origin != "process")
        process_only = total - configured
        online = sum(1 for server in self.servers if server.status in ("online", "running"))
        http_online = sum(1 for server in self.servers if server.transport in ("http", "sse") and server.status == "online")
        running = sum(1 for server in self.servers if server.status == "running")
        issues = sum(1 for server in self.servers if server.status in ("offline", "degraded", "missing"))
        sources = self.discovery.source_count if self.discovery else 0
        files = self.discovery.config_file_count if self.discovery else 0
        self.stat_values["total"].configure(text=str(total))
        self.stat_notes["total"].configure(text=f"已配置 {configured} · 仅进程 {process_only}")
        self.stat_values["online"].configure(text=str(online))
        self.stat_notes["online"].configure(text=f"HTTP 在线 {http_online} · 进程运行 {running}")
        self.stat_values["issue"].configure(text=str(issues))
        self.stat_values["issue"].configure(fg=Theme.RED if issues else Theme.GREEN)
        self.stat_notes["issue"].configure(text="一切正常" if issues == 0 else "离线、握手失败或缺少命令")
        self.stat_values["sources"].configure(text=str(sources))
        self.stat_notes["sources"].configure(text=f"含 {files} 个有效配置文件/数据库")

    def _interval_ms(self) -> int:
        intervals = {
            "3 秒": 3000,
            "5 秒": 5000,
            "10 秒": 10000,
            "30 秒": 30000,
            "1 分钟": 60000,
        }
        return intervals.get(self.auto_interval_var.get(), 0)

    def _schedule_auto(self) -> None:
        if self.auto_job:
            try:
                self.root.after_cancel(self.auto_job)
            except tk.TclError:
                pass
            self.auto_job = None
        interval = self._interval_ms()
        if interval > 0:
            self.auto_job = self.root.after(interval, self._auto_tick)

    def _auto_tick(self) -> None:
        self.auto_job = None
        if not self.refreshing:
            self.start_refresh()
        self._schedule_auto()

    def _on_close(self) -> None:
        self.closing = True
        if self.auto_job:
            try:
                self.root.after_cancel(self.auto_job)
            except tk.TclError:
                pass
        self.root.destroy()

    def on_nav(self, key: str) -> None:
        if key == "overview":
            self.current_nav = "overview"
            self.filter_mode = "all"
            self._update_nav_style()
            self._update_filter_style()
            self._render_rows()
        elif key == "sources":
            self.show_sources_dialog()
        elif key == "about":
            self.show_about_dialog()

    def _filtered_servers(self) -> list[MCPServer]:
        query = self.search_entry.value().strip().lower()
        results: list[MCPServer] = []
        for server in self.servers:
            if self.filter_mode == "online" and server.status not in ("online", "running"):
                continue
            if self.filter_mode == "issue" and server.status not in ("offline", "degraded", "missing"):
                continue
            if self.filter_mode == "running" and server.status != "running":
                continue
            if self.filter_mode == "http" and server.transport not in ("http", "sse"):
                continue
            if self.filter_mode == "stdio" and server.transport != "stdio":
                continue
            if query:
                haystack = " ".join(
                    [
                        server.name,
                        server.display_target,
                        server.status_text,
                        server.detail,
                        " ".join(CLIENT_LABELS.get(client, client) for client in server.presence),
                        " ".join(server.source_paths),
                        " ".join(server.wrapper_children),
                        " ".join(server.wrapped_by),
                    ]
                ).lower()
                if query not in haystack:
                    continue
            results.append(server)
        return results

    def _matrix_layout(self) -> list[tuple[str, int, int]]:
        cells: list[tuple[str, int, int]] = []
        position = 0
        for index, client in enumerate(self.matrix_clients):
            label = CLIENT_LABELS.get(client, client)
            width = max(46, int(len(label) * 6 + 14))
            cells.append((client, position, width))
            position += width + (14 if index < len(self.matrix_clients) - 1 else 0)
        return cells

    def _matrix_width(self) -> int:
        layout = self._matrix_layout()
        return layout[-1][1] + layout[-1][2] if layout else 0

    def _configure_columns(self, frame: tk.Frame) -> None:
        frame.grid_columnconfigure(0, weight=1, minsize=210)
        frame.grid_columnconfigure(1, minsize=58)
        frame.grid_columnconfigure(2, minsize=self._matrix_width())
        frame.grid_columnconfigure(3, minsize=150)
        frame.grid_columnconfigure(4, minsize=108)

    def _build_table_header(self) -> None:
        signature = tuple(self.matrix_clients)
        if getattr(self, "_header_signature", None) == signature:
            return
        self._header_signature = signature
        for child in self.table_header.winfo_children():
            child.destroy()
        self._configure_columns(self.table_header)
        labels = [("名称 / 地址", 0), ("传输", 1), ("实时状态", 3), ("操作", 4)]
        for text, column in labels:
            anchor = "w" if column in (0, 3) else "center"
            label = tk.Label(self.table_header, text=text, bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 8), anchor=anchor)
            label.grid(row=0, column=column, sticky="w" if column == 0 else "", padx=(12 if column == 0 else 0, 0))
        matrix = tk.Canvas(self.table_header, width=self._matrix_width(), height=32, bg=Theme.CARD, highlightthickness=0)
        matrix.grid(row=0, column=2, sticky="w")
        cells = self._matrix_layout()
        for client, left, width in cells:
            rounded_rect(matrix, left + 2, 3, left + width - 3, 29, 9, fill=Theme.ORANGE_SOFT, outline="#FFE0CE")
            matrix.create_text(left + width / 2, 16, text=CLIENT_LABELS.get(client, client), fill=Theme.ORANGE_DARK, font=(FONT_FAMILY, 7, "bold"))

        def describe_column(event: tk.Event) -> None:
            for name, left, width in cells:
                if left <= event.x < left + width:
                    self.status_left.configure(text=f"Agent：{CLIENT_LABELS.get(name, name)}")
                    return

        matrix.bind("<Motion>", describe_column)
        matrix.bind("<Leave>", lambda _event: self._restore_status_text())

    def _restore_status_text(self) -> None:
        if self.last_refresh:
            existing_files = sum(1 for item in self.discovery.files if item.exists) if self.discovery else 0
            warnings = len(self.discovery.errors) if self.discovery else 0
            self.status_left.configure(text=f"最后检测 {self.last_refresh.strftime('%H:%M:%S')} · 实际读取 {existing_files} 个位置 · {warnings} 个警告")

    def _render_signature(self, servers: list[MCPServer]) -> tuple[object, ...]:
        return (
            self.filter_mode,
            self.search_entry.value().strip().lower(),
            tuple(
                (
                    server.name,
                    server.origin,
                    server.transport,
                    server.display_target,
                    server.status,
                    server.status_text,
                    server.tools_count,
                    tuple(server.pids),
                    tuple(sorted(server.presence)),
                    server.error,
                    server.detail,
                    server.process_command,
                    tuple(server.wrapper_children),
                    tuple(server.wrapped_by),
                    tuple(
                        (
                            entry.get("name"),
                            entry.get("tools"),
                            entry.get("profile"),
                        )
                        for entry in server.docker_servers
                    ),
                )
                for server in servers
            ),
        )

    def _render_rows(self, force: bool = False) -> None:
        if not hasattr(self, "rows_inner"):
            return
        servers = self._filtered_servers()
        signature = self._render_signature(servers)
        if not force and getattr(self, "_rows_signature", None) == signature:
            return
        self._rows_signature = signature
        scroll_position = self.rows_canvas.yview()[0] if self.rows_canvas.yview() else 0.0
        for child in self.rows_inner.winfo_children():
            child.destroy()
        if not servers:
            text = "正在扫描本机 MCP…" if self.refreshing else "没有匹配的 MCP 服务"
            self.empty_label = tk.Label(self.rows_inner, text=text, bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 11), pady=70)
            self.empty_label.pack(fill="both", expand=True)
        else:
            for index, server in enumerate(servers):
                self._build_server_row(server, index)
        self.rows_inner.update_idletasks()
        self.rows_canvas.configure(scrollregion=self.rows_canvas.bbox("all"))
        self.rows_canvas.yview_moveto(scroll_position)

    def _transport_style(self, server: MCPServer) -> tuple[str, str, str]:
        transport = server.display_transport
        if transport == "http":
            return "HTTP", Theme.BLUE, Theme.BLUE_SOFT
        if transport == "sse":
            return "SSE", Theme.YELLOW, Theme.YELLOW_SOFT
        return "STDIO", "#6554C0", "#F0EEFF"

    def _status_subline(self, server: MCPServer) -> str:
        if server.status == "online":
            parts: list[str] = []
            if server.tools_count is not None:
                parts.append(f"{server.tools_count} 工具")
            if server.latency_ms is not None:
                parts.append(f"{server.latency_ms} ms")
            return " · ".join(parts) if parts else "MCP 握手成功"
        if server.status == "running":
            if server.pids:
                extra = f" +{len(server.pids) - 1}" if len(server.pids) > 1 else ""
                pid = f"PID {server.pids[0]}{extra}"
            else:
                pid = "进程运行中"
            memory = f" · {server.memory_mb:.1f} MB" if server.memory_mb else ""
            return pid + memory
        if server.status == "on_demand":
            if server.docker_servers:
                return f"{len(server.docker_servers)} 个 Docker 子服务"
            return "客户端按需拉起"
        if server.error:
            return truncate_middle(server.error, 30)
        return truncate_middle(server.detail or "等待检测", 30)

    def _draw_matrix(self, canvas: tk.Canvas, server: MCPServer) -> None:
        canvas.delete("all")
        row_bg = canvas.cget("bg")
        for client, left, width in self._matrix_layout():
            center_x = left + width / 2
            center_y = 26
            present = client in server.presence
            if present:
                rounded_rect(canvas, center_x - 10, center_y - 10, center_x + 10, center_y + 10, 5, fill=Theme.ORANGE, outline="")
                canvas.create_text(center_x, center_y - 1, text="✓", fill="white", font=(FONT_FAMILY, 10, "bold"))
            else:
                rounded_rect(canvas, center_x - 10, center_y - 10, center_x + 10, center_y + 10, 5, fill=row_bg, outline="#C9CFDA", width=1)

    def _build_server_row(self, server: MCPServer, index: int) -> None:
        row_bg = Theme.CARD if index % 2 == 0 else "#FBFCFF"
        row = tk.Frame(self.rows_inner, bg=row_bg, highlightbackground="#EFF1F6", highlightthickness=1)
        row.pack(fill="x", padx=6, pady=(0, 5))
        self._configure_columns(row)
        info = tk.Frame(row, bg=row_bg)
        info.grid(row=0, column=0, sticky="ew", padx=(12, 8), pady=8)
        name_line = tk.Frame(info, bg=row_bg)
        name_line.pack(anchor="w", fill="x")
        tk.Label(name_line, text=server.name, bg=row_bg, fg=Theme.TEXT, font=(FONT_FAMILY, 10, "bold")).pack(side="left")
        if server.wrapped_by:
            wrapper_label = "、".join(server.wrapped_by)
            tk.Label(name_line, text=f"由 {wrapper_label} 封装", bg=Theme.BLUE_SOFT, fg=Theme.BLUE, font=(FONT_FAMILY, 7, "bold"), padx=6, pady=1).pack(side="left", padx=(8, 0))
        elif server.origin == "process":
            tk.Label(name_line, text="进程发现", bg=row_bg, fg=Theme.MUTED, font=(FONT_FAMILY, 7), padx=6).pack(side="left", padx=(8, 0))
        elif server.origin == "cc_switch_inventory":
            tk.Label(name_line, text="CC Switch 清单", bg=row_bg, fg=Theme.MUTED, font=(FONT_FAMILY, 7), padx=6).pack(side="left", padx=(8, 0))
        if server.wrapper_children:
            tk.Label(name_line, text=f"HTTP 封装 {len(server.wrapper_children)} 个 MCP", bg=Theme.BLUE_SOFT, fg=Theme.BLUE, font=(FONT_FAMILY, 7, "bold"), padx=6, pady=1).pack(side="left", padx=(8, 0))
        full_target = server.display_target
        target = truncate_middle(full_target or "（未配置地址或命令）", 74)
        target_label = tk.Label(
            info,
            text=target,
            bg=row_bg,
            fg=Theme.MUTED,
            font=(FONT_MONO, 8),
            anchor="w",
            cursor="hand2" if full_target else "arrow",
        )
        target_label.pack(anchor="w", pady=(4, 0), fill="x")
        if full_target:
            tooltip = HoverTooltip(target_label, lambda value=full_target: value)
            target_label._hover_tooltip = tooltip

            def copy_target(_event: tk.Event | None = None) -> None:
                self._copy_text(row, full_target, f"已复制完整内容：{truncate_middle(full_target, 56)}")

            def show_target_menu(event: tk.Event) -> None:
                menu = tk.Menu(row, tearoff=0)
                menu.add_command(label="复制完整内容", command=copy_target)
                try:
                    menu.tk_popup(event.x_root, event.y_root)
                finally:
                    menu.grab_release()

            target_label.bind("<Button-1>", copy_target)
            target_label.bind("<Button-3>", show_target_menu)

        transport_text, transport_fg, transport_bg = self._transport_style(server)
        transport_label = tk.Label(row, text=transport_text, bg=transport_bg, fg=transport_fg, font=(FONT_FAMILY, 7, "bold"), padx=8, pady=3)
        transport_label.grid(row=0, column=1, padx=(0, 4))

        matrix = tk.Canvas(row, width=self._matrix_width(), height=52, bg=row_bg, highlightthickness=0)
        matrix.grid(row=0, column=2, sticky="w")
        self._draw_matrix(matrix, server)

        fg, soft = status_color(server.status)
        status_frame = tk.Frame(row, bg=row_bg)
        status_frame.grid(row=0, column=3, sticky="w", padx=(4, 4))
        status_title = tk.Frame(status_frame, bg=row_bg)
        status_title.pack(anchor="w")
        dot = tk.Canvas(status_title, width=10, height=18, bg=row_bg, highlightthickness=0)
        dot.pack(side="left")
        dot.create_oval(1, 5, 9, 13, fill=fg, outline="")
        status_label = tk.Label(status_title, text=server.status_text, bg=row_bg, fg=fg, font=(FONT_FAMILY, 9, "bold"))
        status_label.pack(side="left", padx=(2, 0))
        subline = self._status_subline(server)
        sub_label = tk.Label(status_frame, text=subline, bg=row_bg, fg=Theme.MUTED, font=(FONT_FAMILY, 7), anchor="w")
        sub_label.pack(anchor="w", padx=(12, 0), pady=(2, 0))

        actions = tk.Frame(row, bg=row_bg)
        actions.grid(row=0, column=4, padx=(2, 4))
        manage_action = tk.Button(
            actions,
            text="管理",
            bg=Theme.ORANGE,
            fg="white",
            activebackground=Theme.ORANGE_DARK,
            activeforeground="white",
            relief="flat",
            bd=0,
            padx=8,
            pady=5,
            font=(FONT_FAMILY, 8, "bold"),
            cursor="hand2",
            command=lambda item=server: self.show_manage_agents_dialog(item),
        )
        manage_action.pack(side="left")
        action = tk.Button(
            actions,
            text="详情",
            bg=Theme.ORANGE_SOFT,
            fg=Theme.ORANGE_DARK,
            activebackground="#FFE1D0",
            activeforeground=Theme.ORANGE_DARK,
            relief="flat",
            bd=0,
            padx=8,
            pady=5,
            font=(FONT_FAMILY, 8, "bold"),
            cursor="hand2",
            command=lambda item=server: self.show_server_detail(item),
        )
        action.pack(side="left", padx=(5, 0))

        def bind_detail(widget: tk.Misc) -> None:
            if widget is target_label:
                return
            widget.bind("<Double-Button-1>", lambda _event, item=server: self.show_server_detail(item))
            for child in widget.winfo_children():
                bind_detail(child)

        bind_detail(row)

    def show_server_detail(self, server: MCPServer) -> None:
        window = tk.Toplevel(self.root)
        window.title(f"{server.name} · MCP 详情")
        window.geometry("880x730")
        window.minsize(760, 620)
        window.configure(bg=Theme.BG)
        window.transient(self.root)
        header = tk.Frame(window, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        header.pack(fill="x", padx=18, pady=(18, 10))
        left = tk.Frame(header, bg=Theme.CARD)
        left.pack(side="left", fill="x", expand=True, padx=18, pady=14)
        tk.Label(left, text=server.name, bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 17, "bold")).pack(anchor="w")
        tk.Label(left, text=server.display_target or "（未配置地址或命令）", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_MONO, 8), wraplength=620, justify="left").pack(anchor="w", pady=(5, 0))
        fg, soft = status_color(server.status)
        pill = tk.Label(header, text=f"●  {server.status_text}", bg=soft, fg=fg, font=(FONT_FAMILY, 10, "bold"), padx=14, pady=7)
        pill.pack(side="right", padx=18)
        notebook = ttk.Notebook(window)
        notebook.pack(fill="both", expand=True, padx=18, pady=(0, 12))
        overview = tk.Frame(notebook, bg=Theme.CARD)
        sources = tk.Frame(notebook, bg=Theme.CARD)
        config = tk.Frame(notebook, bg=Theme.CARD)
        notebook.add(overview, text="  概览  ")
        notebook.add(sources, text="  客户端与来源  ")
        notebook.add(config, text="  脱敏配置  ")
        self._build_detail_overview(overview, server)
        self._build_detail_sources(sources, server)
        self._build_detail_config(config, server)
        footer = tk.Frame(window, bg=Theme.BG)
        footer.pack(fill="x", padx=18, pady=(0, 14))
        tk.Button(footer, text="复制脱敏配置", bg=Theme.CARD, fg=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, padx=14, pady=7, font=(FONT_FAMILY, 9), cursor="hand2", command=lambda: self._copy_text(window, json.dumps(server.sanitized_config(), ensure_ascii=False, indent=2), "脱敏配置已复制")).pack(side="left")
        open_button = tk.Button(footer, text="打开配置位置", bg=Theme.CARD, fg=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, padx=14, pady=7, font=(FONT_FAMILY, 9), cursor="hand2", command=lambda: open_path(server.primary_path))
        open_button.pack(side="left", padx=(8, 0))
        if not server.primary_path:
            open_button.configure(state="disabled")
        tk.Button(footer, text="管理 Agent", bg=Theme.ORANGE_SOFT, fg=Theme.ORANGE_DARK, activebackground="#FFE1D0", relief="flat", padx=14, pady=7, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=lambda: self.show_manage_agents_dialog(server, owner=window)).pack(side="left", padx=(8, 0))
        tk.Button(footer, text="删除 MCP", bg=Theme.RED_SOFT, fg=Theme.RED, activebackground="#FAD9DF", relief="flat", padx=14, pady=7, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=lambda: self.confirm_delete_server(server, owner=window)).pack(side="left", padx=(8, 0))
        tk.Button(footer, text="关闭", bg=Theme.ORANGE, fg="white", activebackground=Theme.ORANGE_DARK, activeforeground="white", relief="flat", padx=18, pady=7, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=window.destroy).pack(side="right")

    def _add_info_tile(self, parent: tk.Frame, row: int, column: int, label: str, value: str, color: str | None = None) -> None:
        tile = tk.Frame(parent, bg="#FAFBFD", highlightbackground="#EEF0F5", highlightthickness=1)
        tile.grid(row=row, column=column, sticky="nsew", padx=14, pady=6)
        tk.Label(tile, text=label, bg="#FAFBFD", fg=Theme.MUTED, font=(FONT_FAMILY, 8)).pack(anchor="w", padx=12, pady=(9, 2))
        tk.Label(tile, text=value or "—", bg="#FAFBFD", fg=color or Theme.TEXT, font=(FONT_FAMILY, 10, "bold"), wraplength=350, justify="left").pack(anchor="w", padx=12, pady=(0, 9))

    def _build_detail_overview(self, parent: tk.Frame, server: MCPServer) -> None:
        parent.grid_columnconfigure(0, weight=1, uniform="detail")
        parent.grid_columnconfigure(1, weight=1, uniform="detail")
        tools = str(server.tools_count) if server.tools_count is not None else "—"
        latency = f"{server.latency_ms} ms" if server.latency_ms is not None else "—"
        pids = ", ".join(str(pid) for pid in server.pids[:8]) + (" …" if len(server.pids) > 8 else "")
        memory = f"{server.memory_mb:.1f} MB" if server.memory_mb is not None else "—"
        fg, _ = status_color(server.status)
        self._add_info_tile(parent, 0, 0, "实时状态", server.status_text, fg)
        self._add_info_tile(parent, 0, 1, "传输方式", server.display_transport.upper())
        self._add_info_tile(parent, 1, 0, "工具数量", tools)
        self._add_info_tile(parent, 1, 1, "握手延迟", latency)
        self._add_info_tile(parent, 2, 0, "协议版本", server.protocol or "—")
        self._add_info_tile(parent, 2, 1, "ServerInfo", server.server_name or "—")
        self._add_info_tile(parent, 3, 0, "PID", pids or "—")
        self._add_info_tile(parent, 3, 1, "内存", memory)
        note_box = tk.Frame(parent, bg=Theme.CARD)
        note_box.grid(row=4, column=0, columnspan=2, sticky="ew", padx=14, pady=(8, 4))
        if server.wrapper_children:
            tk.Label(note_box, text="服务关系", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 8, "bold")).pack(anchor="w")
            tk.Label(note_box, text=f"本地 HTTP 入口，封装 stdio MCP：{', '.join(server.wrapper_children)}。Agent 调用此 HTTP 地址时，由被封装的子 MCP 执行。", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9), wraplength=780, justify="left").pack(anchor="w", pady=(2, 8))
        if server.wrapped_by:
            tk.Label(note_box, text="服务关系", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 8, "bold")).pack(anchor="w")
            tk.Label(note_box, text=f"由本地 HTTP 入口 {'、'.join(server.wrapped_by)} 封装。Agent 应连接该 HTTP 入口，而不是直接启动这个 stdio 进程。", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9), wraplength=780, justify="left").pack(anchor="w", pady=(2, 8))
        if server.error:
            tk.Label(note_box, text="错误信息", bg=Theme.CARD, fg=Theme.RED, font=(FONT_FAMILY, 9, "bold")).pack(anchor="w")
            tk.Label(note_box, text=server.error, bg=Theme.CARD, fg=Theme.RED, font=(FONT_FAMILY, 9), wraplength=780, justify="left").pack(anchor="w", pady=(2, 8))
        if server.detail:
            tk.Label(note_box, text="检测说明", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 8, "bold")).pack(anchor="w")
            tk.Label(note_box, text=server.detail, bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9), wraplength=780, justify="left").pack(anchor="w", pady=(2, 8))
        if server.docker_servers:
            tk.Label(parent, text=f"Docker MCP Profile 子服务（{len(server.docker_servers)}）", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 10, "bold")).grid(row=5, column=0, columnspan=2, sticky="w", padx=14, pady=(8, 4))
            table = ttk.Treeview(parent, columns=("name", "tools", "profile"), show="headings", height=min(7, max(3, len(server.docker_servers))))
            table.heading("name", text="服务")
            table.heading("tools", text="工具数")
            table.heading("profile", text="Profile")
            table.column("name", width=260, anchor="w")
            table.column("tools", width=80, anchor="center")
            table.column("profile", width=340, anchor="w")
            for entry in server.docker_servers:
                table.insert("", "end", values=(entry.get("name", ""), entry.get("tools", ""), entry.get("profile", "")))
            table.grid(row=6, column=0, columnspan=2, sticky="nsew", padx=14, pady=(0, 12))
            parent.grid_rowconfigure(6, weight=1)

    def _copy_text(self, parent: tk.Misc, text: str, note: str = "已复制") -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_left.configure(text=note)
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass

    def _build_detail_sources(self, parent: tk.Frame, server: MCPServer) -> None:
        tk.Label(parent, text="客户端启用矩阵", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 11, "bold")).pack(anchor="w", padx=16, pady=(14, 4))
        matrix = tk.Frame(parent, bg=Theme.CARD)
        matrix.pack(fill="x", padx=16, pady=(0, 10))
        for index, client in enumerate(self.matrix_clients):
            present = client in server.presence or (client == "process" and server.origin == "process")
            label = tk.Label(
                matrix,
                text=f"{'✓' if present else '○'}  {CLIENT_LABELS.get(client, client)}",
                bg=Theme.ORANGE_SOFT if present else Theme.GRAY_SOFT,
                fg=Theme.ORANGE_DARK if present else Theme.MUTED,
                font=(FONT_FAMILY, 8, "bold" if present else "normal"),
                padx=10,
                pady=5,
            )
            label.grid(row=index // 4, column=index % 4, sticky="w", padx=(0, 8), pady=4)
        tk.Label(parent, text="发现来源与配置位置", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 11, "bold")).pack(anchor="w", padx=16, pady=(4, 4))
        table_frame = tk.Frame(parent, bg=Theme.CARD)
        table_frame.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        table = ttk.Treeview(table_frame, columns=("client", "kind", "enabled", "detail"), show="headings", height=8)
        table.heading("client", text="客户端")
        table.heading("kind", text="来源类型")
        table.heading("enabled", text="启用")
        table.heading("detail", text="路径 / 说明")
        table.column("client", width=130, anchor="w")
        table.column("kind", width=130, anchor="w")
        table.column("enabled", width=60, anchor="center")
        table.column("detail", width=500, anchor="w")
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        table.pack(side="left", fill="both", expand=True)
        source_map: dict[str, tuple[str, str]] = {}
        if server.sources:
            for index, source in enumerate(server.sources.values()):
                kind = {"live": "客户端实时配置", "cc-switch": "CC Switch 统一清单", "process": "运行进程发现"}.get(source.origin, source.origin)
                detail = source.note or source.path or "运行进程"
                item_id = table.insert("", "end", values=(CLIENT_LABELS.get(source.client, "CC Switch" if source.client == "cc-switch" else source.client), kind, "是" if source.enabled else "否", detail))
                source_map[item_id] = (source.path, detail)
        else:
            table.insert("", "end", values=("—", "—", "—", "无额外来源信息"))
        actions = tk.Frame(parent, bg=Theme.CARD)
        actions.pack(fill="x", padx=16, pady=(0, 14))

        def selected_path() -> str:
            selection = table.selection()
            if not selection:
                return server.primary_path
            return source_map.get(selection[0], ("", ""))[0]

        def open_selected() -> None:
            path = selected_path()
            if path:
                open_path(path)

        def copy_selected() -> None:
            path = selected_path()
            if path:
                self._copy_text(parent, path, "配置路径已复制")

        tk.Button(actions, text="打开所选位置", bg=Theme.CARD, fg=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, padx=12, pady=6, font=(FONT_FAMILY, 9), cursor="hand2", command=open_selected).pack(side="left")
        tk.Button(actions, text="复制路径", bg=Theme.CARD, fg=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, padx=12, pady=6, font=(FONT_FAMILY, 9), cursor="hand2", command=copy_selected).pack(side="left", padx=(8, 0))
        button = tk.Button(actions, text="打开配置文件", bg=Theme.ORANGE_SOFT, fg=Theme.ORANGE_DARK, relief="flat", padx=12, pady=6, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=open_selected)
        button.pack(side="right")
        table.bind("<Double-Button-1>", lambda _event: open_selected())

    def _build_detail_config(self, parent: tk.Frame, server: MCPServer) -> None:
        tk.Label(parent, text="以下配置已自动脱敏：Token、API Key、Cookie、Header 值和环境变量值不会显示。", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 8), anchor="w").pack(fill="x", padx=14, pady=(12, 6))
        frame = tk.Frame(parent, bg=Theme.CARD)
        frame.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        text = tk.Text(frame, bg="#111827", fg="#E5E7EB", insertbackground="#E5E7EB", relief="flat", bd=0, font=(FONT_MONO, 9), wrap="word", padx=14, pady=12)
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)
        payload = server.sanitized_config()
        if server.process_command:
            payload["process_command"] = server.process_command
        if server.docker_servers:
            payload["docker_profile_servers"] = [
                {"name": entry.get("name"), "tools": entry.get("tools"), "profile": entry.get("profile")}
                for entry in server.docker_servers
            ]
        if server.wrapper_children:
            payload["wrapper_children"] = list(server.wrapper_children)
        if server.wrapped_by:
            payload["wrapped_by"] = list(server.wrapped_by)
        text.insert("1.0", json.dumps(payload, ensure_ascii=False, indent=2))
        text.configure(state="disabled")

    def _refresh_after_change(self) -> None:
        if self.closing:
            return
        if self.refreshing:
            self.root.after(250, self._refresh_after_change)
        else:
            self.start_refresh(manual=True)

    def confirm_delete_server(self, server: MCPServer, owner: tk.Toplevel | None = None, extra_owner: tk.Toplevel | None = None) -> None:
        if server.origin == "process":
            messagebox.showinfo("无法删除", "该条目仅由运行进程发现，没有可删除的 Agent 配置。", parent=owner or self.root)
            return
        confirmed = messagebox.askyesno(
            "删除 MCP",
            f"确定删除“{server.name}”吗？\n\n这会从 Claude、Codex、Gemini、OpenCode、Hermes、Grok、Minimax 和 Pi 中移除同名配置，并删除 CC Switch 清单记录。\n\n修改前会自动备份。",
            parent=owner or self.root,
        )
        if not confirmed:
            return
        try:
            result = MCPManager().delete_server(server)
        except (ManagementError, OSError, sqlite3.Error) as exc:
            messagebox.showerror("删除失败", str(exc), parent=owner or self.root)
            return
        messagebox.showinfo("删除完成", f"已删除“{server.name}”。\n\n备份位置：\n{result.backup_dir}", parent=owner or self.root)
        for window in (owner, extra_owner):
            if window is not None and window.winfo_exists():
                window.destroy()
        self._refresh_after_change()

    def show_manage_agents_dialog(self, server: MCPServer, owner: tk.Toplevel | None = None) -> None:
        if server.origin == "process":
            messagebox.showinfo("无法管理", "该条目仅由运行进程发现，缺少可安全写入的原始配置。请先在对应 Agent 中配置后再管理。", parent=owner or self.root)
            return
        try:
            manager = MCPManager()
            assignments = manager.assignments(server)
        except (ManagementError, OSError, sqlite3.Error) as exc:
            messagebox.showerror("无法读取管理状态", str(exc), parent=owner or self.root)
            return
        window = tk.Toplevel(self.root)
        window.title(f"管理 {server.name} · Agent 配置")
        window.geometry("820x680")
        window.minsize(740, 600)
        window.configure(bg=Theme.BG)
        window.transient(self.root)
        header = tk.Frame(window, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        header.pack(fill="x", padx=18, pady=(18, 10))
        tk.Label(header, text=server.name, bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 17, "bold")).pack(anchor="w", padx=18, pady=(14, 3))
        tk.Label(header, text=server.display_target or "（未配置地址或命令）", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_MONO, 8), wraplength=740, justify="left").pack(anchor="w", padx=18, pady=(0, 14))
        notice = tk.Frame(window, bg=Theme.ORANGE_SOFT, highlightbackground="#FFE2D2", highlightthickness=1)
        notice.pack(fill="x", padx=18, pady=(0, 10))
        tk.Label(notice, text="勾选即启用并立即写入对应 Agent；取消勾选会停用并从该 Agent 移除。修改前自动备份，请先退出 CC Switch。", bg=Theme.ORANGE_SOFT, fg=Theme.ORANGE_DARK, font=(FONT_FAMILY, 8), justify="left", wraplength=760).pack(anchor="w", padx=12, pady=9)
        card = tk.Frame(window, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        card.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        tk.Label(card, text="Agent 配置", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 11, "bold")).pack(anchor="w", padx=16, pady=(14, 6))
        variables: dict[str, tk.BooleanVar] = {}
        for assignment in assignments:
            row = tk.Frame(card, bg=Theme.CARD)
            row.pack(fill="x", padx=16, pady=5)
            variable = tk.BooleanVar(value=assignment.enabled)
            variables[assignment.key] = variable
            check = tk.Checkbutton(
                row,
                text=assignment.label,
                variable=variable,
                state="normal" if assignment.available else "disabled",
                bg=Theme.CARD,
                fg=Theme.TEXT if assignment.available else Theme.FAINT,
                activebackground=Theme.CARD,
                activeforeground=Theme.TEXT,
                selectcolor=Theme.CARD,
                highlightthickness=0,
                bd=0,
                font=(FONT_FAMILY, 9, "bold"),
                width=18,
                anchor="w",
                cursor="hand2" if assignment.available else "arrow",
            )
            check.pack(side="left")
            state_text = "已登记" if assignment.stored else "仅本机配置"
            if not assignment.available:
                state_text = "未安装或未初始化"
            tk.Label(row, text=state_text, bg=Theme.GREEN_SOFT if assignment.available else Theme.GRAY_SOFT, fg=Theme.GREEN if assignment.available else Theme.MUTED, font=(FONT_FAMILY, 7, "bold"), padx=8, pady=3).pack(side="left", padx=(8, 8))
            tk.Label(row, text=truncate_middle(assignment.path, 58), bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_MONO, 7), anchor="w").pack(side="left", fill="x", expand=True)
        footer = tk.Frame(window, bg=Theme.BG)
        footer.pack(fill="x", padx=18, pady=(0, 14))
        tk.Button(footer, text="删除此 MCP", bg=Theme.RED_SOFT, fg=Theme.RED, activebackground="#FAD9DF", relief="flat", padx=14, pady=8, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=lambda: self.confirm_delete_server(server, owner=window, extra_owner=owner)).pack(side="left")

        def save() -> None:
            selected = {key for key, variable in variables.items() if variable.get() and next(item for item in assignments if item.key == key).available}
            try:
                result = manager.apply_assignments(server, selected)
            except (ManagementError, OSError, sqlite3.Error) as exc:
                messagebox.showerror("保存失败", str(exc), parent=window)
                return
            enabled = "、".join(result.enabled_agents) if result.enabled_agents else "无（仅保留在 CC Switch 清单中，状态为停用）"
            messagebox.showinfo("保存完成", f"已更新“{server.name}”。\n\n启用 Agent：{enabled}\n\n备份位置：\n{result.backup_dir}", parent=window)
            if window.winfo_exists():
                window.destroy()
            if owner is not None and owner.winfo_exists():
                owner.destroy()
            self._refresh_after_change()

        tk.Button(footer, text="保存并应用", bg=Theme.ORANGE, fg="white", activebackground=Theme.ORANGE_DARK, activeforeground="white", relief="flat", padx=18, pady=8, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=save).pack(side="right")
        tk.Button(footer, text="取消", bg=Theme.CARD, fg=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, padx=14, pady=8, font=(FONT_FAMILY, 9), cursor="hand2", command=window.destroy).pack(side="right", padx=(0, 8))

    def show_create_mcp_dialog(self) -> None:
        try:
            manager = MCPManager()
            options = manager.assignments(MCPServer(name="__mcp_center_new__", transport="http", url="http://127.0.0.1"))
        except (ManagementError, OSError, sqlite3.Error) as exc:
            messagebox.showerror("无法配置 MCP", str(exc), parent=self.root)
            return
        window = tk.Toplevel(self.root)
        window.title("配置新的 MCP")
        window.geometry("820x720")
        window.minsize(760, 650)
        window.configure(bg=Theme.BG)
        window.transient(self.root)
        header = tk.Frame(window, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        header.pack(fill="x", padx=18, pady=(18, 10))
        tk.Label(header, text="配置新的 MCP", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 17, "bold")).pack(anchor="w", padx=18, pady=(14, 3))
        tk.Label(header, text="写入 CC Switch 统一清单，并同步到所选 Agent 的原生配置文件。", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 9)).pack(anchor="w", padx=18, pady=(0, 14))
        form = tk.Frame(window, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        form.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        form.grid_columnconfigure(1, weight=1)
        tk.Label(form, text="MCP 名称", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9, "bold")).grid(row=0, column=0, sticky="w", padx=(16, 10), pady=(14, 8))
        name_entry = tk.Entry(form, bg="#FAFBFD", fg=Theme.TEXT, insertbackground=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, font=(FONT_FAMILY, 9))
        name_entry.grid(row=0, column=1, sticky="ew", padx=(0, 16), pady=(14, 8), ipady=6)
        tk.Label(form, text="传输方式", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9, "bold")).grid(row=1, column=0, sticky="w", padx=(16, 10), pady=8)
        transport_var = tk.StringVar(value="HTTP")
        transport_combo = ttk.Combobox(form, textvariable=transport_var, values=["HTTP", "SSE", "STDIO"], state="readonly", width=18)
        transport_combo.grid(row=1, column=1, sticky="w", padx=(0, 16), pady=8, ipady=3)
        remote_frame = tk.Frame(form, bg=Theme.CARD)
        remote_frame.grid(row=2, column=0, columnspan=2, sticky="ew")
        remote_frame.grid_columnconfigure(1, weight=1)
        tk.Label(remote_frame, text="服务地址", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9, "bold")).grid(row=0, column=0, sticky="nw", padx=(16, 10), pady=8)
        url_entry = tk.Entry(remote_frame, bg="#FAFBFD", fg=Theme.TEXT, insertbackground=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, font=(FONT_FAMILY, 9))
        url_entry.grid(row=0, column=1, sticky="ew", padx=(0, 16), pady=8, ipady=6)
        tk.Label(remote_frame, text="请求头（JSON，可留空）", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9, "bold")).grid(row=1, column=0, sticky="nw", padx=(16, 10), pady=8)
        headers_text = tk.Text(remote_frame, height=5, bg="#FAFBFD", fg=Theme.TEXT, insertbackground=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, font=(FONT_MONO, 8), wrap="word")
        headers_text.grid(row=1, column=1, sticky="ew", padx=(0, 16), pady=8)
        stdio_frame = tk.Frame(form, bg=Theme.CARD)
        stdio_frame.grid(row=2, column=0, columnspan=2, sticky="ew")
        stdio_frame.grid_columnconfigure(1, weight=1)
        tk.Label(stdio_frame, text="启动命令", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9, "bold")).grid(row=0, column=0, sticky="nw", padx=(16, 10), pady=8)
        command_entry = tk.Entry(stdio_frame, bg="#FAFBFD", fg=Theme.TEXT, insertbackground=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, font=(FONT_FAMILY, 9))
        command_entry.grid(row=0, column=1, sticky="ew", padx=(0, 16), pady=8, ipady=6)
        tk.Label(stdio_frame, text="参数（每行一个）", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9, "bold")).grid(row=1, column=0, sticky="nw", padx=(16, 10), pady=8)
        args_text = tk.Text(stdio_frame, height=3, bg="#FAFBFD", fg=Theme.TEXT, insertbackground=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, font=(FONT_MONO, 8), wrap="word")
        args_text.grid(row=1, column=1, sticky="ew", padx=(0, 16), pady=8)
        tk.Label(stdio_frame, text="环境变量（JSON，可留空）", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9, "bold")).grid(row=2, column=0, sticky="nw", padx=(16, 10), pady=8)
        env_text = tk.Text(stdio_frame, height=5, bg="#FAFBFD", fg=Theme.TEXT, insertbackground=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, font=(FONT_MONO, 8), wrap="word")
        env_text.grid(row=2, column=1, sticky="ew", padx=(0, 16), pady=8)

        def update_transport(_event: tk.Event | None = None) -> None:
            if transport_var.get() == "STDIO":
                remote_frame.grid_remove()
                stdio_frame.grid()
            else:
                stdio_frame.grid_remove()
                remote_frame.grid()

        transport_combo.bind("<<ComboboxSelected>>", update_transport)
        update_transport()
        agent_frame = tk.Frame(window, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        agent_frame.pack(fill="x", padx=18, pady=(0, 10))
        tk.Label(agent_frame, text="配置到 Agent", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 11, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(12, 6))
        agent_vars: dict[str, tk.BooleanVar] = {}
        for index, option in enumerate(options):
            variable = tk.BooleanVar(value=False)
            agent_vars[option.key] = variable
            text = option.label if option.available else f"{option.label}（未安装）"
            check = tk.Checkbutton(agent_frame, text=text, variable=variable, state="normal" if option.available else "disabled", bg=Theme.CARD, fg=Theme.TEXT if option.available else Theme.FAINT, activebackground=Theme.CARD, selectcolor=Theme.CARD, highlightthickness=0, bd=0, font=(FONT_FAMILY, 9), cursor="hand2" if option.available else "arrow")
            check.grid(row=1 + index // 2, column=index % 2, sticky="w", padx=16, pady=5)
        footer = tk.Frame(window, bg=Theme.BG)
        footer.pack(fill="x", padx=18, pady=(0, 14))

        def parse_object(widget: tk.Text, label: str) -> dict[str, Any]:
            value = widget.get("1.0", "end").strip()
            if not value:
                return {}
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ManagementError(f"{label} 不是有效的 JSON：{exc}") from exc
            if not isinstance(parsed, dict):
                raise ManagementError(f"{label} 必须是 JSON 对象")
            return {str(key): str(item) for key, item in parsed.items()}

        def save() -> None:
            name = name_entry.get().strip()
            transport = transport_var.get().lower()
            try:
                if transport == "stdio":
                    spec: dict[str, Any] = {
                        "type": "stdio",
                        "command": command_entry.get().strip(),
                        "args": [line for line in args_text.get("1.0", "end").splitlines() if line.strip()],
                        "env": parse_object(env_text, "环境变量"),
                    }
                else:
                    spec = {"type": transport, "url": url_entry.get().strip(), "headers": parse_object(headers_text, "请求头")}
                selected = {key for key, variable in agent_vars.items() if variable.get() and next(item for item in options if item.key == key).available}
                result = manager.create_server(name, spec, selected)
            except (ManagementError, OSError, sqlite3.Error) as exc:
                messagebox.showerror("配置失败", str(exc), parent=window)
                return
            messagebox.showinfo("配置完成", f"已创建“{name}”。\n\n已启用：{'、'.join(result.enabled_agents)}\n\n备份位置：\n{result.backup_dir}", parent=window)
            window.destroy()
            self._refresh_after_change()

        tk.Button(footer, text="保存并配置", bg=Theme.ORANGE, fg="white", activebackground=Theme.ORANGE_DARK, activeforeground="white", relief="flat", padx=18, pady=8, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=save).pack(side="right")
        tk.Button(footer, text="取消", bg=Theme.CARD, fg=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, padx=14, pady=8, font=(FONT_FAMILY, 9), cursor="hand2", command=window.destroy).pack(side="right", padx=(0, 8))

    def show_sources_dialog(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("配置来源 · 扫描位置")
        window.geometry("1020x650")
        window.minsize(820, 520)
        window.configure(bg=Theme.BG)
        window.transient(self.root)
        header = tk.Frame(window, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        header.pack(fill="x", padx=18, pady=(18, 10))
        tk.Label(header, text="本机 MCP 配置来源", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 16, "bold")).pack(anchor="w", padx=18, pady=(14, 3))
        tk.Label(
            header,
            text="此窗口只检查下列位置是否存在并解析 MCP 清单；MCP 的启用、停用和删除请使用主界面的管理功能。",
            bg=Theme.CARD,
            fg=Theme.MUTED,
            font=(FONT_FAMILY, 9),
        ).pack(anchor="w", padx=18, pady=(0, 14))
        files = list(self.discovery.files) if self.discovery else []
        files.sort(key=lambda item: (not item.exists, CLIENT_LABELS.get(item.client, "CC Switch" if item.client == "cc_switch" else item.client).lower()))
        exists_count = sum(1 for item in files if item.exists)
        summary = tk.Frame(window, bg=Theme.BG)
        summary.pack(fill="x", padx=18, pady=(0, 10))
        tk.Label(summary, text=f"✓ 已发现 {exists_count} 个存在的位置", bg=Theme.GREEN_SOFT, fg=Theme.GREEN, font=(FONT_FAMILY, 9, "bold"), padx=12, pady=6).pack(side="left")
        tk.Label(summary, text=f"共检查 {len(files)} 个候选位置", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 9), padx=12, pady=6).pack(side="left", padx=(8, 0))
        card = tk.Frame(window, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        card.pack(fill="both", expand=True, padx=18, pady=(0, 12))
        table_frame = tk.Frame(card, bg=Theme.CARD)
        table_frame.pack(fill="both", expand=True, padx=12, pady=12)
        table = ttk.Treeview(table_frame, columns=("client", "state", "count", "path", "detail"), show="headings")
        headings = [("client", "客户端 / 来源"), ("state", "状态"), ("count", "MCP"), ("path", "本机路径"), ("detail", "说明 / 错误")]
        widths = {"client": 125, "state": 72, "count": 55, "path": 390, "detail": 220}
        for column, title in headings:
            table.heading(column, text=title, anchor="w")
            table.column(column, width=widths[column], minwidth=45, anchor="w", stretch=column in ("path", "detail"))
        vertical = ttk.Scrollbar(table_frame, orient="vertical", command=table.yview)
        horizontal = ttk.Scrollbar(table_frame, orient="horizontal", command=table.xview)
        table.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.pack(side="right", fill="y")
        horizontal.pack(side="bottom", fill="x")
        table.pack(side="left", fill="both", expand=True)
        record_map: dict[str, Any] = {}
        for record in files:
            client = CLIENT_LABELS.get(record.client, "CC Switch" if record.client == "cc_switch" else record.client)
            state = "存在" if record.exists else "未发现"
            detail = record.error or ("统一清单" if record.client == "cc_switch" else (f"发现 {record.servers} 个 MCP" if record.exists else "此客户端未在此位置保存配置"))
            item_id = table.insert("", "end", values=(client, state, record.servers if record.exists else "—", record.path, detail))
            record_map[item_id] = record
        if not files:
            table.insert("", "end", values=("—", "—", "—", "尚未完成首次扫描", "请先点击“立即检测”"))
        actions = tk.Frame(window, bg=Theme.BG)
        actions.pack(fill="x", padx=18, pady=(0, 14))
        open_button = tk.Button(actions, text="打开所选位置", bg=Theme.CARD, fg=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, padx=14, pady=7, font=(FONT_FAMILY, 9), cursor="hand2")
        copy_button = tk.Button(actions, text="复制路径", bg=Theme.CARD, fg=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, padx=14, pady=7, font=(FONT_FAMILY, 9), cursor="hand2")
        open_button.pack(side="left")
        copy_button.pack(side="left", padx=(8, 0))

        def selected_record() -> Any:
            selection = table.selection()
            return record_map.get(selection[0]) if selection else None

        def update_actions(_event: tk.Event | None = None) -> None:
            enabled = selected_record() is not None
            open_button.configure(state="normal" if enabled else "disabled")
            copy_button.configure(state="normal" if enabled else "disabled")

        def open_selected(_event: tk.Event | None = None) -> None:
            record = selected_record()
            if record and record.exists:
                open_path(record.path)

        def copy_selected() -> None:
            record = selected_record()
            if record:
                self._copy_text(window, record.path, "配置路径已复制")

        def rescan() -> None:
            window.destroy()
            self.start_refresh(manual=True)

        open_button.configure(command=open_selected)
        copy_button.configure(command=copy_selected)
        table.bind("<<TreeviewSelect>>", update_actions)
        table.bind("<Double-Button-1>", open_selected)
        update_actions()
        tk.Button(actions, text="关闭", bg=Theme.ORANGE, fg="white", activebackground=Theme.ORANGE_DARK, activeforeground="white", relief="flat", padx=18, pady=7, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=window.destroy).pack(side="right")
        tk.Button(actions, text="重新扫描", bg=Theme.CARD, fg=Theme.TEXT, relief="flat", highlightbackground=Theme.BORDER, highlightthickness=1, padx=14, pady=7, font=(FONT_FAMILY, 9), cursor="hand2", command=rescan).pack(side="right", padx=(0, 8))

    def show_about_dialog(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("关于 MCP Center")
        window.geometry("690x700")
        window.resizable(False, False)
        window.configure(bg=Theme.BG)
        window.transient(self.root)
        hero = tk.Frame(window, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        hero.pack(fill="x", padx=20, pady=(20, 10))
        mark = tk.Canvas(hero, width=54, height=54, bg=Theme.CARD, highlightthickness=0)
        mark.pack(side="left", padx=(18, 12), pady=16)
        rounded_rect(mark, 2, 2, 52, 52, 15, fill=Theme.ORANGE, outline="")
        mark.create_text(27, 27, text="M", fill="white", font=(FONT_FAMILY, 22, "bold"))
        title = tk.Frame(hero, bg=Theme.CARD)
        title.pack(side="left", pady=16)
        tk.Label(title, text="MCP Center", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 18, "bold")).pack(anchor="w")
        tk.Label(title, text=f"本地 MCP 发现、检测与管理工具 · v{__version__}", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 9)).pack(anchor="w", pady=(3, 0))
        body = tk.Frame(window, bg=Theme.CARD, highlightbackground=Theme.BORDER, highlightthickness=1)
        body.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        tk.Label(body, text="它做什么", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 11, "bold")).pack(anchor="w", padx=18, pady=(16, 8))
        features = [
            "扫描本机多个客户端和 CC Switch 清单中的 MCP 配置，并合并重复项。",
            "匹配当前运行进程，显示 PID、内存和仅由进程发现的 MCP。",
            "对 HTTP MCP 执行 initialize 与 tools/list 握手，显示工具数和延迟。",
            "读取 Docker MCP Profile 摘要，展开查看该 Profile 下的子服务。",
            "为 Claude、Codex、Gemini、OpenCode、Hermes、Grok、Minimax 和 Pi 启用、停用、新增或删除 MCP。",
            "按固定间隔刷新状态，并导出已脱敏的 JSON 诊断报告。",
        ]
        for line in features:
            tk.Label(body, text=f"●  {line}", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 9), justify="left", wraplength=600).pack(anchor="w", padx=18, pady=3)
        tk.Label(body, text="边界与限制", bg=Theme.CARD, fg=Theme.TEXT, font=(FONT_FAMILY, 11, "bold")).pack(anchor="w", padx=18, pady=(14, 8))
        limits = [
            "管理操作只修改 MCP 配置和 CC Switch 清单，不修改 Magpie、系统代理或任何代理网关。",
            "每次写入前自动备份 CC Switch 数据库和相关客户端配置；写入失败会回滚。",
            "不会主动启动 stdio MCP；未运行时只判断命令是否存在。",
            "HTTP/SSE 检测不代替客户端自己的 OAuth 登录流程；/sse 端点只检查可达性。",
            "报告与详情会隐藏 Token、API Key、Cookie、Header 值、环境变量值和敏感命令参数。",
        ]
        for line in limits:
            tk.Label(body, text=f"○  {line}", bg=Theme.CARD, fg=Theme.MUTED, font=(FONT_FAMILY, 9), justify="left", wraplength=600).pack(anchor="w", padx=18, pady=3)
        footer = tk.Frame(window, bg=Theme.BG)
        footer.pack(fill="x", padx=20, pady=(0, 16))
        tk.Label(footer, text="本地管理 · 不接管代理网关", bg=Theme.GREEN_SOFT, fg=Theme.GREEN, font=(FONT_FAMILY, 9, "bold"), padx=12, pady=6).pack(side="left")
        tk.Button(footer, text="关闭", bg=Theme.ORANGE, fg="white", activebackground=Theme.ORANGE_DARK, activeforeground="white", relief="flat", padx=20, pady=7, font=(FONT_FAMILY, 9, "bold"), cursor="hand2", command=window.destroy).pack(side="right")

    def export_report(self) -> None:
        if not self.discovery or not self.servers:
            messagebox.showinfo("尚无检测结果", "请等待首次扫描完成后再导出报告。", parent=self.root)
            return
        default_name = f"MCPCenter-report-{datetime.now():%Y%m%d-%H%M%S}.json"
        target = filedialog.asksaveasfilename(
            parent=self.root,
            title="导出 MCP 检测报告",
            defaultextension=".json",
            initialfile=default_name,
            filetypes=[("JSON 报告", "*.json"), ("所有文件", "*.*")],
        )
        if not target:
            return
        report_servers: list[dict[str, Any]] = []
        for server in sorted(self.servers, key=lambda item: item.name.lower()):
            entry = server.sanitized_config()
            entry.update(
                {
                    "status": server.status,
                    "status_text": server.status_text,
                    "origin": server.origin,
                    "protocol": server.protocol,
                    "server_name": server.server_name,
                    "tools_count": server.tools_count,
                    "latency_ms": server.latency_ms,
                    "pids": list(server.pids),
                    "memory_mb": server.memory_mb,
                    "detail": server.detail,
                    "clients": sorted(server.presence),
                    "last_checked": server.last_checked.isoformat(timespec="seconds") if server.last_checked else None,
                }
            )
            if server.process_command:
                entry["process_command"] = server.process_command
            if server.docker_servers:
                entry["docker_profile_servers"] = [
                    {
                        "name": item.get("name"),
                        "tools": item.get("tools"),
                        "profile": item.get("profile"),
                        "profile_id": item.get("profile_id"),
                    }
                    for item in server.docker_servers
                ]
            if server.wrapper_children:
                entry["wrapper_children"] = list(server.wrapper_children)
            if server.wrapped_by:
                entry["wrapped_by"] = list(server.wrapped_by)
            entry["sources"] = [
                {
                    "client": source.client,
                    "origin": source.origin,
                    "path": source.path,
                    "enabled": source.enabled,
                    "note": source.note,
                }
                for source in server.sources.values()
            ]
            report_servers.append(entry)
        online = sum(1 for server in self.servers if server.status in ("online", "running"))
        issues = sum(1 for server in self.servers if server.status in ("offline", "degraded", "missing"))
        payload = {
            "tool": "MCP Center",
            "version": __version__,
            "mode": "local-management",
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "summary": {
                "total": len(self.servers),
                "online_or_running": online,
                "needs_attention": issues,
                "configured": sum(1 for server in self.servers if server.origin != "process"),
                "process_only": sum(1 for server in self.servers if server.origin == "process"),
            },
            "discovery": {
                "scanned_at": self.discovery.scanned_at.isoformat(timespec="seconds"),
                "errors": list(self.discovery.errors),
                "locations": [
                    {
                        "client": item.client,
                        "path": item.path,
                        "exists": item.exists,
                        "servers": item.servers,
                        "error": item.error,
                    }
                    for item in self.discovery.files
                ],
            },
            "servers": report_servers,
        }
        try:
            destination = Path(target)
            temporary = destination.with_name(destination.name + ".tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(destination)
        except OSError as exc:
            messagebox.showerror("导出失败", f"无法写入报告：{exc}", parent=self.root)
            return
        self.status_left.configure(text=f"报告已导出：{destination.name}")
        messagebox.showinfo("导出完成", f"脱敏检测报告已保存到：\n{destination}", parent=self.root)


def main() -> None:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    root = tk.Tk()
    MCPCenterApp(root)
    root.mainloop()
