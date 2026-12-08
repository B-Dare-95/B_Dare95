# -*- coding: utf-8 -*-
__author__ = "Mohamed Bedair"
__doc__ = """__________________________________________________
Description:

Places one chain dimension up the full height of a stair in a section, with a segment per run from the base to each landing and the top.
Each segment shows its height above the line and text like '11 EQ. RISERS @ 170 MM' below it. Works with stairs in your model or in a link.
__________________________________________________
How-to:

-> Open a section or elevation view
-> Click on the button
-> Choose the dimension type, offset, the text written under each segment, and whether
   the stairs are in this model or a link, then click Start
-> Pick a stair
-> Keep picking more stairs with the same settings, Esc to finish
-> A summary shows the segments placed, which faces were used, and any mismatches
   (if Revit refuses a set of faces, the tool tries the next kind and says why)
__________________________________________________
Author: Mohamed Bedair"""

import clr

clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")
clr.AddReference("System.Xml")

from Autodesk.Revit.DB import (
    BoundingBoxIntersectsFilter,
    BuiltInCategory,
    BuiltInParameter,
    DimensionType,
    Element,
    ElementId,
    FilteredElementCollector,
    GeometryInstance,
    Level,
    Line,
    Options,
    Outline,
    PlanarFace,
    Reference,
    ReferenceArray,
    RevitLinkInstance,
    Solid,
    Transaction,
    TransactionGroup,
    TransactionStatus,
    Transform,
    UV,
    ViewDetailLevel,
    ViewSection,
    ViewType,
    XYZ,
)
from Autodesk.Revit.DB.Architecture import Stairs, StairsRun
from Autodesk.Revit.UI import (
    TaskDialog,
    TaskDialogCommandLinkId,
    TaskDialogCommonButtons,
    TaskDialogResult,
)
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from Autodesk.Revit.Exceptions import OperationCanceledException

from System import EventHandler
from System.Windows import RoutedEventHandler
from System.Windows.Controls import SelectionChangedEventHandler, TextChangedEventHandler
from System.Windows.Input import MouseButtonEventHandler
from System.Windows.Threading import Dispatcher, DispatcherFrame
import bd_core as bd


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
active_view = doc.ActiveView

FT_TO_MM = bd.MM_PER_FT
TOL = 1.0e-9


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

eid_val = bd.eid_int


to_mm = bd.ft_to_mm


def fmt_mm(value_mm):
    """275.0 -> '275', 274.6 -> '274.6'."""
    if abs(value_mm - round(value_mm)) < 0.05:
        return "{0:.0f}".format(round(value_mm))
    return "{0:.1f}".format(value_mm)


def alert(title, message):
    td = TaskDialog(title)
    td.MainInstruction = title
    td.MainContent = message
    td.Show()


def type_name(element):
    """Read an element type's name three ways - .Name is unreliable in IronPython."""
    name = None
    try:
        name = Element.Name.GetValue(element)
    except Exception:
        name = None
    if not name:
        try:
            name = element.Name
        except Exception:
            name = None
    if not name:
        try:
            param = element.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            if param is not None:
                name = param.AsString()
        except Exception:
            name = None
    if not name:
        name = "<unnamed id {0}>".format(eid_val(element.Id))
    return name


LINEAR_STYLE_NAMES = ("linear", "linearfixed")


def collect_dimension_types():
    """Returns (linear_types, all_types, problems).

    Each list holds (name, DimensionType) pairs sorted by name. Style is compared
    by string so a mismatched enum identity cannot wipe out the whole list, and
    a type whose StyleType cannot be read is kept rather than dropped.
    """
    linear = []
    every = []
    problems = []

    collector = FilteredElementCollector(doc).OfClass(DimensionType)

    for dim_type in collector:
        name = type_name(dim_type)

        style_text = None
        try:
            style_text = str(dim_type.StyleType)
        except Exception as ex:
            problems.append("{0}: StyleType unreadable -> {1}".format(name, ex))

        every.append((name, dim_type))

        if style_text is None:
            linear.append((name, dim_type))
        elif style_text.strip().lower() in LINEAR_STYLE_NAMES:
            linear.append((name, dim_type))

    linear.sort(key=lambda pair: pair[0].lower())
    every.sort(key=lambda pair: pair[0].lower())
    return linear, every, problems


def bbox_corners(bbox):
    """The eight corners of a BoundingBoxXYZ, in the box's own coordinates."""
    lo = bbox.Min
    hi = bbox.Max
    points = []
    for x in (lo.X, hi.X):
        for y in (lo.Y, hi.Y):
            for z in (lo.Z, hi.Z):
                points.append(XYZ(x, y, z))
    # a bounding box can carry its own transform
    try:
        if bbox.Transform is not None and not bbox.Transform.IsIdentity:
            points = [bbox.Transform.OfPoint(p) for p in points]
    except Exception:
        pass
    return points


# ---------------------------------------------------------------------------
# Selection filters
#
# ObjectType.Element can only ever return the RevitLinkInstance itself, never a
# element inside it, so linked stairs need ObjectType.LinkedElement - and that
# mode cannot pick host elements. Hence two filters and two pick modes.
# ---------------------------------------------------------------------------

def is_stair_element(element):
    if element is None:
        return False
    if isinstance(element, Stairs) or isinstance(element, StairsRun):
        return True
    cat = element.Category
    if cat is None:
        return False
    cat_id = eid_val(cat.Id)
    return cat_id in (int(BuiltInCategory.OST_Stairs),
                      int(BuiltInCategory.OST_StairsRuns))


