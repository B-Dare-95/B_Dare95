# -*- coding: utf-8 -*-
# Auto Dimension - dialog preview: a fixed sample building drawn with the
# strings each checked option adds. Pure drawing data here (testable
# anywhere); to_wpf() turns it into a scalable WPF canvas.
#
# Colours: grids green, exterior blue, interior red, elevations/sections
# yellow. Grey lines are witness lines from a tick to the face it measures.

from __future__ import division

GREEN = "#42BE65"
BLUE = "#4589FF"
RED = "#FA4D56"
YELLOW = "#F1C21B"
GRID = "#8D8D8D"
WITNESS = "#6F6F6F"
EDGE = "#C6C6C6"
FILL = "#262626"
HOLE = "#1E1E1E"
SHAFT = "#393939"
LABEL = "#A8A8A8"

GRID_KEYS = ("grids_individual", "grids_overall")
EXT_KEYS = ("ext_openings", "ext_walls", "ext_overall")
INT_KEYS = ("int_walls", "rooms", "int_openings")


class Pic(object):
    """A list of drawing primitives in a w x h box (SVG-like coordinates)."""

    def __init__(self, w, h):
        self.w = w
        self.h = h
        self.items = []

    def line(self, x1, y1, x2, y2, color, width, dash=None):
        self.items.append(("line", x1, y1, x2, y2, color, width, dash))

    def rect(self, x, y, w, h, fill, stroke, sw):
        self.items.append(("rect", x, y, w, h, fill, stroke, sw))

    def poly(self, pts, fill, stroke, sw):
        self.items.append(("poly", pts, fill, stroke, sw))

    def circle(self, cx, cy, r, stroke, sw):
        self.items.append(("circle", cx, cy, r, stroke, sw))

    def text(self, x, y, txt, size, color, anchor="start"):
        self.items.append(("text", x, y, txt, size, color, anchor))


# ------------------------------------------------------------ strings

def hd(p, pts, y, c):
    """Horizontal string at height y. pts: (x,) or (x, y_of_face)."""
    xs = sorted(q[0] for q in pts)
    p.line(xs[0] - 2, y, xs[-1] + 2, y, c, 0.7)
    for q in pts:
        x = q[0]
        if len(q) > 1 and q[1] is not None:
            d = 1 if q[1] > y else -1
            p.line(x, y - 2 * d, x, q[1] - 1.2 * d, WITNESS, 0.35)
        p.line(x - 1.6, y + 1.6, x + 1.6, y - 1.6, c, 0.9)


def vd(p, pts, x, c):
    """Vertical string at x. pts: (y,) or (y, x_of_face)."""
    ys = sorted(q[0] for q in pts)
    p.line(x, ys[0] - 2, x, ys[-1] + 2, c, 0.7)
    for q in pts:
        y = q[0]
        if len(q) > 1 and q[1] is not None:
            d = 1 if q[1] > x else -1
            p.line(x - 2 * d, y, q[1] - 1.2 * d, y, WITNESS, 0.35)
        p.line(x - 1.6, y + 1.6, x + 1.6, y - 1.6, c, 0.9)


def stack(p, on, layers, draw, base, direction, step, c):
    """Composer in miniature: layers outward from base; a layer measuring
    exactly what an inner one measures is dropped (as the tool does)."""
    seen = []
    pos = base
    for key, pts in layers:
        if key not in on:
            continue
        sig = tuple(sorted(round(q[0], 3) for q in pts))
        if sig in seen:
            continue
        seen.append(sig)
        pos += direction * step
        draw(p, pts, pos, c)
    return pos


# ------------------------------------------------------------ plan

