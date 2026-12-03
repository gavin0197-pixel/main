"""부품 LOT 스캔 확인 GUI (tkinter).

창이 활성화된 상태에서 스캔하면 품번 / 차종 / LOT 으로 나눠 표시합니다(키보드/HID 모드).
"""

from __future__ import annotations

import queue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, SCANNER_MODEL, __version__, serial_source
from .core import KeystrokeBuffer, ScanRecord, ScanSession
from .label import PartCatalog, Settings, format_part, normalize_part

TERMINATORS = ("Return", "KP_Enter", "Tab")
STATUS_BG = {
    "정상": "#c8f7c5",
    "중복": "#fff3b0",
    "미등록 품번": "#ffd8a8",
    "형식 오류": "#f7c5c5",
    "확인 필요": "#f7c5c5",
}
IDLE_BG = "#eeeeee"
FONT = "Malgun Gothic"
TEXT_WIDGETS = (tk.Entry, ttk.Entry, ttk.Combobox, tk.Spinbox, ttk.Spinbox, tk.Text)


def record_tag(rec: ScanRecord) -> str:
    return rec.status


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(f"{APP_NAME} v{__version__} — {SCANNER_MODEL}")
        root.geometry("1100x700")

        self.settings = Settings.load()
        self.catalog = PartCatalog().load()
        self.session = ScanSession(self.catalog, self.settings)
        self.buffer = KeystrokeBuffer()
        self.serial_reader: serial_source.SerialReader | None = None
        self.serial_queue: queue.Queue = queue.Queue()

        self.mode = tk.StringVar(value="keyboard")
        self.port = tk.StringVar()
        self.baud = tk.StringVar(value="9600")
        self.fix_hangul = tk.BooleanVar(value=self.settings.fix_hangul)
        self.uppercase = tk.BooleanVar(value=self.settings.uppercase)
        self.part_len = tk.IntVar(value=self.settings.part_len)
        self.lot_len = tk.IntVar(value=self.settings.lot_len)

        self._build()
        root.bind_all("<Key>", self._on_key)
        root.after(50, self._poll_serial)

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        # 1줄: 입력 방식
        bar1 = ttk.Frame(self.root, padding=(6, 6, 6, 0))
        bar1.pack(fill="x")
        ttk.Radiobutton(bar1, text="키보드(HID) 모드", variable=self.mode, value="keyboard",
                        command=self._on_mode).pack(side="left")
        ttk.Radiobutton(bar1, text="시리얼(COM) 모드", variable=self.mode, value="serial",
                        command=self._on_mode).pack(side="left", padx=(10, 0))
        self.port_box = ttk.Combobox(bar1, textvariable=self.port, width=10,
                                     values=serial_source.list_port_names())
        self.port_box.pack(side="left", padx=4)
        ttk.Combobox(bar1, textvariable=self.baud, width=7,
                     values=["9600", "19200", "38400", "57600", "115200"]).pack(side="left")
        ttk.Button(bar1, text="CSV 저장", command=self._save).pack(side="right")
        ttk.Button(bar1, text="기록 초기화", command=self._clear).pack(side="right", padx=4)
        ttk.Button(bar1, text="품번 대장 관리", command=self._open_catalog).pack(side="right")

        # 2줄: 해석 설정
        bar2 = ttk.Frame(self.root, padding=(6, 4, 6, 4))
        bar2.pack(fill="x")
        ttk.Label(bar2, text="품번 자리수").pack(side="left")
        ttk.Spinbox(bar2, from_=5, to=20, width=4, textvariable=self.part_len,
                    command=self._on_settings).pack(side="left", padx=(2, 10))
        ttk.Label(bar2, text="LOT 자리수(0=검사 안 함)").pack(side="left")
        ttk.Spinbox(bar2, from_=0, to=40, width=4, textvariable=self.lot_len,
                    command=self._on_settings).pack(side="left", padx=(2, 10))
        ttk.Checkbutton(bar2, text="대문자로 통일", variable=self.uppercase,
                        command=self._on_settings).pack(side="left", padx=6)
        ttk.Checkbutton(bar2, text="한글 입력 자동 영문 복원", variable=self.fix_hangul,
                        command=self._on_settings).pack(side="left", padx=6)

        # 마지막 스캔 패널
        self.panel = tk.Frame(self.root, bg=IDLE_BG, padx=12, pady=8)
        self.panel.pack(fill="x", padx=6)
        self.panel_labels: list[tk.Label] = []
        self.v_part = self._panel_row(0, "품번")
        self.v_vehicle = self._panel_row(1, "차종")
        self.v_lot = self._panel_row(2, "LOT")
        self.v_status = tk.Label(self.panel, text="스캔 대기 중…", font=(FONT, 12),
                                 bg=IDLE_BG, anchor="w")
        self.v_status.grid(row=3, column=0, columnspan=2, sticky="we", pady=(6, 0))
        self.panel_labels.append(self.v_status)
        self.panel.columnconfigure(1, weight=1)

        # 기록 + 품번별 집계
        pw = ttk.PanedWindow(self.root, orient="horizontal")
        pw.pack(fill="both", expand=True, padx=6, pady=6)

        left = ttk.Frame(pw)
        cols = ("no", "time", "part", "vehicle", "lot", "status", "note")
        heads = ("번호", "시각", "품번", "차종", "LOT", "상태", "비고")
        widths = (45, 90, 110, 170, 150, 90, 260)
        self.tree = self._tree(left, cols, heads, widths)
        for status, bg in STATUS_BG.items():
            self.tree.tag_configure(status, background=bg)
        self.tree.bind("<Double-1>", self._on_history_double)
        pw.add(left, weight=3)

        right = ttk.Frame(pw)
        ttk.Label(right, text="품번별 집계").pack(anchor="w")
        self.summary = self._tree(right, ("part", "vehicle", "count", "lots"),
                                  ("품번", "차종", "스캔", "고유 LOT"), (110, 160, 50, 65))
        self.summary.tag_configure("unknown", background=STATUS_BG["미등록 품번"])
        pw.add(right, weight=1)

        self.stats = ttk.Label(self.root, padding=(8, 0, 8, 6))
        self.stats.pack(fill="x")
        self._update_stats()

    def _panel_row(self, row: int, title: str) -> tk.Label:
        t = tk.Label(self.panel, text=title, font=(FONT, 12), bg=IDLE_BG, width=6, anchor="w")
        v = tk.Label(self.panel, text="-", font=(FONT, 24, "bold"), bg=IDLE_BG, anchor="w")
        t.grid(row=row, column=0, sticky="w")
        v.grid(row=row, column=1, sticky="we")
        self.panel_labels += [t, v]
        return v

    @staticmethod
    def _tree(parent, cols, heads, widths) -> ttk.Treeview:
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=cols, show="headings")
        for c, h, w in zip(cols, heads, widths):
            tree.heading(c, text=h)
            tree.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return tree

    # ------------------------------------------------------------ 입력 처리
    def _on_key(self, event: tk.Event):
        if self.mode.get() != "keyboard":
            return None
        # 입력칸·다른 창(품번 대장)에서 타이핑할 때는 스캔으로 취급하지 않음
        if isinstance(event.widget, TEXT_WIDGETS) or event.widget.winfo_toplevel() is not self.root:
            return None
        if event.keysym in TERMINATORS:
            done = self.buffer.finish()
            if done:
                self._record(done[0], done[1], "키보드")
            return "break"
        if event.char and event.char.isprintable():
            self.buffer.feed(event.char)
        return None

    def _poll_serial(self) -> None:
        try:
            while True:
                kind, payload = self.serial_queue.get_nowait()
                if kind == "scan":
                    self._record(payload, None, "시리얼")
                else:
                    messagebox.showerror("시리얼 오류", payload)
                    self._stop_serial()
                    self.mode.set("keyboard")
        except queue.Empty:
            pass
        self.root.after(50, self._poll_serial)

    def _record(self, raw: str, avg_ms: float | None, source: str) -> None:
        rec = self.session.add(raw, avg_ms, source)
        self.tree.insert("", 0, iid=str(rec.no), values=self._row(rec), tags=(record_tag(rec),))
        self._show_last(rec)
        if not rec.ok:
            self.root.bell()
        self._update_stats()

    @staticmethod
    def _row(rec: ScanRecord) -> tuple:
        note = " / ".join(([rec.label.error] if rec.label.error else []) + rec.notes)
        part = rec.value if rec.label.error else rec.label.part_display
        return (rec.no, rec.time.strftime("%H:%M:%S"), part,
                rec.vehicle or ("-" if rec.label.error else "(미등록)"),
                rec.label.lot, rec.status, note)

    def _show_last(self, rec: ScanRecord) -> None:
        bg = STATUS_BG[record_tag(rec)]
        for w in self.panel_labels + [self.panel]:
            w.configure(bg=bg)
        if rec.label.error:
            self.v_part.configure(text=rec.value or "(빈 값)")
            self.v_vehicle.configure(text="-")
            self.v_lot.configure(text=rec.label.lot or "-")
        else:
            self.v_part.configure(text=rec.label.part_display)
            self.v_vehicle.configure(text=rec.vehicle or "미등록 품번 — 더블클릭해서 등록")
            self.v_lot.configure(text=rec.label.lot)
        msg = f"#{rec.no}  {rec.status}"
        if rec.duplicate:
            msg += f" ({rec.seen_count}번째 스캔)"
        extra = ([rec.label.error] if rec.label.error else []) + rec.notes
        if extra:
            msg += "  |  " + " / ".join(extra)
        msg += f"    (스캔값 {rec.value})"
        self.v_status.configure(text=msg)

    def _update_stats(self) -> None:
        s = self.session
        self.stats.configure(text=f"총 {s.total}건   고유 {s.unique}   중복 {s.duplicates}   "
                                  f"문제 {s.problems}   |   품번 대장 {len(self.catalog.items)}개 "
                                  f"({self.catalog.path})")
        self.summary.delete(*self.summary.get_children())
        for part, vehicle, count, lots in self.session.part_summary():
            self.summary.insert("", "end", values=(format_part(part), vehicle or "(미등록)", count, lots),
                                tags=() if vehicle else ("unknown",))

    def _refresh_all(self) -> None:
        self.session.refresh_vehicles()
        for rec in self.session.records:
            self.tree.item(str(rec.no), values=self._row(rec), tags=(record_tag(rec),))
        if self.session.records:
            self._show_last(self.session.records[-1])
        self._update_stats()

    # ---------------------------------------------------------------- 동작
    def _on_settings(self) -> None:
        try:
            self.settings.part_len = int(self.part_len.get())
            self.settings.lot_len = int(self.lot_len.get())
        except (tk.TclError, ValueError):
            return
        self.settings.uppercase = self.uppercase.get()
        self.settings.fix_hangul = self.fix_hangul.get()
        try:
            self.settings.save()
        except OSError:
            pass

    def _on_history_double(self, _event) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        rec = self.session.records[int(sel[0]) - 1]
        if not rec.label.error:
            self._open_catalog(rec.label.part)

    def _open_catalog(self, part: str = "") -> None:
        CatalogDialog(self.root, self.catalog, part, on_change=self._refresh_all)

    def _on_mode(self) -> None:
        self.buffer.clear()
        if self.mode.get() == "serial":
            if not serial_source.available():
                messagebox.showwarning("시리얼", "pyserial 이 필요합니다:\npip install pyserial")
                self.mode.set("keyboard")
                return
            if not self.port.get():
                self.port_box.configure(values=serial_source.list_port_names())
                messagebox.showinfo("시리얼", "COM 포트를 고른 뒤 다시 선택하세요.")
                self.mode.set("keyboard")
                return
            try:
                self.serial_reader = serial_source.SerialReader(
                    self.port.get(), int(self.baud.get()), self.serial_queue)
                self.serial_reader.start()
            except Exception as e:
                messagebox.showerror("시리얼", f"포트 열기 실패: {e}")
                self.serial_reader = None
                self.mode.set("keyboard")
        else:
            self._stop_serial()

    def _stop_serial(self) -> None:
        if self.serial_reader:
            self.serial_reader.stop()
            self.serial_reader = None

    def _clear(self) -> None:
        if self.session.total and not messagebox.askyesno("초기화", "스캔 기록을 모두 지울까요?"):
            return
        self.session.clear()
        self.tree.delete(*self.tree.get_children())
        for w in self.panel_labels + [self.panel]:
            w.configure(bg=IDLE_BG)
        for v in (self.v_part, self.v_vehicle, self.v_lot):
            v.configure(text="-")
        self.v_status.configure(text="스캔 대기 중…")
        self._update_stats()

    def _save(self) -> None:
        if not self.session.total:
            messagebox.showinfo("저장", "저장할 스캔 기록이 없습니다.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv",
                                            filetypes=[("CSV", "*.csv")], initialfile="scan_log.csv")
        if path:
            self.session.save_csv(path)


