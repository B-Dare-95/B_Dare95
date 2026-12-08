# -*- coding: utf-8 -*-
# Auto Dimension - builders (one per dimension option). Each builder
# looks at the view and returns Refineries; the engine then applies ties,
# layout (Composer layers), reuse, creation and clean-up.

from __future__ import division

import math

from Autodesk.Revit.DB import (CurtainGridLine, FamilyInstance, Line, Options,
                               Wall, XYZ)

import gd_geom as g
import gd_revit as rv
from gd_core import (Refinery, RefItem, val2, across2, side_from,
                     P_FACE, P_JAMB, P_GRID, P_LEVEL, P_CENTER, P_EST)

MM = 1.0 / 304.8

SIDE_NAMES = {(0, 1): "Top", (0, -1): "Bottom", (1, 1): "Right", (1, -1): "Left"}


# ================================================================ helpers

def _names(s):
    raw = (s.get("refplanes") or "").replace(";", ",")
    return [n.strip() for n in raw.split(",") if n.strip()]


def wall_ref_for_face(ctx, face, elem, li, mode, plane):
    """Turn a wall's finish face into the reference the option asks for
    (finish / core face / centerline / core centerline).
    Returns RefItem. Falls back to the finish face, flagged doubtful."""
    m = face.mid2() if hasattr(face, "mid2") else (face.o.X, face.o.Y)
    where = XYZ(m[0], m[1], ctx.z)
    finish = RefItem(face.ref, val2(plane, m), "face", P_FACE, True, where)
    if mode in ("Finish face", "Both finish faces") or not isinstance(elem, Wall):
        return finish
    if li is not None:
        finish.doubtful = True
        ctx.note(None, "Linked walls use finish faces (core/centerline needs the host wall).")
        return finish
    o2 = rv.wall_orientation2(elem)
    offs = rv.wall_layer_offsets(elem)
    on_ext = g.dot(face.n2, o2) > 0
    if mode == "Core face":
        target = offs.get("Core face ext" if on_ext else "Core face int")
    elif mode == "Wall centerline":
        target = offs.get("Wall centerline")
    else:
        target = offs.get("Core centerline")
    # exterior finish face nearest this face (along the wall)
    ext = None
    best = None
    for f in ctx.cache.vertical(elem):
        if g.dot(f.n2, o2) < 0.99:
            continue
        d = g.point_segment_distance(m, f.seg[0], f.seg[1])
        if best is None or d < best:
            ext = f
            best = d
    if target is None or ext is None:
        finish.doubtful = True
        return finish
    if abs(target) < 0.5 * MM:
        return RefItem(ext.ref, val2(plane, ext.mid2()), "face", P_FACE, True, where)
    ref = None
    try:
        ref = ctx.prober.reference(elem, ext, target)
    except Exception:
        ref = None
    if ref is None:
        finish.doubtful = True
        return finish
    c_ext = g.dot(ext.mid2(), o2)
    p = g.add(m, g.mul(o2, (c_ext - target) - g.dot(m, o2)))
    return RefItem(ref, val2(plane, p), "wall-line", P_FACE, True, where)


def jamb_items(ctx, wall, li, insert, d2, plane, mode, names, z):
    """References for one opening in a wall along direction d2."""
    T = rv.transform_of(li)
    pts = rv.bbox_corners(insert, T)
    if not pts:
        return []
    zs = [p.Z for p in pts]
    if z is not None and not (min(zs) - 0.01 <= z <= max(zs) + 0.01):
        return []
    sv = [g.dot((p.X, p.Y), d2) for p in pts]
    s0, s1 = min(sv), max(sv)
    lp = rv.location_point(insert, T)
    if mode == "Rough opening (wall faces)":
        cands = []
        for f in ctx.cache.vertical(wall, li):
            if abs(g.dot(f.n2, d2)) < 0.99:
                continue
            if z is not None and not (f.zmin - 0.01 <= z <= f.zmax + 0.01):
                continue
            cands.append((g.dot(f.mid2(), d2), f))
        lo = _nearest(cands, s0, 250 * MM)
        hi = _nearest(cands, s1, 250 * MM)
        if lo is not None and hi is not None and lo[1] is not hi[1] and abs(lo[0] - hi[0]) > 1 * MM:
            return [RefItem(lo[1].ref, val2(plane, lo[1].mid2()), "jamb", P_JAMB),
                    RefItem(hi[1].ref, val2(plane, hi[1].mid2()), "jamb", P_JAMB)]
        mode = "Family left / right"   # fallback
    if not isinstance(insert, FamilyInstance):
        return []
    if mode == "Reference planes by name" and names:
        refs = rv.fam_ref_by_names(insert, names, li)
        return [RefItem(r, None, "named", P_EST, False) for r in refs]
    if mode == "Family center":
        refs = rv.fam_refs(insert, "CenterLeftRight", li)
        if refs and lp is not None:
            return [RefItem(refs[0], val2(plane, (lp.X, lp.Y)), "center", P_CENTER)]
        return []
    left = rv.fam_refs(insert, "Left", li)
    right = rv.fam_refs(insert, "Right", li)
    res = []
    # which family side lies at s0 depends on the hand direction
    try:
        hand = rv.tv(T, insert.HandOrientation)
        flip = g.dot((hand.X, hand.Y), d2) < 0
    except Exception:
        flip = False
    lv, rvv = (s1, s0) if flip else (s0, s1)
    if left:
        res.append(RefItem(left[0], val2(plane, g.mul(d2, lv)), "fam", P_EST, False))
    if right:
        res.append(RefItem(right[0], val2(plane, g.mul(d2, rvv)), "fam", P_EST, False))
    return res