class HostStairFilter(ISelectionFilter):
    """Stairs in the active document."""

    def AllowElement(self, element):
        return is_stair_element(element)

    def AllowReference(self, reference, point):
        return True


class LinkedStairFilter(ISelectionFilter):
    """Stairs inside Revit links.

    In LinkedElement mode Revit hands AllowElement the RevitLinkInstance in some
    versions and the linked element in others, so accept both and do the real
    category test in AllowReference, where the linked id is always available.
    """

    def __init__(self, host_doc):
        self.host_doc = host_doc

    def AllowElement(self, element):
        if isinstance(element, RevitLinkInstance):
            return True
        return is_stair_element(element)

    def AllowReference(self, reference, point):
        try:
            link = self.host_doc.GetElement(reference.ElementId)
            if not isinstance(link, RevitLinkInstance):
                return False
            link_doc = link.GetLinkDocument()
            if link_doc is None:
                return False
            linked_id = reference.LinkedElementId
            if linked_id is None or linked_id == ElementId.InvalidElementId:
                return False
            return is_stair_element(link_doc.GetElement(linked_id))
        except Exception:
            # never let a filter exception kill the pick loop
            return False


# ---------------------------------------------------------------------------
# Run data
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Value resolution
#
# The Stairs API scatters these values around and moves them between releases:
# ActualTreadDepth is on Stairs, not StairsRun, and the built-in parameter names
# differ across 2024-2027. Each value is chased through a chain of sources and
# the source that answered is recorded so it can be reported.
# ---------------------------------------------------------------------------

def read_property(element, names):
    for name in names:
        try:
            value = getattr(element, name)
        except Exception:
            continue
        if value is not None:
            return value, "property {0}".format(name)
    return None, None


def read_builtin_param(element, names, as_int=False):
    for name in names:
        bip = getattr(BuiltInParameter, name, None)
        if bip is None:
            continue
        try:
            param = element.get_Parameter(bip)
        except Exception:
            continue
        if param is None or not param.HasValue:
            continue
        try:
            value = param.AsInteger() if as_int else param.AsDouble()
        except Exception:
            continue
        if value:
            return value, "parameter {0}".format(name)
    return None, None


def read_named_param(element, names, as_int=False):
    for name in names:
        try:
            param = element.LookupParameter(name)
        except Exception:
            continue
        if param is None or not param.HasValue:
            continue
        try:
            value = param.AsInteger() if as_int else param.AsDouble()
        except Exception:
            continue
        if value:
            return value, "parameter '{0}'".format(name)
    return None, None


def resolve_value(sources, as_int=False):
    """sources = [(element, [prop names], [bip names], [param names]), ...]

    Returns (value, source_description) or (None, None).
    """
    for element, props, bips, named in sources:
        if element is None:
            continue

        value, src = read_property(element, props)
        if value:
            return value, src

        value, src = read_builtin_param(element, bips, as_int)
        if value:
            return value, src

        value, src = read_named_param(element, named, as_int)
        if value:
            return value, src

    return None, None


def read_number(element, prop_names, bip_names=None):
    """Like resolve_value, but zero is a legitimate answer.

    resolve_value tests values for truth, which is right for a depth or a
    count but wrong for an elevation - a run based at 0.0 is perfectly normal.
    """
    for name in prop_names:
        try:
            value = getattr(element, name)
        except Exception:
            continue
        if value is not None:
            return float(value)

    for name in (bip_names or []):
        bip = getattr(BuiltInParameter, name, None)
        if bip is None:
            continue
        try:
            param = element.get_Parameter(bip)
        except Exception:
            continue
        if param is None or not param.HasValue:
            continue
        try:
            return param.AsDouble()
        except Exception:
            continue

    return None


def plan_distance(element, point):
    """Plan distance from an element's bounding box centre to a point."""
    if point is None:
        return 0.0
    try:
        bbox = element.get_BoundingBox(None)
        if bbox is None:
            return 0.0
        cx = (bbox.Min.X + bbox.Max.X) * 0.5
        cy = (bbox.Min.Y + bbox.Max.Y) * 0.5
        return XYZ(cx - point.X, cy - point.Y, 0.0).GetLength()
    except Exception:
        return 0.0


def stair_siblings(document, stairs, skip_run_id):
    """[(element, label)] for the landings and other runs of the same stair.

    The surface a run finishes on belongs to a different element - usually the
    landing above, sometimes the first tread of the next run. Rather than trying
    to identify which, every sibling is offered up and the elevation sweep in
    the elevation sweep picks whichever one has a face at the right height.
    """
    out = []
    if stairs is None:
        return out

    try:
        for landing_id in stairs.GetStairsLandings():
            element = document.GetElement(landing_id)
            if element is not None:
                out.append((element, "landing above the run"))
    except Exception:
        pass

    try:
        skip = eid_val(skip_run_id)
        for other_id in stairs.GetStairsRuns():
            if eid_val(other_id) == skip:
                continue
            element = document.GetElement(other_id)
            if element is not None:
                out.append((element, "start of the run above"))
    except Exception:
        pass

    return out


