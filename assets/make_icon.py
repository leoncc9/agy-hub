"""Generate crisp multi-resolution Windows .ico and .png icons for AGY Hub."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw

ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def build_icon_image(size: int = 256) -> Image.Image:
    """Return an RGBA AGY Hub icon at `size`, downsampled from app_icon_master.png when present."""
    master_path = Path(__file__).resolve().parent / "app_icon_master.png"
    if master_path.is_file():
        with Image.open(master_path) as src:
            master = src.convert("RGBA")
        return master if master.size == (size, size) else master.resize((size, size), Image.Resampling.LANCZOS)

    # Minimal pure-Pillow fallback if master PNG is absent
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    m = max(1, int(size * 0.05))
    d.rounded_rectangle([m, m, size - m, size - m], radius=int(size * 0.22), fill=(10, 132, 255, 255))
    d.polygon(
        [(size * 0.50, size * 0.24), (size * 0.72, size * 0.70), (size * 0.50, size * 0.58), (size * 0.28, size * 0.70)],
        fill=(255, 255, 255, 255),
    )
    return img


def generate_icons(out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / "app_icon.png"
    ico_path = out_dir / "app_icon.ico"

    icon_256 = build_icon_image(256)
    icon_256.save(png_path, format="PNG", optimize=True)

    master_path = out_dir / "app_icon_master.png"
    if master_path.is_file():
        with Image.open(master_path) as src:
            master = src.convert("RGBA")
        frames = [master.resize(sz, Image.Resampling.LANCZOS) for sz in ICO_SIZES]
    else:
        frames = [build_icon_image(sz[0]) for sz in ICO_SIZES]
    frames[-1].save(ico_path, format="ICO", append_images=frames[:-1])
    return ico_path, png_path


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    ico, png = generate_icons(here)
    print(f"Generated: {ico} and {png}")