def _nearest(cands, s, tol):
    best = None
    for v, f in cands:
        d = abs(v - s)
        if d <= tol and (best is None or d < abs(best[0] - s)):
            best = (v, f)
    return best


def center_item(ctx, fi, A, plane, names, li=None):
    T = rv.transform_of(li)
    lp = rv.location_point(fi, T)
    if lp is None:
        return None
    if names:
        refs = rv.fam_ref_by_names(fi, names, li)
        if refs:
            return RefItem(refs[0], val2(plane, (lp.X, lp.Y)), "named", P_CENTER, True,
                           XYZ(lp.X, lp.Y, ctx.z))
    try:
        hand = rv.tv(T, fi.HandOrientation)
        facing = rv.tv(T, fi.FacingOrientation)
    except Exception:
        return None
    kind = None
    if abs(g.dot((hand.X, hand.Y), A)) > 0.99:
        kind = "CenterLeftRight"
    elif abs(g.dot((facing.X, facing.Y), A)) > 0.99:
        kind = "CenterFrontBack"
    if kind is None:
        return None
    refs = rv.fam_refs(fi, kind, li)
    if not refs:
        return None
    return RefItem(refs[0], val2(plane, (lp.X, lp.Y)), "center", P_CENTER, True,
                   XYZ(lp.X, lp.Y, ctx.z))


def grid_items(ctx, plane, perp_to):
    """Grids whose direction is perpendicular to perp_to (2D)."""
    res = []
    for gr in ctx.grids:
        if abs(g.dot(gr.d, perp_to)) > math.sin(math.radians(1.0)):
            continue
        res.append(RefItem(gr.ref, val2(plane, gr.a), "grid", P_GRID))
    return res


# ================================================================ exterior

def _exterior(ctx):
    """Visible faces per (frame, axis, side), computed once per view."""
    if getattr(ctx, "_ext_cache", None) is not None:
        return ctx._ext_cache
    segs = ctx.outline_segments()
    res = {}
    if segs:
        for fr in ctx.frames:
            in_frame = [s for s in segs if fr.classify(g.sub(s[1], s[0])) is not None]
            if not in_frame:
                continue
            for idx in (0, 1):
                for side in (1, -1):
                    perp = g.visible_perpendicular(in_frame, fr, idx, side, segs)
                    par = g.visible_parallel(in_frame, fr, idx, side, segs)
                    res[(fr.index, idx, side)] = (perp, par)
    ctx._ext_cache = res
    return res


def _stack_base(ctx, fr, idx, side, plane):
    """Across coordinate the exterior/grid stack starts from."""
    out2 = g.mul(fr.axis(1 - idx), side)
    s = side_from(plane, out2)
    pts = []
    for a, b, _x in ctx.outline_segments():
        pts.append(a)
        pts.append(b)
    if not pts:
        # no outline: crossings of this grid set with the perpendicular set
        for g1 in ctx.grids:
            for g2 in ctx.grids:
                if g1 is g2:
                    continue
                p = g.segment_intersection(g1.a, g1.b, g2.a, g2.b)
                if p is not None:
                    pts.append(p)
    if not pts:
        for gr in ctx.grids:
            pts.append(g.mid(gr.a, gr.b))
    if not pts:
        return 0.0, s
    vals = [across2(plane, p) for p in pts]
    return (max(vals) if s > 0 else min(vals)), s


