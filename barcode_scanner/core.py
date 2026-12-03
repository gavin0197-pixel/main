"""스캔 값 처리 로직 (GUI와 분리, 테스트 가능).

라벨 값은 '품번(10자) + LOT' 형식이며, 해석은 label.py 에서 합니다.

UV-7200 같은 USB 스캐너는 기본적으로 '키보드 입력(HID)' 방식이라
바코드 내용을 키 입력처럼 빠르게 보내고 끝에 Enter를 붙입니다.
여기서는 그 입력을 모아 한 건의 스캔으로 만들고, 형식 검사와 통계를 냅니다.
"""

from __future__ import annotations

import csv
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from .label import Label, PartCatalog, Settings, parse_label

# 스캐너는 글자 사이 간격이 보통 수 ms~20ms. 사람이 치면 100ms 이상.
SCANNER_MAX_AVG_INTERVAL_MS = 50.0

# ---------------------------------------------------------------------------
# 한글 입력기(IME) 켜진 상태에서 스캔하면 'abc' → 'ㅁㅠㅊ' 처럼 들어옴 → 영문 키로 되돌리기
# ---------------------------------------------------------------------------
_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
_JONG = ["", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ",
         "ㄿ", "ㅀ", "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"]

# 두벌식 자판: 자모 → 영문 키
_JAMO_KEYS = {
    "ㅂ": "q", "ㅈ": "w", "ㄷ": "e", "ㄱ": "r", "ㅅ": "t", "ㅛ": "y", "ㅕ": "u", "ㅑ": "i",
    "ㅐ": "o", "ㅔ": "p", "ㅁ": "a", "ㄴ": "s", "ㅇ": "d", "ㄹ": "f", "ㅎ": "g", "ㅗ": "h",
    "ㅓ": "j", "ㅏ": "k", "ㅣ": "l", "ㅋ": "z", "ㅌ": "x", "ㅊ": "c", "ㅍ": "v", "ㅠ": "b",
    "ㅜ": "n", "ㅡ": "m",
    "ㅃ": "Q", "ㅉ": "W", "ㄸ": "E", "ㄲ": "R", "ㅆ": "T", "ㅒ": "O", "ㅖ": "P",
    "ㅘ": "hk", "ㅙ": "ho", "ㅚ": "hl", "ㅝ": "nj", "ㅞ": "np", "ㅟ": "nl", "ㅢ": "ml",
    "ㄳ": "rt", "ㄵ": "sw", "ㄶ": "sg", "ㄺ": "fr", "ㄻ": "fa", "ㄼ": "fq", "ㄽ": "ft",
    "ㄾ": "fx", "ㄿ": "fv", "ㅀ": "fg", "ㅄ": "qt",
}


def contains_hangul(text: str) -> bool:
    return any("가" <= ch <= "힣" or "ㄱ" <= ch <= "ㆎ" for ch in text)


def hangul_to_qwerty(text: str) -> str:
    """한글 IME 상태로 들어온 문자열을 원래 영문 키 입력으로 복원.

    주의: 한글 모드에서는 Shift+A 도 'ㅁ'이 되므로 대소문자 정보는 복원되지 않음(소문자로 나옴).
    """
    out = []
    for ch in text:
        code = ord(ch) - 0xAC00
        if 0 <= code < 11172:
            cho, rest = divmod(code, 588)
            jung, jong = divmod(rest, 28)
            out.append(_JAMO_KEYS[_CHO[cho]])
            out.append(_JAMO_KEYS[_JUNG[jung]])
            if jong:
                out.append(_JAMO_KEYS[_JONG[jong]])
        elif ch in _JAMO_KEYS:
            out.append(_JAMO_KEYS[ch])
        else:
            out.append(ch)
    return "".join(out)


# ---------------------------------------------------------------------------
# 키 입력 → 한 건의 스캔
# ---------------------------------------------------------------------------
class KeystrokeBuffer:
    """키보드(HID) 입력을 모아 종결 문자(Enter/Tab)에서 한 건으로 확정."""

    def __init__(self, clock=time.perf_counter):
        self._clock = clock
        self._chars: list[str] = []
        self._times: list[float] = []

    def feed(self, char: str) -> None:
        self._chars.append(char)
        self._times.append(self._clock())

    def finish(self) -> tuple[str, float | None] | None:
        """버퍼 확정. (값, 평균 글자 간격 ms) 반환, 비어 있으면 None."""
        if not self._chars:
            return None
        value = "".join(self._chars)
        avg = None
        if len(self._times) >= 2:
            avg = (self._times[-1] - self._times[0]) / (len(self._times) - 1) * 1000.0
        self._chars.clear()
        self._times.clear()
        return value, avg

    def clear(self) -> None:
        self._chars.clear()
        self._times.clear()


