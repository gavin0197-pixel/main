from barcode_scanner.core import KeystrokeBuffer, ScanSession, hangul_to_qwerty
from barcode_scanner.label import PartCatalog, Settings, format_part, normalize_part, parse_label

SAMPLE = "461201XJD0GB06S5A0002FF"


def make_session(tmp_path, **settings) -> ScanSession:
    cat = PartCatalog(tmp_path / "parts.csv").load()   # 파일 없으면 기본 품번으로 생성
    return ScanSession(cat, Settings(**settings))


def test_parse_sample():
    lab = parse_label(SAMPLE)
    assert lab.part == "461201XJD0"
    assert lab.part_display == "46120-1XJD0"
    assert lab.lot == "GB06S5A0002FF"
    assert lab.error == ""


def test_parse_errors():
    assert "길이 부족" in parse_label("461201XJD0").error
    assert "LOT 길이" in parse_label(SAMPLE + "X").error
    assert parse_label(SAMPLE + "X", lot_len=0).error == ""
    assert "품번 형식" in parse_label("ABCDE1XJD0GB06S5A0002FF").error


def test_part_format_normalize():
    assert normalize_part(" 46120-1xjd0 ") == "461201XJD0"
    assert format_part("461201XJD0") == "46120-1XJD0"


def test_catalog_roundtrip(tmp_path):
    cat = PartCatalog(tmp_path / "parts.csv").load()
    assert cat.get("46120-1XJD0").vehicle == "eM EV Platform EOP"
    cat.set("46120-AB000", "테스트 차종", "메모")
    cat.save()
    again = PartCatalog(tmp_path / "parts.csv").load()
    assert again.get("46120AB000").vehicle == "테스트 차종"
    assert again.get("46120AB000").memo == "메모"
    # CSV에는 하이픈 표기로 저장
    assert "46120-AB000" in (tmp_path / "parts.csv").read_text(encoding="utf-8-sig")


def test_session_known_unknown_duplicate(tmp_path):
    s = make_session(tmp_path)
    r1 = s.add(SAMPLE, 5.0)
    assert r1.status == "정상" and r1.vehicle == "eM EV Platform EOP"
    r2 = s.add(SAMPLE, 5.0)
    assert r2.duplicate and r2.status == "중복" and s.duplicates == 1
    r3 = s.add("999991ABC0GB06S5A0003FF", 5.0)
    assert r3.status == "미등록 품번"
    r4 = s.add("12345", 5.0)
    assert r4.status == "형식 오류"
    assert s.part_summary() == [
        ("461201XJD0", "eM EV Platform EOP", 2, 1),
        ("999991ABC0", "", 1, 1),
    ]
    s.catalog.set("99999-1ABC0", "신규 차종")
    s.refresh_vehicles()
    assert r3.status == "정상"


def test_hangul_scan_restored_and_uppercased(tmp_path):
    s = make_session(tmp_path)
    # 한글 IME 상태로 스캔: XJD → 텅, GB → 휴, S → ㄴ, A → ㅁ, FF → ㄹㄹ (대소문자 정보 없음)
    korean = "461201텅0휴06ㄴ5ㅁ0002ㄹㄹ"
    r = s.add(korean, 5.0)
    assert r.label.part == "461201XJD0"
    assert r.label.lot == "GB06S5A0002FF"
    assert "한글" in r.notes[0]


def test_slow_input_flagged(tmp_path):
    s = make_session(tmp_path)
    r = s.add(SAMPLE, 200.0)
    assert r.status == "확인 필요"


def test_hangul_to_qwerty():
    assert hangul_to_qwerty("ㅁㅠㅊ123") == "abc123"
    assert hangul_to_qwerty("ㅅㄷㄴㅅ-01") == "test-01"
    assert hangul_to_qwerty("뷁") == "qnpfr"


def test_keystroke_buffer_timing():
    t = iter([0.0, 0.01, 0.02, 0.03])
    buf = KeystrokeBuffer(clock=lambda: next(t))
    for ch in "ABCD":
        buf.feed(ch)
    value, avg = buf.finish()
    assert value == "ABCD"
    assert abs(avg - 10.0) < 1e-6
    assert buf.finish() is None
