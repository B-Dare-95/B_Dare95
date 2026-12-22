# -*- coding: utf-8 -*-
__doc__ = """__________________________________________________
Description:

Builds Revit schedules for several categories in one window. Pick a category, set up its fields and their order, filter rules, sorting and grouping, itemizing and totals, and save it. Every saved schedule is kept in the list on the right for next time, and all the checked ones are created at once.
The preview shows the real schedule Revit will make. Elements in linked models can be included per schedule.
__________________________________________________
How-to:

-> Click on the button
-> Click a category on the left to set up a new schedule for it
-> The list has every category Revit can schedule; check "Only categories in this
   model" under it to hide the ones with no elements
-> Fields: add, remove and order the columns; the sum button adds totals to a number column
-> "Fields from" switches to related fields, like the From Room and To Room of doors;
   RVT Links is there while "Include elements in linked models" is checked
-> Filter: keep only the elements that pass your rules on the scheduled fields
-> Sorting / grouping: sort levels with headers, footers and blank lines, itemize on or off, grand totals
-> Click Save schedule: it goes to the Saved schedules list on the right
-> In that list, click a schedule to edit it, move it up or down, or remove it
-> Save new schedule keeps the open schedule as it was and saves your changes as another one
-> Check the ones to make, click Create schedules and confirm
__________________________________________________
Author: Mohamed Bedair"""

import json
import re

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import EventHandler, Enum, Guid
from System.Windows import (RoutedEventHandler, Thickness, CornerRadius,
                            TextTrimming, TextWrapping, VerticalAlignment, Visibility, FontWeights)
from System.Windows.Controls import (Border, CheckBox, ComboBox, ComboBoxItem,
                                     DockPanel, Dock, StackPanel, TextBlock,
                                     Orientation, Button, TextChangedEventHandler,
                                     SelectionChangedEventHandler)
from System.Windows.Controls.Primitives import ToggleButton
from System.Windows.Input import MouseButtonEventHandler
from System.Windows.Media import SolidColorBrush, ColorConverter, Brushes
from System.Windows.Threading import Dispatcher, DispatcherFrame
from System.Windows.Interop import WindowInteropHelper

from Autodesk.Revit.DB import (Category, FilteredElementCollector, BuiltInParameter,
                               StorageType, Transaction, ViewSchedule,
                               ScheduleFieldType, ScheduleFieldDisplayType,
                               ScheduleFilter, ScheduleFilterType,
                               ScheduleSortGroupField, ScheduleSortOrder,
                               SectionType, SpecTypeId, UnitUtils)
from Autodesk.Revit.UI import TaskDialog, TaskDialogCommonButtons

from pyrevit import revit, script

from bd_combo_search import enable_combo_search
import bd_core as bd

doc = revit.doc
uidoc = revit.uidoc
cfg = script.get_config()

TITLE = "Schedule Builder"
MAX_SORTS = 4
MAX_FILTERS = 8
MAX_SAMPLE = 3000       # elements read for value lists and number detection
MAX_VALUES = 300        # values offered in a filter's value list
MAX_PREVIEW_ROWS = 150

# shown name -> ScheduleFilterType member
OPERATORS = [
    (u"equals", "Equal"),
    (u"does not equal", "NotEqual"),
    (u"is greater than", "GreaterThan"),
    (u"is greater than or equal to", "GreaterThanOrEqual"),
    (u"is less than", "LessThan"),
    (u"is less than or equal to", "LessThanOrEqual"),
    (u"contains", "Contains"),
    (u"does not contain", "NotContains"),
    (u"begins with", "BeginsWith"),
    (u"does not begin with", "NotBeginsWith"),
    (u"ends with", "EndsWith"),
    (u"does not end with", "NotEndsWith"),
    (u"has a value", "HasValue"),
    (u"has no value", "HasNoValue"),
]
NO_VALUE_OPS = (u"has a value", u"has no value")
# ScheduleFieldType member -> where the field comes from. Types not listed are
# the category's own fields (instance, type, count...).
OWN = u"own"
UNRELATED = u"unrelated"    # shared parameters of other categories: never listed
SOURCES = {
    "FromRoom": u"From Room", "ToRoom": u"To Room", "Room": u"Room", "Space": u"Space",
    "ProjectInfo": u"Project Information",
    "RevitLinkInstance": u"RVT Links", "RevitLinkType": u"RVT Links",
    "Material": u"Material", "MaterialQuantity": u"Material",
    "StructuralMaterial": u"Structural Material",
    "Analytical": u"Analytical",
    "PhysicalType": u"Physical Element", "PhysicalInstance": u"Physical Element",
}
DEFAULT_FIELDS = (u"Level", u"Family", u"Type", u"Count")
DEFAULT_SORTS = (u"Level", u"Family", u"Type")

BG, CARD, SURFACE, MUTED = "#161616", "#262626", "#393939", "#525252"
TEXT, SUB, HINT, ACCENT = "#F4F4F4", "#A8A8A8", "#6F6F6F", "#F1C21B"
ERROR, OK_GREEN = "#FA4D56", "#A7F0BA"


# ---------------------------------------------------------------- helpers
id_val = bd.eid_int




_brushes = {}


def brush(color):
    """bd.brush, made once per colour: the lists ask for hundreds of them."""
    if color not in _brushes:
        b = bd.brush(color)
        b.Freeze()
        _brushes[color] = b
    return _brushes[color]


DARK_TEXT = SolidColorBrush(ColorConverter.ConvertFromString("#141414"))


def natural_key(text):
    return [(0, int(t), u"") if t.isdigit() else (1, 0, t.lower())
            for t in re.split(r"(\d+)", u"{}".format(text)) if t]


def is_yes_no(p):
    try:
        from Autodesk.Revit.DB import SpecTypeId
        return p.Definition.GetDataType() == SpecTypeId.Boolean.YesNo
    except Exception:
        return False


# ------------------------------------------------------------- categories
def collect_categories():
    """{cat id int: {...}} of every category Revit can schedule, with the
    number of elements this model holds of each (0 = none)."""
    counts, ids = {}, {}
    for cid in ViewSchedule.GetValidCategoriesForSchedule():
        ids[id_val(cid)] = cid
    for e in FilteredElementCollector(doc).WhereElementIsNotElementType():
        c = e.Category
        if c is None:
            continue
        k = id_val(c.Id)
        counts[k] = counts.get(k, 0) + 1
        if k not in ids and c.Parent is None:
            try:
                if ViewSchedule.IsValidCategoryForSchedule(c.Id):
                    ids[k] = c.Id
            except Exception:
                pass
    out, used = {}, set()
    for k in sorted(ids, reverse=True):
        try:
            c = Category.GetCategory(doc, ids[k])
            name = c.Name
            if c.Parent is not None:        # "Stairs - Runs", "Railings - Supports"
                name = u"{} - {}".format(c.Parent.Name, name)
        except Exception:
            continue
        if not name:
            continue
        # setups are saved by category name, so two categories can't share one
        name = unique_name(name, used)
        out[k] = {"key": k, "name": name, "cat_id": ids[k], "count": counts.get(k, 0),
                  "fields": None, "error": None, "elements": None, "info": {},
                  "specs": {}, "numeric": {},
                  "sources": [OWN], "link_sources": [OWN]}
    return out


def field_key(sf):
    return (int(sf.FieldType), int(id_val(sf.ParameterId)))


_bindings = [None]


def bound_categories():
    """{project parameter id: set of the category ids it is assigned to}."""
    if _bindings[0] is None:
        out = {}
        it = doc.ParameterBindings.ForwardIterator()
        while it.MoveNext():
            try:
                out[int(id_val(it.Key.Id))] = set(id_val(c.Id) for c in it.Current.Categories)
            except Exception:
                continue
        _bindings[0] = out
    return _bindings[0]


def carried_params(cat):
    """Ids of the project and shared parameters found on the category's own
    elements and types (families can bring shared ones with no project
    assignment). One element per type is enough."""
    found, seen = set(), set()

    def read(e):
        for p in e.Parameters:
            pid = int(id_val(p.Id))
            if pid > 0:
                found.add(pid)

    for e in category_elements(cat):
        tid = id_val(e.GetTypeId())
        if tid not in seen:
            seen.add(tid)
            read(e)
    for e in FilteredElementCollector(doc).OfCategoryId(cat["cat_id"]) \
            .WhereElementIsElementType():
        read(e)
    return found