# ---------------------------------------------------------------------------
# 스캔 기록 / 세션 통계
# ---------------------------------------------------------------------------
@dataclass
class ScanRecord:
    no: int
    time: datetime
    raw: str
    value: str
    label: Label
    vehicle: str            # 차종 (대장에 없으면 "")
    seen_count: int         # 이 스캔값이 몇 번째로 찍혔는지 (2 이상이면 중복)
    avg_interval_ms: float | None
    source: str
    notes: list[str] = field(default_factory=list)

    @property
    def known_part(self) -> bool:
        return bool(self.vehicle)

    @property
    def duplicate(self) -> bool:
        return self.seen_count > 1

    @property
    def status(self) -> str:
        """'정상' / '형식 오류' / '미등록 품번' / '중복' / '확인 필요' (앞쪽이 우선)."""
        if self.label.error:
            return "형식 오류"
        if not self.known_part:
            return "미등록 품번"
        if self.duplicate:
            return "중복"
        if self.notes:
            return "확인 필요"
        return "정상"

    @property
    def ok(self) -> bool:
        return self.status == "정상"


class ScanSession:
    def __init__(self, catalog: PartCatalog | None = None, settings: Settings | None = None):
        self.catalog = catalog or PartCatalog()
        self.settings = settings or Settings()
        self.records: list[ScanRecord] = []
        self._seen: Counter[str] = Counter()

    def add(self, raw: str, avg_interval_ms: float | None = None,
            source: str = "키보드", now: datetime | None = None) -> ScanRecord:
        st = self.settings
        value = raw.strip("\r\n\t ")
        notes = []
        if contains_hangul(value):
            if st.fix_hangul:
                value = hangul_to_qwerty(value)
                notes.append("한글 입력기 켜짐 → 영문 복원")
            else:
                notes.append("한글 입력기 켜짐")
        if st.uppercase:
            value = value.upper()
        if avg_interval_ms is not None and avg_interval_ms > SCANNER_MAX_AVG_INTERVAL_MS:
            notes.append(f"입력 느림({avg_interval_ms:.0f}ms/자) → 손 입력 의심")
        label = parse_label(value, st.part_len, st.lot_len)
        info = self.catalog.get(label.part) if not label.error else None
        self._seen[value] += 1
        seen_count = self._seen[value]
        rec = ScanRecord(
            no=len(self.records) + 1, time=now or datetime.now(), raw=raw, value=value,
            label=label, vehicle=info.vehicle if info else "", seen_count=seen_count,
            avg_interval_ms=avg_interval_ms, source=source, notes=notes,
        )
        self.records.append(rec)
        return rec

    def refresh_vehicles(self) -> None:
        """품번 대장을 고친 뒤 기존 기록의 차종을 다시 채움."""
        for r in self.records:
            info = self.catalog.get(r.label.part) if not r.label.error else None
            r.vehicle = info.vehicle if info else ""

    def clear(self) -> None:
        self.records.clear()
        self._seen.clear()

    @property
    def total(self) -> int:
        return len(self.records)

    @property
    def unique(self) -> int:
        return len(self._seen)

    @property
    def duplicates(self) -> int:
        return self.total - self.unique

    @property
    def problems(self) -> int:
        return sum(1 for r in self.records if not r.ok)

    def part_summary(self) -> list[tuple[str, str, int, int]]:
        """품번별 (품번, 차종, 스캔 수, 고유 LOT 수). 형식 오류는 제외."""
        scans: Counter[str] = Counter()
        lots: dict[str, set[str]] = {}
        vehicle: dict[str, str] = {}
        for r in self.records:
            if r.label.error:
                continue
            scans[r.label.part] += 1
            lots.setdefault(r.label.part, set()).add(r.label.lot)
            vehicle[r.label.part] = r.vehicle
        return [(p, vehicle[p], scans[p], len(lots[p])) for p in sorted(scans)]

    def save_csv(self, path: str) -> None:
        # utf-8-sig: 엑셀에서 한글 안 깨지게
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["번호", "시각", "품번", "차종", "LOT", "상태", "중복", "형식 오류",
                        "비고", "평균간격ms", "입력", "스캔값", "원본"])
            for r in self.records:
                w.writerow([
                    r.no, r.time.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                    r.label.part_display, r.vehicle, r.label.lot, r.status,
                    "Y" if r.duplicate else "", r.label.error, " / ".join(r.notes),
                    "" if r.avg_interval_ms is None else f"{r.avg_interval_ms:.1f}",
                    r.source, r.value, r.raw,
                ])