def elements_near(document, point, target_z, radius_ft):
    """[(element, label)] for floors and landings straddling a given level.

    The surface a flight finishes on is often not part of the stair at all -
    a floor slab, or a landing belonging to a different Stairs element. This
    is a bounded box query around the head of the run, not a document sweep.
    """
    found = []
    if point is None:
        return found

    try:
        low = XYZ(point.X - radius_ft, point.Y - radius_ft, target_z - 0.5)
        high = XYZ(point.X + radius_ft, point.Y + radius_ft, target_z + 0.5)
        box_filter = BoundingBoxIntersectsFilter(Outline(low, high))
    except Exception:
        return found

    wanted = [("OST_StairsLandings", "landing at the finish level"),
              ("OST_Floors", "floor at the finish level")]

    for cat_name, label in wanted:
        bic = getattr(BuiltInCategory, cat_name, None)
        if bic is None:
            continue
        try:
            collector = (FilteredElementCollector(document)
                         .OfCategory(bic)
                         .WhereElementIsNotElementType()
                         .WherePasses(box_filter))
            for element in collector:
                found.append((element, label))
        except Exception:
            continue

    return found


def find_level_at(document, elevation):
    """A Level datum at the given internal elevation, or None."""
    best = None
    best_gap = 0.05
    for level in FilteredElementCollector(document).OfClass(Level):
        try:
            gap = abs(level.Elevation - elevation)
        except Exception:
            continue
        if gap < best_gap:
            best_gap = gap
            best = level
    return best


class RunData(object):
    """One run of a stair, reduced to what the dimension chain needs.

    Everything positional comes from the run's own horizontal faces, never
    from BaseElevation / TopElevation - a parameter elevation is not
    guaranteed to share a basis with face.Origin.Z.
    """

    def __init__(self, run, index, stairs, link_instance, faces_fn=None):
        self.run = run
        self.index = index
        self.stairs = stairs
        self.link = link_instance
        self.error = None
        self.notes = []

        self.transform = None
        if link_instance is not None:
            self.transform = link_instance.GetTotalTransform()

        # -- counts and heights -------------------------------------------
        self.num_risers, _src = resolve_value(
            [(run, ["ActualRisersNumber", "ActualNumRisers"],
              ["STAIRS_RUN_ACTUAL_NUM_RISERS", "STAIRS_ACTUAL_NUM_RISERS"],
              ["Actual Number of Risers"]),
             (stairs, ["ActualRisersNumber", "ActualNumRisers"],
              ["STAIRS_ACTUAL_NUM_RISERS"],
              ["Actual Number of Risers"])],
            as_int=True)
        if self.num_risers is None:
            self.num_risers = 0

        self.riser_height_ft, self.height_source = resolve_value(
            [(run, ["ActualRiserHeight"],
              ["STAIRS_RUN_ACTUAL_RISER_HEIGHT", "STAIRS_ACTUAL_RISER_HEIGHT"],
              ["Actual Riser Height", "Riser Height"]),
             (stairs, ["ActualRiserHeight"],
              ["STAIRS_ACTUAL_RISER_HEIGHT"],
              ["Actual Riser Height", "Riser Height", "Maximum Riser Height"])])

        self.rise_ft, _src = resolve_value(
            [(run, ["Height"], ["STAIRS_RUN_HEIGHT"], ["Relative Height"])])

        # -- the run's own horizontal faces -------------------------------
        faces = (faces_fn or default_faces)(run)
        if not faces:
            self.error = "no horizontal faces with references on this run"
            return

        self.base_ref, self.base_z = pick_plane(faces, lowest=True)
        self.geom_top_ref, self.geom_top_z = pick_plane(faces, lowest=False)

        if self.rise_ft is None or self.rise_ft < TOL:
            if self.num_risers > 0 and self.riser_height_ft:
                self.rise_ft = self.num_risers * self.riser_height_ft
            else:
                self.rise_ft = self.geom_top_z - self.base_z

        if self.riser_height_ft is None or self.riser_height_ft < TOL:
            if self.num_risers > 0:
                self.riser_height_ft = self.rise_ft / float(self.num_risers)
                self.height_source = "derived from rise / risers"
            else:
                self.error = "riser height unavailable and not derivable"
                return

        if self.num_risers < 1:
            self.num_risers = int(round(self.rise_ft / self.riser_height_ft))
            self.notes.append("riser count derived from rise / riser height")

        if self.num_risers < 1:
            self.error = "calculated riser count is less than 1"
            return

        # where this run finishes - one riser above its last tread when the
        # run ends with a riser
        self.finish_z = self.base_z + (self.num_risers * self.riser_height_ft)

        # how many risers the run's own solid actually reaches
        self.geom_risers = int(round(
            (self.geom_top_z - self.base_z) / self.riser_height_ft))

        # -- placement anchor ---------------------------------------------
        self.corners = []
        try:
            bbox = run.get_BoundingBox(None)
            if bbox is not None:
                local = bbox_corners(bbox)
                if self.transform is not None:
                    self.corners = [self.transform.OfPoint(p) for p in local]
                else:
                    self.corners = list(local)
        except Exception:
            self.corners = []

        self.top_point_local = None
        try:
            path = list(run.GetStairsPath())
            if path:
                self.top_point_local = path[-1].GetEndPoint(1)
        except Exception:
            self.top_point_local = None

    # -- derived values ---------------------------------------------------

    @property
    def riser_height_mm(self):
        return to_mm(self.riser_height_ft)

    @property
    def expected_mm(self):
        return self.num_risers * self.riser_height_mm

    def label(self):
        if self.error:
            return "Run {0}  -  {1}".format(self.index, self.error)
        return "Run {0}   |   {1} risers @ {2} mm   =   {3} mm".format(
            self.index,
            self.num_risers,
            fmt_mm(self.riser_height_mm),
            fmt_mm(self.expected_mm))


