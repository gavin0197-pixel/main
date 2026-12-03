"""시리얼(가상 COM 포트) 입력. 스캐너를 USB-COM 모드로 설정했을 때만 사용.

기본(키보드) 모드에서는 필요 없음. pyserial 이 없으면 이 기능만 비활성화됩니다.
    pip install pyserial
"""

from __future__ import annotations

import queue
import threading

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # pyserial 미설치
    serial = None
    list_ports = None


def available() -> bool:
    return serial is not None


def list_port_names() -> list[str]:
    if list_ports is None:
        return []
    return [p.device for p in list_ports.comports()]


class SerialReader:
    """별도 스레드에서 한 줄씩 읽어 큐에 넣음. GUI는 root.after 로 큐를 꺼내 처리."""

    def __init__(self, port: str, baudrate: int = 9600, out: queue.Queue | None = None):
        if serial is None:
            raise RuntimeError("pyserial 이 설치되어 있지 않습니다 (pip install pyserial)")
        self.port = port
        self.baudrate = baudrate
        self.queue: queue.Queue = out or queue.Queue()
        self._stop = threading.Event()
        self._ser = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._ser = serial.Serial(self.port, self.baudrate, timeout=0.2)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        buf = b""
        while not self._stop.is_set():
            try:
                chunk = self._ser.read(256)
            except Exception as e:  # 케이블 분리 등
                self.queue.put(("error", str(e)))
                return
            if not chunk:
                continue
            buf += chunk
            while True:
                idx = min((i for i in (buf.find(b"\r"), buf.find(b"\n")) if i >= 0), default=-1)
                if idx < 0:
                    break
                line, buf = buf[:idx], buf[idx + 1:]
                if line:
                    self.queue.put(("scan", line.decode("utf-8", errors="replace")))

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
        if self._ser:
            self._ser.close()
