# -*- coding: utf-8 -*-
# Auto Dimension - Revit layer: views, faces, references, links, the
# temporary-room exterior probe and the wall-layer reference probe.

from __future__ import division

import math

from Autodesk.Revit.DB import (
    Arc, BuiltInCategory, BuiltInParameter, Color, CurveArray, DatumExtentType,
    DimensionStyleType, DimensionType, Element, ElementId,
    FamilyInstanceReferenceType, FilteredElementCollector,
    GeometryInstance, Grid, IndependentTag, Level, Line, ModelCurve,
    Options, OverrideGraphicSettings, Plane, PlanarFace, PlanViewPlane,
    Reference, ReferenceArray, RevitLinkInstance, SketchPlane, Solid,
    SpatialElementBoundaryLocation, SpatialElementBoundaryOptions, SubTransaction,
    TextNote, Transaction, TransactionGroup, TransactionStatus, UV,
    ViewDetailLevel, ViewType, Wall, XYZ,
)

import gd_geom as g

MM = 1.0 / 304.8


# ------------------------------------------------------------ basics

def eid_int(eid):
    try:
        return eid.Value
    except AttributeError:
        return eid.IntegerValue


def ename(e):
    try:
        return e.Name
    except Exception:
        try:
            return Element.Name.GetValue(e)
        except Exception:
            return ""


def type_name(t):
    for bip in (BuiltInParameter.SYMBOL_NAME_PARAM,
                BuiltInParameter.ALL_MODEL_TYPE_NAME):
        try:
            p = t.get_Parameter(bip)
            if p and p.AsString():
                return p.AsString()
        except Exception:
            pass
    return ename(t)


def paper_ft(view, mm):
    """Millimetres on the printed sheet -> model feet in this view."""
    try:
        scale = view.Scale or 100
    except Exception:
        scale = 100
    return mm * MM * scale


def to2(p):
    return (p.X, p.Y)


def xyz(p2, z):
    return XYZ(p2[0], p2[1], z)


def view_kind(view):
    vt = view.ViewType
    if vt in (ViewType.FloorPlan, ViewType.EngineeringPlan, ViewType.AreaPlan):
        return "plan"
    if vt == ViewType.CeilingPlan:
        return "ceiling"
    if vt in (ViewType.Section, ViewType.Elevation, ViewType.Detail):
        return "elev"
    return None


def plan_z(view):
    lvl = view.GenLevel
    if lvl is not None:
        return lvl.ProjectElevation
    return 0.0


def cut_z(doc, view):
    """Absolute height of the plan's cut plane."""
    try:
        vr = view.GetViewRange()
        lvl = doc.GetElement(vr.GetLevelId(PlanViewPlane.CutPlane))
        return lvl.ProjectElevation + vr.GetOffset(PlanViewPlane.CutPlane)
    except Exception:
        return plan_z(view) + 4.0


# ------------------------------------------------------------ planes

class DimPlane(object):
    """A dimension direction d and the across direction p, both in the
    view plane, through origin o. value() = position along the string,
    across() = position of the dimension line."""

    def __init__(self, o, d, p):
        self.o = o
        self.d = d.Normalize()
        self.p = p.Normalize()

    def value(self, pt):
        return pt.Subtract(self.o).DotProduct(self.d)

    def across(self, pt):
        return pt.Subtract(self.o).DotProduct(self.p)

    def point(self, a, c):
        return self.o.Add(self.d.Multiply(a)).Add(self.p.Multiply(c))

    def key(self):
        return (round(self.d.X, 4), round(self.d.Y, 4), round(self.d.Z, 4))


def plan_plane(dir2, z):
    """String measuring along dir2 in a plan. p = dir2 rotated +90."""
    d = XYZ(dir2[0], dir2[1], 0.0)
    p = XYZ(-dir2[1], dir2[0], 0.0)
    return DimPlane(XYZ(0.0, 0.0, z), d, p)


def view_plane(view, vertical):
    """Elevation/section string: horizontal (along RightDirection) or
    vertical (along UpDirection), lying in the view plane."""
    r = view.RightDirection
    u = view.UpDirection
    if vertical:
        return DimPlane(view.Origin, u, r)
    return DimPlane(view.Origin, r, u)


# ------------------------------------------------------------ links