# ---------------------------------------------------------------------------
# Geometry - riser faces at the two ends of the run
# ---------------------------------------------------------------------------

class HFace(object):
    """A horizontal planar face: its reference, height, whether it faces up,
    and a point on it (all in the element's document coordinates)."""
    __slots__ = ("ref", "z", "up", "pt")

    def __init__(self, ref, z, up, pt):
        self.ref, self.z, self.up, self.pt = ref, z, up, pt


SAME_Z = 1.0 / FT_TO_MM          # faces within 1 mm count as the same height


def collect_solids(geometry_element, solids, mode="symbol", tf=None):
    """[(solid, transform)] from an element's geometry.

    mode "symbol": a GeometryInstance is read through GetSymbolGeometry(),
    whose face references are the ones Revit expects for dimensions; the
    instance transform is kept to work out real heights.
    mode "instance": GetInstanceGeometry(), already in model coordinates.
    Some stair run types (finish-only runs, e.g. marble treads and risers
    with no structure) come wrapped in such an instance; most don't.
    """
    if tf is None:
        tf = Transform.Identity
    for geo_obj in geometry_element:
        if isinstance(geo_obj, Solid):
            if geo_obj.Volume > 1.0e-6 and geo_obj.Faces.Size > 0:
                solids.append((geo_obj, tf))
        elif isinstance(geo_obj, GeometryInstance):
            if mode == "symbol":
                collect_solids(geo_obj.GetSymbolGeometry(), solids, mode,
                               tf.Multiply(geo_obj.Transform))
            else:
                collect_solids(geo_obj.GetInstanceGeometry(), solids, mode, tf)


def face_point(face):
    try:
        box = face.GetBoundingBox()
        mid = UV((box.Min.U + box.Max.U) * 0.5, (box.Min.V + box.Max.V) * 0.5)
        return face.Evaluate(mid)
    except Exception:
        return face.Origin


def horizontal_faces(element, mode="symbol"):
    """[HFace] for every horizontal planar face carrying a reference."""
    found = []

    opts = Options()
    opts.ComputeReferences = True
    opts.IncludeNonVisibleObjects = False
    opts.DetailLevel = ViewDetailLevel.Fine

    geom = element.get_Geometry(opts)
    if geom is None:
        return found

    solids = []
    collect_solids(geom, solids, mode)

    for solid, tf in solids:
        for face in solid.Faces:
            if not isinstance(face, PlanarFace):
                continue
            normal = tf.OfVector(face.FaceNormal)
            if abs(normal.Z) < 0.999:
                continue
            face_ref = face.Reference
            if face_ref is None:
                continue
            found.append(HFace(face_ref, tf.OfPoint(face.Origin).Z, normal.Z > 0,
                               tf.OfPoint(face_point(face))))

    return found


def default_faces(element):
    """Symbol-geometry faces, or instance-geometry faces if those have none."""
    return horizontal_faces(element, "symbol") or horizontal_faces(element, "instance")


def pick_plane(faces, lowest):
    """(reference, z) of the lowest or highest face. When several faces sit
    at that height, an upward-facing one (a tread or landing top) wins over
    the underside of a thin riser."""
    if not faces:
        return None, None
    target = min(f.z for f in faces) if lowest else max(f.z for f in faces)
    level = [f for f in faces if abs(f.z - target) <= SAME_Z]
    up = [f for f in level if f.up]
    chosen = (up or level)[0]
    return chosen.ref, chosen.z


def top_surface_of(element, mode="symbol"):
    """Highest upward face on an element - a landing's walking surface."""
    faces = horizontal_faces(element, mode)
    up = [f for f in faces if f.up]
    if not up:
        return None, None
    best = max(up, key=lambda f: f.z)
    return best.ref, best.z


def stair_faces_fn(stairs, mode):
    """Faces of the whole Stairs element, handed to each run by position:
    the faces that sit inside that run's bounding box."""
    if stairs is None:
        return None
    pool = horizontal_faces(stairs, mode)
    if not pool:
        return None
    pad = SAME_Z

    def faces_for(run):
        try:
            bb = run.get_BoundingBox(None)
        except Exception:
            bb = None
        if bb is None:
            return []
        return [f for f in pool
                if bb.Min.X - pad <= f.pt.X <= bb.Max.X + pad
                and bb.Min.Y - pad <= f.pt.Y <= bb.Max.Y + pad
                and bb.Min.Z - pad <= f.z <= bb.Max.Z + pad]
    return faces_for


# The kinds of faces to try, in order. If Revit drops the dimension made from
# one kind, the next is tried. (key, report label, geometry mode)
STRATEGIES = [
    ("symbol", "run faces (symbol geometry)", "symbol"),
    ("instance", "run faces (instance geometry)", "instance"),
    ("stairs", "faces of the whole stair element", "symbol"),
]


def faces_fn_for(key, stairs):
    if key == "stairs":
        return stair_faces_fn(stairs, "symbol")
    return lambda element: horizontal_faces(element, key)


