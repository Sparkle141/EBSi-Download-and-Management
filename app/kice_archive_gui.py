from __future__ import annotations

import csv
import importlib.metadata
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path
from tkinter import BooleanVar, Frame, IntVar, Label, PhotoImage, StringVar, Tk, Toplevel, filedialog, messagebox
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from archive_config import (
    APP_DIR,
    PROJECT_ROOT,
    academic_years,
    load_config,
    resolve_reports_dir,
    save_config,
)

try:
    from PIL import Image, ImageTk
    HAS_PIL_TK = True
except ImportError:
    HAS_PIL_TK = False


FAMILY_ORDER = ["평가원", "교육청"]
GRADE_ORDER_BY_FAMILY = {
    "평가원": ["고3"],
    "교육청": ["고3", "고2", "고1"],
}
DEFAULT_SESSIONS_BY_KEY = {
    ("평가원", "고3"): ["6월", "9월", "수능"],
    ("교육청", "고3"): ["3월", "4월", "5월", "7월", "10월"],
    ("교육청", "고2"): ["3월", "6월", "9월", "10월", "11월"],
    ("교육청", "고1"): ["3월", "6월", "9월", "10월", "11월"],
}
SOURCE_MODE_LABELS = [
    ("all", "전체 (EBSi + 풀서비스 + 평가원)"),
    ("ebsi", "EBSi (기출 + 풀서비스)"),
    ("kice_home", "평가원 홈페이지"),
]
SOURCE_LABEL_TO_CODE = {label: code for code, label in SOURCE_MODE_LABELS}
SOURCE_CODE_TO_LABEL = {code: label for code, label in SOURCE_MODE_LABELS}

ASSETS_DIR = APP_DIR / "assets"
FAUST_ICON_ICO = ASSETS_DIR / "faust_icon.ico"
FAUST_ICON_PNG = ASSETS_DIR / "faust_icon.png"
REQUIREMENTS_FILE = PROJECT_ROOT / "requirements.txt"
PYTHON_DOWNLOAD_URL = "https://www.python.org/downloads/windows/"
AI_ANALYSIS_HINT = "마크다운 파일을 AI에게 분석용으로 제공할 수 있습니다."

PREREQ_PACKAGES = [
    ("pdfplumber", "pdfplumber", "PDF 텍스트·표 추출"),
    ("pypdfium2", "pypdfium2", "PDF 그림·표 렌더링"),
    ("PIL", "pillow", "이미지·썸네일 처리"),
]

BANNER_PALETTE = {
    "idle": ("#eef2f7", "#1e293b", "#cbd5e1"),
    "running": ("#dbeafe", "#1d4ed8", "#60a5fa"),
    "success": ("#dcfce7", "#15803d", "#4ade80"),
    "warning": ("#fef3c7", "#b45309", "#f59e0b"),
    "error": ("#fee2e2", "#b91c1c", "#f87171"),
}


