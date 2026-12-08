# -*- coding: utf-8 -*-
# Auto Dimension - pure 2D geometry (no Revit imports, testable anywhere).
#
# Points and vectors are (x, y) tuples in feet. Everything a builder needs
# to decide WHAT to dimension lives here: direction frames, witness-line
# visibility, de-duplication and layer packing.

from __future__ import division

import math

EPS = 1e-9
MM = 1.0 / 304.8


# ---------------------------------------------------------------- vectors

def sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def add(a, b):
    return (a[0] + b[0], a[1] + b[1])


def mul(a, s):
    return (a[0] * s, a[1] * s)


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def length(a):
    return math.sqrt(a[0] * a[0] + a[1] * a[1])


def norm(a):
    l = length(a)
    if l < EPS:
        return (0.0, 0.0)
    return (a[0] / l, a[1] / l)


def perp(a):
    """Rotate +90 degrees."""
    return (-a[1], a[0])


def dist(a, b):
    return length(sub(a, b))


def lerp(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def mid(a, b):
    return lerp(a, b, 0.5)


def is_parallel(d1, d2, tol_deg=1.0):
    return abs(cross(norm(d1), norm(d2))) < math.sin(math.radians(tol_deg))


# ---------------------------------------------------------------- frames

HALF_PI = math.pi / 2.0


def angle_mod90(d):
    a = math.atan2(d[1], d[0]) % HALF_PI
    if a > HALF_PI - 1e-12:
        a = 0.0
    return a


def circ_dist90(a, b):
    diff = abs(a - b) % HALF_PI
    return min(diff, HALF_PI - diff)


class Frame(object):
    """An orthogonal pair of building axes. ax is the 'X-like' axis
    (angle in [0, 90) degrees), ay = ax rotated +90."""

    def __init__(self, angle, index=0):
        self.angle = angle % HALF_PI
        self.index = index
        self.ax = (math.cos(self.angle), math.sin(self.angle))
        self.ay = perp(self.ax)

    def axis(self, idx):
        return self.ax if idx == 0 else self.ay

    def local(self, p):
        return (dot(p, self.ax), dot(p, self.ay))

    def world(self, u, v):
        return add(mul(self.ax, u), mul(self.ay, v))

    def classify(self, d, tol_deg=1.0):
        """0 if d runs along ax, 1 if along ay, None if off-frame."""
        d = norm(d)
        s = math.sin(math.radians(tol_deg))
        if abs(cross(d, self.ax)) < s:
            return 0
        if abs(cross(d, self.ay)) < s:
            return 1
        return None

    def matches(self, d, tol_deg=1.0):
        return self.classify(d, tol_deg) is not None

    def __repr__(self):
        return "Frame({0:.3f} deg)".format(math.degrees(self.angle))


def dominant_frames(dirs_with_len, tol_deg=1.0, min_share=0.03):
    """Cluster directions modulo 90 degrees (length-weighted circular mean
    on the 4-theta circle). Returns Frames, heaviest first."""
    items = []
    for d, w in dirs_with_len:
        if w <= EPS or length(d) < EPS:
            continue
        items.append((angle_mod90(d), w))
    if not items:
        return [Frame(0.0, 0)]
    items.sort(key=lambda x: -x[1])
    tol = math.radians(tol_deg)
    clusters = []   # [sum_sin, sum_cos, weight, angle]
    for a, w in items:
        hit = None
        for c in clusters:
            if circ_dist90(a, c[3]) < tol:
                hit = c
                break
        if hit is None:
            clusters.append([math.sin(4 * a) * w, math.cos(4 * a) * w, w, a])
        else:
            hit[0] += math.sin(4 * a) * w
            hit[1] += math.cos(4 * a) * w
            hit[2] += w
            hit[3] = (math.atan2(hit[0], hit[1]) / 4.0) % HALF_PI
    total = sum(c[2] for c in clusters)
    clusters.sort(key=lambda c: -c[2])
    frames = []
    for c in clusters:
        if c[2] / total < min_share and frames:
            continue
        frames.append(Frame(c[3], len(frames)))
    return frames


# ---------------------------------------------------------------- rays

def ray_segment_t(origin, d, a, b):
    """Distance t >= 0 along unit ray d where it crosses segment ab,
    or None. Parallel / collinear segments are ignored."""
    e = sub(b, a)
    den = cross(d, e)
    if abs(den) < EPS:
        return None
    w = sub(a, origin)
    t = cross(w, e) / den
    s = cross(w, d) / den
    if s < -1e-9 or s > 1 + 1e-9:
        return None
    return t


def ray_blocked(origin, d, segments, t_min=3 * MM, t_max=None):
    """True if the ray from origin along d crosses any segment
    (a, b) beyond t_min (so segments touching the origin don't count)."""
    for a, b in segments:
        t = ray_segment_t(origin, d, a, b)
        if t is None or t <= t_min:
            continue
        if t_max is not None and t > t_max:
            continue
        return True
    return False


def ray_first_hit(origin, d, candidates, t_min=1 * MM, t_max=None):
    """candidates: list of (a, b, payload). Nearest crossing beyond
    t_min: (t, payload) or (None, None)."""
    best = (None, None)
    for a, b, payload in candidates:
        t = ray_segment_t(origin, d, a, b)
        if t is None or t <= t_min:
            continue
        if t_max is not None and t > t_max:
            continue
        if best[0] is None or t < best[0]:
            best = (t, payload)
    return best


def segment_intersection(p1, p2, q1, q2):
    """Intersection point of two finite segments or None."""
    r = sub(p2, p1)
    s = sub(q2, q1)
    den = cross(r, s)
    if abs(den) < EPS:
        return None
    w = sub(q1, p1)
    t = cross(w, s) / den
    u = cross(w, r) / den
    if -1e-9 <= t <= 1 + 1e-9 and -1e-9 <= u <= 1 + 1e-9:
        return add(p1, mul(r, t))
    return None


def point_segment_distance(p, a, b):
    ab = sub(b, a)
    l2 = dot(ab, ab)
    if l2 < EPS:
        return dist(p, a)
    t = max(0.0, min(1.0, dot(sub(p, a), ab) / l2))
    return dist(p, add(a, mul(ab, t)))


def signed_area(pts):
    s = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return s / 2.0


# ------------------------------------------------- visibility (exterior)

def visible_perpendicular(segments, frame, axis_idx, side, all_segments,
                          tol_deg=1.0):
    """Faces that witness-line out to one side of the building.

    segments     : candidate outline segments [(a, b, payload)]
    axis_idx     : the string measures along frame.axis(axis_idx)
    side         : +1 / -1, the outward direction is side * other axis
    Returns [(a, b, payload, tip)] for segments perpendicular to the
    measured axis whose outward tip can see out without crossing the
    outline. tip is the endpoint the witness line leaves from."""
    other = 1 - axis_idx
    out_dir = mul(frame.axis(other), side)
    obstacles = [(s[0], s[1]) for s in all_segments]
    res = []
    for a, b, payload in segments:
        if frame.classify(sub(b, a), tol_deg) != other:
            continue
        # endpoint that lies furthest out
        tip = a if dot(a, out_dir) >= dot(b, out_dir) else b
        if not ray_blocked(tip, out_dir, obstacles):
            res.append((a, b, payload, tip))
    return res


def visible_parallel(segments, frame, axis_idx, side, all_segments,
                     tol_deg=1.0, samples=(0.25, 0.5, 0.75)):
    """Facade segments that run along the measured axis, face the given
    side and can see out at one of the sample points."""
    other = 1 - axis_idx
    out_dir = mul(frame.axis(other), side)
    obstacles = [(s[0], s[1]) for s in all_segments]
    res = []
    for a, b, payload in segments:
        if frame.classify(sub(b, a), tol_deg) != axis_idx:
            continue
        for t in samples:
            p = lerp(a, b, t)
            if not ray_blocked(p, out_dir, obstacles):
                res.append((a, b, payload))
                break
    return res


# ---------------------------------------------------------------- dedupe and layers

def dedupe_values(items, tol=0.5 * MM, value=lambda x: x.value,
                  priority=lambda x: 0):
    """Sort by value and collapse items closer than tol. Within a cluster
    the item with the LOWEST priority number wins. Items whose value is
    None are kept at the end untouched (Revit sorts them)."""
    known = [i for i in items if value(i) is not None]
    unknown = [i for i in items if value(i) is None]
    known.sort(key=value)
    out = []
    for it in known:
        if out and abs(value(it) - value(out[-1])) < tol:
            if priority(it) < priority(out[-1]):
                out[-1] = it
            continue
        out.append(it)
    return out + unknown


def overlaps(a0, a1, b0, b1, gap=0.0):
    return not (a1 + gap < b0 or b1 + gap < a0)


def assign_layers(spans):
    """spans: list of (lo, hi). Greedy interval packing; returns a layer
    index per span so overlapping spans never share a layer."""
    order = sorted(range(len(spans)), key=lambda i: spans[i][0])
    layer_ends = []
    res = [0] * len(spans)
    for i in order:
        lo, hi = spans[i]
        placed = False
        for k, end in enumerate(layer_ends):
            if lo > end:
                layer_ends[k] = hi
                res[i] = k
                placed = True
                break
        if not placed:
            layer_ends.append(hi)
            res[i] = len(layer_ends) - 1
    return res


def boxes_overlap(b1, b2, pad=0.0):
    """Boxes are (xmin, ymin, xmax, ymax)."""
    return not (b1[2] + pad <= b2[0] or b2[2] + pad <= b1[0] or
                b1[3] + pad <= b2[1] or b2[3] + pad <= b1[1])


# ---------------------------------------------------------------- buildings

def loop_bbox(segs):
    xs = [p[0] for s in segs for p in (s[0], s[1])]
    ys = [p[1] for s in segs for p in (s[0], s[1])]
    return (min(xs), min(ys), max(xs), max(ys))


def segment_distance(a, b, c, d):
    if segment_intersection(a, b, c, d) is not None:
        return 0.0
    return min(point_segment_distance(a, c, d), point_segment_distance(b, c, d),
               point_segment_distance(c, a, b), point_segment_distance(d, a, b))


def _loops_within(l1, l2, limit):
    for a, b in l1:
        for c, d in l2:
            if segment_distance(a, b, c, d) <= limit:
                return True
    return False


def cluster_loops(loops, merge_dist, min_area):
    """Group building outlines (each a list of (a, b) segments) into
    buildings. Outlines closer than merge_dist are one building; buildings
    whose footprint is below min_area are returned separately as 'small'.
    Returns (buildings, small): lists of loop-index lists, buildings
    ordered left to right, then top to bottom."""
    n = len(loops)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    boxes = [loop_bbox(lp) if lp else None for lp in loops]
    for i in range(n):
        for j in range(i + 1, n):
            bi, bj = boxes[i], boxes[j]
            if bi is None or bj is None:
                continue
            if not boxes_overlap(bi, bj, merge_dist):
                continue
            if find(i) != find(j) and _loops_within(loops[i], loops[j], merge_dist):
                parent[find(i)] = find(j)
    groups = {}
    for i in range(n):
        if loops[i]:
            groups.setdefault(find(i), []).append(i)
    big = []
    small = []
    for idxs in groups.values():
        area = sum(abs(signed_area([s[0] for s in loops[i]])) for i in idxs)
        (big if area >= min_area else small).append(sorted(idxs))

    def key(idxs):
        xs = [boxes[i] for i in idxs]
        return (round(min(b[0] for b in xs), 1), -round(max(b[3] for b in xs), 1))
    big.sort(key=key)
    return big, small
