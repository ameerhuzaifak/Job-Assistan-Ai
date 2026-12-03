"""Modern Desktop GUI for Job Assistant (Tkinter + ttk)."""

from __future__ import annotations

import importlib
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any

import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

import config
from database import VALID_STATUSES, JobDatabase

REQUIRED_PACKAGES = [
    ("dotenv", "python-dotenv"),
    ("pydantic", "pydantic"),
    ("google.genai", "google-genai"),
    ("jobspy", "python-jobspy"),
    ("playwright", "playwright"),
    ("jinja2", "jinja2"),
    ("bs4", "beautifulsoup4"),
    ("pandas", "pandas"),
]

DEFAULT_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
    "gemini-3-flash",
    "gemini-2.5-flash-lite",
]

# Palette
SIDEBAR_BG = "#0f172a"
SIDEBAR_CARD = "#1e293b"
SIDEBAR_HOVER = "#334155"
ACCENT_BLUE = "#2563eb"
ACCENT_BLUE_HOVER = "#1d4ed8"
ACCENT_GREEN = "#059669"
ACCENT_RED = "#dc2626"
BG_MAIN = "#f1f5f9"
CARD_BG = "#ffffff"
BORDER_COLOR = "#cbd5e1"
TEXT_DARK = "#0f172a"
TEXT_MUTED = "#475569"


class QueueLogHandler(logging.Handler):
    """Thread-safe logging handler forwarding records to the GUI queue."""

    def __init__(self, log_queue: queue.Queue[tuple[str, Any]]) -> None:
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.log_queue.put(("log", (record.levelname, msg)))
        except Exception:
            pass


