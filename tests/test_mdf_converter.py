import re
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("pandas")
asammdf = pytest.importorskip("asammdf")

from mdf_converter import __version__, core  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def test_mdf_changelog_has_current_version_on_top():
    text = (ROOT / "mdf_converter" / "CHANGELOG.md").read_text(encoding="utf-8")
    first = re.search(r"^## \[([^\]]+)\]", text, re.M)
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    assert first and first.group(1) == __version__


@pytest.fixture
def mf4(tmp_path):
    from asammdf import MDF, Signal

    t = np.arange(0, 10, 0.001)
    t2 = np.arange(0, 10, 0.1)
    m = MDF()
    m.append([Signal(np.sin(t), t, name="a", unit="V"), Signal((t * 10).astype(np.int32), t, name="cnt")])
    m.append([Signal(t2 * 2, t2, name="a", unit="km/h")])
    p = tmp_path / "x.mf4"
    m.save(p, overwrite=True)
    m.close()
    mdf = core.open_mdf(p)
    yield mdf, core.scan_mdf(mdf, p)
    mdf.close()


def test_scan(mf4):
    _, info = mf4
    assert [(c.name, c.group, c.unit, c.samples) for c in info.channels] == [
        ("a", 0, "V", 10000), ("cnt", 0, "", 10000), ("a", 1, "km/h", 100)]
    assert info.channels[0].rate == 1000 and info.channels[2].rate == 10
    assert info.t_start == 0 and info.t_end == pytest.approx(9.999)
    assert [(g.group, g.n_channels, g.samples, g.rate) for g in info.groups] == [(0, 2, 10000, 1000), (1, 1, 100, 10)]
    assert info.file_size > 0
    assert core.max_rate(info.channels) == 1000 and core.fmt_rate_interval(1000.0) == "1 ms"


def test_interval_format_and_parse():
    assert [core.fmt_interval(x) for x in (0.005, 0.003, 0.0002, 2.0, 0.1)] == ["5 ms", "3 ms", "200 µs", "2 s", "100 ms"]
    assert core.fmt_rate_interval(200) == "5 ms" and core.fmt_rate_interval(0) == "-"
    assert core.parse_interval("5 ms") == pytest.approx(0.005)
    assert core.parse_interval("5") == pytest.approx(0.005)  # 단위 없으면 ms
    assert core.parse_interval("0,1 s") == pytest.approx(0.1)
    assert core.parse_interval("200µs") == pytest.approx(2e-4)
    assert core.parse_interval("abc") is None


def test_interval_choices_only_longer():
    ch = core.interval_choices(1000)  # 원본 1 ms
    assert ch[0] == pytest.approx(0.002) and all(c > 0.001 for c in ch)
    assert all(c > 0.1 for c in core.interval_choices(10))
    assert core.interval_choices(0) == []


def test_export_rejects_rate_not_lower_than_original(mf4, tmp_path):
    mdf, info = mf4
    for bad in (1000, 2000):
        with pytest.raises(ValueError, match="원본"):
            core.export_csv(mdf, info.channels, tmp_path / "o.csv", core.CsvOptions(rate=bad))
    # 10 Hz 채널만 고르면 원본은 10 Hz → 20 Hz 는 안 됨
    with pytest.raises(ValueError, match="원본"):
        core.export_csv(mdf, info.channels[2:], tmp_path / "o.csv", core.CsvOptions(rate=20))


def test_export_resampled_range(mf4, tmp_path):
    mdf, info = mf4
    out = tmp_path / "o.csv"
    r = core.export_csv(mdf, info.channels, out, core.CsvOptions(t_start=2, t_end=3, rate=20))
    lines = out.read_text(encoding="utf-8-sig").splitlines()
    assert r.rows == 21 == len(lines) - 1
    assert lines[0] == "time [s],a (그룹0) [V],cnt,a (그룹1) [km/h]"
    t, a, cnt, a2 = (float(x) for x in lines[1].split(","))
    assert (t, cnt, a2) == (2.0, 20.0, 4.0) and a == pytest.approx(np.sin(2))
    assert lines[-1].startswith("3,")
    # 정수 채널은 직전 값 유지(보간 안 함)
    assert all(float(ln.split(",")[2]).is_integer() for ln in lines[1:])
    assert core.estimate_rows(info.channels, 2, 3, 20) == 21


