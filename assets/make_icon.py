"""Generate crisp multi-resolution Windows .ico and .png icons for Antigravity Pro Hub.

Renders an Apple macOS Sequoia / iOS continuous-curve squircle icon at 1024px and
supersamples down with Lanczos filtering for razor-sharp edges at both 256x256 and 16x16.
"""

from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageChops, ImageDraw, ImageFilter

_LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS")


def _lerp_color(
    c0: tuple[int, int, int], c1: tuple[int, int, int], t: float
) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(c0[0] + (c1[0] - c0[0]) * t)),
        int(round(c0[1] + (c1[1] - c0[1]) * t)),
        int(round(c0[2] + (c1[2] - c0[2]) * t)),
    )


def _vertical_gradient_rgba(
    size: int,
    stops: list[tuple[float, tuple[int, int, int, int]]],
) -> Image.Image:
    """Create a smooth vertical RGBA linear gradient image of (size x size)."""
    strip = Image.new("RGBA", (1, size))
    px = strip.load()
    denom = max(1, size - 1)
    for y in range(size):
        t = y / denom
        # Find enclosing stop interval
        col = stops[-1][1]
        for i in range(len(stops) - 1):
            t0, c0 = stops[i]
            t1, c1 = stops[i + 1]
            if t <= t1 or i == len(stops) - 2:
                u = 0.0 if t1 <= t0 else max(0.0, min(1.0, (t - t0) / (t1 - t0)))
                col = (
                    int(round(c0[0] + (c1[0] - c0[0]) * u)),
                    int(round(c0[1] + (c1[1] - c0[1]) * u)),
                    int(round(c0[2] + (c1[2] - c0[2]) * u)),
                    int(round(c0[3] + (c1[3] - c0[3]) * u)),
                )
                break
        px[0, y] = col
    return strip.resize((size, size), Image.Resampling.NEAREST if hasattr(Image, "Resampling") else Image.NEAREST)


def _diagonal_gradient_rgba(
    width: int,
    height: int,
    c_tl: tuple[int, int, int],
    c_mid: tuple[int, int, int],
    c_br: tuple[int, int, int],
    alpha: int = 255,
    bias_x: float = 0.55,
) -> Image.Image:
    """Build a smooth top-left to bottom-right RGBA gradient via compact low-res ramp + Lanczos."""
    # 64x64 ramp upscaled with Lanczos is mathematically silky-smooth and ~250x faster than per-pixel at 1024^2
    gw = 64
    gh = 64
    small = Image.new("RGBA", (gw, gh))
    px = small.load()
    bias_y = 1.0 - bias_x
    for y in range(gh):
        fy = y / (gh - 1)
        for x in range(gw):
            fx = x / (gw - 1)
            t = fx * bias_x + fy * bias_y
            if t < 0.5:
                r, g, b = _lerp_color(c_tl, c_mid, t * 2.0)
            else:
                r, g, b = _lerp_color(c_mid, c_br, (t - 0.5) * 2.0)
            px[x, y] = (r, g, b, alpha)
    return small.resize((width, height), _LANCZOS)


def _radial_glow_layer(
    size: int,
    cx: float,
    cy: float,
    radius: float,
    color: tuple[int, int, int],
    peak_alpha: int,
    falloff: float = 2.0,
) -> Image.Image:
    """Create a smooth radial glow layer without harsh banding."""
    grid = 128
    scale = grid / size
    gx0, gy0 = cx * scale, cy * scale
    gr = max(1e-3, radius * scale)
    small = Image.new("RGBA", (grid, grid), (0, 0, 0, 0))
    px = small.load()
    r, g, b = color
    for y in range(grid):
        dy = y - gy0
        for x in range(grid):
            dx = x - gx0
            dist = math.hypot(dx, dy) / gr
            if dist < 1.0:
                a = int(round(peak_alpha * ((1.0 - dist) ** falloff)))
                if a > 0:
                    px[x, y] = (r, g, b, a)
    return small.resize((size, size), _LANCZOS)


def _squircle_polygon(
    cx: float, cy: float, half_size: float, exponent: float = 4.9, steps: int = 512
) -> list[tuple[float, float]]:
    """Sample a true continuous-curve superellipse (Apple iOS/macOS squircle)."""
    pts: list[tuple[float, float]] = []
    inv_n = 2.0 / exponent
    two_pi = 2.0 * math.pi
    for i in range(steps):
        theta = two_pi * i / steps
        c = math.cos(theta)
        s = math.sin(theta)
        x = cx + half_size * math.copysign(abs(c) ** inv_n, c)
        y = cy + half_size * math.copysign(abs(s) ** inv_n, s)
        pts.append((x, y))
    return pts


