"""Generate the Eosin sign-in scene as one inline SVG (seeded, reproducible).

Story, top to bottom: a calm sky (headline space, upper left), a city skyline in the haze, then a
street in the medical and university district: the pathology laboratory in the middle, the
organizations that refer work to it around it (a clinic with a canopy, a hospital block, a
university building with columns, an office row). The laboratory's work is under way: courier vans
with the slide mark bring specimens in, cartons of supplies are stacked by its door and a specimen
transport box waits on the clinic's step for pickup. A small park with lamps, benches and trees,
and a paved path lead up to the laboratory's door.
Every colour is a class whose fill comes from --sc-* custom properties, so the same SVG renders
morning (light) and evening with lit windows (dark).
viewBox 1100 x 1000, sliced xMidYMax, so narrow panels crop the sides and wide panels crop sky,
never the street.
"""

import math
import random

W, H = 1100, 1000
GROUND = 760  # the street line
R = random.Random(20261208)


def f(v):
    return f"{v:.1f}".rstrip("0").rstrip(".")


def smooth(points):
    """Catmull-Rom through points -> cubic Bezier path data."""
    d = f"M{f(points[0][0])} {f(points[0][1])}"
    n = len(points)
    for i in range(n - 1):
        p0 = points[i - 1] if i > 0 else points[i]
        p1, p2 = points[i], points[i + 1]
        p3 = points[i + 2] if i + 2 < n else p2
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        d += f"C{f(c1[0])} {f(c1[1])} {f(c2[0])} {f(c2[1])} {f(p2[0])} {f(p2[1])}"
    return d


def wave(base, amps, step=24, x0=-40, x1=W + 40):
    phases = [R.uniform(0, math.tau) for _ in amps]
    pts = []
    x = x0
    while x <= x1:
        y = base + sum(a * math.sin(x / p + ph) for (a, p), ph in zip(amps, phases, strict=True))
        pts.append((x, y))
        x += step
    return pts


def band(top, bottom=H + 20):
    return smooth(top) + f"L{W + 40} {bottom}L-40 {bottom}Z"


out = []
add = out.append

add(
    "<defs>"
    '<linearGradient id="sc-sky" x1="0" y1="0" x2="0" y2="1">'
    '<stop offset="0" class="sc-s-sky-top"/><stop offset="0.55" class="sc-s-sky-mid"/>'
    '<stop offset="1" class="sc-s-sky-low"/></linearGradient>'
    '<radialGradient id="sc-glow" cx="0.78" cy="0.52" r="0.45">'
    '<stop offset="0" class="sc-s-glow"/><stop offset="1" class="sc-s-glow" stop-opacity="0"/>'
    "</radialGradient>"
    '<radialGradient id="sc-moon" cx="0.5" cy="0.5" r="0.5">'
    '<stop offset="0" class="sc-s-moon"/><stop offset="1" class="sc-s-moon" stop-opacity="0"/>'
    "</radialGradient>"
    '<radialGradient id="sc-lamp" cx="0.5" cy="0.5" r="0.5">'
    '<stop offset="0" class="sc-s-lamp"/><stop offset="1" class="sc-s-lamp" stop-opacity="0"/>'
    "</radialGradient>"
    '<linearGradient id="sc-haze" x1="0" y1="0" x2="0" y2="1">'
    '<stop offset="0" class="sc-s-haze" stop-opacity="0"/><stop offset="0.5" class="sc-s-haze" '
    'stop-opacity="0.75"/><stop offset="1" class="sc-s-haze" stop-opacity="0"/></linearGradient>'
    '<filter id="sc-soft" x="-20%" y="-50%" width="140%" height="200%">'
    '<feGaussianBlur stdDeviation="6"/></filter>'
    '<filter id="sc-grain" x="0" y="0" width="100%" height="100%">'
    '<feTurbulence type="fractalNoise" baseFrequency="0.9" numOctaves="2" seed="7"/>'
    '<feColorMatrix values="0 0 0 0 0.5 0 0 0 0 0.5 0 0 0 0 0.5 0 0 0 0.9 0"/></filter>'
    "</defs>"
)

