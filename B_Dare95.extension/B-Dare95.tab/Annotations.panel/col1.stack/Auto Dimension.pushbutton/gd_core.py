# -*- coding: utf-8 -*-
# Auto Dimension - shared objects (Glyph terms):
#   RefItem      one witness on a string: Reference + its position
#   Refinery     a dimension string before it exists
#   ViewContext  everything builders need to know about one view

from __future__ import division

from Autodesk.Revit.DB import (BuiltInCategory, FilteredElementCollector,
                               Wall, XYZ)

import gd_geom as g
import gd_revit as rv

MM = 1.0 / 304.8

# dedupe priority: lower wins when two witnesses fall on the same spot
P_FACE = 0
P_JAMB = 1
P_GRID = 2
P_LEVEL = 2
P_TIE = 3
P_CENTER = 4
P_EST = 9


class RefItem(object):
    def __init__(self, ref, value, kind, prio=P_FACE, exact=True,
                 where=None, doubtful=False):
        self.ref = ref
        self.value = value          # along the string (ft), None = unknown
        self.kind = kind
        self.prio = prio
        self.exact = exact          # False: value is an estimate
        self.where = where          # XYZ for the red circle
        self.doubtful = doubtful


class Refinery(object):
    def __init__(self, option, plane, items, base, side, tier=0, stack=None,
                 label="", first_mm=None, offset_mm=None):
        self.option = option
        self.plane = plane
        self.items = list(items)
        self.base = base            # across coordinate the string sits off
        self.side = side            # +1 / -1 along plane.p
        self.tier = tier
        self.stack = stack
        self.label = label
        self.first_mm = first_mm    # stack: paper gap from base to 1st layer
        self.offset_mm = offset_mm  # single string: paper offset from base
        self.position = None
        self.meta = {}
        self.settings = None

    def values(self):
        return [i.value for i in self.items if i.value is not None]

    def span(self):
        v = self.values()
        if not v:
            return (0.0, 0.0)
        return (min(v), max(v))

    def add(self, item):
        self.items.append(item)


def val2(plane, p2):
    return plane.value(XYZ(p2[0], p2[1], plane.o.Z))


def across2(plane, p2):
    return plane.across(XYZ(p2[0], p2[1], plane.o.Z))


def side_from(plane, out2):
    """+1 / -1: which way along plane.p the 2D outward direction points."""
    return 1 if g.dot(out2, (plane.p.X, plane.p.Y)) >= 0 else -1


class Building(object):
    """One building of the separate-buildings mode: its outline segments
    (a, b, BSeg), its own direction frames and its outline points."""

    def __init__(self, number, segs):
        self.number = number
        self.segs = segs
        self.pts = [p for s in segs for p in (s[0], s[1])]
        dirs = [(g.sub(s[1], s[0]), g.dist(s[0], s[1])) for s in segs]
        self.frames = g.dominant_frames(dirs, 1.0, 0.03)
        self.name = "B{0}".format(number)