def _make_squircle_mask(size: int, margin: float, exponent: float = 4.9) -> Image.Image:
    """Render a 2x-supersampled anti-aliased squircle alpha mask."""
    hi = size * 2
    mask_hi = Image.new("L", (hi, hi), 0)
    draw = ImageDraw.Draw(mask_hi)
    pts = _squircle_polygon(hi / 2.0, hi / 2.0, hi / 2.0 - margin * 2.0, exponent=exponent, steps=512)
    draw.polygon(pts, fill=255)
    return mask_hi.resize((size, size), _LANCZOS)


def _rounded_diamond_polygon(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    corner_frac: float = 0.165,
    arc_steps: int = 18,
) -> list[tuple[float, float]]:
    """Isometric diamond with true affine-invariant quadratic Bezier rounded corners."""
    verts = [
        (cx, cy - ry),  # top
        (cx + rx, cy),  # right
        (cx, cy + ry),  # bottom
        (cx - rx, cy),  # left
    ]
    pts: list[tuple[float, float]] = []
    for i in range(4):
        p_prev = verts[(i - 1) % 4]
        v = verts[i]
        p_next = verts[(i + 1) % 4]
        ax = v[0] + (p_prev[0] - v[0]) * corner_frac
        ay = v[1] + (p_prev[1] - v[1]) * corner_frac
        bx = v[0] + (p_next[0] - v[0]) * corner_frac
        by = v[1] + (p_next[1] - v[1]) * corner_frac
        for step in range(arc_steps + 1):
            t = step / arc_steps
            mt = 1.0 - t
            x = mt * mt * ax + 2.0 * mt * t * v[0] + t * t * bx
            y = mt * mt * ay + 2.0 * mt * t * v[1] + t * t * by
            pts.append((x, y))
    return pts


def _polygon_mask(size: int, pts: list[tuple[float, float]]) -> Image.Image:
    """Render a 2x-supersampled anti-aliased polygon mask."""
    hi = size * 2
    mask_hi = Image.new("L", (hi, hi), 0)
    draw = ImageDraw.Draw(mask_hi)
    draw.polygon([(x * 2.0, y * 2.0) for x, y in pts], fill=255)
    return mask_hi.resize((size, size), _LANCZOS)


def _apply_mask_alpha(img: Image.Image, mask: Image.Image) -> Image.Image:
    """Multiply an RGBA image's alpha channel by an L-mode mask."""
    out = img.copy()
    a = ImageChops.multiply(out.getchannel("A"), mask)
    out.putalpha(a)
    return out