def _l_building(p, on, ox, oy, k):
    """L-shaped sample (90 x 60 units, notch top right, a shaft in the
    bottom-left room). Returns (top, left, X, V)."""
    def X(u):
        return ox + u * k

    def V(v):
        return oy + v * k

    outline = [(0, 0), (50, 0), (50, 27), (90, 27), (90, 60), (0, 60)]
    p.poly([(X(u), V(v)) for u, v in outline], FILL, EDGE, 1.4)
    p.rect(X(0), V(48), 8 * k, 12 * k, SHAFT, EDGE, 0.8)
    p.line(X(0), V(48), X(8), V(60), WITNESS, 0.5)
    p.line(X(8), V(48), X(0), V(60), WITNESS, 0.5)
    p.line(X(25), V(0), X(25), V(60), EDGE, 0.8)
    p.line(X(50), V(27), X(50), V(60), EDGE, 0.8)
    for a, b, c, d in ((12, 60, 19, 60), (62, 60, 72, 60), (30, 0, 38, 0),
                       (66, 27, 74, 27), (90, 38, 90, 46), (25, 36, 25, 44)):
        p.line(X(a), V(b), X(c), V(d), FILL, 2.2)
    if "curtain_grids" in on:
        u = 62.0
        while u <= 72.01:
            p.line(X(u), V(58.5), X(u), V(61.5), EDGE, 0.4)
            u += 2.5
    st = 5
    top = stack(p, on, [
        ("ext_openings", [(X(0), V(0)), (X(30), V(0)), (X(38), V(0)), (X(50), V(0)),
                          (X(66), V(27)), (X(74), V(27)), (X(90), V(27))]),
        ("ext_walls", [(X(0), V(0)), (X(50), V(0)), (X(90), V(27))]),
        ("ext_overall", [(X(0), V(0)), (X(90), V(27))])], hd, V(0), -1, st, BLUE)
    stack(p, on, [
        ("ext_openings", [(X(0), V(60)), (X(12), V(60)), (X(19), V(60)),
                          (X(62), V(60)), (X(72), V(60)), (X(90), V(60))]),
        ("ext_walls", [(X(0), V(60)), (X(90), V(60))]),
        ("ext_overall", [(X(0), V(60)), (X(90), V(60))])], hd, V(60), 1, st, BLUE)
    stack(p, on, [
        ("ext_openings", [(V(0), X(50)), (V(27), X(90)), (V(38), X(90)),
                          (V(46), X(90)), (V(60), X(90))]),
        ("ext_walls", [(V(0), X(50)), (V(27), X(90)), (V(60), X(90))]),
        ("ext_overall", [(V(0), X(50)), (V(60), X(90))])], vd, X(90), 1, st, BLUE)
    lft = stack(p, on, [
        ("ext_openings", [(V(0), X(0)), (V(60), X(0))]),
        ("ext_walls", [(V(0), X(0)), (V(60), X(0))]),
        ("ext_overall", [(V(0), X(0)), (V(60), X(0))])], vd, X(0), -1, st, BLUE)
    # rooms: both directions, Wall Corners first, Clear width one layer in
    ist = 4
    rooms = [
        (V(15), [(X(0),), (X(8), V(48)), (X(25),)], [(X(0),), (X(25),)],
         X(6), [(V(0),), (V(48),), (V(60), X(8))], [(V(0),), (V(48),)]),
        (V(15), [(X(25),), (X(50),)], [(X(25),), (X(50),)],
         X(31), [(V(0),), (V(60),)], [(V(0),), (V(60),)]),
        (V(35), [(X(50),), (X(90),)], [(X(50),), (X(90),)],
         X(60), [(V(27),), (V(60),)], [(V(27),), (V(60),)]),
    ]
    for hy, h_iw, h_cw, vx, v_iw, v_cw in rooms:
        stack(p, on, [("int_walls", h_iw), ("rooms", h_cw)], hd, hy - ist, 1, ist, RED)
        stack(p, on, [("int_walls", v_iw), ("rooms", v_cw)], vd, vx - ist, 1, ist, RED)
    if "int_openings" in on:
        hd(p, [(X(8),), (X(12),), (X(19),), (X(25),)], V(56), RED)
        hd(p, [(X(25),), (X(30),), (X(38),), (X(50),)], V(4), RED)
        hd(p, [(X(50),), (X(62),), (X(72),), (X(90),)], V(56), RED)
        hd(p, [(X(50),), (X(66),), (X(74),), (X(90),)], V(31), RED)
        vd(p, [(V(0),), (V(36),), (V(44),), (V(60),)], X(21), RED)
        vd(p, [(V(27),), (V(38),), (V(46),), (V(60),)], X(86), RED)
    return top, lft, X, V


def plan(on, separate=False):
    W = 270 if separate else 210
    H = 165
    p = Pic(W, H)
    spots = [(38, 58, 0.75), (150, 58, 0.75)] if separate else [(62, 52, 1.0)]
    gu = [0, 25, 50, 90]
    gv = [0, 27, 60]
    # grids first (under everything)
    first = None
    for n, (ox, oy, k) in enumerate(spots):
        for u in gu:
            x = ox + u * k
            p.line(x, 9, x, H - 6, GRID, 0.4, (3, 2))
            p.circle(x, 6, 3.2, GRID, 0.5)
        if first is None:
            first = (ox, oy, k)
    for v in gv:
        y = first[1] + v * first[2]
        p.line(9, y, W - 6, y, GRID, 0.4, (3, 2))
        p.circle(6, y, 3.2, GRID, 0.5)
    for n, (ox, oy, k) in enumerate(spots):
        top, lft, X, V = _l_building(p, on, ox, oy, k)
        yt, xl = top, lft
        gx = [(X(u), V(0)) for u in gu]
        if "grids_individual" in on:
            yt -= 5
            hd(p, gx, yt, GREEN)
            if n == 0:
                xl -= 5
                vd(p, [(V(v), X(0)) for v in gv], xl, GREEN)
        if "grids_overall" in on:
            yt -= 5
            hd(p, [gx[0], gx[-1]], yt, GREEN)
            if n == 0:
                xl -= 5
                vd(p, [(V(0), X(0)), (V(60), X(0))], xl, GREEN)
        if separate:
            p.text(X(45), V(70) + 8, "B{0}".format(n + 1), 7, LABEL, "middle")
    return p


# ------------------------------------------------------------ elevation / section

LEVELS = [130, 95, 60, 28]