class ViewContext(object):
    def __init__(self, run, view):
        self.run = run
        self.doc = run.doc
        self.view = view
        self.state = run.state
        self.kind = rv.view_kind(view)
        self.cache = run.cache
        self.mm = rv.paper_ft(view, 1.0)      # ft per paper mm
        self.notes = []
        self.refineries = []
        self.created = []           # (dim, refinery, status)
        self.counts = {}
        self.z = rv.plan_z(view) if self.kind in ("plan", "ceiling") else view.Origin.Z
        self.cut = rv.cut_z(self.doc, view) if self.kind in ("plan", "ceiling") else None
        self._grids = None
        self._frames = None
        self.outline = None
        self.outline_note = None
        self._prober = None
        self._extent = None
        self._buildings = None
        glob = self.state["global"]
        self.separate = glob.get("buildings_mode") == "Separate buildings"

    # ---------------------------------------------------------- notes
    def note(self, option, text):
        self.notes.append((option, text))

    def count(self, option, what, n=1):
        c = self.counts.setdefault(option, {"new": 0, "modified": 0, "skipped": 0})
        c[what] += n

    # ---------------------------------------------------------- lazies
    @property
    def grids(self):
        if self._grids is None:
            self._grids = rv.view_grids(self.doc, self.view, "auto")
        return self._grids

    @property
    def prober(self):
        if self._prober is None:
            self._prober = rv.LayerRefProber(self.doc, self.view, self.z)
        return self._prober

    def outline_segments(self):
        if not self.outline:
            return []
        return [(s.a, s.b, s) for lp in self.outline for s in lp if s.is_line]

    @property
    def frames(self):
        if self._frames is None:
            dirs = []
            for a, b, _s in self.outline_segments():
                dirs.append((g.sub(b, a), g.dist(a, b)))
            for gr in self.grids:
                dirs.append((gr.d, g.dist(gr.a, gr.b) * 0.5))
            if not dirs:
                try:
                    for w in FilteredElementCollector(self.doc, self.view.Id).OfClass(Wall):
                        ln = rv.wall_line2(w)
                        if ln:
                            dirs.append((g.sub(ln[1], ln[0]), g.dist(ln[0], ln[1])))
                except Exception:
                    pass
            self._frames = g.dominant_frames(dirs, 1.0, 0.03)
        return self._frames

    def buildings(self):
        """Separate-buildings mode: the temporary room's building outlines
        grouped into buildings (outlines closer than the merge distance are
        one building, tiny ones ignored). Numbered B1, B2... left to right."""
        if self._buildings is not None:
            return self._buildings
        self._buildings = []
        if not self.outline:
            return self._buildings
        glob = self.state["global"]
        merge = float(glob.get("building_merge_m", 2.0)) / 0.3048
        min_area = float(glob.get("building_min_area_m2", 20.0)) / (0.3048 * 0.3048)
        loops = [[(s.a, s.b, s) for s in lp if s.is_line] for lp in self.outline]
        plain = [[(x[0], x[1]) for x in lp] for lp in loops]
        big, small = g.cluster_loops(plain, merge, min_area)
        for n, idxs in enumerate(big):
            segs = [x for i in idxs for x in loops[i]]
            self._buildings.append(Building(n + 1, segs))
        text = "Separate buildings: {0} found".format(len(big))
        if small:
            text += ", {0} small outline{1} ignored".format(len(small), "" if len(small) == 1 else "s")
        self.note(None, text + ".")
        return self._buildings

    def extent_uv(self):
        """Elevation/section: model extent as (rmin, umin, rmax, umax) in
        the view's Right/Up coordinates, clipped by the crop box."""
        if self._extent is not None:
            return self._extent
        v = self.view
        R, U, O = v.RightDirection, v.UpDirection, v.Origin
        rs = []
        us = []
        cats = [BuiltInCategory.OST_Walls, BuiltInCategory.OST_Floors,
                BuiltInCategory.OST_Roofs, BuiltInCategory.OST_StructuralColumns,
                BuiltInCategory.OST_Columns, BuiltInCategory.OST_StructuralFraming,
                BuiltInCategory.OST_Stairs]
        for bic in cats:
            try:
                col = FilteredElementCollector(self.doc, v.Id).OfCategory(bic).WhereElementIsNotElementType()
            except Exception:
                continue
            for e in col:
                for p in rv.bbox_corners(e):
                    d = p.Subtract(O)
                    rs.append(d.DotProduct(R))
                    us.append(d.DotProduct(U))
        crop = None
        try:
            if v.CropBoxActive:
                cb = v.CropBox
                T = cb.Transform
                cr = []
                cu = []
                for x in (cb.Min.X, cb.Max.X):
                    for y in (cb.Min.Y, cb.Max.Y):
                        p = T.OfPoint(XYZ(x, y, cb.Min.Z)).Subtract(O)
                        cr.append(p.DotProduct(R))
                        cu.append(p.DotProduct(U))
                crop = (min(cr), min(cu), max(cr), max(cu))
        except Exception:
            crop = None
        if rs:
            ext = [min(rs), min(us), max(rs), max(us)]
            if crop:
                ext = [max(ext[0], crop[0]), max(ext[1], crop[1]),
                       min(ext[2], crop[2]), min(ext[3], crop[3])]
                if ext[0] >= ext[2] or ext[1] >= ext[3]:
                    ext = list(crop)
        elif crop:
            ext = list(crop)
        else:
            ext = [-10.0, -10.0, 10.0, 10.0]
        self._extent = tuple(ext)
        return self._extent

    def option_enabled(self, key):
        s = self.state["options"].get(key)
        return bool(s and s.get("enabled"))