def _ext_faces(ctx, perp, plane, mode, s):
    items = []
    for a, b, seg, tip in perp:
        face, elem, li = rv.ref_for_bseg(ctx.doc, ctx.cache, seg, ctx.cut)
        if face is None:
            ctx.note(s, "A facade face had no usable reference and was skipped.")
            continue
        if mode == "Both finish faces":
            mode = "Finish face"
        items.append(wall_ref_for_face(ctx, face, elem, li, mode, plane))
    return items


def _enabled_side(s, idx, side):
    return SIDE_NAMES[(idx, side)] in (s.get("sides") or [])


def _ext_items(ctx, key, s, kind, perp, par, plane):
    """Witnesses of one exterior string on one side."""
    faces = _ext_faces(ctx, perp, plane, s.get("wallref"), key)
    if kind == "overall":
        known = [i for i in faces if i.value is not None]
        if len(known) < 2:
            return []
        known.sort(key=lambda i: i.value)
        return [known[0], known[-1]]
    if kind == "walls":
        return faces
    items = list(faces)     # openings
    names = _names(s)
    for a, b, seg in par:
        elem, li = seg.resolve(ctx.doc)
        if not isinstance(elem, Wall):
            continue
        d2 = g.norm(g.sub(b, a))
        lo, hi = sorted((g.dot(a, d2), g.dot(b, d2)))
        for ins in rv.wall_inserts(elem):
            lp = rv.location_point(ins, rv.transform_of(li))
            if lp is None:
                continue
            sv = g.dot((lp.X, lp.Y), d2)
            if sv < lo - 1 * MM or sv > hi + 1 * MM:
                continue
            items += jamb_items(ctx, elem, li, ins, d2, plane,
                                s.get("openref"), names, ctx.cut)
    return items


def _ext_builder(tier, kind):
    def build(ctx, key, s):
        if ctx.kind != "plan":
            return []
        if not ctx.outline:
            ctx.note(key, "Exterior walls not found: {0}.".format(ctx.outline_note or "unknown reason"))
            return []
        if ctx.separate:
            return _ext_build_separate(ctx, key, s, tier, kind)
        out = []
        for (fi, idx, side), (perp, par) in _exterior(ctx).items():
            if not _enabled_side(s, idx, side):
                continue
            fr = ctx.frames[fi]
            plane = rv.plan_plane(fr.axis(idx), ctx.z)
            base, pside = _stack_base(ctx, fr, idx, side, plane)
            items = _ext_items(ctx, key, s, kind, perp, par, plane)
            if len(items) < 2:
                continue
            r = Refinery(key, plane, items, base, pside, tier=tier,
                         stack=("ext", fi, idx, side),
                         label="{0} ({1})".format(kind, SIDE_NAMES[(idx, side)]))
            out.append(r)
        return out
    return build


build_ext_openings = _ext_builder(0, "openings")
build_ext_walls = _ext_builder(1, "walls")
build_ext_overall = _ext_builder(2, "overall")


# ---------------------------------------------------------- separate buildings

GRID_CAPTURE = 1.5 / 0.3048     # grids this far outside a building still belong to it


def _exterior_separate(ctx):
    """Visible faces per (building, frame, axis, side). Each building is
    tested against its own outline only, so neighbours never block it."""
    if getattr(ctx, "_ext_sep_cache", None) is not None:
        return ctx._ext_sep_cache
    res = {}
    for bld in ctx.buildings():
        for fr in bld.frames:
            in_frame = [x for x in bld.segs if fr.classify(g.sub(x[1], x[0])) is not None]
            if not in_frame:
                continue
            for idx in (0, 1):
                for side in (1, -1):
                    perp = g.visible_perpendicular(in_frame, fr, idx, side, bld.segs)
                    par = g.visible_parallel(in_frame, fr, idx, side, bld.segs)
                    res[(bld.number, fr.index, idx, side)] = (perp, par)
    ctx._ext_sep_cache = res
    return res


def _base_from_points(pts, out2, plane):
    s = side_from(plane, out2)
    if not pts:
        return 0.0, s
    vals = [across2(plane, p) for p in pts]
    return (max(vals) if s > 0 else min(vals)), s


