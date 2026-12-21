"""tkinter GUI: MDF/MF4 → CSV, CSV/TXT/TDMS → MF4."""

from __future__ import annotations

import queue
import threading
import traceback
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import matplotlib

matplotlib.use("TkAgg")
from matplotlib import font_manager  # noqa: E402
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from . import APP_NAME, __version__, core  # noqa: E402

CHECK_ON, CHECK_OFF = "☑", "☐"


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

        cols = ("x", "p", "name", "unit", "group", "samples", "rate")
        tf = ttk.Frame(left)
        tf.pack(fill="both", expand=True, pady=4)
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="extended")
        heads = {"x": "추출", "p": "미리보기", "name": "채널", "unit": "단위", "group": "그룹",
                 "samples": "샘플 수", "rate": "샘플 간격"}
        widths = {"x": 44, "p": 64, "name": 220, "unit": 60, "group": 44, "samples": 80, "rate": 112}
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
        self.tree.bind("<space>", lambda e: self.toggle_selected("x"))
        self.tree.bind("<Return>", lambda e: self.toggle_selected("p"))

        brow = ttk.Frame(left)
        brow.pack(fill="x")
        ttk.Button(brow, text="선택 행 추출 ☑/☐ (Space)", command=lambda: self.toggle_selected("x")).pack(side="left")
        ttk.Button(brow, text="선택 행 미리보기 (Enter)", command=lambda: self.toggle_selected("p")).pack(side="left", padx=4)
        ttk.Button(brow, text="미리보기 모두 끄기", command=self.clear_preview).pack(side="left")
        ttk.Label(left, text="체크 칸을 클릭하면 켜고 끕니다. 머리글(추출/미리보기)을 누르면 보이는 채널 전체를 켜고 끕니다.",
                  foreground="#666", wraplength=520).pack(fill="x", pady=(4, 0))

        # 오른쪽: 그래프
        right = ttk.Frame(pane)
        pane.add(right, weight=3)
        prow = ttk.Frame(right)
        prow.pack(fill="x")
        self.overlay_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(prow, text="한 그래프에 겹쳐 그리기", variable=self.overlay_var,
                        command=self.redraw).pack(side="left")
        self.plot_msg = tk.StringVar()
        ttk.Label(prow, textvariable=self.plot_msg, foreground="#666").pack(side="left", padx=8)
        self.fig = Figure(figsize=(6, 4), dpi=96)
        self.canvas = FigureCanvasTkAgg(self.fig, master=right)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        tb = NavigationToolbar2Tk(self.canvas, right, pack_toolbar=False)
        tb.update()
        tb.pack(fill="x")
        self.redraw()

        # 아래: 옵션
        opt = ttk.LabelFrame(self, text="추출 설정", padding=6)
        opt.pack(fill="x", pady=(6, 0), side="bottom", before=pane)  # 창이 작아도 저장 버튼이 보이도록 먼저 배치

        r1 = ttk.Frame(opt)
        r1.pack(fill="x")
        ttk.Label(r1, text="시간 범위 [s]:").pack(side="left")
        self.t0_var, self.t1_var = tk.StringVar(), tk.StringVar()
        ttk.Entry(r1, textvariable=self.t0_var, width=12).pack(side="left", padx=2)
        ttk.Label(r1, text="~").pack(side="left")
        ttk.Entry(r1, textvariable=self.t1_var, width=12).pack(side="left", padx=2)
        ttk.Button(r1, text="전체", command=self.full_range).pack(side="left", padx=2)
        ttk.Button(r1, text="그래프 현재 보기 범위 사용", command=self.range_from_plot).pack(side="left", padx=2)
        self.zero_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(r1, text="시간을 0초부터 시작", variable=self.zero_var).pack(side="left", padx=12)
        for v in (self.t0_var, self.t1_var):
            v.trace_add("write", lambda *_: (self.update_estimate(), self.redraw_light()))

        r2 = ttk.Frame(opt)
        r2.pack(fill="x", pady=4)
        ttk.Label(r2, text="샘플 간격:").pack(side="left")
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
        r2b = ttk.Frame(opt)
        r2b.pack(fill="x", pady=(0, 4))
        self.rate_note_lbl = ttk.Label(r2b, textvariable=self.rate_note, foreground="#666")
        self.rate_note_lbl.pack(side="left", padx=(70, 0))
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
        self.est_var = tk.StringVar()
        ttk.Label(r3, textvariable=self.est_var, foreground="#0a5").pack(side="left", padx=12)

        r4 = ttk.Frame(opt)
        r4.pack(fill="x", pady=(6, 0))
        self.export_btn = ttk.Button(r4, text="CSV로 저장...", command=self.export)
        self.export_btn.pack(side="left")
        self.pbar = ttk.Progressbar(r4, maximum=1.0, length=260)
        self.pbar.pack(side="left", padx=8)
        self.status = tk.StringVar()
        ttk.Label(r4, textvariable=self.status).pack(side="left", fill="x", expand=True)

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
            self.by_iid = {f"{c.group}:{c.index}": c for c in self.info.channels}
            self.extract = {k: False for k in self.by_iid}
            self.preview = {k: False for k in self.by_iid}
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
    def fill_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        if not self.info:
            return
        q = self.search_var.get().strip().lower()
        for iid, c in self.by_iid.items():
            if q and q not in c.name.lower() and q not in c.unit.lower() and q not in c.comment.lower():
                continue
            self.tree.insert("", "end", iid=iid, values=self._row(iid))

    def _row(self, iid: str):
        c = self.by_iid[iid]
        return (
            CHECK_ON if self.extract[iid] else CHECK_OFF,
            CHECK_ON if self.preview[iid] else CHECK_OFF,
            c.name, c.unit, c.group, f"{c.samples:,}", core.fmt_rate_interval(c.rate),
        )

    def _refresh_rows(self, iids) -> None:
        for iid in iids:
            if self.tree.exists(iid):
                self.tree.item(iid, values=self._row(iid))

    def on_tree_click(self, ev) -> str | None:
        if self.tree.identify_region(ev.x, ev.y) != "cell":
            return None
        iid = self.tree.identify_row(ev.y)
        col = self.tree.identify_column(ev.x)
        if not iid or col not in ("#1", "#2"):
            return None
        target = self.extract if col == "#1" else self.preview
        target[iid] = not target[iid]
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
        self._refresh_rows(vis)
        self.update_estimate() if which == "x" else self.redraw()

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
        except ValueError:
            self.est_var.set("시간 범위를 확인하세요")
            return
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
                        r = core.load_signal(self.mdf, self.by_iid[k])
                    except Exception as e:  # noqa: BLE001
                        out[k] = ("error", str(e))
                        continue
                    out[k] = core.envelope(*r) if r is not None else ("error", "숫자 채널 아님")
            return out

        def done(out):
            self.cache.update(out)
            self.pbar["value"] = 0
            self.status.set("")
            self._draw()

        if not self.worker.run(job, done, self._error, self._progress):
            self.plot_msg.set("")

    def _draw(self) -> None:
        self.fig.clear()
        keys = [k for k, v in self.preview.items() if v] if self.info else []
        if not keys:
            ax = self.fig.add_subplot(111)
            ax.text(0.5, 0.5, "미리보기 칸을 체크하면 여기에 그려집니다", ha="center", va="center",
                    transform=ax.transAxes, color="#888")
            ax.set_xticks([])
            ax.set_yticks([])
            self.plot_msg.set("")
            self.canvas.draw_idle()
            return
        try:
            t0, t1 = self.get_range()
        except ValueError:
            t0 = t1 = None
        overlay = self.overlay_var.get() or len(keys) == 1
        errs = []
        if overlay:
            axes = [self.fig.add_subplot(111)] * len(keys)
        else:
            axes = []
            for i in range(len(keys)):
                axes.append(self.fig.add_subplot(len(keys), 1, i + 1, sharex=axes[0] if axes else None))
        for ax, k in zip(axes, keys):
            c = self.by_iid[k]
            data = self.cache.get(k)
            if data is None:
                continue
            if isinstance(data[0], str):
                errs.append(f"{c.name}: {data[1]}")
                continue
            ax.plot(data[0], data[1], lw=0.8, label=c.label)
            if not overlay:
                ax.set_ylabel(c.label, fontsize=8, rotation=0, ha="right", va="center")
                ax.tick_params(labelsize=7)
        if self.info and t0 is not None and t1 is not None and (t0 > self.info.t_start or t1 < self.info.t_end):
            for ax in set(axes):
                ax.axvspan(t0, t1, color="#ffcc00", alpha=0.18, lw=0)
        if overlay:
            axes[0].legend(fontsize=8, loc="upper right")
            axes[0].grid(True, alpha=0.3)
        else:
            for ax in axes:
                ax.grid(True, alpha=0.3)
            for ax in axes[:-1]:
                ax.tick_params(labelbottom=False)
        axes[-1].set_xlabel("시간 [s]")
        self.fig.tight_layout()
        self.plot_msg.set(("그릴 수 없음: " + "; ".join(errs)) if errs else
                          f"{len(keys)}개 채널 (노란 영역 = 추출 범위)")
        self.canvas.draw_idle()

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
        opt = core.CsvOptions(t_start=t0, t_end=t1, rate=rate, time_from_zero=self.zero_var.get(),
                              header=header, delimiter=delim, decimal=dec)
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
