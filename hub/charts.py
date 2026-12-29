"""Charts drawn on the server as plain SVG/HTML (no outside libraries, works
under the hub's strict content policy). Hover any mark for its value."""
from __future__ import annotations

import math
from html import escape
from typing import Callable, Dict, List, Optional, Sequence

from markupsafe import Markup

GRID = "#E6EAF0"
AXIS = "#6A7688"
INK = "#101B2B"
HUB = "#3B5BDB"


def _nice_max(v: float) -> float:
    if v <= 0:
        return 1
    exp = 10 ** math.floor(math.log10(v))
    for m in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if m * exp >= v:
            return m * exp
    return 10 * exp


def _short(v: float) -> str:
    v = float(v)
    if abs(v) >= 1e7:
        return f"{v / 1e7:.1f}Cr".replace(".0Cr", "Cr")
    if abs(v) >= 1e5:
        return f"{v / 1e5:.1f}L".replace(".0L", "L")
    if abs(v) >= 1e3:
        return f"{v / 1e3:.1f}k".replace(".0k", "k")
    if abs(v) < 10 and v != int(v):
        return f"{v:.1f}"
    return f"{v:.0f}"


def line(series: List[Dict], labels: Sequence[str], height: int = 220, fmt: Callable = _short,
         area: bool = False, label_every: int = 0, ylabel_fmt: Optional[Callable] = None, width: int = 760) -> Markup:
    """series: [{'name','color','values':[..]}]. Hover a point for the exact value."""
    W, H, L, R, T, B = width, height, 44, 12, 12, 26
    n = max(len(labels), 1)
    top = _nice_max(max([max(s["values"] or [0]) for s in series] + [0]))
    xs = [L + (W - L - R) * (i / (n - 1) if n > 1 else 0.5) for i in range(n)]
    y = lambda v: T + (H - T - B) * (1 - (v or 0) / top)
    out = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" class="chart" preserveAspectRatio="xMidYMid meet">']
    yl = ylabel_fmt or fmt
    for i in range(5):
        v = top * i / 4
        yy = y(v)
        out.append(f'<line x1="{L}" x2="{W - R}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="{GRID}"/>'
                   f'<text x="{L - 8}" y="{yy + 4:.1f}" text-anchor="end" font-size="11" fill="{AXIS}">{escape(yl(v))}</text>')
    step = label_every or max(1, math.ceil(n / max(3, W // 95)))
    for i, lab in enumerate(labels):
        if i % step == 0 or (i == n - 1 and (n - 1) % step >= max(2, step * 0.6)):
            out.append(f'<text x="{xs[i]:.1f}" y="{H - 8}" text-anchor="middle" font-size="11" fill="{AXIS}">{escape(lab)}</text>')
    for s in series:
        vals = s["values"]
        pts = " ".join(f"{xs[i]:.1f},{y(v):.1f}" for i, v in enumerate(vals))
        if area and vals:
            out.append(f'<polygon points="{xs[0]:.1f},{y(0):.1f} {pts} {xs[len(vals) - 1]:.1f},{y(0):.1f}" '
                       f'fill="{s["color"]}" opacity=".10"/>')
        out.append(f'<polyline points="{pts}" fill="none" stroke="{s["color"]}" stroke-width="2.2" '
                   f'stroke-linejoin="round" stroke-linecap="round"/>')
        if vals:
            out.append(f'<circle cx="{xs[len(vals) - 1]:.1f}" cy="{y(vals[-1]):.1f}" r="4" fill="{s["color"]}" stroke="#fff" stroke-width="2"/>')
        for i, v in enumerate(vals):
            out.append(f'<circle cx="{xs[i]:.1f}" cy="{y(v):.1f}" r="9" fill="transparent">'
                       f'<title>{escape(s["name"])} · {escape(labels[i])}: {escape(fmt(v))}</title></circle>')
    out.append("</svg>")
    return Markup("".join(out))


def spark(values: Sequence[float], color: str = HUB, w: int = 160, h: int = 36) -> Markup:
    if not values:
        return Markup("")
    top = max(values) or 1
    n = len(values)
    pts = " ".join(f"{(w - 4) * (i / (n - 1) if n > 1 else .5) + 2:.1f},{h - 3 - (h - 8) * v / top:.1f}" for i, v in enumerate(values))
    return Markup(f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" preserveAspectRatio="none" aria-hidden="true" class="spark">'
                  f'<polyline points="2,{h - 3} {pts} {w - 2},{h - 3}" fill="{color}" opacity=".12" stroke="none"/>'
                  f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>')


def donut(parts: List[Dict], center: str = "", sub: str = "", fmt: Callable = _short, size: int = 180) -> Markup:
    """parts: [{'label','value','color'}]"""
    total = sum(max(p["value"], 0) for p in parts)
    r, sw, c = size * 0.39, size * 0.145, size / 2
    out = [f'<div class="donut"><svg viewBox="0 0 {size} {size}" width="{size}" height="{size}" role="img">']
    if not total:
        out.append(f'<circle cx="{c}" cy="{c}" r="{r}" fill="none" stroke="{GRID}" stroke-width="{sw}"/>')
    ang = -math.pi / 2
    for p in parts:
        v = max(p["value"], 0)
        if not v:
            continue
        frac = v / total
        a2 = ang + frac * 2 * math.pi - (0.012 if frac < 1 else 0)
        large = 1 if frac > .5 else 0
        x1, y1 = c + r * math.cos(ang), c + r * math.sin(ang)
        x2, y2 = c + r * math.cos(a2), c + r * math.sin(a2)
        if frac >= .999:
            out.append(f'<circle cx="{c}" cy="{c}" r="{r}" fill="none" stroke="{p["color"]}" stroke-width="{sw}">'
                       f'<title>{escape(p["label"])}: {escape(fmt(v))} (100%)</title></circle>')
        else:
            out.append(f'<path d="M{x1:.2f},{y1:.2f} A{r},{r} 0 {large} 1 {x2:.2f},{y2:.2f}" fill="none" '
                       f'stroke="{p["color"]}" stroke-width="{sw}"><title>{escape(p["label"])}: {escape(fmt(v))} '
                       f'({frac * 100:.0f}%)</title></path>')
        ang += frac * 2 * math.pi
    out.append(f'<text x="{c}" y="{c + 2}" text-anchor="middle" font-size="20" font-weight="600" fill="{INK}" '
               f'font-family="IBM Plex Mono, monospace">{escape(center)}</text>'
               f'<text x="{c}" y="{c + 22}" text-anchor="middle" font-size="11.5" fill="{AXIS}">{escape(sub)}</text></svg>')
    out.append('<ul class="dlegend">')
    for p in parts:
        pct = (p["value"] / total * 100) if total else 0
        out.append(f'<li><i class="dot" style="background:{p["color"]}"></i><span>{escape(p["label"])}</span>'
                   f'<b class="num">{escape(fmt(p["value"]))}</b><span class="muted num">{pct:.0f}%</span></li>')
    out.append("</ul></div>")
    return Markup("".join(out))


def hbars(rows: List[Dict], fmt: Callable = _short) -> Markup:
    """rows: [{'label','value','color'(opt),'note'(opt)}] — horizontal bars."""
    top = max([r["value"] for r in rows] + [1])
    out = ['<div class="hbars">']
    for r in rows:
        w = r["value"] / top * 100 if top else 0
        out.append(f'<div class="hb"><span class="hl">{escape(str(r["label"]))}</span>'
                   f'<span class="ht"><i style="width:{w:.1f}%;background:{r.get("color", HUB)}"></i></span>'
                   f'<span class="hv num">{escape(fmt(r["value"]))}</span></div>')
    out.append("</div>")
    return Markup("".join(out))


def heatmap(matrix: List[List[float]], rows: Sequence[str], cols: Sequence[str], color: str = HUB,
            title_fmt: Callable = lambda r, c, v: f"{r} {c}: {v:.0f}", col_every: int = 1) -> Markup:
    cw, ch, L, T = 26, 22, 44, 20
    W, H = L + cw * len(cols), T + ch * len(rows)
    top = max([max(r) for r in matrix] + [1])
    out = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" class="chart">']
    for j, cl in enumerate(cols):
        if j % col_every == 0:
            out.append(f'<text x="{L + j * cw + cw / 2}" y="13" text-anchor="middle" font-size="10.5" fill="{AXIS}">{escape(cl)}</text>')
    for i, rl in enumerate(rows):
        out.append(f'<text x="{L - 8}" y="{T + i * ch + ch / 2 + 4}" text-anchor="end" font-size="11" fill="{AXIS}">{escape(rl)}</text>')
        for j, v in enumerate(matrix[i]):
            op = 0.06 + 0.94 * (v / top) if v else 0
            fill = color if v else "#F2F4F8"
            out.append(f'<rect x="{L + j * cw + 1}" y="{T + i * ch + 1}" width="{cw - 2}" height="{ch - 2}" rx="3" '
                       f'fill="{fill}" fill-opacity="{op if v else 1:.2f}"><title>{escape(title_fmt(rl, cols[j], v))}</title></rect>')
    out.append("</svg>")
    return Markup("".join(out))


def stacked_bars(rows: List[Dict], keys: List[str], colors: Dict[str, str], names: Dict[str, str],
                 height: int = 200, fmt: Callable = _short) -> Markup:
    """rows: [{'label', 'per': {key: value}}] — vertical stacked bars as SVG."""
    W, H, L, B, T = 760, height, 40, 24, 10
    n = max(len(rows), 1)
    totals = [sum(r["per"].get(k, 0) for k in keys) for r in rows]
    top = _nice_max(max(totals + [0]))
    bw = (W - L - 8) / n
    y = lambda v: T + (H - T - B) * (1 - v / top)
    out = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" class="chart">']
    for i in range(5):
        v = top * i / 4
        out.append(f'<line x1="{L}" x2="{W - 4}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="{GRID}"/>'
                   f'<text x="{L - 6}" y="{y(v) + 4:.1f}" text-anchor="end" font-size="11" fill="{AXIS}">{escape(fmt(v))}</text>')
    step = max(1, math.ceil(n / 12))
    for i, r in enumerate(rows):
        x = L + i * bw + bw * .18
        w = bw * .64
        base = 0
        for k in keys:
            v = r["per"].get(k, 0)
            if not v:
                continue
            out.append(f'<rect x="{x:.1f}" y="{y(base + v):.1f}" width="{w:.1f}" height="{max(y(base) - y(base + v) - 1.5, 0.5):.1f}" '
                       f'fill="{colors[k]}" rx="2"><title>{escape(names[k])} · {escape(r["label"])}: {escape(fmt(v))}</title></rect>')
            base += v
        if i % step == 0 or i == n - 1:
            out.append(f'<text x="{x + w / 2:.1f}" y="{H - 7}" text-anchor="middle" font-size="11" fill="{AXIS}">{escape(r["label"])}</text>')
    out.append("</svg>")
    return Markup("".join(out))


def india_map(state_values: Dict[str, float], bubbles: List[Dict], color: str = HUB,
              bubble_color: str = "#E8590C", value_name: str = "people", compact: bool = False) -> Markup:
    """States shaded by value; bubbles at city centres. Hover for numbers."""
    from . import geo
    m = geo.india_map()
    top = max(list(state_values.values()) + [1])
    out = [f'<svg viewBox="{m["viewBox"]}" width="100%" role="img" class="chart map" aria-label="Map of India">']
    for s in m["states"]:
        v = state_values.get(s["name"], 0)
        op = 0.12 + 0.78 * (v / top) if v else 0
        fill = f'fill="{color}" fill-opacity="{op:.2f}"' if v else 'fill="#EEF1F5"'
        out.append(f'<path d="{s["path"]}" {fill} stroke="#FFFFFF" stroke-width="1"><title>{escape(s["name"])}: '
                   f'{v:.0f} {value_name}</title></path>')
    btop = max([b["n"] for b in bubbles] + [1])
    for b in sorted(bubbles, key=lambda b: -b["n"]):
        if not geo.in_india_frame(b.get("lat"), b.get("lon")):
            continue
        x, y = geo.to_xy(b["lat"], b["lon"])
        r = (3 if compact else 4) + (14 if compact else 22) * math.sqrt(b["n"] / btop)
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{b.get("color", bubble_color)}" fill-opacity=".55" '
                   f'stroke="{b.get("color", bubble_color)}" stroke-width="1.5"><title>{escape(b["label"])}: {b["n"]} {value_name}</title></circle>')
    if not compact:
        placed = []
        for b in sorted(bubbles, key=lambda b: -b["n"])[:10]:
            if geo.in_india_frame(b.get("lat"), b.get("lon")):
                x, y = geo.to_xy(b["lat"], b["lon"])
                if any(abs(x - px) < 70 and abs(y - py) < 22 for px, py in placed) or len(placed) >= 6:
                    continue
                placed.append((x, y))
                out.append(f'<text x="{x + 8:.1f}" y="{y - 8:.1f}" font-size="13" font-weight="600" fill="{INK}" '
                           f'paint-order="stroke" stroke="#fff" stroke-width="3">{escape(b["label"].split(",")[0])}</text>')
    out.append("</svg>")
    return Markup("".join(out))


# ── helpers so templates can pass product data straight in ───────────────
def product_series(per_code: Dict[str, Sequence[float]]) -> List[Dict]:
    from . import db
    return [{"name": db.PRODUCT_NAMES[c], "color": db.PRODUCT_COLORS[c], "values": list(v)}
            for c, v in per_code.items() if c in db.PRODUCT_NAMES]


def product_parts(items: List[Dict], key: str = "code") -> List[Dict]:
    from . import db
    return [{"label": it.get("label") or db.PRODUCT_NAMES.get(it.get(key, ""), "Not matched yet"),
             "value": it["value"], "color": db.PRODUCT_COLORS.get(it.get(key, ""), "#B7C0CD")} for it in items]


def inr_short(v: float) -> str:
    return "₹" + _short(v)


def pct(v: float) -> str:
    return f"{v:.0f}%"


HOURS = [f"{h % 12 or 12}{'am' if h < 12 else 'pm'}" for h in range(24)]


def signin_title(row: str, col: str, v: float) -> str:
    return f"{row} {col}: {v:.0f} sign-ins"


def world_map(bubbles: List[Dict], color: str = "#3B5BDB", value_name: str = "visitors",
              labels: int = 8, compact: bool = False) -> Markup:
    """Dotted world (no borders) with a circle per country. bubbles: [{'cc' or 'lat'/'lon', 'n', 'label'}]"""
    from . import geo
    m = geo.world_map()
    out = [f'<svg viewBox="0 0 {m["w"]} {m["h"]}" width="100%" role="img" class="chart map" aria-label="World map">'
           f'<path d="{m["dots"]}" fill="#C9D1DD"/>']
    pts = []
    for b in bubbles:
        p = geo.country_point(b.get("cc", ""), b.get("lat"), b.get("lon"))
        if p and b["n"] > 0:
            pts.append((p, b))
    top = max([b["n"] for _, b in pts] + [1])
    for (x, y), b in sorted(pts, key=lambda t: -t[1]["n"]):
        r = (3 if compact else 4) + (20 if compact else 34) * math.sqrt(b["n"] / top)
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{b.get("color", color)}" fill-opacity=".5" '
                   f'stroke="{b.get("color", color)}" stroke-width="1.5"><title>{escape(b["label"])}: '
                   f'{b["n"]:,} {value_name}</title></circle>')
    placed = []
    for (x, y), b in sorted(pts, key=lambda t: -t[1]["n"])[:labels * 2]:
        gap_x, gap_y = (170, 32) if compact else (130, 26)
        if len(placed) >= labels or any(abs(x - px) < gap_x and abs(y - py) < gap_y for px, py in placed):
            continue
        placed.append((x, y))
        out.append(f'<text x="{x + 8:.1f}" y="{y - 8:.1f}" font-size="{24 if compact else 19}" font-weight="600" fill="{INK}" '
                   f'paint-order="stroke" stroke="#fff" stroke-width="3">{escape(b["label"])}</text>')
    out.append("</svg>")
    return Markup("".join(out))