def test_export_original_rate_and_time_from_zero(mf4, tmp_path):
    mdf, info = mf4
    out = tmp_path / "o.csv"
    r = core.export_csv(mdf, info.channels[:2], out,
                        core.CsvOptions(t_start=1, t_end=1.5, time_from_zero=True, header=core.HEADER_UNIT_ROW))
    lines = out.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0] == "time,a,cnt" and lines[1] == "s,V,"
    assert lines[2].startswith("0,")
    assert r.rows == 501 and not r.notes


def test_roundtrip_csv_autodetect(mf4, tmp_path):
    mdf, info = mf4
    out = tmp_path / "o.csv"
    core.export_csv(mdf, info.channels, out, core.CsvOptions(
        t_start=2, t_end=2.5, rate=100, header=core.HEADER_UNIT_ROW, delimiter=";", decimal=","))
    fmt = core.detect_format(out)
    assert (fmt.delimiter, fmt.decimal) == (";", ",")
    lay = core.detect_layout(core.read_head(out, fmt), fmt)
    assert (lay.header_row, lay.unit_row, lay.data_start, lay.base_col) == (1, 2, 3, 1)
    g = core.read_text_table(out, fmt, lay)
    assert [(c.name, c.unit) for c in g.channels] == [("a (그룹0)", "V"), ("cnt", ""), ("a (그룹1)", "km/h")]
    assert g.timestamps[0] == pytest.approx(2.0) and len(g.timestamps) == 51
    p = core.write_mf4([g], tmp_path / "back.mf4")
    from asammdf import MDF

    with MDF(p) as m:
        s = m.get("cnt")
        assert len(s.samples) == 51 and s.timestamps[0] == pytest.approx(2.0)