def field_spec(definition, sf):
    """Storage, unit and number type of a field as Revit defines it - for
    categories with no elements to read them from. None when unknown."""
    try:
        f = definition.AddField(sf)
        info = {"storage": None, "unit": None, "numeric": f.CanTotal(), "values": {}}
    except Exception:
        return None
    try:
        spec = f.GetSpecTypeId()
        if UnitUtils.IsMeasurableSpec(spec):
            info["storage"] = StorageType.Double
            info["unit"] = doc.GetUnits().GetFormatOptions(spec).GetUnitTypeId()
        elif spec == SpecTypeId.Boolean.YesNo:
            info.update({"storage": StorageType.Integer, "numeric": False,
                         "values": {u"Yes": 1, u"No": 0}})
        elif spec == SpecTypeId.Int.Integer:
            info["storage"] = StorageType.Integer
        elif spec == SpecTypeId.String.Text:
            info["storage"] = StorageType.String
    except Exception:
        pass                    # older Revit: the totals button still works
    return info


def load_fields(cat):
    """Read the category's schedulable fields through a throwaway schedule."""
    if cat["fields"] is not None or cat["error"]:
        return
    t = Transaction(doc, "Read schedulable fields")
    t.Start()
    try:
        sched = ViewSchedule.CreateSchedule(doc, cat["cat_id"])
        fields, names = [], {}
        count_key = (int(ScheduleFieldType.Count), -1)
        has_count = False
        bound, carried = bound_categories(), None
        found = [(sf, False) for sf in sched.Definition.GetSchedulableFields()]
        plain = set(field_key(sf) for sf, _only in found)
        try:
            # some fields (the RVT Links group) exist only with links included
            sched.Definition.IncludeLinkedFiles = True
            found += [(sf, True) for sf in sched.Definition.GetSchedulableFields()
                      if field_key(sf) not in plain]
            sched.Definition.IncludeLinkedFiles = False
        except Exception:
            pass                # this category can't include links
        for sf, links_only in found:
            ft = sf.FieldType
            name = sf.GetName(doc)
            k = field_key(sf)
            if ft == ScheduleFieldType.Count:
                has_count = True
                count_key = k
            source = SOURCES.get(ft.ToString(), OWN)
            if source == OWN and k[1] > 0 and cat["key"] not in bound.get(k[1], ()):
                # Revit offers every shared parameter in the model to every
                # category: keep it only if this category really has it
                if carried is None:
                    carried = carried_params(cat)
                if k[1] not in carried:
                    source = UNRELATED
            label = name
            if source not in (OWN, UNRELATED) and \
                    not name.lower().startswith(source.lower().rstrip("s")):    # "RVT Link: Name"
                label = u"{}: {}".format(source, name)
            fields.append({"key": k, "name": name, "label": label, "source": source,
                           "links_only": links_only,
                           "is_type": ft == ScheduleFieldType.ElementType,
                           "is_count": ft == ScheduleFieldType.Count,
                           "readable": ft in (ScheduleFieldType.Instance,
                                              ScheduleFieldType.ElementType)})
            if source == OWN:
                names[name] = names.get(name, 0) + 1
                if not cat["count"] and name in DEFAULT_FIELDS and fields[-1]["readable"]:
                    # read here, so opening the category needs no second schedule
                    cat["specs"][k] = field_spec(sched.Definition, sf)
        if not has_count:
            fields.append({"key": count_key, "name": u"Count", "label": u"Count",
                           "source": OWN, "links_only": False,
                           "is_type": False, "is_count": True, "readable": False})
        for f in fields:
            if names.get(f["name"], 0) > 1 and f["is_type"]:
                f["label"] = f["name"] + u" (type)"
        fields.sort(key=lambda f: natural_key(f["label"]))
        for group, usable in (("sources", [f for f in fields if not f["links_only"]]),
                              ("link_sources", fields)):
            cat[group] = [OWN] + sorted(set(f["source"] for f in usable)
                                        - set([OWN, UNRELATED]))
        cat["fields"] = fields
        cat["by_key"] = dict((f["key"], f) for f in fields)
    except Exception as ex:
        cat["error"] = u"{}".format(ex)
    finally:
        t.RollBack()


def load_specs(cat, keys):
    """Read the specs of these fields through a throwaway schedule - only for a
    category with no elements, once per field. Not inside a transaction."""
    if cat["count"] or not cat["fields"]:
        return
    todo = set(k for k in keys if k not in cat["specs"]
               and cat["by_key"].get(k, {}).get("readable"))
    if not todo:
        return
    for k in todo:
        cat["specs"][k] = None
    t = Transaction(doc, "Read field types")
    t.Start()
    try:
        d = ViewSchedule.CreateSchedule(doc, cat["cat_id"]).Definition
        for sf in d.GetSchedulableFields():
            k = field_key(sf)
            if k in todo:
                cat["specs"][k] = field_spec(d, sf)
    except Exception:
        pass                    # unknown specs: no totals button, text rules
    finally:
        t.RollBack()


def category_elements(cat):
    if cat["elements"] is None:
        out = []
        for e in FilteredElementCollector(doc).OfCategoryId(cat["cat_id"]) \
                .WhereElementIsNotElementType():
            out.append(e)
            if len(out) >= MAX_SAMPLE:
                break
        cat["elements"] = out
    return cat["elements"]


def param_of(e, field):
    target = e
    if field["is_type"]:
        tid = e.GetTypeId()
        target = doc.GetElement(tid) if tid is not None and id_val(tid) > 0 else None
    if target is None:
        return None
    pid = field["key"][1]
    if pid < 0:
        try:
            return target.get_Parameter(Enum.ToObject(clr.GetClrType(BuiltInParameter), pid))
        except Exception:
            return None
    for p in target.Parameters:
        if id_val(p.Id) == pid:
            return p
    return None


def field_info(cat, key):
    """{'storage', 'unit', 'numeric', 'values': {text: raw}} read from the
    category's elements (cached)."""
    if key in cat["info"]:
        return cat["info"][key]
    if not doc.IsModifiable:            # no transaction open
        load_specs(cat, [key])
    info = {"storage": None, "unit": None, "numeric": False, "values": {}}
    field = cat["by_key"].get(key)
    if field is not None and field["is_count"]:
        info["numeric"] = True
    elif field is not None and field["readable"]:
        for e in category_elements(cat):
            p = param_of(e, field)
            if p is None or not p.HasValue:
                continue
            st = p.StorageType
            if info["storage"] is None:
                info["storage"] = st
                if st == StorageType.Double:
                    info["numeric"] = True
                    try:
                        info["unit"] = p.GetUnitTypeId()
                    except Exception:
                        pass
                elif st == StorageType.Integer and not is_yes_no(p):
                    info["numeric"] = True
            if len(info["values"]) >= MAX_VALUES:
                continue
            try:
                if st == StorageType.String:
                    raw = p.AsString()
                    text = raw
                elif st == StorageType.Double:
                    raw = p.AsDouble()
                    text = p.AsValueString()
                elif st == StorageType.Integer:
                    raw = p.AsInteger()
                    text = p.AsValueString() or u"{}".format(raw)
                elif st == StorageType.ElementId:
                    raw = p.AsElementId()
                    text = p.AsValueString()
                else:
                    continue
            except Exception:
                continue
            if text:
                info["values"].setdefault(text, raw)
        if info["storage"] is None and cat["specs"].get(key):
            info = cat["specs"][key]
    cat["info"][key] = info
    return info


def is_numeric(cat, key):
    """True when the field can be totalled. Stops at the first element that has
    the parameter; field_info reads them all, for the filter values."""
    if key in cat["info"]:
        return cat["info"][key]["numeric"]
    if key not in cat["numeric"]:
        field, value = cat["by_key"].get(key), False
        if field is not None and field["is_count"]:
            value = True
        elif field is not None and field["readable"]:
            if cat["count"]:
                for e in category_elements(cat):
                    p = param_of(e, field)
                    if p is not None:
                        value = (p.StorageType == StorageType.Double or
                                 (p.StorageType == StorageType.Integer and not is_yes_no(p)))
                        break
            else:
                load_specs(cat, [key])
                value = bool((cat["specs"].get(key) or {}).get("numeric"))
        cat["numeric"][key] = value
    return cat["numeric"][key]


