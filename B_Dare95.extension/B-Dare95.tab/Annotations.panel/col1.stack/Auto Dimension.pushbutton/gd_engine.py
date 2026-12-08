# -*- coding: utf-8 -*-
# Auto Dimension - the pipeline every builder feeds:
#   builders -> ties -> layout (Composer layers) -> reuse -> create
#   -> remove zero segments -> text collision -> red circles -> check

from __future__ import division

from Autodesk.Revit.DB import (
    Dimension, ElementTransformUtils, ElementTypeGroup, FilteredElementCollector,
    Line, Plane, ReferenceArray, SketchPlane, SubTransaction, Transaction,
    TransactionGroup, TransactionStatus, XYZ,
)
from Autodesk.Revit.UI import TaskDialog, TaskDialogCommandLinkId, TaskDialogResult

import gd_geom as g
import gd_revit as rv
import gd_settings as gs
from gd_core import RefItem, ViewContext, P_TIE, P_LEVEL
from gd_builders import BUILDERS, build_by_line, grid_items

MM = 1.0 / 304.8
EXT_KEYS = ("ext_openings", "ext_walls", "ext_overall")
GRID_KEYS = ("grids_individual", "grids_overall")


# ================================================================ run

class Run(object):
    def __init__(self, doc, uidoc, state):
        self.doc = doc
        self.uidoc = uidoc
        self.state = state
        self.cache = rv.FaceCache()
        self.types = dict(rv.linear_dim_types(doc))
        try:
            self.default_type = doc.GetElement(
                doc.GetDefaultElementTypeId(ElementTypeGroup.LinearDimensionType))
        except Exception:
            self.default_type = None
        self.history = gs.load_history()
        self.doc_key = doc.PathName or doc.Title

    def dim_type(self, name):
        if name and name in self.types:
            return self.types[name]
        return self.default_type

    # ------------------------------------------------------ history
    def delete_previous(self, views):
        hist = self.history.get(self.doc_key) or {}
        ids = []
        for v in views:
            for uid in hist.get(v.UniqueId, []):
                e = self.doc.GetElement(uid)
                if e is not None:
                    ids.append(e.Id)
        if not ids:
            return 0
        t = Transaction(self.doc, "Auto Dimension - remove last run")
        t.Start()
        try:
            n = 0
            for i in ids:
                try:
                    self.doc.Delete(i)
                    n += 1
                except Exception:
                    pass
            t.Commit()
            return n
        except Exception:
            t.RollBack()
            return 0

    def remember(self, ctxs):
        hist = self.history.setdefault(self.doc_key, {})
        for ctx in ctxs:
            uids = []
            for dim, _r, _l, _t in ctx.created:
                try:
                    if dim.IsValidObject:
                        uids.append(dim.UniqueId)
                except Exception:
                    pass
            for dc in getattr(ctx, "circles", []):
                try:
                    if dc.IsValidObject:
                        uids.append(dc.UniqueId)
                except Exception:
                    pass
            hist[ctx.view.UniqueId] = uids
        gs.save_history(self.history)


# ================================================================ ties

def apply_tie(ctx, r):
    tie = (r.settings or {}).get("tie", "None")
    if tie in (None, "None"):
        return
    plane = r.plane
    vals = r.values()
    if ctx.kind in ("plan", "ceiling"):
        d2 = (plane.d.X, plane.d.Y)
        if tie in ("Closest grid", "All grids"):
            gitems = grid_items(ctx, plane, d2)
            if gitems and vals:
                lo, hi = min(vals), max(vals)
                if tie == "All grids":
                    inside = [i for i in gitems if lo - MM <= i.value <= hi + MM]
                    pick = inside or [_closest(gitems, lo, hi)]
                else:
                    pick = [_closest(gitems, lo, hi)]
                for it in pick:
                    it.kind = "tie"
                    it.prio = P_TIE
                    r.add(it)
    elif ctx.kind == "elev" and abs(plane.d.Z) > 0.9:
        lvls = []
        if tie == "Hosted level":
            hl = r.meta.get("host_level")
            if hl is not None:
                lvls = [hl]
        elif tie == "All levels":
            allv = rv.view_levels(ctx.doc, ctx.view)
            if vals:
                lo, hi = min(vals), max(vals)
                below = [l for l in allv if _lv(plane, l) <= lo + MM]
                lvls = [l for l in allv if lo - MM <= _lv(plane, l) <= hi + MM]
                if below:
                    lvls.append(max(below, key=lambda l: _lv(plane, l)))
        for l in lvls:
            ref = rv.level_ref(l)
            if ref is not None:
                r.add(RefItem(ref, _lv(plane, l), "level", P_LEVEL))


