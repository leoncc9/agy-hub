"""Generate crisp multi-resolution Windows .ico and .png icons for Antigravity Pro Hub."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw


def build_icon_image(size: int = 256) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded midnight-navy badge background
    margin = int(size * 0.06)
    radius = int(size * 0.22)
    draw.rounded_rectangle(
        [margin, margin, size - margin, size - margin],
        radius=radius,
        fill=(15, 23, 42, 255),
        outline=(56, 189, 248, 170),
        width=max(2, size // 42),
    )

    # Subtle inner radial-like glow square
    inner = int(size * 0.12)
    draw.rounded_rectangle(
        [inner, inner, size - inner, size - inner],
        radius=int(size * 0.17),
        fill=(20, 32, 54, 235),
    )

    cx = size / 2
    # Three stacked isometric diamonds (representing multi-account Pro stack)
    def diamond(cy: float, rx: float, ry: float) -> list[tuple[float, float]]:
        return [(cx, cy - ry), (cx + rx, cy), (cx, cy + ry), (cx - rx, cy)]

    rx = size * 0.30
    ry = size * 0.135
    stroke = max(2, int(size * 0.036))

    # Bottom layer (Emerald)
    pts_bot = diamond(size * 0.65, rx, ry)
    draw.line([pts_bot[3], pts_bot[2], pts_bot[1]], fill=(52, 211, 153, 255), width=stroke, joint="curve")

    # Middle layer (Teal-Cyan)
    pts_mid = diamond(size * 0.51, rx, ry)
    draw.line([pts_mid[3], pts_mid[2], pts_mid[1]], fill=(34, 211, 238, 255), width=stroke, joint="curve")

    # Top layer (Bright Sky Cyan filled + crisp rim)
    pts_top = diamond(size * 0.36, rx, ry)
    draw.polygon(pts_top, fill=(56, 189, 248, 235), outline=(186, 230, 253, 255))

    # Tiny bright green status dot at top-right corner of badge (symbolizing active 5h pulse)
    dot_r = size * 0.065
    dot_x = size * 0.77
    dot_y = size * 0.23
    draw.ellipse(
        [dot_x - dot_r, dot_y - dot_r, dot_x + dot_r, dot_y + dot_r],
        fill=(52, 211, 153, 255),
        outline=(15, 23, 42, 255),
        width=max(1, size // 64),
    )
    return img


def generate_icons(out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / "app_icon.png"
    ico_path = out_dir / "app_icon.ico"

    master = build_icon_image(256)
    master.save(png_path, format="PNG")
    master.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return ico_path, png_path


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    ico, png = generate_icons(here)
    print(f"Generated: {ico} and {png}")
