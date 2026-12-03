"""바코드 스캔 확인 GUI (tkinter).

창이 활성화된 상태에서 스캔하면 바로 목록에 찍힙니다(키보드/HID 모드).
"""

from __future__ import annotations

import queue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, SCANNER_MODEL, __version__, serial_source
from .core import KeystrokeBuffer, ScanSession

TERMINATORS = ("Return", "KP_Enter", "Tab")
OK_BG, BAD_BG, DUP_BG, IDLE_BG = "#c8f7c5", "#f7c5c5", "#fff3b0", "#eeeeee"


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(f"{APP_NAME} v{__version__} — {SCANNER_MODEL}")
        root.geometry("900x600")

        self.session = ScanSession()
        self.buffer = KeystrokeBuffer()
        self.serial_reader: serial_source.SerialReader | None = None
        self.serial_queue: queue.Queue = queue.Queue()

        self.fix_hangul = tk.BooleanVar(value=True)
        self.mode = tk.StringVar(value="keyboard")
        self.port = tk.StringVar()
        self.baud = tk.StringVar(value="9600")

        self._build()
        root.bind_all("<Key>", self._on_key)
        root.after(50, self._poll_serial)

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        top = ttk.Frame(self.root, padding=6)
        top.pack(fill="x")
        ttk.Radiobutton(top, text="키보드(HID) 모드", variable=self.mode, value="keyboard",
                        command=self._on_mode).pack(side="left")
        ttk.Radiobutton(top, text="시리얼(COM) 모드", variable=self.mode, value="serial",
                        command=self._on_mode).pack(side="left", padx=(10, 0))
        self.port_box = ttk.Combobox(top, textvariable=self.port, width=10,
                                     values=serial_source.list_port_names())
        self.port_box.pack(side="left", padx=4)
        ttk.Combobox(top, textvariable=self.baud, width=7,
                     values=["9600", "19200", "38400", "57600", "115200"]).pack(side="left")
        ttk.Checkbutton(top, text="한글 입력 자동 영문 복원", variable=self.fix_hangul,
                        command=self._on_fix_hangul).pack(side="left", padx=10)
        ttk.Button(top, text="CSV 저장", command=self._save).pack(side="right")
        ttk.Button(top, text="초기화", command=self._clear).pack(side="right", padx=4)

        self.last = tk.Label(self.root, text="스캔 대기 중…", font=("Malgun Gothic", 22, "bold"),
                             bg=IDLE_BG, anchor="w", padx=12, pady=12)
        self.last.pack(fill="x", padx=6)
        self.detail = ttk.Label(self.root, text="", padding=(8, 2))
        self.detail.pack(fill="x")
        self.stats = ttk.Label(self.root, text="", padding=(8, 2))
        self.stats.pack(fill="x")

        cols = ("no", "time", "value", "len", "kind", "check", "dup", "speed", "note")
        heads = ("번호", "시각", "값", "길이", "형식", "검사", "중복", "ms/자", "비고")
        widths = (45, 95, 260, 45, 140, 110, 45, 55, 220)
        frame = ttk.Frame(self.root)
        frame.pack(fill="both", expand=True, padx=6, pady=6)
        self.tree = ttk.Treeview(frame, columns=cols, show="headings")
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, anchor="w")
        self.tree.tag_configure("bad", background=BAD_BG)
        self.tree.tag_configure("dup", background=DUP_BG)
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self._update_stats()

    # ------------------------------------------------------------ 입력 처리
    def _on_key(self, event: tk.Event) -> None:
        if self.mode.get() != "keyboard":
            return
        # 콤보박스 등 입력칸에 타이핑할 때는 스캔으로 취급하지 않음
        if isinstance(event.widget, (tk.Entry, ttk.Entry, ttk.Combobox)):
            return
        if event.keysym in TERMINATORS:
            done = self.buffer.finish()
            if done:
                self._record(done[0], done[1], "키보드")
            return "break"
        if event.char and event.char.isprintable():
            self.buffer.feed(event.char)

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
        tag = "bad" if not rec.ok else ("dup" if rec.duplicate else "")
        self.tree.insert("", 0, values=(
            rec.no, rec.time.strftime("%H:%M:%S.%f")[:-3], rec.value, len(rec.value),
            rec.kind, rec.check, "Y" if rec.duplicate else "",
            "" if rec.avg_interval_ms is None else f"{rec.avg_interval_ms:.0f}",
            " / ".join(rec.notes),
        ), tags=(tag,) if tag else ())
        self.last.configure(text=rec.value or "(빈 값)",
                            bg=BAD_BG if not rec.ok else (DUP_BG if rec.duplicate else OK_BG))
        self.detail.configure(text=f"#{rec.no}  {rec.kind}  |  {rec.check}  |  {len(rec.value)}자"
                                   + ("  |  중복" if rec.duplicate else ""))
        self.root.bell() if not rec.ok else None
        self._update_stats()

    def _update_stats(self) -> None:
        s = self.session
        self.stats.configure(text=f"총 {s.total}건   고유 {s.unique}   중복 {s.duplicates}   문제 {s.problems}")

    # ---------------------------------------------------------------- 동작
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

    def _on_fix_hangul(self) -> None:
        self.session.fix_hangul = self.fix_hangul.get()

    def _clear(self) -> None:
        self.session.clear()
        self.tree.delete(*self.tree.get_children())
        self.last.configure(text="스캔 대기 중…", bg=IDLE_BG)
        self.detail.configure(text="")
        self._update_stats()

    def _save(self) -> None:
        if not self.session.total:
            messagebox.showinfo("저장", "저장할 스캔 기록이 없습니다.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv",
                                            filetypes=[("CSV", "*.csv")], initialfile="scan_log.csv")
        if path:
            self.session.save_csv(path)


def main() -> None:
    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", lambda: (app._stop_serial(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()