def finish_candidates(run_data, stairs, slack, mode="symbol"):
    """[(reference, z, label)] for the surface the last run finishes on.

    Only needed for the topmost run: every other run hands over to the run
    above it, whose base face sits on the landing and is reliably
    referenceable.
    """
    target = run_data.finish_z
    document = run_data.run.Document
    pool = []

    # landings of this stair, taken as whole elements rather than matched
    # on a parameter elevation
    if stairs is not None:
        try:
            for landing_id in stairs.GetStairsLandings():
                landing = document.GetElement(landing_id)
                if landing is None:
                    continue
                ref, z = top_surface_of(landing, mode)
                if ref is not None:
                    pool.append((ref, z, "landing top surface",
                                 plan_distance(landing, run_data.top_point_local)))
        except Exception:
            pass

        # the stair solid itself carries the landing surfaces too
        for f in horizontal_faces(stairs, mode):
            if f.up:
                pool.append((f.ref, f.z, "stair surface", 0.0))

    # floors and other stairs' landings sitting at the finish level
    for element, label in elements_near(document, run_data.top_point_local,
                                        target, 6.0):
        distance = plan_distance(element, run_data.top_point_local)
        for f in horizontal_faces(element, mode):
            if f.up:
                pool.append((f.ref, f.z, label, distance))

    near = [c for c in pool if abs(c[1] - target) <= slack]
    near.sort(key=lambda c: (round(abs(c[1] - target), 6), c[3]))

    candidates = [(ref, z, label) for ref, z, label, _d in near[:5]]

    level = find_level_at(document, target)
    if level is not None:
        try:
            candidates.append((Reference(level), target,
                               "level '{0}'".format(type_name(level))))
        except Exception:
            pass

    # last resort - the run's own top tread, one riser short of the finish
    candidates.append((run_data.geom_top_ref, run_data.geom_top_z,
                       "top tread of the run (finish surface not found)"))
    return candidates


def build_chain(run_datas, stairs, mode="symbol"):
    """Turn the runs into an ordered list of dimension planes.

    plane 0 : base of the lowest run
    plane i : base of run i, which sits ON the landing above run i-1 - this
              is the whole trick. The landing's own top face is awkward to
              reference, but the next run's base face is at the identical
              elevation and is the same kind of face we already read
              successfully at the bottom of the stair.
    plane n : the surface the last run finishes on

    Returns (planes, segments, problems) where planes is
    [(reference, z, label)] bottom to top and segments is the RunData behind
    each gap between consecutive planes.
    """
    usable = [rd for rd in run_datas if not rd.error]
    problems = ["Run {0}: {1}".format(rd.index, rd.error)
                for rd in run_datas if rd.error]

    if not usable:
        return [], [], problems

    usable.sort(key=lambda rd: rd.base_z)

    slack = max(0.05, min([rd.riser_height_ft for rd in usable]) * 0.5)

    planes = [(usable[0].base_ref, usable[0].base_z, "base of the stair")]
    segments = []

    for i, run_data in enumerate(usable):

        nxt = usable[i + 1] if (i + 1) < len(usable) else None

        if nxt is not None and abs(nxt.base_z - run_data.finish_z) <= slack:
            planes.append((nxt.base_ref, nxt.base_z,
                           "landing top (base of run {0})".format(nxt.index)))
            segments.append(run_data)
            continue

        if nxt is not None:
            # a gap the runs do not explain - a landing thicker than one
            # riser, or runs that do not stack. Fall back to searching.
            problems.append(
                "Run {0}: run {1} starts {2} mm above this run's finish, not on it."
                .format(run_data.index, nxt.index,
                        fmt_mm(to_mm(nxt.base_z - run_data.finish_z))))

        found = None
        for ref, z, label in finish_candidates(run_data, stairs, slack, mode):
            if (z - planes[-1][1]) > TOL:
                found = (ref, z, label)
                break

        if found is None:
            problems.append("Run {0}: no plane found above it - chain stops here."
                            .format(run_data.index))
            break

        planes.append(found)
        segments.append(run_data)

    if len(planes) < 2:
        return [], [], problems

    return planes, segments, problems


# ---------------------------------------------------------------------------
# WPF window
# ---------------------------------------------------------------------------

# Window layout: ui.xaml next to this script (shared colours and styles: lib/bd_theme.xaml)


class _Sample(object):
    """Example numbers for the preview - nothing is picked yet."""
    def __init__(self, **values):
        self.__dict__.update(values)
        self.error = None


DEFAULT_TEMPLATE = "{N} EQ. RISERS @ {H} MM"
PREVIEW_SAMPLE = _Sample(num_risers=11, riser_height_mm=170.0, expected_mm=1870.0)
PICK_NOTE = "After Start, pick a stair (or one of its runs). Every run gets a segment, bottom to top."


def below_text(template, run_info):
    """The text written under a segment, e.g. '8 EQ. RISERS @ 167.2 MM'."""
    return (template
            .replace("{N}", str(run_info.num_risers))
            .replace("{H}", fmt_mm(run_info.riser_height_mm))).strip()


def build_preview(run_info, template):
    """The segment as it will read: the value above the line, the text below."""
    if run_info is None or run_info.error:
        return ""
    return "{0}\n{1}\n{2}".format(fmt_mm(run_info.expected_mm), "-" * 28,
                                  below_text(template, run_info))