def _building(ctx, number):
    for bld in ctx.buildings():
        if bld.number == number:
            return bld
    return None


def _ext_build_separate(ctx, key, s, tier, kind):
    out = []
    for (bn, fi, idx, side), (perp, par) in _exterior_separate(ctx).items():
        if not _enabled_side(s, idx, side):
            continue
        bld = _building(ctx, bn)
        fr = bld.frames[fi]
        plane = rv.plan_plane(fr.axis(idx), ctx.z)
        base, pside = _base_from_points(bld.pts, g.mul(fr.axis(1 - idx), side), plane)
        items = _ext_items(ctx, key, s, kind, perp, par, plane)
        if len(items) < 2:
            continue
        out.append(Refinery(key, plane, items, base, pside, tier=tier,
                            stack=("ext", bld.name, fi, idx, side),
                            label="{0} {1} ({2})".format(kind, bld.name, SIDE_NAMES[(idx, side)])))
    return out


def _grids_in_building(ctx, bld, fr, idx):
    """Grids measured along axis idx that run through this building."""
    A = fr.axis(idx)
    O = fr.axis(1 - idx)
    av = [g.dot(p, A) for p in bld.pts]
    ov = [g.dot(p, O) for p in bld.pts]
    a0, a1 = min(av) - GRID_CAPTURE, max(av) + GRID_CAPTURE
    o0, o1 = min(ov), max(ov)
    res = []
    for gr in ctx.grids:
        if fr.classify(gr.d) != 1 - idx:
            continue
        if not (a0 <= g.dot(gr.a, A) <= a1):
            continue
        go = sorted((g.dot(gr.a, O), g.dot(gr.b, O)))
        if not g.overlaps(go[0], go[1], o0, o1, GRID_CAPTURE):
            continue
        res.append(gr)
    return res


def _grid_build_separate(ctx, key, s, tier, overall):
    out = []
    for bld in ctx.buildings():
        for fr in bld.frames:
            for idx in (0, 1):
                sel = _grids_in_building(ctx, bld, fr, idx)
                if len(sel) < 2:
                    continue
                if idx == 0:
                    side = 1 if s.get("grid_v", "Top") == "Top" else -1
                else:
                    side = -1 if s.get("grid_h", "Left") == "Left" else 1
                plane = rv.plan_plane(fr.axis(idx), ctx.z)
                items = [RefItem(gr.ref, val2(plane, gr.a), "grid", P_GRID) for gr in sel]
                items = g.dedupe_values(items, 0.5 * MM)
                if len(items) < 2:
                    continue
                if overall:
                    if len(items) < 3:
                        continue
                    items = [items[0], items[-1]]
                base, pside = _base_from_points(bld.pts, g.mul(fr.axis(1 - idx), side), plane)
                out.append(Refinery(key, plane, items, base, pside, tier=tier,
                                    stack=("ext", bld.name, fr.index, idx, side),
                                    label="grids {0} ({1})".format(bld.name, SIDE_NAMES[(idx, side)])))
    return out


# ================================================================ grids

def _grid_builder(tier, overall):
    def build(ctx, key, s):
        if ctx.kind not in ("plan", "ceiling"):
            return []
        out = []
        if not ctx.grids:
            ctx.note(key, "No straight grids visible in the view or its links.")
            return out
        if ctx.separate and ctx.kind == "plan":
            if ctx.buildings():
                return _grid_build_separate(ctx, key, s, tier, overall)
            ctx.note(key, "Separate buildings: no building outline found, grids "
                          "dimensioned for the whole view instead.")
        for fr in ctx.frames:
            for idx in (0, 1):
                # grids running along the OTHER axis are measured along idx
                sel = [gr for gr in ctx.grids if fr.classify(gr.d) == 1 - idx]
                if len(sel) < 2:
                    continue
                if idx == 0:
                    side = 1 if s.get("grid_v", "Top") == "Top" else -1
                else:
                    side = -1 if s.get("grid_h", "Left") == "Left" else 1
                plane = rv.plan_plane(fr.axis(idx), ctx.z)
                items = [RefItem(gr.ref, val2(plane, gr.a), "grid", P_GRID) for gr in sel]
                items = g.dedupe_values(items, 0.5 * MM)
                if len(items) < 2:
                    continue
                if overall:
                    if len(items) < 3:
                        continue
                    items = [items[0], items[-1]]
                base, pside = _stack_base(ctx, fr, idx, side, plane)
                r = Refinery(key, plane, items, base, pside, tier=tier,
                             stack=("ext", fr.index, idx, side),
                             label="grids ({0})".format(SIDE_NAMES[(idx, side)]))
                out.append(r)
        return out
    return build


