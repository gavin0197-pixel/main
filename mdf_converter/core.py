"""변환 로직 (GUI 없음, 테스트 가능).

- MDF/MF4 → CSV: 채널 선택, 시간 범위, 샘플레이트(리샘플) 지정
- CSV/TXT/TDMS → MF4: 채널 이름 행 · 단위 행 · 데이터 시작 행 · 기준(base) 열 지정, 자동 감지
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

import numpy as np

Progress = Callable[[float, str], None] | None


def _report(progress: Progress, frac: float, msg: str = "") -> None:
    if progress:
        progress(max(0.0, min(1.0, frac)), msg)


# ═════════════════════════════════════════════════════════════════════
#  MDF/MF4 → CSV
# ═════════════════════════════════════════════════════════════════════


@dataclass
class ChannelInfo:
    name: str
    group: int
    index: int
    unit: str
    samples: int
    t_start: float
    t_end: float
    comment: str = ""
    sample_rate: float = 0.0  # 원본 샘플레이트 [Hz] (시간 간격의 중앙값으로 계산)
    text_table: bool = False  # 값 → 글자 변환표가 있는 채널 (상태 신호 후보, 실제 판정은 데이터를 읽은 뒤)

    @property
    def key(self) -> tuple[str, int, int]:
        return (self.name, self.group, self.index)

    @property
    def rate(self) -> float:
        """원본 샘플레이트 [Hz] (샘플이 2개 미만이면 0)."""
        if self.sample_rate > 0:
            return self.sample_rate
        dur = self.t_end - self.t_start
        return (self.samples - 1) / dur if self.samples > 1 and dur > 0 else 0.0

    @property
    def label(self) -> str:
        return f"{self.name} [{self.unit}]" if self.unit else self.name


@dataclass
class GroupInfo:
    group: int
    name: str
    n_channels: int
    samples: int
    t_start: float
    t_end: float
    rate: float


@dataclass
class MdfInfo:
    path: Path
    version: str
    start_time: str
    channels: list[ChannelInfo]
    t_start: float
    t_end: float
    groups: list[GroupInfo] = field(default_factory=list)
    file_size: int = 0

    @property
    def duration(self) -> float:
        return max(0.0, self.t_end - self.t_start)


def open_mdf(path: str | Path):
    from asammdf import MDF

    return MDF(str(path))


def _median_rate(t: np.ndarray) -> float:
    if len(t) < 2:
        return 0.0
    d = np.diff(np.asarray(t, dtype=float))
    d = d[d > 0]
    if not len(d):
        return 0.0
    rate = 1.0 / float(np.median(d))
    # 1000.0000002 같은 부동소수 오차는 정수로 정리
    r = round(rate)
    return float(r) if r and abs(rate - r) < 1e-6 * rate else rate


def scan_mdf(mdf, path: str | Path = "", progress: Progress = None) -> MdfInfo:
    """채널 목록과 각 채널 그룹의 시간 범위·샘플레이트를 읽습니다 (데이터는 시간축만 읽음)."""
    channels: list[ChannelInfo] = []
    groups: list[GroupInfo] = []
    n_groups = len(mdf.groups)
    t_min, t_max = math.inf, -math.inf
    for g, grp in enumerate(mdf.groups):
        _report(progress, g / max(1, n_groups), f"채널 그룹 {g + 1}/{n_groups} 읽는 중")
        master_idx = mdf.masters_db.get(g, -1)
        try:
            cycles = int(grp.channel_group.cycles_nr)
        except Exception:
            cycles = 0
        ts = te = rate = 0.0
        if cycles > 0:
            try:
                t = mdf.get_master(g)
                if len(t):
                    ts, te = float(t[0]), float(t[-1])
                    rate = _median_rate(t)
            except Exception:
                pass
        if cycles > 0:
            t_min, t_max = min(t_min, ts), max(t_max, te)
        for i, ch in enumerate(grp.channels):
            if i == master_idx:
                continue
            name = getattr(ch, "name", "") or f"ch{g}_{i}"
            unit = getattr(ch, "unit", "") or ""
            # 구조체(바이트 배열 컨테이너) 등 자식 채널을 가진 컴포지트는 그대로 둠 (값이 아닌 채널은 추출 시 건너뜀)
            comment = getattr(ch, "comment", "") or ""
            conv = getattr(ch, "conversion", None)
            has_text = conv is not None and getattr(conv, "conversion_type", None) in TEXT_CONVERSIONS
            channels.append(ChannelInfo(name, g, i, str(unit), cycles, ts, te, str(comment), rate, has_text))
        try:
            acq = str(getattr(grp.channel_group, "acq_name", "") or "")
        except Exception:
            acq = ""
        n_ch = len(grp.channels) - (1 if master_idx >= 0 else 0)
        groups.append(GroupInfo(g, acq, n_ch, cycles, ts, te, rate))
    _report(progress, 1.0, "완료")
    if not math.isfinite(t_min):
        t_min = t_max = 0.0
    try:
        start = str(mdf.start_time)
    except Exception:
        start = ""
    try:
        size = Path(path).stat().st_size if path else 0
    except OSError:
        size = 0
    return MdfInfo(Path(path), str(getattr(mdf, "version", "")), start, channels, t_min, t_max, groups, size)


def max_rate(channels: Sequence[ChannelInfo]) -> float:
    """선택한 채널들의 원본 샘플레이트 중 가장 높은 값 (= '원본 그대로' 저장 시 CSV 행 간격)."""
    return max((c.rate for c in channels), default=0.0)


def _num(x: float) -> str:
    if abs(x - round(x)) < 1e-6 * max(1.0, abs(x)):
        return str(int(round(x)))
    return f"{x:.4g}"


def fmt_interval(dt: float) -> str:
    """샘플 간격 표시: 0.005 → '5 ms', 0.0002 → '200 µs', 2 → '2 s'."""
    if dt <= 0 or not math.isfinite(dt):
        return "-"
    if dt >= 1 - 1e-9:
        return f"{_num(dt)} s"
    if dt >= 1e-3 - 1e-12:
        return f"{_num(dt * 1e3)} ms"
    return f"{_num(dt * 1e6)} µs"


def fmt_rate_interval(rate: float) -> str:
    """샘플레이트[Hz]를 샘플 간격으로 표시 (1000 Hz → '1 ms')."""
    return fmt_interval(1.0 / rate) if rate > 0 else "-"


_INTERVAL_RE = re.compile(r"^\s*([0-9]*[.,]?[0-9]+(?:[eE][+-]?\d+)?)\s*(ms|us|µs|μs|s|초)?\s*$", re.I)


def parse_interval(text: str) -> float | None:
    """'5 ms', '5ms', '0.01 s', '200 µs', '5'(단위 없으면 ms) → 초. 해석 못 하면 None."""
    m = _INTERVAL_RE.match(text or "")
    if not m:
        return None
    v = float(m.group(1).replace(",", "."))
    unit = (m.group(2) or "ms").lower()
    scale = {"s": 1.0, "초": 1.0, "ms": 1e-3}.get(unit, 1e-6)
    return v * scale


NICE_INTERVALS = (
    1e-4, 2e-4, 5e-4, 1e-3, 2e-3, 5e-3, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0,
)


def interval_choices(limit_rate: float) -> list[float]:
    """원본 간격(1/limit_rate)보다 긴 샘플 간격 후보 [s] (짧은 순). 원본의 2, 5, 10배 ... 도 포함."""
    if limit_rate <= 0:
        return []
    orig = 1.0 / limit_rate
    cands = {orig * k for k in (2, 4, 5, 10, 20, 50, 100)}
    cands.update(d for d in NICE_INTERVALS if d > orig * (1 + 1e-9))
    # 표시값 기준으로 정리 (333.333 µs → 333.3 µs)
    cands = {parse_interval(fmt_interval(c)) for c in cands if c <= 60}
    return sorted(c for c in cands if c and c > orig * (1 + 1e-9))


# MDF 변환 종류 중 값 → 글자: 7 = 값→글자 표(TABX), 8 = 범위→글자 표(RTABX), 11 = 비트필드→글자
TEXT_CONVERSIONS = {7, 8, 11}
_RANGE_DESC_RE = re.compile(r"~|\.\.|0x[0-9a-f]+\s*-\s*0x[0-9a-f]+", re.I)


@dataclass
class Loaded:
    """읽은 채널. kind = "num"(일반 숫자) / "enum"(상태 신호: values 는 원래 숫자, texts 는 숫자 → 글자)."""
    t: np.ndarray
    values: np.ndarray
    kind: str = "num"
    texts: dict | None = None

    def text_of(self, v) -> str:
        if not self.texts or v is None or (isinstance(v, float) and math.isnan(v)):
            return ""
        return self.texts.get(int(v), "")


def _decode(x) -> str:
    if isinstance(x, bytes):
        return x.decode("utf-8", errors="replace").strip("\x00").strip()
    return str(x).strip()


def classify_text_signal(raw: np.ndarray, phys: np.ndarray) -> tuple[str, dict[int, str]]:
    """값→글자 변환이 붙은 채널을 상태 신호(enum)로 볼지, 사실상 숫자(num)로 볼지 판정.
    - 원래 숫자마다 실제로 붙은 글자를 모음 (변환 종류와 상관없이 데이터 기준)
    - 글자가 '0x0~0xFF:...' 같은 범위 설명뿐이거나, 표에 없는 값(빈 글자)이 절반 이상이거나,
      서로 다른 값이 64개를 넘으면 숫자로 봄 (카운터, CRC 등)"""
    if raw.dtype.kind not in "biuf" or len(raw) == 0:
        return "num", {}
    uniq, first = np.unique(raw, return_index=True)
    texts = {int(u): _decode(phys[i]) for u, i in zip(uniq, first)}
    if len(uniq) > 64:
        return "num", texts
    named = [t for t in texts.values() if t]
    if not named or all(_RANGE_DESC_RE.search(t) for t in named):
        return "num", texts
    inv = np.isin(raw, [u for u, t in texts.items() if not t])
    if inv.mean() >= 0.5:
        return "num", texts
    return "enum", {k: v for k, v in texts.items() if v}


def load_channel(mdf, ch: ChannelInfo, t_start: float | None = None, t_end: float | None = None) -> Loaded | None:
    """숫자 채널은 그대로, 값→글자 채널은 원래 숫자 + 글자표로 읽음. 쓸 수 없는 채널(배열·구조체 등)은 None."""
    sig = mdf.get(ch.name, ch.group, ch.index)
    if t_start is not None or t_end is not None:
        sig = sig.cut(start=t_start, stop=t_end, include_ends=False)
    samples = np.asarray(sig.samples)
    t = np.asarray(sig.timestamps, dtype=float)
    if samples.ndim != 1:
        return None
    if samples.dtype.kind in "biuf":
        return Loaded(t, samples)
    # 글자(또는 숫자·글자 섞임): 변환 전 원래 숫자를 다시 읽음
    raw_sig = mdf.get(ch.name, ch.group, ch.index, raw=True)
    if t_start is not None or t_end is not None:
        raw_sig = raw_sig.cut(start=t_start, stop=t_end, include_ends=False)
    raw = np.asarray(raw_sig.samples)
    if raw.ndim != 1 or raw.dtype.kind not in "biuf" or len(raw) != len(samples):
        return None
    if samples.dtype.kind == "O":
        # 일부 값만 글자(예: 255 → 'Error'), 나머지는 물리값 숫자: 숫자는 물리값, 글자 부분은 빈 값
        vals = np.array([float(x) if isinstance(x, (int, float, np.number)) else np.nan for x in samples])
        if np.isfinite(vals).mean() >= 0.5:
            return Loaded(t, vals)
    kind, texts = classify_text_signal(raw, samples)
    return Loaded(t, raw, kind, texts if kind == "enum" else None)


def load_signal(mdf, ch: ChannelInfo, t_start: float | None = None, t_end: float | None = None):
    """(timestamps, 값) — 숫자로 쓸 수 없으면 None. 상태 신호는 원래 숫자."""
    r = load_channel(mdf, ch, t_start, t_end)
    return None if r is None else (r.t, r.values)


def segments(t: np.ndarray, v: np.ndarray) -> list[tuple[float, float, int]]:
    """상태 신호를 (시작, 끝, 값) 구간으로. 끝은 다음 구간 시작 (마지막은 마지막 샘플 시각)."""
    if len(v) == 0:
        return []
    cut = np.flatnonzero(np.diff(v) != 0) + 1
    starts = np.r_[0, cut]
    ends = np.r_[cut, len(v) - 1]
    return [(float(t[a]), float(t[b]), int(v[a])) for a, b in zip(starts, ends)]


def value_at(t: np.ndarray, y: np.ndarray, x: float) -> float | None:
    """시각 x에서의 값 (CSV 리샘플과 같은 규칙: 실수는 선형 보간, 정수는 직전 값). 범위 밖이면 None."""
    if len(t) == 0 or x < t[0] or x > t[-1]:
        return None
    if y.dtype.kind == "f":
        return float(np.interp(x, t, y))
    i = int(np.searchsorted(t, x, side="right")) - 1
    return float(y[max(0, min(i, len(y) - 1))])


def fmt_value(v: float | None) -> str:
    if v is None:
        return "-"
    if float(v).is_integer() and abs(v) < 1e12:
        return str(int(v))
    return f"{v:.6g}"


def envelope(t: np.ndarray, y: np.ndarray, max_points: int = 4000) -> tuple[np.ndarray, np.ndarray]:
    """그래프용 축소: 구간마다 최소/최대를 남겨 피크가 사라지지 않게 함."""
    n = len(t)
    if n <= max_points:
        return t, y
    bins = max_points // 2
    edges = np.linspace(0, n, bins + 1).astype(int)
    yf = y.astype(float)
    out_t = np.empty(bins * 2)
    out_y = np.empty(bins * 2)
    starts = edges[:-1]
    mins = np.minimum.reduceat(yf, starts)
    maxs = np.maximum.reduceat(yf, starts)
    arg_t0 = t[starts]
    arg_t1 = t[np.maximum(edges[1:] - 1, starts)]
    out_t[0::2], out_t[1::2] = arg_t0, arg_t1
    out_y[0::2], out_y[1::2] = mins, maxs
    return out_t, out_y


MAX_Y_AXES = 5
DEFAULT_Y_AXES = 3


def pick_axis(unit: str, others: dict[str, tuple[str, int]], n_axes: int = MAX_Y_AXES) -> int:
    """미리보기 Y축 자동 배정: 같은 단위가 이미 있으면 그 축, 없으면 안 쓰는 축, 다 쓰면 마지막 축.
    others: {채널 키: (단위, 축 번호)}, n_axes: 사용할 Y축 개수"""
    n_axes = max(1, min(MAX_Y_AXES, n_axes))
    for u, a in others.values():
        if u == unit and a <= n_axes:
            return a
    used = {a for _, a in others.values()}
    for a in range(1, n_axes + 1):
        if a not in used:
            return a
    return n_axes


def time_grid(t_start: float, t_end: float, rate: float) -> np.ndarray:
    if rate <= 0:
        raise ValueError("샘플레이트는 0보다 커야 합니다")
    if t_end < t_start:
        raise ValueError("끝 시간이 시작 시간보다 작습니다")
    n = int(math.floor((t_end - t_start) * rate + 1e-9)) + 1
    return t_start + np.arange(n) / rate


def estimate_rows(
    channels: Sequence[ChannelInfo], t_start: float, t_end: float, rate: float | None
) -> int:
    """CSV 행 수 추정. rate=None 이면 원본 샘플(가장 빠른 채널의 시간축) 기준."""
    if not channels or t_end < t_start:
        return 0
    if rate:
        return int(math.floor((t_end - t_start) * rate + 1e-9)) + 1
    best = 0
    for ch in channels:
        dur = ch.t_end - ch.t_start
        if ch.samples <= 1 or dur <= 0:
            best = max(best, ch.samples)
            continue
        lo, hi = max(t_start, ch.t_start), min(t_end, ch.t_end)
        if hi >= lo:
            best = max(best, int((hi - lo) / dur * (ch.samples - 1)) + 1)
    return best


def common_range(channels: Sequence[ChannelInfo]) -> tuple[float, float] | None:
    """선택한 채널 모두에 값이 있는 시간 구간 (가장 늦은 시작 ~ 가장 이른 끝). 없으면 None."""
    chs = [c for c in channels if c.samples > 0]
    if not chs:
        return None
    lo, hi = max(c.t_start for c in chs), min(c.t_end for c in chs)
    return (lo, hi) if hi >= lo else None


def effective_range(
    channels: Sequence[ChannelInfo], t_start: float, t_end: float, trim_common: bool
) -> tuple[float, float] | None:
    """사용자 시간 범위에 '값 없는 구간 잘라내기'를 적용한 실제 저장 구간."""
    if not trim_common:
        return (t_start, t_end) if t_end >= t_start else None
    cr = common_range(channels)
    if cr is None:
        return None
    lo, hi = max(t_start, cr[0]), min(t_end, cr[1])
    return (lo, hi) if hi >= lo else None


def estimate_csv_bytes(n_rows: int, n_channels: int, bytes_per_value: int = 12) -> int:
    return n_rows * (n_channels + 1) * bytes_per_value


def human_size(n: float) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} GB"


def _resample_to(t: np.ndarray, y: np.ndarray, grid: np.ndarray) -> np.ndarray:
    """실수 채널은 선형 보간, 정수/불리언 채널은 직전 값 유지. 데이터 범위 밖은 빈 칸(NaN)."""
    out = np.full(len(grid), np.nan)
    if len(t) == 0:
        return out
    inside = (grid >= t[0]) & (grid <= t[-1])
    if not inside.any():
        return out
    g = grid[inside]
    if y.dtype.kind == "f":
        out[inside] = np.interp(g, t, y.astype(float))
    else:
        idx = np.searchsorted(t, g, side="right") - 1
        out[inside] = y[np.clip(idx, 0, len(y) - 1)].astype(float)
    return out


HEADER_NAME = "name"          # 이름만
HEADER_NAME_UNIT = "name_unit"  # 이름 [단위]
HEADER_UNIT_ROW = "unit_row"    # 1행 이름, 2행 단위


@dataclass
class CsvOptions:
    t_start: float | None = None
    t_end: float | None = None
    rate: float | None = None          # None = 원본 샘플
    time_from_zero: bool = False       # 첫 행 시간을 0 s로
    time_offset: float = 0.0           # time_from_zero 가 아닐 때: 저장 시간 = 원본 시간 − time_offset
    trim_common: bool = False          # 모든 채널에 값이 있는 구간만 저장 (값 없는 앞/뒤 구간 잘라냄)
    enum_text: bool = True             # 상태 신호는 숫자 열 옆에 '이름_text' 글자 열도 추가
    header: str = HEADER_NAME_UNIT
    delimiter: str = ","
    decimal: str = "."
    encoding: str = "utf-8-sig"       # 엑셀에서 한글이 깨지지 않음
    float_format: str = "%.10g"
    time_name: str = "time"
    chunk_rows: int = 200_000


@dataclass
class ExportResult:
    path: Path
    rows: int
    columns: int
    skipped: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _unique_names(chs: Sequence[ChannelInfo]) -> list[str]:
    counts: dict[str, int] = {}
    for c in chs:
        counts[c.name] = counts.get(c.name, 0) + 1
    names = []
    for c in chs:
        names.append(c.name if counts[c.name] == 1 else f"{c.name} (그룹{c.group})")
    return names


def export_csv(
    mdf,
    channels: Sequence[ChannelInfo],
    out_path: str | Path,
    opt: CsvOptions,
    progress: Progress = None,
    cancel: Callable[[], bool] | None = None,
) -> ExportResult:
    if not channels:
        raise ValueError("추출할 채널을 하나 이상 선택하세요")
    out_path = Path(out_path)
    t0 = opt.t_start
    t1 = opt.t_end
    if t0 is not None and t1 is not None and t1 < t0:
        raise ValueError("끝 시간이 시작 시간보다 작습니다")
    if opt.decimal == opt.delimiter:
        raise ValueError("소수점 기호와 구분자가 같으면 안 됩니다")
    if opt.rate is not None:
        limit = max_rate(channels)
        if opt.rate <= 0:
            raise ValueError("샘플레이트는 0보다 커야 합니다")
        if limit > 0 and opt.rate >= limit * (1 - 1e-9):
            raise ValueError(
                f"샘플 간격은 원본({fmt_rate_interval(limit)})보다 길어야 합니다. 원본 그대로 저장하려면 '원본 그대로'를 고르세요."
            )

    # 1) 신호 읽기
    loaded: list[tuple[ChannelInfo, np.ndarray, np.ndarray]] = []
    enum_texts: dict[int, dict] = {}  # loaded 순번 → 글자표
    skipped: list[str] = []
    notes: list[str] = []
    for k, ch in enumerate(channels):
        if cancel and cancel():
            raise InterruptedError
        _report(progress, 0.4 * k / len(channels), f"읽는 중: {ch.name}")
        try:
            r = load_channel(mdf, ch, t0, t1)
        except Exception as e:  # pragma: no cover - 파일별 예외
            skipped.append(f"{ch.name} ({e})")
            continue
        if r is None:
            skipped.append(f"{ch.name} (값으로 쓸 수 없는 채널)")
            continue
        if r.kind == "enum":
            enum_texts[len(loaded)] = r.texts or {}
        loaded.append((ch, r.t, r.values))
    if not loaded:
        raise ValueError("추출할 수 있는 숫자 채널이 없습니다: " + ", ".join(skipped))

    # 2) 시간축 결정
    lo = min((t[0] for _, t, _ in loaded if len(t)), default=0.0)
    hi = max((t[-1] for _, t, _ in loaded if len(t)), default=0.0)
    if opt.trim_common:
        with_data = [t for _, t, _ in loaded if len(t)]
        if not with_data:
            raise ValueError("선택한 시간 범위에 데이터가 없습니다")
        c_lo, c_hi = max(t[0] for t in with_data), min(t[-1] for t in with_data)
        if len(with_data) < len(loaded) or c_hi < c_lo:
            raise ValueError("선택한 채널 모두에 값이 있는 구간이 없습니다. '값 없는 구간 잘라내기'를 끄거나 채널을 바꾸세요.")
        if c_lo > lo or c_hi < hi:
            notes.append(f"값이 없는 앞/뒤 구간을 잘라 {c_lo:g} ~ {c_hi:g} s 구간만 저장했습니다.")
        lo, hi = c_lo, c_hi
    if opt.rate:
        # 잘라내기를 켜면 공통 구간, 아니면 사용자가 지정한 범위(없으면 데이터 전체)
        start = lo if (t0 is None or opt.trim_common) else t0
        stop = hi if (t1 is None or opt.trim_common) else t1
        grid = time_grid(start, stop, opt.rate)
    else:
        groups = {ch.group for ch, _, _ in loaded}
        # 가장 샘플이 많은(빠른) 채널의 시간축을 사용
        ch_best, grid, _ = max(loaded, key=lambda x: len(x[1]))
        if opt.trim_common:
            grid = grid[(grid >= lo) & (grid <= hi)]
        if len(groups) > 1:
            notes.append(
                f"선택한 채널들의 시간축이 서로 달라서 가장 빠른 채널({ch_best.name})의 시간축에 맞춰 보간했습니다."
            )

    if len(grid) == 0:
        raise ValueError("선택한 시간 범위에 데이터가 없습니다")
    columns = [_resample_to(t, y, grid) if not (len(t) == len(grid) and np.array_equal(t, grid)) else y
               for _, t, y in loaded]
    chs = [c for c, _, _ in loaded]
    names = _unique_names(chs)
    header = [opt.time_name + (" [s]" if opt.header == HEADER_NAME_UNIT else "")]
    units = ["s"]
    text_after: dict[int, dict] = {}  # 숫자 열 순번 → 글자표 (그 뒤에 글자 열)
    for j, (n, c) in enumerate(zip(names, chs)):
        header.append(f"{n} [{c.unit}]" if (opt.header == HEADER_NAME_UNIT and c.unit) else n)
        units.append(c.unit)
        if opt.enum_text and j in enum_texts:
            text_after[j] = enum_texts[j]
            header.append(f"{n}_text")
            units.append("text")
    unit_row = units if opt.header == HEADER_UNIT_ROW else None
    if opt.time_from_zero and len(grid):
        time_col = grid - grid[0]
    elif opt.time_offset:
        time_col = grid - opt.time_offset
    else:
        time_col = grid

    # 3) 쓰기 (덩어리 단위)
    n = len(grid)
    with open(out_path, "w", newline="", encoding=opt.encoding) as f:
        w = csv.writer(f, delimiter=opt.delimiter, lineterminator="\n")
        w.writerow(header)
        if unit_row:
            w.writerow(unit_row)
        step = max(1, opt.chunk_rows)
        for s in range(0, n, step):
            if cancel and cancel():
                raise InterruptedError
            _report(progress, 0.4 + 0.6 * s / max(1, n), f"쓰는 중: {s:,}/{n:,} 행")
            e = min(n, s + step)
            if not text_after:
                block = np.column_stack([time_col[s:e]] + [np.asarray(c[s:e], dtype=float) for c in columns])
                buf = io.StringIO()
                np.savetxt(buf, block, fmt=opt.float_format, delimiter="\x00")
                text = buf.getvalue().replace("nan", "")
                if opt.decimal != ".":
                    text = text.replace(".", opt.decimal)
                f.write(text.replace("\x00", opt.delimiter))
            else:
                f.write(_rows_with_text(time_col[s:e], [c[s:e] for c in columns], text_after, opt))
    _report(progress, 1.0, "완료")
    return ExportResult(out_path, n, len(header), skipped, notes)


def _num_strings(a: np.ndarray, opt: CsvOptions) -> np.ndarray:
    out = np.char.mod(opt.float_format, np.asarray(a, dtype=float))
    out = np.where(np.char.find(out, "nan") >= 0, "", out)
    return np.char.replace(out, ".", opt.decimal) if opt.decimal != "." else out


def _csv_quote(text: str, delim: str) -> str:
    if any(ch in text for ch in (delim, '"', "\n", "\r")):
        return '"' + text.replace('"', '""') + '"'
    return text


def _rows_with_text(time_col, columns, text_after: dict[int, dict], opt: CsvOptions) -> str:
    """상태 신호 글자 열이 섞인 덩어리를 CSV 문자열로 (숫자 부분의 소수점만 바꿈)."""
    cols = [_num_strings(time_col, opt)]
    for j, c in enumerate(columns):
        cols.append(_num_strings(c, opt))
        if j in text_after:
            table = {k: _csv_quote(v, opt.delimiter) for k, v in text_after[j].items()}
            cf = np.asarray(c, dtype=float)
            ok = np.isfinite(cf)
            keys = np.zeros(len(cf), dtype=np.int64)
            keys[ok] = cf[ok].astype(np.int64)
            cols.append(_map_texts(keys, ok, table).astype(str))
    line = cols[0]
    for c in cols[1:]:
        line = np.char.add(np.char.add(line, opt.delimiter), c)
    return "\n".join(line.tolist()) + "\n" if len(line) else ""


def _map_texts(keys: np.ndarray, ok: np.ndarray, table: dict) -> np.ndarray:
    out = np.full(len(keys), "", dtype=object)
    for k, v in table.items():
        out[ok & (keys == k)] = v
    return out


# ═════════════════════════════════════════════════════════════════════
#  CSV/TXT/TDMS → MF4
# ═════════════════════════════════════════════════════════════════════

TIME_NAME_RE = re.compile(
    r"^(t|time|times|timestamp|timestamps|zeit|시간|시각|sec|seconds|time\s*\[.*\]|time\s*\(.*\)|time_s|time_sec)$",
    re.I,
)
_NUM_RE = re.compile(r"^[+-]?(\d+([.,]\d*)?|[.,]\d+)([eE][+-]?\d+)?$")
_UNIT_HINT_RE = re.compile(r"^\[.*\]$|^\(.*\)$")
TIME_UNITS = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "µs": 1e-6, "ns": 1e-9, "min": 60.0, "h": 3600.0}


def _is_num(s: str) -> bool:
    return bool(_NUM_RE.match(s.strip()))


@dataclass
class TextFormat:
    encoding: str = "utf-8"
    delimiter: str = ","
    decimal: str = "."


@dataclass
class TableLayout:
    header_row: int = 1        # 1부터 셈, 0 = 이름 행 없음
    unit_row: int = 0          # 0 = 없음
    data_start: int = 2        # 1부터 셈
    base_col: int = 1          # 1부터 셈, 0 = 없음(행 번호 × dt)
    base_scale: float = 1.0    # 기준 열 값 × 배율 = 초
    dt: float = 1.0            # base_col=0 일 때 샘플 간격 [s]


def detect_format(path: str | Path, n_bytes: int = 256 * 1024) -> TextFormat:
    raw = Path(path).read_bytes()[:n_bytes]
    enc = "utf-8"
    for cand in ("utf-8-sig", "utf-8", "cp949", "latin-1"):
        try:
            raw.decode(cand)
            enc = cand
            break
        except UnicodeDecodeError:
            # 잘린 다중바이트 문자 때문일 수 있으므로 끝 몇 바이트 무시하고 재시도
            try:
                raw[:-4].decode(cand)
                enc = cand
                break
            except UnicodeDecodeError:
                continue
    if enc == "utf-8" and raw.startswith(b"\xef\xbb\xbf"):
        enc = "utf-8-sig"
    text = raw.decode(enc, errors="replace")
    lines = [ln for ln in text.splitlines()[:200] if ln.strip()]
    best, best_score = ",", -1.0
    for d in (",", ";", "\t", "|"):
        counts = [ln.count(d) for ln in lines[-100:]]
        if not counts or max(counts) == 0:
            continue
        common = max(set(counts), key=counts.count)
        score = counts.count(common) / len(counts) * (1 + min(common, 50) / 50)
        if common > 0 and score > best_score:
            best, best_score = d, score
    if best_score < 0 and lines and len(lines[-1].split()) > 1:
        best = " "
    dec = "."
    if best in (";", "\t", " ", "|"):
        cells = [c.strip() for ln in lines[-50:] for c in _split(ln, best)]
        comma = sum(bool(re.match(r"^[+-]?\d+,\d+([eE][+-]?\d+)?$", c)) for c in cells)
        dot = sum(bool(re.match(r"^[+-]?\d*\.\d+([eE][+-]?\d+)?$", c)) for c in cells)
        if comma > dot:
            dec = ","
    return TextFormat(enc, best, dec)


def _split(line: str, delim: str) -> list[str]:
    if delim == " ":
        return line.split()
    return next(csv.reader([line], delimiter=delim))


def read_head(path: str | Path, fmt: TextFormat, n_rows: int = 60) -> list[list[str]]:
    rows: list[list[str]] = []
    with open(path, "r", encoding=fmt.encoding, errors="replace", newline="") as f:
        for line in f:
            rows.append([c.strip() for c in _split(line.rstrip("\r\n"), fmt.delimiter)] if line.strip() else [])
            if len(rows) >= n_rows:
                break
    return rows


def _row_numeric_ratio(row: list[str]) -> float:
    cells = [c for c in row if c != ""]
    if not cells:
        return 0.0
    return sum(_is_num(c) for c in cells) / len(cells)


def _looks_like_unit_row(row: list[str]) -> bool:
    """단위 행처럼 보이는지: 숫자가 없고, 칸이 비었거나 짧은 단위 기호(s, V, km/h, [rpm] 등)뿐."""
    if not row or _row_numeric_ratio(row) > 0:
        return False
    cells = [c for c in row if c != ""]
    return all(bool(_UNIT_HINT_RE.match(c)) or (len(c) <= 8 and " " not in c) for c in cells)


def _guess_time_scale(name: str, unit: str) -> float:
    u = unit.strip().strip("[]()").strip().lower()
    if u in TIME_UNITS:
        return TIME_UNITS[u]
    m = re.search(r"[\[(]\s*(ms|us|µs|ns|s|min|h)\s*[\])]", name, re.I)
    if m:
        return TIME_UNITS[m.group(1).lower()]
    return 1.0


def detect_layout(rows: list[list[str]], fmt: TextFormat | None = None) -> TableLayout:
    """앞부분 행들로 채널 이름 행, 단위 행, 데이터 시작 행, 기준 열을 추정합니다."""
    dec = fmt.decimal if fmt else "."
    n = len(rows)
    data_start = None
    for i in range(n):
        if _row_numeric_ratio(rows[i]) >= 0.5:
            nxt = [r for r in rows[i : i + 5] if r]
            if all(_row_numeric_ratio(r) >= 0.5 for r in nxt):
                data_start = i
                break
    if data_start is None:
        return TableLayout()
    ncols = len(rows[data_start])
    text_rows = [
        j for j in range(data_start)
        if rows[j] and _row_numeric_ratio(rows[j]) < 0.5 and len(rows[j]) >= max(2, ncols // 2)
    ]
    header = unit = 0
    if text_rows:
        last = text_rows[-1]
        if (
            len(text_rows) >= 2
            and text_rows[-2] == last - 1
            and last == data_start - 1
            and _looks_like_unit_row(rows[last])
        ):
            header, unit = last, last + 1  # 1부터 셈: 이름 행 = last(0부터 last-1), 단위 행 = last+1
        else:
            header = last + 1
    names = rows[header - 1] if header else []
    units = rows[unit - 1] if unit else []

    base = 0
    for c in range(ncols):
        nm = names[c] if c < len(names) else ""
        bare = re.sub(r"\s*[\[(].*[\])]\s*$", "", nm).strip()
        if TIME_NAME_RE.match(nm.strip()) or TIME_NAME_RE.match(bare):
            base = c + 1
            break
    if not base:
        sample = [r for r in rows[data_start:] if r]
        for c in range(ncols):
            try:
                vals = [float(r[c].replace(dec, ".") if dec != "." else r[c]) for r in sample if c < len(r)]
            except ValueError:
                continue
            if len(vals) >= 2 and all(b > a for a, b in zip(vals, vals[1:])):
                base = c + 1
                break
    scale = 1.0
    if base:
        nm = names[base - 1] if base - 1 < len(names) else ""
        un = units[base - 1] if base - 1 < len(units) else ""
        scale = _guess_time_scale(nm, un)
    return TableLayout(header, unit, data_start + 1, base, scale)


@dataclass
class ChannelData:
    name: str
    unit: str
    values: np.ndarray
    texts: dict | None = None  # 상태 신호: 숫자 → 글자 (MF4에 값→글자 변환표로 씀)


@dataclass
class GroupData:
    name: str
    timestamps: np.ndarray
    channels: list[ChannelData]
    notes: list[str] = field(default_factory=list)


def _to_seconds(col, scale: float):
    import pandas as pd

    num = pd.to_numeric(col, errors="coerce")
    if num.notna().mean() >= 0.95:
        return num.to_numpy(dtype=float) * scale, None
    try:
        dt = pd.to_datetime(col, errors="coerce", format="mixed")
    except (TypeError, ValueError):  # 오래된 pandas
        dt = pd.to_datetime(col, errors="coerce")
    if dt.notna().mean() >= 0.95:
        secs = (dt - dt.dropna().iloc[0]).dt.total_seconds().to_numpy(dtype=float)
        return secs, "기준 열을 날짜/시각으로 읽어 첫 행부터의 경과 초로 바꿨습니다."
    raise ValueError("기준 열이 숫자나 날짜/시각이 아닙니다. 다른 열을 선택하세요.")


def read_text_table(
    path: str | Path, fmt: TextFormat, lay: TableLayout, progress: Progress = None
) -> GroupData:
    import pandas as pd

    _report(progress, 0.05, "파일 읽는 중")
    head = read_head(path, fmt, max(lay.header_row, lay.unit_row, 1) + 1)
    names = head[lay.header_row - 1] if lay.header_row and lay.header_row <= len(head) else []
    units = head[lay.unit_row - 1] if lay.unit_row and lay.unit_row <= len(head) else []
    sep = r"\s+" if fmt.delimiter == " " else fmt.delimiter
    df = pd.read_csv(
        path,
        sep=sep,
        header=None,
        skiprows=max(0, lay.data_start - 1),
        encoding=fmt.encoding,
        decimal=fmt.decimal,
        dtype=str,
        skip_blank_lines=True,
        engine="python" if sep == r"\s+" else "c",
        keep_default_na=False,
        na_values=[""],
        encoding_errors="replace",
    )
    _report(progress, 0.5, f"{len(df):,} 행 읽음, 숫자로 변환 중")
    df = df.dropna(how="all")
    notes: list[str] = []
    ncol = df.shape[1]

    def col_name(c: int) -> str:
        nm = names[c].strip() if c < len(names) else ""
        return nm or f"col{c + 1}"

    def col_unit(c: int) -> str:
        u = units[c].strip() if c < len(units) else ""
        return u.strip("[]()").strip() if _UNIT_HINT_RE.match(u) else u

    if lay.base_col:
        if not 1 <= lay.base_col <= ncol:
            raise ValueError(f"기준 열 번호는 1~{ncol} 사이여야 합니다")
        t, note = _to_seconds(df.iloc[:, lay.base_col - 1].str.replace(fmt.decimal, ".", regex=False)
                              if fmt.decimal != "." else df.iloc[:, lay.base_col - 1], lay.base_scale)
        if note:
            notes.append(note)
        ok = ~np.isnan(t)
        if not ok.all():
            notes.append(f"기준 열 값이 비었거나 숫자가 아닌 {int((~ok).sum())}개 행을 뺐습니다.")
            df = df[ok]
            t = t[ok]
    else:
        t = np.arange(len(df)) * float(lay.dt)
    if len(t) > 1 and np.any(np.diff(t) <= 0):
        notes.append("기준 열이 계속 증가하지 않습니다 (같은 값 또는 감소 구간 있음).")

    chans: list[ChannelData] = []
    skipped = []
    by_name: dict[str, ChannelData] = {}
    text_cols: list[int] = []
    for c in range(ncol):
        if c == lay.base_col - 1:
            continue
        s = df.iloc[:, c]
        if fmt.decimal != ".":
            s = s.str.replace(fmt.decimal, ".", regex=False)
        v = pd.to_numeric(s, errors="coerce")
        if v.notna().sum() == 0:
            if s.notna().sum():
                text_cols.append(c)
            continue
        cd = ChannelData(col_name(c), col_unit(c), v.to_numpy(dtype=float))
        chans.append(cd)
        by_name[_bare_name(cd.name)] = cd
    # 이 프로그램이 저장한 '이름_text' 글자 열 → 짝인 숫자 열의 값→글자 표로 되살림
    restored = []
    for c in text_cols:
        nm = _bare_name(col_name(c))
        pair = by_name.get(nm[:-5]) if nm.lower().endswith("_text") else None
        table = _text_table(pair.values, df.iloc[:, c].to_numpy(dtype=object)) if pair is not None else None
        if table:
            pair.texts = table
            restored.append(pair.name)
        else:
            skipped.append(col_name(c))
    if restored:
        notes.append("글자 열을 값→글자 변환표로 되살린 상태 신호: " + ", ".join(restored))
    if skipped:
        notes.append("숫자가 아니어서 뺀 열: " + ", ".join(skipped))
    base_name = col_name(lay.base_col - 1) if lay.base_col else "time"
    _report(progress, 1.0, "완료")
    return GroupData(Path(path).stem, t, chans, notes + [f"기준: {base_name}"])


def _bare_name(name: str) -> str:
    """'이름 [단위]' → '이름'"""
    return re.sub(r"\s*[\[(][^\[\]()]*[\])]\s*$", "", name.strip())


def _text_table(values: np.ndarray, texts: np.ndarray) -> dict[int, str] | None:
    """숫자 열과 글자 열에서 숫자 → 글자 표를 만듦. 정수가 아니거나 한 숫자에 글자가 여러 개면 None."""
    table: dict[int, str] = {}
    for v, t in zip(values, texts):
        if not isinstance(t, str) or not t or not np.isfinite(v):
            continue
        if v != int(v):
            return None
        if table.setdefault(int(v), t) != t:
            return None
        if len(table) > 256:
            return None
    return table or None


# ── TDMS ─────────────────────────────────────────────────────────────

BASE_AUTO = "(자동)"
BASE_WAVEFORM = "(파형 속성 wf_increment)"
BASE_INDEX = "(행 번호 × dt)"


@dataclass
class TdmsChannelInfo:
    group: str
    name: str
    length: int
    unit: str
    wf_increment: float | None
    dtype: str


def scan_tdms(path: str | Path) -> list[TdmsChannelInfo]:
    from nptdms import TdmsFile

    out = []
    with TdmsFile.open(str(path)) as f:
        for g in f.groups():
            for ch in g.channels():
                p = ch.properties
                inc = p.get("wf_increment")
                out.append(
                    TdmsChannelInfo(
                        g.name, ch.name, len(ch), str(p.get("unit_string", "") or ""),
                        float(inc) if inc not in (None, "") else None, str(ch.dtype),
                    )
                )
    return out


def auto_tdms_base(infos: Iterable[TdmsChannelInfo]) -> str:
    infos = list(infos)
    for i in infos:
        if TIME_NAME_RE.match(i.name.strip()):
            return i.name
    if any(i.wf_increment for i in infos):
        return BASE_WAVEFORM
    return BASE_INDEX


def read_tdms(
    path: str | Path, base: str = BASE_AUTO, dt: float = 1.0, base_scale: float = 1.0, progress: Progress = None
) -> list[GroupData]:
    """TDMS 그룹마다 MF4 채널 그룹 하나. base: 채널 이름 / BASE_WAVEFORM / BASE_INDEX / BASE_AUTO."""
    from nptdms import TdmsFile

    groups: list[GroupData] = []
    f = TdmsFile.read(str(path))
    all_groups = f.groups()
    for gi, g in enumerate(all_groups):
        _report(progress, gi / max(1, len(all_groups)), f"그룹 읽는 중: {g.name}")
        chs = g.channels()
        if not chs:
            continue
        infos = [
            TdmsChannelInfo(g.name, c.name, len(c), str(c.properties.get("unit_string", "") or ""),
                            c.properties.get("wf_increment"), str(c.dtype))
            for c in chs
        ]
        b = auto_tdms_base(infos) if base == BASE_AUTO else base
        names = [c.name for c in chs]
        notes: list[str] = []
        base_ch = None
        if b not in (BASE_WAVEFORM, BASE_INDEX) and b not in names:
            b = auto_tdms_base(infos) if base != BASE_AUTO else BASE_INDEX
            if b not in (BASE_WAVEFORM, BASE_INDEX) and b not in names:
                b = BASE_INDEX
            notes.append(f"그룹 '{g.name}'에 기준 채널 '{base}'이(가) 없어 '{b}'을(를) 사용했습니다.")
        if b in names:
            base_ch = g[b]
            raw = base_ch[:]
            if np.issubdtype(np.asarray(raw).dtype, np.datetime64):
                arr = np.asarray(raw).astype("datetime64[ns]").astype(np.int64)
                t = (arr - arr[0]) / 1e9
                notes.append("기준 채널(날짜/시각)을 경과 초로 바꿨습니다.")
            else:
                t = np.asarray(raw, dtype=float) * base_scale
        data_chs = [c for c in chs if c is not base_ch]
        n = max((len(c) for c in data_chs), default=len(base_ch) if base_ch is not None else 0)
        if b == BASE_WAVEFORM:
            c0 = next((c for c in data_chs if c.properties.get("wf_increment")), data_chs[0] if data_chs else None)
            inc = float(c0.properties.get("wf_increment", dt)) if c0 is not None else dt
            off = float(c0.properties.get("wf_start_offset", 0.0) or 0.0) if c0 is not None else 0.0
            t = off + np.arange(n) * inc
        elif b == BASE_INDEX:
            t = np.arange(n) * float(dt)
        out_chs = []
        skipped = []
        for c in data_chs:
            v = np.asarray(c[:])
            if v.dtype.kind not in "biuf":
                skipped.append(c.name)
                continue
            v = v.astype(float)
            if len(v) != len(t):
                m = min(len(v), len(t))
                notes.append(f"'{c.name}' 길이({len(v)})가 기준({len(t)})과 달라 {m}개로 맞췄습니다.")
                if len(v) < len(t):
                    v = np.concatenate([v, np.full(len(t) - len(v), np.nan)])
                else:
                    v = v[: len(t)]
            out_chs.append(ChannelData(c.name, str(c.properties.get("unit_string", "") or ""), v))
        if skipped:
            notes.append(f"'{g.name}'에서 숫자가 아니어서 뺀 채널: " + ", ".join(skipped))
        notes.append(f"그룹 '{g.name}' 기준: {b}")
        groups.append(GroupData(g.name, np.asarray(t, dtype=float), out_chs, notes))
    _report(progress, 1.0, "완료")
    return groups


# ── MF4 쓰기 ─────────────────────────────────────────────────────────


def _make_signal(Signal, c: ChannelData, timestamps: np.ndarray):
    if not c.texts:
        return Signal(c.values, timestamps, name=c.name, unit=c.unit)
    # 상태 신호: 원래 숫자(정수) + 값→글자 변환표(TABX). 빈 칸은 -1 (표에 없는 값)
    vals = np.where(np.isfinite(c.values), c.values, -1).astype(np.int64)
    lo, hi = vals.min(initial=0), vals.max(initial=0)
    for dt in (np.int8, np.uint8, np.int16, np.uint16, np.int32):
        if np.iinfo(dt).min <= lo and hi <= np.iinfo(dt).max:
            vals = vals.astype(dt)
            break
    conv: dict = {}
    for j, (k, t) in enumerate(sorted(c.texts.items())):
        conv[f"val_{j}"] = k
        conv[f"text_{j}"] = t.encode("utf-8")
    conv["default"] = b""
    return Signal(vals, timestamps, name=c.name, unit=c.unit, conversion=conv)


def write_mf4(groups: Sequence[GroupData], out_path: str | Path, compress: bool = True, progress: Progress = None) -> Path:
    from asammdf import MDF, Signal

    if not any(g.channels for g in groups):
        raise ValueError("MF4로 쓸 숫자 채널이 없습니다")
    mdf = MDF(version="4.10")
    for gi, g in enumerate(groups):
        if not g.channels:
            continue
        _report(progress, 0.8 * gi / max(1, len(groups)), f"채널 그룹 추가: {g.name}")
        sigs = [_make_signal(Signal, c, g.timestamps) for c in g.channels]
        mdf.append(sigs, acq_name=g.name, comment=f"converted from {g.name}")
    _report(progress, 0.85, "저장 중")
    out = mdf.save(str(out_path), overwrite=True, compression=2 if compress else 0)
    mdf.close()
    _report(progress, 1.0, "완료")
    return Path(out)