def show_options_window(dim_types):
    """The settings window, shown before anything is picked.
    Returns a dict with the user's choices, or None if cancelled."""

    window = bd.load_window(__file__)

    sub_title = window.FindName("SubTitle")
    header_bar = window.FindName("HeaderBar")
    txt_search = window.FindName("TxtSearch")
    lst_types = window.FindName("LstTypes")
    tgl_host = window.FindName("TglHost")
    tgl_link = window.FindName("TglLink")
    txt_pick_note = window.FindName("TxtPickNote")
    txt_offset = window.FindName("TxtOffset")
    txt_prefix = window.FindName("TxtPrefix")
    txt_preview = window.FindName("TxtPreview")
    txt_status = window.FindName("TxtStatus")
    btn_ok = window.FindName("BtnOk")
    btn_cancel = window.FindName("BtnCancel")
    btn_close = window.FindName("BtnClose")

    sub_title.Text = doc.Title
    txt_prefix.Text = DEFAULT_TEMPLATE
    txt_pick_note.Text = PICK_NOTE

    state = {"result": None, "type_map": [], "mode": "host"}

    # -- dimension types ---------------------------------------------------
    def fill_types(needle):
        lst_types.Items.Clear()
        state["type_map"] = []
        needle = (needle or "").strip().lower()
        for name, dim_type in dim_types:
            if needle and needle not in name.lower():
                continue
            state["type_map"].append(dim_type)
            lst_types.Items.Add(name)
        if lst_types.Items.Count > 0:
            lst_types.SelectedIndex = 0

    fill_types(None)

    # -- host / linked model ----------------------------------------------
    def set_mode(mode):
        state["mode"] = mode
        tgl_host.IsChecked = mode == "host"
        tgl_link.IsChecked = mode == "link"

    tgl_host.Click += RoutedEventHandler(lambda s, a: set_mode("host"))
    tgl_link.Click += RoutedEventHandler(lambda s, a: set_mode("link"))
    set_mode("host")

    # -- preview (example numbers: nothing is picked yet) --------------------
    def refresh(sender=None, args=None):
        txt_preview.Text = "Example:\n" + build_preview(PREVIEW_SAMPLE, txt_prefix.Text)
        txt_status.Text = ("Click Start, then pick in the view. These settings apply "
                           "to everything you pick. Esc to finish.")

    # -- events ------------------------------------------------------------
    def on_search(sender, args):
        fill_types(txt_search.Text)

    txt_search.TextChanged += TextChangedEventHandler(on_search)
    txt_prefix.TextChanged += TextChangedEventHandler(refresh)

    def on_drag(sender, args):
        try:
            window.DragMove()
        except Exception:
            pass

    header_bar.MouseLeftButtonDown += MouseButtonEventHandler(on_drag)

    def on_ok(sender, args):
        if lst_types.SelectedIndex < 0:
            txt_status.Text = "Pick a dimension type."
            return
        try:
            offset_mm = float(txt_offset.Text)
        except ValueError:
            txt_status.Text = "Offset must be a number (mm)."
            return
        state["result"] = {
            "mode": state["mode"],
            "dim_type": state["type_map"][lst_types.SelectedIndex],
            "offset_mm": offset_mm,
            "below_template": txt_prefix.Text,
        }
        window.Close()

    def on_cancel(sender, args):
        state["result"] = None
        window.Close()

    btn_ok.Click += RoutedEventHandler(on_ok)
    btn_cancel.Click += RoutedEventHandler(on_cancel)
    btn_close.Click += RoutedEventHandler(on_cancel)

    refresh()

    frame = DispatcherFrame()

    def on_closed(sender, args):
        frame.Continue = False

    window.Closed += EventHandler(on_closed)
    window.Show()
    Dispatcher.PushFrame(frame)

    return state["result"]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():

    # -- view check - section and elevation views only ---------------------
    if active_view is None or active_view.IsTemplate:
        alert("Stair Riser Chain",
              "Open a section or elevation view and run the tool again.")
        return

    section_types = (ViewType.Section, ViewType.Elevation)

    if not isinstance(active_view, ViewSection) or active_view.ViewType not in section_types:
        alert("Stair Riser Chain",
              "This tool only runs in a section or elevation view.\n\n"
              "Current view is a {0}.".format(active_view.ViewType))
        return

    # the rise is measured along Z, so the view has to be upright
    up = active_view.UpDirection
    if abs(up.Z) < 0.99:
        alert("Stair Riser Chain",
              "This view is tilted, so a vertical dimension cannot be placed "
              "reliably. Use an upright section or elevation.")
        return

    # -- dimension types ---------------------------------------------------
    dim_types, all_types, problems = collect_dimension_types()

    if not dim_types:
        if all_types:
            # nothing matched the style filter, but types do exist - show them all
            # rather than blocking the user, and say why.
            dim_types = all_types
            report = ("No type reported a Linear style, so every dimension type in the "
                      "project is listed instead. Pick a linear one.")
            if problems:
                report += "\n\nProblems reading types:\n" + "\n".join(problems[:10])
            alert("Stair Riser Chain", report)
        else:
            report = "No DimensionType elements were found in this document at all."
            if problems:
                report += "\n\n" + "\n".join(problems[:10])
            alert("Stair Riser Chain", report)
            return

    # -- settings first, then picking ---------------------------------------
    choice = show_options_window(dim_types)
    if choice is None:
        return
    mode = choice["mode"]
    settings = {
        "dim_type": choice["dim_type"],
        "offset_mm": choice["offset_mm"],
        "below_template": choice["below_template"],
    }

    if mode == "link":
        object_type = ObjectType.LinkedElement
        pick_filter = LinkedStairFilter(doc)
        prompt = "Select a stair run  -  Esc to finish"
    else:
        object_type = ObjectType.Element
        pick_filter = HostStairFilter()
        prompt = "Select a stair run  -  Esc to finish"

    created = 0
    log = []

    # -- pick / create loop, ends on Esc ------------------------------------
    while True:

        try:
            picked = uidoc.Selection.PickObject(object_type, pick_filter, prompt)
        except OperationCanceledException:
            break
        except Exception as ex:
            alert("Stair Riser Chain", "Selection failed:\n{0}".format(ex))
            break

        resolved = resolve_pick(picked, mode)
        if resolved["error"]:
            alert("Stair Riser Chain", resolved["error"])
            continue

        placed, messages = create_chain_dimension(resolved, settings)
        created += placed
        if messages:
            log.append("--- {0} ---".format(resolved["source_label"]))
            log.extend(messages)

    # -- session summary ----------------------------------------------------
    if created == 0 and not log:
        return

    lines = ["Segments dimensioned: {0}".format(created)]
    if log:
        lines.append("")
        lines.extend(log)

    alert("Stair Riser Chain", "\n".join(lines))