# --------------------------------------------------------------- setups
def load_saved():
    try:
        return json.loads(cfg.get_option("setups", "{}") or "{}")
    except Exception:
        return {}


def raw_of(s):
    """A setup as plain JSON data (field keys as lists)."""
    return {
        "fields": [list(f) for f in s["fields"]],
        "totals": [list(f) for f in s["totals"]],
        "filters": [{"key": list(r["key"]), "op": r["op"], "value": r["value"]}
                    for r in s["filters"]],
        "sorts": [{"key": list(o["key"]), "desc": o["desc"], "h": o["h"],
                   "ft": o["ft"], "b": o["b"]} for o in s["sorts"] if o["key"]],
        "itemize": s["itemize"], "grand": s["grand"], "links": s["links"]}


def save_setups(cats, setups):
    saved = load_saved()
    for k, s in setups.items():
        cat = cats[k]
        if cat["fields"] is None:
            continue
        saved[cat["name"]] = raw_of(s)
    try:
        cfg.set_option("setups", json.dumps(saved))
        script.save_config()
    except Exception:
        pass


def blank_setup(cat):
    return {"name": u"{} Schedule".format(cat["name"]), "links": False,
            "fields": [], "totals": set(), "filters": [], "sorts": [],
            "itemize": False, "grand": True}


def apply_raw(s, cat, old):
    """Fill setup *s* from saved JSON data, keeping only fields this model has.
    True when at least one field survived."""
    keys = cat["by_key"]
    tup = lambda v: tuple(v)
    s["fields"] = [tup(f) for f in old.get("fields", []) if tup(f) in keys]
    s["totals"] = set(tup(f) for f in old.get("totals", []) if tup(f) in keys)
    s["filters"] = [{"key": tup(r["key"]), "op": r["op"], "value": r.get("value", u"")}
                    for r in old.get("filters", []) if tup(r["key"]) in keys]
    s["sorts"] = [{"key": tup(o["key"]), "desc": o["desc"], "h": o["h"], "ft": o["ft"],
                   "b": o["b"]} for o in old.get("sorts", [])
                  if tup(o["key"]) in s["fields"]]
    s["itemize"] = old.get("itemize", False)
    s["grand"] = old.get("grand", True)
    s["links"] = old.get("links", False)
    return bool(s["fields"])


def clone_setup(s):
    out = dict(s)
    out["fields"] = list(s["fields"])
    out["totals"] = set(s["totals"])
    out["filters"] = [dict(r) for r in s["filters"]]
    out["sorts"] = [dict(o) for o in s["sorts"]]
    out.pop("_bare", None)
    return out


# Saved schedules: several named setups per category, kept between sessions
# by category name ({"Walls": [{"name": ..., <setup data>}, ...]}).
def load_lists():
    try:
        return json.loads(cfg.get_option("lists", "{}") or "{}")
    except Exception:
        return {}


def save_lists(cats, slots):
    lists = load_lists()
    for k, entries in slots.items():
        name = cats[k]["name"]
        out = []
        for e in entries:
            if e["setup"] is not None:
                raw = raw_of(e["setup"])
            else:
                raw = dict(e["raw"] or {})
            typed = (e["setup"]["name"] or u"").strip() if e["setup"] is not None else u""
            raw["name"] = typed or e["name"]
            raw["order"] = e["order"]
            out.append(raw)
        if out:
            lists[name] = out
        else:
            lists.pop(name, None)
    try:
        cfg.set_option("lists", json.dumps(lists))
        script.save_config()
    except Exception:
        pass


def default_setup(cat, saved):
    s = blank_setup(cat)
    if cat["fields"] is None:
        return s
    old = saved.get(cat["name"])
    if old and apply_raw(s, cat, old):
        return s
    by_name = {}
    for f in cat["fields"]:          # instance fields first, then type fields
        if not f["is_type"] and f["source"] == OWN:
            by_name.setdefault(f["name"], f["key"])
    for f in cat["fields"]:
        if f["is_type"]:
            by_name.setdefault(f["name"], f["key"])
    s["fields"] = [by_name[n] for n in DEFAULT_FIELDS if n in by_name]
    for n in DEFAULT_SORTS:
        if n in by_name and by_name[n] in s["fields"]:
            first = not s["sorts"]
            s["sorts"].append({"key": by_name[n], "desc": False, "h": first,
                               "ft": first, "b": False})
    return s


# ------------------------------------------------------------- building
def make_filter(cat, field_id, rule, notes, label):
    op = rule["op"]
    member = dict(OPERATORS).get(op)
    ftype = getattr(ScheduleFilterType, member)
    if op in NO_VALUE_OPS:
        return ScheduleFilter(field_id, ftype)
    text = u"{}".format(rule["value"] or u"").strip()
    info = field_info(cat, rule["key"])
    if text in info["values"]:
        raw = info["values"][text]
    else:
        st = info["storage"]
        try:
            if st == StorageType.Double:
                v = float(text.replace(u",", u".").split()[0])
                raw = UnitUtils.ConvertToInternalUnits(v, info["unit"]) if info["unit"] else v
            elif st == StorageType.Integer:
                raw = int(float(text.replace(u",", u".").split()[0]))
            elif st == StorageType.ElementId:
                notes.append(u"{}: rule on {} skipped - pick its value from the list".format(
                    cat["name"], label))
                return None
            else:
                raw = text
        except Exception:
            notes.append(u"{}: rule on {} skipped - '{}' is not a number".format(
                cat["name"], label, text))
            return None
    if isinstance(raw, bool):
        raw = int(raw)
    return ScheduleFilter(field_id, ftype, raw)


def build_schedule(cat, s, name, notes):
    """Create the schedule (call inside a transaction). Returns the schedule."""
    sched = ViewSchedule.CreateSchedule(doc, cat["cat_id"])
    try:
        sched.Name = name
    except Exception:
        notes.append(u"{}: name '{}' refused - Revit's name kept".format(cat["name"], name))
    d = sched.Definition
    if s["links"]:
        try:
            d.IncludeLinkedFiles = True
        except Exception:
            notes.append(u"{}: elements in linked models can't be included".format(cat["name"]))
    available = {}
    for sf in d.GetSchedulableFields():
        available[field_key(sf)] = sf
    added = {}

    def add(key, hidden=False):
        sf = available.get(key)
        if sf is not None:
            f = d.AddField(sf)
        elif key[0] == int(ScheduleFieldType.Count):
            f = d.AddField(ScheduleFieldType.Count)
        else:
            return None
        if hidden:
            f.IsHidden = True
        added[key] = f
        return f

    for key in s["fields"]:
        label = cat["by_key"][key]["label"] if key in cat["by_key"] else u"?"
        f = add(key)
        if f is None:
            notes.append(u"{}: field {} is no longer available".format(cat["name"], label))
            continue
        if key in s["totals"]:
            try:
                if f.CanTotal():
                    f.DisplayType = ScheduleFieldDisplayType.Totals
                else:
                    notes.append(u"{}: {} can't be totalled".format(cat["name"], label))
            except Exception:
                notes.append(u"{}: totals not set on {}".format(cat["name"], label))

    for rule in s["filters"]:
        label = cat["by_key"][rule["key"]]["label"] if rule["key"] in cat["by_key"] else u"?"
        f = added.get(rule["key"]) or add(rule["key"], hidden=True)
        if f is None:
            continue
        try:
            filt = make_filter(cat, f.FieldId, rule, notes, label)
            if filt is not None:
                d.AddFilter(filt)
        except Exception as ex:
            notes.append(u"{}: rule '{} {}' refused by Revit ({})".format(
                cat["name"], label, rule["op"], ex))

    for o in s["sorts"]:
        f = added.get(o["key"])
        if f is None:
            continue
        g = ScheduleSortGroupField(f.FieldId, ScheduleSortOrder.Descending if o["desc"]
                                   else ScheduleSortOrder.Ascending)
        g.ShowHeader = bool(o["h"])
        g.ShowFooter = bool(o["ft"])
        if o["ft"]:
            g.ShowFooterTitle = True
            g.ShowFooterCount = True
        g.ShowBlankLine = bool(o["b"])
        d.AddSortGroupField(g)

    d.IsItemized = bool(s["itemize"])
    d.ShowGrandTotal = bool(s["grand"])
    if s["grand"]:
        d.ShowGrandTotalTitle = True
        d.ShowGrandTotalCount = True
    return sched


