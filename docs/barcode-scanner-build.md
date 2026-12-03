# 부품 LOT 스캔 확인기 — 실행 / EXE 빌드 방법 (Windows)

## 1. EXE 받기 (빌드 안 하고 바로 쓰기)

`barcode_scanner/` 쪽 파일이 바뀐 커밋을 푸시하면 GitHub Actions(`Build Barcode Scanner EXE`)가 Windows에서 EXE를 빌드합니다.

1. GitHub 저장소 → **Actions** → **Build Barcode Scanner EXE** → 최신 실행
2. 아래 **Artifacts**의 `Barcode_Scan_Checker_v<버전>` 다운로드 → 압축 풀기 → `Barcode_Scan_Checker_v<버전>.exe` 실행

수동으로 다시 빌드하려면 같은 화면의 **Run workflow** 버튼을 누릅니다.

## 2. 로컬에서 직접 빌드

### 준비 (처음 한 번)

- Python 3.10 이상 설치 (python.org 설치 파일, "Add python.exe to PATH" 체크. tkinter 기본 포함)
- 저장소 받기:

```bash
git clone https://github.com/gavin0197-pixel/main.git
```

```bash
cd main
```

```bash
git checkout claude/stoic-allen-f3r1hk
```

- 패키지 설치 (`pyserial`은 COM 모드용, 키보드 모드만 쓸 거면 생략 가능):

```bash
python -m pip install pyinstaller pyserial pytest
```

### 파이썬으로 바로 실행 (빌드 전 확인)

```bash
python -m barcode_scanner
```

### 테스트

```bash
python -m pytest -q tests/test_barcode_core.py
```

### EXE 빌드

```bash
python build_scanner_exe.py
```

결과: `dist\Barcode_Scan_Checker_v<버전>.exe` (단일 파일, 파이썬 없는 PC에서도 실행)

## 3. 사용 순서

1. UV-7200 USB 수신기를 PC에 꽂음 (기본은 키보드 모드라 드라이버 불필요)
2. 메모장에 스캔해서 글자가 찍히는지 먼저 확인
3. 프로그램 실행 → 창을 클릭해 활성화한 상태에서 스캔
4. 초록 = 정상, 노랑 = 중복, 주황 = 미등록 품번(목록 더블클릭 → 차종 등록), 빨강 = 형식 오류 / 한글 입력기 / 손 입력 의심
   품번 대장 `parts.csv`는 EXE와 같은 폴더에 생기므로, EXE를 옮길 때 같이 옮기세요
5. 필요하면 **CSV 저장**

COM 모드로 쓰려면 사용설명서의 설정 바코드로 스캐너를 USB-COM 모드로 바꾼 뒤,
장치 관리자 → 포트(COM & LPT)에서 번호 확인 → 프로그램에서 포트 선택 → "시리얼(COM) 모드" 선택.

## 4. 문제 해결

| 증상 | 원인 / 해결 |
|---|---|
| `ㅁㅠㅊ`처럼 한글로 찍힘 | 한글 입력기 켜짐. 프로그램이 자동 복원하지만 대소문자는 복원 불가 → 한/영 키로 영문 전환 권장 |
| 대소문자가 뒤집힘 | Caps Lock 켜짐 |
| 아무것도 안 찍힘 | 프로그램 창이 활성 상태인지, 메모장에서는 찍히는지 확인. 수신기 재연결 |
| 한 번 스캔에 두 줄 | 스캐너 종결 문자가 CR+LF 또는 Enter+Tab. 설정 바코드로 Enter 하나만 보내게 변경 |
| Windows가 EXE 실행을 막음 | 서명 없는 EXE라 SmartScreen 경고 → "추가 정보" → "실행" |
| 백신이 EXE를 잡음 | PyInstaller EXE 오탐이 흔함. 파이썬으로 직접 실행(`python -m barcode_scanner`)하면 됨 |
| COM 모드 선택 시 "pyserial 필요" | `python -m pip install pyserial` 후 다시 빌드 |