def visible_links(doc, view):
    res = []
    try:
        col = FilteredElementCollector(doc, view.Id).OfClass(RevitLinkInstance)
    except Exception:
        return res
    for li in col:
        try:
            ld = li.GetLinkDocument()
        except Exception:
            ld = None
        if ld is not None:
            res.append(li)
    return res


def link_ref(ref, li):
    if ref is None:
        return None
    if li is None:
        return ref
    try:
        return ref.CreateLinkReference(li)
    except Exception:
        return None


def elem_key(elem, li):
    return (eid_int(li.Id) if li is not None else 0, eid_int(elem.Id))


def transform_of(li):
    if li is None:
        return None
    try:
        return li.GetTotalTransform()
    except Exception:
        return li.GetTransform()


def tp(T, p):
    return T.OfPoint(p) if T is not None else p


def tv(T, v):
    return T.OfVector(v) if T is not None else v


# ------------------------------------------------------------ faces

class PFace(object):
    """A planar face in WORLD coordinates with a reference that is valid
    in the host document (link references already converted)."""

    def __init__(self, ref, n, o, pts, key):
        self.ref = ref
        self.n = n
        self.o = o
        self.key = key
        zs = [p.Z for p in pts] or [o.Z]
        self.zmin = min(zs)
        self.zmax = max(zs)
        self.vertical = abs(n.Z) < 0.02
        self.horizontal = abs(n.Z) > 0.98
        self.n2 = None
        self.c = None
        self.seg = None
        if self.vertical:
            n2 = g.norm((n.X, n.Y))
            t2 = g.perp(n2)
            c = g.dot((o.X, o.Y), n2)
            al = [g.dot((p.X, p.Y), t2) for p in pts] or [g.dot((o.X, o.Y), t2)]
            self.n2 = n2
            self.c = c
            self.seg = (g.add(g.mul(n2, c), g.mul(t2, min(al))),
                        g.add(g.mul(n2, c), g.mul(t2, max(al))))

    def mid2(self):
        return g.mid(self.seg[0], self.seg[1])


def _face_points(face, T):
    pts = []
    try:
        for loop in face.EdgeLoops:
            for edge in loop:
                for p in edge.Tessellate():
                    pts.append(tp(T, p))
    except Exception:
        pass
    return pts


class FaceCache(object):
    def __init__(self):
        self._c = {}
        self.opt = Options()
        self.opt.ComputeReferences = True
        self.opt.DetailLevel = ViewDetailLevel.Fine

    def faces(self, elem, li=None):
        key = elem_key(elem, li)
        if key in self._c:
            return self._c[key]
        res = []
        T = transform_of(li)
        try:
            geo = elem.get_Geometry(self.opt)
        except Exception:
            geo = None
        if geo is not None:
            for obj in geo:
                self._collect(obj, T, li, key, res)
        self._c[key] = res
        return res

    def _collect(self, obj, T, li, key, res):
        if isinstance(obj, Solid):
            try:
                if obj.Faces.Size == 0:
                    return
            except Exception:
                return
            for f in obj.Faces:
                if not isinstance(f, PlanarFace) or f.Reference is None:
                    continue
                ref = link_ref(f.Reference, li)
                if ref is None:
                    continue
                n = tv(T, f.FaceNormal)
                o = tp(T, f.Origin)
                res.append(PFace(ref, n, o, _face_points(f, T), key))
        elif isinstance(obj, GeometryInstance):
            T2 = obj.Transform if T is None else T.Multiply(obj.Transform)
            try:
                sym = obj.GetSymbolGeometry()
            except Exception:
                sym = None
            if sym is None:
                return
            for o2 in sym:
                self._collect(o2, T2, li, key, res)

    def vertical(self, elem, li=None):
        return [f for f in self.faces(elem, li) if f.vertical]

    def horizontal(self, elem, li=None):
        return [f for f in self.faces(elem, li) if f.horizontal]