def unique_name(name, taken):
    base = name.strip() or u"Schedule"
    out, n = base, 2
    while out.lower() in taken:
        out = u"{} ({})".format(base, n)
        n += 1
    taken.add(out.lower())
    return out


def existing_names():
    return set(v.Name.lower() for v in FilteredElementCollector(doc).OfClass(ViewSchedule))


def preview_table(cat, s):
    """(rows of cell texts, notes) of the schedule Revit would make - built in a
    transaction that is rolled back."""
    notes = []
    rows = []
    load_specs(cat, [r["key"] for r in s["filters"]])
    t = Transaction(doc, "Preview schedule")
    t.Start()
    try:
        sched = build_schedule(cat, s, u"BD preview {}".format(Guid.NewGuid()), notes)
        doc.Regenerate()
        body = sched.GetTableData().GetSectionData(SectionType.Body)
        nr, nc = body.NumberOfRows, body.NumberOfColumns
        for r in range(min(nr, MAX_PREVIEW_ROWS)):
            rows.append([sched.GetCellText(SectionType.Body, r, c) for c in range(nc)])
        if nr > MAX_PREVIEW_ROWS:
            notes.append(u"Showing the first {} of {} rows".format(MAX_PREVIEW_ROWS, nr))
    finally:
        t.RollBack()
    return rows, notes


# ------------------------------------------------------------------ UI
# Window layout: ui.xaml next to this script (shared colours and styles: lib/bd_theme.xaml)


def text_block(text, color=TEXT, size=12, bold=False):
    tb = TextBlock()
    tb.Text = text
    tb.Foreground = brush(color)
    tb.FontSize = size
    tb.VerticalAlignment = VerticalAlignment.Center
    tb.TextTrimming = TextTrimming.CharacterEllipsis
    if bold:
        tb.FontWeight = FontWeights.SemiBold
    return tb


def combo_item(text, tag=None):
    item = ComboBoxItem()
    item.Content = text
    item.Tag = tag
    item.Foreground = DARK_TEXT
    item.Padding = Thickness(6, 3, 6, 3)
    return item


def boxed(combo, width=None):
    """ComboBox wrapped like the other B-Dare95 dropdowns."""
    combo.Background = Brushes.Transparent
    combo.Foreground = DARK_TEXT
    combo.BorderThickness = Thickness(0)
    combo.Height = 28
    combo.FontSize = 12
    combo.Padding = Thickness(6, 0, 4, 0)
    b = Border()
    b.Background = brush(SURFACE)
    b.CornerRadius = CornerRadius(6)
    b.BorderBrush = brush(MUTED)
    b.BorderThickness = Thickness(1)
    b.Child = combo
    if width:
        b.Width = width
    return b


def tag_of(combo):
    item = combo.SelectedItem
    return item.Tag if item is not None else None


