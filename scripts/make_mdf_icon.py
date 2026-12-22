"""기존 아이콘 위에 'MDF / to / CSV' 세 줄을 크게 가운데 정렬로 겹쳐 MDF 변환기 아이콘을 만듭니다.

    python scripts/make_mdf_icon.py <원본 아이콘(.ico/.png)> [줄1/줄2/줄3]

결과: mdf_converter/assets/icon.ico (EXE 아이콘), mdf_converter/assets/icon.png (창 아이콘)
모든 크기(16~256 px)에 글자를 넣고, 글자가 아이콘 전체를 채우도록 크기를 맞춥니다.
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


def overlay(base: Image.Image, size: int, lines: list[str]) -> Image.Image:
    """글자 여러 줄을 아이콘 전체에 크게, 가운데 정렬로. 원본 위에 반투명 어두운 막 + 흰 글자(검은 테두리)."""
    im = base.copy()
    shade = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(shade).rounded_rectangle((0, 0, size - 1, size - 1), radius=max(2, size // 8),
                                            fill=(10, 25, 60, 70))
    im = Image.alpha_composite(im, shade)
    d = ImageDraw.Draw(im)
    stroke = max(1, size // 40)
    margin = max(1, size // 32)
    # 가운데 줄('to')은 작게
    scale = [0.62 if ln.lower() == "to" else 1.0 for ln in lines]
    avail_w, avail_h = size - 2 * margin, size - 2 * margin
    px = size
    while px > 4:
        fonts = [_font(max(4, int(px * k))) for k in scale]
        boxes = [d.textbbox((0, 0), ln, font=f, stroke_width=stroke) for ln, f in zip(lines, fonts)]
        gap = max(0, px // 14)
        widths = [b[2] - b[0] for b in boxes]
        heights = [b[3] - b[1] for b in boxes]
        if max(widths) <= avail_w and sum(heights) + gap * (len(lines) - 1) <= avail_h:
            break
        px -= 1
    total = sum(heights) + gap * (len(lines) - 1)
    y = (size - total) / 2
    for ln, f, b, w, h in zip(lines, fonts, boxes, widths, heights):
        d.text(((size - w) / 2 - b[0], y - b[1]), ln, font=f, fill=(255, 255, 255, 255),
               stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
        y += h + gap
    return im


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    lines = sys.argv[2].split("/") if len(sys.argv) > 2 else ["MDF", "to", "CSV"]
    frames = load_frames(Path(sys.argv[1]))
    OUT.mkdir(parents=True, exist_ok=True)
    imgs = [overlay(base_for(frames, s), s, lines) for s in SIZES]
    imgs[-1].save(OUT / "icon.ico", sizes=[(s, s) for s in SIZES], append_images=imgs[:-1])
    imgs[-1].save(OUT / "icon.png")
    print(f"Done: {OUT / 'icon.ico'}, {OUT / 'icon.png'}")


if __name__ == "__main__":
    main()