def test_detect_layout_with_metadata_and_ms(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text(
        "Test report\nDate,2026-01-01\n\nidx,Time,Speed,Temp\n,ms,rpm,degC\n"
        + "".join(f"{i},{i * 10},{1000 + i},{20 + i * 0.1:.1f}\n" for i in range(20)),
        encoding="cp949",
    )
    fmt = core.detect_format(p)
    lay = core.detect_layout(core.read_head(p, fmt), fmt)
    assert (lay.header_row, lay.unit_row, lay.data_start, lay.base_col) == (4, 5, 6, 2)
    assert lay.base_scale == pytest.approx(1e-3)
    g = core.read_text_table(p, fmt, lay)
    assert g.timestamps[1] == pytest.approx(0.01)
    assert [c.name for c in g.channels] == ["idx", "Speed", "Temp"]


def test_no_base_column_uses_dt(tmp_path):
    p = tmp_path / "n.csv"
    p.write_text("x,y\n1,2\n3,4\n5,6\n", encoding="utf-8")
    fmt = core.detect_format(p)
    lay = core.TableLayout(header_row=1, data_start=2, base_col=0, dt=0.5)
    g = core.read_text_table(p, fmt, lay)
    assert list(g.timestamps) == [0, 0.5, 1.0] and [c.name for c in g.channels] == ["x", "y"]


def test_datetime_base_column(tmp_path):
    p = tmp_path / "d.csv"
    p.write_text("Timestamp,v\n2026-01-01 00:00:00,1\n2026-01-01 00:00:01.5,2\n", encoding="utf-8")
    fmt = core.detect_format(p)
    lay = core.detect_layout(core.read_head(p, fmt), fmt)
    assert lay.base_col == 1
    g = core.read_text_table(p, fmt, lay)
    assert list(g.timestamps) == [0, 1.5]


def test_tdms_to_mf4(tmp_path):
    nptdms = pytest.importorskip("nptdms")
    t = np.arange(0, 2, 0.01)
    p = tmp_path / "x.tdms"
    with nptdms.TdmsWriter(str(p)) as w:
        w.write_segment([
            nptdms.ChannelObject("Meas", "Time", t),
            nptdms.ChannelObject("Meas", "Volt", np.sin(t), properties={"unit_string": "V"}),
            nptdms.ChannelObject("Wave", "Acc", np.cos(t), properties={"wf_increment": 0.005}),
        ])
    groups = core.read_tdms(p)
    assert [g.name for g in groups] == ["Meas", "Wave"]
    assert groups[0].timestamps[1] == pytest.approx(0.01)
    assert groups[1].timestamps[1] == pytest.approx(0.005)
    assert groups[0].channels[0].unit == "V"
    core.write_mf4(groups, tmp_path / "t.mf4")
    from asammdf import MDF

    with MDF(tmp_path / "t.mf4") as m:
        assert {"Volt", "Acc"} <= set(m.channels_db)


def test_envelope_keeps_peaks():
    t = np.arange(100_000, dtype=float)
    y = np.zeros_like(t)
    y[54_321] = 7.0
    et, ey = core.envelope(t, y, 1000)
    assert len(et) <= 1000 and ey.max() == 7.0


@pytest.fixture
def staggered(tmp_path):
    """채널마다 값이 있는 구간이 다른 파일: a 0~10 s, b 2~8 s (둘 다 100 Hz)."""
    from asammdf import MDF, Signal

    ta = np.round(np.arange(0, 10.001, 0.01), 6)
    tb = np.round(np.arange(2, 8.001, 0.01), 6)
    m = MDF()
    m.append([Signal(ta, ta, name="a", unit="s")])
    m.append([Signal(tb * 10, tb, name="b")])
    p = tmp_path / "s.mf4"
    m.save(p, overwrite=True)
    m.close()
    mdf = core.open_mdf(p)
    yield mdf, core.scan_mdf(mdf, p)
    mdf.close()


def _rows(path):
    return [ln.split(",") for ln in Path(path).read_text(encoding="utf-8-sig").splitlines()[1:]]


def test_trim_common_and_zero_offset(staggered, tmp_path):
    mdf, info = staggered
    assert core.common_range(info.channels) == pytest.approx((2, 8))
    assert core.effective_range(info.channels, 0, 10, True) == pytest.approx((2, 8))
    assert core.effective_range(info.channels, 3, 10, True) == pytest.approx((3, 8))
    out = tmp_path / "o.csv"
    # 잘라내기 없음: 앞/뒤에 b 가 빈 칸
    core.export_csv(mdf, info.channels, out, core.CsvOptions())
    rows = _rows(out)
    assert rows[0][2] == "" and rows[-1][2] == ""
    # 잘라내기 + 0 s 시작: 빈 칸 없고 첫 행 0 s, 원래 2 s 의 값
    for rate in (None, 10):
        r = core.export_csv(mdf, info.channels, out,
                            core.CsvOptions(rate=rate, trim_common=True, time_from_zero=True))
        rows = _rows(out)
        assert all(c != "" for row in rows for c in row)
        assert float(rows[0][0]) == 0 and float(rows[0][1]) == pytest.approx(2)
        assert float(rows[-1][0]) == pytest.approx(6) and float(rows[-1][1]) == pytest.approx(8)
        assert r.notes


def test_manual_time_offset(staggered, tmp_path):
    mdf, info = staggered
    out = tmp_path / "o.csv"
    core.export_csv(mdf, info.channels[:1], out, core.CsvOptions(t_start=5, t_end=6, rate=10, time_offset=5))
    rows = _rows(out)
    assert float(rows[0][0]) == 0 and float(rows[0][1]) == pytest.approx(5)
    assert float(rows[-1][0]) == pytest.approx(1)


def test_pick_axis_respects_axis_count():
    others = {"a": ("V", 1), "b": ("rpm", 2)}
    assert core.pick_axis("V", others, 5) == 1           # 같은 단위 → 같은 축
    assert core.pick_axis("bar", others, 5) == 3         # 빈 축
    assert core.pick_axis("bar", others, 2) == 2         # 2개만 쓰면 마지막 축
    full = {str(i): (f"u{i}", i) for i in range(1, 6)}
    assert core.pick_axis("new", full, 5) == 5
    assert core.MAX_Y_AXES == 5


def test_value_at_cursor():
    t = np.array([0.0, 1.0, 2.0])
    assert core.value_at(t, np.array([0.0, 10.0, 20.0]), 1.5) == pytest.approx(15)   # 실수: 보간
    assert core.value_at(t, np.array([0, 10, 20], dtype=np.int32), 1.5) == 10        # 정수: 직전 값
    assert core.value_at(t, np.array([0.0, 1.0, 2.0]), 3.0) is None
    assert core.fmt_value(3.0) == "3" and core.fmt_value(0.1234567) == "0.123457" and core.fmt_value(None) == "-"


@pytest.fixture
def enum_mf4(tmp_path):
    """상태 신호(값→글자 표) + 범위 설명뿐인 카운터 + 일반 숫자."""
    from asammdf import MDF, Signal

    t = np.arange(0, 10, 0.01)
    state = np.where(t < 3, 0, np.where(t < 7, 1, 3)).astype(np.uint8)
    conv = {"val_0": 0, "text_0": b"Off", "val_1": 1, "text_1": b"On, active", "val_2": 2, "text_2": b"Not used",
            "val_3": 3, "text_3": b"Error", "default": b""}
    cnt = (np.arange(len(t)) % 256).astype(np.uint8)
    cnt_conv = {"val_0": 0, "text_0": b"0x0~0xFF:AlvCntValue", "default": b""}
    m = MDF()
    m.append([Signal(state, t, name="sta", conversion=conv), Signal(cnt, t, name="alv", conversion=cnt_conv),
              Signal(t * 2, t, name="spd", unit="rpm")])
    p = tmp_path / "e.mf4"
    m.save(p, overwrite=True)
    m.close()
    mdf = core.open_mdf(p)
    yield mdf, core.scan_mdf(mdf, p)
    mdf.close()


def _csv_rows(path):
    import csv

    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def test_load_enum_channel(enum_mf4):
    mdf, info = enum_mf4
    by = {c.name: c for c in info.channels}
    r = core.load_channel(mdf, by["sta"])
    assert r.kind == "enum" and r.values.dtype.kind in "iu"
    assert r.texts == {0: "Off", 1: "On, active", 3: "Error"}
    segs = core.segments(r.t, r.values)
    assert [v for *_x, v in segs] == [0, 1, 3]
    assert segs[1][0] == pytest.approx(3.0) and segs[1][1] == pytest.approx(7.0)
    # 범위 설명뿐인 표(카운터)는 숫자로
    alv = core.load_channel(mdf, by["alv"])
    assert alv.kind == "num" and alv.values.max() == 255
    assert core.load_channel(mdf, by["spd"]).kind == "num"
    # 커서: 상태 신호는 직전 값
    assert core.value_at(r.t, r.values, 5.004) == 1


def test_export_enum_number_and_text(enum_mf4, tmp_path):
    mdf, info = enum_mf4
    out = tmp_path / "e.csv"
    res = core.export_csv(mdf, info.channels, out, core.CsvOptions(rate=1.0, header=core.HEADER_NAME))
    assert not res.skipped
    rows = _csv_rows(out)
    assert rows[0] == ["time", "sta", "sta_text", "alv", "spd"]
    by_t = {float(r[0]): r for r in rows[1:]}
    assert by_t[1.0][1:3] == ["0", "Off"]
    assert by_t[4.0][1:3] == ["1", "On, active"]  # 쉼표 든 글자는 따옴표로
    assert by_t[8.0][1:3] == ["3", "Error"]
    assert '"On, active"' in out.read_text(encoding="utf-8-sig")
    # 글자 열 끄기
    out2 = tmp_path / "e2.csv"
    core.export_csv(mdf, info.channels, out2, core.CsvOptions(rate=1.0, header=core.HEADER_NAME, enum_text=False))
    assert _csv_rows(out2)[0] == ["time", "sta", "alv", "spd"]


def test_enum_csv_back_to_mf4_restores_table(enum_mf4, tmp_path):
    mdf, info = enum_mf4
    csv_p = tmp_path / "e.csv"
    core.export_csv(mdf, info.channels, csv_p, core.CsvOptions(rate=0.5, delimiter=";", decimal=","))
    fmt = core.detect_format(csv_p)
    lay = core.detect_layout(core.read_head(csv_p, fmt, 30), fmt)
    g = core.read_text_table(csv_p, fmt, lay)
    sta = next(c for c in g.channels if c.name == "sta")
    assert sta.texts == {0: "Off", 1: "On, active", 3: "Error"}
    assert "sta_text" not in [c.name for c in g.channels]
    out = core.write_mf4([g], tmp_path / "back.mf4")
    m2 = core.open_mdf(out)
    info2 = core.scan_mdf(m2, out)
    r = core.load_channel(m2, next(c for c in info2.channels if c.name == "sta"))
    assert r.kind == "enum" and r.texts[1] == "On, active"
    m2.close()