build_grids_individual = _grid_builder(3, False)
build_grids_overall = _grid_builder(4, True)


# ================================================================ interior

def _room_frame(loops):
    dirs = []
    for lp in loops:
        for sg in lp:
            if sg.is_line:
                dirs.append((g.sub(sg.b, sg.a), g.dist(sg.a, sg.b)))
    return g.dominant_frames(dirs, 1.0, 0.05)[0]


def _room_strings(ctx, key, s, room, tier, overall_only):
    loops = rv.boundary_loops(room)
    if not loops:
        return []
    fr = _room_frame(loops)
    segs = [sg for lp in loops for sg in lp if sg.is_line]
    allseg = [(sg.a, sg.b) for sg in segs]
    out = []
    for idx in (0, 1):
        A = fr.axis(idx)
        O = fr.axis(1 - idx)
        locs = [fr.local(p) for sg in segs for p in (sg.a, sg.b)]
        ov = [l[1 - idx] for l in locs]
        omin, omax = min(ov), max(ov)
        scan = omin + 0.25 * (omax - omin)
        plane = rv.plan_plane(A, ctx.z)
        hits = []
        for sg in segs:
            if fr.classify(g.sub(sg.b, sg.a)) != 1 - idx:
                continue
            o0 = g.dot(sg.a, O)
            o1 = g.dot(sg.b, O)
            crosses = min(o0, o1) - 1e-6 <= scan <= max(o0, o1) + 1e-6
            if not crosses:
                if overall_only:
                    continue
                tip = sg.a if abs(o0 - scan) < abs(o1 - scan) else sg.b
                dirn = O if scan > g.dot(tip, O) else g.mul(O, -1)
                if g.ray_blocked(tip, dirn, allseg, t_min=2 * MM,
                                 t_max=abs(scan - g.dot(tip, O)) - 1 * MM):
                    continue
            face, elem, li = rv.ref_for_bseg(ctx.doc, ctx.cache, sg, ctx.cut)
            if face is None:
                continue
            m = g.mid(sg.a, sg.b)
            hits.append((crosses, RefItem(face.ref, val2(plane, m), "face", P_FACE)))
        if overall_only:
            known = sorted([h[1] for h in hits if h[0]], key=lambda i: i.value)
            if len(known) < 2:
                continue
            items = [known[0], known[-1]]
        else:
            items = [h[1] for h in hits]
        if len(items) < 2:
            continue
        pt = g.add(g.mul(A, 0.0), g.mul(O, scan))
        base = across2(plane, pt)
        side = side_from(plane, O)
        r = Refinery(key, plane, items, base, side, tier=tier,
                     stack=("room", rv.eid_int(room.Id), idx),
                     first_mm=s.get("offset_mm", 0.0),
                     label=room.Name if hasattr(room, "Name") else "room")
        out.append(r)
    return out


def build_int_walls(ctx, key, s):
    if ctx.kind != "plan":
        return []
    out = []
    for room in rv.view_rooms(ctx.doc, ctx.view):
        out += _room_strings(ctx, key, s, room, 0, False)
    return out


def build_rooms(ctx, key, s):
    if ctx.kind != "plan":
        return []
    out = []
    for room in rv.view_rooms(ctx.doc, ctx.view):
        out += _room_strings(ctx, key, s, room, 1, True)
    return out


