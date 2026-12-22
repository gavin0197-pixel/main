"""tkinter GUI: MDF/MF4 → CSV, CSV/TXT/TDMS → MF4."""

from __future__ import annotations

import queue
import threading
import traceback
import tkinter as tk
from tkinter import font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import matplotlib
import matplotlib.colors

matplotlib.use("TkAgg")
from matplotlib import font_manager  # noqa: E402
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.gridspec import GridSpec  # noqa: E402
from matplotlib.ticker import LinearLocator  # noqa: E402

from . import APP_NAME, __version__, core  # noqa: E402

CHECK_ON, CHECK_OFF = "☑", "☐"
DIV_AUTO = "자동"
HILITE = "#1f6fd1"
CURSOR_COLOR = "#2c3e50"
CURSOR_HINT = "그래프를 클릭하면 그 시각의 채널별 값이 여기에 나옵니다 (끌어서 이동)"
CURSOR_COLS = 2  # 한 줄에 채널 몇 개 (상태 신호 글자가 길어 2개)
PLOT_SPLIT = "Y축별로 위아래로 나누기"
PLOT_OVERLAY = "한 그래프에 겹치기 (Y축 왼쪽·오른쪽)"
AXIS_COLORS = ("#1f4e9c", "#b03a2e", "#1e7b34", "#7d3c98", "#b9770e")
# 상태 신호 띠: 값마다 같은 색 (밝은 색이라 글자가 잘 보임)
STATE_COLORS = ("#cfe3f7", "#ffd8a8", "#d3f0d0", "#f7c6c6", "#e3d5f2", "#fff2a8", "#d0eeee", "#f2d0e4",
                "#dcdcdc", "#e8dcc8")
STATE_KEY = "state"  # 그래프 높이 비율에서 상태 띠 칸의 키
# 겹쳐 그리기에서 Y2~Y5 축 위치: (쪽, 그래프 가장자리에서 떨어진 정도)
OVERLAY_SPINES = {2: ("right", 1.0), 3: ("left", -0.16), 4: ("right", 1.16), 5: ("left", -0.32)}


def _setup_fonts() -> None:
    names = {f.name for f in font_manager.fontManager.ttflist}
    for cand in ("Malgun Gothic", "AppleGothic", "NanumGothic", "Noto Sans CJK KR", "Noto Sans KR"):
        if cand in names:
            matplotlib.rcParams["font.family"] = cand
            break
    matplotlib.rcParams["axes.unicode_minus"] = False