def _draw_frosted_isometric_layer(
    canvas: Image.Image,
    *,
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    depth: float,
    top_colors: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]],
    side_colors: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]],
    glow_color: tuple[int, int, int],
    face_alpha: int = 238,
    rim_top_alpha: int = 165,
    rim_bot_alpha: int = 36,
    glow_alpha: int = 44,
    shadow_alpha: int = 135,
    sheen_alpha: int = 86,
) -> None:
    """Composite one frosted-glass 3D isometric slab onto `canvas` in place."""
    s = canvas.width
    top_pts = _rounded_diamond_polygon(cx, cy, rx, ry, corner_frac=0.17)
    bot_pts = [(x, y + depth) for x, y in top_pts]
    top_mask = _polygon_mask(s, top_pts)
    bot_mask = _polygon_mask(s, bot_pts)

    # 1. Soft dark drop shadow below slab for high-contrast layer separation (even at 16x16)
    shadow_pts = [(x, y + depth + s * 0.024) for x, y in top_pts]
    shadow_mask = _polygon_mask(s, shadow_pts).filter(ImageFilter.GaussianBlur(radius=s * 0.025))
    shadow_layer = Image.new("RGBA", (s, s), (4, 8, 18, shadow_alpha))
    canvas.alpha_composite(_apply_mask_alpha(shadow_layer, shadow_mask))

    # 2. Subtle colored under-glow halo radiating from frosted glass layer
    if glow_alpha > 0:
        glow_mask = top_mask.filter(ImageFilter.GaussianBlur(radius=s * 0.032))
        glow_layer = Image.new("RGBA", (s, s), (*glow_color, glow_alpha))
        canvas.alpha_composite(_apply_mask_alpha(glow_layer, glow_mask))

    # 3. 3D extruded glass thickness (lower lip + side edges)
    # Fill vertical span between top_pts and bot_pts using union of intermediate offsets
    hi = s * 2
    extrude_hi = Image.new("L", (hi, hi), 0)
    edraw = ImageDraw.Draw(extrude_hi)
    extrude_steps = max(4, int(depth / 3))
    for i in range(extrude_steps + 1):
        dy = depth * (i / extrude_steps)
        edraw.polygon([(x * 2.0, (y + dy) * 2.0) for x, y in top_pts], fill=255)
    extrude_mask = extrude_hi.resize((s, s), _LANCZOS)
    side_only_mask = ImageChops.subtract(extrude_mask, top_mask)
    side_grad = _diagonal_gradient_rgba(
        s, s, side_colors[0], side_colors[1], side_colors[2], alpha=248, bias_x=0.72
    )
    canvas.alpha_composite(_apply_mask_alpha(side_grad, side_only_mask))

    # Subtle bottom-edge specular reflection along the lower lip of the glass slab
    lip_mask = ImageChops.subtract(bot_mask, _polygon_mask(s, _rounded_diamond_polygon(cx, cy + depth - s * 0.005, rx * 0.992, ry * 0.992, corner_frac=0.17)))
    lip_mask = ImageChops.multiply(lip_mask, side_only_mask)
    lip_layer = Image.new("RGBA", (s, s), (255, 255, 255, 58))
    canvas.alpha_composite(_apply_mask_alpha(lip_layer, lip_mask))

    # 4. Translucent frosted-glass top surface
    face_grad = _diagonal_gradient_rgba(
        s, s, top_colors[0], top_colors[1], top_colors[2], alpha=face_alpha, bias_x=0.50
    )
    canvas.alpha_composite(_apply_mask_alpha(face_grad, top_mask))

    # 5. Soft upper satin frosted sheen inside top diamond
    y_top = (cy - ry) / s
    y_mid = (cy + ry * 0.18) / s
    sheen_grad = _vertical_gradient_rgba(
        s,
        [
            (0.0, (255, 255, 255, sheen_alpha)),
            (max(0.01, y_top), (255, 255, 255, sheen_alpha)),
            (min(0.99, y_mid), (255, 255, 255, 0)),
            (1.0, (255, 255, 255, 0)),
        ],
    )
    canvas.alpha_composite(_apply_mask_alpha(sheen_grad, top_mask))

    # 6. Crisp white specular glass rim highlight around the top face perimeter
    inset_pts = _rounded_diamond_polygon(cx, cy, rx - s * 0.011, ry - s * 0.0075, corner_frac=0.17)
    inset_mask = _polygon_mask(s, inset_pts)
    rim_mask = ImageChops.subtract(top_mask, inset_mask)
    y_bot = (cy + ry) / s
    rim_grad = _vertical_gradient_rgba(
        s,
        [
            (0.0, (255, 255, 255, rim_top_alpha)),
            (max(0.01, y_top), (255, 255, 255, rim_top_alpha)),
            (min(0.98, (y_top + y_bot) * 0.52), (235, 248, 255, int(rim_top_alpha * 0.58))),
            (min(0.99, y_bot), (210, 238, 255, rim_bot_alpha)),
            (1.0, (210, 238, 255, rim_bot_alpha)),
        ],
    )
    canvas.alpha_composite(_apply_mask_alpha(rim_grad, rim_mask))