def _format_file_size(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    if size_bytes >= 1024:
        return f"{max(1, round(size_bytes / 1024))} KB"
    return f"{size_bytes} B"


class ArchiveApp:
    def __init__(self, root: Tk) -> None:
        self.root = root
        self.root.title("EBS 딸깍 다운로더 2.0")
        self.root.geometry("1240x880")
        self.root.minsize(1100, 760)

        self.config = load_config(APP_DIR / "archive_config.json")
        self.subjects = self._load_subjects()
        initial_subject = self._subject_by_profile(self.config.profile_name) or self._first_subject()

        self.exam_family_names = self._family_names()
        self.exam_family_name = StringVar(value=self._subject_family(initial_subject))
        self.grade_name = StringVar(value=self._subject_grade(initial_subject))
        self.subject_label = StringVar(value=self._subject_dropdown_label(initial_subject))

        self.year_start = IntVar(value=self.config.academic_year_start)
        self.year_end = IntVar(value=self.config.academic_year_end)
        self.source_mode_label = StringVar(
            value=SOURCE_CODE_TO_LABEL.get(self.config.source_mode, SOURCE_MODE_LABELS[0][1])
        )
        self.include_missing = BooleanVar(value=False)

        self._last_auto_download_dir = self._default_subject_download_dir(initial_subject)
        self.download_dir = StringVar(value=str(self._last_auto_download_dir))

        self.provider_label = StringVar(value="")
        self.subject_note_label = StringVar(value="")
        self.status = StringVar(value="준비됨 — 과목과 연도 범위를 고른 뒤 [목록 조회]를 눌러 주세요.")
        self._banner_kind = "idle"

        self.availability_rows: list[dict[str, str]] = []
        self.sort_reverse: dict[str, bool] = {}
        self._thumb_photo = None
        self._icon_photo = None
        self._busy_buttons: list[ttk.Button] = []

        self._configure_styles()
        self._apply_window_icon()
        self._build()
        self._sync_family_controls()
        self._refresh_grade_choices()
        self._refresh_subject_choices()
        self._on_subject_changed(log_selection=False)

        missing_pkgs = [p["dist"] for p in self._check_prerequisites() if not p["installed"]]
        if missing_pkgs:
            self._set_banner(
                "warning",
                "⚠ 일부 필수 패키지가 미설치 상태입니다. 우측 상단 [필수 프로그램 다운로드]를 눌러 설치해 주세요.",
            )

    def _configure_styles(self) -> None:
        self.root.option_add("*Font", ("맑은 고딕", 11))
        self.root.option_add("*TCombobox*Listbox.font", ("맑은 고딕", 11))

        style = ttk.Style(self.root)
        style.configure("TLabel", font=("맑은 고딕", 11))
        style.configure("TLabelframe.Label", font=("맑은 고딕", 11, "bold"))
        style.configure("TButton", font=("맑은 고딕", 11), padding=(10, 6))
        style.configure("Action.TButton", font=("맑은 고딕", 12, "bold"), padding=(14, 10))
        style.configure("Prereq.TButton", font=("맑은 고딕", 10, "bold"), padding=(10, 5))
        style.configure("DialogPrimary.TButton", font=("맑은 고딕", 11, "bold"), padding=(14, 8))
        style.configure("TCheckbutton", font=("맑은 고딕", 11))
        style.configure("TEntry", font=("맑은 고딕", 11))
        style.configure("TCombobox", font=("맑은 고딕", 11))
        style.configure("TSpinbox", font=("맑은 고딕", 11))
        style.configure("Treeview", font=("맑은 고딕", 11), rowheight=32)
        style.configure("Treeview.Heading", font=("맑은 고딕", 11, "bold"))

    def _apply_window_icon(self, target: Tk | Toplevel | None = None) -> None:
        win = target or self.root
        if FAUST_ICON_ICO.exists():
            try:
                win.iconbitmap(default=str(FAUST_ICON_ICO))
            except Exception:
                pass
        if FAUST_ICON_PNG.exists():
            try:
                if self._icon_photo is None:
                    self._icon_photo = PhotoImage(file=str(FAUST_ICON_PNG))
                win.iconphoto(True, self._icon_photo)
            except Exception:
                pass

    def _load_header_thumbnail(self):
        if not FAUST_ICON_PNG.exists():
            return None
        if HAS_PIL_TK:
            try:
                with Image.open(FAUST_ICON_PNG) as img:
                    resized = img.resize((78, 78), Image.Resampling.LANCZOS)
                    self._thumb_photo = ImageTk.PhotoImage(resized)
                    return self._thumb_photo
            except Exception:
                pass
        try:
            self._thumb_photo = PhotoImage(file=str(FAUST_ICON_PNG))
            return self._thumb_photo
        except Exception:
            return None

    def _build(self) -> None:
        frame = ttk.Frame(self.root, padding=14)
        frame.pack(fill="both", expand=True)

        # Header with Faust thumbnail + beginner prerequisite download button on the right of subtitle
        header = ttk.Frame(frame)
        header.pack(fill="x", pady=(0, 10))

        thumb = self._load_header_thumbnail()
        if thumb is not None:
            thumb_label = ttk.Label(header, image=thumb)
            thumb_label.pack(side="left", padx=(0, 14))

        title_box = ttk.Frame(header)
        title_box.pack(side="left", fill="x", expand=True)
        ttk.Label(title_box, text="EBS 딸깍 다운로더 2.0", font=("맑은 고딕", 20, "bold")).pack(anchor="w")

        sub_row = ttk.Frame(title_box)
        sub_row.pack(fill="x", pady=(4, 0))
        self.subtitle_label = ttk.Label(
            sub_row,
            text="평가원·교육청 전 과목 기출 / EBSi 풀서비스 / 평가원 홈페이지 다운로드 & AI용 마크다운·에셋 추출",
            font=("맑은 고딕", 10),
            foreground="#444444",
        )
        self.subtitle_label.pack(side="left", anchor="w")

        self.btn_prereq = ttk.Button(
            sub_row,
            text="필수 프로그램 다운로드",
            command=self.open_prereq_dialog,
            style="Prereq.TButton",
        )
        self.btn_prereq.pack(side="right", padx=(10, 0))

        # 1. Selection & path settings
        settings = ttk.LabelFrame(frame, text="조회 및 저장 설정", padding=10)
        settings.pack(fill="x")

        row0 = ttk.Frame(settings)
        row0.pack(fill="x", pady=4)
        ttk.Label(row0, text="시험 구분", width=9).pack(side="left")
        self.family_combo = ttk.Combobox(
            row0,
            textvariable=self.exam_family_name,
            values=self.exam_family_names,
            state="readonly",
            font=("맑은 고딕", 11),
            width=10,
        )
        self.family_combo.pack(side="left", padx=(4, 14))
        self.family_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_family_changed())

        ttk.Label(row0, text="학년").pack(side="left")
        self.grade_combo = ttk.Combobox(
            row0,
            textvariable=self.grade_name,
            values=["고3"],
            state="readonly",
            font=("맑은 고딕", 11),
            width=7,
        )
        self.grade_combo.pack(side="left", padx=(6, 14))
        self.grade_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_grade_changed())

        ttk.Label(row0, text="과목").pack(side="left")
        self.subject_combo = ttk.Combobox(
            row0,
            textvariable=self.subject_label,
            values=[],
            state="readonly",
            font=("맑은 고딕", 11),
            width=26,
        )
        self.subject_combo.pack(side="left", padx=(6, 12))
        self.subject_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_subject_changed())
        ttk.Label(row0, textvariable=self.provider_label, foreground="#555555", font=("맑은 고딕", 10)).pack(
            side="left", fill="x", expand=True
        )

        row1 = ttk.Frame(settings)
        row1.pack(fill="x", pady=4)
        ttk.Label(row1, text="연도 범위", width=9).pack(side="left")
        self.year_start_spin = ttk.Spinbox(
            row1, from_=2014, to=2028, textvariable=self.year_start, font=("맑은 고딕", 11), width=6
        )
        self.year_start_spin.pack(side="left", padx=(4, 4))
        ttk.Label(row1, text="~").pack(side="left")
        self.year_end_spin = ttk.Spinbox(
            row1, from_=2014, to=2028, textvariable=self.year_end, font=("맑은 고딕", 11), width=6
        )
        self.year_end_spin.pack(side="left", padx=(4, 8))
        ttk.Button(row1, text="전체(2014~2028)", command=self.set_full_year_range).pack(side="left", padx=(0, 16))

        ttk.Label(row1, text="출처").pack(side="left")
        self.source_combo = ttk.Combobox(
            row1,
            textvariable=self.source_mode_label,
            values=[label for _code, label in SOURCE_MODE_LABELS],
            state="readonly",
            font=("맑은 고딕", 11),
            width=30,
        )
        self.source_combo.pack(side="left", padx=(6, 0))

        row2 = ttk.Frame(settings)
        row2.pack(fill="x", pady=4)
        ttk.Label(row2, text="저장 폴더", width=9).pack(side="left")
        ttk.Entry(row2, textvariable=self.download_dir, font=("맑은 고딕", 11)).pack(
            side="left", fill="x", expand=True, padx=(4, 6)
        )
        ttk.Button(row2, text="지정", command=self.choose_download_dir).pack(side="left", padx=(0, 4))
        ttk.Button(row2, text="열기", command=self.open_download_dir).pack(side="left")

        ttk.Label(settings, textvariable=self.subject_note_label, foreground="#1e5f99", font=("맑은 고딕", 10)).pack(
            anchor="w", pady=(3, 0)
        )

        # 2. Core 4 buttons + AI analysis hint near 에셋 추출
        actions = ttk.LabelFrame(frame, text="원클릭 실행", padding=10)
        actions.pack(fill="x", pady=(10, 0))

        self.btn_check = ttk.Button(actions, text="목록 조회", command=self.check_availability, style="Action.TButton")
        self.btn_download = ttk.Button(actions, text="선택 다운로드", command=self.download_selected, style="Action.TButton")
        self.btn_open_dir = ttk.Button(actions, text="저장 폴더 열기", command=self.open_download_dir, style="Action.TButton")
        self.btn_extract = ttk.Button(actions, text="에셋 추출", command=self.extract_assets, style="Action.TButton")

        for idx, btn in enumerate((self.btn_check, self.btn_download, self.btn_open_dir, self.btn_extract)):
            btn.grid(row=0, column=idx, padx=5, pady=2, sticky="ew")
            actions.columnconfigure(idx, weight=1)

        self._busy_buttons = [self.btn_check, self.btn_download, self.btn_extract, self.btn_prereq]

        self.ai_hint_label = ttk.Label(
            actions,
            text=AI_ANALYSIS_HINT,
            foreground="#1e5f99",
            font=("맑은 고딕", 10, "bold"),
        )
        self.ai_hint_label.grid(row=1, column=2, columnspan=2, sticky="e", padx=6, pady=(6, 0))

        # 3. Prominent Colored Status Banner + Progressbar
        idle_bg, idle_fg, idle_border = BANNER_PALETTE["idle"]
        self.status_banner = Frame(
            frame,
            bg=idle_bg,
            highlightbackground=idle_border,
            highlightthickness=1,
            padx=12,
            pady=8,
        )
        self.status_banner.pack(fill="x", pady=(10, 0))

        self.banner_label = Label(
            self.status_banner,
            textvariable=self.status,
            bg=idle_bg,
            fg=idle_fg,
            font=("맑은 고딕", 12, "bold"),
            anchor="w",
        )
        self.banner_label.pack(side="left", fill="x", expand=True)

        self.progress = ttk.Progressbar(self.status_banner, mode="indeterminate", length=200)
        self.progress.pack(side="right", padx=(12, 0))

        # 4. Results Table
        available = ttk.LabelFrame(frame, text="조회 결과", padding=8)
        available.pack(fill="both", expand=True, pady=(10, 0))

        tree_wrap = ttk.Frame(available)
        tree_wrap.pack(fill="both", expand=True)

        self.availability_tree = ttk.Treeview(
            tree_wrap,
            columns=("year", "session", "doc", "source", "state", "title"),
            show="headings",
            selectmode="extended",
            height=9,
        )
        for col, text, width, anchor in [
            ("year", "연도", 75, "center"),
            ("session", "회차", 80, "center"),
            ("doc", "문서", 95, "center"),
            ("source", "출처", 115, "center"),
            ("state", "상태", 130, "center"),
            ("title", "공식 제목", 530, "w"),
        ]:
            self.availability_tree.heading(col, text=text, command=lambda c=col: self.sort_availability(c))
            self.availability_tree.column(col, width=width, anchor=anchor, stretch=(col == "title"))

        self.availability_tree.tag_configure("avail", background="#ffffff", foreground="#111827")
        self.availability_tree.tag_configure("avail_alt", background="#f8fafc", foreground="#111827")
        self.availability_tree.tag_configure("missing", background="#f8fafc", foreground="#94a3b8")
        self.availability_tree.tag_configure("downloading", background="#dbeafe", foreground="#1d4ed8")
        self.availability_tree.tag_configure("done", background="#dcfce7", foreground="#15803d")
        self.availability_tree.tag_configure("unchanged", background="#ecfdf5", foreground="#047857")
        self.availability_tree.tag_configure("failed", background="#fee2e2", foreground="#b91c1c")

        yscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.availability_tree.yview)
        self.availability_tree.configure(yscrollcommand=yscroll.set)
        self.availability_tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")

        tree_bar = ttk.Frame(available)
        tree_bar.pack(fill="x", pady=(8, 0))
        ttk.Button(tree_bar, text="가능 항목 전체 선택", command=self.select_all_available).pack(side="left")
        ttk.Button(tree_bar, text="선택 해제", command=self.clear_availability_selection).pack(side="left", padx=(6, 12))
        ttk.Checkbutton(
            tree_bar,
            text="미발견 항목도 보기",
            variable=self.include_missing,
        ).pack(side="left")

        ttk.Button(tree_bar, text="환경 점검", command=self.env_check).pack(side="right")
        ttk.Button(tree_bar, text="경로 설정 열기 (exam_routes.json)", command=self.open_routes_file).pack(
            side="right", padx=(0, 6)
        )

        # 5. Log panel
        log_frame = ttk.LabelFrame(frame, text="처리 내역", padding=6)
        log_frame.pack(fill="both", expand=False, pady=(8, 0))
        self.log = ScrolledText(log_frame, height=8, font=("Consolas", 10))
        self.log.pack(fill="both", expand=True)

    # ---------- Prerequisite Download / Install Dialog ----------
    def _check_prerequisites(self) -> list[dict[str, object]]:
        results: list[dict[str, object]] = []
        for import_name, dist_name, role in PREREQ_PACKAGES:
            installed = importlib.util.find_spec(import_name) is not None
            version = ""
            if installed:
                try:
                    version = importlib.metadata.version(dist_name)
                except Exception:
                    version = "설치됨"
            results.append(
                {
                    "import": import_name,
                    "dist": dist_name,
                    "role": role,
                    "installed": installed,
                    "version": version,
                }
            )
        return results

    def _build_prereq_dialog(self) -> dict[str, object]:
        dialog = Toplevel(self.root)
        dialog.title("필수 프로그램 다운로드 및 설치")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry("780x540")
        dialog.minsize(680, 460)
        self._apply_window_icon(dialog)

        container = ttk.Frame(dialog, padding=14)
        container.pack(fill="both", expand=True)

        ttk.Label(
            container,
            text="필수 프로그램 다운로드 및 설치",
            font=("맑은 고딕", 14, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            container,
            text="새 PC나 처음 실행하는 환경에서 필요한 Python 및 PDF 에셋 추출 라이브러리를 확인·설치합니다.",
            font=("맑은 고딕", 10),
            foreground="#475569",
        ).pack(anchor="w", pady=(2, 12))

        # Step 1: Python
        py_frame = ttk.LabelFrame(container, text="1단계. Python (파이썬 실행기)", padding=10)
        py_frame.pack(fill="x", pady=(0, 10))

        py_ver = sys.version.split()[0]
        ttk.Label(
            py_frame,
            text=f"현재 실행 중: Python {py_ver} (설치됨 ✅) — 경로: {sys.executable}",
            font=("맑은 고딕", 10),
        ).pack(anchor="w")
        ttk.Label(
            py_frame,
            text="※ 다른 PC에 새로 설치할 때는 설치 화면 하단의 'Add python.exe to PATH'를 반드시 체크하세요.",
            foreground="#1e5f99",
            font=("맑은 고딕", 10, "bold"),
        ).pack(anchor="w", pady=(4, 8))

        ttk.Button(
            py_frame,
            text="Python 공식 다운로드 (python.org)",
            command=lambda: webbrowser.open(PYTHON_DOWNLOAD_URL),
        ).pack(anchor="w")

        # Step 2: Python packages
        pkg_frame = ttk.LabelFrame(container, text="2단계. 필수 Python 패키지 (requirements.txt)", padding=10)
        pkg_frame.pack(fill="both", expand=True)

        tree = ttk.Treeview(
            pkg_frame,
            columns=("pkg", "role", "status"),
            show="headings",
            height=4,
        )
        tree.heading("pkg", text="패키지명")
        tree.heading("role", text="용도")
        tree.heading("status", text="설치 상태")
        tree.column("pkg", width=150, anchor="w", stretch=False)
        tree.column("role", width=330, anchor="w", stretch=True)
        tree.column("status", width=180, anchor="center", stretch=False)

        tree.tag_configure("installed", background="#dcfce7", foreground="#15803d")
        tree.tag_configure("missing", background="#fee2e2", foreground="#b91c1c")
        tree.pack(fill="both", expand=True, pady=(0, 10))

        def refresh_packages() -> list[dict[str, object]]:
            for child in tree.get_children():
                tree.delete(child)
            items = self._check_prerequisites()
            for idx, item in enumerate(items):
                st = f"설치됨 ({item['version']})" if item["installed"] else "미설치"
                tag = "installed" if item["installed"] else "missing"
                tree.insert("", "end", iid=str(idx), values=(item["dist"], item["role"], st), tags=(tag,))
            return items

        def install_all_packages() -> None:
            if not REQUIREMENTS_FILE.exists():
                messagebox.showerror(
                    "파일 없음",
                    f"requirements.txt 파일을 찾을 수 없습니다:\n{REQUIREMENTS_FILE}",
                    parent=dialog,
                )
                return

            btn_install.configure(state="disabled")
            self._set_banner("running", "⏳ 필수 패키지 설치 중... (pip install -r requirements.txt)", busy=True)
            cmd = [sys.executable, "-m", "pip", "install", "-r", str(REQUIREMENTS_FILE)]

            def on_done(exit_code: int) -> None:
                if dialog.winfo_exists():
                    btn_install.configure(state="normal")
                    items = refresh_packages()
                else:
                    items = self._check_prerequisites()
                missing = [str(it["dist"]) for it in items if not it["installed"]]
                if exit_code == 0 and not missing:
                    self._set_banner("success", "✅ 필수 패키지 설치 완료! 이제 에셋 추출을 바로 사용할 수 있습니다.")
                    messagebox.showinfo(
                        "설치 완료",
                        "필수 패키지(pdfplumber, pypdfium2, pillow) 설치가 완료되었습니다!",
                        parent=dialog if dialog.winfo_exists() else self.root,
                    )
                else:
                    self._set_banner("error", "❌ 필수 패키지 설치 실패! 처리 내역을 확인해 주세요.")
                    messagebox.showerror(
                        "설치 실패",
                        "패키지 설치 중 문제가 발생했습니다. 하단 처리 내역 로그를 확인해 주세요.",
                        parent=dialog if dialog.winfo_exists() else self.root,
                    )

            self.run_async("필수 패키지 설치", cmd, allow_fail=True, callback=on_done)

        def open_requirements() -> None:
            if REQUIREMENTS_FILE.exists():
                os.startfile(REQUIREMENTS_FILE)
            else:
                messagebox.showinfo("파일 없음", f"requirements.txt가 없습니다:\n{REQUIREMENTS_FILE}", parent=dialog)

        pkg_btns = ttk.Frame(pkg_frame)
        pkg_btns.pack(fill="x")
        btn_install = ttk.Button(
            pkg_btns,
            text="필수 패키지 한 번에 설치 (pip install)",
            command=install_all_packages,
            style="DialogPrimary.TButton",
        )
        btn_install.pack(side="left")
        ttk.Button(pkg_btns, text="requirements.txt 열기", command=open_requirements).pack(side="left", padx=(8, 0))
        ttk.Button(pkg_btns, text="상태 새로고침", command=refresh_packages).pack(side="right")

        bottom = ttk.Frame(container)
        bottom.pack(fill="x", pady=(10, 0))
        ttk.Button(bottom, text="닫기", command=dialog.destroy).pack(side="right")

        refresh_packages()
        return {
            "dialog": dialog,
            "tree": tree,
            "refresh": refresh_packages,
            "btn_install": btn_install,
        }

    def open_prereq_dialog(self) -> None:
        ctx = self._build_prereq_dialog()
        dialog: Toplevel = ctx["dialog"]  # type: ignore[assignment]
        dialog.wait_window()

    # ---------- Thread-safe UI updates ----------
    def _apply_banner_now(self, kind: str, text: str, busy: bool) -> None:
        bg, fg, border = BANNER_PALETTE.get(kind, BANNER_PALETTE["idle"])
        self._banner_kind = kind
        self.status.set(text)
        self.status_banner.configure(bg=bg, highlightbackground=border)
        self.banner_label.configure(bg=bg, fg=fg)
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _set_banner(self, kind: str, text: str, busy: bool = False) -> None:
        if threading.current_thread() is threading.main_thread():
            self._apply_banner_now(kind, text, busy)
        else:
            try:
                self.root.after(0, lambda: self._apply_banner_now(kind, text, busy))
            except Exception:
                pass

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"

        def _apply() -> None:
            for btn in self._busy_buttons:
                btn.configure(state=state)

        if threading.current_thread() is threading.main_thread():
            _apply()
        else:
            try:
                self.root.after(0, _apply)
            except Exception:
                pass

    def _ui_log(self, text: str) -> None:
        def _append() -> None:
            self.log.insert("end", text + "\n")
            self.log.see("end")

        try:
            self.root.after(0, _append)
        except Exception:
            pass

    def log_line(self, text: str) -> None:
        if threading.current_thread() is threading.main_thread():
            self.log.insert("end", text + "\n")
            self.log.see("end")
            self.root.update_idletasks()
        else:
            self._ui_log(text)

    # ---------- Subjects & Selection ----------
    def _load_subjects(self) -> list[dict]:
        path = APP_DIR / "subjects.json"
        if not path.exists():
            return [
                {
                    "name": "생활과 윤리",
                    "display_name": "생활과 윤리",
                    "official_subject_name": "생활과 윤리",
                    "provider": "EBSi",
                    "exam_family": "평가원",
                    "adapter": "kice",
                    "grade": "고3",
                    "target_cd": "D300",
                    "area_ord": "5",
                    "area_name": "사회탐구",
                    "kice_area": "사회탐구",
                    "fullservice_area": "사회",
                    "subject_id": "63002",
                    "sessions": ["6월", "9월", "수능"],
                    "enabled": True,
                }
            ]
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def _subject_by_profile(self, profile_name: str) -> dict | None:
        for subject in self.subjects:
            if subject.get("name") == profile_name:
                return subject
        return None

    def _first_subject(self) -> dict:
        for subject in self.subjects:
            if subject.get("enabled", True):
                return subject
        return self.subjects[0]

    def _subject_family(self, subject: dict) -> str:
        return str(subject.get("exam_family") or "평가원")

    def _subject_grade(self, subject: dict) -> str:
        return str(subject.get("grade") or "고3")

    def _subject_display(self, subject: dict) -> str:
        return str(subject.get("display_name") or subject["name"].removeprefix("교육청 ").strip())

    def _subject_dropdown_label(self, subject: dict) -> str:
        area = subject.get("area_name")
        disp = self._subject_display(subject)
        return f"[{area}] {disp}" if area else disp

    def _family_names(self) -> list[str]:
        families = [self._subject_family(s) for s in self.subjects]
        ordered = [f for f in FAMILY_ORDER if f in families]
        ordered.extend(f for f in families if f not in ordered)
        return ordered

    def _subjects_for_scope(self, family: str, grade: str) -> list[dict]:
        return [
            s for s in self.subjects
            if self._subject_family(s) == family and self._subject_grade(s) == grade
        ]

    def _sync_family_controls(self) -> None:
        family = self.exam_family_name.get()
        if family == "평가원":
            self.grade_combo.configure(state="disabled")
            self.source_combo.configure(state="readonly")
        else:
            self.grade_combo.configure(state="readonly")
            self.source_mode_label.set(SOURCE_CODE_TO_LABEL["ebsi"])
            self.source_combo.configure(state="disabled")

    def _refresh_grade_choices(self) -> None:
        family = self.exam_family_name.get()
        available_grades = GRADE_ORDER_BY_FAMILY.get(family, ["고3"])
        self.grade_combo.configure(values=available_grades)
        if self.grade_name.get() not in available_grades:
            self.grade_name.set(available_grades[0])

    def _refresh_subject_choices(self) -> None:
        scoped = self._subjects_for_scope(self.exam_family_name.get(), self.grade_name.get())
        labels = [self._subject_dropdown_label(s) for s in scoped]
        self.subject_combo.configure(values=labels)
        if not labels:
            self.subject_label.set("")
            return
        if self.subject_label.get() not in labels:
            self.subject_label.set(labels[0])

    def _selected_subject(self) -> dict:
        family = self.exam_family_name.get()
        grade = self.grade_name.get()
        lbl = self.subject_label.get()
        scoped = self._subjects_for_scope(family, grade)
        for s in scoped:
            if self._subject_dropdown_label(s) == lbl:
                return s
        return scoped[0] if scoped else self._first_subject()

    def _default_subject_download_dir(self, subject: dict) -> Path:
        family = self._subject_family(subject)
        grade = self._subject_grade(subject)
        disp = re.sub(r'[\\/:*?"<>|]+', "_", self._subject_display(subject)).strip()
        return self.config.download_root / family / f"{grade}_{disp}"

    def _on_family_changed(self) -> None:
        self._sync_family_controls()
        self._refresh_grade_choices()
        self._refresh_subject_choices()
        self._on_subject_changed()

    def _on_grade_changed(self) -> None:
        self._refresh_subject_choices()
        self._on_subject_changed()

    def _on_subject_changed(self, log_selection: bool = True) -> None:
        subject = self._selected_subject()
        new_auto_dir = self._default_subject_download_dir(subject)
        current_dir = Path(self.download_dir.get()) if self.download_dir.get() else new_auto_dir
        if current_dir == self._last_auto_download_dir or not self.download_dir.get():
            self.download_dir.set(str(new_auto_dir))
        self._last_auto_download_dir = new_auto_dir

        sid = subject.get("subject_id") or "미정(홈페이지/풀서비스 전용)"
        self.provider_label.set(
            f"{self._subject_family(subject)} · {self._subject_grade(subject)} · {subject.get('target_cd', '')} · ID {sid}"
        )
        self.subject_note_label.set(subject.get("note", ""))
        self._clear_availability()
        self._save_settings()
        if log_selection:
            self.log_line(
                f"선택: {self._subject_family(subject)} / {self._subject_grade(subject)} / {self._subject_display(subject)}"
            )

    def _save_settings(self) -> None:
        subject = self._selected_subject()
        self.config.profile_name = str(subject.get("name", "생활과 윤리"))
        self.config.exam_family = self.exam_family_name.get()
        self.config.grade = self.grade_name.get()
        self.config.source_mode = SOURCE_LABEL_TO_CODE.get(self.source_mode_label.get(), "all")
        try:
            y0 = int(self.year_start.get())
            y1 = int(self.year_end.get())
            self.config.academic_year_start = max(2014, min(y0, y1))
            self.config.academic_year_end = min(2028, max(y0, y1))
        except Exception:
            pass
        save_config(self.config, APP_DIR / "archive_config.json")

    def set_full_year_range(self) -> None:
        self.year_start.set(2014)
        self.year_end.set(2028)
        self._save_settings()
        self.log_line("연도 범위를 2014 ~ 2028학년도로 설정했습니다.")

    def _resolve_download_dir(self) -> Path:
        raw = self.download_dir.get().strip()
        p = Path(raw) if raw else self._last_auto_download_dir
        return p if p.is_absolute() else (PROJECT_ROOT / p)

    def choose_download_dir(self) -> None:
        current = self._resolve_download_dir()
        initial = current if current.exists() else (current.parent if current.parent.exists() else PROJECT_ROOT)
        chosen = filedialog.askdirectory(title="다운로드 저장 폴더 선택", initialdir=str(initial))
        if chosen:
            self.download_dir.set(chosen)

    def open_download_dir(self) -> None:
        target = self._resolve_download_dir()
        if not target.exists():
            if messagebox.askyesno("폴더 없음", f"폴더가 아직 없습니다.\n만들고 열까요?\n\n{target}"):
                target.mkdir(parents=True, exist_ok=True)
            else:
                return
        os.startfile(target)

    def open_routes_file(self) -> None:
        routes_file = APP_DIR / "exam_routes.json"
        if routes_file.exists():
            os.startfile(routes_file)

    # ---------- Official query & download ----------
    def _subject_sessions(self, subject: dict) -> list[str]:
        family = self._subject_family(subject)
        grade = self._subject_grade(subject)
        sessions = list(subject.get("sessions") or [])
        return sessions or DEFAULT_SESSIONS_BY_KEY.get((family, grade), ["6월", "9월", "수능"])

    def _years_args(self) -> list[str]:
        try:
            y0 = max(2014, int(self.year_start.get()))
            y1 = min(2028, int(self.year_end.get()))
        except Exception:
            y0, y1 = 2020, 2028
        return academic_years(y0, y1)

    def _safe_report_stem(self) -> str:
        subject = self._selected_subject()
        return re.sub(r"[^0-9A-Za-z가-힣._-]+", "_", subject["name"]).strip("_")

    def _report_csv_path(self, prefix: str) -> Path:
        return resolve_reports_dir(self.config) / f"{prefix}_{self._safe_report_stem()}.csv"

    def _manifest_json_path(self, prefix: str) -> Path:
        return resolve_reports_dir(self.config) / f"{prefix}_{self._safe_report_stem()}.json"

    def _base_official_command(self, out_path: Path) -> list[str]:
        subject = self._selected_subject()
        family = self._subject_family(subject)
        official_name = subject.get("official_subject_name") or self._subject_display(subject)
        source_mode = SOURCE_LABEL_TO_CODE.get(self.source_mode_label.get(), "all") if family == "평가원" else "ebsi"

        cmd = [
            sys.executable,
            str(APP_DIR / "official_exam_sources.py"),
            "--academic-years",
            *self._years_args(),
            "--sessions",
            *self._subject_sessions(subject),
            f"--subject-id={subject.get('subject_id', '')}",
            "--subject-name",
            str(official_name),
            "--area-ord",
            str(subject.get("area_ord", "5")),
            "--target-cd",
            str(subject.get("target_cd", "D300")),
            "--exam-family",
            str(subject.get("adapter", "kice" if family == "평가원" else "office")),
            "--kice-area",
            str(subject.get("kice_area", subject.get("area_name", ""))),
            "--fullservice-area",
            str(subject.get("fullservice_area", "")),
            "--source-mode",
            source_mode,
            "--out",
            str(out_path),
        ]
        if self.include_missing.get():
            cmd.append("--include-missing")
        return cmd

    def _clear_availability(self) -> None:
        self.availability_rows = []
        for item in self.availability_tree.get_children():
            self.availability_tree.delete(item)

    def _load_availability(self, path: Path) -> None:
        self._clear_availability()
        if not path.exists():
            return
        with path.open("r", encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        self.availability_rows = rows
        for idx, row in enumerate(rows):
            is_avail = row.get("reachable") == "yes"
            state = "가능" if is_avail else "미발견"
            tag = ("avail" if idx % 2 == 0 else "avail_alt") if is_avail else "missing"
            self.availability_tree.insert(
                "",
                "end",
                iid=str(idx),
                values=(
                    row.get("academic_year", ""),
                    row.get("session", ""),
                    row.get("doc_group", ""),
                    row.get("source_org", ""),
                    state,
                    row.get("title", ""),
                ),
                tags=(tag,),
            )

    def _set_tree_row_state(self, iid: str, state_text: str, tag: str) -> None:
        if not self.availability_tree.exists(iid):
            return
        vals = list(self.availability_tree.item(iid, "values"))
        if len(vals) >= 5:
            vals[4] = state_text
            self.availability_tree.item(iid, values=vals, tags=(tag,))

    def _mark_rows_downloading(self, target_iids: list[str]) -> None:
        for iid in target_iids:
            self._set_tree_row_state(iid, "다운로드 중...", "downloading")

    def _apply_download_manifest(self, target_iids: list[str], manifest_path: Path, exit_code: int) -> dict[str, object]:
        manifest_exists = manifest_path.exists()
        data: dict = {}
        if manifest_exists:
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception:
                data = {}

        ok_urls = {item.get("url", "") for item in data.get("downloaded", []) if isinstance(item, dict)}
        unchanged_urls = {item.get("url", "") for item in data.get("unchanged", []) if isinstance(item, dict)}
        failed_entries = [item for item in data.get("failed", []) if isinstance(item, dict)]
        failed_urls = {item.get("url", "") for item in failed_entries}
        reasons = [str(item.get("reason", "")).strip() for item in failed_entries if item.get("reason")]

        ok_count = len(ok_urls)
        unchanged_count = len(unchanged_urls)
        failed_count = len(failed_entries)

        for iid in target_iids:
            idx = int(iid)
            url = self.availability_rows[idx].get("url", "") if 0 <= idx < len(self.availability_rows) else ""
            if url and url in ok_urls:
                self._set_tree_row_state(iid, "다운로드 완료!", "done")
            elif url and url in unchanged_urls:
                self._set_tree_row_state(iid, "다운로드 완료! (기존)", "unchanged")
            elif (url and url in failed_urls) or exit_code != 0 or not manifest_exists:
                self._set_tree_row_state(iid, "다운로드 실패", "failed")

        if exit_code != 0 or not manifest_exists:
            failed_count = max(failed_count, len(target_iids))
        return {
            "ok": ok_count,
            "unchanged": unchanged_count,
            "failed": failed_count,
            "reasons": reasons,
            "manifest_exists": manifest_exists,
        }

    def sort_availability(self, column: str) -> None:
        if not self.availability_rows:
            return
        session_order = {
            "3월": 1, "4월": 2, "5월": 3, "6월": 4, "7월": 5,
            "8월": 6, "9월": 7, "10월": 8, "11월": 9, "12월": 10, "수능": 11,
        }
        doc_order = {"문제": 1, "정답": 2, "해설": 3, "듣기": 4, "대본": 5}

        def sort_value(row: dict[str, str]):
            if column == "year":
                try:
                    return int(row.get("academic_year", "0"))
                except ValueError:
                    return 0
            if column == "session":
                return session_order.get(row.get("session", ""), 99)
            if column == "doc":
                base = row.get("doc_group", "").split("(", 1)[0]
                return (doc_order.get(base, 99), row.get("doc_group", ""))
            if column == "source":
                return row.get("source_org", "")
            if column == "state":
                return 0 if row.get("reachable") == "yes" else 1
            if column == "title":
                return row.get("title", "")
            return ""

        reverse = not self.sort_reverse.get(column, False)
        self.sort_reverse[column] = reverse
        indexed = list(enumerate(self.availability_rows))
        indexed.sort(key=lambda item: (sort_value(item[1]), item[0]), reverse=reverse)
        for pos, (idx, _row) in enumerate(indexed):
            self.availability_tree.move(str(idx), "", pos)

    def check_availability(self) -> None:
        self._save_settings()
        out_path = self._report_csv_path("availability")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.unlink(missing_ok=True)
        self._set_banner("running", "⏳ 목록 조회 중... (잠시만 기다려 주세요)", busy=True)

        def after(exit_code: int) -> None:
            if exit_code != 0 or not out_path.exists():
                self._set_banner("error", "❌ 목록 조회 실패! (처리 내역을 확인해 주세요)")
                messagebox.showerror("목록 조회 실패", "공식 시험 목록 조회 중 오류가 발생했습니다.\n처리 내역을 확인해 주세요.")
                return
            self._load_availability(out_path)
            avail = sum(1 for r in self.availability_rows if r.get("reachable") == "yes")
            self.log_line(f"목록 갱신: {avail}/{len(self.availability_rows)}개 다운로드 가능")
            self._set_banner("success", f"✅ 목록 조회 완료! ({avail}개 다운로드 가능)")

        self.run_async("목록 조회", self._base_official_command(out_path), allow_fail=True, callback=after)

    def select_all_available(self) -> None:
        iids = [str(i) for i, r in enumerate(self.availability_rows) if r.get("reachable") == "yes"]
        self.availability_tree.selection_set(iids)

    def clear_availability_selection(self) -> None:
        self.availability_tree.selection_remove(self.availability_tree.selection())

    def download_selected(self) -> None:
        selected = list(self.availability_tree.selection())
        if not selected:
            messagebox.showinfo("선택 필요", "표에서 다운로드할 항목을 선택해 주세요.")
            return

        target_iids: list[str] = []
        keys: list[str] = []
        for iid in selected:
            row = self.availability_rows[int(iid)]
            if row.get("reachable") != "yes":
                continue
            target_iids.append(iid)
            keys.append(f"{row['academic_year']}|{row['session']}|{row['doc_group']}|{row['source_org']}")

        if not keys:
            messagebox.showinfo("다운로드 불가", "선택한 항목 중 다운로드 가능한 항목이 없습니다.")
            return

        target_dir = self._resolve_download_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = self._report_csv_path("selected_download_sources")
        manifest_path = self._manifest_json_path("selected_download_manifest")
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.unlink(missing_ok=True)

        self._mark_rows_downloading(target_iids)
        self._set_banner("running", f"⏳ 다운로드 중... ({len(keys)}개 항목 처리 중)", busy=True)

        command = [
            *self._base_official_command(out_path),
            "--only-keys",
            *keys,
            "--download-dir",
            str(target_dir),
            "--legacy-dir",
            str(target_dir / "legacy"),
            "--archive-existing",
            "changed",
            "--manifest",
            str(manifest_path),
            "--download",
        ]

        def after(exit_code: int) -> None:
            summary = self._apply_download_manifest(target_iids, manifest_path, exit_code)
            ok_cnt = int(summary["ok"])
            unchanged_cnt = int(summary["unchanged"])
            failed_cnt = int(summary["failed"])
            reasons: list[str] = list(summary["reasons"])  # type: ignore[arg-type]

            if exit_code != 0 or not summary["manifest_exists"] or (failed_cnt > 0 and (ok_cnt + unchanged_cnt) == 0):
                self._set_banner("error", f"❌ 다운로드 실패! (실패 {failed_cnt}개 — 처리 내역을 확인하세요)")
                detail = f"\n\n사유: {reasons[0]}" if reasons else ""
                messagebox.showerror(
                    "다운로드 실패",
                    f"선택한 파일 다운로드에 실패했습니다. (실패 {failed_cnt}개){detail}",
                )
            elif failed_cnt > 0:
                self._set_banner(
                    "warning",
                    f"⚠ 일부 다운로드 실패 (완료 {ok_cnt + unchanged_cnt}개 / 실패 {failed_cnt}개)",
                )
                detail = f"\n\n사유: {reasons[0]}" if reasons else ""
                messagebox.showwarning(
                    "일부 다운로드 실패",
                    f"일부 파일만 다운로드되었습니다.\n완료: {ok_cnt + unchanged_cnt}개 / 실패: {failed_cnt}개{detail}",
                )
            else:
                self._set_banner(
                    "success",
                    f"✅ 다운로드 완료! (신규 {ok_cnt}개, 기존 유지 {unchanged_cnt}개)",
                )
                messagebox.showinfo(
                    "다운로드 완료!",
                    f"다운로드가 완료되었습니다.\n신규 저장: {ok_cnt}개 / 기존 파일 유지: {unchanged_cnt}개\n\n저장 폴더: {target_dir}",
                )

        self.run_async("선택 다운로드", command, allow_fail=True, callback=after)

    # ---------- Asset Extraction ----------
    def _discover_pdfs_for_extraction(self, root_dir: Path) -> list[dict[str, object]]:
        if not root_dir.exists():
            return []
        items: list[dict[str, object]] = []
        for pdf in sorted(root_dir.rglob("*.pdf"), key=lambda p: p.as_posix()):
            if not pdf.is_file():
                continue
            if any("_assets" in part or part == "legacy" for part in pdf.parts):
                continue
            try:
                rel_parent = pdf.parent.relative_to(root_dir)
                exam_group = " · ".join(rel_parent.parts) if rel_parent.parts else "(현재 폴더)"
            except ValueError:
                exam_group = str(pdf.parent)
            safe_stem = re.sub(r'[\\/:*?"<>|]+', "_", pdf.stem).strip(" .") or "output"
            is_done = (pdf.parent / f"{safe_stem}_assets" / "assets_index.json").exists()
            try:
                size_text = _format_file_size(pdf.stat().st_size)
            except OSError:
                size_text = "-"
            items.append(
                {
                    "path": pdf,
                    "exam_group": exam_group,
                    "filename": pdf.name,
                    "size_text": size_text,
                    "is_done": is_done,
                    "status_text": "추출 완료" if is_done else "미추출",
                }
            )
        return items

    def _build_extraction_dialog(self, items: list[dict[str, object]]) -> dict[str, object]:
        dialog = Toplevel(self.root)
        dialog.title("에셋 추출 대상 PDF 선택")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry("980x620")
        dialog.minsize(800, 480)
        self._apply_window_icon(dialog)

        container = ttk.Frame(dialog, padding=14)
        container.pack(fill="both", expand=True)

        ttk.Label(
            container,
            text="에셋 추출할 시험지 선택",
            font=("맑은 고딕", 14, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            container,
            text="행을 클릭하거나 스페이스바를 눌러 추출할 시험지를 체크(☑)하세요. 스캔본은 OCR 불가로 표시됩니다.",
            font=("맑은 고딕", 10),
            foreground="#475569",
        ).pack(anchor="w", pady=(2, 10))

        # Search & quick-selection toolbar
        toolbar = ttk.Frame(container)
        toolbar.pack(fill="x", pady=(0, 8))

        ttk.Label(toolbar, text="검색:").pack(side="left")
        search_var = StringVar(value="")
        search_entry = ttk.Entry(toolbar, textvariable=search_var, font=("맑은 고딕", 11), width=26)
        search_entry.pack(side="left", padx=(6, 12))

        count_var = StringVar(value="")
        ttk.Label(toolbar, textvariable=count_var, font=("맑은 고딕", 11, "bold"), foreground="#1d4ed8").pack(
            side="left", padx=(0, 10)
        )

        btn_unextracted = ttk.Button(toolbar, text="미추출만 선택")
        btn_unextracted.pack(side="right")
        btn_clear_all = ttk.Button(toolbar, text="전체 해제")
        btn_clear_all.pack(side="right", padx=(0, 6))
        btn_select_all = ttk.Button(toolbar, text="전체 선택")
        btn_select_all.pack(side="right", padx=(0, 6))

        # Treeview with scrollbars
        tree_wrap = ttk.Frame(container)
        tree_wrap.pack(fill="both", expand=True)

        tree = ttk.Treeview(
            tree_wrap,
            columns=("check", "group", "filename", "size", "status"),
            show="headings",
            selectmode="extended",
            height=13,
        )
        for col, text, width, anchor, stretch in [
            ("check", "선택", 65, "center", False),
            ("group", "연도 / 회차", 210, "w", False),
            ("filename", "시험지 파일명", 460, "w", True),
            ("size", "크기", 90, "center", False),
            ("status", "추출 상태", 105, "center", False),
        ]:
            tree.heading(col, text=text)
            tree.column(col, width=width, anchor=anchor, stretch=stretch)

        tree.tag_configure("checked", background="#e0f2fe", foreground="#0f172a")
        tree.tag_configure("checked_done", background="#dcfce7", foreground="#14532d")
        tree.tag_configure("unchecked", background="#ffffff", foreground="#64748b")
        tree.tag_configure("unchecked_alt", background="#f8fafc", foreground="#64748b")

        yscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=tree.yview)
        xscroll = ttk.Scrollbar(tree_wrap, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        tree_wrap.rowconfigure(0, weight=1)
        tree_wrap.columnconfigure(0, weight=1)

        # Bottom controls
        bottom = ttk.Frame(container)
        bottom.pack(fill="x", pady=(10, 0))

        overwrite_var = BooleanVar(value=False)
        ttk.Checkbutton(bottom, text="기존 추출 결과 덮어쓰기", variable=overwrite_var).pack(anchor="w")
        ttk.Label(
            bottom,
            text=AI_ANALYSIS_HINT,
            foreground="#1e5f99",
            font=("맑은 고딕", 10, "bold"),
        ).pack(anchor="w", pady=(2, 8))

        btn_row = ttk.Frame(bottom)
        btn_row.pack(fill="x")
        confirm_var = StringVar(value="")
        btn_confirm = ttk.Button(btn_row, textvariable=confirm_var, style="DialogPrimary.TButton")
        btn_cancel = ttk.Button(btn_row, text="취소", command=dialog.destroy)
        btn_confirm.pack(side="right")
        btn_cancel.pack(side="right", padx=(0, 8))

        checked = [not bool(item.get("is_done")) for item in items]
        if not any(checked):
            checked = [True for _ in items]

        chosen: list[Path] = []

        def row_tag(idx: int, vis_pos: int) -> str:
            if checked[idx]:
                return "checked_done" if items[idx].get("is_done") else "checked"
            return "unchecked" if vis_pos % 2 == 0 else "unchecked_alt"

        def update_counts() -> None:
            sel_cnt = sum(1 for flag in checked if flag)
            count_var.set(f"선택됨: {sel_cnt} / {len(items)}개")
            confirm_var.set(f"선택한 {sel_cnt}개 추출 실행")
            btn_confirm.configure(state="normal" if sel_cnt > 0 else "disabled")

        def refresh_tree() -> None:
            query = search_var.get().strip().lower()
            for child in tree.get_children():
                tree.delete(child)
            vis_pos = 0
            for idx, item in enumerate(items):
                haystack = f"{item['exam_group']} {item['filename']} {item['status_text']}".lower()
                if query and query not in haystack:
                    continue
                mark = "☑" if checked[idx] else "☐"
                tree.insert(
                    "",
                    "end",
                    iid=str(idx),
                    values=(mark, item["exam_group"], item["filename"], item["size_text"], item["status_text"]),
                    tags=(row_tag(idx, vis_pos),),
                )
                vis_pos += 1
            update_counts()

        def sync_row_visual(idx: int) -> None:
            iid = str(idx)
            if not tree.exists(iid):
                return
            item = items[idx]
            mark = "☑" if checked[idx] else "☐"
            vis_pos = tree.index(iid)
            tree.item(
                iid,
                values=(mark, item["exam_group"], item["filename"], item["size_text"], item["status_text"]),
                tags=(row_tag(idx, vis_pos),),
            )

        def toggle_index(idx: int) -> None:
            checked[idx] = not checked[idx]
            sync_row_visual(idx)
            update_counts()

        def on_tree_click(event) -> str | None:
            region = tree.identify("region", event.x, event.y)
            if region not in {"cell", "tree"}:
                return None
            iid = tree.identify_row(event.y)
            if not iid:
                return None
            toggle_index(int(iid))
            tree.selection_set(iid)
            tree.focus(iid)
            return "break"

        def on_space(_event) -> str:
            targets = list(tree.selection())
            if not targets and tree.focus():
                targets = [tree.focus()]
            for iid in targets:
                toggle_index(int(iid))
            return "break"

        def select_all() -> None:
            for idx in range(len(checked)):
                checked[idx] = True
                sync_row_visual(idx)
            update_counts()

        def clear_all() -> None:
            for idx in range(len(checked)):
                checked[idx] = False
                sync_row_visual(idx)
            update_counts()

        def select_unextracted() -> None:
            for idx, item in enumerate(items):
                checked[idx] = not bool(item.get("is_done"))
                sync_row_visual(idx)
            update_counts()

        def confirm(_event=None) -> None:
            picked = [Path(items[idx]["path"]) for idx, flag in enumerate(checked) if flag]
            if not picked:
                messagebox.showinfo("선택 필요", "에셋을 추출할 PDF를 하나 이상 선택해 주세요.", parent=dialog)
                return
            chosen.extend(picked)
            dialog.destroy()

        tree.bind("<Button-1>", on_tree_click)
        tree.bind("<space>", on_space)
        dialog.bind("<Return>", confirm)
        search_var.trace_add("write", lambda *_args: refresh_tree())

        btn_select_all.configure(command=select_all)
        btn_clear_all.configure(command=clear_all)
        btn_unextracted.configure(command=select_unextracted)
        btn_confirm.configure(command=confirm)

        refresh_tree()

        return {
            "dialog": dialog,
            "tree": tree,
            "search_var": search_var,
            "count_var": count_var,
            "overwrite_var": overwrite_var,
            "checked": checked,
            "chosen": chosen,
            "toggle_index": toggle_index,
            "select_all": select_all,
            "clear_all": clear_all,
            "select_unextracted": select_unextracted,
        }

    def _choose_pdfs_for_extraction(self, items: list[dict[str, object]]) -> tuple[list[Path], bool]:
        ctx = self._build_extraction_dialog(items)
        dialog: Toplevel = ctx["dialog"]  # type: ignore[assignment]
        overwrite_var: BooleanVar = ctx["overwrite_var"]  # type: ignore[assignment]
        chosen: list[Path] = ctx["chosen"]  # type: ignore[assignment]
        dialog.wait_window()
        return chosen, overwrite_var.get()

    def extract_assets(self) -> None:
        missing = [str(p["dist"]) for p in self._check_prerequisites() if not p["installed"]]
        if missing:
            if messagebox.askyesno(
                "필수 패키지 설치 필요",
                f"에셋 추출에 필요한 패키지가 아직 설치되지 않았습니다:\n{', '.join(missing)}\n\n지금 [필수 프로그램 다운로드] 창을 열어 설치할까요?",
            ):
                self.open_prereq_dialog()
            return

        root_dir = self._resolve_download_dir()
        items = self._discover_pdfs_for_extraction(root_dir)
        if not items:
            messagebox.showinfo(
                "추출할 PDF 없음",
                f"저장 폴더에 PDF가 없습니다:\n{root_dir}\n\n먼저 목록 조회 후 선택 다운로드를 실행해 주세요.",
            )
            return

        selected_pdfs, overwrite = self._choose_pdfs_for_extraction(items)
        if not selected_pdfs:
            return

        report_path = self._manifest_json_path("asset_extract_report")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.unlink(missing_ok=True)

        self._set_banner("running", f"⏳ 에셋 추출 중... ({len(selected_pdfs)}개 PDF 처리 중)", busy=True)
        command = [sys.executable, str(APP_DIR / "asset_extractor.py"), "--input"]
        command.extend(str(p) for p in selected_pdfs)
        if overwrite:
            command.append("--overwrite")
        command.extend(["--report", str(report_path)])

        def after(exit_code: int) -> None:
            results: list[dict] = []
            if report_path.exists():
                try:
                    results = json.loads(report_path.read_text(encoding="utf-8"))
                except Exception:
                    results = []

            ok_cnt = sum(1 for r in results if r.get("status") == "ok")
            unext_cnt = sum(1 for r in results if r.get("status") == "unextractable_ocr_required")
            skip_cnt = sum(1 for r in results if r.get("status") == "skipped")
            err_cnt = sum(1 for r in results if r.get("status") == "error")

            if exit_code != 0 or err_cnt > 0:
                self._set_banner("error", f"❌ 에셋 추출 실패! (오류 {err_cnt}개 — 처리 내역을 확인하세요)")
                messagebox.showerror("에셋 추출 실패", "에셋 추출 중 오류가 발생했습니다.\n처리 내역을 확인해 주세요.")
            elif ok_cnt == 0 and unext_cnt > 0:
                self._set_banner("warning", f"⚠ 추출 불가 (스캔본/OCR 필요 {unext_cnt}개)")
                messagebox.showinfo(
                    "추출 불가 (스캔본/OCR 필요)",
                    f"선택한 PDF {unext_cnt}개는 스캔본이라 텍스트 추출이 불가능합니다.\n(OCR 필요 — 불완전한 산출물을 생성하지 않았습니다.)",
                )
            else:
                self._set_banner(
                    "success",
                    f"✅ 에셋 추출 완료! (완료 {ok_cnt}개 / 추출 불가 {unext_cnt}개 / 건너뜀 {skip_cnt}개)",
                )
                messagebox.showinfo(
                    "에셋 추출 완료!",
                    f"에셋 추출이 완료되었습니다.\n완료: {ok_cnt}개 | 추출 불가(OCR 필요): {unext_cnt}개 | 건너뜀: {skip_cnt}개\n\n{AI_ANALYSIS_HINT}",
                )

        self.run_async("에셋 추출", command, allow_fail=True, callback=after)

    # ---------- Utilities & Subprocess Runner ----------
    def env_check(self) -> None:
        self._set_banner("running", "⏳ 환경 점검 실행 중...", busy=True)

        def after(exit_code: int) -> None:
            if exit_code == 0:
                self._set_banner("success", "✅ 환경 점검 완료! 모든 항목이 정상입니다.")
            else:
                self._set_banner("error", "❌ 환경 점검에서 실패 항목이 발견되었습니다. 처리 내역을 확인하세요.")

        self.run_async("환경 점검", [sys.executable, str(APP_DIR / "app_env_check.py")], allow_fail=True, callback=after)

    def run_async(self, title: str, command: list[str], allow_fail: bool = False, callback=None) -> None:
        self._save_settings()
        self._set_busy(True)
        thread = threading.Thread(
            target=self._run_command_worker,
            args=(title, command, allow_fail, callback),
            daemon=True,
        )
        thread.start()

    def _run_command_worker(self, title: str, command: list[str], allow_fail: bool, callback) -> None:
        self._ui_log("")
        self._ui_log(f"> {title}")
        self._ui_log(" ".join(f'"{part}"' if " " in part else part for part in command))
        exit_code = -1
        try:
            process = subprocess.Popen(
                command,
                cwd=PROJECT_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            )
            assert process.stdout is not None
            for line in process.stdout:
                self._ui_log(line.rstrip())
            exit_code = process.wait()
            if callback is None:
                if exit_code == 0 or allow_fail:
                    self._set_banner("success", f"✅ 완료: {title}")
                else:
                    self._set_banner("error", f"❌ 오류: {title} (코드 {exit_code})")
        except Exception as exc:
            self._ui_log(f"{type(exc).__name__}: {exc}")
            if callback is None:
                self._set_banner("error", f"❌ 오류: {title}")
        finally:
            def _finish() -> None:
                self._set_busy(False)
                if callback is not None:
                    callback(exit_code)

            try:
                self.root.after(0, _finish)
            except Exception:
                pass


def main() -> None:
    root = Tk()
    try:
        root.call("tk", "scaling", 1.15)
    except Exception:
        pass
    app = ArchiveApp(root)
    app.log_line("EBS 딸깍 다운로더 2.0 준비 완료.")
    root.mainloop()


if __name__ == "__main__":
    main()