def resolve_pick(picked, mode):
    """Turn a picked reference into run data. Never raises."""
    out = {"error": None, "run_infos": None, "preselect": 0,
           "link_instance": None, "source_label": "", "stairs": None}

    host_element = doc.GetElement(picked.ElementId)
    link_instance = None
    source_doc = doc
    element = host_element

    if isinstance(host_element, RevitLinkInstance):
        link_instance = host_element
        source_doc = link_instance.GetLinkDocument()
        if source_doc is None:
            out["error"] = "That link is not loaded."
            return out
        linked_id = picked.LinkedElementId
        if linked_id is None or linked_id == ElementId.InvalidElementId:
            out["error"] = ("The pick returned the link instance rather than an element "
                            "inside it. Nested links are not supported.")
            return out
        element = source_doc.GetElement(linked_id)
    elif mode == "link":
        out["error"] = "That pick did not come from a Revit link."
        return out

    if element is None:
        out["error"] = "Nothing usable was selected."
        return out

    runs = []
    if isinstance(element, StairsRun):
        runs = [element]
    elif isinstance(element, Stairs):
        for run_id in element.GetStairsRuns():
            run_element = source_doc.GetElement(run_id)
            if run_element is not None:
                runs.append(run_element)
    else:
        out["error"] = "Selected element is a {0}, not a stair.".format(
            type(element).__name__)
        return out

    if not runs:
        out["error"] = "That stair has no runs."
        return out

    parent_stairs = element if isinstance(element, Stairs) else None
    if parent_stairs is None:
        try:
            # StairsRun has no StairsId - GetStairs() returns the parent
            parent_stairs = runs[0].GetStairs()
        except Exception:
            parent_stairs = None

    run_infos = []
    for i, run in enumerate(runs):
        run_infos.append(RunData(run, i + 1, parent_stairs, link_instance))

    out["stairs"] = parent_stairs
    out["runs"] = runs

    # which run did the click land on?
    # every run gets a segment, so nothing needs preselecting
    preselect = 0

    if link_instance is not None:
        out["source_label"] = "Linked model: {0}".format(source_doc.Title)
    else:
        out["source_label"] = "Host model: {0}".format(doc.Title)

    out["run_infos"] = run_infos
    out["preselect"] = preselect
    out["link_instance"] = link_instance
    return out


def create_chain_dimension(resolved, settings):
    """Place one multi-segment dimension up the stair. Returns (count, messages).

    Each kind of face in STRATEGIES is tried in turn. A dimension only counts
    once it has survived the commit: Revit can accept NewDimension and then
    delete the dimension while committing (invalid references), and the
    transaction still reports Committed.
    """
    runs = resolved["runs"]
    stairs = resolved["stairs"]
    link_instance = resolved["link_instance"]

    attempts = []
    group = TransactionGroup(doc, "Stair Riser Chain Dimension")
    group.Start()
    try:
        for key, label, mode in STRATEGIES:
            faces_fn = faces_fn_for(key, stairs)
            if faces_fn is None:
                attempts.append((label, "no faces"))
                continue
            try:
                run_datas = [RunData(run, i + 1, stairs, link_instance, faces_fn)
                             for i, run in enumerate(runs)]
                planes, segments, problems = build_chain(run_datas, stairs, mode)
            except Exception as ex:
                attempts.append((label, "reading the faces failed - {0}".format(ex)))
                continue
            if len(planes) < 2:
                attempts.append((label, "no dimension planes found" +
                                 ((" - " + "; ".join(problems)) if problems else "")))
                continue

            result = try_dimension(run_datas, planes, segments, settings, link_instance)
            if result["ok"]:
                group.Assimilate()
                messages = list(problems)
                messages.append("Faces used: {0}".format(label))
                for tried, why in attempts:
                    messages.append("  (tried {0} first: {1})".format(tried, why))
                messages.extend(result["messages"])
                for index, (_ref, _z, plane_label) in enumerate(planes):
                    messages.append("Plane {0}: {1}".format(index, plane_label))
                return result["count"], messages
            attempts.append((label, result["reason"]))
    except Exception:
        if group.HasStarted() and not group.HasEnded():
            group.RollBack()
        raise

    if group.HasStarted() and not group.HasEnded():
        group.RollBack()
    messages = ["NO DIMENSION PLACED - Revit refused every kind of face on this stair:"]
    for tried, why in attempts:
        messages.append("  {0}: {1}".format(tried, why))
    return 0, messages