def _draw_pulse_dot(canvas: Image.Image, squircle_mask: Image.Image) -> None:
    """Draw the luminous Apple System Green (#30D158) live pulse indicator dot with glow halo."""
    s = canvas.width
    dot_x = s * 0.782
    dot_y = s * 0.218
    dot_r = s * 0.053

    # 1. Soft emerald glow halo (clipped inside squircle)
    halo = _radial_glow_layer(s, dot_x, dot_y, dot_r * 3.3, (48, 209, 88), peak_alpha=110, falloff=2.2)
    canvas.alpha_composite(_apply_mask_alpha(halo, squircle_mask))

    # 2. Delicate live pulse ring around the indicator
    hi = s * 2
    ring_hi = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    rdraw = ImageDraw.Draw(ring_hi)
    ring_r = dot_r * 1.54 * 2.0
    cx2, cy2 = dot_x * 2.0, dot_y * 2.0
    rdraw.ellipse(
        [cx2 - ring_r, cy2 - ring_r, cx2 + ring_r, cy2 + ring_r],
        outline=(74, 222, 128, 78),
        width=max(2, int(s * 0.0075 * 2)),
    )
    ring_img = ring_hi.resize((s, s), _LANCZOS).filter(ImageFilter.GaussianBlur(radius=s * 0.0035))
    canvas.alpha_composite(_apply_mask_alpha(ring_img, squircle_mask))

    # 3. Subtle dark backing ring for contrast separation
    back_hi = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(back_hi)
    br = dot_r * 1.18 * 2.0
    bdraw.ellipse([cx2 - br, cy2 - br, cx2 + br, cy2 + br], fill=(8, 13, 22, 180))
    canvas.alpha_composite(back_hi.resize((s, s), _LANCZOS))

    # 4. Core vibrant Apple System Green (#30D158) dot with modern subtle top-rim sheen
    dot_mask_hi = Image.new("L", (hi, hi), 0)
    mdraw = ImageDraw.Draw(dot_mask_hi)
    dr2 = dot_r * 2.0
    mdraw.ellipse([cx2 - dr2, cy2 - dr2, cx2 + dr2, cy2 + dr2], fill=255)
    dot_mask = dot_mask_hi.resize((s, s), _LANCZOS)

    sphere = Image.new("RGBA", (s, s), (48, 209, 88, 255))
    bbox = (
        int(dot_x - dot_r),
        int(dot_y - dot_r),
        int(dot_x + dot_r),
        int(dot_y + dot_r),
    )
    bw = max(2, bbox[2] - bbox[0])
    bh = max(2, bbox[3] - bbox[1])
    local_grad = _diagonal_gradient_rgba(
        bw, bh, (96, 238, 132), (48, 209, 88), (28, 174, 72), alpha=255, bias_x=0.35
    )
    sphere.paste(local_grad, (bbox[0], bbox[1]))
    # Subtle soft upper glass catchlight (modern iOS/macOS style, not skeuomorphic orb)
    spec = _radial_glow_layer(
        s,
        dot_x - dot_r * 0.18,
        dot_y - dot_r * 0.42,
        dot_r * 0.72,
        (220, 255, 232),
        peak_alpha=110,
        falloff=2.1,
    )
    sphere.alpha_composite(spec)
    # Crisp thin bright rim inside the dot
    dot_in_hi = Image.new("L", (hi, hi), 0)
    idraw = ImageDraw.Draw(dot_in_hi)
    idr2 = (dot_r - s * 0.0055) * 2.0
    idraw.ellipse([cx2 - idr2, cy2 - idr2, cx2 + idr2, cy2 + idr2], fill=255)
    dot_rim = ImageChops.subtract(dot_mask, dot_in_hi.resize((s, s), _LANCZOS))
    sphere.alpha_composite(_apply_mask_alpha(Image.new("RGBA", (s, s), (230, 255, 238, 95)), dot_rim))
    canvas.alpha_composite(_apply_mask_alpha(sphere, dot_mask))


