# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Find clashes between model categories right inside Revit, in a 3D viewer that stays open next to it.
Revit only reads the geometry once. The viewer and the clash test run on their own, so you can keep working while you review.
__________________________________________________
How-to:

-> Click on the button
-> Pick the scope: the whole model at a phase, or what the current view shows
-> Check the categories (and links) to read, then click Load Geometry
-> Pick set A and set B (or a saved preset), set the tolerance, click Run Clash Test
-> Click a clash, then Show in Revit to select it, box it and zoom on it
-> Mark, solve or ignore clashes as you go
__________________________________________________
Author: Mohamed Bedair
Co-Authors: Erik Frits, Jonatan Jacobson"""

__persistentengine__ = True

# ---------------------------------------------------------------- how it works
# Revit only READS geometry here. The 3D viewer (three.js) and the clash math
# (web/clash-worker.js) run inside a WebView2 browser that sits in the WPF
# window, so Revit is free while the user tests and reviews.
#
#   script.py          scan categories, triangulate solids, write 2 temp files,
#                      Show in Revit (select, isolate, colour, section box, zoom)
#   ui.xaml            the window: one empty grid, the WebView2 is added here
#   web/index.html     layout, web/app.css look, web/app.js viewer + UI logic
#   web/clash-worker.js  clash math off the UI thread (box sweep, triangles, inside test)
#
# Geometry goes over as two files in %TEMP%\B95-ClashDetective: a .bin of raw
# float32 positions + int32 indices (read as typed arrays, no parsing) and a
# .json element table. Two virtual https hosts map folders into WebView2:
# HOST_APP = this pushbutton folder, HOST_DATA = the temp folder.
#
# Page -> Python messages (JSON through chrome.webview.postMessage):
#   ready   page loaded                          -> init
#   scan    count categories again (view, phase) -> init
#   load    read geometry of 'cats' + 'links'    -> model or cancelled
#   show    select + box + zoom a clash          -> nothing, error on failure
#   select  element line clicked: select it only -> nothing, error on failure
#   cancel  CANCEL while load reads geometry (handled at once, not queued)
# Python -> page: init, progress, model, cancelled, error (shown as a toast).
#
# Based on the open source EF-Clash Detective by Erik Frits and Jonatan Jacobson (LearnRevitAPI.com).

import os
import re
import json
import time
import tempfile

import clr
clr.AddReference("System")
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")
clr.AddReference("System.Windows.Forms")

from System import Array, Single, Int32, Byte, Buffer, Action, EventHandler
from System.Collections.Generic import List
from System.Diagnostics import Process
from System.IO import File
from System.Text import UTF8Encoding
from System.Windows import WindowState, PresentationSource
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Threading import DispatcherPriority
from System.Windows.Forms import Screen

from Autodesk.Revit.DB import (
    BuiltInCategory, BuiltInParameter, BoundingBoxXYZ, CategoryType, Color,
    ElementId, ElementMulticategoryFilter, ElementOnPhaseStatus,
    ElementPhaseStatusFilter, FillPatternElement, FilteredElementCollector,
    GeometryInstance, Options, OverrideGraphicSettings, Reference,
    RevitLinkInstance, Solid, TemporaryViewMode, Transaction, View, View3D,
    ViewDetailLevel, ViewFamily, ViewFamilyType, ViewPlan, ViewSection, XYZ,
)
from Autodesk.Revit.UI import IExternalEventHandler, ExternalEvent

from pyrevit import script

import bd_core as bd
import bd_ui

logger = script.get_logger()

TOOL = u"Clash Detective"

# ---------------------------------------------------------------- settings
PATH_SCRIPT = os.path.dirname(os.path.abspath(__file__))
DIR_DATA = os.path.join(tempfile.gettempdir(), "B95-ClashDetective")   # geometry files + WebView2 profile
HOST_APP = "b95-clash.app"                 # virtual https host -> this pushbutton folder
HOST_DATA = "b95-clash.data"               # virtual https host -> DIR_DATA
SESSION_KEY = "CLASHDET_SESSION"           # the open window, so a second press brings it forward

MESH_LOD = 0.3                             # Face.Triangulate level of detail, 0 (coarse) to 1 (fine)
ZOOM_BACK = 0.6                            # after zooming on a clash, step back (1 = stay, smaller = further)
SIZE_FULL = (1480, 840)                    # window with the viewer (WPF units). ui.xaml = the small start size
SIZE_MIN = (1100, 600)                     # smallest window with the viewer
SOLID_TRIES = 20                           # scan: elements of an unknown category tested for a solid

# 3D view made for each clash test: number + date. Revit refuses \ : { } [ ] | ; < > ? ` ~ in names
VIEW_NAME = u"B95-Clash-{0:03d} - {1}"
VIEW_NUM = re.compile(r"^B95-Clash-(\d+) - ")

# Show in Revit + Color: A = red, B = green (COLOR_A / COLOR_B in app.js)
COLORS_SHOW = {"a": (250, 77, 86), "b": (66, 190, 101)}

# Heading of a category in the start list and the A / B list (GROUPS in app.js, same names and order).
# Not in here = OTHERS, listed only when it has solids (see scan_model).
CATS_GROUP = {
    "ARCHITECTURE": ("OST_Walls", "OST_Floors", "OST_Roofs", "OST_Ceilings", "OST_Columns", "OST_Stairs",
                     "OST_Ramps", "OST_Doors", "OST_Windows", "OST_CurtainWallPanels",
                     "OST_CurtainWallMullions", "OST_GenericModel",
                     "OST_Cornices", "OST_Fascia", "OST_Gutter", "OST_RoofSoffit"),     # sweeps on walls + roofs
    "INTERIOR": ("OST_Furniture", "OST_FurnitureSystems", "OST_Casework", "OST_SpecialityEquipment",
                 "OST_StairsRailing", "OST_RailingHandRail", "OST_RailingTopRail", "OST_StairsRailingBaluster",
                 "OST_RailingSupport", "OST_RailingTermination"),
    "STRUCTURE": ("OST_StructuralColumns", "OST_StructuralFraming", "OST_StructuralFoundation",
                  "OST_StructuralTruss", "OST_EdgeSlab", "OST_StructuralStiffener", "OST_StructConnections",
                  "OST_StructConnectionPlates", "OST_StructConnectionBolts", "OST_StructConnectionAnchors",
                  "OST_StructConnectionWelds", "OST_StructConnectionShearStuds", "OST_StructConnectionProfiles",
                  "OST_Rebar", "OST_AreaRein", "OST_PathRein", "OST_FabricReinforcement", "OST_Coupler",
                  "OST_StructuralTendons"),
    "MEP - MECHANICAL": ("OST_DuctCurves", "OST_DuctFitting", "OST_DuctAccessory", "OST_FlexDuctCurves",
                         "OST_DuctTerminal", "OST_DuctInsulations", "OST_MechanicalEquipment",
                         "OST_FabricationDuctwork"),
    "MEP - ELECTRICAL": ("OST_CableTray", "OST_CableTrayFitting", "OST_Conduit", "OST_ConduitFitting",
                         "OST_ElectricalEquipment", "OST_ElectricalFixtures", "OST_LightingFixtures",
                         "OST_LightingDevices", "OST_DataDevices", "OST_FireAlarmDevices",
                         "OST_CommunicationDevices", "OST_SecurityDevices"),
    "MEP - PIPING": ("OST_PipeCurves", "OST_PipeFitting", "OST_PipeAccessory", "OST_FlexPipeCurves",
                     "OST_PipeInsulations", "OST_Sprinklers", "OST_PlumbingFixtures", "OST_PlumbingEquipment",
                     "OST_FabricationPipework"),
}

# Never listed: a solid that is not a built thing (room volume, mass), no solid at all, or a piece its
# parent holds already (Stairs geometry = its runs + landings + supports: twice = false clashes)
CATS_SKIP = ("OST_Rooms", "OST_Areas", "OST_MEPSpaces", "OST_HVAC_Zones", "OST_Mass", "OST_Lines",
             "OST_RvtLinks", "OST_Cameras", "OST_IOSModelGroups", "OST_VolumeOfInterest",
             "OST_StairsRuns", "OST_StairsLandings", "OST_StairsStringerCarriage")


# ---------------------------------------------------------------- helpers
def ids_of(bic_names):
    """BuiltInCategory names -> set of category numbers. A name this Revit version lacks is skipped."""
    return set(int(getattr(BuiltInCategory, name)) for name in bic_names if hasattr(BuiltInCategory, name))


IDS_SKIP = ids_of(CATS_SKIP)
GROUP_OF = dict((id_cat, group) for group, names in CATS_GROUP.items() for id_cat in ids_of(names))


def get_cat_name(cat):
    """Category name. A subcategory gets its parent in front: 'Supports' exists twice (Railings, Stairs)."""
    return u"{0}: {1}".format(cat.Parent.Name, cat.Name) if cat.Parent else cat.Name


def get_phase_of_view(view):
    """Phase number of a view. 0 = the view has no phase."""
    param = view.get_Parameter(BuiltInParameter.VIEW_PHASE)
    id_phase = param.AsElementId() if param else ElementId.InvalidElementId
    return bd.eid_int(id_phase) if bd.is_valid_eid(id_phase) else 0


def get_link_phase(doc, link, id_phase):
    """Phase (ElementId) of a linked model matching a phase of this model. None = no match, not filtered."""
    try:
        phase_map = doc.GetElement(link.GetTypeId()).GetPhaseMap()     # Manage Links > Phase Mapping
    except Exception:
        return None
    key = bd.to_eid(id_phase)
    return phase_map[key] if phase_map.ContainsKey(key) else None


def phase_filter(id_phase):
    """Passes what stands at the end of a phase: new + existing + elements without phases.
    Left out: demolished in it, temporary, built later (future), gone before (past)."""
    gone = [ElementOnPhaseStatus.Past, ElementOnPhaseStatus.Future,
            ElementOnPhaseStatus.Demolished, ElementOnPhaseStatus.Temporary]
    return ElementPhaseStatusFilter(id_phase, List[ElementOnPhaseStatus](gone), True)


def collect(doc, view_id, link=None, id_phase=0):
    """Instances in scope. view_id None = whole model. link = RevitLinkInstance: that linked model's elements.
    id_phase filters the whole model; a view already filters by its own phase."""
    if link is None:
        collector = FilteredElementCollector(doc, view_id) if view_id else FilteredElementCollector(doc)
    elif view_id and bd.revit_version(doc) >= 2024:
        collector = FilteredElementCollector(doc, view_id, link.Id)    # what the view shows of the link (2024+)
    else:
        collector = FilteredElementCollector(link.GetLinkDocument())   # before 2024 the view scope can't reach into links
    collector = collector.WhereElementIsNotElementType()

    if id_phase and not view_id:
        id_phase_src = get_link_phase(doc, link, id_phase) if link else bd.to_eid(id_phase)
        if id_phase_src is not None:
            collector = collector.WherePasses(phase_filter(id_phase_src))
    return collector


def get_links(doc, view_id):
    """Loaded Revit links in scope."""
    return [link for link in collect(doc, view_id).OfClass(RevitLinkInstance)
            if link.GetLinkDocument() is not None]


def get_solids(geometry, solids):
    """Collect the solids with volume, also from inside family instances."""
    for geo in geometry:
        if isinstance(geo, Solid):
            if geo.Faces.Size > 0 and geo.Volume > 1e-6:
                solids.append(geo)
        elif isinstance(geo, GeometryInstance):
            get_solids(geo.GetInstanceGeometry(), solids)


def has_solid(el, options):
    """True when the element has a solid with volume (what the viewer shows and the test uses)."""
    try:
        solids = []
        geometry = el.get_Geometry(options)
        if geometry:
            get_solids(geometry, solids)
        return bool(solids)
    except Exception:
        return False


def get_name(el, names):
    """'Family : Type' of an element. names = cache by type number (one cache per document)."""
    id_type = el.GetTypeId()
    key = bd.eid_int(id_type)
    if key not in names:
        names[key] = bd.type_name(el, with_family=True, fallback=None) if bd.is_valid_eid(id_type) else None
    return names[key] or bd.element_name(el)


def fine_options():
    """Geometry options. Fine detail: Coarse and Medium give pipes and beams as lines, no solids."""
    options = Options()
    options.DetailLevel = ViewDetailLevel.Fine
    return options


def zoom_on_box(uiview, view, pt_min, pt_max):
    """Zoom a view on a 3D box and step back a little. The box is measured on screen (8 corners):
    in a 3D view two opposite corners alone can land on the same screen point = zoom far too close."""
    right, up, direction = view.RightDirection, view.UpDirection, view.ViewDirection
    corners = [XYZ(x, y, z) for x in (pt_min.X, pt_max.X) for y in (pt_min.Y, pt_max.Y)
               for z in (pt_min.Z, pt_max.Z)]
    us = [corner.DotProduct(right) for corner in corners]
    vs = [corner.DotProduct(up) for corner in corners]
    depth = ((pt_min + pt_max) * 0.5).DotProduct(direction)
    uiview.ZoomAndCenterRectangle(right * min(us) + up * min(vs) + direction * depth,
                                  right * max(us) + up * max(vs) + direction * depth)
    uiview.Zoom(ZOOM_BACK)


def select_elements(uidoc, picked):
    """picked = [(element, link or None)]. Revit 2023+ selects elements inside a link, before that the link."""
    if bd.revit_version(uidoc.Document) >= 2023:
        refs = [Reference(el).CreateLinkReference(link) if link else Reference(el) for el, link in picked]
        uidoc.Selection.SetReferences(List[Reference](refs))
    else:
        bd.select_ids(uidoc, [link.Id if link else el.Id for el, link in picked])


def solid_override(doc, rgb):
    """View override: surface + cut of an element filled with one colour. None when the model has no solid fill."""
    solid = None
    for pattern in FilteredElementCollector(doc).OfClass(FillPatternElement):
        if pattern.GetFillPattern().IsSolidFill:
            solid = pattern
            break
    if solid is None:
        return None
    color = Color(rgb[0], rgb[1], rgb[2])
    ogs = OverrideGraphicSettings()
    ogs.SetSurfaceForegroundPatternId(solid.Id)
    ogs.SetSurfaceForegroundPatternColor(color)
    ogs.SetCutForegroundPatternId(solid.Id)
    ogs.SetCutForegroundPatternColor(color)
    return ogs


def create_clash_view(doc, id_phase):
    """New 3D view for one clash test: next free number + today, phase of the test, no template.
    Call it inside a transaction."""
    names = set(v.Name for v in FilteredElementCollector(doc).OfClass(View))
    nums = [int(m.group(1)) for m in (VIEW_NUM.match(name) for name in names) if m]
    n = max(nums) + 1 if nums else 1
    today = time.strftime("%Y.%m.%d")
    while VIEW_NAME.format(n, today) in names:
        n += 1
    types = [t for t in FilteredElementCollector(doc).OfClass(ViewFamilyType)
             if t.ViewFamily == ViewFamily.ThreeDimensional]
    if not types:
        raise Exception("This model has no 3D view type.")
    view = View3D.CreateIsometric(doc, types[0].Id)
    view.ViewTemplateId = ElementId.InvalidElementId    # a template would own the section box + visibility
    view.Name = VIEW_NAME.format(n, today)
    param = view.get_Parameter(BuiltInParameter.VIEW_PHASE)
    if id_phase and param and not param.IsReadOnly:     # same phase as the test, so the view shows what was tested
        param.Set(bd.to_eid(id_phase))
    return view


# ---------------------------------------------------------------- read the model
def scan_model(uiapp, use_view=False, id_phase=0):
    """Count the model elements in scope by category, links included. Fast: geometry is read only for
    a few elements of an unknown category (SOLID_TRIES), to drop categories without solids.
    use_view False = whole model at phase id_phase (0 = phase of the active view, else the last phase).
    use_view True  = what the active view shows, at the view's own phase.
    Returns (doc, view_id, id_phase, 'init' message for the page). In the message, 'counts' of a category
    = one number per model (0 = this model, then the links), so the page can count without a new scan."""
    uidoc = uiapp.ActiveUIDocument
    if uidoc is None or uidoc.Document.IsFamilyDocument:
        raise Exception("Open a project model in Revit first.")
    doc = uidoc.Document
    view = doc.ActiveView
    can_view = isinstance(view, (View3D, ViewPlan, ViewSection)) and not view.IsTemplate
    phases = [{"id": bd.eid_int(phase.Id), "name": phase.Name} for phase in doc.Phases]
    id_phase_view = get_phase_of_view(view)

    if use_view and can_view:
        view_id, id_phase = view.Id, id_phase_view
        scope = u'View "{0}"'.format(view.Name)
        if isinstance(view, View3D) and view.IsSectionBoxActive:
            scope += u", section box"
        if view.IsTemporaryHideIsolateActive():
            scope += u", isolated"
    else:
        use_view, view_id = False, None
        if id_phase not in [phase["id"] for phase in phases]:
            id_phase = id_phase_view or (phases[-1]["id"] if phases else 0)
        scope = u"Whole model"
    scope += u"".join(u', phase "{0}"'.format(phase["name"]) for phase in phases if phase["id"] == id_phase)

    links = get_links(doc, view_id)
    sources = [None] + links                    # row 0 = this model
    options = fine_options()
    counts = {}                                 # category -> [name, has solids, elements tested, count per source]
    for k, link in enumerate(sources):
        for el in collect(doc, view_id, link, id_phase):
            cat = el.Category
            if cat is None or cat.CategoryType != CategoryType.Model or el.ViewSpecific:
                continue
            id_cat = bd.eid_int(cat.Id)
            if id_cat in IDS_SKIP:
                continue
            if id_cat not in counts:            # in a group = a built thing for sure
                counts[id_cat] = [get_cat_name(cat), id_cat in GROUP_OF, 0, [0] * len(sources)]
            count = counts[id_cat]
            count[3][k] += 1
            if not count[1] and count[2] < SOLID_TRIES:     # unknown category: listed only with real geometry
                count[2] += 1
                count[1] = has_solid(el, options)

    # No solid = centre lines, sketch lines, materials... nothing to show, nothing to clash
    cats = [{"id": id_cat, "name": name, "counts": per_source, "group": GROUP_OF.get(id_cat, "OTHERS")}
            for id_cat, (name, solid, tested, per_source) in counts.items() if solid]
    cats.sort(key=lambda c: c["name"])
    links = [{"id": bd.eid_int(link.Id), "name": link.GetLinkDocument().Title, "title": bd.element_name(link)}
             for link in links]
    return doc, view_id, id_phase, {"type": "init", "doc": doc.Title, "scope": scope, "cats": cats,
                                    "links": links, "use_view": use_view, "can_view": can_view,
                                    "view": view.Name, "phases": phases, "phase": id_phase}


def read_geometry(doc, view_id, ids_cat, id_phase, ids_link, use_main, progress):
    """Triangulate the solids of every element in the picked categories: this model (use_main) and the
    picked links (ids_link = link instance numbers). progress(done, total) runs 10x a second and
    returns False to cancel. Returns None when cancelled, else a dict:
        pos    flat floats, xyz in feet minus 'origin' (float32 stays precise far from 0,0,0)
        idx    flat ints, 3 per triangle, counted from the first vertex of its element
        els    one row per element: [id, category index, vertex start, vertex count,
                                     index start, index count, name, link index]
        links  one row per document: {'id': link instance id, 'name': model title}. Row 0 = this model."""
    if view_id and doc.GetElement(view_id) is None:
        raise Exception("The view of this scope was deleted. Press RESCAN.")

    options = fine_options()
    filter_cats = ElementMulticategoryFilter(List[ElementId]([bd.to_eid(i) for i in ids_cat]))

    sources = [(None, None)] + [(link, link.GetTotalTransform()) for link in get_links(doc, view_id)
                                if bd.eid_int(link.Id) in ids_link]
    links = [{"id": bd.eid_int(link.Id) if link else 0, "name": link.GetLinkDocument().Title if link else u""}
             for link, tf in sources]
    elements = []                               # (element, index in sources)
    for k, (link, tf) in enumerate(sources):
        if k == 0 and not use_main:             # main model unchecked: row 0 stays, no elements
            continue
        elements += [(el, k) for el in collect(doc, view_id, link, id_phase).WherePasses(filter_cats)
                     if not el.ViewSpecific]

    pos, idx, els, cats = [], [], [], []
    names = [{} for source in sources]          # type-name cache per document, ids repeat across models
    index_of_cat = {}
    origin = [None]
    n_failed = 0
    t_next = 0
    for n, (el, k) in enumerate(elements):
        if time.time() >= t_next:
            t_next = time.time() + 0.1
            if not progress(n, len(elements)):  # False = CANCEL pressed in the window
                return None

        v_start, i_start = len(pos) // 3, len(idx)
        try:
            solids = []
            geometry = el.get_Geometry(options)
            tf = sources[k][1]
            if geometry and tf and not tf.IsIdentity:   # link geometry -> this model's coordinates
                geometry = geometry.GetTransformed(tf)
            if geometry:
                get_solids(geometry, solids)
            for solid in solids:
                for face in solid.Faces:
                    mesh = face.Triangulate(MESH_LOD)
                    if mesh is None:
                        continue
                    base = len(pos) // 3 - v_start
                    for pt in mesh.Vertices:
                        if origin[0] is None:
                            origin[0] = [round(pt.X), round(pt.Y), round(pt.Z)]
                        o = origin[0]
                        pos.extend((pt.X - o[0], pt.Y - o[1], pt.Z - o[2]))
                    for i in range(mesh.NumTriangles):
                        triangle = mesh.get_Triangle(i)
                        idx.extend((base + int(triangle.get_Index(0)),
                                    base + int(triangle.get_Index(1)),
                                    base + int(triangle.get_Index(2))))
            name = get_name(el, names[k])
        except Exception:                       # one broken element must not end the run
            n_failed += 1
            del pos[v_start * 3:]
            del idx[i_start:]
            continue

        if len(idx) == i_start:                 # no solid: curtain wall host, model text...
            continue
        id_cat = bd.eid_int(el.Category.Id)
        if id_cat not in index_of_cat:
            index_of_cat[id_cat] = len(cats)
            cats.append({"id": id_cat, "name": get_cat_name(el.Category), "group": GROUP_OF.get(id_cat, "OTHERS")})
        els.append([bd.eid_int(el.Id), index_of_cat[id_cat],
                    v_start, len(pos) // 3 - v_start, i_start, len(idx) - i_start, name, k])

    return {"pos": pos, "idx": idx, "els": els, "cats": cats, "links": links,
            "origin": origin[0] or [0, 0, 0], "failed": n_failed}


def write_model(model, doc_title, scope):
    """Write the geometry as two files in DIR_DATA and return their names (bin, json).
    .bin  = float32 positions, then int32 indices: the viewer reads both as typed arrays, no parsing.
    .json = everything else (elements, categories, origin)."""
    for name in os.listdir(DIR_DATA):           # the old model is replaced
        if name.startswith("model_"):
            try:
                os.remove(os.path.join(DIR_DATA, name))
            except Exception:
                logger.debug("Could not delete the old model file {0}".format(name))

    stamp = int(time.time())                    # new name every load: WebView2 never serves a cached file
    name_bin = "model_{0}.bin".format(stamp)
    name_js = "model_{0}.json".format(stamp)

    arr_pos = Array[Single](model["pos"])
    arr_idx = Array[Int32](model["idx"])
    data = Array.CreateInstance(Byte, (arr_pos.Length + arr_idx.Length) * 4)
    Buffer.BlockCopy(arr_pos, 0, data, 0, arr_pos.Length * 4)
    Buffer.BlockCopy(arr_idx, 0, data, arr_pos.Length * 4, arr_idx.Length * 4)
    File.WriteAllBytes(os.path.join(DIR_DATA, name_bin), data)

    meta = {"doc": doc_title, "scope": scope, "origin": model["origin"], "failed": model["failed"],
            "n_vert": arr_pos.Length // 3, "n_idx": arr_idx.Length, "cats": model["cats"],
            "links": model["links"], "els": model["els"]}
    File.WriteAllText(os.path.join(DIR_DATA, name_js), json.dumps(meta, ensure_ascii=False), UTF8Encoding(False))
    return name_bin, name_js


# ---------------------------------------------------------------- external event
class ClashEventHandler(IExternalEventHandler):
    """Runs queued work inside a valid Revit API context.

    Once the script has returned, a page message is just a callback on Revit's UI thread with no API
    context, so Transactions are illegal there. Raise() hands the work to Revit, which calls Execute()
    when it is idle. A queue, not a single slot: two quick clicks are two pieces of work, and Revit may
    fold several Raise() calls into one Execute()."""

    def __init__(self, on_error):
        self.queue = []
        self.on_error = on_error

    def enqueue(self, action):
        self.queue.append(action)

    def Execute(self, uiapp):
        pending, self.queue = self.queue, []
        for action in pending:
            try:
                action(uiapp)
            except Exception as ex:
                self.on_error(ex)

    def GetName(self):
        return "B95 Clash Detective"


# ---------------------------------------------------------------- the tool
class ClashDetective(object):
    """The window (ui.xaml) with one WebView2 inside. The UI itself is web/index.html."""

    def __init__(self, doc, view_id, id_phase, msg_init, webview_types):
        self.WebView2, self.CreationProperties, self.AccessKind, self.DrawingColor = webview_types
        self.doc = doc
        self.view_id = view_id                  # scope: None = whole model
        self.id_phase = id_phase                # scope: phase of the whole model
        self.msg_init = msg_init
        self.web = None
        self.boxes_before = {}                  # view number -> section box before Show changed it (None = was off)
        self.ids_isolated = set()               # view numbers that Show isolated
        self.ids_colored = {}                   # view number -> element numbers Show coloured (reset by the next Show)
        self.cancel_load = False                # CANCEL pressed while Load reads geometry
        self.clash_view = None                  # (test number, view number) of the 3D view Show uses
        self.actions = {"scan": self.do_scan, "load": self.do_load, "show": self.do_show, "select": self.do_select}

        self.handler = ClashEventHandler(self.on_action_error)
        self.event = ExternalEvent.Create(self.handler)

        self.window = bd.load_window(__file__)
        self.host = self.window.FindName("WebHost")
        try:                                    # float above Revit instead of falling behind it
            WindowInteropHelper(self.window).Owner = Process.GetCurrentProcess().MainWindowHandle
        except Exception:
            logger.debug("Could not set Revit as the owner window.")
        self.window.Closed += EventHandler(self.on_closed)
        # After Show: a WebView2 made before it keeps the pre-centring size / DPI until the window is dragged
        self.window.ContentRendered += EventHandler(self.on_rendered)

    def show(self):
        self.window.Show()                      # modeless: nothing after this, Revit stays free

    def queue(self, action):
        """Hand a piece of Revit work to Revit. It runs as soon as Revit is idle."""
        self.handler.enqueue(action)
        self.event.Raise()

    def post(self, msg):
        """Send a message to the page."""
        if self.web is not None and self.web.CoreWebView2 is not None:
            self.web.CoreWebView2.PostWebMessageAsJson(json.dumps(msg, ensure_ascii=False))

    def on_action_error(self, ex):
        logger.debug("Clash Detective: {0}".format(ex))
        self.post({"type": "error", "text": u"{0}".format(ex)})

    # ------------------------------------------------------------ web events
    def on_rendered(self, sender, args):
        if self.web is not None:                # ContentRendered can fire again
            return
        if not os.path.exists(DIR_DATA):
            os.makedirs(DIR_DATA)
        props = self.CreationProperties()
        props.UserDataFolder = os.path.join(DIR_DATA, "webview2")     # default = next to Revit.exe, not writable
        self.web = self.WebView2()
        self.web.CreationProperties = props
        self.web.DefaultBackgroundColor = self.DrawingColor.FromArgb(22, 22, 22)   # no white flash before the page paints
        self.web.CoreWebView2InitializationCompleted += self.on_web_ready
        self.host.Children.Add(self.web)
        self.web.EnsureCoreWebView2Async(None)

    def on_web_ready(self, sender, args):
        if not args.IsSuccess:
            bd.alert(u"The 3D viewer could not start. Check that the Microsoft Edge WebView2 Runtime is installed.",
                     TOOL, details=u"{0}".format(args.InitializationException.Message))
            self.window.Close()
            return
        core = self.web.CoreWebView2
        core.SetVirtualHostNameToFolderMapping(HOST_APP, PATH_SCRIPT, self.AccessKind.Allow)
        core.SetVirtualHostNameToFolderMapping(HOST_DATA, DIR_DATA, self.AccessKind.Allow)
        core.WebMessageReceived += self.on_web_message
        core.Navigate("https://{0}/web/index.html".format(HOST_APP))

    def on_web_message(self, sender, args):
        msg = json.loads(args.TryGetWebMessageAsString())
        kind = msg.get("type")
        if kind == "ready":
            self.post(self.msg_init)
        elif kind == "cancel":                  # Load runs right now: read_geometry stops at its next progress call
            self.cancel_load = True
        elif kind in self.actions:
            action = self.actions[kind]
            self.queue(lambda uiapp, a=action, m=msg: a(uiapp, m))

    def on_closed(self, sender, args):
        self.cancel_load = True                 # closed during Load: stop reading
        bd_ui.set_session(SESSION_KEY, None)
        try:
            self.event.Dispose()
        except Exception:
            logger.debug("ExternalEvent was already disposed.")
        if self.web is not None:
            try:
                self.web.Dispose()
            except Exception:
                logger.debug("WebView2 was already disposed.")
            self.web = None

    # ------------------------------------------------------------ Revit actions (inside the API context)
    def restore_view(self, view):
        """Undo what Show did to a view: isolate off, section box as it was."""
        id_view = bd.eid_int(view.Id)
        t = Transaction(self.doc, "Clash Detective - Reset View")
        t.Start()
        try:
            if view.IsTemporaryHideIsolateActive():
                view.DisableTemporaryViewMode(TemporaryViewMode.TemporaryHideIsolate)
            if id_view in self.boxes_before:
                box = self.boxes_before[id_view]
                if box is None:
                    view.IsSectionBoxActive = False
                else:
                    view.SetSectionBox(box)
            t.Commit()
        except Exception:
            t.RollBack()
            raise
        self.boxes_before.pop(id_view, None)
        self.ids_isolated.discard(id_view)

    def restore_shown(self):
        """The scope can be what a view shows: put back every view Show boxed or isolated before reading it."""
        if not self.doc.IsValidObject:
            return
        for id_view in self.ids_isolated | set(self.boxes_before):
            view = self.doc.GetElement(bd.to_eid(id_view))
            if view is not None:
                self.restore_view(view)

    def do_scan(self, uiapp, msg):
        self.restore_shown()
        self.doc, self.view_id, self.id_phase, self.msg_init = scan_model(
            uiapp, bool(msg.get("view")), int(msg.get("phase") or 0))
        self.post(self.msg_init)

    def do_load(self, uiapp, msg):
        if not self.doc.IsValidObject:
            raise Exception("The model was closed. Press RESCAN.")
        ids_cat = set(int(i) for i in msg["cats"])
        ids_link = set(int(i) for i in msg["links"])
        use_main = bool(msg.get("main", True))
        if not ids_cat:
            raise Exception("Check at least one category.")
        if not use_main and not ids_link:
            raise Exception("Check at least one model.")
        self.restore_shown()

        self.cancel_load = False
        model = read_geometry(self.doc, self.view_id, ids_cat, self.id_phase, ids_link, use_main,
                              self.load_progress)
        if model is None:
            self.post({"type": "cancelled"})
            return
        if not model["els"]:
            raise Exception("No solid geometry in the checked categories.")

        scope = self.msg_init["scope"]
        if len(model["links"]) > 1:             # row 0 = this model
            scope += u" + {0}".format(bd.plural(len(model["links"]) - 1, u"link"))
        if not use_main:
            scope += u" (links only)"
        name_bin, name_js = write_model(model, self.msg_init["doc"], scope)
        self.post({"type": "model",
                   "bin": "https://{0}/{1}".format(HOST_DATA, name_bin),
                   "meta": "https://{0}/{1}".format(HOST_DATA, name_js)})
        self.grow()

    def load_progress(self, done, total):
        """Load progress to the page's bar. Returns False after CANCEL. This runs in the Revit API
        context, so the window is frozen: one short pump of its messages delivers the message,
        repaints and lets a CANCEL click in."""
        self.post({"type": "progress", "done": done, "total": total})
        self.window.Dispatcher.Invoke(Action(lambda: None), DispatcherPriority.Background)
        return not self.cancel_load

    def grow(self):
        """First model: the small start window becomes the viewer window. Same centre, kept on its screen."""
        w_ = self.window
        if w_.MinWidth == SIZE_MIN[0]:          # grown before
            return
        if w_.WindowState != WindowState.Normal:
            w_.MinWidth, w_.MinHeight = SIZE_MIN
            return
        scale = PresentationSource.FromVisual(w_).CompositionTarget.TransformToDevice.M11   # pixels per WPF unit
        area = Screen.FromHandle(WindowInteropHelper(w_).Handle).WorkingArea                # pixels
        width = max(w_.Width, min(SIZE_FULL[0], area.Width / scale))
        height = max(w_.Height, min(SIZE_FULL[1], area.Height / scale))
        left = w_.Left - (width - w_.Width) / 2
        top = w_.Top - (height - w_.Height) / 2
        w_.MinWidth, w_.MinHeight = SIZE_MIN    # after the math: a new minimum resizes the window at once
        w_.Left = max(area.Left / scale, min(left, area.Right / scale - width))
        w_.Top = max(area.Top / scale, min(top, area.Bottom / scale - height))
        w_.Width, w_.Height = width, height

    def get_uidoc(self, uiapp):
        """The UIDocument of the tested model. It has to be the active one."""
        uidoc = uiapp.ActiveUIDocument
        if uidoc is None or not self.doc.IsValidObject or not uidoc.Document.Equals(self.doc):
            raise Exception(u'Make "{0}" the active model in Revit first.'.format(self.msg_init["doc"]))
        return uidoc

    def get_clash_view(self, uidoc, test):
        """The 3D view of clash test 'test'. The first Show of a test (or after its view was deleted)
        makes a new one. Made the active view."""
        view = None
        if self.clash_view and self.clash_view[0] == test:
            view = self.doc.GetElement(bd.to_eid(self.clash_view[1]))
        if view is None:
            t = Transaction(self.doc, "Clash Detective - New 3D View")
            t.Start()
            try:
                view = create_clash_view(self.doc, self.id_phase)
                t.Commit()
            except Exception:
                t.RollBack()
                raise
            self.clash_view = (test, bd.eid_int(view.Id))
        if uidoc.ActiveView.Id != view.Id:
            uidoc.ActiveView = view             # never inside a transaction: Revit refuses a view change there
        return view

    def get_pair(self, msg):
        """The clash pair of msg 'a' + 'b' ([id, link id]) as (element, link or None).
        Returns (picked = the pair, selected = what Revit selects: only 'pick' 'a' / 'b' when set)."""
        picked, selected = [], []
        for key in ("a", "b"):
            id_el, id_link = msg[key]
            link, doc_src = None, self.doc
            if id_link:                         # element of a linked model
                link = self.doc.GetElement(bd.to_eid(id_link))
                doc_src = link.GetLinkDocument() if link else None
            el = doc_src.GetElement(bd.to_eid(id_el)) if doc_src else None
            if el is not None:
                picked.append((el, link))
                if msg.get("pick") in (None, key):
                    selected.append((el, link))
        if not picked:
            raise Exception("Both elements are gone from the model. Reload the geometry.")
        return picked, selected

    def do_select(self, uiapp, msg):
        """Element line clicked (clash list or card): select it in Revit. The view is left alone."""
        uidoc = self.get_uidoc(uiapp)
        select_elements(uidoc, self.get_pair(msg)[1])

    def do_show(self, uiapp, msg):
        """Select both elements (or only the picked one) and zoom this test's 3D view on the clash.
        Section box around the clash, always. Optional: isolate the pair, colour it (A red, B green)."""
        uidoc = self.get_uidoc(uiapp)
        view = self.get_clash_view(uidoc, msg.get("test"))
        picked, selected = self.get_pair(msg)
        select_elements(uidoc, selected)

        id_view = bd.eid_int(view.Id)
        pt_min = XYZ(*msg["min"])               # final box from the page: clash + 1000 mm, or the viewer's box
        pt_max = XYZ(*msg["max"])
        do_iso = msg.get("isolate") and view.CanUseTemporaryVisibilityModes()
        do_box = isinstance(view, View3D)
        shown = [link if link else el for el, link in picked]      # a view draws the link, never one element in it
        hidden = [e for e in shown if e.IsHidden(view) or view.GetCategoryHidden(e.Category.Id)]
        colored = []                            # (element, override). Inside a link: no per-element override
        if msg.get("color"):
            for key in ("a", "b"):
                id_el, id_link = msg[key]
                el = None if id_link else self.doc.GetElement(bd.to_eid(id_el))
                ogs = solid_override(self.doc, COLORS_SHOW[key]) if el is not None else None
                if ogs is not None:
                    colored.append((el, ogs))
        in_link = msg.get("color") and any(msg[key][1] for key in ("a", "b"))
        ids_uncolor = self.ids_colored.get(id_view, [])             # the last Show's colours go off first
        iso_old = id_view in self.ids_isolated and view.IsTemporaryHideIsolateActive()

        # One transaction: old isolate off + new isolate on together. Two commits = Revit draws only the "off"
        refused = False
        if do_iso or do_box or colored or ids_uncolor or iso_old:
            t = Transaction(self.doc, "Clash Detective - Show Clash")
            t.Start()
            try:
                for id_el in ids_uncolor:
                    if self.doc.GetElement(bd.to_eid(id_el)) is not None:
                        view.SetElementOverrides(bd.to_eid(id_el), OverrideGraphicSettings())
                for el, ogs in colored:
                    view.SetElementOverrides(el.Id, ogs)
                if (do_iso or iso_old) and view.IsTemporaryHideIsolateActive():
                    view.DisableTemporaryViewMode(TemporaryViewMode.TemporaryHideIsolate)
                    self.ids_isolated.discard(id_view)
                if do_iso and not hidden:       # isolating a hidden element leaves an empty view
                    view.IsolateElementsTemporary(List[ElementId]([e.Id for e in shown]))
                    self.ids_isolated.add(id_view)
                if do_box:
                    if id_view not in self.boxes_before:            # restore_view puts this back
                        self.boxes_before[id_view] = view.GetSectionBox() if view.IsSectionBoxActive else None
                    box = BoundingBoxXYZ()
                    box.Min = pt_min
                    box.Max = pt_max
                    view.SetSectionBox(box)
                t.Commit()
                self.ids_colored[id_view] = [bd.eid_int(el.Id) for el, ogs in colored]
            except Exception:                   # locked 3D view, a template owns the box...
                t.RollBack()
                refused = True

        uidoc.RefreshActiveView()               # draw the new isolate + box before zooming on them
        for uiview in uidoc.GetOpenUIViews():
            if uiview.ViewId == view.Id:
                zoom_on_box(uiview, view, pt_min, pt_max)
        if refused:
            raise Exception("Revit refused isolate / section box / colours in this view. Zoomed without them.")
        if hidden and do_iso:
            raise Exception("An element of this clash (or its link) is hidden in this view. Not isolated.")
        if in_link:
            raise Exception("Elements inside a Revit link can't be coloured in this view. "
                            "Only the host model element got its colour.")


# ---------------------------------------------------------------- start
def load_webview():
    """WebView2 ships with pyRevit (its bin folder). Returns the types the window needs, or None."""
    try:
        clr.AddReference("Microsoft.Web.WebView2.Wpf")
        clr.AddReference("Microsoft.Web.WebView2.Core")
        # System.Drawing.Color lives in another assembly since .NET 8 (Revit 2025)
        if bd.revit_version(__revit__) >= 2025:
            clr.AddReference("System.Drawing.Primitives")
        else:
            clr.AddReference("System.Drawing")
        from Microsoft.Web.WebView2.Wpf import WebView2, CoreWebView2CreationProperties
        from Microsoft.Web.WebView2.Core import CoreWebView2HostResourceAccessKind
        from System.Drawing import Color as DrawingColor
        return WebView2, CoreWebView2CreationProperties, CoreWebView2HostResourceAccessKind, DrawingColor
    except Exception as ex:
        logger.debug("WebView2 not available: {0}".format(ex))
        return None


def run():
    # A second press brings the open window forward instead of opening another one
    session = bd_ui.get_session(SESSION_KEY)
    if session:
        existing = session.get("window")
        if existing is not None and existing.IsVisible:
            existing.WindowState = WindowState.Normal
            existing.Activate()
            return

    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        bd.alert(u"Open a project model first.", TOOL)
        return
    if uidoc.Document.IsFamilyDocument:
        bd.alert(u"Clash Detective works in project models, not in the Family Editor.", TOOL)
        return

    webview_types = load_webview()
    if webview_types is None:
        bd.alert(u"This pyRevit version has no WebView2, which the 3D viewer needs. "
                 u"Update pyRevit to use Clash Detective.", TOOL)
        return

    doc, view_id, id_phase, msg_init = scan_model(__revit__)
    if not msg_init["cats"]:
        bd.alert(u"No model elements found in this scope: {0}.".format(msg_init["scope"]), TOOL)
        return

    tool = ClashDetective(doc, view_id, id_phase, msg_init, webview_types)
    # Parked where it outlives this script's scope: the strong reference that keeps the
    # ExternalEvent alive while the window is open, and what a second press finds
    bd_ui.set_session(SESSION_KEY, {"window": tool.window, "tool": tool,
                                    "handler": tool.handler, "event": tool.event})
    tool.show()


run()