def _hms(sec: float) -> str:
    sec = max(0.0, sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h >= 1:
        return f"{int(h)}시간 {int(m)}분 {s:.0f}초"
    if m >= 1:
        return f"{int(m)}분 {s:.1f}초"
    return f"{s:.3g}초"


def _float(s: str) -> float | None:
    s = s.strip().replace(",", ".")
    if not s:
        return None
    return float(s)


class Worker:
    """백그라운드 작업 + 진행률을 메인 스레드로 전달."""

    def __init__(self, root: tk.Misc):
        self.root = root
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.cancelled = False
        self._poll()

    def _poll(self) -> None:
        try:
            while True:
                kind, a, b = self.q.get_nowait()
                if kind == "progress":
                    a(*b)
                elif kind == "done":
                    self.busy = False
                    a(b)
                elif kind == "error":
                    self.busy = False
                    a(b)
        except queue.Empty:
            pass
        self.root.after(50, self._poll)

    def run(self, func, on_done, on_error, on_progress=None) -> bool:
        if self.busy:
            messagebox.showinfo(APP_NAME, "다른 작업이 진행 중입니다. 끝난 뒤 다시 시도하세요.")
            return False
        self.busy = True
        self.cancelled = False

        def progress(frac: float, msg: str) -> None:
            if on_progress:
                self.q.put(("progress", on_progress, (frac, msg)))

        def target() -> None:
            try:
                res = func(progress)
                self.q.put(("done", on_done, res))
            except Exception as e:  # noqa: BLE001
                self.q.put(("error", on_error, (e, traceback.format_exc())))

        threading.Thread(target=target, daemon=True).start()
        return True


# ═════════════════════════════════════════════════════════════════════
#  탭 1: MDF/MF4 → CSV
# ═════════════════════════════════════════════════════════════════════


class MdfToCsvTab(ttk.Frame):
    def __init__(self, master, app: "App"):
        super().__init__(master, padding=6)
        self.app = app
        self.worker = Worker(self)
        self.mdf = None
        self.info: core.MdfInfo | None = None
        self.lock = threading.Lock()
        self.extract: dict[str, bool] = {}
        self.preview: dict[str, bool] = {}
        self.by_iid: dict[str, core.ChannelInfo] = {}
        self.cache: dict[str, tuple] = {}
        self.yaxis: dict[str, int] = {}
        self._build()

    # ── 화면 구성 ──
    def _build(self) -> None:
        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Label(top, text="MDF/MF4 파일:").pack(side="left")
        self.path_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.path_var).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(top, text="열기...", command=self.browse).pack(side="left")
        infof = ttk.LabelFrame(self, text="원본 파일 정보", padding=(8, 2))
        infof.pack(fill="x", pady=(4, 4))
        self.info_vars: dict[str, tk.StringVar] = {}
        fields = [("크기", "size"), ("형식", "version"), ("측정 시작", "start"),
                  ("기록 시간", "duration"), ("채널", "channels"), ("샘플 간격", "rates")]
        for n, (label, key) in enumerate(fields):
            r, c = divmod(n, 3)
            ttk.Label(infof, text=label + ":", foreground="#666").grid(row=r, column=c * 2, sticky="w", padx=(0, 4))
            v = self.info_vars[key] = tk.StringVar(value="-")
            ttk.Label(infof, textvariable=v).grid(row=r, column=c * 2 + 1, sticky="w", padx=(0, 24))
        infof.columnconfigure(5, weight=1)
        self.info_vars["size"].set("파일을 열면 정보와 채널 목록이 나옵니다.")

        pane = ttk.PanedWindow(self, orient="horizontal")
        pane.pack(fill="both", expand=True)

        # 왼쪽: 채널 목록
        left = ttk.Frame(pane)
        pane.add(left, weight=2)
        srow = ttk.Frame(left)
        srow.pack(fill="x")
        ttk.Label(srow, text="검색:").pack(side="left")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self.fill_tree())
        ttk.Entry(srow, textvariable=self.search_var).pack(side="left", fill="x", expand=True, padx=4)

        cols = ("x", "p", "y", "name", "unit", "group", "samples", "rate")
        tf = ttk.Frame(left)
        tf.pack(fill="both", expand=True, pady=4)
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="extended")
        heads = {"x": "추출", "p": "미리보기", "y": "Y축", "name": "채널", "unit": "단위", "group": "그룹",
                 "samples": "샘플 수", "rate": "샘플 간격"}
        widths = {"x": 44, "p": 64, "y": 40, "name": 200, "unit": 60, "group": 44, "samples": 80, "rate": 112}
        for c in cols:
            self.tree.heading(c, text=heads[c])
            self.tree.column(c, width=widths[c], anchor="w" if c in ("name", "unit") else "center",
                             stretch=c == "name")
        self.tree.heading("x", text="추출", command=lambda: self.toggle_all_visible("x"))
        self.tree.heading("p", text="미리보기", command=lambda: self.toggle_all_visible("p"))
        vs = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="left", fill="y")
        self.tree.bind("<Button-1>", self.on_tree_click)
        self.tree.tag_configure("checked", background="#eef5ff")
        self.tree.bind("<space>", lambda e: self.toggle_selected("x"))
        self.tree.bind("<Return>", lambda e: self.toggle_selected("p"))

        brow = ttk.Frame(left)
        brow.pack(fill="x")
        ttk.Button(brow, text="선택 행 추출 ☑/☐ (Space)", command=lambda: self.toggle_selected("x")).pack(side="left")
        ttk.Button(brow, text="선택 행 미리보기 (Enter)", command=lambda: self.toggle_selected("p")).pack(side="left", padx=4)
        ttk.Button(brow, text="미리보기 모두 끄기", command=self.clear_preview).pack(side="left")
        brow2 = ttk.Frame(left)
        brow2.pack(fill="x", pady=(4, 0))
        ttk.Label(brow2, text="선택 행 Y축:").pack(side="left")
        self.axis_btns = []
        for a in range(1, core.MAX_Y_AXES + 1):
            b = ttk.Button(brow2, text=f"Y{a}", width=4, command=lambda a=a: self.set_selected_axis(a))
            b.pack(side="left", padx=1)
            self.axis_btns.append(b)
        ttk.Label(left, text="체크 칸을 클릭하면 켜고 끕니다. 머리글(추출/미리보기)을 누르면 보이는 채널 전체를 켜고 끕니다. "
                             "Y축 칸을 누르면 Y1→Y2→… 순서로 바뀝니다 (처음엔 단위가 같은 채널끼리 같은 축).",
                  foreground="#666", wraplength=520).pack(fill="x", pady=(4, 0))

        # 오른쪽: 그래프
        right = ttk.Frame(pane)
        pane.add(right, weight=3)
        prow = ttk.Frame(right)
        prow.pack(fill="x")
        ttk.Label(prow, text="그래프:").pack(side="left")
        self.plot_mode = tk.StringVar(value=PLOT_SPLIT)
        cb = ttk.Combobox(prow, textvariable=self.plot_mode, state="readonly", width=30,
                          values=[PLOT_SPLIT, PLOT_OVERLAY])
        cb.pack(side="left", padx=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self._draw())
        ttk.Label(prow, text="Y축 개수:").pack(side="left", padx=(8, 2))
        self.n_axes_var = tk.IntVar(value=core.DEFAULT_Y_AXES)
        sp = ttk.Spinbox(prow, from_=1, to=core.MAX_Y_AXES, width=3, textvariable=self.n_axes_var,
                         state="readonly", command=self.set_n_axes)
        sp.pack(side="left")
        ttk.Button(prow, text="높이 같게", command=self.reset_panel_heights).pack(side="left", padx=(8, 0))
        self.plot_msg = tk.StringVar()
        ttk.Label(prow, textvariable=self.plot_msg, foreground="#666").pack(side="left", padx=8)
        self.fig = Figure(figsize=(6, 4), dpi=96)
        self.canvas = FigureCanvasTkAgg(self.fig, master=right)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        tb = self.toolbar = NavigationToolbar2Tk(self.canvas, right, pack_toolbar=False)
        tb.update()
        # 위아래로 나눈 그래프 사이 경계를 끌어서 높이 조절
        self.panel_ratio: dict[int, float] = {}
        self._split_axes: list = []
        self._split_nos: list[int] = []
        self._drag = None
        self.canvas.mpl_connect("button_press_event", self._on_press)
        self.canvas.mpl_connect("motion_notify_event", self._on_motion)
        self.canvas.mpl_connect("button_release_event", self._on_release)
        self.full: dict[str, tuple] = {}       # 커서 값 계산용 원본 데이터 (그래프는 축소본)
        self.texts: dict[str, dict] = {}       # 상태 신호: 숫자 → 글자
        self.cursor_t: float | None = None
        self._cursor_artists: list = []
        self._cursor_drag = False
        self._plotted: list[tuple[str, object, str]] = []  # (채널, 축, 색)
        tb.pack(side="bottom", fill="x", before=self.canvas.get_tk_widget())
        # 아래 띠: [추출 설정 | 커서 + Y축 범위] — 그래프가 오른쪽 위 공간을 모두 쓰도록 커서·Y 범위는 아래로
        bottom = ttk.Frame(self)
        bottom.pack(fill="x", pady=(6, 0), side="bottom", before=pane)  # 창이 작아도 저장 버튼이 보이도록 먼저 배치
        self.bottom = bottom
        side = ttk.Frame(bottom)
        side.pack(side="right", fill="both", expand=True, padx=(8, 0))
        # 커서 값 섹션: 그래프 바로 아래, 테두리로 구분하고 글씨를 크게
        base = tkfont.nametofont("TkDefaultFont")
        size = abs(int(base.cget("size"))) or 9
        self.f_cur = base.copy()
        self.f_cur.configure(size=size + 2)
        self.f_cur_b = base.copy()
        self.f_cur_b.configure(size=size + 3, weight="bold")
        cborder = tk.Frame(side, bg=CURSOR_COLOR, padx=2, pady=2)
        cborder.pack(fill="x", pady=(6, 4))
        cf = ttk.Frame(cborder, padding=(8, 4))
        cf.pack(fill="x")
        head = ttk.Frame(cf)
        head.pack(fill="x")
        ttk.Label(head, text="커서", font=self.f_cur_b, foreground=CURSOR_COLOR).pack(side="left")
        self.cursor_var = tk.StringVar()
        ttk.Label(head, textvariable=self.cursor_var, font=self.f_cur_b).pack(side="left", padx=(12, 0))
        ttk.Button(head, text="커서 지우기", command=self.clear_cursor).pack(side="right")
        self.cursor_body = ttk.Frame(cf)
        self.cursor_body.pack(fill="x", pady=(2, 0))
        self._cursor_cells: dict[str, tk.StringVar] = {}
        self._cursor_keys: tuple = ()
        yf = ttk.LabelFrame(side, text="Y축 범위 / 눈금 칸 수", padding=(6, 2))
        yf.pack(fill="x")
        self.ylim_vars: list[tuple[tk.StringVar, tk.StringVar]] = []
        self.yname_vars: list[tk.StringVar] = []
        # Y축 범위 칸: 두 개씩 나란히 (5개여도 그래프가 작아지지 않게)
        self.ylim_rows = []
        self.ydiv_vars: list[tk.StringVar] = []
        for a in range(core.MAX_Y_AXES):
            cell = ttk.Frame(yf)
            self.ylim_rows.append(cell)
            ttk.Label(cell, text=f"Y{a + 1}:", foreground=AXIS_COLORS[a], width=3).pack(side="left")
            lo, hi = tk.StringVar(), tk.StringVar()
            for var, w in ((lo, "최소"), (hi, "최대")):
                e = ttk.Entry(cell, textvariable=var, width=7)
                e.pack(side="left", padx=1)
                e.bind("<Return>", lambda ev: self._draw())
                e.bind("<FocusOut>", lambda ev: self._draw())
                if w == "최소":
                    ttk.Label(cell, text="~").pack(side="left")
            ttk.Button(cell, text="자동", width=4,
                       command=lambda lo=lo, hi=hi: (lo.set(""), hi.set(""), self._draw())).pack(side="left", padx=2)
            ttk.Label(cell, text="칸").pack(side="left")
            dv = tk.StringVar(value=DIV_AUTO)
            dcb = ttk.Combobox(cell, textvariable=dv, width=4, state="readonly",
                               values=[DIV_AUTO] + [str(n) for n in range(1, 21)])
            dcb.pack(side="left", padx=(1, 14))
            dcb.bind("<<ComboboxSelected>>", lambda ev: self._draw())
            self.ydiv_vars.append(dv)
            self.ylim_vars.append((lo, hi))
            self.yname_vars.append(tk.StringVar())
        # 확대한 범위를 칸에 채우는 버튼은 그래프 툴바 오른쪽에
        self.ylim_fill_btn = ttk.Button(tb, text="현재 Y 범위를 칸에 채우기", command=self.ylim_from_plot)
        self.ylim_fill_btn.pack(side="right", padx=4)
        self._axes_by_no: dict[int, object] = {}
        self._show_axis_controls()
        self.redraw()

        # 아래 왼쪽: 옵션
        opt = ttk.LabelFrame(self.bottom, text="추출 설정", padding=6)
        opt.pack(side="left", fill="y")

        r1 = ttk.Frame(opt)
        r1.pack(fill="x")
        ttk.Label(r1, text="시간 범위 [s]:").pack(side="left")
        self.t0_var, self.t1_var = tk.StringVar(), tk.StringVar()
        ttk.Entry(r1, textvariable=self.t0_var, width=12).pack(side="left", padx=2)
        ttk.Label(r1, text="~").pack(side="left")
        ttk.Entry(r1, textvariable=self.t1_var, width=12).pack(side="left", padx=2)
        ttk.Button(r1, text="전체", command=self.full_range).pack(side="left", padx=2)
        ttk.Button(r1, text="그래프 현재 보기 범위 사용", command=self.range_from_plot).pack(side="left", padx=2)
        for v in (self.t0_var, self.t1_var):
            v.trace_add("write", lambda *_: (self.update_estimate(), self.redraw_light()))

        r1b = ttk.Frame(opt)
        r1b.pack(fill="x", pady=(4, 0))
        ttk.Label(r1b, text="시간축:").pack(side="left")
        self.tmode_var = tk.StringVar(value="orig")
        ttk.Radiobutton(r1b, text="원본 시간", value="orig", variable=self.tmode_var).pack(side="left")
        ttk.Radiobutton(r1b, text="첫 행 = 0 s", value="zero", variable=self.tmode_var).pack(side="left", padx=(8, 0))
        ttk.Radiobutton(r1b, text="직접 오프셋: 시간 −", value="manual", variable=self.tmode_var).pack(side="left", padx=(8, 2))
        self.toff_var = tk.StringVar(value="0")
        ttk.Entry(r1b, textvariable=self.toff_var, width=10).pack(side="left")
        ttk.Label(r1b, text="s").pack(side="left", padx=(2, 16))
        self.toff_var.trace_add("write", lambda *_: (self.tmode_var.set("manual"), self.update_estimate()))
        self.tmode_var.trace_add("write", lambda *_: self.update_estimate())
        self.trim_var = tk.BooleanVar(value=False)
        r1c = ttk.Frame(opt)
        r1c.pack(fill="x", pady=(2, 0))
        ttk.Checkbutton(r1c, text="값 없는 앞/뒤 구간 잘라내기 (체크한 채널 모두에 값이 있는 구간만)",
                        variable=self.trim_var, command=lambda: (self.update_estimate(), self.redraw_light())
                        ).pack(side="left")
        self.time_note = tk.StringVar()
        ttk.Label(opt, textvariable=self.time_note, foreground="#666").pack(fill="x", padx=(20, 0))

        # 샘플 간격은 파란 테두리로 따로 묶어 눈에 띄게
        outer = tk.Frame(opt, bg=HILITE, padx=2, pady=2)  # 파란 테두리
        outer.pack(fill="x", pady=(6, 6))
        rate_box = ttk.Frame(outer, padding=(8, 4))
        rate_box.pack(fill="x")
        ttk.Label(rate_box, text="샘플 간격 (CSV 용량 줄이기)", foreground=HILITE,
                  font=("TkDefaultFont", 10, "bold")).pack(anchor="w")
        r2 = ttk.Frame(rate_box)
        r2.pack(fill="x", pady=(2, 2))
        self.orig_rate_var = tk.StringVar(value="원본 -")
        ttk.Label(r2, textvariable=self.orig_rate_var, foreground="#06c").pack(side="left", padx=(2, 10))
        self.rate_mode = tk.StringVar(value="orig")
        ttk.Radiobutton(r2, text="원본 그대로", value="orig", variable=self.rate_mode,
                        command=self.update_estimate).pack(side="left")
        ttk.Radiobutton(r2, text="간격 늘려서 저장 (용량 줄이기)", value="resample", variable=self.rate_mode,
                        command=self.update_estimate).pack(side="left", padx=(8, 2))
        self.rate_var = tk.StringVar(value="")
        self.rate_cb = ttk.Combobox(r2, textvariable=self.rate_var, width=10)
        self.rate_cb.pack(side="left")
        self.rate_cb.bind("<FocusOut>", lambda e: self._snap_rate())
        self.rate_cb.bind("<Return>", lambda e: self._snap_rate())
        ttk.Label(r2, text="(예: 5 ms, 0.1 s)", foreground="#666").pack(side="left", padx=2)
        self.rate_note = tk.StringVar()
        r2b = ttk.Frame(rate_box)
        r2b.pack(fill="x", pady=(0, 2))
        self.rate_note_lbl = ttk.Label(r2b, textvariable=self.rate_note, foreground="#666")
        self.rate_note_lbl.pack(side="left")
        self._rate_suspend = False
        self.rate_var.trace_add("write", self._on_rate_typed)

        r3 = ttk.Frame(opt)
        r3.pack(fill="x")
        ttk.Label(r3, text="머리글:").pack(side="left")
        self.header_var = tk.StringVar(value="이름 [단위]")
        ttk.Combobox(r3, textvariable=self.header_var, state="readonly", width=16,
                     values=["이름 [단위]", "이름만", "1행 이름 + 2행 단위"]).pack(side="left", padx=(2, 10))
        ttk.Label(r3, text="구분자:").pack(side="left")
        self.delim_var = tk.StringVar(value="쉼표 ,")
        ttk.Combobox(r3, textvariable=self.delim_var, state="readonly", width=10,
                     values=["쉼표 ,", "세미콜론 ;", "탭"]).pack(side="left", padx=(2, 10))
        ttk.Label(r3, text="소수점:").pack(side="left")
        self.dec_var = tk.StringVar(value=".")
        ttk.Combobox(r3, textvariable=self.dec_var, state="readonly", width=4, values=[".", ","]).pack(side="left", padx=2)
        self.enum_text_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt, text="상태 신호는 글자 열도 추가 (이름_text)", variable=self.enum_text_var
                        ).pack(anchor="w", pady=(4, 0))
        self.est_var = tk.StringVar()

        r4 = ttk.Frame(opt)
        r4.pack(fill="x", pady=(6, 0))
        self.export_btn = ttk.Button(r4, text="CSV로 저장...", command=self.export)
        self.export_btn.pack(side="left")
        self.pbar = ttk.Progressbar(r4, maximum=1.0, length=260)
        self.pbar.pack(side="left", padx=8)
        ttk.Label(r4, textvariable=self.est_var, foreground="#0a5").pack(side="left")
        self.status = tk.StringVar()
        ttk.Label(opt, textvariable=self.status).pack(fill="x")

    # ── 파일 열기 ──
    def browse(self) -> None:
        p = filedialog.askopenfilename(
            title="MDF/MF4 파일 열기",
            filetypes=[("MDF 파일", "*.mf4 *.MF4 *.mdf *.MDF *.dat *.DAT"), ("모든 파일", "*.*")],
        )
        if p:
            self.load(p)

    def load(self, path: str) -> None:
        self.path_var.set(path)
        self.status.set("여는 중...")

        def job(progress):
            with self.lock:
                if self.mdf is not None:
                    try:
                        self.mdf.close()
                    except Exception:
                        pass
                    self.mdf = None
                mdf = core.open_mdf(path)
                return mdf, core.scan_mdf(mdf, path, progress)

        def done(res):
            self.mdf, self.info = res
            self.cache.clear()
            self.full.clear()
            self.texts.clear()
            self.cursor_t = None
            self.by_iid = {f"{c.group}:{c.index}": c for c in self.info.channels}
            self.extract = {k: False for k in self.by_iid}
            self.preview = {k: False for k in self.by_iid}
            self.yaxis = {}
            self.show_info()
            self.rate_mode.set("orig")
            self.full_range()
            self.fill_tree()
            self.redraw()
            self.pbar["value"] = 0
            self.status.set("열기 완료")

        self.worker.run(job, done, self._error, self._progress)

    def show_info(self) -> None:
        i = self.info
        v = self.info_vars
        v["size"].set(f"{core.human_size(i.file_size)}  ({i.path.name})")
        v["version"].set(f"MDF {i.version}")
        v["start"].set(i.start_time.split(".")[0] if i.start_time else "-")
        v["duration"].set(f"{_hms(i.duration)}  ({i.t_start:g} ~ {i.t_end:g} s)")
        v["channels"].set(f"{len(i.channels)}개 (채널 그룹 {len(i.groups)}개)")
        by_rate: dict[float, int] = {}
        for g in i.groups:
            if g.n_channels and g.samples and g.rate > 0:
                by_rate[g.rate] = by_rate.get(g.rate, 0) + g.n_channels
        rates = sorted(by_rate.items(), key=lambda kv: -kv[0])  # 간격 짧은 순
        v["rates"].set(", ".join(f"{core.fmt_rate_interval(r)} ({n}채널)" for r, n in rates) or "-")

    def _progress(self, frac: float, msg: str) -> None:
        self.pbar["value"] = frac
        self.status.set(msg)

    def _error(self, err) -> None:
        e, tb = err
        self.pbar["value"] = 0
        if isinstance(e, InterruptedError):
            self.status.set("취소됨")
            return
        self.status.set(f"오류: {e}")
        messagebox.showerror(APP_NAME, f"{e}\n\n{tb[-1500:]}")

    # ── 채널 목록 ──
    def _sorted_iids(self, iids) -> list[str]:
        """추출/미리보기가 체크된 채널을 맨 위로 (그 안에서는 파일 순서)."""
        order = {k: n for n, k in enumerate(self.by_iid)}
        return sorted(iids, key=lambda k: (not (self.extract.get(k) or self.preview.get(k)), order[k]))

    def fill_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        if not self.info:
            return
        q = self.search_var.get().strip().lower()
        for iid in self._sorted_iids(self.by_iid):
            c = self.by_iid[iid]
            if q and q not in c.name.lower() and q not in c.unit.lower() and q not in c.comment.lower():
                continue
            self.tree.insert("", "end", iid=iid, values=self._row(iid), tags=self._tags(iid))

    def _tags(self, iid: str):
        return ("checked",) if (self.extract.get(iid) or self.preview.get(iid)) else ()

    def _reorder(self) -> None:
        """체크 상태가 바뀌면 순서만 다시 맞춤 (선택·스크롤 유지)."""
        for n, iid in enumerate(self._sorted_iids(self.tree.get_children())):
            self.tree.move(iid, "", n)

    def _row(self, iid: str):
        c = self.by_iid[iid]
        return (
            CHECK_ON if self.extract[iid] else CHECK_OFF,
            CHECK_ON if self.preview[iid] else CHECK_OFF,
            ("상태" if iid in self.texts else f"Y{self.yaxis[iid]}") if self.preview[iid] and iid in self.yaxis else "",
            c.name, c.unit, c.group, f"{c.samples:,}", core.fmt_rate_interval(c.rate),
        )

    def _refresh_rows(self, iids) -> None:
        for iid in iids:
            if self.tree.exists(iid):
                self.tree.item(iid, values=self._row(iid), tags=self._tags(iid))
        self._reorder()

    def on_tree_click(self, ev) -> str | None:
        if self.tree.identify_region(ev.x, ev.y) != "cell":
            return None
        iid = self.tree.identify_row(ev.y)
        col = self.tree.identify_column(ev.x)
        if not iid or col not in ("#1", "#2", "#3"):
            return None
        if col == "#3":  # Y축 칸: Y1 → Y2 → Y3 → Y1 (미리보기 중인 채널만, 상태 신호는 상태 띠 고정)
            if not self.preview[iid] or iid in self.texts:
                return "break"
            self.yaxis[iid] = self.yaxis.get(iid, 1) % self.n_axes() + 1
            self._refresh_rows([iid])
            self._draw()
            return "break"
        target = self.extract if col == "#1" else self.preview
        target[iid] = not target[iid]
        if col == "#2":
            self._assign_axes([iid])
        self._refresh_rows([iid])
        if col == "#1":
            self.update_estimate()
        else:
            self.redraw()
        return "break"

    def toggle_selected(self, which: str) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        target = self.extract if which == "x" else self.preview
        new = not all(target[i] for i in sel)
        for i in sel:
            target[i] = new
        if which == "p":
            self._assign_axes(sel)
        self._refresh_rows(sel)
        self.update_estimate() if which == "x" else self.redraw()

    def toggle_all_visible(self, which: str) -> None:
        vis = self.tree.get_children()
        if not vis:
            return
        target = self.extract if which == "x" else self.preview
        if which == "p" and len(vis) > 20 and not all(target[i] for i in vis):
            if not messagebox.askyesno(APP_NAME, f"채널 {len(vis)}개를 모두 그립니다. 계속할까요?"):
                return
        new = not all(target[i] for i in vis)
        for i in vis:
            target[i] = new
        if which == "p":
            self._assign_axes(vis)
        self._refresh_rows(vis)
        self.update_estimate() if which == "x" else self.redraw()

    def _assign_axes(self, iids) -> None:
        """새로 미리보기를 켠 채널을 단위가 같은 채널의 Y축에, 없으면 비어 있는 축에 배정."""
        for iid in iids:
            if not self.preview[iid]:
                continue
            others = {k: self.yaxis[k] for k, v in self.preview.items() if v and k != iid and k in self.yaxis}
            self.yaxis[iid] = core.pick_axis(self.by_iid[iid].unit,
                                             {k: (self.by_iid[k].unit, a) for k, a in others.items()},
                                             self.n_axes())

    def n_axes(self) -> int:
        try:
            return max(1, min(core.MAX_Y_AXES, int(self.n_axes_var.get())))
        except (tk.TclError, ValueError):
            return core.DEFAULT_Y_AXES

    def _show_axis_controls(self) -> None:
        """사용할 Y축 개수만큼만 버튼·범위 칸을 보이기 (범위 칸은 한 줄에 두 개)."""
        n = self.n_axes()
        for a, (btn, cell) in enumerate(zip(self.axis_btns, self.ylim_rows), start=1):
            if a <= n:
                btn.pack(side="left", padx=1)
                cell.grid(row=(a - 1) // 2, column=(a - 1) % 2, sticky="w")
            else:
                btn.pack_forget()
                cell.grid_remove()

    def set_n_axes(self) -> None:
        """Y축 개수를 줄이면 넘치는 축의 채널은 마지막 축으로 옮김."""
        n = self.n_axes()
        moved = [k for k, a in self.yaxis.items() if a > n]
        for k in moved:
            self.yaxis[k] = n
        self._show_axis_controls()
        self._refresh_rows(moved)
        self._draw()
    def set_selected_axis(self, axis: int) -> None:
        sel = [i for i in self.tree.selection() if self.preview.get(i)]
        for i in sel:
            self.yaxis[i] = axis
        self._refresh_rows(sel)
        self._draw()

    def clear_preview(self) -> None:
        for k in self.preview:
            self.preview[k] = False
        self._refresh_rows(list(self.preview))
        self.redraw()

    # ── 시간 범위 / 추정 ──
    def full_range(self) -> None:
        if self.info:
            self.t0_var.set(f"{self.info.t_start:g}")
            self.t1_var.set(f"{self.info.t_end:g}")

    def range_from_plot(self) -> None:
        if not self.fig.axes:
            return
        lo, hi = self.fig.axes[0].get_xlim()
        if self.info:
            lo, hi = max(lo, self.info.t_start), min(hi, self.info.t_end)
        self.t0_var.set(f"{lo:.6g}")
        self.t1_var.set(f"{hi:.6g}")

    def get_time_offset(self) -> float:
        if self.tmode_var.get() != "manual":
            return 0.0
        v = _float(self.toff_var.get())
        return v or 0.0

    def get_range(self) -> tuple[float | None, float | None]:
        return _float(self.t0_var.get()), _float(self.t1_var.get())

    def rate_limit(self) -> float:
        """원본 샘플레이트: 체크한 채널 중 가장 높은 값 (체크한 채널이 없으면 파일 전체)."""
        if not self.info:
            return 0.0
        return core.max_rate(self.selected_channels() or self.info.channels)

    def _on_rate_typed(self, *_):
        if self._rate_suspend:
            return
        self.rate_mode.set("resample")
        self.update_estimate()

    def _set_rate_text(self, text: str) -> None:
        self._rate_suspend = True
        self.rate_var.set(text)
        self._rate_suspend = False

    def _snap_rate(self) -> None:
        """원본보다 짧거나 같은 간격이 입력되면 고를 수 있는 가장 짧은 간격으로 바꿈."""
        limit = self.rate_limit()
        dt = core.parse_interval(self.rate_var.get())
        choices = core.interval_choices(limit)
        if choices and (dt is None or dt <= 0 or dt * limit <= 1 + 1e-9):
            self._set_rate_text(core.fmt_interval(choices[0]))
            self.update_estimate()
        elif dt:
            self._set_rate_text(core.fmt_interval(dt))  # '5' → '5 ms' 처럼 정리

    def get_rate(self) -> float | None:
        """선택한 샘플 간격을 샘플레이트[Hz]로 (원본 그대로면 None)."""
        if self.rate_mode.get() != "resample":
            return None
        dt = core.parse_interval(self.rate_var.get())
        if dt is None or dt <= 0:
            raise ValueError("샘플 간격을 '5 ms', '0.1 s'처럼 입력하세요 (단위 없으면 ms)")
        limit = self.rate_limit()
        if limit > 0 and dt * limit <= 1 + 1e-9:
            raise ValueError(f"샘플 간격은 원본({core.fmt_rate_interval(limit)})보다 긴 값만 고를 수 있습니다.")
        return 1.0 / dt

    def update_rate_choices(self) -> None:
        limit = self.rate_limit()
        choices = core.interval_choices(limit)
        self.rate_cb.configure(values=[core.fmt_interval(c) for c in choices])
        sel = self.selected_channels()
        self.orig_rate_var.set(
            f"원본 {core.fmt_rate_interval(limit)}" + (" (체크한 채널 중 가장 짧은 간격)" if sel and
                                                    len({c.rate for c in sel}) > 1 else "")
        )
        dt = core.parse_interval(self.rate_var.get())
        if choices and (dt is None or dt * limit <= 1 + 1e-9) and self.rate_mode.get() != "resample":
            # 기본값: 원본 간격의 10배에 가장 가까운 후보
            best = min(choices, key=lambda c: abs(c * limit - 10))
            self._set_rate_text(core.fmt_interval(best))

    def selected_channels(self) -> list[core.ChannelInfo]:
        return [self.by_iid[k] for k, v in self.extract.items() if v]

    def update_estimate(self) -> None:
        self.update_rate_choices()
        chs = self.selected_channels()
        self.rate_note.set("")
        if not self.info or not chs:
            self.est_var.set("추출할 채널을 체크하세요" if self.info else "")
            return
        try:
            t0, t1 = self.get_range()
            t0 = self.info.t_start if t0 is None else t0
            t1 = self.info.t_end if t1 is None else t1
            toff = self.get_time_offset()
        except ValueError:
            self.est_var.set("시간 범위/오프셋을 확인하세요")
            return
        rng = core.effective_range(chs, t0, t1, self.trim_var.get())
        if rng is None:
            self.time_note.set("⚠ 체크한 채널 모두에 값이 있는 구간이 없습니다" if self.trim_var.get() else "")
            self.est_var.set("")
            return
        t0, t1 = rng
        mode = self.tmode_var.get()
        shift = t0 if mode == "zero" else (toff if mode == "manual" else 0.0)
        self.time_note.set(
            f"저장 구간: 원본 {t0:g} ~ {t1:g} s"
            + (f"  →  CSV 시간 {t0 - shift:g} ~ {t1 - shift:g} s" if shift else "")
        )
        try:
            rate = self.get_rate()
        except ValueError as e:
            self.rate_note.set(str(e))
            self.rate_note_lbl.configure(foreground="#c00")
            self.est_var.set("")
            return
        rows = core.estimate_rows(chs, t0, t1, rate)
        size = core.estimate_csv_bytes(rows, len(chs))
        if rate:
            limit = self.rate_limit()
            self.rate_note_lbl.configure(foreground="#666")
            slow = sorted({c.rate for c in chs if 0 < c.rate < rate * (1 - 1e-9)}, reverse=True)
            self.rate_note.set(f"원본 간격의 {limit / rate:.3g}배 → 행 수 약 1/{limit / rate:.3g}"
                               "  (실수 채널은 선형 보간, 정수 채널은 직전 값)"
                               + (f"  ※ 간격 {', '.join(core.fmt_rate_interval(r) for r in slow)}인 채널은 값이 반복/보간됨"
                                  if slow else ""))
            orig = core.estimate_csv_bytes(core.estimate_rows(chs, t0, t1, None), len(chs))
            saved = f" (원본 그대로면 약 {core.human_size(orig)})"
        else:
            saved = ""
        warn = "  ⚠ 크다! 샘플 간격을 늘려 보세요" if size > 500 * 1024**2 or rows > 1_048_000 else ""
        self.est_var.set(f"채널 {len(chs)}개 · 약 {rows:,}행 · 약 {core.human_size(size)}{saved}{warn}")

    # ── 그래프 ──
    def redraw_light(self) -> None:
        # 시간 범위 표시만 바뀐 경우: 캐시로 바로 다시 그림
        if any(self.preview.values()):
            self._draw()

    def redraw(self) -> None:
        if not self.info:
            self._draw()
            return
        need = [k for k, v in self.preview.items() if v and k not in self.cache]
        if not need:
            self._draw()
            return
        self.plot_msg.set(f"{len(need)}개 채널 읽는 중...")

        def job(progress):
            out = {}
            with self.lock:
                for n, k in enumerate(need):
                    progress(n / len(need), f"미리보기 읽는 중: {self.by_iid[k].name}")
                    try:
                        r = core.load_channel(self.mdf, self.by_iid[k])
                    except Exception as e:  # noqa: BLE001
                        out[k] = ("error", str(e))
                        continue
                    if r is None:
                        out[k] = ("error", "값으로 그릴 수 없는 채널")
                        continue
                    self.full[k] = (r.t, r.values)
                    if r.kind == "enum":
                        self.texts[k] = r.texts or {}
                        out[k] = ("enum", core.segments(r.t, r.values))
                    else:
                        out[k] = core.envelope(r.t, r.values)
            return out

        def done(out):
            self.cache.update(out)
            self._refresh_rows([k for k in out if k in self.texts])
            self.pbar["value"] = 0
            self.status.set("")
            self._draw()

        if not self.worker.run(job, done, self._error, self._progress):
            self.plot_msg.set("")

    # ── 그래프 높이 드래그 ──
    def reset_panel_heights(self) -> None:
        self.panel_ratio.clear()
        self._draw()

    def _boundary_at(self, y_px: float) -> int | None:
        """마우스 y(픽셀)가 i번째와 i+1번째 그래프 사이 경계 근처면 i."""
        axes = self._split_axes
        if len(axes) < 2:
            return None
        h = self.fig.bbox.height
        for i in range(len(axes) - 1):
            upper = axes[i].get_position().y0 * h
            lower = axes[i + 1].get_position().y1 * h
            if lower - 6 <= y_px <= upper + 6:
                return i
        return None

    def _toolbar_busy(self) -> bool:
        return bool(getattr(self.toolbar, "mode", ""))

    def _on_press(self, ev) -> None:
        if ev.button != 1 or self._toolbar_busy():
            return
        i = self._boundary_at(ev.y)
        if i is not None:
            self._drag = i
            return
        if ev.inaxes is not None and ev.xdata is not None and self._plotted:
            self._cursor_drag = True
            self.set_cursor(ev.xdata)

    def _on_motion(self, ev) -> None:
        widget = self.canvas.get_tk_widget()
        if self._cursor_drag:
            if ev.xdata is not None:
                self.set_cursor(ev.xdata)
            return
        if self._drag is None:
            if not self._toolbar_busy():
                near = self._boundary_at(ev.y) is not None
                widget.configure(cursor="sb_v_double_arrow" if near else "")
            return
        i = self._drag
        a, b = self._split_axes[i], self._split_axes[i + 1]
        h = self.fig.bbox.height
        top, bottom = a.get_position().y1 * h, b.get_position().y0 * h
        if top - bottom < 40:
            return
        # 두 그래프 높이의 합은 그대로, 경계 위치만 마우스를 따라감 (각 그래프 최소 10%)
        frac = min(0.9, max(0.1, (top - ev.y) / (top - bottom)))
        n_a, n_b = self._split_nos[i], self._split_nos[i + 1]
        dr = getattr(self, "_default_ratio", {})
        total = self.panel_ratio.get(n_a, dr.get(n_a, 1.0)) + self.panel_ratio.get(n_b, dr.get(n_b, 1.0))
        self.panel_ratio[n_a] = total * frac
        self.panel_ratio[n_b] = total * (1 - frac)
        self._gs.set_height_ratios([self.panel_ratio.get(no, dr.get(no, 1.0)) for no in self._split_nos])
        for ax, spec in zip(self._split_axes, self._gs):
            ax.set_subplotspec(spec)
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def _on_release(self, ev) -> None:
        self._drag = None
        self._cursor_drag = False

    # ── 커서 ──
    def set_cursor(self, t: float) -> None:
        self.cursor_t = float(t)
        self._draw_cursor()

    def clear_cursor(self) -> None:
        self.cursor_t = None
        self._draw_cursor()

    def cursor_values(self) -> list[tuple[str, float | None, str]]:
        """커서 시각의 (채널 이름, 값, 단위) — 그래프의 축소본이 아닌 원본 데이터 기준."""
        out = []
        for k, _ax, _c in self._plotted:
            c = self.by_iid[k]
            v = core.value_at(*self.full[k], self.cursor_t) if k in self.full else None
            out.append((c.name, v, c.unit))
        return out

    def _draw_cursor(self) -> None:
        for a in self._cursor_artists:
            try:
                a.remove()
            except (ValueError, NotImplementedError):
                pass
        self._cursor_artists = []
        if self.cursor_t is None or not self._plotted:
            self.cursor_var.set("")
            self._build_cursor_cells(None)
            self.canvas.draw_idle()
            return
        t = self.cursor_t
        for ax in getattr(self, "_x_axes", []):
            self._cursor_artists.append(ax.axvline(t, color="#222", lw=0.9, ls="--", zorder=5))
        vals = self.cursor_values()
        for (k, ax, color), (_n, v, _u) in zip(self._plotted, vals):
            if v is not None and k not in self.texts:
                (m,) = ax.plot([t], [v], "o", ms=5, color=color, mec="white", mew=0.8, zorder=6)
                self._cursor_artists.append(m)
        self.cursor_var.set(f"t = {t:.6g} s")
        self._build_cursor_cells(self._plotted)
        for (k, _ax, _c), (_n, v, u) in zip(self._plotted, vals):
            if v is None:
                text = "- (데이터 없음)"
            elif k in self.texts:
                label = self.texts[k].get(int(v), "")
                text = f"{int(v)} ({label})" if label else f"{int(v)}"
            else:
                text = f"{core.fmt_value(v)} {u}".rstrip()
            self._cursor_cells[k].set(text)
        self.canvas.draw_idle()

    def _build_cursor_cells(self, plotted) -> None:
        """채널마다 [색 ■] 이름  값 단위 칸. 채널 구성이 바뀔 때만 다시 만듦 (끌 때는 값만 바꿈)."""
        keys = tuple((k, c) for k, _ax, c in plotted) if plotted else ()
        if keys == self._cursor_keys and keys:
            return
        self._cursor_keys = keys
        for w in self.cursor_body.winfo_children():
            w.destroy()
        self._cursor_cells = {}
        if not keys:
            ttk.Label(self.cursor_body, text=CURSOR_HINT, foreground="#666").grid(row=0, column=0, sticky="w")
            return
        for n, (k, color) in enumerate(keys):
            r, c = divmod(n, CURSOR_COLS)
            cell = ttk.Frame(self.cursor_body)
            cell.grid(row=r, column=c, sticky="w", padx=(0, 22), pady=1)
            tk.Label(cell, text="■", fg=matplotlib.colors.to_hex(color), font=self.f_cur_b).pack(side="left")
            ttk.Label(cell, text=self.by_iid[k].name + ":", font=self.f_cur).pack(side="left", padx=(2, 4))
            v = tk.StringVar()
            ttk.Label(cell, textvariable=v, font=self.f_cur_b).pack(side="left")
            self._cursor_cells[k] = v

    def ylim_from_plot(self) -> None:
        """툴바로 확대한 뒤 누르면 각 Y축의 현재 범위를 칸에 채움."""
        for no, ax in self._axes_by_no.items():
            lo, hi = ax.get_ylim()
            self.ylim_vars[no - 1][0].set(f"{lo:.6g}")
            self.ylim_vars[no - 1][1].set(f"{hi:.6g}")

    def _ylim(self, no: int) -> tuple[float | None, float | None]:
        lo_v, hi_v = self.ylim_vars[no - 1]
        try:
            return _float(lo_v.get()), _float(hi_v.get())
        except ValueError:
            return None, None

    def _draw(self) -> None:
        self.fig.clear()
        self._plotted = []
        self._cursor_artists = []
        self._axes_by_no = {}
        keys = [k for k, v in self.preview.items() if v] if self.info else []
        for nv in getattr(self, "yname_vars", []):
            nv.set("")
        if not keys:
            ax = self.fig.add_subplot(111)
            ax.text(0.5, 0.5, "미리보기 칸을 체크하면 여기에 그려집니다", ha="center", va="center",
                    transform=ax.transAxes, color="#888")
            ax.set_xticks([])
            ax.set_yticks([])
            self.plot_msg.set("")
            self._x_axes = []
            self._draw_cursor()
            return
        for k in keys:
            if k not in self.yaxis:
                self._assign_axes([k])
        # 상태 신호(값→글자)는 Y축 그룹과 따로 맨 아래 상태 띠에
        state_keys = [k for k in keys if isinstance(self.cache.get(k), tuple) and isinstance(self.cache[k][0], str)
                      and self.cache[k][0] == "enum"]
        num_keys = [k for k in keys if k not in state_keys]
        groups: dict[int, list[str]] = {}
        for k in num_keys:
            groups.setdefault(self.yaxis[k], []).append(k)
        nos = sorted(groups)
        overlay = self.plot_mode.get() == PLOT_OVERLAY or len(nos) <= 1

        # 칸 나누기: [숫자 그래프(겹치기면 1칸, 나누기면 Y축마다)] + [상태 띠]
        rows = ([nos[0]] if overlay else list(nos)) if nos else []
        if state_keys:
            rows.append(STATE_KEY)
        default_ratio = {STATE_KEY: min(1.6, 0.3 + 0.25 * len(state_keys)) if nos else 1.0}
        gs = GridSpec(len(rows), 1, figure=self.fig,
                      height_ratios=[self.panel_ratio.get(r, default_ratio.get(r, 1.0)) for r in rows])
        self._gs = gs
        self._default_ratio = default_ratio
        row_axes = []
        first = None
        for i, _r in enumerate(rows):
            ax = self.fig.add_subplot(gs[i], sharex=first)
            first = first or ax
            row_axes.append(ax)
        state_ax = row_axes[-1] if state_keys else None

        if not nos:
            x_axes = []
        elif overlay:
            host = row_axes[0]
            self._axes_by_no[nos[0]] = host
            for n, no in enumerate(nos[1:], start=2):
                tw = host.twinx()
                side, pos = OVERLAY_SPINES[n]
                if side == "left":  # 왼쪽에 추가 축: 눈금·이름을 왼쪽으로
                    tw.yaxis.set_ticks_position("left")
                    tw.yaxis.set_label_position("left")
                    tw.spines["left"].set_visible(True)
                    tw.spines["right"].set_visible(False)
                tw.spines[side].set_position(("axes", pos))
                self._axes_by_no[no] = tw
            x_axes = [host]
        else:
            for no, ax in zip(nos, row_axes):
                self._axes_by_no[no] = ax
            x_axes = list(self._axes_by_no.values())
        if state_ax is not None:
            x_axes = x_axes + [state_ax]

        errs = []
        handles = []
        color_i = 0
        palette = matplotlib.rcParams["axes.prop_cycle"].by_key()["color"]
        for no in nos:
            ax = self._axes_by_no[no]
            units = []
            for k in groups[no]:
                c = self.by_iid[k]
                data = self.cache.get(k)
                if data is None:
                    continue
                if isinstance(data[0], str):
                    errs.append(f"{c.name}: {data[1]}")
                    continue
                color = palette[color_i % len(palette)]
                (ln,) = ax.plot(data[0], data[1], lw=0.8, label=f"{c.label}  (Y{no})", color=color)
                self._plotted.append((k, ax, color))
                color_i += 1
                handles.append(ln)
                if c.unit and c.unit not in units:
                    units.append(c.unit)
            ax.set_ylabel(f"Y{no}" + (f" [{', '.join(units)}]" if units else ""), color=AXIS_COLORS[no - 1], fontsize=8)
            ax.tick_params(axis="y", labelsize=7, colors=AXIS_COLORS[no - 1])
            lo, hi = self._ylim(no)
            if lo is not None or hi is not None:
                cur = ax.get_ylim()
                ax.set_ylim(lo if lo is not None else cur[0], hi if hi is not None else cur[1])
            div = self.ydiv_vars[no - 1].get()
            if div != DIV_AUTO:
                # 칸 N개 = 눈금 N+1개를 범위에 똑같은 간격으로 (겹쳐 그리기에서 같은 칸 수면 격자가 맞음)
                ax.yaxis.set_major_locator(LinearLocator(int(div) + 1))
            names = ", ".join(self.by_iid[k].name for k in groups[no])
            self.yname_vars[no - 1].set(names if len(names) < 60 else names[:57] + "...")
            if not overlay:
                ax.legend(fontsize=7, loc="upper right")
                ax.grid(True, alpha=0.3)

        if state_ax is not None:
            for k in state_keys:
                self._plotted.append((k, state_ax, "#444444"))
            self._draw_states(state_ax, state_keys)

        rng = self._shade_range(keys)
        if rng:
            for ax in x_axes:
                ax.axvspan(rng[0], rng[1], color="#ffcc00", alpha=0.18, lw=0, zorder=0)
        if nos and overlay:
            host = self._axes_by_no[nos[0]]
            host.grid(True, alpha=0.3)
            # 범례는 맨 위 축에 (다른 축의 선이 범례를 가리지 않게)
            self._axes_by_no[nos[-1]].legend(handles=handles, fontsize=7, loc="upper right", framealpha=0.9)
        for ax in row_axes[:-1]:
            ax.tick_params(labelbottom=False)
        row_axes[-1].set_xlabel("시간 [s]")
        self.fig.tight_layout()
        if len(rows) > 1:
            self._split_axes, self._split_nos = row_axes, rows
        else:
            self._split_axes, self._split_nos = [], []
        self._x_axes = x_axes
        msg = f"{len(keys)}개 채널, Y축 {len(nos)}개"
        if state_keys:
            msg += f", 상태 신호 {len(state_keys)}개"
        self.plot_msg.set(("그릴 수 없음: " + "; ".join(errs)) if errs else msg + " (노란 영역 = 저장 구간)")
        self._draw_cursor()

    def _draw_states(self, ax, keys) -> None:
        """상태 신호마다 가로 띠 한 줄: 구간을 값별 색으로 칠하고, 보이는 폭이 넉넉한 구간에 상태 글자."""
        self._state_lanes = []
        for row, k in enumerate(keys):
            segs = self.cache[k][1]
            by_val: dict[int, list] = {}
            for a, b, v in segs:
                by_val.setdefault(v, []).append((a, max(b - a, 0.0)))
            order = sorted(self.texts.get(k, {}) or by_val)
            for v, spans in by_val.items():
                ci = order.index(v) if v in order else len(order) + abs(v)
                ax.broken_barh(spans, (row - 0.36, 0.72), facecolors=STATE_COLORS[ci % len(STATE_COLORS)],
                               edgecolors="#666", linewidth=0.5, zorder=2)
            self._state_lanes.append((row, k, segs))
        ax.set_ylim(len(keys) - 0.5, -0.5)  # 첫 채널이 위
        ax.set_yticks(range(len(keys)))
        ax.set_yticklabels([self.by_iid[k].name for k in keys], fontsize=7)
        ax.tick_params(axis="y", length=0)
        ax.grid(True, axis="x", alpha=0.3)
        if not self._axes_by_no and keys:  # 상태 신호만 있을 때 x 범위
            lo = min(s[0][0] for _r, _k, s in self._state_lanes if s) if any(s for *_x, s in self._state_lanes) else 0
            hi = max(s[-1][1] for _r, _k, s in self._state_lanes if s) if any(s for *_x, s in self._state_lanes) else 1
            ax.set_xlim(lo, hi if hi > lo else lo + 1)
        self._state_ax = ax
        self._state_texts = []
        self._label_states(ax)
        ax.callbacks.connect("xlim_changed", self._label_states)

    def _label_states(self, ax) -> None:
        """확대/이동할 때마다 보이는 구간의 글자를 다시 붙임 (좁은 구간은 생략, 줄마다 최대 150개)."""
        if ax is not getattr(self, "_state_ax", None):
            return
        for t in self._state_texts:
            try:
                t.remove()
            except (ValueError, NotImplementedError):
                pass
        self._state_texts = []
        x0, x1 = ax.get_xlim()
        width = max(x1 - x0, 1e-12)
        px = max(ax.get_window_extent().width, 1.0)
        for row, k, segs in self._state_lanes:
            texts = self.texts.get(k, {})
            n = 0
            for a, b, v in segs:
                if b < x0 or a > x1:
                    continue
                vis_a, vis_b = max(a, x0), min(b, x1)
                label = texts.get(v, str(v))
                # 글자 폭(대략 글자당 6 px)보다 구간이 넓을 때만
                if (vis_b - vis_a) / width * px < len(label) * 6 + 8:
                    continue
                self._state_texts.append(ax.text((vis_a + vis_b) / 2, row, label, ha="center", va="center",
                                                 fontsize=7, clip_on=True, zorder=3))
                n += 1
                if n >= 150:
                    break

    def _shade_range(self, preview_keys) -> tuple[float, float] | None:
        """추출(저장) 구간 — 전체가 아니면 노랗게 표시."""
        if not self.info:
            return None
        try:
            t0, t1 = self.get_range()
        except ValueError:
            return None
        t0 = self.info.t_start if t0 is None else t0
        t1 = self.info.t_end if t1 is None else t1
        chs = self.selected_channels()
        rng = core.effective_range(chs, t0, t1, self.trim_var.get()) if chs else (t0, t1)
        if rng is None or (rng[0] <= self.info.t_start and rng[1] >= self.info.t_end):
            return None
        return rng

    # ── 저장 ──
    def export(self) -> None:
        if not self.info:
            messagebox.showinfo(APP_NAME, "먼저 MDF/MF4 파일을 여세요.")
            return
        chs = self.selected_channels()
        if not chs:
            messagebox.showinfo(APP_NAME, "추출할 채널을 체크하세요.")
            return
        try:
            t0, t1 = self.get_range()
            rate = self.get_rate()
        except ValueError as e:
            messagebox.showerror(APP_NAME, str(e))
            return
        delim = {"쉼표 ,": ",", "세미콜론 ;": ";", "탭": "\t"}[self.delim_var.get()]
        dec = self.dec_var.get()
        if dec == delim:
            messagebox.showerror(APP_NAME, "구분자가 쉼표면 소수점은 '.'이어야 합니다.")
            return
        header = {"이름 [단위]": core.HEADER_NAME_UNIT, "이름만": core.HEADER_NAME,
                  "1행 이름 + 2행 단위": core.HEADER_UNIT_ROW}[self.header_var.get()]
        src = Path(self.path_var.get())
        out = filedialog.asksaveasfilename(
            title="CSV로 저장", defaultextension=".csv", initialdir=str(src.parent),
            initialfile=src.stem + ".csv", filetypes=[("CSV", "*.csv"), ("텍스트", "*.txt")],
        )
        if not out:
            return
        try:
            toff = self.get_time_offset()
        except ValueError:
            messagebox.showerror(APP_NAME, "시간 오프셋을 숫자로 입력하세요.")
            return
        opt = core.CsvOptions(t_start=t0, t_end=t1, rate=rate, time_from_zero=self.tmode_var.get() == "zero",
                              time_offset=toff, trim_common=self.trim_var.get(),
                              header=header, delimiter=delim, decimal=dec,
                              enum_text=self.enum_text_var.get())
        self.export_btn.state(["disabled"])

        def job(progress):
            with self.lock:
                return core.export_csv(self.mdf, chs, out, opt, progress)

        def done(res: core.ExportResult):
            self.export_btn.state(["!disabled"])
            self.pbar["value"] = 1.0
            msg = f"저장 완료: {res.path.name}  ({res.rows:,}행 × {res.columns}열, {core.human_size(res.path.stat().st_size)})"
            self.status.set(msg)
            extra = ""
            if res.notes:
                extra += "\n\n" + "\n".join(res.notes)
            if res.skipped:
                extra += "\n\n제외된 채널:\n" + "\n".join(res.skipped)
            messagebox.showinfo(APP_NAME, msg + extra)

        def err(e):
            self.export_btn.state(["!disabled"])
            self._error(e)

        self.worker.run(job, done, err, self._progress)


# ═════════════════════════════════════════════════════════════════════
#  탭 2: CSV/TXT/TDMS → MF4
# ═════════════════════════════════════════════════════════════════════

DELIMS = {"쉼표 ,": ",", "세미콜론 ;": ";", "탭": "\t", "공백": " ", "세로줄 |": "|"}
DELIM_NAMES = {v: k for k, v in DELIMS.items()}
TIME_UNIT_NAMES = ["s", "ms", "us", "ns", "min", "h"]


class ToMf4Tab(ttk.Frame):
    def __init__(self, master, app: "App"):
        super().__init__(master, padding=6)
        self.app = app
        self.worker = Worker(self)
        self.kind = None  # "text" | "tdms"
        self.rows: list[list[str]] = []
        self.tdms: list[core.TdmsChannelInfo] = []
        self._suspend = False
        self._build()

    def _build(self) -> None:
        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Label(top, text="CSV/TXT/TDMS 파일:").pack(side="left")
        self.path_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.path_var).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(top, text="열기...", command=self.browse).pack(side="left")

        bot = ttk.Frame(self)
        bot.pack(fill="x", side="bottom")
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, pady=6)

        # 설정
        self.optf = ttk.LabelFrame(body, text="읽기 설정", padding=6)
        self.optf.pack(side="left", fill="y")
        g = self.optf
        self.enc_var = tk.StringVar(value="utf-8")
        self.delim_var = tk.StringVar(value="쉼표 ,")
        self.dec_var = tk.StringVar(value=".")
        self.hdr_var = tk.IntVar(value=1)
        self.unit_var = tk.IntVar(value=0)
        self.data_var = tk.IntVar(value=2)
        self.base_var = tk.IntVar(value=1)
        self.scale_var = tk.StringVar(value="s")
        self.dt_var = tk.StringVar(value="0.001")
        self.tdms_base_var = tk.StringVar(value=core.BASE_AUTO)

        r = 0
        self.text_widgets = []

        def row(label, widget, note="", text_only=True):
            nonlocal r
            lab = ttk.Label(g, text=label)
            lab.grid(row=r, column=0, sticky="w", pady=2)
            widget.grid(row=r, column=1, sticky="w", pady=2)
            if note:
                ttk.Label(g, text=note, foreground="#666").grid(row=r, column=2, sticky="w", padx=4)
            if text_only:
                self.text_widgets.append(widget)
            r += 1
            return widget

        row("인코딩", ttk.Combobox(g, textvariable=self.enc_var, width=10,
                                   values=["utf-8-sig", "utf-8", "cp949", "latin-1"]))
        row("구분자", ttk.Combobox(g, textvariable=self.delim_var, state="readonly", width=10,
                                   values=list(DELIMS)))
        row("소수점", ttk.Combobox(g, textvariable=self.dec_var, state="readonly", width=4, values=[".", ","]))
        ttk.Separator(g).grid(row=r, column=0, columnspan=3, sticky="ew", pady=4)
        r += 1
        row("채널 이름 행", ttk.Spinbox(g, from_=0, to=9999, textvariable=self.hdr_var, width=6), "0 = 없음")
        row("단위 행", ttk.Spinbox(g, from_=0, to=9999, textvariable=self.unit_var, width=6), "0 = 없음")
        row("데이터 시작 행", ttk.Spinbox(g, from_=1, to=9999, textvariable=self.data_var, width=6))
        row("기준(base) 열", ttk.Spinbox(g, from_=0, to=9999, textvariable=self.base_var, width=6),
            "0 = 없음 (행 번호 × dt)")
        self.tdms_base_cb = row("기준 채널 (TDMS)", ttk.Combobox(g, textvariable=self.tdms_base_var,
                                                              state="readonly", width=24), text_only=False)
        row("기준 값 단위", ttk.Combobox(g, textvariable=self.scale_var, state="readonly", width=6,
                                     values=TIME_UNIT_NAMES), "→ MF4에는 초(s)로 저장", text_only=False)
        row("dt [s]", ttk.Entry(g, textvariable=self.dt_var, width=10), "기준이 없을 때 샘플 간격", text_only=False)
        ttk.Button(g, text="자동 감지", command=self.autodetect).grid(row=r, column=0, columnspan=2, sticky="w", pady=(8, 2))
        r += 1
        self.base_info = tk.StringVar()
        ttk.Label(g, textvariable=self.base_info, foreground="#0a5", wraplength=300).grid(
            row=r, column=0, columnspan=3, sticky="w", pady=(6, 0))
        r += 1
        self.summary = tk.StringVar()
        ttk.Label(g, textvariable=self.summary, foreground="#444", wraplength=300).grid(
            row=r, column=0, columnspan=3, sticky="w", pady=(6, 0))
        r += 1
        ttk.Label(g, text="미리보기 색: 노랑 = 채널 이름 행, 하늘 = 단위 행, 회색 = 건너뛰는 행, ★ = 기준 열",
                  foreground="#666", wraplength=300).grid(row=r, column=0, columnspan=3, sticky="w", pady=(10, 0))

        for v in (self.hdr_var, self.unit_var, self.data_var, self.base_var, self.tdms_base_var):
            v.trace_add("write", lambda *_: self.refresh_preview())
        for v in (self.enc_var, self.delim_var):
            v.trace_add("write", lambda *_: self.reload_head())

        # 미리보기
        pf = ttk.LabelFrame(body, text="파일 미리보기 (앞부분)", padding=4)
        pf.pack(side="left", fill="both", expand=True, padx=(6, 0))
        self.tree = ttk.Treeview(pf, show="headings")
        vs = ttk.Scrollbar(pf, orient="vertical", command=self.tree.yview)
        hs = ttk.Scrollbar(pf, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        pf.rowconfigure(0, weight=1)
        pf.columnconfigure(0, weight=1)
        self.tree.tag_configure("hdr", background="#fff3a0")
        self.tree.tag_configure("unit", background="#d6ecff")
        self.tree.tag_configure("skip", foreground="#aaa")
        self.tree.tag_configure("base", background="#d9f7d9")
        self.tree.bind("<Button-1>", self.on_preview_click)

        self.compress_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bot, text="압축해서 저장", variable=self.compress_var).pack(side="left")
        self.save_btn = ttk.Button(bot, text="MF4로 저장...", command=self.convert)
        self.save_btn.pack(side="left", padx=8)
        self.pbar = ttk.Progressbar(bot, maximum=1.0, length=260)
        self.pbar.pack(side="left")
        self.status = tk.StringVar()
        ttk.Label(bot, textvariable=self.status).pack(side="left", padx=8, fill="x", expand=True)
        self._set_mode(None)

    # ── 파일 ──
    def browse(self) -> None:
        p = filedialog.askopenfilename(
            title="CSV/TXT/TDMS 파일 열기",
            filetypes=[("CSV/TXT/TDMS", "*.csv *.txt *.tsv *.dat *.tdms"), ("모든 파일", "*.*")],
        )
        if p:
            self.load(p)

    def _set_mode(self, kind) -> None:
        self.kind = kind
        for w in self.text_widgets:
            normal = "readonly" if str(w.cget("state")) == "readonly" or getattr(w, "_ro", False) else "normal"
            if normal == "readonly":
                w._ro = True  # type: ignore[attr-defined]
            w.configure(state="disabled" if kind == "tdms" else normal)
        self.tdms_base_cb.configure(state="readonly" if kind == "tdms" else "disabled")

    def load(self, path: str) -> None:
        self.path_var.set(path)
        try:
            if path.lower().endswith(".tdms"):
                self.tdms = core.scan_tdms(path)
                self._set_mode("tdms")
                names = sorted({i.name for i in self.tdms})
                self.tdms_base_cb.configure(values=[core.BASE_AUTO, core.BASE_WAVEFORM, core.BASE_INDEX] + names)
                self._suspend = True
                self.tdms_base_var.set(core.BASE_AUTO)
                self.scale_var.set("s")
                self._suspend = False
            else:
                self._set_mode("text")
                fmt = core.detect_format(path)
                self._suspend = True
                self.enc_var.set(fmt.encoding)
                self.delim_var.set(DELIM_NAMES.get(fmt.delimiter, "쉼표 ,"))
                self.dec_var.set(fmt.decimal)
                self._suspend = False
                self.rows = core.read_head(path, fmt)
                self.autodetect()
            self.refresh_preview()
            self.status.set("파일을 읽었습니다. 설정을 확인하고 'MF4로 저장'을 누르세요.")
        except Exception as e:  # noqa: BLE001
            self._suspend = False
            messagebox.showerror(APP_NAME, f"파일을 읽을 수 없습니다:\n{e}")

    def fmt(self) -> core.TextFormat:
        return core.TextFormat(self.enc_var.get(), DELIMS.get(self.delim_var.get(), ","), self.dec_var.get())

    def reload_head(self) -> None:
        if self._suspend or self.kind != "text":
            return
        try:
            self.rows = core.read_head(self.path_var.get(), self.fmt())
        except Exception as e:  # noqa: BLE001
            self.status.set(f"읽기 실패: {e}")
            return
        self.refresh_preview()

    def autodetect(self) -> None:
        if self.kind == "tdms":
            self.tdms_base_var.set(core.BASE_AUTO)
            return
        if not self.rows:
            return
        lay = core.detect_layout(self.rows, self.fmt())
        self._suspend = True
        self.hdr_var.set(lay.header_row)
        self.unit_var.set(lay.unit_row)
        self.data_var.set(lay.data_start)
        self.base_var.set(lay.base_col)
        self.scale_var.set(next((k for k, v in core.TIME_UNITS.items() if v == lay.base_scale and k != "µs"), "s"))
        self._suspend = False
        self.refresh_preview()

    def _int(self, var: tk.IntVar, default: int = 0) -> int:
        try:
            return int(var.get())
        except (tk.TclError, ValueError):
            return default

    def layout(self) -> core.TableLayout:
        dt = _float(self.dt_var.get()) or 1.0
        return core.TableLayout(
            header_row=self._int(self.hdr_var), unit_row=self._int(self.unit_var),
            data_start=max(1, self._int(self.data_var, 1)), base_col=self._int(self.base_var),
            base_scale=core.TIME_UNITS[self.scale_var.get()], dt=dt,
        )

    # ── 미리보기 ──
    def on_preview_click(self, ev) -> None:
        """미리보기 표의 열 머리글을 누르면 그 열을 기준 열로."""
        if self.kind != "text" or self.tree.identify_region(ev.x, ev.y) != "heading":
            return
        col = self.tree.identify_column(ev.x)  # "#1" = 행 번호 열
        n = int(col[1:]) - 1
        if n >= 1:
            self.base_var.set(n)

    def refresh_preview(self) -> None:
        if self._suspend:
            return
        self.tree.delete(*self.tree.get_children())
        if self.kind == "tdms":
            self._preview_tdms()
        elif self.kind == "text":
            self._preview_text()

    def _preview_tdms(self) -> None:
        cols = ("group", "name", "len", "unit", "inc", "dtype")
        self.tree.configure(columns=cols)
        for c, t, w in zip(cols, ("그룹", "채널", "길이", "단위", "wf_increment", "형식"), (120, 200, 80, 60, 100, 90)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, stretch=c == "name", anchor="w")
        base = self.tdms_base_var.get()
        groups: dict[str, list[core.TdmsChannelInfo]] = {}
        for i in self.tdms:
            groups.setdefault(i.group, []).append(i)
        effs, n_data = [], 0
        for g, infos in groups.items():
            names = [i.name for i in infos]
            eff = core.auto_tdms_base(infos) if base == core.BASE_AUTO else base
            if eff not in (core.BASE_WAVEFORM, core.BASE_INDEX) and eff not in names:
                eff = core.auto_tdms_base(infos)
                if eff not in (core.BASE_WAVEFORM, core.BASE_INDEX) and eff not in names:
                    eff = core.BASE_INDEX
            effs.append(f"{g}: {eff}")
            for i in infos:
                is_base = i.name == eff
                n_data += not is_base
                self.tree.insert("", "end", tags=("base",) if is_base else (), values=(
                    i.group, ("★ " if is_base else "") + i.name, f"{i.length:,}", i.unit,
                    "" if i.wf_increment is None else f"{i.wf_increment:g}", i.dtype))
        self.base_info.set("그룹별 기준 → " + " / ".join(effs))
        self.summary.set(f"TDMS 그룹 {len(groups)}개 → MF4 채널 그룹 {len(groups)}개, 데이터 채널 약 {n_data}개 "
                         "(숫자가 아닌 채널은 제외)")

    def _preview_text(self) -> None:
        lay = self.layout()
        ncol = max((len(r) for r in self.rows), default=0)
        cols = ["#row"] + [f"c{i}" for i in range(1, ncol + 1)]
        self.tree.configure(columns=cols)
        names = self.rows[lay.header_row - 1] if 0 < lay.header_row <= len(self.rows) else []
        units = self.rows[lay.unit_row - 1] if 0 < lay.unit_row <= len(self.rows) else []
        self.tree.heading("#row", text="행")
        self.tree.column("#row", width=40, stretch=False, anchor="e")
        for i in range(1, ncol + 1):
            star = "★ " if i == lay.base_col else ""
            self.tree.heading(f"c{i}", text=f"{star}{i}열")
            self.tree.column(f"c{i}", width=110 if i == lay.base_col else 90, stretch=False, anchor="w")
        for n, r in enumerate(self.rows, start=1):
            if n == lay.header_row:
                tags = ("hdr",)
            elif n == lay.unit_row:
                tags = ("unit",)
            elif n < lay.data_start:
                tags = ("skip",)
            else:
                tags = ()
            self.tree.insert("", "end", values=[n] + r + [""] * (ncol - len(r)), tags=tags)

        def nm(c):
            v = names[c - 1].strip() if c - 1 < len(names) else ""
            return v or f"col{c}"

        if lay.base_col:
            bu = units[lay.base_col - 1] if lay.base_col - 1 < len(units) else ""
            self.base_info.set(f"기준 열: {lay.base_col}열 '{nm(lay.base_col)}'" + (f" [{bu}]" if bu else "") +
                               f" × {self.scale_var.get()}  (표 머리글을 눌러 바꿀 수 있음)")
        else:
            self.base_info.set(f"기준 열 없음: 시간 = 행 번호 × {self.dt_var.get()} s")
        data_names = [nm(c) for c in range(1, ncol + 1) if c != lay.base_col]
        shown = ", ".join(data_names[:12]) + (" ..." if len(data_names) > 12 else "")
        self.summary.set(f"데이터 채널 {len(data_names)}개: {shown}")

    # ── 변환 ──
    def convert(self) -> None:
        src = self.path_var.get()
        if not src or not self.kind:
            messagebox.showinfo(APP_NAME, "먼저 파일을 여세요.")
            return
        out = filedialog.asksaveasfilename(
            title="MF4로 저장", defaultextension=".mf4", initialdir=str(Path(src).parent),
            initialfile=Path(src).stem + ".mf4", filetypes=[("MF4", "*.mf4")],
        )
        if not out:
            return
        kind, fmt, lay = self.kind, self.fmt(), self.layout()
        base = self.tdms_base_var.get()
        compress = self.compress_var.get()
        self.save_btn.state(["disabled"])

        def job(progress):
            if kind == "tdms":
                groups = core.read_tdms(src, base, lay.dt, lay.base_scale,
                                        progress=lambda f, m: progress(f * 0.6, m))
            else:
                groups = [core.read_text_table(src, fmt, lay, progress=lambda f, m: progress(f * 0.6, m))]
            path = core.write_mf4(groups, out, compress, progress=lambda f, m: progress(0.6 + f * 0.4, m))
            return path, groups

        def done(res):
            self.save_btn.state(["!disabled"])
            path, groups = res
            self.pbar["value"] = 1.0
            n = sum(len(g.channels) for g in groups)
            rows = sum(len(g.timestamps) for g in groups)
            msg = f"저장 완료: {path.name}  (채널 {n}개, 샘플 {rows:,}개)"
            self.status.set(msg)
            notes = [x for g in groups for x in g.notes]
            messagebox.showinfo(APP_NAME, msg + ("\n\n" + "\n".join(notes) if notes else ""))

        def err(e):
            self.save_btn.state(["!disabled"])
            self.pbar["value"] = 0
            self.status.set(f"오류: {e[0]}")
            messagebox.showerror(APP_NAME, f"{e[0]}\n\n{e[1][-1500:]}")

        def prog(f, m):
            self.pbar["value"] = f
            self.status.set(m)

        self.worker.run(job, done, err, prog)


