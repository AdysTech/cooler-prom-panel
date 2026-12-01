"""M3 — render the metrics grid (2x2 / 2x3) into the panel image.

Bitmap 5x7 font (no TTF needed on host or in the container). Values are drawn
per panel: label top-left, big value centered, unit right-aligned to it, optional
sub line, optional usage bar at the bottom, level color (ok/warn/crit/dim).
"""
from PIL import Image, ImageDraw

FONT = {
    " ": ["00000"] * 7,
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["01110", "10001", "00001", "00110", "00001", "10001", "01110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "10000", "10000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11100", "10010", "10001", "10001", "10001", "10010", "11100"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01111"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "00010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "10101", "01010"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    ".": ["00000", "00000", "00000", "00000", "00000", "00110", "00110"],
    ",": ["00000", "00000", "00000", "00000", "00000", "00110", "01100"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
    "%": ["11001", "11010", "00010", "00100", "01000", "01011", "10011"],
    "°": ["00110", "01001", "01001", "00110", "00000", "00000", "00000"],
    "-": ["00000", "00000", "00000", "01110", "00000", "00000", "00000"],
    "+": ["00000", "00100", "00100", "11110", "00100", "00100", "00000"],
    ":": ["00000", "00110", "00000", "00000", "00110", "00000", "00000"],
    "!": ["00100", "00100", "00100", "00100", "00100", "00000", "00100"],
    "?": ["01110", "10001", "00001", "00110", "00100", "00000", "00100"],
    "(": ["00010", "00100", "01000", "01000", "01000", "00100", "00010"],
    ")": ["01000", "00100", "00010", "00010", "00010", "00100", "01000"],
}

CANVAS = {"jpeg_854": (854, 480), "jpeg_480": (480, 480), "jpeg_640": (640, 480), "rgb565_320": (320, 320)}

LEVELS = ("ok", "warn", "crit", "dim")


def _hex(s: str, fallback):
    s = s.lstrip("#")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4)) if len(s) == 6 else fallback


def _text_w(text: str, scale: int) -> int:
    return (len(text) * 6 - 1) * scale


def _draw_text(d, x, y, text, scale, color):
    cx = x
    up = text.upper()
    for ch in up:
        for ry, row in enumerate(FONT.get(ch, FONT[" "])):
            for rx, bit in enumerate(row):
                if bit == "1":
                    d.rectangle([cx + rx * scale, y + ry * scale,
                                 cx + rx * scale + scale - 1, y + ry * scale + scale - 1], fill=color)
        cx += 6 * scale
    return cx  # end x


def _blend(a, b, t):
    """Linear mix of two RGB tuples toward b by t (0..1) — a stand-in for alpha on an opaque canvas."""
    return tuple(int(a[i] * (1 - t) + b[i] * t) for i in range(3))


def _sparkline(d, pts, x0, y0, cw, ch, colors, vc):
    """Draw a time series as a dim background sparkline in one cell (Grafana-singlestat style):
    a soft filled area + a slightly brighter line, both tinted toward the panel's level color so
    the main number drawn on top stays readable. `pts` = [[ts, value], ...] (ts unused for x)."""
    vals = [v for _, v in pts]
    lo, hi = min(vals), max(vals)
    if hi - lo < 1e-9:
        hi, lo = hi + 1.0, lo - 1.0
    pad = (hi - lo) * 0.15
    lo, hi = lo - pad, hi + pad
    px0, px1 = x0 + 8, x0 + cw - 8
    py0, py1 = y0 + int(ch * 0.22), y0 + int(ch * 0.80)
    n = len(pts)

    def X(i):
        return px0 + (px1 - px0) * (i / (n - 1))

    def Y(v):
        return py1 - (py1 - py0) * ((v - lo) / (hi - lo))

    line = [(X(i), Y(v)) for i, (_ts, v) in enumerate(pts)]
    d.polygon([(px0, py1)] + line + [(px1, py1)], fill=_blend(colors["bg"], vc, 0.20))
    d.line(line, fill=_blend(colors["bg"], vc, 0.72), width=2, joint="curve")


