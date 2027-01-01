"""Generate crisp local Council desktop icon assets (SVG, 256x256 PNG, multi-size ICO).

Design: "Paper & Ink Round Table" minimalist squircle (OpenCode / Linear / Raycast inspired).
Zero external downloads: uses pure Python + Pillow (supersampled 4x for clean AA).
Run: python desktop/generate_icons.py
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ASSETS_DIR = Path(__file__).resolve().parent / "assets"

# Shared geometric constants (256x256 viewBox)
CX = 128.0
CY = 128.0
TILE_X0 = 10.0
TILE_Y0 = 10.0
TILE_SIZE = 236.0
TILE_RX = 56.0

RING_RADIUS = 66.0
RING_STROKE = 20.0
RING_START_DEG = 68.0   # bottom-right end of "C" (screen coords: 0° = 3 o'clock, CW+)
RING_END_DEG = 292.0    # top-right end of "C" (224° sweep)

NODE_TOP_DEG = -35.0
NODE_KEY_DEG = 0.0
NODE_BOT_DEG = 35.0
NODE_ORBIT_R = 10.5
NODE_KEY_R = 13.0

# Palette
BG_START = (24, 24, 27, 255)      # #18181b
BG_END = (15, 15, 18, 255)        # #0f0f12
RIM_COLOR = (255, 255, 255, 26)   # ~rgba(255,255,255,0.10)
RING_WHITE = (250, 250, 250, 255) # #fafafa
NODE_WHITE = (244, 244, 245, 255) # #f4f4f5
NODE_SILVER = (161, 161, 170, 255)# #a1a1aa
NODE_TEAL = (20, 184, 166, 255)   # #14b8a6


def polar(cx: float, cy: float, r: float, deg: float) -> tuple[float, float]:
    rad = math.radians(deg)
    return (cx + r * math.cos(rad), cy + r * math.sin(rad))


def build_svg() -> str:
    """Return a clean, scalable vector SVG matching the raster icon geometry."""
    x1, y1 = polar(CX, CY, RING_RADIUS, RING_START_DEG)
    x2, y2 = polar(CX, CY, RING_RADIUS, RING_END_DEG)
    ntx, nty = polar(CX, CY, RING_RADIUS, NODE_TOP_DEG)
    nkx, nky = polar(CX, CY, RING_RADIUS, NODE_KEY_DEG)
    nbx, nby = polar(CX, CY, RING_RADIUS, NODE_BOT_DEG)

    rim_inset = 1.0
    rim_x = TILE_X0 + rim_inset
    rim_y = TILE_Y0 + rim_inset
    rim_size = TILE_SIZE - rim_inset * 2.0
    rim_rx = TILE_RX - rim_inset

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256" role="img" aria-label="Council">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#18181b"/>
      <stop offset="100%" stop-color="#0f0f12"/>
    </linearGradient>
    <radialGradient id="satin" cx="30%" cy="20%" r="65%">
      <stop offset="0%" stop-color="#ffffff" stop-opacity="0.06"/>
      <stop offset="55%" stop-color="#ffffff" stop-opacity="0.015"/>
      <stop offset="100%" stop-color="#000000" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="keystone-glow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#14b8a6" stop-opacity="0.24"/>
      <stop offset="60%" stop-color="#14b8a6" stop-opacity="0.06"/>
      <stop offset="100%" stop-color="#14b8a6" stop-opacity="0"/>
    </radialGradient>
  </defs>

  <!-- Deep charcoal-obsidian satin squircle tile -->
  <rect x="{TILE_X0:.0f}" y="{TILE_Y0:.0f}" width="{TILE_SIZE:.0f}" height="{TILE_SIZE:.0f}" rx="{TILE_RX:.0f}" fill="url(#bg)"/>
  <rect x="{TILE_X0:.0f}" y="{TILE_Y0:.0f}" width="{TILE_SIZE:.0f}" height="{TILE_SIZE:.0f}" rx="{TILE_RX:.0f}" fill="url(#satin)"/>
  <circle cx="{nkx:.2f}" cy="{nky:.2f}" r="36" fill="url(#keystone-glow)"/>
  <rect x="{rim_x:.2f}" y="{rim_y:.2f}" width="{rim_size:.2f}" height="{rim_size:.2f}" rx="{rim_rx:.2f}"
        fill="none" stroke="#ffffff" stroke-opacity="0.10" stroke-width="1.5"/>

  <!-- Gallery-white open "C" roundtable ring -->
  <path d="M {x1:.2f} {y1:.2f} A {RING_RADIUS:.0f} {RING_RADIUS:.0f} 0 1 1 {x2:.2f} {y2:.2f}"
        fill="none" stroke="#fafafa" stroke-width="{RING_STROKE:.0f}" stroke-linecap="round"/>

  <!-- Three balanced orbital agent nodes along the opening -->
  <circle cx="{ntx:.2f}" cy="{nty:.2f}" r="{NODE_ORBIT_R:.1f}" fill="#f4f4f5"/>
  <circle cx="{nkx:.2f}" cy="{nky:.2f}" r="{NODE_KEY_R:.1f}" fill="#14b8a6"/>
  <circle cx="{nbx:.2f}" cy="{nby:.2f}" r="{NODE_ORBIT_R:.1f}" fill="#a1a1aa"/>
</svg>
"""