def _lv(plane, level):
    o = plane.o
    return plane.value(XYZ(o.X, o.Y, level.ProjectElevation))


def _closest(items, lo, hi):
    return min(items, key=lambda i: min(abs(i.value - lo), abs(i.value - hi)))


# ================================================================ layout

def _signature(r):
    return tuple(sorted(set(round(v, 4) for v in r.values())))


def compose(ctx, refineries):
    glob = ctx.state["global"]
    first = float(glob.get("first_offset_mm", 10.0))
    gap = float(glob.get("layer_gap_mm", 7.0))
    mm = ctx.mm
    stacks = {}
    order = []
    singles = []
    for r in refineries:
        if r.stack is None:
            singles.append(r)
            continue
        if r.stack not in stacks:
            stacks[r.stack] = []
            order.append(r.stack)
        stacks[r.stack].append(r)
    out = []
    for key in order:
        rs = sorted(stacks[key], key=lambda x: x.tier)
        side = rs[0].side
        base = max(x.base for x in rs) if side > 0 else min(x.base for x in rs)
        fm = first
        for x in rs:
            if x.first_mm is not None:
                fm = float(x.first_mm)
                break
        rs = _drop_identical(ctx, rs)
        layer = 0
        for t in sorted(set(x.tier for x in rs)):
            grp = [x for x in rs if x.tier == t]
            pad = 2.0 * mm
            spans = [(x.span()[0] - pad, x.span()[1] + pad) for x in grp]
            sub = g.assign_layers(spans)
            for x, k in zip(grp, sub):
                x.position = base + side * (fm + (layer + k) * gap) * mm
            layer += max(sub) + 1
        out += rs
    for r in singles:
        r.position = r.base + r.side * float(r.offset_mm or 0.0) * mm
    return out + singles


def _drop_identical(ctx, rs):
    """Identical strings in one stack: keep the inner one."""
    seen = set()
    kept = []
    for x in rs:
        sig = _signature(x)
        if sig in seen:
            ctx.count(x.option, "skipped")
            continue
        seen.add(sig)
        kept.append(x)
    return kept


# ================================================================ creation

def ref_key(ref):
    try:
        le = rv.eid_int(ref.LinkedElementId)
    except Exception:
        le = -1
    if le is not None and le >= 0:
        return (rv.eid_int(ref.ElementId), le)
    return (0, rv.eid_int(ref.ElementId))


def _stable(doc, ref):
    try:
        return ref.ConvertToStableRepresentation(doc)
    except Exception:
        return None


def finalize(doc, r):
    out = []
    seen = set()
    for it in r.items:
        if it.ref is None:
            continue
        k = _stable(doc, it.ref)
        if k is not None:
            if k in seen:
                continue
            seen.add(k)
        out.append(it)
    exact = [i for i in out if i.exact and i.value is not None]
    rest = [i for i in out if not (i.exact and i.value is not None)]
    exact = g.dedupe_values(exact, 0.5 * MM, priority=lambda i: i.prio)
    # an estimate sitting on an exact witness adds nothing
    rest = [i for i in rest
            if i.value is None or not any(abs(i.value - e.value) < 1.0 * MM for e in exact)]
    allv = exact + rest
    allv.sort(key=lambda i: (i.value is None, i.value if i.value is not None else 0.0))
    return allv


def make_line(ctx, r, items):
    vals = [i.value for i in items if i.value is not None]
    if vals:
        lo, hi = min(vals), max(vals)
    else:
        lo, hi = 0.0, 1.0
    ext = 3.0 * ctx.mm
    if hi - lo < 0.01:
        hi = lo + 0.01
    return Line.CreateBound(r.plane.point(lo - ext, r.position),
                            r.plane.point(hi + ext, r.position))


def _new_dim(doc, view, line, refs, dtype):
    ra = ReferenceArray()
    for x in refs:
        ra.Append(x)
    if dtype is not None:
        return doc.Create.NewDimension(view, line, ra, dtype)
    return doc.Create.NewDimension(view, line, ra)


