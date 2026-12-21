"""MDF ↔ CSV 변환기 Windows EXE 빌드 스크립트 (PyInstaller).

    pip install pyinstaller asammdf npTDMS matplotlib pandas
    python build_mdf_exe.py

결과: dist/MDF_CSV_Converter_v<버전>.exe  (파이썬 없이 실행되는 단일 파일)
버전은 mdf_converter/__init__.py 의 __version__ 에서 읽습니다.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from mdf_converter import APP_NAME, APP_NAME_ASCII, __version__  # noqa: E402


def write_version_file(path: Path) -> None:
    t = tuple(([int(p) for p in __version__.split(".")] + [0, 0, 0, 0])[:4])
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
    build = ROOT / "build" / "mdf"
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
        # asammdf 의 GUI(PySide6) 부분은 쓰지 않으므로 제외해 용량을 줄임
        "--exclude-module", "asammdf.gui",
        "--exclude-module", "PySide6",
        "--exclude-module", "PyQt5",
        "--exclude-module", "PyQt6",
        "--collect-submodules", "asammdf.blocks",
        "--hidden-import", "matplotlib.backends.backend_tkagg",
        "--hidden-import", "PIL._tkinter_finder",  # 그래프 도구 모음 아이콘 (없으면 시작 시 오류)
        str(ROOT / "run_mdf.py"),
    ]
    assets = ROOT / "mdf_converter" / "assets"
    if (assets / "icon.ico").exists():  # scripts/make_mdf_icon.py 로 생성
        sep = ";" if sys.platform == "win32" else ":"
        cmd[-1:-1] = ["--icon", str(assets / "icon.ico"),
                      "--add-data", f"{assets}{sep}mdf_converter/assets"]
    if sys.platform == "win32":
        cmd[-1:-1] = ["--version-file", str(vfile)]
    print(" ".join(cmd))
    subprocess.run(cmd, check=True, cwd=ROOT)
    print(f"\nDone: dist/{name}{'.exe' if sys.platform == 'win32' else ''}")


if __name__ == "__main__":
    main()