class CatalogDialog(tk.Toplevel):
    """품번 → 차종 대장 편집 창."""

    def __init__(self, master, catalog: PartCatalog, part: str = "", on_change=None):
        super().__init__(master)
        self.title("품번 대장 관리")
        self.geometry("620x420")
        self.catalog = catalog
        self.on_change = on_change

        form = ttk.Frame(self, padding=8)
        form.pack(fill="x")
        self.e_part = tk.StringVar(value=format_part(normalize_part(part)) if part else "")
        self.e_vehicle = tk.StringVar()
        self.e_memo = tk.StringVar()
        for col, (title, var, w) in enumerate((("품번", self.e_part, 14), ("차종", self.e_vehicle, 26),
                                               ("비고", self.e_memo, 18))):
            ttk.Label(form, text=title).grid(row=0, column=col, sticky="w")
            ttk.Entry(form, textvariable=var, width=w).grid(row=1, column=col, padx=(0, 6))
        ttk.Button(form, text="추가/수정", command=self._apply).grid(row=1, column=3)
        ttk.Button(form, text="삭제", command=self._delete).grid(row=1, column=4, padx=4)

        self.tree = App._tree(self, ("part", "vehicle", "memo"), ("품번", "차종", "비고"), (120, 260, 180))
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        ttk.Label(self, padding=6, foreground="#666",
                  text=f"저장 위치: {catalog.path}  (엑셀로 직접 고쳐도 됨, 프로그램 재시작 시 반영)").pack(anchor="w")
        self._reload()
        if part:
            info = catalog.get(part)
            if info:
                self.e_vehicle.set(info.vehicle)
                self.e_memo.set(info.memo)

    def _reload(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for info in sorted(self.catalog.items.values(), key=lambda i: i.part):
            self.tree.insert("", "end", iid=info.part,
                             values=(format_part(info.part), info.vehicle, info.memo))

    def _on_select(self, _event) -> None:
        sel = self.tree.selection()
        if sel:
            info = self.catalog.items[sel[0]]
            self.e_part.set(format_part(info.part))
            self.e_vehicle.set(info.vehicle)
            self.e_memo.set(info.memo)

    def _commit(self) -> None:
        try:
            self.catalog.save()
        except OSError as e:
            messagebox.showerror("저장 실패", str(e), parent=self)
        self._reload()
        if self.on_change:
            self.on_change()

    def _apply(self) -> None:
        part = normalize_part(self.e_part.get())
        vehicle = self.e_vehicle.get().strip()
        if not part or not vehicle:
            messagebox.showwarning("품번 대장", "품번과 차종을 입력하세요.", parent=self)
            return
        self.catalog.set(part, vehicle, self.e_memo.get().strip())
        self._commit()

    def _delete(self) -> None:
        part = normalize_part(self.e_part.get())
        if part in self.catalog.items and messagebox.askyesno(
                "삭제", f"{format_part(part)} 을(를) 대장에서 지울까요?", parent=self):
            self.catalog.remove(part)
            self._commit()


def main() -> None:
    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", lambda: (app._stop_serial(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()