def build_int_openings(ctx, key, s):
    if ctx.kind != "plan":
        return []
    out = []
    done = set()
    names = _names(s)
    for room in rv.view_rooms(ctx.doc, ctx.view):
        try:
            rz = room.Level.ProjectElevation + 1.0
        except Exception:
            rz = ctx.z + 1.0
        for loop in rv.boundary_loops(room):
            n = len(loop)
            for i, sg in enumerate(loop):
                if not sg.is_line:
                    continue
                elem, li = sg.resolve(ctx.doc)
                if not isinstance(elem, Wall):
                    continue
                d2 = g.norm(g.sub(sg.b, sg.a))
                lo, hi = sorted((g.dot(sg.a, d2), g.dot(sg.b, d2)))
                ins_here = []
                for ins in rv.wall_inserts(elem):
                    lp = rv.location_point(ins, rv.transform_of(li))
                    if lp is None:
                        continue
                    sv = g.dot((lp.X, lp.Y), d2)
                    if lo - 1 * MM <= sv <= hi + 1 * MM:
                        ins_here.append(ins)
                if not ins_here:
                    continue
                ids = frozenset(rv.elem_key(x, li) for x in ins_here)
                if ids in done:
                    continue
                done.add(ids)
                plane = rv.plan_plane(d2, ctx.z)
                items = []
                for nb in (loop[i - 1], loop[(i + 1) % n]):
                    if not nb.is_line:
                        continue
                    nd = g.norm(g.sub(nb.b, nb.a))
                    if abs(g.cross(nd, d2)) < 0.99:
                        continue
                    face, _e, _l = rv.ref_for_bseg(ctx.doc, ctx.cache, nb, ctx.cut)
                    if face is not None:
                        items.append(RefItem(face.ref, val2(plane, g.mid(nb.a, nb.b)), "face", P_FACE))
                for ins in ins_here:
                    items += jamb_items(ctx, elem, li, ins, d2, plane,
                                        s.get("openref"), names, ctx.cut)
                if len(items) < 2:
                    continue
                m = g.mid(sg.a, sg.b)
                inward = g.perp(d2)
                probe = g.add(m, g.mul(inward, 0.5))
                try:
                    inside = room.IsPointInRoom(XYZ(probe[0], probe[1], rz))
                except Exception:
                    inside = True
                if not inside:
                    inward = g.mul(inward, -1)
                r = Refinery(key, plane, items, across2(plane, m),
                             side_from(plane, inward), offset_mm=s.get("offset_mm", 6.0),
                             label="openings")
                out.append(r)
    return out


# ================================================================ elevations

def _level_value(plane, level):
    o = plane.o
    return plane.value(XYZ(o.X, o.Y, level.ProjectElevation))


def build_levels(ctx, key, s):
    if ctx.kind != "elev":
        return []
    lvls = rv.view_levels(ctx.doc, ctx.view)
    plane = rv.view_plane(ctx.view, True)
    items = []
    for l in lvls:
        r = rv.level_ref(l)
        if r is not None:
            items.append(RefItem(r, _level_value(plane, l), "level", P_LEVEL))
    if len(items) < 2:
        if lvls:
            ctx.note(key, "Fewer than two levels are shown in the view.")
        return []
    ext = ctx.extent_uv()
    side = 1 if s.get("level_side", "Right") == "Right" else -1
    base = ext[2] if side > 0 else ext[0]
    return [Refinery(key, plane, items, base, side, tier=0,
                     stack=("levels", side), label="levels")]


def _cuts_view(view, wall):
    ln = wall.Location.Curve if hasattr(wall.Location, "Curve") else None
    if ln is None:
        return None
    vd = view.ViewDirection
    o = view.Origin
    p0 = ln.GetEndPoint(0)
    p1 = ln.GetEndPoint(1)
    d0 = p0.Subtract(o).DotProduct(vd)
    d1 = p1.Subtract(o).DotProduct(vd)
    if d0 * d1 > 0 or abs(d0 - d1) < 1e-9:
        return None
    t = d0 / (d0 - d1)
    return p0.Add(p1.Subtract(p0).Multiply(t))


def build_wall_heights(ctx, key, s):
    if ctx.kind != "elev":
        return []
    out = []
    plane = rv.view_plane(ctx.view, True)
    from Autodesk.Revit.DB import FilteredElementCollector
    for w in FilteredElementCollector(ctx.doc, ctx.view.Id).OfClass(Wall):
        cut = _cuts_view(ctx.view, w)
        if cut is None:
            continue
        hf = ctx.cache.horizontal(w)
        tops = [f for f in hf if f.n.Z > 0]
        bots = [f for f in hf if f.n.Z < 0]
        if not tops or not bots:
            continue
        top = max(tops, key=lambda f: f.o.Z)
        bot = min(bots, key=lambda f: f.o.Z)
        items = [RefItem(bot.ref, plane.value(XYZ(cut.X, cut.Y, bot.o.Z)), "face", P_FACE),
                 RefItem(top.ref, plane.value(XYZ(cut.X, cut.Y, top.o.Z)), "face", P_FACE)]
        r = Refinery(key, plane, items, plane.across(cut) + w.Width / 2.0, 1,
                     offset_mm=s.get("offset_mm", 6.0), label="wall height")
        lvl = ctx.doc.GetElement(w.LevelId)
        r.meta["host_level"] = lvl
        out.append(r)
    return out