# ---------------------------------------------- sky, sun glow, night stars and moon
add(f'<rect width="{W}" height="{H}" fill="url(#sc-sky)"/>')
add(f'<rect class="sc-day" width="{W}" height="{H}" fill="url(#sc-glow)"/>')
add('<circle class="sc-day sc-sun" cx="860" cy="410" r="46"/>')
stars = []
for _ in range(80):
    x, y = R.uniform(560, 1100), R.uniform(20, 420)
    stars.append(
        f'<circle cx="{f(x)}" cy="{f(y)}" r="{f(R.choice([0.6, 0.8, 0.8, 1.1, 1.4]))}" '
        f'opacity="{f(R.uniform(0.35, 0.9))}"/>'
    )
add(
    '<g class="sc-night"><g class="sc-star">' + "".join(stars) + "</g>"
    '<circle cx="880" cy="150" r="58" fill="url(#sc-moon)" opacity="0.5"/>'
    '<circle class="sc-moonface" cx="880" cy="150" r="14"/></g>'
)

# clouds: soft, right half only (the upper left stays calm for the headline)
clouds = []
for cx, cy, s in ((820, 250, 1.0), (1000, 320, 0.8), (690, 350, 0.65), (960, 160, 0.55)):
    for _ in range(6):
        clouds.append(
            f'<ellipse cx="{f(cx + R.uniform(-90, 90) * s)}" cy="{f(cy + R.uniform(-10, 8) * s)}" '
            f'rx="{f(R.uniform(50, 110) * s)}" ry="{f(R.uniform(9, 18) * s)}"/>'
        )
add('<g class="sc-cloud" filter="url(#sc-soft)">' + "".join(clouds) + "</g>")