def find_vface(faces, pt2, n2, z=None, tol=3 * MM, same_sign=None):
    """Vertical face whose plane holds pt2 (within tol), normal parallel
    to n2, and whose extent covers pt2 (and z, when given)."""
    best = None
    best_d = None
    for f in faces:
        if not f.vertical:
            continue
        dp = g.dot(f.n2, n2)
        if abs(dp) < 0.995:
            continue
        if same_sign is True and dp < 0:
            continue
        d = abs(g.dot(pt2, f.n2) - f.c)
        if d > tol:
            continue
        if g.point_segment_distance(pt2, f.seg[0], f.seg[1]) > tol + d + 1e-6:
            continue
        if z is not None and not (f.zmin - tol <= z <= f.zmax + tol):
            continue
        if best is None or d < best_d:
            best = f
            best_d = d
    return best


# ------------------------------------------------------------ grids/levels

class GridInfo(object):
    def __init__(self, ref, a, b, name, key):
        self.ref = ref
        self.a = a
        self.b = b
        self.d = g.norm(g.sub(b, a))
        self.name = name
        self.key = key

    def point3(self, z):
        return XYZ(self.a[0], self.a[1], z)


def view_grids(doc, view, links="auto"):
    res = []
    try:
        host = list(FilteredElementCollector(doc, view.Id).OfClass(Grid))
    except Exception:
        host = []
    for gr in host:
        c = None
        try:
            cs = gr.GetCurvesInView(DatumExtentType.ViewSpecific, view)
            if cs and cs.Count > 0:
                c = cs[0]
        except Exception:
            c = None
        if c is None:
            c = gr.Curve
        if not isinstance(c, Line):
            continue
        try:
            ref = Reference(gr)
        except Exception:
            continue
        res.append(GridInfo(ref, to2(c.GetEndPoint(0)), to2(c.GetEndPoint(1)),
                            gr.Name, (0, eid_int(gr.Id))))
    if links == "always" or (links == "auto" and not res):
        for li in visible_links(doc, view):
            ld = li.GetLinkDocument()
            T = transform_of(li)
            for gr in FilteredElementCollector(ld).OfClass(Grid):
                c = gr.Curve
                if not isinstance(c, Line):
                    continue
                ref = link_ref(Reference(gr), li)
                if ref is None:
                    continue
                res.append(GridInfo(ref, to2(tp(T, c.GetEndPoint(0))),
                                    to2(tp(T, c.GetEndPoint(1))),
                                    gr.Name, (eid_int(li.Id), eid_int(gr.Id))))
    return res


def level_ref(level):
    try:
        r = level.GetPlaneReference()
        if r is not None:
            return r
    except Exception:
        pass
    try:
        return Reference(level)
    except Exception:
        return None


def view_levels(doc, view):
    try:
        return [l for l in FilteredElementCollector(doc, view.Id).OfClass(Level)]
    except Exception:
        return []


# ------------------------------------------------------------ families

FIRT = {
    "Left": FamilyInstanceReferenceType.Left,
    "CenterLeftRight": FamilyInstanceReferenceType.CenterLeftRight,
    "Right": FamilyInstanceReferenceType.Right,
    "Front": FamilyInstanceReferenceType.Front,
    "CenterFrontBack": FamilyInstanceReferenceType.CenterFrontBack,
    "Back": FamilyInstanceReferenceType.Back,
    "Bottom": FamilyInstanceReferenceType.Bottom,
    "CenterElevation": FamilyInstanceReferenceType.CenterElevation,
    "Top": FamilyInstanceReferenceType.Top,
}


def fam_refs(fi, kind, li=None):
    try:
        refs = list(fi.GetReferences(FIRT[kind]))
    except Exception:
        refs = []
    return [r for r in (link_ref(x, li) for x in refs) if r is not None]


def fam_ref_by_names(fi, names, li=None):
    res = []
    for n in names:
        try:
            r = fi.GetReferenceByName(n)
        except Exception:
            r = None
        if r is not None:
            r = link_ref(r, li)
            if r is not None:
                res.append(r)
    return res


def bbox_corners(elem, T=None, view=None):
    try:
        bb = elem.get_BoundingBox(view)
    except Exception:
        bb = None
    if bb is None:
        return []
    mn, mx = bb.Min, bb.Max
    pts = []
    for x in (mn.X, mx.X):
        for y in (mn.Y, mx.Y):
            for z in (mn.Z, mx.Z):
                pts.append(tp(T, bb.Transform.OfPoint(XYZ(x, y, z))
                              if bb.Transform is not None else XYZ(x, y, z)))
    return pts


