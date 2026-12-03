"""스캔 값 처리 로직 (GUI와 분리, 테스트 가능).

UV-7200 같은 USB 스캐너는 기본적으로 '키보드 입력(HID)' 방식이라
바코드 내용을 키 입력처럼 빠르게 보내고 끝에 Enter를 붙입니다.
여기서는 그 입력을 모아 한 건의 스캔으로 만들고, 형식 검사와 통계를 냅니다.
"""

from __future__ import annotations

import csv
import time
from dataclasses import dataclass, field
from datetime import datetime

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
# 형식 추정 / 체크디지트 검사
# ---------------------------------------------------------------------------
def gtin_check_ok(digits: str) -> bool:
    """EAN-8 / UPC-A(12) / EAN-13 / GTIN-14 체크디지트 검사."""
    if not digits.isdigit() or len(digits) not in (8, 12, 13, 14):
        return False
    body, check = digits[:-1], int(digits[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def classify(value: str) -> tuple[str, str]:
    """(형식 추정, 검사 결과) 반환.

    HID(키보드) 모드에서는 스캐너가 바코드 종류를 알려주지 않으므로 '추정'입니다.
    정확한 종류가 필요하면 스캐너 설정 바코드로 AIM ID / Code ID 접두어 전송을 켜야 합니다.
    """
    if not value:
        return "빈 값", "오류"
    if value.isdigit():
        names = {8: "EAN-8", 12: "UPC-A", 13: "EAN-13", 14: "GTIN-14(ITF-14)"}
        if len(value) in names:
            return names[len(value)], ("정상" if gtin_check_ok(value) else "체크디지트 불일치")
        return f"숫자 {len(value)}자리", "-"
    if value.lower().startswith(("http://", "https://")):
        return "URL (QR 추정)", "-"
    if len(value) > 48 or "\n" in value:
        return "긴 문자열 (2D 추정)", "-"
    return "문자열 (Code128/39 등)", "-"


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
    kind: str
    check: str
    duplicate: bool
    avg_interval_ms: float | None
    source: str
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.check in ("정상", "-") and not self.notes


class ScanSession:
    def __init__(self, fix_hangul: bool = True):
        self.fix_hangul = fix_hangul
        self.records: list[ScanRecord] = []
        self._seen: dict[str, int] = {}

    def add(self, raw: str, avg_interval_ms: float | None = None,
            source: str = "키보드", now: datetime | None = None) -> ScanRecord:
        value = raw.strip("\r\n\t")
        notes = []
        if contains_hangul(value):
            if self.fix_hangul:
                value = hangul_to_qwerty(value)
                notes.append("한글 입력기 켜짐 → 영문 복원(대소문자 불확실)")
            else:
                notes.append("한글 입력기 켜짐")
        if avg_interval_ms is not None and avg_interval_ms > SCANNER_MAX_AVG_INTERVAL_MS:
            notes.append(f"입력 느림({avg_interval_ms:.0f}ms/자) → 손 입력 의심")
        kind, check = classify(value)
        duplicate = value in self._seen
        self._seen[value] = self._seen.get(value, 0) + 1
        rec = ScanRecord(
            no=len(self.records) + 1, time=now or datetime.now(), raw=raw, value=value,
            kind=kind, check=check, duplicate=duplicate,
            avg_interval_ms=avg_interval_ms, source=source, notes=notes,
        )
        self.records.append(rec)
        return rec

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

    def save_csv(self, path: str) -> None:
        # utf-8-sig: 엑셀에서 한글 안 깨지게
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["번호", "시각", "값", "길이", "형식", "검사", "중복", "평균간격ms", "입력", "비고", "원본"])
            for r in self.records:
                w.writerow([
                    r.no, r.time.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], r.value, len(r.value),
                    r.kind, r.check, "Y" if r.duplicate else "",
                    "" if r.avg_interval_ms is None else f"{r.avg_interval_ms:.1f}",
                    r.source, " / ".join(r.notes), r.raw,
                ])
