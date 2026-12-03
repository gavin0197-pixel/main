from barcode_scanner.core import (
    KeystrokeBuffer, ScanSession, classify, gtin_check_ok, hangul_to_qwerty,
)


def test_gtin_check():
    assert gtin_check_ok("8801234567893")      # EAN-13
    assert not gtin_check_ok("8801234567890")
    assert gtin_check_ok("96385074")           # EAN-8
    assert gtin_check_ok("036000291452")       # UPC-A


def test_classify():
    assert classify("8801234567893") == ("EAN-13", "정상")
    assert classify("8801234567890")[1] == "체크디지트 불일치"
    assert classify("https://example.com")[0].startswith("URL")


def test_hangul_to_qwerty():
    assert hangul_to_qwerty("ㅁㅠㅊ123") == "abc123"
    assert hangul_to_qwerty("쇼ㄷㄴㅅ") == "tyest"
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


def test_session_duplicates_and_notes():
    s = ScanSession()
    s.add("8801234567893", 5.0)
    r2 = s.add("8801234567893", 5.0)
    r3 = s.add("ㅁㅠㅊ", 5.0)
    r4 = s.add("1234", 200.0)
    assert r2.duplicate and s.duplicates == 1
    assert r3.value == "abc" and not r3.ok
    assert not r4.ok
    assert s.total == 4 and s.unique == 3