def span_along(pts, d):
    if not pts:
        return None
    vals = [p.DotProduct(d) for p in pts]
    return (min(vals), max(vals))


def location_point(fi, T=None):
    try:
        lp = fi.Location.Point
        return tp(T, lp)
    except Exception:
        pass
    pts = bbox_corners(fi, T)
    if not pts:
        return None
    n = len(pts)
    return XYZ(sum(p.X for p in pts) / n, sum(p.Y for p in pts) / n,
               sum(p.Z for p in pts) / n)


# ------------------------------------------------------------ walls

def wall_line2(wall, T=None):
    try:
        c = wall.Location.Curve
    except Exception:
        return None
    if not isinstance(c, Line):
        return None
    return (to2(tp(T, c.GetEndPoint(0))), to2(tp(T, c.GetEndPoint(1))))


def wall_orientation2(wall, T=None):
    try:
        o = tv(T, wall.Orientation)
        return g.norm((o.X, o.Y))
    except Exception:
        return None


def wall_inserts(wall):
    try:
        ids = wall.FindInserts(True, False, True, False)
    except Exception:
        return []
    doc = wall.Document
    res = []
    for i in ids:
        e = doc.GetElement(i)
        if e is not None:
            res.append(e)
    return res


def wall_layer_offsets(wall):
    """Offsets measured from the EXTERIOR finish face inward (ft)."""
    w = wall.Width
    res = {"Finish face ext": 0.0, "Finish face int": w,
           "Wall centerline": w / 2.0}
    try:
        cs = wall.WallType.GetCompoundStructure()
    except Exception:
        cs = None
    if cs is not None:
        try:
            layers = list(cs.GetLayers())
            fc = cs.GetFirstCoreLayerIndex()
            lc = cs.GetLastCoreLayerIndex()
            acc = 0.0
            ce = ci = None
            for i, lay in enumerate(layers):
                if i == fc:
                    ce = acc
                acc += lay.Width
                if i == lc:
                    ci = acc
            if ce is not None and ci is not None:
                res["Core face ext"] = ce
                res["Core face int"] = ci
                res["Core centerline"] = (ce + ci) / 2.0
        except Exception:
            pass
    return res


class LayerRefProber(object):
    """Glyph-style wall line references: parse '<UniqueId>:-9999:<i>'
    stable references, measure each against the exterior finish face with
    a temporary dimension (rolled back) and keep the index whose measured
    value matches the wanted layer offset. Cached per wall type."""

    FORMATS = ["{0}:-9999:{1}", "{0}:-9999:{1}:SURFACE"]

    def __init__(self, doc, view, z):
        self.doc = doc
        self.view = view
        self.z = z
        self._tables = {}

    def _probe(self, wall, ext_face):
        table = {}
        doc = self.doc
        n2 = ext_face.n2
        m = ext_face.mid2()
        w = wall.Width
        a = (m[0] + n2[0] * 0.5, m[1] + n2[1] * 0.5)
        b = (m[0] - n2[0] * (w + 0.5), m[1] - n2[1] * (w + 0.5))
        try:
            line = Line.CreateBound(xyz(a, self.z), xyz(b, self.z))
        except Exception:
            return table
        st = SubTransaction(doc)
        st.Start()
        try:
            for i in range(0, 16):
                for fmt in self.FORMATS:
                    try:
                        r = Reference.ParseFromStableRepresentation(
                            doc, fmt.format(wall.UniqueId, i))
                    except Exception:
                        r = None
                    if r is None:
                        continue
                    ra = ReferenceArray()
                    ra.Append(ext_face.ref)
                    ra.Append(r)
                    try:
                        dim = doc.Create.NewDimension(self.view, line, ra)
                    except Exception:
                        continue
                    try:
                        doc.Regenerate()
                        v = dim.Value
                    except Exception:
                        v = None
                    if v is not None:
                        table[(fmt, i)] = v
                        break
        finally:
            st.RollBack()
        return table

    def reference(self, wall, ext_face, offset):
        tkey = (eid_int(wall.GetTypeId()), round(wall.Width, 6))
        table = self._tables.get(tkey)
        if table is None:
            table = self._probe(wall, ext_face)
            self._tables[tkey] = table
        for (fmt, i), v in table.items():
            if abs(v - offset) < 1.0 * MM:
                try:
                    return Reference.ParseFromStableRepresentation(
                        self.doc, fmt.format(wall.UniqueId, i))
                except Exception:
                    return None
        return None