# ═════════════════════════════════════════════════════════════════════


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME}  v{__version__}")
        self.geometry("1280x820")
        self.minsize(900, 600)
        try:
            ttk.Style(self).theme_use("vista")
        except tk.TclError:
            pass
        self._set_icon()
        nb = self.nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True)
        self.tab1 = MdfToCsvTab(nb, self)
        self.tab2 = ToMf4Tab(nb, self)
        nb.add(self.tab1, text="  MDF/MF4 → CSV  ")
        nb.add(self.tab2, text="  CSV/TDMS → MF4  ")
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _set_icon(self) -> None:
        """mdf_converter/assets/icon.png 가 있으면 창 아이콘으로 (EXE 안에서도 동작)."""
        import sys

        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
        png = base / "mdf_converter" / "assets" / "icon.png"
        if png.exists():
            try:
                self._icon = tk.PhotoImage(file=str(png))
                self.iconphoto(True, self._icon)
            except tk.TclError:
                pass

    def on_close(self) -> None:
        try:
            if self.tab1.mdf is not None:
                self.tab1.mdf.close()
        except Exception:
            pass
        self.destroy()


def main(argv: list[str] | None = None) -> None:
    """EXE 아이콘에 파일을 끌어다 놓으면 그 파일을 바로 엽니다."""
    import sys

    args = sys.argv[1:] if argv is None else argv
    _setup_fonts()
    app = App()
    if args:
        path = args[0]
        if path.lower().endswith((".mf4", ".mdf", ".dat")):
            app.after(100, lambda: app.tab1.load(path))
        else:
            app.nb.select(1)
            app.after(100, lambda: app.tab2.load(path))
    app.mainloop()


if __name__ == "__main__":
    main()