def lerp_color(c1: tuple[int, int, int, int], c2: tuple[int, int, int, int], t: float) -> tuple[int, int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
        int(round(c1[3] + (c2[3] - c1[3]) * t)),
    )


def make_diag_gradient(size: int, c1: tuple[int, int, int, int], c2: tuple[int, int, int, int]) -> Image.Image:
    grad = Image.new("RGBA", (size, size))
    px = grad.load()
    denom = max(1, (size - 1) * 2)
    for y in range(size):
        for x in range(size):
            t = (x + y) / denom
            px[x, y] = lerp_color(c1, c2, t)
    return grad


def draw_annular_arc_with_round_caps(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    stroke_width: float,
    start_deg: float,
    end_deg: float,
    fill: tuple[int, int, int, int],
    steps: int = 360,
) -> None:
    """Draw a constant-width circular arc with exact round end caps."""
    half = stroke_width / 2.0
    r_out = radius + half
    r_in = radius - half

    outer_pts = []
    inner_pts = []
    for i in range(steps + 1):
        deg = start_deg + (end_deg - start_deg) * (i / steps)
        outer_pts.append(polar(cx, cy, r_out, deg))
    for i in range(steps, -1, -1):
        deg = start_deg + (end_deg - start_deg) * (i / steps)
        inner_pts.append(polar(cx, cy, r_in, deg))

    draw.polygon(outer_pts + inner_pts, fill=fill)

    for deg in (start_deg, end_deg):
        px, py = polar(cx, cy, radius, deg)
        draw.ellipse([px - half, py - half, px + half, py + half], fill=fill)