# ------------------------------------------------------------ rooms

class BSeg(object):
    """A room boundary segment, stripped of Revit objects so it survives
    a rolled-back transaction."""

    def __init__(self, a, b, is_line, eid, link_eid):
        self.a = a
        self.b = b
        self.is_line = is_line
        self.eid = eid              # host element id OR link instance id
        self.link_eid = link_eid    # element id inside the link, or None

    def resolve(self, doc):
        """(element, link_instance or None)."""
        e = doc.GetElement(_id(self.eid))
        if e is None:
            return None, None
        if isinstance(e, RevitLinkInstance) and self.link_eid is not None:
            ld = e.GetLinkDocument()
            if ld is None:
                return None, None
            return ld.GetElement(_id(self.link_eid)), e
        return e, None


def _id(v):
    try:
        import System
        return ElementId(System.Int64(v))
    except Exception:
        return ElementId(int(v))


def boundary_loops(room, location=SpatialElementBoundaryLocation.Finish):
    opts = SpatialElementBoundaryOptions()
    opts.SpatialElementBoundaryLocation = location
    loops = []
    try:
        segs = room.GetBoundarySegments(opts)
    except Exception:
        segs = None
    if not segs:
        return loops
    for loop in segs:
        cur = []
        for s in loop:
            c = s.GetCurve()
            try:
                leid = s.LinkElementId
                leid = None if eid_int(leid) < 0 else eid_int(leid)
            except Exception:
                leid = None
            cur.append(BSeg(to2(c.GetEndPoint(0)), to2(c.GetEndPoint(1)),
                            isinstance(c, Line), eid_int(s.ElementId), leid))
        loops.append(cur)
    return loops


def walls_extent(doc, view):
    """XY box of host walls in the view plus walls in visible links."""
    xs = []
    ys = []
    for w in FilteredElementCollector(doc, view.Id).OfClass(Wall):
        for p in bbox_corners(w):
            xs.append(p.X)
            ys.append(p.Y)
    for li in visible_links(doc, view):
        T = transform_of(li)
        for w in FilteredElementCollector(li.GetLinkDocument()).OfClass(Wall):
            for p in bbox_corners(w, T):
                xs.append(p.X)
                ys.append(p.Y)
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def detect_exterior(doc, view, margin=10.0):
    """Glyph's exterior-wall finder: room separation lines around an
    enlarged box, a temporary room in the gap, read its inner boundary
    (= the building outline at the walls' finish faces), roll back.

    Like Glyph (and like doing it by hand) every step is COMMITTED inside
    a transaction group: Revit only rebuilds room boundaries after a
    commit. The whole group is rolled back at the end, so nothing stays.
    Returns (loops, note). loops: [[BSeg]] - one per building."""
    level = view.GenLevel
    if level is None:
        return None, "the view has no level"
    ext = walls_extent(doc, view)
    if ext is None:
        return None, "no walls found in the view or its links"
    x0, y0, x1, y1 = ext[0] - margin, ext[1] - margin, ext[2] + margin, ext[3] + margin
    size = "{0:.0f} m x {1:.0f} m".format((x1 - x0) * 0.3048, (y1 - y0) * 0.3048)
    try:
        phase = doc.GetElement(view.get_Parameter(BuiltInParameter.VIEW_PHASE).AsElementId())
    except Exception:
        phase = None
    probe_pt = (x0 + 1.0, y0 + 1.0)
    state = {"sep_ids": set(), "z": level.ProjectElevation, "room": None}

    def make_lines():
        try:
            sp = SketchPlane.Create(doc, level.Id)
        except Exception:
            sp = SketchPlane.Create(doc, Plane.CreateByNormalAndOrigin(
                XYZ.BasisZ, XYZ(0, 0, level.ProjectElevation)))
        z = sp.GetPlane().Origin.Z
        ca = CurveArray()
        corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        for i in range(4):
            ca.Append(Line.CreateBound(xyz(corners[i], z), xyz(corners[(i + 1) % 4], z)))
        mca = doc.Create.NewRoomBoundaryLines(sp, ca, view)
        state["sep_ids"] = set(eid_int(c.Id) for c in mca)
        state["z"] = z

    def test_pt():
        return XYZ(probe_pt[0], probe_pt[1], state["z"] + 1.0)

    def place(fn, remove_previous):
        def run():
            if remove_previous and state["room"] is not None:
                try:
                    doc.Delete(state["room"].Id)
                except Exception:
                    pass
                state["room"] = None
            state["room"] = fn(doc, level, phase, probe_pt, test_pt())
        return run

    loops = None
    note = None
    tg = TransactionGroup(doc, "Auto Dimension - find exterior walls")
    tg.Start()
    try:
        if not _commit(doc, "Auto Dimension - temporary lines", make_lines):
            note = "Revit did not accept the temporary separation lines"
        else:
            all_loops = []
            placed = False
            for fn, remove in ((_room_at_point, False), (_room_by_circuit, True)):
                if not _commit(doc, "Auto Dimension - temporary room", place(fn, remove)):
                    continue
                room = state["room"]
                if room is None or not room.IsValidObject:
                    continue
                placed = True
                all_loops = boundary_loops(room)
                if all_loops:
                    break
            if not placed:
                note = "the temporary room could not be placed"
            elif not all_loops:
                note = _why_no_boundary(doc, level, test_pt()) + \
                    " (temporary rectangle {0})".format(size)
            else:
                loops = [lp for lp in all_loops
                         if not any(sg.eid in state["sep_ids"] for sg in lp)]
                if not loops:
                    note = ("the temporary room only touched its own rectangle, so no wall "
                            "around the building bounds rooms at this level")
    except Exception as ex:
        note = "exterior probe failed: {0}".format(ex)
        loops = None
    finally:
        if tg.HasStarted() and not tg.HasEnded():
            tg.RollBack()
    return loops, note