def _parallel_to_view(view, wall):
    try:
        return abs(wall.Orientation.DotProduct(view.ViewDirection)) > 0.9
    except Exception:
        return False


def build_elev_openings(ctx, key, s):
    """Height string beside every door and window: its bottom (sill) and
    top (head) references, plus the level it is tied to."""
    if ctx.kind != "elev":
        return []
    view = ctx.view
    vplane = rv.view_plane(view, True)
    out = []
    for fi in rv.category_instances(ctx.doc, view, ["OST_Doors", "OST_Windows"]):
        if not isinstance(fi, FamilyInstance):
            continue
        host = fi.Host
        if not isinstance(host, Wall) or not _parallel_to_view(view, host):
            continue
        pts = rv.bbox_corners(fi)
        lp = rv.location_point(fi)
        if not pts or lp is None:
            continue
        zmin = min(p.Z for p in pts)
        zmax = max(p.Z for p in pts)
        items = []
        bot = rv.fam_refs(fi, "Bottom")
        top = rv.fam_refs(fi, "Top")
        if bot:
            items.append(RefItem(bot[0], vplane.value(XYZ(lp.X, lp.Y, zmin)), "fam", P_EST, False))
        if top:
            items.append(RefItem(top[0], vplane.value(XYZ(lp.X, lp.Y, zmax)), "fam", P_EST, False))
        if not items:
            continue
        acr = max(vplane.across(p) for p in pts)
        r = Refinery(key, vplane, items, acr, 1, offset_mm=s.get("offset_mm", 6.0),
                     label="opening height")
        r.meta["host_level"] = ctx.doc.GetElement(host.LevelId)
        out.append(r)
    return out


# ================================================================ curtain walls

def _grid_line_ref(ctx, gl):
    opt = Options()
    opt.ComputeReferences = True
    opt.IncludeNonVisibleObjects = True
    opt.View = ctx.view
    try:
        for obj in gl.get_Geometry(opt):
            if isinstance(obj, Line) and obj.Reference is not None:
                return obj.Reference
    except Exception:
        pass
    try:
        from Autodesk.Revit.DB import Reference
        return Reference(gl)
    except Exception:
        return None


def build_curtain_grids(ctx, key, s):
    from Autodesk.Revit.DB import FilteredElementCollector
    out = []
    view = ctx.view
    for w in FilteredElementCollector(ctx.doc, view.Id).OfClass(Wall):
        cg = None
        try:
            cg = w.CurtainGrid
        except Exception:
            cg = None
        if cg is None:
            continue
        sets = []
        if ctx.kind in ("plan", "ceiling"):
            ln = rv.wall_line2(w)
            if ln is None:
                continue
            d2 = g.norm(g.sub(ln[1], ln[0]))
            plane = rv.plan_plane(d2, ctx.z)
            o2 = rv.wall_orientation2(w)
            side = side_from(plane, o2)
            vals = [across2(plane, (q.X, q.Y)) for q in rv.bbox_corners(w)]
            if not vals:
                continue
            base = max(vals) if side > 0 else min(vals)
            sets.append((plane, cg.GetVGridLineIds(), base, side, "v"))
        elif ctx.kind == "elev":
            if not _parallel_to_view(view, w):
                continue
            pts = rv.bbox_corners(w)
            hplane = rv.view_plane(view, False)
            vplane = rv.view_plane(view, True)
            sets.append((hplane, cg.GetVGridLineIds(),
                         min(hplane.across(p) for p in pts), -1, "v"))
            sets.append((vplane, cg.GetUGridLineIds(),
                         max(vplane.across(p) for p in pts), 1, "u"))
        for plane, ids, base, side, tag in sets:
            items = []
            for gid in ids:
                gl = ctx.doc.GetElement(gid)
                if not isinstance(gl, CurtainGridLine):
                    continue
                ref = _grid_line_ref(ctx, gl)
                if ref is None:
                    continue
                try:
                    p = gl.FullCurve.GetEndPoint(0)
                except Exception:
                    continue
                items.append(RefItem(ref, plane.value(p), "cwgrid", P_GRID))
            items = g.dedupe_values(items, 0.5 * MM)
            if len(items) < 2:
                continue
            stack = ("cw", rv.eid_int(w.Id), tag)
            out.append(Refinery(key, plane, items, base, side, tier=0, stack=stack,
                                first_mm=s.get("offset_mm", 8.0), label="curtain grids"))
            if len(items) >= 3:
                out.append(Refinery(key, plane, [items[0], items[-1]], base, side,
                                    tier=1, stack=stack, first_mm=s.get("offset_mm", 8.0),
                                    label="curtain overall"))
    return out


