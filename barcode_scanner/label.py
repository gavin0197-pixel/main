"""부품 라벨 바코드 해석: 품번 + LOT 번호, 품번 → 차종 대장.

예) 461201XJD0GB06S5A0002FF
    품번  461201XJD0  (표기 46120-1XJD0, 앞 5자리 숫자 + 뒤 5자리)
    LOT   GB06S5A0002FF
"""

from __future__ import annotations

import csv
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_PART_LEN = 10
DEFAULT_LOT_LEN = 13          # 0 이면 LOT 길이 검사 안 함
PART_RE = re.compile(r"^\d{5}[0-9A-Z]+$")

DEFAULT_PARTS = [("461201XJD0", "eM EV Platform EOP", "")]


def normalize_part(text: str) -> str:
    """'46120-1XJD0', ' 461201xjd0 ' → '461201XJD0'."""
    return re.sub(r"[\s\-]", "", text).upper()


def format_part(part: str) -> str:
    """'461201XJD0' → '46120-1XJD0' (앞 5자리 뒤에 하이픈)."""
    return f"{part[:5]}-{part[5:]}" if len(part) > 5 else part


@dataclass
class Label:
    part: str = ""      # 하이픈 없는 품번
    lot: str = ""
    error: str = ""     # 비어 있으면 형식 정상

    @property
    def part_display(self) -> str:
        return format_part(self.part)


def parse_label(value: str, part_len: int = DEFAULT_PART_LEN,
                lot_len: int = DEFAULT_LOT_LEN) -> Label:
    v = value.strip().upper()
    if len(v) <= part_len:
        return Label(part=v, error=f"길이 부족({len(v)}자) — 품번 {part_len}자 + LOT 필요")
    part, lot = v[:part_len], v[part_len:]
    errors = []
    if not PART_RE.match(part):
        errors.append("품번 형식 이상(앞 5자리 숫자 아님)")
    if not lot.isalnum():
        errors.append("LOT에 영문/숫자 외 문자")
    if lot_len and len(lot) != lot_len:
        errors.append(f"LOT 길이 {len(lot)}자 (기준 {lot_len}자)")
    return Label(part=part, lot=lot, error=" / ".join(errors))


# ---------------------------------------------------------------------------
# 데이터 파일 위치: EXE 옆(빌드본) 또는 저장소 루트(파이썬 실행)
# ---------------------------------------------------------------------------
def data_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


@dataclass
class PartInfo:
    part: str
    vehicle: str
    memo: str = ""


class PartCatalog:
    """품번 → 차종 대장. CSV(품번,차종,비고)로 저장 — 엑셀로 직접 편집 가능."""

    HEADER = ["품번", "차종", "비고"]

    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "parts.csv")
        self.items: dict[str, PartInfo] = {}

    def load(self) -> "PartCatalog":
        self.items.clear()
        if not self.path.exists():
            for p, v, m in DEFAULT_PARTS:
                self.set(p, v, m)
            self.save()
            return self
        with open(self.path, newline="", encoding="utf-8-sig") as f:
            for row in csv.reader(f):
                if not row or row[0].strip() in ("", self.HEADER[0]):
                    continue
                row += ["", ""]
                self.set(row[0], row[1].strip(), row[2].strip())
        return self

    def save(self) -> None:
        with open(self.path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(self.HEADER)
            for info in sorted(self.items.values(), key=lambda i: i.part):
                w.writerow([format_part(info.part), info.vehicle, info.memo])

    def set(self, part: str, vehicle: str, memo: str = "") -> None:
        key = normalize_part(part)
        self.items[key] = PartInfo(key, vehicle, memo)

    def remove(self, part: str) -> None:
        self.items.pop(normalize_part(part), None)

    def get(self, part: str) -> PartInfo | None:
        return self.items.get(normalize_part(part))


@dataclass
class Settings:
    part_len: int = DEFAULT_PART_LEN
    lot_len: int = DEFAULT_LOT_LEN
    uppercase: bool = True
    fix_hangul: bool = True

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or (data_dir() / "scanner_settings.json")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        except (OSError, ValueError, TypeError):
            return cls()

    def save(self, path: Path | None = None) -> None:
        path = path or (data_dir() / "scanner_settings.json")
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
