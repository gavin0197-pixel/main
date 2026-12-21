"""기존 아이콘 위에 아랫첨자처럼 'MDF to CSV' 글자를 겹쳐 MDF 변환기 아이콘을 만듭니다.

    python scripts/make_mdf_icon.py <원본 아이콘(.ico/.png)> [글자]

결과: mdf_converter/assets/icon.ico (EXE 아이콘), mdf_converter/assets/icon.png (창 아이콘)
16~32 px 크기는 글자가 읽히지 않으므로 원본 그대로 두고, 48 px 이상에만 글자를 넣습니다.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "mdf_converter" / "assets"
SIZES = (16, 24, 32, 48, 64, 128, 256)
FONTS = ("arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "NanumGothicBold.ttf", "malgunbd.ttf")


def _font(px: int) -> ImageFont.ImageFont:
    for name in FONTS:
        try:
            return ImageFont.truetype(name, px)
        except OSError:
            continue
    return ImageFont.load_default(px)


def load_frames(path: Path) -> dict[int, Image.Image]:
    """크기별 원본 그림. .ico 는 안에 든 크기들을 그대로 써서 작은 크기도 원래 모양 유지."""
    im = Image.open(path)
    frames: dict[int, Image.Image] = {}
    if getattr(im, "format", "") == "ICO":
        for sz in sorted(im.info.get("sizes", [im.size])):
            im.size = sz
            im.load()
            frames[sz[0]] = im.convert("RGBA").copy()
    else:
        frames[max(im.size)] = im.convert("RGBA")
    return frames


def base_for(frames: dict[int, Image.Image], size: int) -> Image.Image:
    if size in frames:
        return frames[size].resize((size, size), Image.LANCZOS)
    big = frames[max(frames)]
    return big.resize((size, size), Image.LANCZOS)


def badge(base: Image.Image, size: int, text: str) -> Image.Image:
    im = base.copy()
    if size < 48:
        return im
    d = ImageDraw.Draw(im)
    pad = max(1, size // 32)
    max_w = size - 2 * pad
    # 글자 높이는 아이콘의 약 1/5, 폭에 맞게 줄임
    px = max(6, size // 5)
    while px > 5:
        f = _font(px)
        l, t, r, b = d.textbbox((0, 0), text, font=f)
        if r - l + 2 * max(2, size // 24) <= max_w:
            break
        px -= 1
    tw, th = r - l, b - t
    bx = max(2, size // 24)
    by = max(1, size // 40)
    w, h = tw + 2 * bx, th + 2 * by
    x1, y1 = size - pad, size - pad
    x0, y0 = x1 - w, y1 - h
    d.rounded_rectangle((x0, y0, x1, y1), radius=max(2, h // 3), fill=(20, 60, 140, 235),
                        outline=(255, 255, 255, 255), width=max(1, size // 64))
    d.text((x0 + bx - l, y0 + by - t), text, font=f, fill=(255, 255, 255, 255))
    return im


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    text = sys.argv[2] if len(sys.argv) > 2 else "MDF to CSV"
    frames = load_frames(Path(sys.argv[1]))
    OUT.mkdir(parents=True, exist_ok=True)
    imgs = [badge(base_for(frames, s), s, text) for s in SIZES]
    imgs[-1].save(OUT / "icon.ico", sizes=[(s, s) for s in SIZES], append_images=imgs[:-1])
    imgs[-1].save(OUT / "icon.png")
    print(f"Done: {OUT / 'icon.ico'}, {OUT / 'icon.png'}")


if __name__ == "__main__":
    main()