def show_ui(cats):
    w = bd.load_window(__file__)
    f = w.FindName
    saved = load_saved()
    order = sorted(cats.keys(), key=lambda k: natural_key(cats[k]["name"]))
    setups = {}
    st = {"act": order[0], "tab": "fields", "sel_a": None, "sel_s": None,
          "filter_rows": [], "busy": False,
          "src": OWN,           # where the available fields listed come from
          "slot": None}         # None = the category's unsaved setup, int = a saved schedule
    lists = load_lists()
    slots = {}                  # cat key -> [{"name", "include", "raw", "setup", "cat", "order"}]
    for k in order:
        slots[k] = [{"name": e.get("name") or u"{} Schedule".format(cats[k]["name"]),
                     "include": False, "raw": e, "setup": None,
                     "cat": k, "order": e.get("order")}
                    for e in lists.get(cats[k]["name"], [])]
    # one running order over all categories; schedules saved before it go last
    known = [e for k in order for e in slots[k]]
    known.sort(key=lambda e: (e["order"] is None, e["order"] or 0))
    for i, e in enumerate(known):
        e["order"] = i
    result = {"ok": False, "slots": slots}

    tabs = {"fields": f("tabFields"), "filter": f("tabFilter"),
            "sort": f("tabSort"), "preview": f("tabPreview")}
    panels = {"fields": f("pnlFields"), "filter": f("pnlFilter"),
              "sort": f("pnlSort"), "preview": f("pnlPreview")}
    txt_msg = f("txtMsg")

    def msg(text, ok=False):
        txt_msg.Text = text
        txt_msg.Foreground = brush(OK_GREEN if ok else ERROR)

    def draft_of(k):
        """The category's unsaved setup (the one the tool always had)."""
        cat = cats[k]
        load_fields(cat)
        if k not in setups or (cat["fields"] is not None and setups[k].get("_bare")):
            setups[k] = default_setup(cat, saved)
            setups[k]["name"] = next_name(k)
        return setups[k]

    def slot_setup(k, i):
        """Saved schedule i of category k, read into a setup on first use."""
        e = slots[k][i]
        if e["setup"] is None:
            cat = cats[k]
            load_fields(cat)
            s = blank_setup(cat)
            if cat["fields"] is not None and e["raw"]:
                apply_raw(s, cat, e["raw"])
            s["name"] = e["name"]
            e["setup"] = s
            e["base"] = clone_setup(s)      # as last saved, for Save new schedule
        return e["setup"]

    def setup_of(k):
        """The setup the editor shows for category k."""
        if k == st["act"] and isinstance(st["slot"], int) and st["slot"] < len(slots[k]):
            return slot_setup(k, st["slot"])
        return draft_of(k)

    def entry_name(e):
        return (e["setup"]["name"] if e["setup"] is not None else e["name"]) or u""

    def next_name(k):
        taken = set(entry_name(e).strip().lower() for kk in order for e in slots[kk])
        base = u"{} Schedule".format(cats[k]["name"])
        n = len(slots[k]) + 1
        name = base if n == 1 else u"{} {}".format(base, n)
        while name.lower() in taken:
            n += 1
            name = u"{} {}".format(base, n)
        return name

    for k in order:     # bare setups until a category is opened
        setups[k] = {"name": u"{} Schedule".format(cats[k]["name"]),
                     "links": False, "fields": [], "totals": set(), "filters": [],
                     "sorts": [], "itemize": False, "grand": True, "_bare": True}

    def label(cat, key):
        fld = cat["by_key"].get(key)
        return fld["label"] if fld else u"?"

    # ------------------------------------------------------- categories
    def in_scope():
        """Categories the list offers: all, or only the ones in this model."""
        if not f("chkInModel").IsChecked:
            return order
        return [k for k in order if cats[k]["count"]]

    cat_rows, drawn = {}, {}    # cat key -> its row / the state the row shows
    no_match = text_block(u"No match", HINT)
    f("spCats").Children.Add(no_match)
    for k in order:
        cat_rows[k] = Border()
        cat_rows[k].Style = w.FindResource("Row")
        cat_rows[k].Visibility = Visibility.Collapsed
        f("spCats").Children.Add(cat_rows[k])

    def outline(row, on):
        """Accent border on the row that is open in the editor."""
        row.BorderBrush = brush(ACCENT) if on else Brushes.Transparent
        row.BorderThickness = Thickness(1)

    def cat_open(k):
        return MouseButtonEventHandler(lambda s_, a: open_item(k, None))

    def fill_cat_row(k):
        cat, row = cats[k], cat_rows[k]
        if k not in drawn:
            row.MouseLeftButtonUp += cat_open(k)
        n = len(slots[k])
        dp = DockPanel()
        right = text_block(u"{}  \u00B7  {} saved".format(cat["count"], n) if n
                           else u"{}".format(cat["count"]), HINT, 11)
        right.Margin = Thickness(6, 0, 0, 0)
        DockPanel.SetDock(right, Dock.Right)
        dp.Children.Add(right)
        dp.Children.Add(text_block(cat["name"], TEXT if cat["count"] else SUB))
        row.Child = dp
        row.ToolTip = u"{} elements \u00B7 click to set up a new schedule".format(cat["count"])
        outline(row, k == st["act"])

    def render_cats():
        """Show the rows that match, refilling only the ones that changed."""
        q = (f("txtCatSearch").Text or u"").strip().lower()
        f("txtCatHint").Opacity = 0.0 if f("txtCatSearch").Text else 1.0
        shown = set(k for k in in_scope() if not q or q in cats[k]["name"].lower())
        for k in order:
            if k in shown:
                state = (k == st["act"], len(slots[k]))
                if drawn.get(k) != state:
                    fill_cat_row(k)
                    drawn[k] = state
            cat_rows[k].Visibility = Visibility.Visible if k in shown else Visibility.Collapsed
        no_match.Visibility = Visibility.Collapsed if shown else Visibility.Visible
        f("txtCatCount").Text = u"{} categories".format(len(shown))

    def open_item(k, slot):
        """Show category k in the editor: its unsaved setup (None) or a saved one."""
        sync_widgets()
        st["act"] = k
        st["slot"] = slot
        st["sel_a"] = st["sel_s"] = None
        st["src"] = OWN
        f("txtFieldSearch").Text = u""
        msg(u"")
        render_all()

    # -------------------------------------------- saved schedules (right pane)
    saved_rows = []             # [(entry, row, checkbox, name text)] as shown
    no_saved = text_block(u"", HINT)
    no_saved.TextWrapping = TextWrapping.Wrap

    def entries():
        """Every saved schedule, in the order of the pane."""
        return sorted([e for k in order for e in slots[k]], key=lambda e: e["order"])

    def slot_of(e):
        for i, other in enumerate(slots[e["cat"]]):
            if other is e:
                return i
        return None

    def open_entry():
        """The saved schedule open in the editor, or None."""
        if isinstance(st["slot"], int) and st["slot"] < len(slots[st["act"]]):
            return slots[st["act"]][st["slot"]]
        return None

    def shown_entries():
        q = (f("txtSavedSearch").Text or u"").strip().lower()
        return [e for e in entries() if not q or q in entry_name(e).lower()
                or q in cats[e["cat"]]["name"].lower()]

    def saved_row(e):
        row = Border()
        row.Style = w.FindResource("Row")
        row.Margin = Thickness(0, 0, 0, 2)
        dp = DockPanel()
        cb = CheckBox()
        cb.Margin = Thickness(0, 0, 8, 0)
        cb.VerticalAlignment = VerticalAlignment.Center
        cb.ToolTip = u"Create this schedule"
        DockPanel.SetDock(cb, Dock.Left)
        name = text_block(u"")
        lines = StackPanel()
        lines.Children.Add(name)
        lines.Children.Add(text_block(cats[e["cat"]]["name"], HINT, 11))
        dp.Children.Add(cb)
        dp.Children.Add(lines)
        row.Child = dp

        def on_check_entry(sender, args):
            e["include"] = bool(sender.IsChecked)
            msg(u"")
            render_saved()

        cb.Click += RoutedEventHandler(on_check_entry)
        row.MouseLeftButtonUp += MouseButtonEventHandler(
            lambda s_, a: open_item(e["cat"], slot_of(e)))
        return (e, row, cb, name)

    def render_saved():
        shown, total = shown_entries(), entries()
        f("txtSavedHint").Opacity = 0.0 if f("txtSavedSearch").Text else 1.0
        if [id(r[0]) for r in saved_rows] != [id(e) for e in shown]:
            have = dict((id(r[0]), r) for r in saved_rows)
            saved_rows[:] = [have.get(id(e)) or saved_row(e) for e in shown]
            sp = f("spSaved")
            sp.Children.Clear()
            sp.Children.Add(no_saved)
            for r in saved_rows:
                sp.Children.Add(r[1])
        current = open_entry()
        for e, row, cb, name in saved_rows:
            cb.IsChecked = e["include"]
            name.Text = entry_name(e)
            row.ToolTip = entry_name(e)
            outline(row, e is current)
        if no_saved.Parent is None:
            f("spSaved").Children.Add(no_saved)
        no_saved.Text = (u"No match" if total else
                         u"Nothing saved yet. Set up a category, then click Save schedule.")
        no_saved.Visibility = Visibility.Collapsed if shown else Visibility.Visible
        f("txtSavedCount").Text = u"{} of {} checked".format(
            len([e for e in total if e["include"]]), len(total))
        at = [i for i, e in enumerate(shown) if e is current]
        f("btnSavedUp").IsEnabled = bool(at) and at[0] > 0
        f("btnSavedDown").IsEnabled = bool(at) and at[0] < len(shown) - 1
        f("btnRemoveSched").IsEnabled = current is not None

    def move_saved(step):
        shown, current = shown_entries(), open_entry()
        for i, e in enumerate(shown):
            if e is current and 0 <= i + step < len(shown):
                other = shown[i + step]
                e["order"], other["order"] = other["order"], e["order"]
                break
        render_saved()

    def check_saved(value):
        for e in shown_entries():
            e["include"] = value
        render_saved()

    f("txtSavedSearch").TextChanged += TextChangedEventHandler(lambda s_, a: render_saved())
    f("btnSavedAll").Click += RoutedEventHandler(lambda s_, a: check_saved(True))
    f("btnSavedNone").Click += RoutedEventHandler(lambda s_, a: check_saved(False))
    f("btnSavedUp").Click += RoutedEventHandler(lambda s_, a: move_saved(-1))
    f("btnSavedDown").Click += RoutedEventHandler(lambda s_, a: move_saved(1))

    # ----------------------------------------------------------- header
    def render_header():
        k = st["act"]
        cat, s = cats[k], setup_of(k)
        st["busy"] = True
        f("tbCat").Text = cat["name"]
        if isinstance(st["slot"], int):
            where = u"saved schedule"
        else:
            where = u"new schedule, not saved yet"
        f("tbCatCount").Text = u"{} elements in this model{}".format(
            cat["count"], (u"  \u00B7  " + where) if where else u"")
        f("btnSaveSched").Content = (u"Update schedule" if isinstance(st["slot"], int)
                                     else u"Save schedule")
        f("btnSaveSched").IsEnabled = not cat["error"]
        f("btnSaveNew").Visibility = (Visibility.Visible if open_entry() is not None
                                      and not cat["error"] else Visibility.Collapsed)
        f("txtName").Text = s["name"]
        f("chkLinks").IsChecked = s["links"]
        f("chkItemize").IsChecked = s["itemize"]
        f("chkGrand").IsChecked = s["grand"]
        st["busy"] = False
        err = f("tbCatError")
        if cat["error"]:
            err.Text = u"Revit can't make a schedule for this category: {}".format(cat["error"])
            err.Visibility = Visibility.Visible
        else:
            err.Visibility = Visibility.Collapsed

    def render_tab():
        cat = cats[st["act"]]
        for name, t in tabs.items():
            t.IsChecked = (name == st["tab"])
            panels[name].Visibility = (Visibility.Visible if name == st["tab"] and not cat["error"]
                                       else Visibility.Collapsed)
        if cat["error"]:
            return
        {"fields": render_fields, "filter": render_filters,
         "sort": render_sorts, "preview": render_preview}[st["tab"]]()

    def render_all():
        render_cats()
        render_saved()
        render_header()
        render_tab()

    # ------------------------------------------------------------ fields
    def highlight(row, on):
        if on:
            row.Background = brush(MUTED)
        else:
            row.ClearValue(Border.BackgroundProperty)       # back to the Row style

    def field_row(text, selected, side_text=u"", on_click=None, on_double=None, extra=None):
        row = Border()
        row.Style = w.FindResource("Row")
        highlight(row, selected)
        dp = DockPanel()
        if extra is not None:
            DockPanel.SetDock(extra, Dock.Right)
            dp.Children.Add(extra)
        if side_text:
            side = text_block(side_text, HINT, 11)
            side.Margin = Thickness(6, 0, 0, 0)
            DockPanel.SetDock(side, Dock.Right)
            dp.Children.Add(side)
        dp.Children.Add(text_block(text))
        row.Child = dp

        def down(sender, args):
            if args.ClickCount == 2 and on_double is not None:
                on_double()
            elif on_click is not None:
                on_click()
        row.MouseLeftButtonDown += MouseButtonEventHandler(down)
        return row

    avail = {}          # (cat key, source) -> (panel, {field key: row}), built once
    sched_rows = {}     # field key -> its row in the scheduled list
    no_field = text_block(u"", HINT)
    f("spAvail").Children.Add(no_field)

    cb_source = ComboBox()
    f("ccSource").Content = boxed(cb_source)
    source_of = [None]          # (category, links included) the dropdown is filled for

    def render_sources():
        k, cat, links = st["act"], cats[st["act"]], bool(setup_of(st["act"])["links"])
        sources = cat["link_sources" if links else "sources"]
        if st["src"] not in sources:
            st["src"], st["sel_a"] = OWN, None
        st["busy"] = True
        if source_of[0] != (k, links):
            cb_source.Items.Clear()
            for src in sources:
                cb_source.Items.Add(combo_item(cat["name"] if src == OWN else src, src))
            cb_source.IsEnabled = len(sources) > 1
            source_of[0] = (k, links)
        cb_source.SelectedIndex = sources.index(st["src"])
        st["busy"] = False

    def on_source(sender, args):
        src = tag_of(cb_source)
        if st["busy"] or src is None or src == st["src"]:
            return
        st["src"], st["sel_a"] = src, None
        render_fields()

    cb_source.SelectionChanged += SelectionChangedEventHandler(on_source)

    def avail_rows(k, src):
        if (k, src) not in avail:
            panel, rows = StackPanel(), {}
            for fld in cats[k]["fields"]:
                if fld["source"] != src:
                    continue
                kind = u"type" if fld["is_type"] else (u"#" if fld["is_count"] else u"")
                row = field_row(fld["label"], False, kind, on_click=sel_avail(fld["key"]),
                                on_double=add_field(fld["key"]))
                rows[fld["key"]] = row
                panel.Children.Add(row)
            f("spAvail").Children.Add(panel)
            avail[(k, src)] = (panel, rows)
        return avail[(k, src)]

    def render_fields():
        k = st["act"]
        cat, s = cats[k], setup_of(k)
        if cat["fields"] is None:
            return
        q = (f("txtFieldSearch").Text or u"").strip().lower()
        f("txtFieldHint").Opacity = 0.0 if f("txtFieldSearch").Text else 1.0
        render_sources()
        panel, rows = avail_rows(k, st["src"])
        for other, _rows in avail.values():
            other.Visibility = Visibility.Visible if other is panel else Visibility.Collapsed
        shown = 0
        for key, row in rows.items():
            fld = cat["by_key"][key]
            show = (key not in s["fields"] and q in fld["label"].lower()
                    and (s["links"] or not fld["links_only"]))
            shown += show
            row.Visibility = Visibility.Visible if show else Visibility.Collapsed
            highlight(row, key == st["sel_a"])
        no_field.Text = u"No match" if q else u"No fields left"
        no_field.Visibility = Visibility.Collapsed if shown else Visibility.Visible

        sp_s = f("spSched")
        sp_s.Children.Clear()
        sched_rows.clear()
        load_specs(cat, s["fields"])
        for i, key in enumerate(s["fields"]):
            extra = None
            if is_numeric(cat, key) and not cat["by_key"].get(key, {}).get("is_count"):
                extra = ToggleButton()
                extra.Style = w.FindResource("Tgl")
                extra.Content = u"\u03A3"
                extra.Height = 22
                extra.Padding = Thickness(7, 0, 7, 0)
                extra.IsChecked = key in s["totals"]
                extra.ToolTip = u"Calculate totals"
                extra.Click += RoutedEventHandler(toggle_total(key))
            row = field_row(u"{}.  {}".format(i + 1, label(cat, key)),
                            st["sel_s"] == key, on_click=sel_sched(key),
                            on_double=remove_field(key), extra=extra)
            sched_rows[key] = row
            sp_s.Children.Add(row)
        if not s["fields"]:
            sp_s.Children.Add(text_block(u"Add at least one field", HINT))

    def select(which, rows, key):
        """Move the highlight only - nothing is rebuilt."""
        old, st[which] = st[which], key
        if old in rows:
            highlight(rows[old], False)
        if key in rows:
            highlight(rows[key], True)

    def sel_avail(key):
        return lambda: select("sel_a", avail_rows(st["act"], st["src"])[1], key)

    def sel_sched(key):
        return lambda: select("sel_s", sched_rows, key)

    def add_field(key):
        def h():
            s = setup_of(st["act"])
            if key not in s["fields"]:
                s["fields"].append(key)
            st["sel_a"] = None
            st["sel_s"] = key
            msg(u"")
            render_fields()
        return h

    def remove_field(key):
        def h():
            s = setup_of(st["act"])
            if key in s["fields"]:
                s["fields"].remove(key)
            s["totals"].discard(key)
            s["sorts"] = [o for o in s["sorts"] if o["key"] != key]
            # filter rules only work on scheduled fields, so they go with the field
            kept = [r for r in s["filters"] if r["key"] != key]
            msg(u"Its filter rule was removed too." if len(kept) < len(s["filters"]) else u"")
            s["filters"] = kept
            st["sel_s"] = None
            render_fields()
        return h

    def toggle_total(key):
        def h(sender, args):
            s = setup_of(st["act"])
            if sender.IsChecked:
                s["totals"].add(key)
            else:
                s["totals"].discard(key)
        return h

    def move(step):
        s = setup_of(st["act"])
        key = st["sel_s"]
        if key not in s["fields"]:
            return
        i = s["fields"].index(key)
        j = i + step
        if 0 <= j < len(s["fields"]):
            s["fields"].pop(i)
            s["fields"].insert(j, key)
            render_fields()

    f("btnAdd").Click += RoutedEventHandler(
        lambda s_, a: add_field(st["sel_a"])() if st["sel_a"] else None)
    f("btnRemove").Click += RoutedEventHandler(
        lambda s_, a: remove_field(st["sel_s"])() if st["sel_s"] else None)
    f("btnUp").Click += RoutedEventHandler(lambda s_, a: move(-1))
    f("btnDown").Click += RoutedEventHandler(lambda s_, a: move(1))
    f("txtFieldSearch").TextChanged += TextChangedEventHandler(lambda s_, a: render_fields())

    # ----------------------------------------------------------- filters
    def sync_filters():
        """Read the filter rows' widgets back into the setup."""
        if st["act"] not in setups:
            return
        s = setup_of(st["act"])
        for rule, widgets in st["filter_rows"]:
            fcombo, ocombo, vcombo = widgets
            key = tag_of(fcombo)
            if key is not None:
                rule["key"] = key
            op = tag_of(ocombo)
            if op is not None:
                rule["op"] = op
            rule["value"] = vcombo.Text or u""
        st["filter_rows"] = [x for x in st["filter_rows"] if x[0] in s["filters"]]

    def filter_choices(cat, s):
        """The scheduled fields, in their order (Count can't be filtered)."""
        return [cat["by_key"][key] for key in s["fields"]
                if key in cat["by_key"] and not cat["by_key"][key]["is_count"]]

    def render_filters():
        cat, s = cats[st["act"]], setup_of(st["act"])
        sp = f("spFilters")
        sp.Children.Clear()
        st["filter_rows"] = []
        choices = filter_choices(cat, s)
        for rule in s["filters"]:
            # an older saved rule can be on a field that isn't scheduled: keep it
            own = [cat["by_key"][rule["key"]]] if rule["key"] not in s["fields"] else []
            sp.Children.Add(filter_row(cat, s, rule, choices + own))
        if not s["filters"]:
            sp.Children.Add(text_block(u"No rules: every element is scheduled", HINT))
        f("btnAddRule").IsEnabled = len(s["filters"]) < MAX_FILTERS

    def filter_row(cat, s, rule, choices):
        g = StackPanel()
        g.Orientation = Orientation.Horizontal
        g.Margin = Thickness(0, 0, 0, 6)
        fcombo, ocombo, vcombo = ComboBox(), ComboBox(), ComboBox()
        for fld in choices:
            item = combo_item(fld["label"], fld["key"])
            fcombo.Items.Add(item)
            if fld["key"] == rule["key"]:
                fcombo.SelectedItem = item
        for name, _member in OPERATORS:
            item = combo_item(name, name)
            ocombo.Items.Add(item)
            if name == rule["op"]:
                ocombo.SelectedItem = item
        vcombo.IsEditable = True
        fill_values(cat, rule["key"], vcombo)
        vcombo.Text = rule["value"] or u""
        vcombo.IsEnabled = rule["op"] not in NO_VALUE_OPS
        remove = Button()
        remove.Style = w.FindResource("Btn")
        remove.Content = u"\u2715"
        remove.Padding = Thickness(0)
        remove.ToolTip = u"Remove the rule"
        remove.Width = 32
        for el, gap in ((boxed(fcombo, 210), 6), (boxed(ocombo, 180), 6),
                        (boxed(vcombo, 230), 6), (remove, 0)):
            el.Margin = Thickness(0, 0, gap, 0)
            g.Children.Add(el)
        st["filter_rows"].append((rule, (fcombo, ocombo, vcombo)))

        def on_field(sender, args):
            key = tag_of(fcombo)
            if key is None or key == rule["key"]:
                return
            rule["key"] = key
            rule["value"] = u""
            fill_values(cat, key, vcombo)
            vcombo.Text = u""

        def on_op(sender, args):
            op = tag_of(ocombo)
            if op is not None:
                rule["op"] = op
                vcombo.IsEnabled = op not in NO_VALUE_OPS

        def on_remove(sender, args):
            sync_filters()
            s["filters"].remove(rule)
            render_filters()

        fcombo.SelectionChanged += SelectionChangedEventHandler(on_field)
        ocombo.SelectionChanged += SelectionChangedEventHandler(on_op)
        remove.Click += RoutedEventHandler(on_remove)
        return g

    def fill_values(cat, key, vcombo):
        vcombo.Items.Clear()
        values = field_info(cat, key)["values"]
        for text in sorted(values.keys(), key=natural_key):
            vcombo.Items.Add(combo_item(text, text))

    def on_add_rule(sender, args):
        cat, s = cats[st["act"]], setup_of(st["act"])
        sync_filters()
        choices = filter_choices(cat, s)
        if not choices:
            return msg(u"Add fields first: rules work on the scheduled fields.")
        if len(s["filters"]) >= MAX_FILTERS:
            return
        s["filters"].append({"key": choices[0]["key"], "op": OPERATORS[0][0], "value": u""})
        render_filters()

    f("btnAddRule").Click += RoutedEventHandler(on_add_rule)

    # ------------------------------------------------------------- sorts
    def render_sorts():
        cat, s = cats[st["act"]], setup_of(st["act"])
        sp = f("spSorts")
        sp.Children.Clear()
        while len(s["sorts"]) < MAX_SORTS:
            s["sorts"].append({"key": None, "desc": False, "h": False, "ft": False, "b": False})
        for i, o in enumerate(s["sorts"][:MAX_SORTS]):
            sp.Children.Add(sort_row(cat, s, i, o))

    def sort_row(cat, s, i, o):
        row = StackPanel()
        row.Orientation = Orientation.Horizontal
        row.Margin = Thickness(0, 0, 0, 6)
        lbl = text_block(u"Sort by" if i == 0 else u"Then by", SUB)
        lbl.Width = 60
        row.Children.Add(lbl)
        combo = ComboBox()
        none_item = combo_item(u"(none)", None)
        combo.Items.Add(none_item)
        combo.SelectedItem = none_item
        for key in s["fields"]:
            item = combo_item(label(cat, key), key)
            combo.Items.Add(item)
            if key == o["key"]:
                combo.SelectedItem = item
        row.Children.Add(boxed(combo, 230))
        toggles = []

        def tgl(text, attr, width=None, tip=None):
            t = ToggleButton()
            t.Style = w.FindResource("Tgl")
            t.Content = text
            t.Margin = Thickness(6, 0, 0, 0)
            t.Height = 28
            if width:
                t.Width = width
            t.ToolTip = tip
            t.IsChecked = bool(o[attr])

            def h(sender, args):
                o[attr] = bool(sender.IsChecked)
                if attr == "desc":
                    sender.Content = u"Z \u2192 A" if o["desc"] else u"A \u2192 Z"
            t.Click += RoutedEventHandler(h)
            toggles.append(t)
            row.Children.Add(t)
            return t

        tgl(u"Z \u2192 A" if o["desc"] else u"A \u2192 Z", "desc", 66, u"Ascending or descending")
        tgl(u"Header", "h", tip=u"A title row above each group")
        tgl(u"Footer", "ft", tip=u"A row under each group with its title, count and totals")
        tgl(u"Blank line", "b", tip=u"An empty row after each group")

        def refresh_enabled():
            on = o["key"] is not None
            for t in toggles:
                t.IsEnabled = on

        def on_pick(sender, args):
            o["key"] = tag_of(combo)
            refresh_enabled()

        combo.SelectionChanged += SelectionChangedEventHandler(on_pick)
        refresh_enabled()
        return row

    def on_check(attr):
        def h(sender, args):
            if not st["busy"]:
                setup_of(st["act"])[attr] = bool(sender.IsChecked)
        return h

    def on_links(sender, args):
        """Links on: the RVT Links fields are offered. Off: they go, and so do
        the scheduled ones, as Revit can't schedule them without links."""
        if st["busy"]:
            return
        sync_widgets()
        cat, s = cats[st["act"]], setup_of(st["act"])
        s["links"] = bool(sender.IsChecked)
        msg(u"")
        if cat["fields"] is None:
            return
        if not s["links"]:
            gone = set(fld["key"] for fld in cat["fields"] if fld["links_only"])
            n = len([key for key in s["fields"] if key in gone])
            s["fields"] = [key for key in s["fields"] if key not in gone]
            s["totals"] = s["totals"] - gone
            s["sorts"] = [o for o in s["sorts"] if o["key"] not in gone]
            s["filters"] = [r for r in s["filters"] if r["key"] not in gone]
            if n:
                msg(u"{} linked model field{} removed from the schedule.".format(
                    n, u"" if n == 1 else u"s"))
        if st["tab"] != "preview":
            render_tab()

    f("chkLinks").Checked += RoutedEventHandler(on_links)
    f("chkLinks").Unchecked += RoutedEventHandler(on_links)

    for chk, attr in ((f("chkItemize"), "itemize"), (f("chkGrand"), "grand")):
        chk.Checked += RoutedEventHandler(on_check(attr))
        chk.Unchecked += RoutedEventHandler(on_check(attr))

    def on_name(sender, args):
        if not st["busy"]:
            setup_of(st["act"])["name"] = f("txtName").Text
            if open_entry() is not None:
                render_saved()

    f("txtName").TextChanged += TextChangedEventHandler(on_name)

    # ----------------------------------------------------------- preview
    def render_preview():
        cat, s = cats[st["act"]], setup_of(st["act"])
        grid = f("spPreview")
        grid.Children.Clear()
        info = f("tbPreviewInfo")
        if not s["fields"]:
            info.Text = u"Add fields to see the schedule."
            return
        sync_filters()
        try:
            rows, notes = preview_table(cat, s)
        except Exception as ex:
            info.Text = u"Revit couldn't build this schedule: {}".format(ex)
            return
        parts = [u"{} - the schedule Revit will make{}".format(
            s["name"], u", linked models included" if s["links"] else u"")]
        parts += notes
        info.Text = u"\n".join(parts)
        if not rows:
            return
        ncols = max(len(r) for r in rows)
        widths = []
        for c in range(ncols):
            longest = max(len(r[c]) if c < len(r) else 0 for r in rows)
            widths.append(max(70, min(260, 14 + longest * 7)))
        for r, cells in enumerate(rows):
            line = StackPanel()
            line.Orientation = Orientation.Horizontal
            empty = not any(cells)
            for c, text in enumerate(cells):
                cell = Border()
                cell.Width = widths[c]
                cell.Padding = Thickness(6, 3, 6, 3)
                cell.BorderBrush = brush(CARD)
                cell.BorderThickness = Thickness(0, 0, 0, 1)
                if r == 0:
                    cell.Background = brush(SURFACE)
                cell.Child = text_block(text, SUB if r == 0 else TEXT, 11, bold=(r == 0))
                if empty:
                    cell.Height = 10
                line.Children.Add(cell)
            grid.Children.Add(line)

    f("btnRefresh").Click += RoutedEventHandler(lambda s_, a: render_preview())

    # ------------------------------------------------------------- tabs
    def tab_handler(name):
        def h(sender, args):
            sync_widgets()
            st["tab"] = name
            render_tab()
        return h

    for name, t in tabs.items():
        t.Click += RoutedEventHandler(tab_handler(name))

    def sync_widgets():
        sync_filters()

    # -------------------------------------------------------- left list
    def on_cat_search(sender, args):
        render_cats()

    f("txtCatSearch").TextChanged += TextChangedEventHandler(on_cat_search)
    f("chkInModel").Click += RoutedEventHandler(lambda s_, a: render_cats())

    # ------------------------------------------------- saved schedules
    def add_entry(k, setup):
        """Add *setup* to the saved schedules, last and checked, and open it."""
        last = max([e["order"] for e in entries()] or [-1])
        slots[k].append({"name": setup["name"], "include": True, "raw": None,
                         "setup": setup, "base": clone_setup(setup),
                         "cat": k, "order": last + 1})
        st["slot"] = len(slots[k]) - 1

    def on_save_new(sender, args):
        """Save the open schedule's settings as another schedule. The open one
        goes back to how it was last saved."""
        sync_widgets()
        k, e = st["act"], open_entry()
        if e is None:
            return
        s = setup_of(k)
        typed = (s["name"] or u"").strip()
        if not typed:
            return msg(u"Give the schedule a name.")
        if not s["fields"]:
            return msg(u"Add at least one field.")
        taken = set(entry_name(x).strip().lower() for x in entries() if x is not e)
        taken.add(e["base"]["name"].strip().lower())
        name, n = typed, 2
        while name.lower() in taken:
            name = u"{} {}".format(typed, n)
            n += 1
        copy = clone_setup(s)
        copy["name"] = name
        e["setup"] = clone_setup(e["base"])
        add_entry(k, copy)
        st["filter_rows"] = []
        render_all()
        msg(u"Saved as '{}'.".format(name), ok=True)

    def on_save_sched(sender, args):
        sync_widgets()
        k = st["act"]
        cat, s = cats[k], setup_of(k)
        if cat["error"]:
            return msg(u"{} can't be scheduled.".format(cat["name"]))
        name = (s["name"] or u"").strip()
        if not name:
            return msg(u"Give the schedule a name.")
        if not s["fields"]:
            return msg(u"Add at least one field.")
        for kk in order:
            for j, e in enumerate(slots[kk]):
                if kk == k and j == st["slot"]:
                    continue
                if entry_name(e).strip().lower() == name.lower():
                    return msg(u"Another saved schedule is already called '{}'.".format(name))
        s["name"] = name
        if isinstance(st["slot"], int):
            e = slots[k][st["slot"]]
            e["name"] = name
            e["include"] = True
            e["base"] = clone_setup(s)
            msg(u"Schedule updated.", ok=True)
        else:
            add_entry(k, clone_setup(s))
            # the next click on the category starts a new schedule
            setups[k] = default_setup(cat, saved)
            setups[k]["name"] = next_name(k)
            st["filter_rows"] = []
            msg(u"Saved. Click {} again for another one.".format(cat["name"]), ok=True)
            if st["tab"] in ("filter", "sort"):       # their rows edit one setup
                render_tab()
        render_cats()
        render_saved()
        render_header()

    def on_remove_sched(sender, args):
        k = st["act"]
        if not isinstance(st["slot"], int):
            return
        name = entry_name(slots[k][st["slot"]])
        del slots[k][st["slot"]]
        st["slot"] = None
        st["filter_rows"] = []
        open_item(k, None)
        msg(u"Removed '{}'.".format(name), ok=True)

    f("btnSaveSched").Click += RoutedEventHandler(on_save_sched)
    f("btnSaveNew").Click += RoutedEventHandler(on_save_new)
    f("btnRemoveSched").Click += RoutedEventHandler(on_remove_sched)

    # ------------------------------------------------------ create / cancel
    def on_create(sender, args):
        sync_widgets()
        plan = []                       # (category key, setup) per schedule
        for e in entries():
            if e["include"]:
                plan.append((e["cat"], slot_setup(e["cat"], slot_of(e))))
        if not plan:
            return msg(u"Check at least one schedule in Saved schedules." if entries() else
                       u"Save a schedule first, then create it.")
        problems = []
        for k, s in plan:
            what = u"{} / {}".format(cats[k]["name"], s["name"] or u"(no name)")
            if cats[k]["error"]:
                problems.append(u"{} can't be scheduled".format(cats[k]["name"]))
            elif not (s["name"] or u"").strip():
                problems.append(u"{}: give the schedule a name".format(cats[k]["name"]))
            elif not s["fields"]:
                problems.append(u"{}: add at least one field".format(what))
        if problems:
            return msg(u"; ".join(problems) + u".")

        lines, last = [], None
        for k, s in plan:
            if k != last:
                if lines:
                    lines.append(u"")
                lines.append(cats[k]["name"])
                last = k
            extras = []
            if not s["itemize"]:
                extras.append(u"not itemized")
            if s["filters"]:
                extras.append(u"{} filter rule{}".format(len(s["filters"]),
                                                         u"" if len(s["filters"]) == 1 else u"s"))
            if s["links"]:
                extras.append(u"with linked models")
            lines.append(u"    \u2022 {}  ({} field{}{})".format(
                s["name"].strip(), len(s["fields"]), u"" if len(s["fields"]) == 1 else u"s",
                (u", " + u", ".join(extras)) if extras else u""))
        n = len(plan)
        if not bd.confirm(u"\n".join(lines), TITLE,
                          heading=u"Create {} schedule{}?".format(n, u"" if n == 1 else u"s")):
            return
        result.update({"ok": True, "plan": plan, "setups": setups})
        w.Close()

    f("btnCreate").Click += RoutedEventHandler(on_create)
    f("btnCancel").Click += RoutedEventHandler(lambda s_, a: w.Close())

    # start on a common BOQ category that holds elements, else on any that does
    present = [k for k in order if cats[k]["count"]]
    common = [k for k in present if cats[k]["name"] in (u"Walls", u"Doors", u"Floors")]
    if present:
        st["act"] = (common or present)[0]
    render_all()
    enable_combo_search(w)

    frame = DispatcherFrame()

    def on_closed(s_, e):
        frame.Continue = False

    w.Closed += EventHandler(on_closed)
    try:
        WindowInteropHelper(w).Owner = __revit__.MainWindowHandle
    except Exception:
        pass
    w.Show()
    Dispatcher.PushFrame(frame)
    return result