# ================================================================ by line

def build_by_line(ctx, p1, p2, s):
    """One string along a picked line through everything it crosses."""
    if ctx.kind not in ("plan", "ceiling"):
        return None
    from Autodesk.Revit.DB import FilteredElementCollector
    d = g.norm(g.sub(p2, p1))
    if g.length(d) < 1e-9:
        return None
    plane = rv.plan_plane(d, ctx.z)
    mode = s.get("byline_wallref", "Both finish faces")
    items = []
    sin5 = math.sin(math.radians(5.0))
    # walls (host and linked)
    pairs = [(w, None) for w in FilteredElementCollector(ctx.doc, ctx.view.Id).OfClass(Wall)]
    for li in rv.visible_links(ctx.doc, ctx.view):
        for w in FilteredElementCollector(li.GetLinkDocument()).OfClass(Wall):
            pairs.append((w, li))
    for w, li in pairs:
        T = rv.transform_of(li)
        ln = rv.wall_line2(w, T)
        if ln is None:
            continue
        wd = g.norm(g.sub(ln[1], ln[0]))
        if abs(g.dot(wd, d)) > sin5:
            continue
        crossed = []
        for f in ctx.cache.vertical(w, li):
            if abs(g.dot(f.n2, d)) < 0.99:
                continue
            if ctx.cut is not None and not (f.zmin - 0.01 <= ctx.cut <= f.zmax + 0.01):
                continue
            hit = g.segment_intersection(p1, p2, f.seg[0], f.seg[1])
            if hit is not None:
                crossed.append((f, hit))
        if not crossed:
            continue
        if mode in ("Both finish faces", "Finish face"):
            for f, hit in crossed:
                items.append(RefItem(f.ref, val2(plane, hit), "face", P_FACE))
        else:
            f, hit = crossed[0]
            items.append(wall_ref_for_face(ctx, f, w, li, mode, plane))
    # grids
    if s.get("byline_grids", True):
        for gr in ctx.grids:
            if abs(g.dot(gr.d, d)) > math.sin(math.radians(1.0)):
                continue
            if g.segment_intersection(p1, p2, gr.a, gr.b) is not None:
                items.append(RefItem(gr.ref, val2(plane, gr.a), "grid", P_GRID))
    # family instances (centre references)
    if s.get("byline_families", True):
        cats = ["OST_Columns", "OST_StructuralColumns", "OST_StructuralFoundation",
                "OST_LightingFixtures", "OST_PlumbingFixtures", "OST_MechanicalEquipment",
                "OST_ElectricalFixtures", "OST_Furniture", "OST_SpecialityEquipment"]
        for fi in rv.category_instances(ctx.doc, ctx.view, cats):
            if not isinstance(fi, FamilyInstance):
                continue
            pts = rv.bbox_corners(fi)
            if not pts:
                continue
            xs = [p.X for p in pts]
            ys = [p.Y for p in pts]
            box = [(min(xs), min(ys)), (max(xs), min(ys)), (max(xs), max(ys)), (min(xs), max(ys))]
            hit = any(g.segment_intersection(p1, p2, box[i], box[(i + 1) % 4]) is not None
                      for i in range(4))
            if not hit:
                continue
            it = center_item(ctx, fi, d, plane, [])
            if it is not None:
                items.append(it)
    if len(items) < 2:
        return None
    return Refinery("by_line", plane, items, across2(plane, p1), 1, offset_mm=0.0,
                    label="by line")


# ================================================================ registry

BUILDERS = {
    "grids_individual": build_grids_individual,
    "grids_overall": build_grids_overall,
    "ext_openings": build_ext_openings,
    "ext_walls": build_ext_walls,
    "ext_overall": build_ext_overall,
    "int_walls": build_int_walls,
    "rooms": build_rooms,
    "int_openings": build_int_openings,
    "levels": build_levels,
    "wall_heights": build_wall_heights,
    "elev_openings": build_elev_openings,
    "curtain_grids": build_curtain_grids,
}