def _levels(p, on, x1, x2, lx):
    for i, y in enumerate(LEVELS):
        p.line(x1, y, x2, y, GRID, 0.4, (3, 2))
        p.text(x2 + 2, y + 2, "L{0}".format(i), 6, LABEL)
    if "levels" in on:
        vd(p, [(y,) for y in LEVELS], lx, YELLOW)


def elevation(on):
    p = Pic(200, 150)
    p.rect(40, 28, 105, 102, FILL, EDGE, 1.2)
    for x, y in ((52, 107), (80, 107), (52, 72), (80, 72), (52, 38), (80, 38)):
        p.rect(x, y, 14, 16, None, EDGE, 0.6)
    p.rect(108, 100, 28, 30, HOLE, EDGE, 0.6)
    for x in range(108, 137, 7):
        p.line(x, 100, x, 130, EDGE, 0.4)
    _levels(p, on, 30, 170, 180)
    if "elev_openings" in on:
        vd(p, [(95,), (107,), (123,)], 74, YELLOW)
        vd(p, [(60,), (72,), (88,)], 74, YELLOW)
    if "curtain_grids" in on:
        hd(p, [(108,), (115,), (122,), (129,), (136,)], 137, YELLOW)
        hd(p, [(108,), (136,)], 143, YELLOW)
    return p


def section(on):
    p = Pic(200, 150)
    for y in (130, 95, 60):
        p.rect(35, y, 120, 3, WITNESS, None, 0)
    for x, y0, y1 in ((45, 95, 130), (45, 60, 95), (140, 95, 130), (140, 60, 95)):
        p.rect(x - 2.5, y0 + 3, 5, y1 - y0 - 3, EDGE, None, 0)
    p.rect(95, 98, 10, 20, HOLE, EDGE, 0.6)
    _levels(p, on, 30, 170, 180)
    if "wall_heights" in on:
        for x in (54, 131):
            vd(p, [(98,), (130,)], x, YELLOW)
            vd(p, [(63,), (95,)], x, YELLOW)
    if "elev_openings" in on:
        vd(p, [(98,), (118,), (130,)], 110, YELLOW)
    return p


def build(kind, on, separate=False):
    if kind == "plan":
        return plan(on, separate)
    if kind == "elev":
        return elevation(on)
    return section(on)


# ------------------------------------------------------------ WPF

_brushes = {}


def _brush(hexstr):
    b = _brushes.get(hexstr)
    if b is None:
        from System.Windows.Media import BrushConverter
        b = BrushConverter().ConvertFromString(hexstr)
        _brushes[hexstr] = b
    return b


def to_wpf(pic):
    """A Canvas holding the picture, inside a Viewbox that scales it."""
    from System.Windows import Point
    from System.Windows.Controls import Canvas, TextBlock, Viewbox
    from System.Windows.Media import DoubleCollection, PointCollection, Stretch
    from System.Windows.Shapes import Ellipse, Line, Polygon, Rectangle

    cv = Canvas()
    cv.Width = pic.w
    cv.Height = pic.h
    for it in pic.items:
        kind = it[0]
        if kind == "line":
            _k, x1, y1, x2, y2, color, width, dash = it
            ln = Line()
            ln.X1, ln.Y1, ln.X2, ln.Y2 = x1, y1, x2, y2
            ln.Stroke = _brush(color)
            ln.StrokeThickness = width
            if dash:
                dc = DoubleCollection()
                for d in dash:
                    dc.Add(d / float(width))    # WPF dashes are in stroke widths
                ln.StrokeDashArray = dc
            cv.Children.Add(ln)
        elif kind == "rect":
            _k, x, y, w, h, fill, stroke, sw = it
            r = Rectangle()
            r.Width = w
            r.Height = h
            if fill:
                r.Fill = _brush(fill)
            if stroke and sw:
                r.Stroke = _brush(stroke)
                r.StrokeThickness = sw
            Canvas.SetLeft(r, x)
            Canvas.SetTop(r, y)
            cv.Children.Add(r)
        elif kind == "poly":
            _k, pts, fill, stroke, sw = it
            pg = Polygon()
            pc = PointCollection()
            for x, y in pts:
                pc.Add(Point(x, y))
            pg.Points = pc
            if fill:
                pg.Fill = _brush(fill)
            pg.Stroke = _brush(stroke)
            pg.StrokeThickness = sw
            cv.Children.Add(pg)
        elif kind == "circle":
            _k, cx, cy, r, stroke, sw = it
            e = Ellipse()
            e.Width = e.Height = 2 * r
            e.Stroke = _brush(stroke)
            e.StrokeThickness = sw
            Canvas.SetLeft(e, cx - r)
            Canvas.SetTop(e, cy - r)
            cv.Children.Add(e)
        elif kind == "text":
            _k, x, y, txt, size, color, anchor = it
            tb = TextBlock()
            tb.Text = txt
            tb.FontSize = size
            tb.Foreground = _brush(color)
            left = x - (len(txt) * size * 0.3 if anchor == "middle" else 0)
            Canvas.SetLeft(tb, left)
            Canvas.SetTop(tb, y - size)
            cv.Children.Add(tb)
    vb = Viewbox()
    vb.Stretch = Stretch.Uniform
    vb.Child = cv
    return vb