def make_dim(doc, view, line, items, dtype):
    """Create; if Revit refuses, find the references it accepts."""
    try:
        d = _new_dim(doc, view, line, [i.ref for i in items], dtype)
        if d is not None:
            return d, []
    except Exception:
        pass
    good = []
    dropped = []
    for it in items:
        if not good:
            good = [it]
            continue
        st = SubTransaction(doc)
        st.Start()
        ok = False
        try:
            _new_dim(doc, view, line, [i.ref for i in good + [it]], dtype)
            ok = True
        except Exception:
            ok = False
        finally:
            st.RollBack()
        if ok:
            good.append(it)
        elif len(good) == 1:
            dropped.append(good[0])
            good = [it]
        else:
            dropped.append(it)
    if len(good) >= 2:
        try:
            return _new_dim(doc, view, line, [i.ref for i in good], dtype), dropped
        except Exception:
            pass
    return None, items


def remove_zero_segments(doc, view, dim, line, dtype):
    """Glyph's RemoveZeroSegments: rebuild without the reference that
    closes a 0 segment, delete the original."""
    try:
        n = dim.NumberOfSegments
    except Exception:
        return dim
    if n == 0:
        try:
            v = dim.Value
        except Exception:
            v = None
        if v is not None and v < 1e-4:
            doc.Delete(dim.Id)
            return None
        return dim
    try:
        zero = [i for i, s in enumerate(dim.Segments)
                if s.Value is not None and s.Value < 1e-4]
    except Exception:
        return dim
    if not zero:
        return dim
    refs = [x for x in dim.References]
    drop = set(i + 1 for i in zero)
    keep = [x for i, x in enumerate(refs) if i not in drop]
    if len(keep) < 2:
        doc.Delete(dim.Id)
        return None
    try:
        new = _new_dim(doc, view, line, keep, dtype)
    except Exception:
        return dim
    doc.Delete(dim.Id)
    return new


class _Existing(object):
    def __init__(self, dim, doc):
        self.dim = dim
        self.used = False
        try:
            self.dir = dim.Curve.Direction
        except Exception:
            self.dir = None
        self.refs = [x for x in dim.References]
        self.keys = set(ref_key(x) for x in self.refs)
        self.reps = set(_stable(doc, x) for x in self.refs)


def existing_dims(ctx):
    res = []
    try:
        col = FilteredElementCollector(ctx.doc, ctx.view.Id).OfClass(Dimension)
    except Exception:
        return res
    for d in col:
        try:
            if not isinstance(d.Curve, Line):
                continue
            e = _Existing(d, ctx.doc)
            if e.dir is not None and len(e.refs) >= 2:
                res.append(e)
        except Exception:
            pass
    return res


def find_reuse(existing, r, items):
    keys = set(ref_key(i.ref) for i in items)
    best = None
    best_score = 0.0
    for e in existing:
        if e.used or abs(e.dir.DotProduct(r.plane.d)) < 0.9999:
            continue
        shared = len(keys & e.keys)
        if shared < 2:
            continue
        score = shared / float(min(len(keys), len(e.keys)))
        if score >= 0.5 and score > best_score:
            best = e
            best_score = score
    return best


# ================================================================ collision

def _text_boxes(dim, plane, h, wf):
    res = []
    try:
        n = dim.NumberOfSegments
    except Exception:
        n = 0
    segs = list(dim.Segments) if n > 0 else [dim]
    for s in segs:
        try:
            tp = s.TextPosition
            txt = s.ValueString or ""
        except Exception:
            continue
        if tp is None:
            continue
        a = plane.value(tp)
        c = plane.across(tp)
        w = max(2, len(txt)) * h * wf * 0.72 + 0.5 * h
        res.append([s, (a - w / 2.0, c - h / 2.0, a + w / 2.0, c + h / 2.0)])
    res.sort(key=lambda x: x[1][0])
    return res


def _local_box(plane, mn, mx):
    vals = []
    for x in (mn.X, mx.X):
        for y in (mn.Y, mx.Y):
            for z in (mn.Z, mx.Z):
                p = XYZ(x, y, z)
                vals.append((plane.value(p), plane.across(p)))
    return (min(v[0] for v in vals), min(v[1] for v in vals),
            max(v[0] for v in vals), max(v[1] for v in vals))


def _world_box(plane, b):
    pts = [plane.point(b[0], b[1]), plane.point(b[2], b[3]),
           plane.point(b[0], b[3]), plane.point(b[2], b[1])]
    return (XYZ(min(p.X for p in pts), min(p.Y for p in pts), min(p.Z for p in pts)),
            XYZ(max(p.X for p in pts), max(p.Y for p in pts), max(p.Z for p in pts)))