class JobAssistantGUI:
    """Modern desktop shell for the Job Assistant automation pipeline."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Job Assistant AI — Discovery, ATS Tailoring & Auto-Applier")
        self.root.geometry("1320x820")
        self.root.minsize(1080, 700)
        self.root.configure(bg=BG_MAIN)

        self.db = JobDatabase()
        self.ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.stop_event = threading.Event()
        self.worker_thread: threading.Thread | None = None

        self._review_event = threading.Event()
        self._review_choice = "s"
        self._login_event = threading.Event()

        self.nav_buttons: dict[str, tk.Button] = {}
        self.views: dict[str, tk.Frame] = {}
        self.active_view = "jobs"

        self._setup_logging()
        self._configure_styles()
        self._build_ui()
        self._check_dependencies()
        self.refresh_jobs_table()
        self.refresh_status_counts()
        self._show_view("jobs")
        self._poll_queue()

    def _setup_logging(self) -> None:
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)
        for handler in list(root_logger.handlers):
            if isinstance(handler, QueueLogHandler):
                root_logger.removeHandler(handler)
        q_handler = QueueLogHandler(self.ui_queue)
        q_handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%H:%M:%S")
        )
        root_logger.addHandler(q_handler)

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        for theme in ("vista", "clam", "default"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break

        style.configure("TFrame", background=BG_MAIN)
        style.configure("Card.TFrame", background=CARD_BG)
        style.configure("TLabel", background=BG_MAIN, foreground=TEXT_DARK, font=("Segoe UI", 9))
        style.configure("Card.TLabel", background=CARD_BG, foreground=TEXT_DARK, font=("Segoe UI", 9))
        style.configure("Muted.TLabel", background=CARD_BG, foreground=TEXT_MUTED, font=("Segoe UI", 8))
        style.configure("Section.TLabelframe", background=CARD_BG)
        style.configure(
            "Section.TLabelframe.Label",
            background=CARD_BG,
            foreground=TEXT_DARK,
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "Treeview",
            background=CARD_BG,
            foreground=TEXT_DARK,
            fieldbackground=CARD_BG,
            rowheight=27,
            font=("Segoe UI", 9),
        )
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))

    def _make_flat_button(
        self,
        parent: tk.Widget,
        text: str,
        command: Any,
        *,
        bg: str = SIDEBAR_CARD,
        fg: str = "#f8fafc",
        active_bg: str = SIDEBAR_HOVER,
        font: tuple[str, int, str] | tuple[str, int] = ("Segoe UI", 9, "bold"),
        pady: int = 7,
        padx: int = 12,
        anchor: str = "center",
    ) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=active_bg,
            activeforeground=fg,
            disabledforeground="#94a3b8",
            relief=tk.FLAT,
            bd=0,
            cursor="hand2",
            font=font,
            pady=pady,
            padx=padx,
            anchor=anchor,
        )

    # ==========================================================================
    # UI SHELL (SIDEBAR + WORKSPACE)
    # ==========================================================================

    def _build_ui(self) -> None:
        shell = tk.Frame(self.root, bg=BG_MAIN)
        shell.pack(fill=tk.BOTH, expand=True)

        # Left Dark Sidebar
        self.sidebar = tk.Frame(shell, bg=SIDEBAR_BG, width=260)
        self.sidebar.pack(side=tk.LEFT, fill=tk.Y)
        self.sidebar.pack_propagate(False)
        self._build_sidebar()

        # Right Main Content Area
        self.content_area = tk.Frame(shell, bg=BG_MAIN, padx=16, pady=14)
        self.content_area.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Top Dependency Alert Banner (hidden when all deps + chromium ready)
        self.dep_banner = tk.Frame(
            self.content_area, bg="#fef3c7", bd=1, relief=tk.SOLID, padx=12, pady=8
        )
        self.dep_label = tk.Label(
            self.dep_banner,
            text="",
            bg="#fef3c7",
            fg="#92400e",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        self.dep_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.install_deps_btn = self._make_flat_button(
            self.dep_banner,
            "Install Dependencies & Chromium",
            self.on_install_dependencies,
            bg="#d97706",
            active_bg="#b45309",
            pady=5,
        )
        self.install_deps_btn.pack(side=tk.RIGHT, padx=(10, 0))

        # KPI Cards Strip
        self._build_kpi_strip()

        # View Container
        self.view_host = tk.Frame(self.content_area, bg=BG_MAIN)
        self.view_host.pack(fill=tk.BOTH, expand=True)

        self.views["jobs"] = tk.Frame(self.view_host, bg=BG_MAIN)
        self.views["logs"] = tk.Frame(self.view_host, bg=BG_MAIN)
        self.views["settings"] = tk.Frame(self.view_host, bg=BG_MAIN)
        self.views["profile"] = tk.Frame(self.view_host, bg=BG_MAIN)

        self._build_jobs_view(self.views["jobs"])
        self._build_logs_view(self.views["logs"])
        self._build_settings_view(self.views["settings"])
        self._build_profile_view(self.views["profile"])

    def _build_sidebar(self) -> None:
        brand = tk.Frame(self.sidebar, bg=SIDEBAR_BG, padx=16, pady=16)
        brand.pack(fill=tk.X)
        tk.Label(
            brand,
            text="Job Assistant AI",
            bg=SIDEBAR_BG,
            fg="#ffffff",
            font=("Segoe UI", 15, "bold"),
            anchor="w",
        ).pack(fill=tk.X)
        tk.Label(
            brand,
            text="Gemini ATS Tailor • Playwright",
            bg=SIDEBAR_BG,
            fg="#94a3b8",
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(fill=tk.X, pady=(2, 0))

        tk.Frame(self.sidebar, bg=SIDEBAR_CARD, height=1).pack(fill=tk.X, padx=14, pady=(0, 10))

        nav_section = tk.Frame(self.sidebar, bg=SIDEBAR_BG, padx=12)
        nav_section.pack(fill=tk.X)
        tk.Label(
            nav_section,
            text="WORKSPACE",
            bg=SIDEBAR_BG,
            fg="#64748b",
            font=("Segoe UI", 8, "bold"),
            anchor="w",
        ).pack(fill=tk.X, padx=4, pady=(0, 4))

        nav_items = [
            ("jobs", "📊  Jobs & Applications"),
            ("logs", "⚡  Live Logs & Review"),
            ("settings", "⚙️  Search & AI Settings"),
            ("profile", "👤  Master Profile (CV)"),
        ]
        for key, label in nav_items:
            btn = self._make_flat_button(
                nav_section,
                label,
                lambda k=key: self._show_view(k),
                bg=SIDEBAR_BG,
                fg="#cbd5e1",
                active_bg=SIDEBAR_CARD,
                font=("Segoe UI", 10),
                pady=8,
                padx=10,
                anchor="w",
            )
            btn.pack(fill=tk.X, pady=2)
            self.nav_buttons[key] = btn

        tk.Frame(self.sidebar, bg=SIDEBAR_CARD, height=1).pack(fill=tk.X, padx=14, pady=12)

        pipe = tk.Frame(self.sidebar, bg=SIDEBAR_BG, padx=12)
        pipe.pack(fill=tk.X)
        tk.Label(
            pipe,
            text="PIPELINE ACTIONS",
            bg=SIDEBAR_BG,
            fg="#64748b",
            font=("Segoe UI", 8, "bold"),
            anchor="w",
        ).pack(fill=tk.X, padx=4, pady=(0, 6))

        self.btn_login = self._make_flat_button(
            pipe, "1. Browser Login (Save Session)", self.on_login, anchor="w", padx=12
        )
        self.btn_scrape = self._make_flat_button(
            pipe, "2. Scrape Fresh Jobs", self.on_scrape, anchor="w", padx=12
        )
        self.btn_tailor = self._make_flat_button(
            pipe, "3. Score & Tailor PDFs", self.on_tailor, anchor="w", padx=12
        )
        self.btn_apply = self._make_flat_button(
            pipe, "4. Auto-Apply (Playwright)", self.on_apply, anchor="w", padx=12
        )
        self.btn_all = self._make_flat_button(
            pipe,
            "▶  Run Full Pipeline",
            self.on_run_all,
            bg=ACCENT_BLUE,
            active_bg=ACCENT_BLUE_HOVER,
            pady=9,
        )
        self.btn_stop = self._make_flat_button(
            pipe,
            "■  Stop Current Task",
            self.on_stop,
            bg=SIDEBAR_CARD,
            active_bg=ACCENT_RED,
            pady=7,
        )
        self.btn_stop.configure(state=tk.DISABLED)

        for btn in (
            self.btn_login,
            self.btn_scrape,
            self.btn_tailor,
            self.btn_apply,
        ):
            btn.pack(fill=tk.X, pady=3)

        self.btn_all.pack(fill=tk.X, pady=(8, 4))
        self.btn_stop.pack(fill=tk.X, pady=(0, 8))

        limit_row = tk.Frame(pipe, bg=SIDEBAR_BG)
        limit_row.pack(fill=tk.X, pady=(4, 0))
        tk.Label(
            limit_row,
            text="Batch Limit (0 = all):",
            bg=SIDEBAR_BG,
            fg="#cbd5e1",
            font=("Segoe UI", 9),
        ).pack(side=tk.LEFT)
        self.limit_var = tk.IntVar(value=5)
        tk.Spinbox(
            limit_row,
            from_=0,
            to=100,
            textvariable=self.limit_var,
            width=5,
            bg=SIDEBAR_CARD,
            fg="#ffffff",
            insertbackground="#ffffff",
            relief=tk.FLAT,
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.RIGHT)

        footer = tk.Frame(self.sidebar, bg=SIDEBAR_CARD, padx=12, pady=10)
        footer.pack(side=tk.BOTTOM, fill=tk.X)
        tk.Label(
            footer,
            text="ENGINE STATUS",
            bg=SIDEBAR_CARD,
            fg="#94a3b8",
            font=("Segoe UI", 7, "bold"),
            anchor="w",
        ).pack(fill=tk.X)
        self.worker_status_var = tk.StringVar(value="Idle — Ready")
        tk.Label(
            footer,
            textvariable=self.worker_status_var,
            bg=SIDEBAR_CARD,
            fg="#38bdf8",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            wraplength=225,
            justify=tk.LEFT,
        ).pack(fill=tk.X, pady=(2, 6))
        self.progress_bar = ttk.Progressbar(footer, mode="indeterminate")
        self.progress_bar.pack(fill=tk.X)

    def _show_view(self, key: str) -> None:
        self.active_view = key
        for v_key, frame in self.views.items():
            if v_key == key:
                frame.pack(fill=tk.BOTH, expand=True)
            else:
                frame.pack_forget()
        for b_key, btn in self.nav_buttons.items():
            if b_key == key:
                btn.configure(bg=ACCENT_BLUE, fg="#ffffff", font=("Segoe UI", 10, "bold"))
            else:
                btn.configure(bg=SIDEBAR_BG, fg="#cbd5e1", font=("Segoe UI", 10))

    def _build_kpi_strip(self) -> None:
        strip = tk.Frame(self.content_area, bg=BG_MAIN)
        strip.pack(fill=tk.X, pady=(0, 12))
        self.count_vars: dict[str, tk.StringVar] = {}

        cards = [
            ("scraped", "SCRAPED", "#0284c7"),
            ("tailored", "TAILORED", "#4f46e5"),
            ("ready_for_review", "NEEDS REVIEW", "#d97706"),
            ("applied", "APPLIED", "#059669"),
            ("skipped", "SKIPPED", "#64748b"),
            ("failed", "FAILED", "#dc2626"),
            ("quota", "TODAY QUOTA", "#7c3aed"),
        ]
        for idx, (key, title, accent) in enumerate(cards):
            outer = tk.Frame(
                strip,
                bg=CARD_BG,
                highlightbackground=BORDER_COLOR,
                highlightthickness=1,
            )
            outer.pack(
                side=tk.LEFT,
                fill=tk.X,
                expand=True,
                padx=(0 if idx == 0 else 5, 0),
            )
            tk.Frame(outer, bg=accent, height=3).pack(fill=tk.X)
            body = tk.Frame(outer, bg=CARD_BG, padx=10, pady=7)
            body.pack(fill=tk.X)
            tk.Label(
                body, text=title, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 7, "bold")
            ).pack(anchor="w")
            var = tk.StringVar(value="0")
            self.count_vars[key] = var
            tk.Label(
                body, textvariable=var, bg=CARD_BG, fg=TEXT_DARK, font=("Segoe UI", 15, "bold")
            ).pack(anchor="w")

    # ==========================================================================
    # VIEW 1: JOBS & APPLICATIONS
    # ==========================================================================

    def _build_jobs_view(self, parent: tk.Frame) -> None:
        # Instant Search & AI CV Builder Hero Bar
        hero = tk.Frame(
            parent, bg=CARD_BG, highlightbackground=ACCENT_BLUE, highlightthickness=1, padx=12, pady=10
        )
        hero.pack(fill=tk.X, pady=(0, 8))

        tk.Label(
            hero,
            text="Instant Job Search & Tailored CV Builder",
            bg=CARD_BG,
            fg=ACCENT_BLUE,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, columnspan=8, sticky=tk.W, pady=(0, 6))

        tk.Label(hero, text="Job Title:", bg=CARD_BG, fg=TEXT_DARK, font=("Segoe UI", 9, "bold")).grid(
            row=1, column=0, sticky=tk.W, padx=(0, 6)
        )
        self.quick_title_var = tk.StringVar(
            value=config.JOB_TITLES[0] if config.JOB_TITLES else "Python Developer"
        )
        title_entry = ttk.Entry(hero, textvariable=self.quick_title_var, width=26)
        title_entry.grid(row=1, column=1, sticky=tk.W, padx=(0, 12))
        title_entry.bind("<Return>", lambda _e: self.on_quick_search_and_tailor())

        tk.Label(hero, text="Location:", bg=CARD_BG, fg=TEXT_DARK, font=("Segoe UI", 9, "bold")).grid(
            row=1, column=2, sticky=tk.W, padx=(0, 6)
        )
        self.quick_loc_var = tk.StringVar(
            value=config.LOCATIONS[-1] if config.LOCATIONS else "Remote"
        )
        ttk.Entry(hero, textvariable=self.quick_loc_var, width=20).grid(
            row=1, column=3, sticky=tk.W, padx=(0, 10)
        )

        self.quick_remote_var = tk.BooleanVar(value=config.IS_REMOTE)
        ttk.Checkbutton(hero, text="Remote", variable=self.quick_remote_var).grid(
            row=1, column=4, sticky=tk.W, padx=(0, 8)
        )

        tk.Label(hero, text="Posted:", bg=CARD_BG, fg=TEXT_MUTED).grid(
            row=1, column=5, sticky=tk.W, padx=(0, 4)
        )
        self.quick_hours_var = tk.StringVar(value="168h (7d)")
        ttk.Combobox(
            hero,
            textvariable=self.quick_hours_var,
            values=("24h (1d)", "72h (3d)", "168h (7d)", "720h (30d)"),
            state="readonly",
            width=10,
        ).grid(row=1, column=6, sticky=tk.W, padx=(0, 8))

        tk.Label(hero, text="Max:", bg=CARD_BG, fg=TEXT_MUTED).grid(
            row=1, column=7, sticky=tk.W, padx=(0, 4)
        )
        self.quick_count_var = tk.IntVar(value=5)
        ttk.Spinbox(hero, from_=1, to=30, textvariable=self.quick_count_var, width=4).grid(
            row=1, column=8, sticky=tk.W, padx=(0, 10)
        )

        self.btn_quick_go = self._make_flat_button(
            hero,
            "🔍 Search & Build CVs",
            self.on_quick_search_and_tailor,
            bg=ACCENT_BLUE,
            active_bg=ACCENT_BLUE_HOVER,
            pady=5,
            padx=12,
        )
        self.btn_quick_go.grid(row=1, column=9, sticky=tk.W, padx=(0, 6))

        self.btn_quick_search = self._make_flat_button(
            hero,
            "Search Only",
            self.on_quick_search_only,
            bg=SIDEBAR_CARD,
            active_bg=SIDEBAR_HOVER,
            pady=5,
            padx=10,
        )
        self.btn_quick_search.grid(row=1, column=10, sticky=tk.W, padx=(0, 6))

        self.btn_add_custom = self._make_flat_button(
            hero,
            "+ Paste Any Job / URL",
            self.on_open_custom_job_dialog,
            bg="#7c3aed",
            active_bg="#6d28d9",
            pady=5,
            padx=10,
        )
        self.btn_add_custom.grid(row=1, column=11, sticky=tk.W)

        # Filter & Actions Toolbar
        toolbar = tk.Frame(
            parent, bg=CARD_BG, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=10, pady=7
        )
        toolbar.pack(fill=tk.X, pady=(0, 8))

        tk.Label(toolbar, text="Status:", bg=CARD_BG, fg=TEXT_DARK, font=("Segoe UI", 9, "bold")).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self.status_filter_var = tk.StringVar(value="all")
        status_combo = ttk.Combobox(
            toolbar,
            textvariable=self.status_filter_var,
            values=("all", *VALID_STATUSES),
            state="readonly",
            width=16,
        )
        status_combo.pack(side=tk.LEFT, padx=(0, 12))
        status_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh_jobs_table())

        tk.Label(toolbar, text="Filter:", bg=CARD_BG, fg=TEXT_DARK, font=("Segoe UI", 9, "bold")).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self.search_var = tk.StringVar()
        search_entry = ttk.Entry(toolbar, textvariable=self.search_var, width=26)
        search_entry.pack(side=tk.LEFT, padx=(0, 8))
        search_entry.bind("<Return>", lambda _e: self.refresh_jobs_table())

        ttk.Button(toolbar, text="Refresh", command=self.refresh_jobs_table).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(
            toolbar, text="Re-queue Failed", command=self.on_requeue_failed
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(toolbar, text="Open CSV Log", command=self.on_open_csv).pack(side=tk.RIGHT)

        paned = ttk.PanedWindow(parent, orient=tk.VERTICAL)
        paned.pack(fill=tk.BOTH, expand=True)

        table_card = tk.Frame(
            paned, bg=CARD_BG, highlightbackground=BORDER_COLOR, highlightthickness=1
        )
        columns = ("score", "company", "title", "location", "site", "status", "timestamp")
        self.jobs_tree = ttk.Treeview(
            table_card, columns=columns, show="headings", selectmode="browse"
        )
        col_cfg = [
            ("score", "Score", 60, tk.CENTER),
            ("company", "Company", 185, tk.W),
            ("title", "Role Title", 290, tk.W),
            ("location", "Location", 150, tk.W),
            ("site", "Board", 85, tk.CENTER),
            ("status", "Status", 125, tk.CENTER),
            ("timestamp", "Updated (UTC)", 155, tk.CENTER),
        ]
        for col_id, heading, width, anchor in col_cfg:
            self.jobs_tree.heading(col_id, text=heading)
            self.jobs_tree.column(col_id, width=width, anchor=anchor)

        self.jobs_tree.tag_configure("applied", foreground="#047857", background="#ecfdf5")
        self.jobs_tree.tag_configure("tailored", foreground="#3730a3", background="#eef2ff")
        self.jobs_tree.tag_configure("ready_for_review", foreground="#b45309", background="#fffbeb")
        self.jobs_tree.tag_configure("failed", foreground="#b91c1c", background="#fef2f2")
        self.jobs_tree.tag_configure("skipped", foreground="#64748b")

        y_scroll = ttk.Scrollbar(table_card, orient=tk.VERTICAL, command=self.jobs_tree.yview)
        self.jobs_tree.configure(yscrollcommand=y_scroll.set)
        self.jobs_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        y_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.jobs_tree.bind("<<TreeviewSelect>>", self.on_job_selected)
        paned.add(table_card, weight=3)

        # Rich Multi-Tab Job & Document Inspector
        detail_card = tk.Frame(
            paned, bg=CARD_BG, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=12, pady=10
        )
        btn_row = tk.Frame(detail_card, bg=CARD_BG)
        btn_row.pack(fill=tk.X, pady=(0, 8))

        self._make_flat_button(
            btn_row,
            "📄 Open PDF Resume",
            self.on_open_pdf,
            bg="#4f46e5",
            active_bg="#4338ca",
            pady=5,
        ).pack(side=tk.LEFT, padx=(0, 6))
        self._make_flat_button(
            btn_row,
            "✉️ Open Cover Letter",
            self.on_open_cover_letter,
            bg="#0f766e",
            active_bg="#115e59",
            pady=5,
        ).pack(side=tk.LEFT, padx=(0, 6))
        self._make_flat_button(
            btn_row,
            "🌐 Open Job Page",
            self.on_open_job_url,
            bg=ACCENT_BLUE,
            active_bg=ACCENT_BLUE_HOVER,
            pady=5,
        ).pack(side=tk.LEFT, padx=(0, 6))
        self.btn_tailor_one = self._make_flat_button(
            btn_row,
            "✨ Tailor This Job",
            self.on_tailor_selected_job,
            bg="#7c3aed",
            active_bg="#6d28d9",
            pady=5,
        )
        self.btn_tailor_one.pack(side=tk.LEFT, padx=(0, 6))
        self.btn_apply_one = self._make_flat_button(
            btn_row,
            "⚡ Auto-Fill This Job",
            self.on_apply_selected_job,
            bg=ACCENT_GREEN,
            active_bg="#047857",
            pady=5,
        )
        self.btn_apply_one.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(
            btn_row, text="Mark Applied", command=lambda: self.on_set_selected_status("applied")
        ).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(
            btn_row, text="Mark Skipped", command=lambda: self.on_set_selected_status("skipped")
        ).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(
            btn_row, text="Re-queue", command=lambda: self.on_set_selected_status("scraped")
        ).pack(side=tk.RIGHT)

        self.inspector_tabs = ttk.Notebook(detail_card)
        self.inspector_tabs.pack(fill=tk.BOTH, expand=True)

        tab_cv = ttk.Frame(self.inspector_tabs)
        tab_cl = ttk.Frame(self.inspector_tabs)
        tab_match = ttk.Frame(self.inspector_tabs)
        tab_jd = ttk.Frame(self.inspector_tabs)

        self.inspector_tabs.add(tab_cv, text="Tailored CV Preview")
        self.inspector_tabs.add(tab_cl, text="Cover Letter")
        self.inspector_tabs.add(tab_match, text="Match Analysis")
        self.inspector_tabs.add(tab_jd, text="Job Description")

        self.cv_preview_text = scrolledtext.ScrolledText(
            tab_cv, height=9, wrap=tk.WORD, font=("Segoe UI", 9), bg="#f8fafc", relief=tk.FLAT, state=tk.DISABLED
        )
        self.cv_preview_text.pack(fill=tk.BOTH, expand=True)

        cl_bar = tk.Frame(tab_cl, bg=CARD_BG, pady=3)
        cl_bar.pack(fill=tk.X)
        ttk.Button(cl_bar, text="Copy Cover Letter", command=self.on_copy_cover_letter).pack(side=tk.RIGHT)
        self.cl_preview_text = scrolledtext.ScrolledText(
            tab_cl, height=8, wrap=tk.WORD, font=("Segoe UI", 9), bg="#f8fafc", relief=tk.FLAT, state=tk.DISABLED
        )
        self.cl_preview_text.pack(fill=tk.BOTH, expand=True)

        self.match_preview_text = scrolledtext.ScrolledText(
            tab_match, height=9, wrap=tk.WORD, font=("Segoe UI", 9), bg="#f8fafc", relief=tk.FLAT, state=tk.DISABLED
        )
        self.match_preview_text.pack(fill=tk.BOTH, expand=True)

        self.jd_preview_text = scrolledtext.ScrolledText(
            tab_jd, height=9, wrap=tk.WORD, font=("Segoe UI", 9), bg="#f8fafc", relief=tk.FLAT, state=tk.DISABLED
        )
        self.jd_preview_text.pack(fill=tk.BOTH, expand=True)

        paned.add(detail_card, weight=2)

    # ==========================================================================
    # VIEW 2: LIVE LOGS & HUMAN REVIEW
    # ==========================================================================

    def _build_logs_view(self, parent: tk.Frame) -> None:
        self.prompt_frame = tk.Frame(
            parent, bg="#dbeafe", highlightbackground="#3b82f6", highlightthickness=2, padx=14, pady=12
        )
        self.prompt_title_var = tk.StringVar(value="")
        tk.Label(
            self.prompt_frame,
            textvariable=self.prompt_title_var,
            bg="#dbeafe",
            fg="#1e3a8a",
            font=("Segoe UI", 10, "bold"),
            justify=tk.LEFT,
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 8))
        self.prompt_buttons_frame = tk.Frame(self.prompt_frame, bg="#dbeafe")
        self.prompt_buttons_frame.pack(fill=tk.X)

        self.log_card = tk.Frame(
            parent, bg=CARD_BG, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=12, pady=10
        )
        self.log_card.pack(fill=tk.BOTH, expand=True)

        header = tk.Frame(self.log_card, bg=CARD_BG)
        header.pack(fill=tk.X, pady=(0, 8))
        tk.Label(
            header,
            text="Live Activity Stream",
            bg=CARD_BG,
            fg=TEXT_DARK,
            font=("Segoe UI", 11, "bold"),
        ).pack(side=tk.LEFT)
        ttk.Button(header, text="Clear Logs", command=self.on_clear_logs).pack(side=tk.RIGHT)

        self.log_text = scrolledtext.ScrolledText(
            self.log_card,
            wrap=tk.WORD,
            font=("Consolas", 9),
            bg="#0b1120",
            fg="#e2e8f0",
            insertbackground="#ffffff",
            relief=tk.FLAT,
            state=tk.DISABLED,
        )
        self.log_text.tag_configure("ERROR", foreground="#f87171")
        self.log_text.tag_configure("WARNING", foreground="#fbbf24")
        self.log_text.tag_configure("SUCCESS", foreground="#34d399")
        self.log_text.tag_configure("INFO", foreground="#cbd5e1")
        self.log_text.pack(fill=tk.BOTH, expand=True)

    # ==========================================================================
    # VIEW 3: SEARCH & AI SETTINGS
    # ==========================================================================

    def _build_settings_view(self, parent: tk.Frame) -> None:
        canvas = tk.Canvas(parent, bg=BG_MAIN, highlightthickness=0)
        scrollbar = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=canvas.yview)
        form = tk.Frame(canvas, bg=BG_MAIN)
        form.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=form, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        ai_card = tk.Frame(
            form, bg=CARD_BG, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=16, pady=14
        )
        ai_card.pack(fill=tk.X, pady=(0, 12))
        tk.Label(
            ai_card,
            text="Gemini AI & Automation Guardrails",
            bg=CARD_BG,
            fg=TEXT_DARK,
            font=("Segoe UI", 11, "bold"),
        ).grid(row=0, column=0, columnspan=4, sticky=tk.W, pady=(0, 10))

        tk.Label(ai_card, text="GEMINI_API_KEY:", bg=CARD_BG, fg=TEXT_DARK).grid(
            row=1, column=0, sticky=tk.W, pady=5
        )
        self.api_key_var = tk.StringVar(value=config.GEMINI_API_KEY)
        self.api_key_entry = ttk.Entry(ai_card, textvariable=self.api_key_var, width=50, show="*")
        self.api_key_entry.grid(row=1, column=1, sticky=tk.W, padx=8, pady=5)
        self.show_key_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            ai_card,
            text="Show",
            variable=self.show_key_var,
            command=lambda: self.api_key_entry.configure(
                show="" if self.show_key_var.get() else "*"
            ),
        ).grid(row=1, column=2, sticky=tk.W)
        self._make_flat_button(
            ai_card,
            "Test Key & Load Models",
            self.on_test_api_key,
            bg="#0284c7",
            active_bg="#0369a1",
            pady=4,
            padx=10,
        ).grid(row=1, column=3, sticky=tk.W, padx=(10, 0))

        tk.Label(ai_card, text="Gemini Model:", bg=CARD_BG, fg=TEXT_DARK).grid(
            row=2, column=0, sticky=tk.W, pady=5
        )
        self.model_var = tk.StringVar(value=config.GEMINI_MODEL or DEFAULT_MODELS[0])
        self.model_combo = ttk.Combobox(
            ai_card, textvariable=self.model_var, values=DEFAULT_MODELS, width=38
        )
        self.model_combo.grid(row=2, column=1, sticky=tk.W, padx=8, pady=5)
        tk.Label(
            ai_card,
            text="Recommended: gemini-3.5-flash-lite",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
        ).grid(row=2, column=2, columnspan=2, sticky=tk.W)

        tk.Label(ai_card, text="Min Match Score (1-10):", bg=CARD_BG, fg=TEXT_DARK).grid(
            row=3, column=0, sticky=tk.W, pady=5
        )
        self.min_score_var = tk.IntVar(value=config.MIN_MATCH_SCORE)
        ttk.Spinbox(ai_card, from_=1, to=10, textvariable=self.min_score_var, width=8).grid(
            row=3, column=1, sticky=tk.W, padx=8, pady=5
        )

        self.auto_submit_var = tk.BooleanVar(value=config.AUTO_SUBMIT)
        ttk.Checkbutton(
            ai_card,
            text="AUTO_SUBMIT (Leave unchecked for safe Human-in-the-Loop review)",
            variable=self.auto_submit_var,
        ).grid(row=4, column=0, columnspan=4, sticky=tk.W, pady=(6, 0))

        scrape_card = tk.Frame(
            form, bg=CARD_BG, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=16, pady=14
        )
        scrape_card.pack(fill=tk.X, pady=(0, 12))
        tk.Label(
            scrape_card,
            text="Job Discovery & Blacklist Filters",
            bg=CARD_BG,
            fg=TEXT_DARK,
            font=("Segoe UI", 11, "bold"),
        ).grid(row=0, column=0, columnspan=3, sticky=tk.W, pady=(0, 10))

        tk.Label(scrape_card, text="Job Boards:", bg=CARD_BG, fg=TEXT_DARK).grid(
            row=1, column=0, sticky=tk.W, pady=5
        )
        sites_row = tk.Frame(scrape_card, bg=CARD_BG)
        sites_row.grid(row=1, column=1, sticky=tk.W, padx=8, pady=5)
        self.site_vars: dict[str, tk.BooleanVar] = {}
        for site in ("linkedin", "indeed", "glassdoor", "google", "bayt", "remotive", "zip_recruiter"):
            var = tk.BooleanVar(value=site in config.JOB_SITES)
            self.site_vars[site] = var
            ttk.Checkbutton(sites_row, text=site.title(), variable=var).pack(
                side=tk.LEFT, padx=(0, 10)
            )

        tk.Label(scrape_card, text="Job Titles (one per line):", bg=CARD_BG, fg=TEXT_DARK).grid(
            row=2, column=0, sticky=tk.NW, pady=5
        )
        self.titles_text = tk.Text(
            scrape_card, width=58, height=4, font=("Segoe UI", 9), relief=tk.SOLID, bd=1
        )
        self.titles_text.grid(row=2, column=1, sticky=tk.W, padx=8, pady=5)
        self.titles_text.insert("1.0", "\n".join(config.JOB_TITLES))

        tk.Label(scrape_card, text="Locations (one per line):", bg=CARD_BG, fg=TEXT_DARK).grid(
            row=3, column=0, sticky=tk.NW, pady=5
        )
        self.locations_text = tk.Text(
            scrape_card, width=58, height=3, font=("Segoe UI", 9), relief=tk.SOLID, bd=1
        )
        self.locations_text.grid(row=3, column=1, sticky=tk.W, padx=8, pady=5)
        self.locations_text.insert("1.0", "\n".join(config.LOCATIONS))

        opts_row = tk.Frame(scrape_card, bg=CARD_BG)
        opts_row.grid(row=4, column=1, sticky=tk.W, padx=8, pady=6)
        self.is_remote_var = tk.BooleanVar(value=config.IS_REMOTE)
        ttk.Checkbutton(opts_row, text="Remote Only", variable=self.is_remote_var).pack(
            side=tk.LEFT, padx=(0, 16)
        )
        tk.Label(opts_row, text="Results/Query:", bg=CARD_BG).pack(side=tk.LEFT, padx=(0, 4))
        self.results_wanted_var = tk.IntVar(value=config.RESULTS_WANTED)
        ttk.Spinbox(opts_row, from_=5, to=100, textvariable=self.results_wanted_var, width=6).pack(
            side=tk.LEFT, padx=(0, 16)
        )
        tk.Label(opts_row, text="Posted Last (Hrs):", bg=CARD_BG).pack(side=tk.LEFT, padx=(0, 4))
        self.hours_old_var = tk.IntVar(value=config.HOURS_OLD)
        ttk.Spinbox(opts_row, from_=1, to=720, textvariable=self.hours_old_var, width=6).pack(
            side=tk.LEFT, padx=(0, 16)
        )
        tk.Label(opts_row, text="Max Apps/Day:", bg=CARD_BG).pack(side=tk.LEFT, padx=(0, 4))
        self.max_apps_var = tk.IntVar(value=config.MAX_APPLICATIONS_PER_DAY)
        ttk.Spinbox(opts_row, from_=1, to=50, textvariable=self.max_apps_var, width=6).pack(
            side=tk.LEFT, padx=(0, 16)
        )
        tk.Label(opts_row, text="Country:", bg=CARD_BG).pack(side=tk.LEFT, padx=(0, 4))
        self.country_indeed_var = tk.StringVar(value=config.COUNTRY_INDEED)
        ttk.Combobox(
            opts_row,
            textvariable=self.country_indeed_var,
            values=("Pakistan", "USA", "UK", "UAE", "Canada", "India", "Germany", "Australia"),
            width=10,
        ).pack(side=tk.LEFT)

        tk.Label(scrape_card, text="Blacklisted Companies:", bg=CARD_BG, fg=TEXT_DARK).grid(
            row=5, column=0, sticky=tk.NW, pady=5
        )
        self.blocked_companies_text = tk.Text(
            scrape_card, width=58, height=3, font=("Segoe UI", 9), relief=tk.SOLID, bd=1
        )
        self.blocked_companies_text.grid(row=5, column=1, sticky=tk.W, padx=8, pady=5)
        self.blocked_companies_text.insert("1.0", "\n".join(config.BLACKLISTED_COMPANIES))

        tk.Label(scrape_card, text="Blacklisted Keywords:", bg=CARD_BG, fg=TEXT_DARK).grid(
            row=6, column=0, sticky=tk.NW, pady=5
        )
        self.blocked_keywords_text = tk.Text(
            scrape_card, width=58, height=3, font=("Segoe UI", 9), relief=tk.SOLID, bd=1
        )
        self.blocked_keywords_text.grid(row=6, column=1, sticky=tk.W, padx=8, pady=5)
        self.blocked_keywords_text.insert("1.0", "\n".join(config.BLACKLISTED_KEYWORDS))

        self._make_flat_button(
            form,
            "Save All Settings",
            self.on_save_settings,
            bg=ACCENT_GREEN,
            active_bg="#047857",
            pady=9,
            padx=20,
        ).pack(anchor=tk.W, pady=(0, 12))

    # ==========================================================================
    # VIEW 4: MASTER PROFILE (CV)
    # ==========================================================================

    def _build_profile_view(self, parent: tk.Frame) -> None:
        quick_card = tk.Frame(
            parent, bg=CARD_BG, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=14, pady=10
        )
        quick_card.pack(fill=tk.X, pady=(0, 8))
        tk.Label(
            quick_card,
            text="Quick Contact Info (syncs with master_profile.json)",
            bg=CARD_BG,
            fg=TEXT_DARK,
            font=("Segoe UI", 10, "bold"),
        ).grid(row=0, column=0, columnspan=6, sticky=tk.W, pady=(0, 6))

        self.pi_vars: dict[str, tk.StringVar] = {}
        fields = [
            ("full_name", "Full Name"),
            ("email", "Email"),
            ("phone", "Phone"),
            ("location", "Location"),
            ("linkedin", "LinkedIn URL"),
            ("github", "GitHub URL"),
        ]
        for idx, (key, label) in enumerate(fields):
            r = 1 + (idx // 3)
            c = (idx % 3) * 2
            tk.Label(quick_card, text=f"{label}:", bg=CARD_BG, fg=TEXT_MUTED).grid(
                row=r, column=c, sticky=tk.W, padx=(0, 4), pady=3
            )
            var = tk.StringVar()
            self.pi_vars[key] = var
            ttk.Entry(quick_card, textvariable=var, width=28).grid(
                row=r, column=c + 1, sticky=tk.W, padx=(0, 14), pady=3
            )

        self._make_flat_button(
            quick_card,
            "Apply Quick Info to JSON",
            self.on_apply_quick_info,
            bg="#0284c7",
            active_bg="#0369a1",
            pady=4,
            padx=12,
        ).grid(row=3, column=0, columnspan=2, sticky=tk.W, pady=(6, 0))

        json_card = tk.Frame(
            parent, bg=CARD_BG, highlightbackground=BORDER_COLOR, highlightthickness=1, padx=14, pady=10
        )
        json_card.pack(fill=tk.BOTH, expand=True)

        top_bar = tk.Frame(json_card, bg=CARD_BG)
        top_bar.pack(fill=tk.X, pady=(0, 6))
        tk.Label(
            top_bar,
            text="Full Candidate Profile JSON (Work Experience, Skills, Projects, Education)",
            bg=CARD_BG,
            fg=TEXT_DARK,
            font=("Segoe UI", 10, "bold"),
        ).pack(side=tk.LEFT)

        self._make_flat_button(
            top_bar,
            "Validate & Save Profile",
            self.on_save_profile,
            bg=ACCENT_GREEN,
            active_bg="#047857",
            pady=5,
            padx=14,
        ).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(top_bar, text="Reload from Disk", command=self.load_profile_editor).pack(
            side=tk.RIGHT
        )

        self.profile_text = scrolledtext.ScrolledText(
            json_card, wrap=tk.NONE, font=("Consolas", 10), bg="#f8fafc", relief=tk.SOLID, bd=1
        )
        self.profile_text.pack(fill=tk.BOTH, expand=True)
        self.load_profile_editor()

    # ==========================================================================
    # DEPENDENCIES & API TESTER
    # ==========================================================================

    def _missing_packages(self) -> list[str]:
        missing: list[str] = []
        for import_name, pip_name in REQUIRED_PACKAGES:
            try:
                importlib.import_module(import_name)
            except Exception:
                missing.append(pip_name)
        return missing

    def _has_chromium(self) -> bool:
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                return Path(p.chromium.executable_path).exists()
        except Exception:
            return False

    def _check_dependencies(self) -> None:
        missing = self._missing_packages()
        needs_chromium = not missing and not self._has_chromium()
        if missing or needs_chromium:
            details = (
                f"Missing Python packages: {', '.join(missing)}"
                if missing
                else "Playwright Chromium browser is not installed yet"
            )
            self.dep_label.configure(
                text=f"{details}. Click the button on the right to install automatically."
            )
            self.dep_banner.pack(fill=tk.X, pady=(0, 10), before=self.view_host)
        else:
            self.dep_banner.pack_forget()

    def on_install_dependencies(self) -> None:
        if self._is_busy():
            messagebox.showinfo("Busy", "Another task is currently running.")
            return

        self._show_view("logs")

        def worker() -> None:
            self.ui_queue.put(("status", "Installing packages & Chromium..."))
            req_path = config.BASE_DIR / "requirements.txt"
            cmds = [
                [sys.executable, "-m", "pip", "install", "-r", str(req_path)],
                [sys.executable, "-m", "playwright", "install", "chromium"],
            ]
            for cmd in cmds:
                self.ui_queue.put(("log", ("INFO", f"Running: {' '.join(cmd)}")))
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(config.BASE_DIR),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                assert proc.stdout is not None
                for line in proc.stdout:
                    self.ui_queue.put(("log", ("INFO", line.rstrip())))
                rc = proc.wait()
                if rc != 0:
                    self.ui_queue.put(
                        ("error", f"Command failed (exit code {rc}): {' '.join(cmd)}")
                    )
                    return
            self.ui_queue.put(("deps_done", None))

        self._start_worker(worker)

    def on_test_api_key(self) -> None:
        key = self.api_key_var.get().strip()
        if not key:
            messagebox.showwarning("API Key Missing", "Please paste your GEMINI_API_KEY first.")
            return
        try:
            from google import genai

            client = genai.Client(api_key=key)
            models = []
            for m in client.models.list():
                name = getattr(m, "name", "") or ""
                if name.startswith("models/"):
                    name = name.split("/", 1)[1]
                if "flash" in name.lower() or "gemini" in name.lower():
                    models.append(name)
            if models:
                unique_models = list(dict.fromkeys(models))
                self.model_combo.configure(values=unique_models)
                if self.model_var.get() not in unique_models:
                    preferred = next(
                        (m for m in unique_models if "3.5-flash" in m or "flash-lite" in m),
                        unique_models[0],
                    )
                    self.model_var.set(preferred)
                messagebox.showinfo(
                    "API Key Valid",
                    f"Connected! Found {len(unique_models)} Gemini models.\nSelected: {self.model_var.get()}",
                )
            else:
                messagebox.showinfo("API Key Valid", "API key connected successfully.")
        except Exception as exc:
            messagebox.showerror("API Test Failed", f"Could not connect to Gemini API:\n{exc}")

    # ==========================================================================
    # WORKER THREADS & QUEUE POLLING
    # ==========================================================================

    def _is_busy(self) -> bool:
        return self.worker_thread is not None and self.worker_thread.is_alive()

    def _set_busy_ui(self, busy: bool, status_text: str = "Idle — Ready") -> None:
        state = tk.DISABLED if busy else tk.NORMAL
        for btn in (
            self.btn_login,
            self.btn_scrape,
            self.btn_tailor,
            self.btn_apply,
            self.btn_all,
            self.btn_quick_go,
            self.btn_quick_search,
            self.btn_tailor_one,
            self.btn_apply_one,
            self.install_deps_btn,
        ):
            btn.configure(state=state)
        self.btn_stop.configure(state=tk.NORMAL if busy else tk.DISABLED)
        self.worker_status_var.set(status_text)
        if busy:
            self.progress_bar.start(12)
        else:
            self.progress_bar.stop()

    def _start_worker(self, target: Any) -> None:
        self.stop_event.clear()
        self._set_busy_ui(True, "Running...")

        def wrapper() -> None:
            try:
                target()
            except Exception as exc:
                logging.exception("Task error: %s", exc)
                self.ui_queue.put(("error", str(exc)))
            finally:
                self.ui_queue.put(("done", None))

        self.worker_thread = threading.Thread(target=wrapper, daemon=True)
        self.worker_thread.start()

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    if isinstance(payload, tuple):
                        level, msg = payload
                    else:
                        level, msg = "INFO", str(payload)
                    self._append_log(level, msg)
                elif kind == "status":
                    self.worker_status_var.set(str(payload))
                elif kind == "refresh":
                    self.refresh_jobs_table()
                    self.refresh_status_counts()
                elif kind == "select_job":
                    self._show_view("jobs")
                    self.refresh_jobs_table()
                    self.refresh_status_counts()
                    if payload and self.jobs_tree.exists(payload):
                        self.jobs_tree.selection_set(payload)
                        self.jobs_tree.focus(payload)
                        self.jobs_tree.see(payload)
                        self.on_job_selected(None)
                elif kind == "show_login_prompt":
                    self._show_login_prompt()
                elif kind == "show_review_prompt":
                    self._show_review_prompt(payload)
                elif kind == "hide_prompt":
                    self._hide_prompt()
                elif kind == "deps_done":
                    self._check_dependencies()
                    messagebox.showinfo(
                        "Setup Complete",
                        "Dependencies and Playwright Chromium installed successfully!",
                    )
                elif kind == "error":
                    messagebox.showerror("Error", str(payload))
                elif kind == "done":
                    self._hide_prompt()
                    self._set_busy_ui(False, "Idle — Ready")
                    self.refresh_jobs_table()
                    self.refresh_status_counts()
        except queue.Empty:
            pass
        self.root.after(150, self._poll_queue)

    def _append_log(self, level: str, text: str) -> None:
        tag = level if level in ("ERROR", "WARNING") else "INFO"
        if any(ok in text for ok in ("complete:", "Generated PDF", "saved to", "High match")):
            tag = "SUCCESS"
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, text + "\n", tag)
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    # ==========================================================================
    # INTERACTIVE LOGIN & HUMAN-IN-THE-LOOP REVIEW BANNERS
    # ==========================================================================

    def _clear_prompt_buttons(self) -> None:
        for child in self.prompt_buttons_frame.winfo_children():
            child.destroy()

    def _show_login_prompt(self) -> None:
        self._show_view("logs")
        self._clear_prompt_buttons()
        self.prompt_title_var.set(
            "Browser opened with persistent profile './browser_profile'.\n"
            "Log into LinkedIn / Indeed / Glassdoor in Chrome, then click below (or simply close Chrome):"
        )
        self._make_flat_button(
            self.prompt_buttons_frame,
            "Done Logging In (Save & Close Browser)",
            self._complete_login_prompt,
            bg=ACCENT_BLUE,
            active_bg=ACCENT_BLUE_HOVER,
            pady=6,
        ).pack(side=tk.LEFT)
        self.prompt_frame.pack(fill=tk.X, pady=(0, 10), before=self.log_card)

    def _complete_login_prompt(self) -> None:
        self._hide_prompt()
        self._login_event.set()

    def _show_review_prompt(self, job: dict[str, Any]) -> None:
        self._show_view("logs")
        self._clear_prompt_buttons()
        self.prompt_title_var.set(
            f"Human-in-the-Loop Review: '{job['title']}' at '{job['company']}'\n"
            "Inspect the pre-filled form in Chrome, click Submit manually if accurate, then choose:"
        )
        actions = [
            ("I Submitted (Mark Applied)", "", ACCENT_GREEN, "#047857"),
            ("Keep Ready for Review", "s", "#0284c7", "#0369a1"),
            ("Mark Failed", "f", "#d97706", "#b45309"),
            ("Stop Batch", "stop", ACCENT_RED, "#b91c1c"),
        ]
        for label, choice, bg, abg in actions:
            self._make_flat_button(
                self.prompt_buttons_frame,
                label,
                lambda c=choice: self._complete_review_prompt(c),
                bg=bg,
                active_bg=abg,
                pady=6,
            ).pack(side=tk.LEFT, padx=(0, 8))
        self.prompt_frame.pack(fill=tk.X, pady=(0, 10), before=self.log_card)

    def _complete_review_prompt(self, choice: str) -> None:
        self._review_choice = choice
        self._hide_prompt()
        self._review_event.set()

    def _hide_prompt(self) -> None:
        self.prompt_frame.pack_forget()

    # ==========================================================================
    # PIPELINE ACTIONS
    # ==========================================================================

    def _ensure_ready(self, require_api_key: bool = False) -> bool:
        if self._is_busy():
            messagebox.showinfo("Busy", "A task is already running. Wait or click Stop.")
            return False
        if self._missing_packages():
            messagebox.showwarning(
                "Dependencies Missing",
                "Please click 'Install Dependencies & Chromium' at the top first.",
            )
            return False
        config.reload_settings()
        if require_api_key and not config.GEMINI_API_KEY:
            messagebox.showwarning(
                "API Key Missing",
                "Please enter your GEMINI_API_KEY in 'Search & AI Settings' and click Save.",
            )
            self._show_view("settings")
            return False
        return True

    def _effective_limit(self) -> int | None:
        val = int(self.limit_var.get())
        return val if val > 0 else None

    def _quick_hours(self) -> int:
        raw = self.quick_hours_var.get().split("h")[0].strip()
        try:
            return int(raw)
        except ValueError:
            return 168

    def on_quick_search_only(self) -> None:
        if not self._ensure_ready(require_api_key=False):
            return
        title = self.quick_title_var.get().strip()
        location = self.quick_loc_var.get().strip() or "Remote"
        if not title:
            messagebox.showwarning("Job Title Required", "Please type a job title to search.")
            return
        remote = bool(self.quick_remote_var.get())
        count = max(1, int(self.quick_count_var.get()))
        hours_old = self._quick_hours()
        self._show_view("logs")

        def worker() -> None:
            from scraper import run_scraper

            new_ids: list[str] = []
            self.ui_queue.put(("status", f"Searching '{title}' in '{location}'..."))
            stats = run_scraper(
                self.db,
                job_titles=[title],
                locations=[location],
                is_remote=remote,
                results_wanted=count,
                hours_old=hours_old,
                stop_event=self.stop_event,
                out_job_ids=new_ids,
            )
            logging.info("Quick Search complete: %s", stats)
            self.ui_queue.put(("select_job", new_ids[0] if new_ids else None))

        self._start_worker(worker)

    def on_quick_search_and_tailor(self) -> None:
        if not self._ensure_ready(require_api_key=True):
            return
        title = self.quick_title_var.get().strip()
        location = self.quick_loc_var.get().strip() or "Remote"
        if not title:
            messagebox.showwarning("Job Title Required", "Please type a job title to search.")
            return
        remote = bool(self.quick_remote_var.get())
        count = max(1, int(self.quick_count_var.get()))
        hours_old = self._quick_hours()
        self._show_view("logs")

        def worker() -> None:
            from ai_engine import AIEngine
            from main import run_tailor_stage
            from scraper import run_scraper

            new_ids: list[str] = []
            self.ui_queue.put(("status", f"Searching '{title}' ({location})..."))
            scrape_stats = run_scraper(
                self.db,
                job_titles=[title],
                locations=[location],
                is_remote=remote,
                results_wanted=count,
                hours_old=hours_old,
                stop_event=self.stop_event,
                out_job_ids=new_ids,
            )
            logging.info("Search complete: %s", scrape_stats)
            self.ui_queue.put(("refresh", None))

            if self.stop_event.is_set():
                return

            target_ids = new_ids if new_ids else None
            self.ui_queue.put(("status", "Scoring & building tailored PDFs + Cover Letters..."))
            ai_engine = AIEngine()
            tailor_stats = run_tailor_stage(
                self.db,
                ai_engine,
                limit=count,
                stop_event=self.stop_event,
                job_ids=target_ids,
            )
            logging.info("Tailor complete: %s", tailor_stats)

            first_select = None
            for jid in (new_ids or []):
                j = self.db.get_job(jid)
                if j and j.get("status") == "tailored":
                    first_select = jid
                    break
            if not first_select and new_ids:
                first_select = new_ids[0]
            if not first_select:
                tailored_list = self.db.get_jobs_by_status("tailored", limit=1)
                if tailored_list:
                    first_select = tailored_list[0]["job_id"]
            self.ui_queue.put(("select_job", first_select))

        self._start_worker(worker)

    def on_open_custom_job_dialog(self) -> None:
        """Open a modal dialog to paste any Job URL or Description (Rozee, Upwork, Career pages, etc.)."""
        dlg = tk.Toplevel(self.root)
        dlg.title("Add Any Job (URL or Paste Job Description)")
        dlg.geometry("700x560")
        dlg.configure(bg=CARD_BG)
        dlg.transient(self.root)
        dlg.grab_set()

        frame = tk.Frame(dlg, bg=CARD_BG, padx=16, pady=14)
        frame.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            frame,
            text="Add a job from ANY website (Rozee.pk, Mustakbil, Upwork, Company Career Pages, etc.)",
            bg=CARD_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor=tk.W, pady=(0, 10))

        grid = tk.Frame(frame, bg=CARD_BG)
        grid.pack(fill=tk.X, pady=(0, 8))

        tk.Label(grid, text="Job URL:", bg=CARD_BG, fg=TEXT_DARK, font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, sticky=tk.W, pady=4
        )
        url_var = tk.StringVar()
        ttk.Entry(grid, textvariable=url_var, width=54).grid(
            row=0, column=1, sticky=tk.W, padx=6, pady=4
        )

        def fetch_url() -> None:
            u = url_var.get().strip()
            if not u:
                messagebox.showwarning("URL Required", "Paste a job URL first.", parent=dlg)
                return
            from scraper import fetch_description_from_url

            text = fetch_description_from_url(u)
            if text:
                jd_box.delete("1.0", tk.END)
                jd_box.insert("1.0", text)
            else:
                messagebox.showinfo(
                    "Manual Paste Needed",
                    "That site blocked automated text fetching. Please copy & paste the job description below.",
                    parent=dlg,
                )

        ttk.Button(grid, text="Fetch Text from URL", command=fetch_url).grid(
            row=0, column=2, sticky=tk.W, padx=4
        )

        tk.Label(grid, text="Company:", bg=CARD_BG, fg=TEXT_DARK, font=("Segoe UI", 9, "bold")).grid(
            row=1, column=0, sticky=tk.W, pady=4
        )
        company_var = tk.StringVar()
        ttk.Entry(grid, textvariable=company_var, width=42).grid(
            row=1, column=1, sticky=tk.W, padx=6, pady=4
        )

        tk.Label(grid, text="Job Title:", bg=CARD_BG, fg=TEXT_DARK, font=("Segoe UI", 9, "bold")).grid(
            row=2, column=0, sticky=tk.W, pady=4
        )
        title_var = tk.StringVar(value=self.quick_title_var.get().strip())
        ttk.Entry(grid, textvariable=title_var, width=42).grid(
            row=2, column=1, sticky=tk.W, padx=6, pady=4
        )

        tk.Label(grid, text="Location:", bg=CARD_BG, fg=TEXT_DARK, font=("Segoe UI", 9, "bold")).grid(
            row=3, column=0, sticky=tk.W, pady=4
        )
        loc_var = tk.StringVar(value=self.quick_loc_var.get().strip() or "Remote")
        ttk.Entry(grid, textvariable=loc_var, width=42).grid(
            row=3, column=1, sticky=tk.W, padx=6, pady=4
        )

        tk.Label(
            frame,
            text="Job Description (paste full JD text below):",
            bg=CARD_BG,
            fg=TEXT_DARK,
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor=tk.W, pady=(4, 4))

        jd_box = scrolledtext.ScrolledText(
            frame, height=13, wrap=tk.WORD, font=("Segoe UI", 9), bg="#f8fafc", relief=tk.SOLID, bd=1
        )
        jd_box.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        def save_and_tailor() -> None:
            comp = company_var.get().strip() or "Custom Company"
            ttl = title_var.get().strip()
            loc = loc_var.get().strip() or "Remote"
            desc = jd_box.get("1.0", tk.END).strip()
            url = url_var.get().strip()
            if not ttl or len(desc) < 30:
                messagebox.showwarning(
                    "Missing Info",
                    "Please enter a Job Title and paste at least a few lines of the Job Description.",
                    parent=dlg,
                )
                return
            if not url:
                import hashlib

                slug = hashlib.sha256(f"{comp}:{ttl}:{desc[:100]}".encode("utf-8")).hexdigest()[:12]
                url = f"https://custom.local/job/{slug}"

            if not self._ensure_ready(require_api_key=True):
                return

            jid = self.db.insert_job(
                url=url,
                company=comp,
                title=ttl,
                description=desc,
                site="custom",
                location=loc,
                status="scraped",
            )
            if not jid:
                messagebox.showinfo(
                    "Duplicate URL",
                    "A job with that URL is already in your database.",
                    parent=dlg,
                )
                return

            dlg.destroy()
            self._show_view("logs")

            def worker() -> None:
                from ai_engine import AIEngine
                from main import run_tailor_stage

                self.ui_queue.put(("status", f"Building tailored CV for {comp}..."))
                ai_engine = AIEngine()
                stats = run_tailor_stage(
                    self.db,
                    ai_engine,
                    limit=1,
                    stop_event=self.stop_event,
                    job_ids=[jid],
                    force_tailor=True,
                )
                logging.info("Custom job tailor complete: %s", stats)
                self.ui_queue.put(("select_job", jid))

            self._start_worker(worker)

        btn_bar = tk.Frame(frame, bg=CARD_BG)
        btn_bar.pack(fill=tk.X)
        self._make_flat_button(
            btn_bar,
            "Save & Build Tailored CV",
            save_and_tailor,
            bg=ACCENT_BLUE,
            active_bg=ACCENT_BLUE_HOVER,
            pady=6,
            padx=16,
        ).pack(side=tk.RIGHT)
        ttk.Button(btn_bar, text="Cancel", command=dlg.destroy).pack(side=tk.RIGHT, padx=(0, 8))

    def on_tailor_selected_job(self) -> None:
        job = self._get_selected_job()
        if not job:
            messagebox.showinfo("Select a Job", "Please select a job row first.")
            return
        if not self._ensure_ready(require_api_key=True):
            return
        job_id = job["job_id"]
        if job.get("status") != "scraped":
            self.db.update_job_status(job_id, "scraped")
        self._show_view("logs")

        def worker() -> None:
            from ai_engine import AIEngine
            from main import run_tailor_stage

            self.ui_queue.put(("status", f"Tailoring CV for {job['company']}..."))
            ai_engine = AIEngine()
            stats = run_tailor_stage(
                self.db,
                ai_engine,
                limit=1,
                stop_event=self.stop_event,
                job_ids=[job_id],
                force_tailor=True,
            )
            logging.info("Single-job tailor complete: %s", stats)
            self.ui_queue.put(("select_job", job_id))

        self._start_worker(worker)

    def on_apply_selected_job(self) -> None:
        job = self._get_selected_job()
        if not job:
            messagebox.showinfo("Select a Job", "Please select a job row first.")
            return
        if not job.get("tailored_pdf_path"):
            messagebox.showwarning(
                "Tailored PDF Missing",
                "Please click '✨ Tailor This Job' first so a tailored PDF resume is ready to upload.",
            )
            return
        if not self._ensure_ready(require_api_key=True):
            return
        job_id = job["job_id"]
        self._show_view("logs")

        def worker() -> None:
            from ai_engine import AIEngine
            from auto_applier import apply_single_job

            self.ui_queue.put(("status", f"Auto-filling form for {job['company']}..."))
            ai_engine = AIEngine()

            def review_cb(j: dict[str, Any]) -> str:
                self._review_event.clear()
                self._review_choice = "s"
                self.ui_queue.put(("show_review_prompt", j))
                self._review_event.wait()
                return self._review_choice

            stats = apply_single_job(
                self.db,
                ai_engine,
                job_id,
                review_callback=review_cb,
                stop_event=self.stop_event,
            )
            logging.info("Single-job Auto-Apply complete: %s", stats)
            self.ui_queue.put(("select_job", job_id))

        self._start_worker(worker)

    def on_login(self) -> None:
        if not self._ensure_ready(require_api_key=False):
            return
        self._show_view("logs")

        def worker() -> None:
            from auto_applier import open_login_session

            self.ui_queue.put(("status", "Waiting for browser login..."))
            self._login_event.clear()

            def wait_cb() -> None:
                self.ui_queue.put(("show_login_prompt", None))
                self._login_event.wait()

            open_login_session(wait_callback=wait_cb, done_event=self._login_event)
            logging.info("Browser login session saved to ./browser_profile.")

        self._start_worker(worker)

    def on_scrape(self) -> None:
        if not self._ensure_ready(require_api_key=False):
            return
        self._show_view("logs")

        def worker() -> None:
            from scraper import run_scraper

            self.ui_queue.put(("status", "Scraping job boards..."))
            stats = run_scraper(self.db)
            logging.info("Scrape complete: %s", stats)
            self.ui_queue.put(("refresh", None))

        self._start_worker(worker)

    def on_tailor(self) -> None:
        if not self._ensure_ready(require_api_key=True):
            return
        self._show_view("logs")
        limit = self._effective_limit()

        def worker() -> None:
            from ai_engine import AIEngine
            from main import run_tailor_stage

            self.ui_queue.put(("status", "Scoring & tailoring PDFs..."))
            ai_engine = AIEngine()
            stats = run_tailor_stage(
                self.db, ai_engine, limit=limit, stop_event=self.stop_event
            )
            logging.info("Tailor complete: %s", stats)
            self.ui_queue.put(("refresh", None))

        self._start_worker(worker)

    def on_apply(self) -> None:
        if not self._ensure_ready(require_api_key=True):
            return
        self._show_view("logs")
        limit = self._effective_limit()

        def worker() -> None:
            from ai_engine import AIEngine
            from auto_applier import run_auto_applier

            self.ui_queue.put(("status", "Running Playwright auto-applier..."))
            ai_engine = AIEngine()

            def review_cb(job: dict[str, Any]) -> str:
                self._review_event.clear()
                self._review_choice = "s"
                self.ui_queue.put(("show_review_prompt", job))
                self._review_event.wait()
                return self._review_choice

            stats = run_auto_applier(
                self.db,
                ai_engine,
                limit=limit,
                review_callback=review_cb,
                stop_event=self.stop_event,
            )
            logging.info("Auto-Apply complete: %s", stats)
            self.ui_queue.put(("refresh", None))

        self._start_worker(worker)

    def on_run_all(self) -> None:
        if not self._ensure_ready(require_api_key=True):
            return
        self._show_view("logs")
        limit = self._effective_limit()

        def worker() -> None:
            from ai_engine import AIEngine
            from auto_applier import run_auto_applier
            from main import run_tailor_stage
            from scraper import run_scraper

            self.ui_queue.put(("status", "Step 1/3: Scraping jobs..."))
            scrape_stats = run_scraper(self.db)
            logging.info("Scrape complete: %s", scrape_stats)
            self.ui_queue.put(("refresh", None))

            if self.stop_event.is_set():
                return

            self.ui_queue.put(("status", "Step 2/3: Tailoring resumes..."))
            ai_engine = AIEngine()
            tailor_stats = run_tailor_stage(
                self.db, ai_engine, limit=limit, stop_event=self.stop_event
            )
            logging.info("Tailor complete: %s", tailor_stats)
            self.ui_queue.put(("refresh", None))

            if self.stop_event.is_set():
                return

            self.ui_queue.put(("status", "Step 3/3: Auto-applying..."))

            def review_cb(job: dict[str, Any]) -> str:
                self._review_event.clear()
                self._review_choice = "s"
                self.ui_queue.put(("show_review_prompt", job))
                self._review_event.wait()
                return self._review_choice

            apply_stats = run_auto_applier(
                self.db,
                ai_engine,
                limit=limit,
                review_callback=review_cb,
                stop_event=self.stop_event,
            )
            logging.info("Auto-Apply complete: %s", apply_stats)
            self.ui_queue.put(("refresh", None))

        self._start_worker(worker)

    def on_stop(self) -> None:
        self.stop_event.set()
        self._review_choice = "stop"
        self._review_event.set()
        self._login_event.set()
        self.worker_status_var.set("Stopping...")

    # ==========================================================================
    # JOBS TABLE & INSPECTOR
    # ==========================================================================

    def refresh_status_counts(self) -> None:
        counts = self.db.get_summary_counts()
        for key, cnt in counts.items():
            if key in self.count_vars:
                self.count_vars[key].set(str(cnt))
        today_cnt = self.db.count_applications_today()
        self.count_vars["quota"].set(f"{today_cnt} / {config.MAX_APPLICATIONS_PER_DAY}")

    def refresh_jobs_table(self) -> None:
        for item in self.jobs_tree.get_children():
            self.jobs_tree.delete(item)

        jobs = self.db.get_all_jobs(
            status_filter=self.status_filter_var.get(),
            search_query=self.search_var.get(),
        )
        for job in jobs:
            score_display = f"{job['match_score']}/10" if job.get("match_score") else "-"
            status = job.get("status", "")
            self.jobs_tree.insert(
                "",
                tk.END,
                iid=job["job_id"],
                tags=(status,),
                values=(
                    score_display,
                    job.get("company", ""),
                    job.get("title", ""),
                    job.get("location", ""),
                    job.get("site", ""),
                    status,
                    job.get("timestamp", ""),
                ),
            )

    def _get_selected_job(self) -> dict[str, Any] | None:
        sel = self.jobs_tree.selection()
        if not sel:
            return None
        return self.db.get_job(sel[0])

    def _set_readonly_text(self, widget: scrolledtext.ScrolledText, content: str) -> None:
        widget.configure(state=tk.NORMAL)
        widget.delete("1.0", tk.END)
        widget.insert("1.0", content)
        widget.configure(state=tk.DISABLED)

    def on_job_selected(self, _event: Any) -> None:
        job = self._get_selected_job()
        if not job:
            for w in (
                self.cv_preview_text,
                self.cl_preview_text,
                self.match_preview_text,
                self.jd_preview_text,
            ):
                self._set_readonly_text(w, "")
            return

        # 1. Tailored CV Preview
        tailored_raw = job.get("tailored_data") or ""
        cv_lines: list[str] = []
        cl_text = ""
        if tailored_raw:
            try:
                td = json.loads(tailored_raw)
                cv_lines.append(f"TARGETED HEADLINE: {td.get('targeted_headline', '')}")
                cv_lines.append(f"\nPROFESSIONAL SUMMARY:\n{td.get('professional_summary', '')}")
                skills = td.get("reordered_skills", [])
                if skills:
                    cv_lines.append(f"\nPRIORITIZED SKILLS:\n{', '.join(skills)}")
                exp_list = td.get("tailored_experience", [])
                if exp_list:
                    cv_lines.append("\nTAILORED EXPERIENCE:")
                    for exp in exp_list:
                        cv_lines.append(
                            f"• {exp.get('title')} — {exp.get('company')} ({exp.get('start_date')} – {exp.get('end_date')})"
                        )
                        for b in exp.get("bullets", []):
                            cv_lines.append(f"    - {b}")
                paras = td.get("cover_letter_paragraphs", [])
                if paras:
                    cl_text = (
                        f"Dear Hiring Team at {job.get('company')},\n\n"
                        + "\n\n".join(paras)
                        + "\n"
                    )
            except Exception:
                cv_lines.append(tailored_raw)
        else:
            cv_lines.append(
                "Not tailored yet. Click '✨ Tailor This Job' above to score this role and generate an ATS PDF resume + cover letter."
            )

        self._set_readonly_text(self.cv_preview_text, "\n".join(cv_lines))
        self._set_readonly_text(
            self.cl_preview_text,
            cl_text or "Cover letter will appear here once the job is tailored.",
        )

        # 2. Match Analysis
        match_lines = [
            f"Company: {job.get('company')}   |   Role: {job.get('title')}   |   Status: {job.get('status')}",
            f"Match Score: {job.get('match_score') or '-'}/10",
            f"Job URL: {job.get('url')}",
            f"Tailored PDF: {job.get('tailored_pdf_path') or 'Not generated yet'}",
            f"Cover Letter File: {job.get('cover_letter_path') or 'Not generated yet'}",
            f"\nMatching Keywords: {job.get('matching_keywords') or '[]'}",
            f"Missing Keywords: {job.get('missing_keywords') or '[]'}",
        ]
        if job.get("skip_reason"):
            match_lines.append(f"\nSkip Reason: {job['skip_reason']}")
        if job.get("error_message"):
            match_lines.append(f"\nError: {job['error_message']}")
        self._set_readonly_text(self.match_preview_text, "\n".join(match_lines))

        # 3. Full Job Description
        self._set_readonly_text(self.jd_preview_text, job.get("description") or "")

    def on_copy_cover_letter(self) -> None:
        text = self.cl_preview_text.get("1.0", tk.END).strip()
        if not text or text.startswith("Cover letter will appear"):
            messagebox.showinfo("Not Ready", "Tailor this job first to generate a cover letter.")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        messagebox.showinfo("Copied", "Cover letter copied to clipboard!")

    def _open_path(self, path_str: str | None, missing_msg: str) -> None:
        if not path_str:
            messagebox.showinfo("Not Available", missing_msg)
            return
        path = Path(path_str)
        if not path.exists():
            messagebox.showwarning("File Missing", f"File not found:\n{path}")
            return
        os.startfile(str(path))  # type: ignore[attr-defined]

    def on_open_job_url(self) -> None:
        job = self._get_selected_job()
        if job and job.get("url"):
            webbrowser.open(job["url"])

    def on_open_pdf(self) -> None:
        job = self._get_selected_job()
        if job:
            self._open_path(
                job.get("tailored_pdf_path"), "No tailored PDF generated for this job yet."
            )

    def on_open_cover_letter(self) -> None:
        job = self._get_selected_job()
        if job:
            self._open_path(
                job.get("cover_letter_path"), "No cover letter generated for this job yet."
            )

    def on_open_csv(self) -> None:
        if not config.CSV_LOG_PATH.exists():
            self.db.export_csv()
        self._open_path(str(config.CSV_LOG_PATH), "CSV log not found.")

    def on_requeue_failed(self) -> None:
        count = self.db.requeue_failed_jobs()
        self.refresh_jobs_table()
        self.refresh_status_counts()
        messagebox.showinfo(
            "Re-queued",
            f"Moved {count} failed job(s) back to 'scraped' so you can tailor them again.",
        )

    def on_set_selected_status(self, new_status: str) -> None:
        job = self._get_selected_job()
        if not job:
            messagebox.showinfo("Select a Job", "Please select a job row first.")
            return
        self.db.update_job_status(job["job_id"], new_status)
        self.refresh_jobs_table()
        self.refresh_status_counts()

    # ==========================================================================
    # SETTINGS & PROFILE EDITORS
    # ==========================================================================

    def on_save_settings(self) -> None:
        env_path = config.BASE_DIR / ".env"
        model_val = self.model_var.get().strip() or DEFAULT_MODELS[0]
        env_lines = [
            f"GEMINI_API_KEY={self.api_key_var.get().strip()}",
            f"GEMINI_MODEL={model_val}",
            f"AUTO_SUBMIT={'true' if self.auto_submit_var.get() else 'false'}",
            f"MIN_MATCH_SCORE={int(self.min_score_var.get())}",
        ]
        env_path.write_text("\n".join(env_lines) + "\n", encoding="utf-8")

        selected_sites = [s for s, var in self.site_vars.items() if var.get()]
        if not selected_sites:
            messagebox.showwarning("Validation", "Select at least one job board.")
            return

        def lines_list(widget: tk.Text) -> list[str]:
            raw = widget.get("1.0", tk.END)
            return [line.strip() for line in raw.splitlines() if line.strip()]

        settings_payload = {
            "job_sites": selected_sites,
            "job_titles": lines_list(self.titles_text),
            "locations": lines_list(self.locations_text),
            "is_remote": bool(self.is_remote_var.get()),
            "results_wanted": int(self.results_wanted_var.get()),
            "hours_old": int(self.hours_old_var.get()),
            "country_indeed": self.country_indeed_var.get().strip() or config.COUNTRY_INDEED,
            "blacklisted_companies": lines_list(self.blocked_companies_text),
            "blacklisted_keywords": lines_list(self.blocked_keywords_text),
            "min_match_score": int(self.min_score_var.get()),
            "auto_submit": bool(self.auto_submit_var.get()),
            "max_applications_per_day": int(self.max_apps_var.get()),
        }
        config.USER_SETTINGS_PATH.write_text(
            json.dumps(settings_payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        config.reload_settings()
        self.refresh_status_counts()
        messagebox.showinfo("Saved", "Settings saved to .env and user_settings.json!")

    def load_profile_editor(self) -> None:
        self.profile_text.delete("1.0", tk.END)
        source_path = config.MASTER_PROFILE_PATH
        if not source_path.exists():
            example_path = config.BASE_DIR / "master_profile.example.json"
            if example_path.exists():
                source_path = example_path
        if source_path.exists():
            raw = source_path.read_text(encoding="utf-8")
            self.profile_text.insert("1.0", raw)
            try:
                parsed = json.loads(raw)
                pi = parsed.get("personal_info", {})
                for key, var in self.pi_vars.items():
                    var.set(str(pi.get(key, "")))
            except Exception:
                pass

    def on_apply_quick_info(self) -> None:
        raw = self.profile_text.get("1.0", tk.END).strip()
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            messagebox.showerror("Invalid JSON", f"Fix JSON syntax before updating:\n{exc}")
            return
        pi = parsed.setdefault("personal_info", {})
        for key, var in self.pi_vars.items():
            pi[key] = var.get().strip()
        if pi.get("full_name"):
            parts = pi["full_name"].split()
            pi["first_name"] = parts[0]
            pi["last_name"] = parts[-1] if len(parts) > 1 else ""
        self.profile_text.delete("1.0", tk.END)
        self.profile_text.insert("1.0", json.dumps(parsed, indent=2, ensure_ascii=False))
        messagebox.showinfo("Updated", "Quick info applied to JSON. Click 'Validate & Save Profile' to save.")

    def on_save_profile(self) -> None:
        raw = self.profile_text.get("1.0", tk.END).strip()
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            messagebox.showerror("Invalid JSON", f"Please fix JSON syntax error:\n{exc}")
            return

        formatted = json.dumps(parsed, indent=2, ensure_ascii=False)
        config.MASTER_PROFILE_PATH.write_text(formatted + "\n", encoding="utf-8")
        self.load_profile_editor()
        messagebox.showinfo("Saved", "master_profile.json validated and saved!")

    def on_clear_logs(self) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.configure(state=tk.DISABLED)


def main() -> None:
    root = tk.Tk()
    JobAssistantGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
