# -*- coding: utf-8 -*-
"""bd_geom - shared geometry helpers for B-Dare95 tools.

Usage in a button script:

    import bd_geom

    loops = bd_geom.chain_loops(sketch_curves)          # closed CurveLoops
    run = bd_geom.chain_curves(curves, on_gap="raise")  # one head-to-tail chain
    if bd_geom.point_in_polygon(x, y, outline): ...

Rules for this file (it reaches every user on the next auto-update):
- IronPython 2.7 only: no f-strings, no nonlocal, u"..." for \\u escapes.
- Pure geometry: no document, no transactions, no UI.
- Change a function's behaviour only if every tool using it still works.
  Add a new function or a new keyword instead when in doubt.

Author: Mohamed Bedair
"""

from Autodesk.Revit.DB import CurveLoop

TOL = 1e-6      # feet - absorbs floating-point noise only


# =============================================================================
# CURVE CHAINS
# =============================================================================
def chain_loops(curves, tol=TOL):
    """Order a flat list of curves into closed CurveLoops, reversing curves
    where needed. Used for sketch profiles (floors, ceilings, shafts).
    Raises ValueError("the sketch has an open boundary loop") when a loop
    can't be closed."""
    remaining = list(curves)
    loops = []
    while remaining:
        chain = [remaining.pop(0)]
        start = chain[0].GetEndPoint(0)
        while not chain[-1].GetEndPoint(1).IsAlmostEqualTo(start, tol):
            end = chain[-1].GetEndPoint(1)
            nxt = None
            for i, crv in enumerate(remaining):
                if crv.GetEndPoint(0).IsAlmostEqualTo(end, tol):
                    nxt = remaining.pop(i)
                    break
                if crv.GetEndPoint(1).IsAlmostEqualTo(end, tol):
                    nxt = remaining.pop(i).CreateReversed()
                    break
            if nxt is None:
                raise ValueError("the sketch has an open boundary loop")
            chain.append(nxt)
        loop = CurveLoop()
        for crv in chain:
            loop.Append(crv)
        loops.append(loop)
    return loops


def chain_curves(curves, tol=TOL, on_gap="raise"):
    """Order curves into one head-to-tail chain, starting from the first
    curve and reversing curves where needed. Returns a list of curves.

    on_gap - what happens when no remaining curve touches the chain's end:
        "raise": raise an Exception that names the gap in feet
        "keep":  return the chain so far plus the unconnected curves as they are
    An empty input gives an empty list."""
    if not curves:
        return []
    remaining = list(curves)
    ordered = [remaining.pop(0)]
    while remaining:
        end = ordered[-1].GetEndPoint(1)
        picked = None
        for i, crv in enumerate(remaining):
            if crv.GetEndPoint(0).DistanceTo(end) < tol:
                picked = remaining.pop(i)
                break
            if crv.GetEndPoint(1).DistanceTo(end) < tol:
                picked = remaining.pop(i).CreateReversed()
                break
        if picked is None:
            if on_gap == "keep":
                return ordered + remaining
            gap = min(min(end.DistanceTo(c.GetEndPoint(0)), end.DistanceTo(c.GetEndPoint(1)))
                      for c in remaining)
            raise Exception("Cannot form a continuous loop, gap of {0:.6f} ft.".format(gap))
        ordered.append(picked)
    return ordered


# =============================================================================
# POINTS AND POLYGONS (plan, X / Y only)
# =============================================================================
def _xy_list(polygon):
    """(x, y) tuples from tuples or XYZ / UV points (checked once, not per point)."""
    pts = list(polygon)
    if pts and not isinstance(pts[0], (tuple, list)):
        if hasattr(pts[0], "X"):
            return [(p.X, p.Y) for p in pts]
        return [(p.U, p.V) for p in pts]
    return pts


def point_in_polygon(x, y, polygon):
    """True when (x, y) lies inside the polygon (ray casting, plan only).
    polygon: a list of (x, y) tuples or of XYZ / UV points, not closed
    (the last point is not a repeat of the first). Points exactly on an
    edge can go either way."""
    pts = _xy_list(polygon)
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y):
            if x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                inside = not inside
        j = i
    return inside