def _commit(doc, name, fn):
    t = Transaction(doc, name)
    t.Start()
    try:
        fn()
        return t.Commit() == TransactionStatus.Committed
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        return False


def _room_at_point(doc, level, phase, pt, test):
    try:
        room = doc.Create.NewRoom(level, UV(pt[0], pt[1]))
    except Exception:
        return None
    if phase is not None:
        try:
            ph = room.get_Parameter(BuiltInParameter.ROOM_PHASE)
            if ph is not None and eid_int(ph.AsElementId()) != eid_int(phase.Id):
                doc.Delete(room.Id)
                return None
        except Exception:
            pass
    return room


def _room_by_circuit(doc, level, phase, pt, test):
    """Place the room through the level's plan circuits (always in the
    view's phase) and keep the one that holds the probe point."""
    if phase is None:
        return None
    try:
        doc.Regenerate()
        topo = doc.get_PlanTopology(level, phase)
        for circuit in topo.Circuits:
            if circuit.IsRoomLocated:
                continue
            unplaced = doc.Create.NewRoom(phase)
            r = doc.Create.NewRoom(unplaced, circuit)
            doc.Regenerate()
            if r.IsPointInRoom(test):
                return r
            doc.Delete(r.Id)
    except Exception:
        return None
    return None


def _why_no_boundary(doc, level, test):
    """The temporary room exists but has no boundary: tell the user why."""
    try:
        for r in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_Rooms):
            try:
                if r.LevelId != level.Id or r.Area <= 0:
                    continue
                if r.IsPointInRoom(test):
                    return ("an existing room ({0} {1}) already fills the area around the "
                            "building on this level, so the temporary room is redundant. "
                            "Move or delete that room and run again").format(
                                r.Number, ename(r))
            except Exception:
                continue
    except Exception:
        pass
    return ("the temporary room is not enclosed: the temporary separation lines "
            "around the building did not close it in")


def view_rooms(doc, view):
    res = []
    try:
        col = FilteredElementCollector(doc, view.Id).OfCategory(BuiltInCategory.OST_Rooms)
    except Exception:
        return res
    for r in col:
        try:
            if r.Area > 0 and r.Location is not None:
                res.append(r)
        except Exception:
            pass
    return res


# ------------------------------------------------------------ segment refs