def fix_collisions(ctx):
    doc = ctx.doc
    view = ctx.view
    ours = set(rv.eid_int(d.Id) for d, _r, _l, _t in ctx.created if d.IsValidObject)
    occupied = rv.annotation_boxes(doc, view, ours)
    scale = view.Scale or 100
    moved_txt = 0
    moved_dim = 0
    for dim, r, _line, dtype in ctx.created:
        if not dim.IsValidObject:
            continue
        h, wf = rv.text_size_ft(dtype if dtype is not None else doc.GetElement(dim.GetTypeId()))
        h *= scale
        plane = r.plane
        boxes = _text_boxes(dim, plane, h, wf)
        if (r.settings or {}).get("collision", True) and boxes:
            # 1) neighbouring texts in this string: lift alternate ones
            rows = [None, None]
            shift = r.side * 1.4 * h
            for entry in boxes:
                s, b = entry
                if rows[0] is None or not g.boxes_overlap(b, rows[0], 0.1 * h):
                    rows[0] = b
                    continue
                nb = (b[0], b[1] + shift, b[2], b[3] + shift)
                if rows[1] is not None and g.boxes_overlap(nb, rows[1], 0.1 * h):
                    continue
                try:
                    if s is not dim and s.IsTextPositionAdjustable():
                        s.TextPosition = s.TextPosition.Add(plane.p.Multiply(shift))
                        entry[1] = nb
                        rows[1] = nb
                        moved_txt += 1
                except Exception:
                    pass
            # 2) the whole string against other annotations (single strings only)
            if r.stack is None and occupied:
                locs = [_local_box(plane, mn, mx) for mn, mx in occupied]
                step = 1.5 * h
                best = (_hits(boxes, locs), 0)
                k = 0
                while best[0] > 0 and k < 4:
                    k += 1
                    off = k * step
                    if _hits(_shift(boxes, r.side * off), locs) < best[0]:
                        best = (_hits(_shift(boxes, r.side * off), locs), k)
                if best[1] > 0:
                    try:
                        ElementTransformUtils.MoveElement(
                            doc, dim.Id, plane.p.Multiply(r.side * best[1] * step))
                        boxes = [[s, b] for s, b in _shift(boxes, r.side * best[1] * step)]
                        moved_dim += 1
                    except Exception:
                        pass
        for _s, b in boxes:
            occupied.append(_world_box(plane, b))
    if moved_txt or moved_dim:
        ctx.note(None, "Text collision: {0} segment texts lifted, {1} strings moved."
                 .format(moved_txt, moved_dim))


def _shift(boxes, dc):
    return [[s, (b[0], b[1] + dc, b[2], b[3] + dc)] for s, b in boxes]


def _hits(boxes, locs):
    n = 0
    for _s, b in boxes:
        for o in locs:
            if g.boxes_overlap(b, o):
                n += 1
                break
    return n


# ================================================================ per view

def build_view(ctx):
    opts = ctx.state["options"]
    for o in gs.OPTIONS:
        s = opts.get(o.key) or {}
        if not s.get("enabled") or ctx.kind not in o.views:
            continue
        fn = BUILDERS.get(o.key)
        if fn is None:
            continue
        try:
            rs = fn(ctx, o.key, s) or []
        except Exception as ex:
            ctx.note(o.key, "Builder failed: {0}".format(ex))
            continue
        for r in rs:
            r.settings = s
            try:
                apply_tie(ctx, r)
            except Exception as ex:
                ctx.note(o.key, "Tie failed: {0}".format(ex))
        ctx.refineries += rs
    ctx.refineries = compose(ctx, ctx.refineries)


