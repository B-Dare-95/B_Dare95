# -*- coding: utf-8 -*-
# Auto Dimension - the task model (Glyph's Model.dll idea): dimension
# options, their per-option settings, global layout settings, presets
# ("premade tasks") and the run history. Plain data, saved as JSON.

from __future__ import division

import copy
import json
import os

# ------------------------------------------------------------ enumerations

PLAN_TIES = ["None", "Closest grid", "All grids"]
ELEV_TIES = ["None", "All levels", "Hosted level"]

WALL_REFS = ["Finish face", "Core face", "Wall centerline",
             "Core centerline", "Both finish faces"]

OPEN_REFS = ["Rough opening (wall faces)", "Family left / right",
             "Family center", "Reference planes by name"]

SIDES = ["Top", "Right", "Bottom", "Left"]
GRID_V_SIDES = ["Top", "Bottom"]      # strings for up-down grids
GRID_H_SIDES = ["Left", "Right"]      # strings for left-right grids
LEVEL_SIDES = ["Right", "Left"]

# Which settings fields an option uses (drives the dialog).
F_TYPE = "dimtype"
F_WALL = "wallref"
F_OPEN = "openref"
F_PLANES = "refplanes"
F_TIE = "tie"
F_OFFSET = "offset"
F_SIDES = "sides"
F_GRIDSIDES = "gridsides"
F_LEVELSIDE = "levelside"
F_COLL = "collision"
F_REUSE = "reuse"
F_ZERO = "zero"
F_BUILDINGS = "buildings"      # shared One / Separate buildings switch

BUILDING_MODES = ["One building", "Separate buildings"]

COMMON = [F_TYPE, F_COLL, F_REUSE, F_ZERO]


class OptionDef(object):
    def __init__(self, key, label, group, views, fields, defaults,
                 categories=None, tip=""):
        self.key = key
        self.label = label
        self.group = group
        self.views = views          # set of 'plan', 'ceiling', 'elev'
        self.fields = fields
        self.defaults = defaults
        self.categories = categories or []
        self.tip = tip
        # the list shows the short label under its group header; reports
        # use the group as well, since labels repeat across groups
        self.full_label = "{0}: {1}".format(group, label)
        # tie choices that mean something for this option's views
        self.ties = ELEV_TIES if views == set(["elev"]) else PLAN_TIES


def _d(**kw):
    base = {
        "enabled": False, "dimtype": "", "wallref": "Finish face",
        "openref": "Rough opening (wall faces)", "refplanes": "",
        "tie": "None", "offset_mm": 8.0,
        "sides": ["Top", "Right", "Bottom", "Left"],
        "grid_v": "Top", "grid_h": "Left", "level_side": "Right",
        "collision": True, "reuse": False, "zero": True,
    }
    base.update(kw)
    return base


PLAN = set(["plan"])
PLAN_CEIL = set(["plan", "ceiling"])
CEIL = set(["ceiling"])
ELEV = set(["elev"])
ALL = set(["plan", "ceiling", "elev"])

G_GRID = "Plan - grids"
G_EXT = "Plan - exterior"
G_INT = "Plan - interior"
G_ELV = "Elevations and sections"
G_ANY = "Plan, elevation and section"

OPTIONS = [
    OptionDef("grids_individual", "By Grid", G_GRID, PLAN_CEIL,
              COMMON + [F_BUILDINGS, F_GRIDSIDES], _d(enabled=True),
              tip="One string through every grid of each parallel set."),
    OptionDef("grids_overall", "Overall", G_GRID, PLAN_CEIL,
              COMMON + [F_BUILDINGS, F_GRIDSIDES], _d(enabled=True),
              tip="First grid to last grid of each parallel set."),
    OptionDef("ext_openings", "Openings and corners", G_EXT, PLAN,
              COMMON + [F_BUILDINGS, F_WALL, F_OPEN, F_PLANES, F_SIDES, F_TIE],
              _d(enabled=True),
              tip="Corners of the facade plus both jambs of every door, "
                  "window and embedded wall."),
    OptionDef("ext_walls", "Wall Corners", G_EXT, PLAN,
              COMMON + [F_BUILDINGS, F_WALL, F_SIDES, F_TIE], _d(enabled=True),
              tip="Every corner and step of the facade, seen from that side."),
    OptionDef("ext_overall", "Overall building", G_EXT, PLAN,
              COMMON + [F_BUILDINGS, F_WALL, F_SIDES], _d(enabled=True),
              tip="Outermost face to outermost face."),

    OptionDef("int_walls", "Wall Corners", G_INT, PLAN,
              COMMON + [F_OFFSET], _d(enabled=True, offset_mm=0.0),
              tip="Inside every room, the wall faces that bound it. "
                  "Wall thicknesses are never measured."),
    OptionDef("rooms", "Clear width and length", G_INT, PLAN,
              COMMON + [F_OFFSET], _d(offset_mm=0.0),
              tip="Face to face across each room, both directions."),
    OptionDef("int_openings", "Doors and windows", G_INT, PLAN,
              COMMON + [F_OPEN, F_PLANES, F_OFFSET],
              _d(enabled=True, offset_mm=6.0),
              tip="Inside each room: the wall corners either side and "
                  "the jambs of every opening in that wall."),

    OptionDef("levels", "Levels", G_ELV, ELEV,
              COMMON + [F_LEVELSIDE], _d(enabled=True),
              tip="One string through every level shown in the view."),
    OptionDef("wall_heights", "Wall heights (sections)", G_ELV, ELEV,
              COMMON + [F_TIE, F_OFFSET], _d(tie="Hosted level",
                                             offset_mm=6.0),
              tip="Bottom and top of every wall the section cuts."),
    OptionDef("elev_openings", "Doors and windows - heights",
              G_ELV, ELEV,
              COMMON + [F_TIE, F_OFFSET],
              _d(enabled=True, tie="Hosted level", offset_mm=6.0),
              tip="A height string beside each door and window: "
                  "level, sill and head."),

    OptionDef("curtain_grids", "Curtain wall grids", G_ANY, ALL,
              COMMON + [F_OFFSET], _d(enabled=True, offset_mm=8.0),
              tip="Every curtain grid line plus an overall string, in plan "
                  "and in elevations facing the wall."),
]