def ref_for_bseg(doc, cache, seg, z, prefer_inward=None):
    """Reference of the face a boundary segment runs along. Returns
    (PFace-like object or None, element, link)."""
    elem, li = seg.resolve(doc)
    if elem is None:
        return None, None, None
    a, b = seg.a, seg.b
    d = g.norm(g.sub(b, a))
    n2 = g.perp(d)
    m = g.mid(a, b)
    if isinstance(elem, ModelCurve):
        try:
            r = link_ref(elem.GeometryCurve.Reference, li)
        except Exception:
            r = None
        if r is None:
            return None, elem, li
        return _LineFace(r, m, n2, elem_key(elem, li)), elem, li
    faces = cache.vertical(elem, li)
    f = find_vface(faces, m, n2, z)
    if f is None:
        f = find_vface(faces, m, n2, None, tol=6 * MM)
    return f, elem, li


class _LineFace(object):
    """A room separation line behaving like a vertical face."""

    def __init__(self, ref, m, n2, key):
        self.ref = ref
        self.n2 = n2
        self.c = g.dot(m, n2)
        self.o = XYZ(m[0], m[1], 0)
        self.key = key
        self.vertical = True
        self.horizontal = False


# ------------------------------------------------------------ annotation

def linear_dim_types(doc):
    res = []
    for t in FilteredElementCollector(doc).OfClass(DimensionType):
        try:
            if t.StyleType != DimensionStyleType.Linear:
                continue
        except Exception:
            continue
        n = type_name(t)
        if n:
            res.append((n, t))
    res.sort(key=lambda x: x[0].lower())
    seen = set()
    out = []
    for n, t in res:
        if n in seen:
            continue
        seen.add(n)
        out.append((n, t))
    return out


def text_size_ft(dim_type):
    h = 2.5 * MM
    wf = 1.0
    try:
        p = dim_type.get_Parameter(BuiltInParameter.TEXT_SIZE)
        if p:
            h = p.AsDouble()
        p = dim_type.get_Parameter(BuiltInParameter.TEXT_WIDTH_SCALE)
        if p:
            wf = p.AsDouble() or 1.0
    except Exception:
        pass
    return h, wf


def annotation_boxes(doc, view, exclude_ids=None):
    """Axis-aligned boxes of annotations already in the view (model XYZ
    min/max pairs)."""
    exclude_ids = exclude_ids or set()
    res = []
    classes = [IndependentTag, TextNote]
    try:
        from Autodesk.Revit.DB import SpatialElementTag, Dimension, SpotDimension
        classes += [SpatialElementTag, Dimension, SpotDimension]
    except Exception:
        pass
    for cls in classes:
        try:
            col = FilteredElementCollector(doc, view.Id).OfClass(cls)
        except Exception:
            continue
        for e in col:
            if eid_int(e.Id) in exclude_ids:
                continue
            try:
                bb = e.get_BoundingBox(view)
            except Exception:
                bb = None
            if bb is not None:
                res.append((bb.Min, bb.Max))
    return res


def red_circle(doc, view, pt, radius, z=None):
    kind = view_kind(view)
    try:
        if kind in ("plan", "ceiling"):
            c = XYZ(pt.X, pt.Y, plan_z(view) if z is None else z)
            arc = Arc.Create(c, radius, 0.0, 2 * math.pi, XYZ.BasisX, XYZ.BasisY)
        else:
            vd = view.ViewDirection
            o = view.Origin
            c = pt.Subtract(vd.Multiply(pt.Subtract(o).DotProduct(vd)))
            arc = Arc.Create(c, radius, 0.0, 2 * math.pi,
                             view.RightDirection, view.UpDirection)
        dc = doc.Create.NewDetailCurve(view, arc)
        ogs = OverrideGraphicSettings()
        ogs.SetProjectionLineColor(Color(218, 30, 40))
        ogs.SetProjectionLineWeight(5)
        view.SetElementOverrides(dc.Id, ogs)
        return dc
    except Exception:
        return None


def category_instances(doc, view, bic_names):
    res = []
    for name in bic_names:
        try:
            bic = getattr(BuiltInCategory, name)
        except AttributeError:
            continue
        try:
            col = FilteredElementCollector(doc, view.Id).OfCategory(bic).WhereElementIsNotElementType()
        except Exception:
            continue
        for e in col:
            res.append(e)
    return res