def try_dimension(run_datas, planes, segments, settings, link_instance):
    """One attempt in its own transaction.
    Returns {"ok", "count", "messages", "reason"}."""
    out = {"ok": False, "count": 0, "messages": [], "reason": ""}

    # -- lateral placement, past everything the stair occupies -------------
    right = active_view.RightDirection
    lateral = []
    for run_data in run_datas:
        for corner in getattr(run_data, "corners", []):
            lateral.append(corner.DotProduct(right))
    if not lateral:
        out["reason"] = "no bounding box on the stair"
        return out

    offset_mm = settings["offset_mm"]
    offset_ft = abs(offset_mm) / FT_TO_MM
    if offset_mm < 0:
        target_lateral = min(lateral) - offset_ft
    else:
        target_lateral = max(lateral) + offset_ft

    seed = None
    for run_data in run_datas:
        if getattr(run_data, "corners", None):
            seed = run_data.corners[0]
            break
    base_pt = seed.Add(right.Multiply(target_lateral - seed.DotProduct(right)))

    # -- planes into host space -------------------------------------------
    transform = None
    for run_data in run_datas:
        if run_data.transform is not None:
            transform = run_data.transform
            break

    def to_host_z(z):
        if transform is None:
            return z
        return transform.OfPoint(XYZ(0.0, 0.0, z)).Z

    z_bottom = to_host_z(planes[0][1])
    z_top = to_host_z(planes[-1][1])
    if abs(z_top - z_bottom) < 1.0e-6:
        out["reason"] = "the chain has no height"
        return out

    # the dimension line goes on the view's own plane, not somewhere in
    # front of or behind the section cut
    normal = active_view.ViewDirection
    origin = active_view.Origin

    def on_view_plane(point):
        return point.Subtract(normal.Multiply(point.Subtract(origin).DotProduct(normal)))

    p0 = on_view_plane(XYZ(base_pt.X, base_pt.Y, z_bottom))
    p1 = on_view_plane(XYZ(base_pt.X, base_pt.Y, z_top))
    dim_line = Line.CreateBound(p0, p1)

    # -- references --------------------------------------------------------
    ref_array = ReferenceArray()
    for ref, _z, _label in planes:
        use = ref
        if link_instance is not None:
            try:
                use = ref.CreateLinkReference(link_instance)
            except Exception as ex:
                out["reason"] = "a face could not be referenced through the link ({0})".format(ex)
                return out
        ref_array.Append(use)

    log = bd.FailureLog()
    t = Transaction(doc, "Stair Riser Chain Dimension")
    t.Start()
    bd.make_silent(t, log)
    try:
        dim = doc.Create.NewDimension(active_view, dim_line, ref_array, settings["dim_type"])
        if dim is None:
            raise Exception("NewDimension returned nothing")
        dim_id = dim.Id
        write_segment_text(dim, segments, settings)
        status = t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        out["reason"] = "Revit would not create it - {0}".format(ex)
        return out

    revit_said = [text for (text, _action) in log.handled] + list(log.fatal)
    said = (" (Revit: " + " / ".join(revit_said) + ")") if revit_said else ""

    if status != TransactionStatus.Committed:
        out["reason"] = "Revit rolled it back{0}".format(said)
        return out

    kept = doc.GetElement(dim_id)
    if kept is None or not kept.IsValidObject:
        out["reason"] = "Revit deleted it while committing{0}".format(said)
        return out

    out["ok"] = True
    out["count"] = check_segments(kept, segments, out["messages"])
    if revit_said:
        out["messages"].append("Revit messages answered: " + " / ".join(revit_said))
    return out


def write_segment_text(dim, segments, settings):
    """'8 EQ. RISERS @ 167.2 MM' under each segment (the measured value stays
    above the line), or under the dimension if it has only one segment.

    A chained dimension exposes Dimension.Segments; a two-reference dimension
    has none and carries the text itself.
    """
    def text_for(run_data):
        return below_text(settings["below_template"], run_data)

    seg_array = None
    try:
        seg_array = dim.Segments
    except Exception:
        seg_array = None

    if seg_array is not None and seg_array.Size > 0:
        index = 0
        for segment in seg_array:
            if index >= len(segments):
                break
            segment.Below = text_for(segments[index])
            index += 1
        return

    dim.Below = text_for(segments[0])


def check_segments(dim, segments, messages):
    """After the commit: compare each segment with risers x riser height.
    Returns the number of segments on the dimension."""
    seg_array = None
    try:
        seg_array = dim.Segments
    except Exception:
        seg_array = None

    if seg_array is not None and seg_array.Size > 0:
        if seg_array.Size != len(segments):
            messages.append(
                "WARNING - {0} segments were created for {1} runs, so the "
                "segment text may not line up with the runs."
                .format(seg_array.Size, len(segments)))
        count = 0
        for index, segment in enumerate(seg_array):
            if index < len(segments):
                check_segment(segment, segments[index], messages)
            count += 1
        return count

    check_segment(dim, segments[0], messages)
    return 1


def check_segment(segment, run_data, messages):
    """Compare what Revit measured against risers x riser height."""
    try:
        value = segment.Value
    except Exception:
        return
    if value is None:
        return

    measured = to_mm(value)
    expected = run_data.expected_mm
    if abs(measured - expected) > 1.0:
        short = int(round((expected - measured) / run_data.riser_height_mm))
        messages.append(
            "Run {0}: reads {1} mm, expected {2} risers x {3} mm = {4} mm "
            "({5} riser(s) short)."
            .format(run_data.index, fmt_mm(measured), run_data.num_risers,
                    fmt_mm(run_data.riser_height_mm), fmt_mm(expected), short))


main()