OPTION_BY_KEY = dict((o.key, o) for o in OPTIONS)

GLOBAL_DEFAULTS = {
    "first_offset_mm": 10.0,
    "layer_gap_mm": 7.0,
    "review": True,
    "replace_last": True,
    "mark_doubtful": True,
    "mode": "view",            # view | line
    "scope": "active",         # active | views | sheets
    "byline_wallref": "Both finish faces",
    "byline_grids": True,
    "byline_families": True,
    "byline_dimtype": "",
    "buildings_mode": "One building",   # or "Separate buildings"
    "building_merge_m": 2.0,            # outlines closer than this = one building
    "building_min_area_m2": 20.0,       # smaller outlines are ignored
}


# ------------------------------------------------------------ presets

def _preset(enabled_keys, **glob):
    opts = {}
    for o in OPTIONS:
        s = copy.deepcopy(o.defaults)
        s["enabled"] = o.key in enabled_keys
        opts[o.key] = s
    g = copy.deepcopy(GLOBAL_DEFAULTS)
    g.update(glob)
    return {"global": g, "options": opts}


BUILTIN_PRESETS = [
    ("Plan - full set", ["grids_individual", "grids_overall", "ext_openings",
                         "ext_walls", "ext_overall", "int_walls",
                         "int_openings", "curtain_grids"]),
    ("Plan - exterior only", ["grids_individual", "grids_overall",
                              "ext_openings", "ext_walls", "ext_overall"]),
    ("Plan - interior only", ["int_walls", "rooms", "int_openings"]),
    ("Plan - grids only", ["grids_individual", "grids_overall"]),
    ("Elevations - levels and openings", ["levels", "elev_openings",
                                          "curtain_grids"]),
    ("Sections - levels and wall heights", ["levels", "wall_heights"]),
]
BUILTIN_NAMES = [p[0] for p in BUILTIN_PRESETS]


def builtin_preset(name):
    for n, keys in BUILTIN_PRESETS:
        if n == name:
            return _preset(keys)
    return None


# ------------------------------------------------------------ storage

def folder():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    p = os.path.join(base, "B_Dare95", "AutoDimension")
    if not os.path.isdir(p):
        try:
            os.makedirs(p)
        except Exception:
            pass
    return p


SETTINGS_FILE = "settings.json"
HISTORY_FILE = "history.json"


def _read(name, default):
    p = os.path.join(folder(), name)
    if not os.path.isfile(p):
        return default
    try:
        with open(p, "r") as f:
            return json.load(f)
    except Exception:
        return default


def _write(name, data):
    p = os.path.join(folder(), name)
    try:
        with open(p, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        return True
    except Exception:
        return False


def normalise(state):
    """Fill every missing key with defaults so older files keep working."""
    state = state or {}
    g = copy.deepcopy(GLOBAL_DEFAULTS)
    for k, v in (state.get("global") or {}).items():
        # settings of removed features are dropped
        if k in GLOBAL_DEFAULTS or k.startswith("picked_"):
            g[k] = v
    opts = {}
    saved = state.get("options") or {}
    for o in OPTIONS:
        s = copy.deepcopy(o.defaults)
        for k, v in (saved.get(o.key) or {}).items():
            if k in s:
                s[k] = v
        if s.get("tie") not in o.ties:
            s["tie"] = o.defaults.get("tie", "None")
            if s["tie"] not in o.ties:
                s["tie"] = "None"
        opts[o.key] = s
    return {"global": g, "options": opts}


def load():
    data = _read(SETTINGS_FILE, {})
    state = normalise(data.get("current"))
    presets = data.get("presets") or {}
    return state, presets


def save(state, presets):
    return _write(SETTINGS_FILE, {"current": state, "presets": presets})


# ------------------------------------------------------------ history

def load_history():
    return _read(HISTORY_FILE, {})


def save_history(hist):
    return _write(HISTORY_FILE, hist)