def build(cfg: dict, specs: list, offline: bool = False, title: str | None = None, tick: int = 0) -> Image.Image:
    """Draw one frame. `specs` = one display spec per panel: {label, value, foot, bar, level}
    (computed by main via metrics.panel_spec); `cfg` only supplies panel/theme."""
    theme = cfg.get("theme") or {}
    colors = {k: _hex(theme.get(k), fb) for k, fb in (
        ("bg", (18, 22, 27)), ("fg", (232, 240, 245)), ("dim", (110, 122, 133)),
        ("ok", (61, 220, 132)), ("warn", (255, 176, 32)), ("crit", (255, 77, 79)),
    )}
    W, H = CANVAS[(cfg.get("panel") or {}).get("variant", "jpeg_854")]
    panels = specs
    # FIXED grid (from `grid:` in config) shared by every set. A set with fewer panels
    # pads the trailing cells blank, so flipping sets never changes the layout — the panel
    # sees a same-size frame with only cell contents changing (an in-place update, not a
    # decode-clear/brand-flash). Grid lines always span the full canvas.
    grid = cfg.get("grid") or {}
    cols = max(1, int(grid.get("cols", 2)))
    rows = max(1, int(grid.get("rows", 3)))
    cells = cols * rows
    if not 1 <= len(panels) <= cells:
        raise ValueError(f"layout grid is {cols}x{rows} ({cells} cells); set has {len(panels)} panels (need 1..{cells})")
    cw, ch = W // cols, H // rows

    img = Image.new("RGB", (W, H), colors["bg"])
    d = ImageDraw.Draw(img)

    for i in range(1, cols):
        d.line([(i * cw, 0), (i * cw, H)], fill=colors["dim"], width=2)
    for j in range(1, rows):
        d.line([(0, j * ch), (W, j * ch)], fill=colors["dim"], width=2)

    for k in range(cells):
        x0, y0 = (k % cols) * cw, (k // cols) * ch
        if k >= len(panels):
            continue  # padding cell — leave blank so the grid stays full across all sets
        spec = panels[k]
        vc = colors.get(spec.get("level", "dim"), colors["dim"])
        if spec.get("series") and len(spec["series"]) >= 2:
            _sparkline(d, spec["series"], x0, y0, cw, ch, colors, vc)

        # cell = [label band][value + foot, centered in the middle band][bar band]
        label = spec.get("label", "")
        ls = max(3, min(7, ch // 34, (cw - 16) // max(len(label) * 6 - 1, 1)))
        if label:
            _draw_text(d, x0 + 10, y0 + 8, label, ls, colors["fg"])
        top = 8 + 7 * ls
        bar_zone = 21  # bar height + bottom margin
        mid = ch - top - bar_zone

        value = spec["value"]
        foot = spec.get("foot", "")
        fs = max(3, min(4, (cw - 16) // max(len(foot) * 6 - 1, 1))) if foot else 3
        vs = max(4, min(ch // 9, (mid - 6 - 7 * fs) // 7, (cw - 28) // max(len(value) * 6 - 1, 1)))
        vy = y0 + top + max(0, (mid - 7 * vs - 6 - 7 * fs) // 2)
        _draw_text(d, x0 + (cw - _text_w(value, vs)) // 2, vy, value, vs, vc)
        if foot:
            _draw_text(d, x0 + (cw - _text_w(foot, fs)) // 2, vy + 7 * vs + 6, foot, fs, vc)
        if spec.get("bar") is not None:
            bh = max(5, ch // 22)
            by = y0 + ch - 14 - bh
            bx0, bx1 = x0 + 12, x0 + cw - 12
            d.rectangle([bx0, by, bx1, by + bh], outline=colors["dim"])
            fill_w = int((bx1 - bx0) * max(0.0, min(1.0, spec["bar"])))
            if fill_w > 0:
                d.rectangle([bx0, by, bx0 + fill_w, by + bh], fill=vc)

    if offline:
        txt = "LINK LOST"
        s = max(3, ch // 30)
        _draw_text(d, W - _text_w(txt, s) - 8, 6, txt, s, colors["crit"])

    # (active-set `title` is no longer drawn: in the fixed full grid it collided with the
    # top-row labels, and the per-panel labels already say which set is showing)

    # "live" dot: pulses (dim<->ok) every tick so each sent frame differs from the last. (A
    # nice-to-have, NOT the logo fix — the logo drop was a frame-stream gap from the send loop
    # blocking on Mimir, fixed by the producer/consumer split in main.py; see PROTOCOL.md "Settled".)
    # Sits in the top-right corner (40px diameter), clear of the labels.
    r = 20                     # 40px diameter
    cx, cy = W - 10 - r, 10 + r   # top-right corner, 10px margin
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(colors["ok"] if (tick % 2) else colors["dim"]))

    return img


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Render a sample frame (fake data) to a file.")
    ap.add_argument("--config", default=None)
    ap.add_argument("--out", default="/tmp/panel-sample.jpg")
    args = ap.parse_args()
    import os
    import yaml
    cfg_path = args.config or os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml")
    with open(cfg_path) as f:
        cfg = yaml.safe_load(f)
    n = len((cfg.get("sets") or [{}])[0].get("panels") or []) or 6
    specs = [
        dict(label="GPU0 TEMP", value="59", foot="°C", bar=None, level="ok"),
        dict(label="GPU0 VRAM", value="13.4", foot="OF 16GiB", bar=0.84, level="ok"),
        dict(label="GPU1 TEMP", value="87", foot="°C", bar=None, level="crit"),
        dict(label="GPU1 VRAM", value="15.6", foot="OF 16GiB", bar=0.98, level="crit"),
        dict(label="GPU0 UTIL", value="66", foot="%", bar=0.66, level="ok"),
        dict(label="GPU1 UTIL", value="3", foot="%", bar=0.03, level="ok"),
    ][:n]
    img = build(cfg, specs, title="GPU")
    variant = (cfg.get("panel") or {}).get("variant", "jpeg_854")
    if variant == "rgb565_320":
        import usbdpanel
        open(args.out, "wb").write(usbdpanel.encode(img, variant))
    else:
        img.save(args.out, "JPEG", quality=85)
    print(f"[render] sample {img.size} -> {args.out}")