def create_view(ctx):
    doc = ctx.doc
    view = ctx.view
    run = ctx.run
    any_reuse = any((r.settings or {}).get("reuse") for r in ctx.refineries)
    existing = existing_dims(ctx) if any_reuse else []
    for r in ctx.refineries:
        s = r.settings or {}
        items = finalize(doc, r)
        if len(items) < 2:
            ctx.count(r.option, "skipped")
            continue
        dtype = run.dim_type(s.get("dimtype"))
        status = "new"
        reuse = find_reuse(existing, r, items) if s.get("reuse") else None
        if reuse is not None:
            reps = reuse.reps
            merged = [RefItem(x, None, "existing", 5, False) for x in reuse.refs]
            merged += [i for i in items if _stable(doc, i.ref) not in reps]
            if len(merged) > len(reuse.refs):
                try:
                    r.position = r.plane.across(reuse.dim.Curve.Origin)
                    dtype = doc.GetElement(reuse.dim.GetTypeId())
                except Exception:
                    pass
                items = merged
                status = "modified"
            else:
                reuse.used = True
                ctx.count(r.option, "skipped")
                continue
        try:
            line = make_line(ctx, r, items)
        except Exception as ex:
            ctx.note(r.option, "Bad dimension line: {0}".format(ex))
            ctx.count(r.option, "skipped")
            continue
        dim, dropped = make_dim(doc, view, line, items, dtype)
        if dim is None:
            ctx.count(r.option, "skipped")
            ctx.note(r.option, "Revit refused a string ({0}).".format(r.label))
            continue
        if dropped:
            ctx.note(r.option, "{0} references were refused by Revit and left out.".format(len(dropped)))
        if status == "modified":
            reuse.used = True
            try:
                doc.Delete(reuse.dim.Id)
            except Exception:
                pass
        ctx.created.append((dim, r, line, dtype))
        ctx.count(r.option, status)
    if not ctx.created:
        return
    doc.Regenerate()
    cleaned = []
    for dim, r, line, dtype in ctx.created:
        if (r.settings or {}).get("zero", True):
            try:
                dim = remove_zero_segments(doc, view, dim, line, dtype)
            except Exception:
                pass
        if dim is not None:
            cleaned.append((dim, r, line, dtype))
    ctx.created = cleaned
    doc.Regenerate()
    try:
        fix_collisions(ctx)
    except Exception as ex:
        ctx.note(None, "Text collision check failed: {0}".format(ex))
    ctx.circles = []
    if ctx.state["global"].get("mark_doubtful", True):
        radius = 3.0 * ctx.mm
        for dim, r, _l, _t in ctx.created:
            for it in r.items:
                if it.doubtful and it.where is not None:
                    dc = rv.red_circle(doc, view, it.where, radius)
                    if dc is not None:
                        ctx.circles.append(dc)
        if ctx.circles:
            ctx.note(None, "{0} red circles: revise them to make sure the right wall "
                           "reference was used.".format(len(ctx.circles)))


def check_after_commit(ctx):
    gone = 0
    hidden = 0
    alive = []
    for dim, r, line, dtype in ctx.created:
        try:
            ok = dim.IsValidObject and ctx.doc.GetElement(dim.Id) is not None
        except Exception:
            ok = False
        if not ok:
            gone += 1
            c = ctx.counts.get(r.option)
            if c and c["new"] > 0:
                c["new"] -= 1
            continue
        try:
            if dim.get_BoundingBox(ctx.view) is None:
                hidden += 1
        except Exception:
            pass
        alive.append((dim, r, line, dtype))
    ctx.created = alive
    if gone:
        ctx.note(None, "Revit removed {0} dimensions while saving (see its warnings).".format(gone))
    if hidden:
        ctx.note(None, "{0} dimensions do not draw in the view (hidden category or "
                       "outside the crop).".format(hidden))


# ================================================================ report

def report_text(ctxs, removed):
    lines = []
    total_new = total_mod = 0
    for ctx in ctxs:
        lines.append(u"■ {0}".format(ctx.view.Name))
        if ctx.kind is None:
            lines.append("    View type not supported.")
            continue
        for o in gs.OPTIONS:
            c = ctx.counts.get(o.key)
            if not c:
                continue
            total_new += c["new"]
            total_mod += c["modified"]
            line = "    {0}: {1} new, {2} modified, {3} skipped".format(
                o.full_label, c["new"], c["modified"], c["skipped"])
            lines.append(line)
        c = ctx.counts.get("by_line")
        if c:
            total_new += c["new"]
        seen = set()
        for key, text in ctx.notes:
            label = gs.OPTION_BY_KEY[key].full_label + ": " if key in gs.OPTION_BY_KEY else ""
            t = "    - " + label + text
            if t in seen:
                continue
            seen.add(t)
            lines.append(t)
    head = "{0} dimension strings created, {1} modified".format(total_new, total_mod)
    if removed:
        head += ", {0} from the last run removed".format(removed)
    return head + ".", "\n".join(lines)


# ================================================================ entry points

