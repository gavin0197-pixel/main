"""바코드 스캔 확인기 Windows EXE 빌드 (PyInstaller).

    pip install pyinstaller pyserial
    python build_scanner_exe.py

결과: dist/Barcode_Scan_Checker_v<버전>.exe  (파이썬 없이 실행되는 단일 파일)
버전은 barcode_scanner/__init__.py 의 __version__ 에서 읽습니다.
pyserial 이 설치되어 있으면 시리얼(COM) 모드도 EXE 에 포함됩니다.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from barcode_scanner import APP_NAME, APP_NAME_ASCII, __version__  # noqa: E402
from build_exe import version_tuple  # noqa: E402


def write_version_file(path: Path) -> None:
    t = version_tuple(__version__)
    path.write_text(
        f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('041204B0', [
      StringStruct('FileDescription', {APP_NAME!r}),
      StringStruct('ProductName', {APP_NAME!r}),
      StringStruct('FileVersion', {__version__!r}),
      StringStruct('ProductVersion', {__version__!r}),
      StringStruct('InternalName', {APP_NAME_ASCII!r}),
      StringStruct('OriginalFilename', {APP_NAME_ASCII + '.exe'!r}),
    ])]),
    VarFileInfo([VarStruct('Translation', [0x0412, 1200])])
  ]
)
""",
        encoding="utf-8",
    )


def main() -> None:
    name = f"{APP_NAME_ASCII}_v{__version__}"
    build = ROOT / "build" / "scanner"
    build.mkdir(parents=True, exist_ok=True)
    vfile = build / "version_info.txt"
    write_version_file(vfile)
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", name,
        "--specpath", str(build),
        "--workpath", str(build / "work"),
        "--distpath", str(ROOT / "dist"),
    ]
    if importlib.util.find_spec("serial") is not None:
        cmd += ["--hidden-import", "serial.tools.list_ports"]
    else:
        print("NOTE: pyserial not installed - serial(COM) mode will be disabled in the EXE")
    if sys.platform == "win32":
        cmd += ["--version-file", str(vfile)]
    cmd.append(str(ROOT / "run_scanner.py"))
    print(" ".join(cmd))
    subprocess.run(cmd, check=True, cwd=ROOT)
    print(f"\nDone: dist/{name}{'.exe' if sys.platform == 'win32' else ''}")


if __name__ == "__main__":
    main()