def _render_master_icon(master_size: int = 1024) -> Image.Image:
    """Render the full-detail Apple-grade squircle app icon at `master_size`."""
    s = master_size
    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))

    margin = s * 0.042
    squircle_mask = _make_squircle_mask(s, margin=margin, exponent=4.9)

    # 1. Subtle ambient drop shadow under the squircle silhouette
    shadow_base = Image.new("L", (s, s), 0)
    shadow_base.paste(squircle_mask, (0, int(round(s * 0.010))))
    shadow_blur = shadow_base.filter(ImageFilter.GaussianBlur(radius=s * 0.017))
    # Keep shadow strictly outside the squircle body
    outer_shadow = ImageChops.subtract(shadow_blur, squircle_mask)
    shadow_rgba = Image.new("RGBA", (s, s), (0, 0, 0, 105))
    canvas.alpha_composite(_apply_mask_alpha(shadow_rgba, outer_shadow))

    # 2. Squircle body: Apple Midnight vertical gradient (#141B2D -> #0A0E17)
    body = _vertical_gradient_rgba(
        s,
        [
            (0.0, (24, 33, 54, 255)),
            (0.06, (20, 27, 45, 255)),   # #141B2D
            (0.55, (14, 20, 34, 255)),   # #0E1422
            (0.95, (10, 14, 23, 255)),   # #0A0E17
            (1.0, (8, 12, 20, 255)),
        ],
    )

    # Atmospheric upper Apple Blue studio glow + subtle bottom emerald bounce reflection
    top_bloom = _radial_glow_layer(s, s * 0.50, s * 0.24, s * 0.56, (10, 132, 255), peak_alpha=46, falloff=2.1)
    bot_bloom = _radial_glow_layer(s, s * 0.50, s * 0.80, s * 0.42, (48, 209, 88), peak_alpha=32, falloff=2.2)
    body.alpha_composite(top_bloom)
    body.alpha_composite(bot_bloom)

    # Delicate inner specular top rim highlight (rgba(255, 255, 255, 0.22) fading down the sides)
    inner_mask = _make_squircle_mask(s, margin=margin + s * 0.0085, exponent=4.9)
    rim_mask = ImageChops.subtract(squircle_mask, inner_mask)
    rim_grad = _vertical_gradient_rgba(
        s,
        [
            (0.0, (255, 255, 255, 74)),
            (0.08, (255, 255, 255, 62)),   # ~0.24 specular top rim
            (0.32, (200, 224, 255, 28)),
            (0.75, (148, 185, 230, 14)),
            (1.0, (255, 255, 255, 20)),
        ],
    )
    body.alpha_composite(_apply_mask_alpha(rim_grad, rim_mask))

    # Crisp fine top-edge specular catchlight
    fine_inner = _make_squircle_mask(s, margin=margin + s * 0.0038, exponent=4.9)
    fine_rim = ImageChops.subtract(squircle_mask, fine_inner)
    fine_grad = _vertical_gradient_rgba(
        s,
        [
            (0.0, (255, 255, 255, 92)),
            (0.14, (255, 255, 255, 42)),
            (0.35, (255, 255, 255, 0)),
            (1.0, (255, 255, 255, 0)),
        ],
    )
    body.alpha_composite(_apply_mask_alpha(fine_grad, fine_rim))

    # Mask body to squircle and composite onto canvas
    canvas.alpha_composite(_apply_mask_alpha(body, squircle_mask))

    # 3. Three luminous frosted-glass isometric stacked layers (Pro Hub stack)
    cx = s * 0.50
    rx = s * 0.330
    ry = s * 0.146
    depth = s * 0.030

    # Bottom layer: Apple System Emerald (#30D158)
    _draw_frosted_isometric_layer(
        canvas,
        cx=cx,
        cy=s * 0.634,
        rx=rx,
        ry=ry,
        depth=depth,
        top_colors=((82, 235, 122), (48, 209, 88), (24, 168, 72)),
        side_colors=((32, 172, 74), (21, 138, 60), (14, 102, 46)),
        glow_color=(48, 209, 88),
        face_alpha=240,
        rim_top_alpha=125,
        rim_bot_alpha=36,
        glow_alpha=46,
        shadow_alpha=150,
        sheen_alpha=54,
    )

    # Middle layer: Apple System Sky / Cyan (#64D2FF)
    _draw_frosted_isometric_layer(
        canvas,
        cx=cx,
        cy=s * 0.492,
        rx=rx,
        ry=ry,
        depth=depth,
        top_colors=((148, 234, 255), (100, 210, 255), (38, 184, 242)),
        side_colors=((48, 186, 240), (18, 146, 212), (10, 112, 178)),
        glow_color=(100, 210, 255),
        face_alpha=236,
        rim_top_alpha=160,
        rim_bot_alpha=44,
        glow_alpha=44,
        shadow_alpha=168,
        sheen_alpha=72,
    )

    # Top layer: Luminous Apple Blue (#5AC8FA -> #0A84FF) with crisp white specular edge
    _draw_frosted_isometric_layer(
        canvas,
        cx=cx,
        cy=s * 0.350,
        rx=rx,
        ry=ry,
        depth=depth,
        top_colors=((90, 200, 250), (26, 148, 255), (10, 132, 255)),
        side_colors=((20, 132, 248), (8, 96, 218), (5, 70, 175)),
        glow_color=(10, 132, 255),
        face_alpha=246,
        rim_top_alpha=225,
        rim_bot_alpha=72,
        glow_alpha=54,
        shadow_alpha=178,
        sheen_alpha=106,
    )

    # 4. Crisp vibrant green pulse indicator dot (#30D158) with subtle glow halo
    _draw_pulse_dot(canvas, squircle_mask)

    return canvas


def build_icon_image(size: int = 256) -> Image.Image:
    """Build an anti-aliased RGBA app icon of `size x size`, supersampled from 1024px."""
    master_size = max(1024, size * 2)
    master = _render_master_icon(master_size)
    if size == master_size:
        return master
    return master.resize((size, size), _LANCZOS)


def generate_icons(out_dir: Path) -> tuple[Path, Path]:
    """Generate `app_icon.png` (256x256) and multi-resolution `app_icon.ico`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / "app_icon.png"
    ico_path = out_dir / "app_icon.ico"

    master_1024 = _render_master_icon(1024)
    master_256 = master_1024.resize((256, 256), _LANCZOS)
    master_256.save(png_path, format="PNG", optimize=True)

    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    master_1024.save(ico_path, format="ICO", sizes=ico_sizes)
    return ico_path, png_path


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    ico, png = generate_icons(here)
    print(f"Generated: {ico} and {png}")