def run_views(doc, uidoc, views, state):
    run = Run(doc, uidoc, state)
    glob = state["global"]
    tg = TransactionGroup(doc, "Auto Dimension")
    tg.Start()
    ctxs = []
    try:
        removed = run.delete_previous(views) if glob.get("replace_last") else 0
        for v in views:
            ctx = ViewContext(run, v)
            ctxs.append(ctx)
            needs = any(ctx.option_enabled(k) for k in EXT_KEYS) or (
                ctx.separate and any(ctx.option_enabled(k) for k in GRID_KEYS))
            if ctx.kind == "plan" and needs:
                ctx.outline, ctx.outline_note = rv.detect_exterior(doc, v)
        t = Transaction(doc, "Auto Dimension")
        t.Start()
        try:
            for ctx in ctxs:
                if ctx.kind is None:
                    continue
                build_view(ctx)
                create_view(ctx)
            status = t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            raise
        if status != TransactionStatus.Committed:
            tg.RollBack()
            TaskDialog.Show("Auto Dimension", "Revit cancelled the change. Nothing was added.")
            return
        for ctx in ctxs:
            check_after_commit(ctx)
        head, body = report_text(ctxs, removed)
        keep = True
        if glob.get("review", True):
            try:
                uidoc.RefreshActiveView()
            except Exception:
                pass
            td = TaskDialog("Auto Dimension")
            td.MainInstruction = head
            td.MainContent = "Look over the dimensions, then keep them or undo everything."
            td.ExpandedContent = body
            td.AddCommandLink(TaskDialogCommandLinkId.CommandLink1, "Keep the dimensions")
            td.AddCommandLink(TaskDialogCommandLinkId.CommandLink2, "Undo everything")
            keep = td.Show() != TaskDialogResult.CommandLink2
        if keep:
            tg.Assimilate()
            run.remember(ctxs)
            if not glob.get("review", True):
                td = TaskDialog("Auto Dimension")
                td.MainInstruction = head
                td.ExpandedContent = body
                td.Show()
        else:
            tg.RollBack()
    except Exception as ex:
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
        import traceback
        td = TaskDialog("Auto Dimension")
        td.MainInstruction = "Auto Dimension stopped: nothing was changed."
        td.MainContent = str(ex)
        td.ExpandedContent = traceback.format_exc()
        td.Show()


def run_by_line(doc, uidoc, state):
    from Autodesk.Revit.Exceptions import OperationCanceledException
    view = doc.ActiveView
    run = Run(doc, uidoc, state)
    ctx = ViewContext(run, view)
    if ctx.kind not in ("plan", "ceiling"):
        TaskDialog.Show("Auto Dimension", "By Line works in floor and ceiling plans.")
        return
    glob = state["global"]
    s = {"byline_wallref": glob.get("byline_wallref", "Both finish faces"),
         "byline_grids": glob.get("byline_grids", True),
         "byline_families": glob.get("byline_families", True),
         "dimtype": glob.get("byline_dimtype", ""),
         "collision": True, "zero": True, "tie": "None", "reuse": False}
    if view.SketchPlane is None:
        t = Transaction(doc, "Auto Dimension - work plane")
        t.Start()
        try:
            view.SketchPlane = SketchPlane.Create(
                doc, Plane.CreateByNormalAndOrigin(XYZ.BasisZ, XYZ(0, 0, ctx.z)))
            t.Commit()
        except Exception:
            t.RollBack()
    made = 0
    empty = 0
    while True:
        try:
            a = uidoc.Selection.PickPoint("Auto Dimension: first point of the line (Esc to finish)")
            b = uidoc.Selection.PickPoint("Auto Dimension: second point of the line")
        except OperationCanceledException:
            break
        except Exception:
            break
        r = build_by_line(ctx, (a.X, a.Y), (b.X, b.Y), s)
        if r is None:
            empty += 1
            continue
        r.settings = s
        r.position = r.base
        items = finalize(doc, r)
        if len(items) < 2:
            empty += 1
            continue
        t = Transaction(doc, "Auto Dimension - by line")
        t.Start()
        try:
            line = make_line(ctx, r, items)
            dtype = run.dim_type(s["dimtype"])
            dim, _dropped = make_dim(doc, view, line, items, dtype)
            if dim is not None:
                doc.Regenerate()
                dim = remove_zero_segments(doc, view, dim, line, dtype)
            if t.Commit() == TransactionStatus.Committed and dim is not None:
                made += 1
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            empty += 1
    if made or empty:
        msg = "{0} dimension strings placed.".format(made)
        if empty:
            msg += " {0} lines crossed fewer than two things that can be dimensioned.".format(empty)
        TaskDialog.Show("Auto Dimension", msg)
