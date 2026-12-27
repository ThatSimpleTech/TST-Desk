#!/usr/bin/env python3
"""Builds TST Pixel, the face of the Retro look, from glyphs.txt and accents.txt (TD-5567).

Needs Python 3 with fonttools and brotli. In ui/, it writes the file the app ships, the same bytes each time:
    python3 scripts/retro-font/build_font.py static/fonts/tst-pixel-bold.woff2

16 dots of drawing to the em, so it is sharp at 16 px and at 32 px."""
import sys, unicodedata
from pathlib import Path
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

here = Path(__file__).parent
UNIT, CAP = 64, 10  # font units per pixel; rows from cap height to the line
def read(name):
    out, key, top = {}, None, 0
    for line in (here / name).read_text(encoding="utf-8").splitlines():
        if line.startswith("= "):
            rest = line[2:].rstrip()
            key, _, at = (rest[0], "", rest[1:].strip()) if name == "glyphs.txt" else (rest, "", "")
            out[key] = (int(at[1:]) if at.startswith("@") else 0, [])
        elif key and line and not line.startswith("# "):
            out[key][1].append(line.rstrip())
    return out

def pixels(top, rows):
    return {(x, top + y) for y, r in enumerate(rows) for x, c in enumerate(r) if c == "#"}

raw = read("glyphs.txt")
marks = {k: pixels(t, r) for k, (t, r) in read("accents.txt").items()}
glyphs = {ch: (pixels(t, r), max(len(x) for x in r)) for ch, (t, r) in raw.items()}
for ch, (t, r) in raw.items():
    if len({len(x) for x in r}) != 1: print("uneven rows in", ch, [len(x) for x in r])

NAMES = {"\u0300": "grave", "\u0301": "acute", "\u0302": "circ", "\u0303": "tilde", "\u0308": "uml", "\u030a": "ring", "\u030c": "caron", "\u0327": "cedil", "\u0304": "macron", "\u0306": "breve", "\u0307": "dot", "\u030b": "dacute", "\u0328": "ogonek"}
DOTLESS = {(x, y) for x, y in glyphs["i"][0] if y > 2}
def compose(ch):
    d = unicodedata.normalize("NFD", ch)
    if len(d) != 2 or d[0] not in glyphs or d[1] not in NAMES: return None
    base, width = glyphs[d[0]]
    if d[0] == "i" and NAMES[d[1]] != "ogonek": base = DOTLESS
    mark = marks[NAMES[d[1]]]; mw = 1 + max(x for x, _ in mark); mh = 1 + max(y for _, y in mark)
    pad = max(0, -(-(mw - width) // 2))
    base = {(x + pad, y) for x, y in base}; width += 2 * pad if mw > width else 0
    x0 = (width - mw) // 2
    if NAMES[d[1]] == "cedil": y0 = CAP
    elif NAMES[d[1]] == "ogonek": y0, x0 = CAP, width - mw
    else:
        top = min(y for _, y in base); y0 = top - mh - (0 if mh == 3 and top == 0 else 1)
    return base | {(x + x0, y + y0) for x, y in mark}, max(width, mw)
for cp in list(range(0xC0, 0x180)):
    ch = chr(cp)
    if ch in glyphs: continue
    made = compose(ch)
    if made: glyphs[ch] = made
glyphs["\u2011"] = glyphs["\u00ad"] = glyphs["-"]
glyphs["Đ"], glyphs["ı"], glyphs["\u03bc"] = glyphs["Ð"], (DOTLESS, glyphs["i"][1]), glyphs["µ"]
glyphs["\u2032"], glyphs["\u2033"] = glyphs["'"], glyphs['"']

def outline(px):
    """Contours around the filled cells, merged into the longest straight edges."""
    edges = {}
    def add(a, b): edges.setdefault(a, []).append(b)
    for x, y in px:
        if (x, y - 1) not in px: add((x, y), (x + 1, y))
        if (x + 1, y) not in px: add((x + 1, y), (x + 1, y + 1))
        if (x, y + 1) not in px: add((x + 1, y + 1), (x, y + 1))
        if (x - 1, y) not in px: add((x, y + 1), (x, y))
    loops = []
    while edges:
        start = next(iter(edges)); at = start; loop = [at]; came = None
        while True:
            outs = edges[at]
            if len(outs) > 1 and came:  # at a corner where two cells touch, turn right so that they stay apart
                turn = {(1, 0): (0, 1), (0, 1): (-1, 0), (-1, 0): (0, -1), (0, -1): (1, 0)}[came]
                nxt = next((o for o in outs if (o[0] - at[0], o[1] - at[1]) == turn), outs[0])
            else: nxt = outs[0]
            outs.remove(nxt)
            if not outs: del edges[at]
            came = (nxt[0] - at[0], nxt[1] - at[1]); at = nxt
            if at == start: break
            loop.append(at)
        loops.append([p for i, p in enumerate(loop) if not ((loop[i-1][0] == p[0] == loop[(i+1) % len(loop)][0]) or (loop[i-1][1] == p[1] == loop[(i+1) % len(loop)][1]))])
    return loops

order, cmap, table, metrics = [".notdef", "space"], {32: "space", 0xA0: "space", 0x202F: "space", 0x2009: "space"}, {}, {}
def draw(px):
    pen = TTGlyphPen(None)
    for loop in outline(px):
        pts = [(x * UNIT, (CAP - y) * UNIT) for x, y in loop]
        pen.moveTo(pts[0]); [pen.lineTo(p) for p in pts[1:]]; pen.closePath()
    return pen.glyph()
table[".notdef"] = draw(pixels(0, ["#######"] + ["#.....#"] * 8 + ["#######"])); metrics[".notdef"] = (8 * UNIT, 0)
table["space"] = TTGlyphPen(None).glyph(); metrics["space"] = (4 * UNIT, 0)
for ch, (px, width) in sorted(glyphs.items()):
    name = f"uni{ord(ch):04X}"
    order.append(name); cmap[ord(ch)] = name; table[name] = draw(px)
    left = min((x for x, _ in px), default=0)
    metrics[name] = ((width + 1) * UNIT, left * UNIT)
fb = FontBuilder(16 * UNIT, isTTF=True)
fb.setupGlyphOrder(order); fb.setupCharacterMap(cmap); fb.setupGlyf(table); fb.setupHorizontalMetrics(metrics)
fb.setupHorizontalHeader(ascent=13 * UNIT, descent=-3 * UNIT)
fb.setupNameTable({"familyName": "TST Pixel", "styleName": "Bold", "uniqueFontIdentifier": "TST Pixel Bold 1", "fullName": "TST Pixel Bold", "psName": "TSTPixel-Bold", "version": "Version 1.000",
  "copyright": "Drawn for TST Desk by That Simple Tech."})
fb.setupOS2(sTypoAscender=13 * UNIT, sTypoDescender=-3 * UNIT, sTypoLineGap=0, usWinAscent=13 * UNIT, usWinDescent=3 * UNIT, sxHeight=7 * UNIT, sCapHeight=10 * UNIT, usWeightClass=700)
fb.setupPost(); fb.setupHead(unitsPerEm=16 * UNIT, created=3870000000, modified=3870000000)
fb.font.recalcTimestamp = False
fb.font.flavor = "woff2"; fb.save(sys.argv[1])
missing = [chr(c) for c in [*range(0x21, 0x7F), *range(0xA1, 0x100)] if c not in cmap]
print(len(cmap), "characters; of Latin-1 not drawn:", " ".join(missing), "size", Path(sys.argv[1]).stat().st_size)