def render_master_canvas(size: int = 1024) -> Image.Image:
    """Render the icon master artwork at 1024x1024 for 4x supersampled LANCZOS downsampling."""
    s = size
    scale = s / 256.0

    def sc(v: float) -> float:
        return v * scale

    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))

    # Rounded squircle mask
    tile_box = [sc(TILE_X0), sc(TILE_Y0), sc(TILE_X0 + TILE_SIZE), sc(TILE_Y0 + TILE_SIZE)]
    tile_mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(tile_mask).rounded_rectangle(tile_box, radius=sc(TILE_RX), fill=255)

    # Diagonal obsidian gradient (#18181b -> #0f0f12)
    bg = make_diag_gradient(s, BG_START, BG_END)

    # Subtle satin top-left sheen (matches SVG radialGradient)
    sheen = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sheen)
    sx, sy = sc(TILE_X0 + TILE_SIZE * 0.30), sc(TILE_Y0 + TILE_SIZE * 0.20)
    sr = sc(148.0)
    sd.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=(255, 255, 255, 16))
    sheen = sheen.filter(ImageFilter.GaussianBlur(radius=sc(48.0)))
    bg = Image.alpha_composite(bg, sheen)

    # Whisper-soft emerald-teal aura strictly behind the keystone node
    nkx, nky = polar(sc(CX), sc(CY), sc(RING_RADIUS), NODE_KEY_DEG)
    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gr = sc(24.0)
    gd.ellipse([nkx - gr, nky - gr, nkx + gr, nky + gr], fill=(20, 184, 166, 48))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=sc(16.0)))
    bg = Image.alpha_composite(bg, glow)

    # Clip background layers to squircle tile
    canvas.paste(bg, (0, 0), tile_mask)

    # Razor-thin light inner rim rgba(255,255,255,0.10) clipped cleanly inside squircle
    rim = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    rim_inset = 1.0
    rim_box = [
        sc(TILE_X0 + rim_inset),
        sc(TILE_Y0 + rim_inset),
        sc(TILE_X0 + TILE_SIZE - rim_inset),
        sc(TILE_Y0 + TILE_SIZE - rim_inset),
    ]
    ImageDraw.Draw(rim).rounded_rectangle(
        rim_box,
        radius=sc(TILE_RX - rim_inset),
        outline=RIM_COLOR,
        width=max(2, round(sc(1.5))),
    )
    rim_clipped = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    rim_clipped.paste(rim, (0, 0), tile_mask)
    canvas = Image.alpha_composite(canvas, rim_clipped)

    # Foreground architectural emblem (alpha-composited cleanly)
    fg = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    fd = ImageDraw.Draw(fg)

    draw_annular_arc_with_round_caps(
        fd,
        cx=sc(CX),
        cy=sc(CY),
        radius=sc(RING_RADIUS),
        stroke_width=sc(RING_STROKE),
        start_deg=RING_START_DEG,
        end_deg=RING_END_DEG,
        fill=RING_WHITE,
        steps=480,
    )

    nodes = [
        (NODE_TOP_DEG, NODE_ORBIT_R, NODE_WHITE),
        (NODE_KEY_DEG, NODE_KEY_R, NODE_TEAL),
        (NODE_BOT_DEG, NODE_ORBIT_R, NODE_SILVER),
    ]
    for deg, nr, color in nodes:
        nx, ny = polar(sc(CX), sc(CY), sc(RING_RADIUS), deg)
        rr = sc(nr)
        fd.ellipse([nx - rr, ny - rr, nx + rr, ny + rr], fill=color)

    canvas = Image.alpha_composite(canvas, fg)
    return canvas


def render_icon(size: int = 256) -> Image.Image:
    master = render_master_canvas(1024)
    return master.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    svg_path = ASSETS_DIR / "icon.svg"
    png_path = ASSETS_DIR / "icon.png"
    ico_path = ASSETS_DIR / "icon.ico"

    svg_path.write_text(build_svg(), encoding="utf-8")

    master = render_master_canvas(1024)
    img_256 = master.resize((256, 256), Image.Resampling.LANCZOS)
    img_256.save(png_path, format="PNG")

    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    # Downsample each ICO frame directly from the 1024x1024 master for crispest small icons
    frames = [master.resize(sz, Image.Resampling.LANCZOS) for sz in ico_sizes if sz != (256, 256)]
    img_256.save(ico_path, format="ICO", sizes=ico_sizes, append_images=frames)

    with Image.open(ico_path) as check:
        print(f"Generated {svg_path.name} ({svg_path.stat().st_size} B)")
        print(f"Generated {png_path.name} ({img_256.size}, {png_path.stat().st_size} B)")
        print(f"Generated {ico_path.name} (sizes={sorted(check.info.get('sizes', []))}, {ico_path.stat().st_size} B)")


if __name__ == "__main__":
    main()