# ---------------------------------------------- the city behind (atmospheric perspective)
def skyline(cls, base, low, high, wide, lit):
    """Towers from left to right on `base`; lower on the left, where the headline sits."""
    rects, lights = [], []
    x = -30
    while x < W + 30:
        w = R.uniform(*wide)
        lift = 0.55 + 0.45 * min(1, max(0, (x - 120) / 600))
        h = R.uniform(low, high) * lift
        rects.append(f'<rect x="{f(x)}" y="{f(base - h)}" width="{f(w)}" height="{f(h + 60)}"/>')
        if R.random() < 0.3:  # a stepped crown
            rects.append(
                f'<rect x="{f(x + w * 0.25)}" y="{f(base - h - 14)}" width="{f(w * 0.5)}" '
                'height="16"/>'
            )
        if lit:
            for _ in range(int(h // 22)):
                if R.random() < lit:
                    lx = x + R.uniform(4, max(5, w - 8))
                    ly = base - h + R.uniform(10, h - 6)
                    lights.append(f'<rect x="{f(lx)}" y="{f(ly)}" width="3" height="4"/>')
        x += w + R.uniform(-4, 10)
    group = f'<g class="{cls}">' + "".join(rects) + "</g>"
    if lights:
        group += '<g class="sc-night sc-city-light">' + "".join(lights) + "</g>"
    return group


add(skyline("sc-city1", 600, 90, 210, (34, 70), 0.0))
add(f'<rect x="0" y="470" width="{W}" height="170" fill="url(#sc-haze)"/>')
add(skyline("sc-city2", 660, 50, 130, (40, 80), 0.35))
park_trees = []
for x in range(-20, W + 20, 24):
    y = 688 + 6 * math.sin(x / 90) + R.uniform(-4, 4)
    park_trees.append(
        f'<circle cx="{f(x + R.uniform(-6, 6))}" cy="{f(y)}" r="{f(R.uniform(10, 16))}"/>'
    )
add('<g class="sc-trees1">' + "".join(park_trees) + "</g>")

# the block the street's buildings stand on
block = [(-40, 744), (200, 742), (500, 740), (800, 742), (1140, 744)]
add(f'<path class="sc-block" d="{band(block)}"/>')


# ---------------------------------------------- buildings
def slide_mark(cx, cy, s):
    """The mark (static/img/mark.svg, a 32 x 32 tile centred on 16, 16), scaled by s."""
    return (
        f'<g transform="translate({f(cx - 16 * s)} {f(cy - 16 * s)}) scale({f(s)})">'
        '<rect class="sc-emblem" width="32" height="32" rx="7"/>'
        '<rect class="sc-slide" x="3.5" y="9" width="25" height="14" rx="1.8"/>'
        '<path class="sc-slide-label" d="M5.3 9h4.7v14H5.3a1.8 1.8 0 0 1-1.8-1.8V10.8A1.8 1.8 0 '
        '0 1 5.3 9z"/>'
        '<path class="sc-tissue" d="M14.6 12.2c2.4-1.5 6.4-1.6 9 .1 2 1.3 2.3 3.7.9 5.6-1.8 '
        '2.4-5.5 3.3-8.6 2.4-2.6-.8-4-2.8-3.6-4.9.2-1.3 1-2.4 2.3-3.2z"/>'
        '<g class="sc-nuclei"><circle cx="16.4" cy="14.6" r="1.05"/><circle cx="19.6" cy="13.4" '
        'r="1.05"/><circle cx="22.8" cy="14.5" r="1.05"/><circle cx="18.2" cy="17.6" r="1.05"/>'
        '<circle cx="21.6" cy="17.5" r="1.05"/></g></g>'
    )


def windows(x0, y0, cols, rows, w=14, h=16, gx=10, gy=12, lit=0.45):
    cells = []
    for r in range(rows):
        for c in range(cols):
            cls = "sc-window-lit" if R.random() < lit else "sc-window"
            cells.append(
                f'<rect class="{cls}" x="{f(x0 + c * (w + gx))}" y="{f(y0 + r * (h + gy))}" '
                f'width="{w}" height="{h}" rx="2"/>'
            )
    return "".join(cells)


street = []
# office row, far left and far right (backdrop)
for x, w, h in ((20, 70, 128), (86, 56, 96), (960, 60, 118), (1016, 80, 146), (1080, 60, 100)):
    street.append(
        f'<rect class="sc-bldg-far" x="{x}" y="{GROUND - h}" width="{w}" height="{h}" rx="3"/>'
    )
    street.append(
        windows(
            x + 10,
            GROUND - h + 14,
            max(1, (w - 14) // 22),
            max(1, (h - 30) // 30),
            w=10,
            h=12,
            gx=12,
            gy=18,
            lit=0.35,
        )
    )

# clinic (left): two storeys, a flat roof with a parapet, a sign plate and a canopy over the door
cx0, cw, ch = 140, 160, 108
street.append(
    f'<rect class="sc-bldg" x="{cx0}" y="{GROUND - ch}" width="{cw}" height="{ch}" rx="3"/>'
)
street.append(
    f'<rect class="sc-roof" x="{cx0 - 6}" y="{GROUND - ch - 8}" width="{cw + 12}" height="10" '
    'rx="3"/>'
)
street.append(windows(cx0 + 16, GROUND - ch + 16, 5, 1, w=18, h=20, gx=10, lit=0.5))
street.append(windows(cx0 + 16, GROUND - 46, 1, 1, w=30, h=28, lit=0.5))
street.append(windows(cx0 + 114, GROUND - 46, 1, 1, w=30, h=28, lit=0.5))
street.append(
    f'<rect class="sc-sign" x="{cx0 + 50}" y="{GROUND - 70}" width="60" height="12" rx="3"/>'
    f'<rect class="sc-door" x="{cx0 + 64}" y="{GROUND - 44}" width="32" height="44" rx="3"/>'
    f'<rect class="sc-awning" x="{cx0 + 54}" y="{GROUND - 52}" width="52" height="8" rx="3"/>'
)

# hospital block (left of centre): a tall slab with a grid of windows and a plant room on its roof
hx, hw, hh = 312, 136, 216
street.append(
    f'<rect class="sc-roof" x="{hx + 30}" y="{GROUND - hh - 20}" width="60" height="24" rx="3"/>'
)
street.append(
    f'<rect class="sc-bldg-tall" x="{hx}" y="{GROUND - hh}" width="{hw}" height="{hh}" rx="3"/>'
)
street.append(f'<rect class="sc-band" x="{hx}" y="{GROUND - hh}" width="{hw}" height="8" rx="3"/>')
street.append(windows(hx + 12, GROUND - hh + 20, 5, 6, w=16, h=16, gx=8, gy=10, lit=0.5))
street.append(
    f'<rect class="sc-door" x="{hx + 50}" y="{GROUND - 40}" width="36" height="40" rx="3"/>'
    f'<rect class="sc-awning" x="{hx + 34}" y="{GROUND - 50}" width="68" height="9" rx="3"/>'
)

# the laboratory (centre): a glazed main block with rose fins, a taller wing and the slide mark
lx, lw, lh = 470, 250, 150
street.append(
    f'<rect class="sc-lab" x="{lx}" y="{GROUND - lh}" width="{lw}" height="{lh}" rx="4"/>'
)
street.append(
    f'<rect class="sc-lab-wing" x="{lx + 150}" y="{GROUND - lh - 70}" width="100" '
    f'height="{lh + 70}" rx="4"/>'
)
street.append(
    f'<rect class="sc-lab-trim" x="{lx - 6}" y="{GROUND - lh - 8}" width="{lw - 94}" '
    'height="10" rx="3"/>'
)
street.append(
    f'<rect class="sc-lab-trim" x="{lx + 144}" y="{GROUND - lh - 78}" width="112" '
    'height="10" rx="3"/>'
)
# the glazed band: two storeys of glass between slim rose fins
for top in (GROUND - lh + 18, GROUND - lh + 66):
    street.append(
        f'<rect class="sc-glass" x="{lx + 12}" y="{top}" width="126" height="36" rx="2"/>'
    )
    for i in range(7):
        cls = "sc-window-lit" if R.random() < 0.55 else "sc-window"
        street.append(
            f'<rect class="{cls}" x="{lx + 16 + i * 17.5}" y="{top + 4}" width="13" '
            'height="28" rx="1.5"/>'
        )
    for i in range(8):
        street.append(
            f'<rect class="sc-lab-fin" x="{f(lx + 12 + i * 17.5)}" y="{top - 2}" width="3" '
            'height="40" rx="1"/>'
        )
street.append(windows(lx + 166, GROUND - lh - 50, 3, 6, w=14, h=16, gx=9, gy=14, lit=0.6))
street.append(
    f'<rect class="sc-door" x="{lx + 60}" y="{GROUND - 46}" width="40" height="46" rx="3"/>'
    f'<rect class="sc-lab-trim" x="{lx + 50}" y="{GROUND - 54}" width="60" height="8" rx="3"/>'
)
ex, ey = lx + 200, GROUND - lh - 120
street.append(f'<rect class="sc-mast" x="{ex - 2}" y="{ey + 24}" width="4" height="20"/>')
street.append(slide_mark(ex, ey, 1.75))

# university building (right): a stone hall with a pediment, columns and steps
ux, uw, uh = 770, 176, 104
street.append(
    f'<rect class="sc-stone" x="{ux}" y="{GROUND - uh}" width="{uw}" height="{uh}" rx="2"/>'
)
street.append(
    f'<rect class="sc-band" x="{ux - 8}" y="{GROUND - uh - 10}" width="{uw + 16}" height="12" '
    'rx="2"/>'
)
street.append(
    f'<path class="sc-roof" d="M{ux - 10} {GROUND - uh - 10}L{ux + uw / 2} {GROUND - uh - 50}'
    f'L{ux + uw + 10} {GROUND - uh - 10}Z"/>'
)
street.append(f'<circle class="sc-stone" cx="{ux + uw / 2}" cy="{GROUND - uh - 26}" r="9"/>')
street.append(
    f'<rect class="sc-portico" x="{ux + 14}" y="{GROUND - uh + 6}" width="{uw - 28}" '
    f'height="{uh - 20}"/>'
)
street.append(windows(ux + 26, GROUND - uh + 22, 5, 2, w=12, h=24, gx=17, gy=16, lit=0.5))
street.append(
    "".join(
        f'<rect class="sc-column" x="{ux + 14 + i * 27.6}" y="{GROUND - uh + 2}" width="9" '
        f'height="{uh - 14}" rx="1.5"/>'
        for i in range(6)
    )
)
street.append(
    f'<rect class="sc-stone-step" x="{ux - 4}" y="{GROUND - 12}" width="{uw + 8}" height="6"/>'
    f'<rect class="sc-stone-step" x="{ux - 10}" y="{GROUND - 6}" width="{uw + 20}" height="6"/>'
)

add("".join(street))

# ---------------------------------------------- the street, the park, the path to the door
ROAD = 26  # the road's depth below the street line
add(f'<rect class="sc-street" x="-40" y="{GROUND}" width="{W + 80}" height="{ROAD}"/>')
add(
    '<path class="sc-road-line" fill="none" stroke-width="2.5" stroke-dasharray="18 14" '
    f'd="M-40 {GROUND + 13}H{W + 40}"/>'
)
add(f'<rect class="sc-kerb" x="-40" y="{GROUND + ROAD}" width="{W + 80}" height="8"/>')
lawn = wave(GROUND + 44, [(5, 140), (2, 40)], step=20)
add(f'<path class="sc-lawn-far" d="{band(lawn)}"/>')
near = wave(GROUND + 124, [(10, 180), (4, 50)], step=20)
add(f'<path class="sc-lawn-near" d="{band(near)}"/>')
door = lx + 80
add(
    f'<path class="sc-path" d="M{door - 18} {GROUND + ROAD}C{door - 30} {GROUND + 90} {door - 140} '
    f"{GROUND + 150} {door - 190} {H + 20}L{door + 40} {H + 20}C{door + 10} {GROUND + 150} "
    f'{door + 20} {GROUND + 80} {door + 18} {GROUND + ROAD}Z"/>'
)
# paving joints across the path
joints = "".join(
    f"M{f(door - 22 - t * 160)} {f(GROUND + ROAD + 12 + t * 200)}h{f(44 + t * 160)}"
    for t in (0.08, 0.2, 0.34, 0.5, 0.68, 0.88)
)
add(f'<path class="sc-path-joint" fill="none" stroke-width="1.5" d="{joints}"/>')


# ---------------------------------------------- operations: supplies and couriers on the street
def carton(x, y, w, h):
    """A kraft carton with a taped seam."""
    return (
        f'<rect class="sc-box" x="{f(x)}" y="{f(y)}" width="{w}" height="{h}" rx="2"/>'
        f'<rect class="sc-box-tape" x="{f(x + w / 2 - 2.5)}" y="{f(y)}" width="5" height="{h}"/>'
    )


# supplies stacked by the laboratory's door; a specimen transport box on the clinic's step
ops = [carton(lx + 116, GROUND - 22, 26, 22), carton(lx + 144, GROUND - 22, 26, 22)]
ops.append(carton(lx + 129, GROUND - 42, 26, 20))
ops.append(
    f'<rect class="sc-cooler" x="{cx0 + 28}" y="{GROUND - 18}" width="26" height="18" rx="2"/>'
    f'<rect class="sc-cooler-lid" x="{cx0 + 26}" y="{GROUND - 22}" width="30" height="6" rx="2"/>'
)

# courier vans, drawn once at the origin (rear of the van, axle line) and placed by transform: both
# bring specimens in to the laboratory, one from the clinic's side, one from the university's
VAN = (
    '<rect class="sc-van" y="-46" width="66" height="46" rx="5"/>'
    '<path class="sc-van" d="M62 -34h17q6 0 9.5 5.4l8.5 12.6v14.5a2 2 0 0 1-2 2H62z"/>'
    '<path class="sc-window" d="M70 -29h8.5l7 10.5h-15.5z"/>'
    '<rect class="sc-window-lit" x="92" y="-12" width="5" height="5" rx="1.5"/>'
    '<rect class="sc-van-stripe" y="-13" width="66" height="5"/>'
    + slide_mark(31, -28, 0.62)
    + '<circle class="sc-tyre" cx="18" r="8"/><circle class="sc-hub" cx="18" r="3"/>'
    '<circle class="sc-tyre" cx="80" r="8"/><circle class="sc-hub" cx="80" r="3"/>'
)
ops.append(f'<g transform="translate(300 {GROUND + 17}) scale(1.3)">{VAN}</g>')
ops.append(f'<g transform="translate(860 {GROUND + 15}) scale(-1.05 1.05)">{VAN}</g>')
add("".join(ops))


# street lamps along the park, with a glow at night
def lamp(x, y, s=1.0):
    return (
        f'<g class="sc-night"><circle cx="{f(x)}" cy="{f(y - 64 * s)}" r="{f(30 * s)}" '
        'fill="url(#sc-lamp)" opacity="0.6"/></g>'
        f'<rect class="sc-lamp-post" x="{f(x - 2 * s)}" y="{f(y - 62 * s)}" width="{f(4 * s)}" '
        f'height="{f(62 * s)}" rx="1.5"/>'
        f'<rect class="sc-lamp-post" x="{f(x - 7 * s)}" y="{f(y - 70 * s)}" width="{f(14 * s)}" '
        f'height="{f(5 * s)}" rx="2"/>'
        f'<rect class="sc-lamp-light" x="{f(x - 5 * s)}" y="{f(y - 66 * s)}" width="{f(10 * s)}" '
        f'height="{f(5 * s)}" rx="1.5"/>'
    )


def bench(x, y, s=1.0):
    return (
        f'<g transform="translate({f(x)} {f(y)}) scale({f(s)})">'
        '<rect class="sc-bench" x="-22" y="-16" width="44" height="5" rx="2"/>'
        '<rect class="sc-bench" x="-22" y="-8" width="44" height="5" rx="2"/>'
        '<rect class="sc-lamp-post" x="-18" y="-4" width="3" height="10" rx="1"/>'
        '<rect class="sc-lamp-post" x="15" y="-4" width="3" height="10" rx="1"/></g>'
    )


furniture = [lamp(x, GROUND + 52, 1.0) for x in (80, 452, 724, 940, 1070)]
furniture.append(bench(250, GROUND + 70, 1.0) + bench(980, GROUND + 74, 1.1))
add("".join(furniture))

# round trees in the park, kept off the path
trees = []
for x, y, s in (
    (40, 812, 1.1),
    (330, 870, 1.25),
    (790, 830, 1.0),
    (900, 880, 1.3),
    (1050, 840, 1.05),
    (150, 905, 1.4),
):
    trees.append(
        f'<rect class="sc-trunk" x="{f(x - 3 * s)}" y="{f(y)}" width="{f(6 * s)}" '
        f'height="{f(30 * s)}" rx="2"/>'
    )
    for dx, dy, r in ((0, -10, 24), (-14, 2, 18), (14, 2, 18), (0, 8, 16)):
        trees.append(
            f'<circle class="sc-leaf{R.choice([1, 2, 2, 3])}" cx="{f(x + dx * s)}" '
            f'cy="{f(y + dy * s)}" r="{f(r * s)}"/>'
        )
add("".join(trees))

grass = []
for _ in range(160):
    x = R.uniform(-20, W + 20)
    y = R.uniform(GROUND + 50, H)
    if abs(x - (door - 60 - (y - GROUND) * 0.6)) < 80:
        continue
    h = R.uniform(4, 9)
    grass.append(f"M{f(x)} {f(y)}l{f(R.uniform(-2, 2))} {f(-h)}")
add(f'<path class="sc-grass" fill="none" stroke-linecap="round" d="{"".join(grass)}"/>')
add(f'<rect class="sc-grainlayer" width="{W}" height="{H}" filter="url(#sc-grain)"/>')

SVG = (
    f'<svg class="sc-art" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMax slice" '
    'focusable="false" '
    'aria-hidden="true" '
    f'xmlns="http://www.w3.org/2000/svg">' + "".join(out) + "</svg>"
)

if __name__ == "__main__":
    print(len(SVG))