# --------------------------------------------------------------- result
def show_result(created, notes):
    td = TaskDialog(TITLE)
    td.MainInstruction = u"{} schedule{} created".format(len(created), u"" if len(created) == 1 else u"s")
    lines = [u"\u2022 " + n for n in created]
    if notes:
        lines.append(u"")
        lines.append(u"{} notes - expand details for the list.".format(len(notes)))
        td.ExpandedContent = u"\n".join(notes[:40])
    td.MainContent = u"\n".join(lines)
    td.CommonButtons = TaskDialogCommonButtons.Ok
    td.Show()


# ----------------------------------------------------------------- main
def main():
    if doc.IsFamilyDocument:
        bd.alert(u"Schedule Builder works in a project model.", TITLE)
        return
    cats = collect_categories()
    if not cats:
        bd.alert(u"No schedulable categories found.", TITLE)
        return
    res = show_ui(cats)
    save_lists(cats, res["slots"])      # saved schedules are kept even on Cancel
    if not res["ok"]:
        return
    setups = res["setups"]
    save_setups(cats, dict((k, v) for k, v in setups.items() if not v.get("_bare")))

    taken = existing_names()
    created, notes, first = [], [], [None]
    for k, s in res["plan"]:            # before the transaction below opens
        load_specs(cats[k], [r["key"] for r in s["filters"]])
    t = Transaction(doc, "Create schedules")
    t.Start()
    try:
        for k, s in res["plan"]:
            cat = cats[k]
            name = unique_name(s["name"], taken)
            if name != s["name"].strip():
                notes.append(u"{}: '{}' already exists - named '{}'".format(
                    cat["name"], s["name"].strip(), name))
            sched = build_schedule(cat, s, name, notes)
            created.append(sched.Name)
            if first[0] is None:
                first[0] = sched.Id
        t.Commit()
    except Exception as ex:
        t.RollBack()
        bd.alert(u"Failed - no schedules were created.\n\n{}".format(ex), TITLE)
        return

    show_result(created, notes)
    if first[0] is not None:
        try:
            uidoc.ActiveView = doc.GetElement(first[0])
        except Exception:
            pass


main()
