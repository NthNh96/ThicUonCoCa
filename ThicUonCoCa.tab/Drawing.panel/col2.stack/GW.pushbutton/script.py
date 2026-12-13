# -*- coding: utf-8 -*-
"""Auto-draw and sync Revit native 2D Insulation Batting lines along Core Centerlines
of GW walls (parameter '壁 GW文字' containing 'G') from BOTH Host and visible Revit Link models,
stopping cleanly at door frames and pocket sliding doors without duplicates across repeated runs
(Revit 2024 / pyRevit 7.0).
"""
from __future__ import division, print_function

import json
import math

from System import Guid, String
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    BoundingBoxIntersectsFilter,
    BuiltInCategory,
    BuiltInParameter,
    CopyPasteOptions,
    CurveElement,
    ElementId,
    ElementTransformUtils,
    FailureProcessingResult,
    FailureSeverity,
    FamilyInstance,
    FilteredElementCollector,
    GeometryInstance,
    GraphicsStyle,
    GraphicsStyleType,
    HostObjectUtils,
    IFailuresPreprocessor,
    Level,
    Line,
    LocationCurve,
    LocationPoint,
    MaterialFunctionAssignment,
    Opening,
    Options,
    Outline,
    PlanViewPlane,
    PlanViewRange,
    PlanarFace,
    RevitLinkInstance,
    ShellLayerType,
    Solid,
    SolidCurveIntersectionMode,
    SolidCurveIntersectionOptions,
    StorageType,
    SubTransaction,
    Transaction,
    Transform,
    View,
    ViewDetailLevel,
    ViewPlan,
    ViewType,
    Wall,
    WallKind,
    WallLocationLine,
    XYZ,
)
from Autodesk.Revit.DB.ExtensibleStorage import (
    AccessLevel,
    DataStorage,
    Entity,
    Schema,
    SchemaBuilder,
)
from Autodesk.Revit.UI import PostableCommand, RevitCommandId

from pyrevit import DB, EXEC_PARAMS, forms, revit, script

from revit_compat import (
    get_element_name,
    get_id_val,
    get_view_elevation,
    is_valid_plan_view,
    mm_to_feet,
)

doc = revit.doc
uidoc = revit.uidoc
logger = script.get_logger()

# ---------------------------------------------------------------------------
# Defaults & Tolerances
# ---------------------------------------------------------------------------

DEFAULT_PARAM_NAME = u"壁 GW文字"
DEFAULT_KEYWORD = u"G"
DEFAULT_WIDTH_MM = 50.0
DEFAULT_BULGE_RATIO = 2.0
DEFAULT_USE_CORE_WIDTH = False
DEFAULT_INCLUDE_HOST = True
DEFAULT_INCLUDE_LINKS = True

TOL_DIST = 1e-4                         # ~0.03 mm
MIN_SEGMENT_FT = mm_to_feet(20.0)       # ignore tiny slivers < 20 mm
MATCH_ENDPOINT_TOL_FT = mm_to_feet(1.0) # unchanged curve match tolerance
ADOPT_PERP_TOL_FT = mm_to_feet(15.0)    # adopt existing insulation on same GW core line
ADOPT_OVERLAP_MIN_FT = mm_to_feet(10.0)
MERGE_INTERVAL_GAP_FT = mm_to_feet(5.0)
BBOX_MATCH_PAD_FT = mm_to_feet(35.0)
Z_BAND_EPS_FT = mm_to_feet(15.0)        # prevent walls on adjacent floors from bleeding in
CROP_PAD_FT = mm_to_feet(50.0)
WIDTH_TOL_FT = mm_to_feet(0.2)
BULGE_TOL = 1e-3

INSULATION_LINING_BASE = getattr(DB, "InsulationLiningBase", None)

# ExtensibleStorage Schemas
_DS_SCHEMA_GUID = Guid("E8B31F44-6C2A-4D7E-9A15-7B0C4D82F901")
_DS_SCHEMA_NAME = "ThicUonCoCa_GW_Insulation_Registry"
_DS_FIELD_JSON = "ViewLinesJson"

_TAG_SCHEMA_GUID = Guid("F1C92A73-8B41-4E9C-A236-5D1E9B04C812")
_TAG_SCHEMA_NAME = "ThicUonCoCa_GW_Insulation_Tag"
_TAG_FIELD_KEY = "ToolKey"
_TAG_FIELD_WALL_UID = "WallUniqueId"
_TAG_KEY_VALUE = u"GW_INSULATION"


# ---------------------------------------------------------------------------
# Basic Helpers
# ---------------------------------------------------------------------------

def to_unicode(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)
    except Exception:
        return u""


def safe_unichr(code):
    try:
        return unichr(code)
    except NameError:
        return chr(code)


def normalize_for_match(text):
    """Convert full-width spaces & ASCII characters to half-width and collapse spaces."""
    s = to_unicode(text).replace(u"\u3000", u" ").strip()
    chars = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            chars.append(safe_unichr(code - 0xFEE0))
        else:
            chars.append(ch)
    return u" ".join(u"".join(chars).split())


def get_cat_id_val(elem):
    if elem is None:
        return -1
    try:
        cat = elem.Category
        if cat is not None:
            return get_id_val(cat.Id)
    except Exception:
        pass
    return -1


class WarningSwallower(IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        try:
            for fma in list(failuresAccessor.GetFailureMessages()):
                if fma.GetSeverity() == FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(fma)
        except Exception:
            pass
        return FailureProcessingResult.Continue


# ---------------------------------------------------------------------------
# Settings & Optional Shift+Click Config Dialog
# ---------------------------------------------------------------------------

def load_settings():
    cfg = script.get_config("gw_insulation")
    param_name = to_unicode(cfg.get_option("param_name", DEFAULT_PARAM_NAME)).strip() or DEFAULT_PARAM_NAME
    keyword = to_unicode(cfg.get_option("keyword", DEFAULT_KEYWORD)).strip() or DEFAULT_KEYWORD
    try:
        width_mm = float(cfg.get_option("width_mm", DEFAULT_WIDTH_MM))
        if width_mm <= 0.0:
            width_mm = DEFAULT_WIDTH_MM
    except Exception:
        width_mm = DEFAULT_WIDTH_MM
    try:
        bulge_ratio = float(cfg.get_option("bulge_ratio", DEFAULT_BULGE_RATIO))
        if bulge_ratio <= 0.0:
            bulge_ratio = DEFAULT_BULGE_RATIO
    except Exception:
        bulge_ratio = DEFAULT_BULGE_RATIO
    try:
        use_core_width = bool(cfg.get_option("use_core_width", DEFAULT_USE_CORE_WIDTH))
    except Exception:
        use_core_width = DEFAULT_USE_CORE_WIDTH
    try:
        include_host = bool(cfg.get_option("include_host", DEFAULT_INCLUDE_HOST))
    except Exception:
        include_host = DEFAULT_INCLUDE_HOST
    try:
        include_links = bool(cfg.get_option("include_links", DEFAULT_INCLUDE_LINKS))
    except Exception:
        include_links = DEFAULT_INCLUDE_LINKS

    if not include_host and not include_links:
        include_host = True
        include_links = True

    return {
        "param_name": param_name,
        "keyword": keyword,
        "width_mm": width_mm,
        "bulge_ratio": bulge_ratio,
        "use_core_width": use_core_width,
        "include_host": include_host,
        "include_links": include_links,
    }


def save_settings(settings):
    cfg = script.get_config("gw_insulation")
    cfg.param_name = settings["param_name"]
    cfg.keyword = settings["keyword"]
    cfg.width_mm = settings["width_mm"]
    cfg.bulge_ratio = settings["bulge_ratio"]
    cfg.use_core_width = settings["use_core_width"]
    cfg.include_host = settings["include_host"]
    cfg.include_links = settings["include_links"]
    script.save_config()


class GWConfigWindow(forms.WPFWindow):
    def __init__(self, xaml_path, current_settings):
        super(GWConfigWindow, self).__init__(xaml_path)
        self.result = None
        self._apply_to_ui(current_settings)

        self.chk_use_core_width.Checked += self._on_toggle_core
        self.chk_use_core_width.Unchecked += self._on_toggle_core
        self.btn_reset.Click += self._on_reset
        self.btn_cancel.Click += self._on_cancel
        self.btn_run.Click += self._on_run

    def _apply_to_ui(self, st):
        self.chk_include_host.IsChecked = bool(st["include_host"])
        self.chk_include_links.IsChecked = bool(st["include_links"])
        self.txt_param_name.Text = st["param_name"]
        self.txt_keyword.Text = st["keyword"]
        self.txt_width_mm.Text = "{:g}".format(st["width_mm"])
        self.txt_bulge_ratio.Text = "{:g}".format(st["bulge_ratio"])
        self.chk_use_core_width.IsChecked = bool(st["use_core_width"])
        self.txt_width_mm.IsEnabled = not bool(st["use_core_width"])

    def _on_toggle_core(self, sender, args):
        self.txt_width_mm.IsEnabled = not bool(self.chk_use_core_width.IsChecked)

    def _on_reset(self, sender, args):
        self._apply_to_ui({
            "param_name": DEFAULT_PARAM_NAME,
            "keyword": DEFAULT_KEYWORD,
            "width_mm": DEFAULT_WIDTH_MM,
            "bulge_ratio": DEFAULT_BULGE_RATIO,
            "use_core_width": DEFAULT_USE_CORE_WIDTH,
            "include_host": DEFAULT_INCLUDE_HOST,
            "include_links": DEFAULT_INCLUDE_LINKS,
        })

    def _on_cancel(self, sender, args):
        self.result = None
        self.Close()

    def _on_run(self, sender, args):
        include_host = bool(self.chk_include_host.IsChecked)
        include_links = bool(self.chk_include_links.IsChecked)
        if not include_host and not include_links:
            forms.alert(
                u"Vui lòng chọn ít nhất một nguồn dữ liệu (file Host hoặc file Revit Link).",
                title=u"GW Insulation",
            )
            return

        param_name = to_unicode(self.txt_param_name.Text).strip()
        keyword = to_unicode(self.txt_keyword.Text).strip()
        if not param_name or not keyword:
            forms.alert(u"Tên Parameter và ký tự lọc không được để trống.", title=u"GW Insulation")
            return

        try:
            width_mm = float(to_unicode(self.txt_width_mm.Text).strip().replace(",", "."))
            if width_mm <= 0.0:
                raise ValueError()
        except Exception:
            forms.alert(u"Insulation Width (mm) phải là số dương.", title=u"GW Insulation")
            return

        try:
            bulge_ratio = float(to_unicode(self.txt_bulge_ratio.Text).strip().replace(",", "."))
            if bulge_ratio <= 0.0:
                raise ValueError()
        except Exception:
            forms.alert(u"Insulation Bulge Ratio phải là số dương.", title=u"GW Insulation")
            return

        self.result = {
            "param_name": param_name,
            "keyword": keyword,
            "width_mm": width_mm,
            "bulge_ratio": bulge_ratio,
            "use_core_width": bool(self.chk_use_core_width.IsChecked),
            "include_host": include_host,
            "include_links": include_links,
        }
        self.Close()


# ---------------------------------------------------------------------------
# ExtensibleStorage Registry & Element Tagging
# ---------------------------------------------------------------------------

def _get_or_create_ds_schema():
    schema = Schema.Lookup(_DS_SCHEMA_GUID)
    if schema is not None:
        return schema
    sb = SchemaBuilder(_DS_SCHEMA_GUID)
    sb.SetReadAccessLevel(AccessLevel.Public)
    sb.SetWriteAccessLevel(AccessLevel.Public)
    sb.SetSchemaName(_DS_SCHEMA_NAME)
    sb.AddSimpleField(_DS_FIELD_JSON, String)
    return sb.Finish()


def _get_or_create_tag_schema():
    schema = Schema.Lookup(_TAG_SCHEMA_GUID)
    if schema is not None:
        return schema
    sb = SchemaBuilder(_TAG_SCHEMA_GUID)
    sb.SetReadAccessLevel(AccessLevel.Public)
    sb.SetWriteAccessLevel(AccessLevel.Public)
    sb.SetSchemaName(_TAG_SCHEMA_NAME)
    sb.AddSimpleField(_TAG_FIELD_KEY, String)
    sb.AddSimpleField(_TAG_FIELD_WALL_UID, String)
    return sb.Finish()


def _find_registry_datastorage(document):
    schema = Schema.Lookup(_DS_SCHEMA_GUID)
    if schema is None:
        return None
    for ds in FilteredElementCollector(document).OfClass(DataStorage):
        try:
            ent = ds.GetEntity(schema)
            if ent.IsValid():
                return ds
        except Exception:
            continue
    return None


def read_view_registry(document):
    """Return dict {view_unique_id: [line_unique_id, ...]} stored in DataStorage."""
    schema = Schema.Lookup(_DS_SCHEMA_GUID)
    if schema is None:
        return {}
    ds = _find_registry_datastorage(document)
    if ds is None:
        return {}
    try:
        ent = ds.GetEntity(schema)
        if not ent.IsValid():
            return {}
        raw = ent.Get[String](_DS_FIELD_JSON)
        if not raw:
            return {}
        data = json.loads(to_unicode(raw))
        if isinstance(data, dict):
            return data
    except Exception as ex:
        logger.debug("Read GW DataStorage failed: {}".format(ex))
    return {}


def write_view_registry(document, registry_dict):
    """Persist dict {view_unique_id: [line_unique_id, ...]} into DataStorage (inside Transaction)."""
    try:
        schema = _get_or_create_ds_schema()
        ds = _find_registry_datastorage(document)
        if ds is None:
            ds = DataStorage.Create(document)
        ent = Entity(schema)
        payload = json.dumps(registry_dict, ensure_ascii=False)
        ent.Set[String](_DS_FIELD_JSON, String(payload))
        ds.SetEntity(ent)
    except Exception as ex:
        logger.debug("Write GW DataStorage failed: {}".format(ex))


def is_gw_tagged_element(elem):
    try:
        schema = Schema.Lookup(_TAG_SCHEMA_GUID)
        if schema is None:
            return False
        ent = elem.GetEntity(schema)
        if not ent.IsValid():
            return False
        key_val = ent.Get[String](_TAG_FIELD_KEY)
        return to_unicode(key_val) == _TAG_KEY_VALUE
    except Exception:
        return False


def tag_gw_element(elem, wall_uid):
    try:
        schema = _get_or_create_tag_schema()
        ent = Entity(schema)
        ent.Set[String](_TAG_FIELD_KEY, String(_TAG_KEY_VALUE))
        ent.Set[String](_TAG_FIELD_WALL_UID, String(to_unicode(wall_uid)))
        elem.SetEntity(ent)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Plan View Z-Band, CropBox & RevitLinkInstance Discovery
# ---------------------------------------------------------------------------

def _get_sorted_levels(document):
    levels = []
    try:
        for lvl in FilteredElementCollector(document).OfClass(Level):
            levels.append((lvl.Elevation, lvl))
        levels.sort(key=lambda item: item[0])
    except Exception:
        pass
    return levels


def _resolve_plan_range_plane_z(document, view, vr, plane_enum, base_z, levels_sorted, default_offset_ft):
    """Resolve a PlanViewPlane (CutPlane / BottomClipPlane / TopClipPlane) to a Host Z elevation."""
    try:
        lid = vr.GetLevelId(plane_enum)
        offset = vr.GetOffset(plane_enum)
    except Exception:
        return base_z + default_offset_ft

    if lid is not None and lid != ElementId.InvalidElementId:
        # Check special sentinel ElementIds on PlanViewRange
        unlimited_id = getattr(PlanViewRange, "Unlimited", None)
        current_id = getattr(PlanViewRange, "Current", None)
        above_id = getattr(PlanViewRange, "LevelAbove", None)
        below_id = getattr(PlanViewRange, "LevelBelow", None)

        if unlimited_id is not None and lid == unlimited_id:
            return None  # caller handles Unlimited safely per view type
        if current_id is not None and lid == current_id:
            return base_z + offset
        if above_id is not None and lid == above_id:
            for elev, _ in levels_sorted:
                if elev > base_z + mm_to_feet(50.0):
                    return elev + offset
            return base_z + mm_to_feet(3500.0) + offset
        if below_id is not None and lid == below_id:
            below_elev = None
            for elev, _ in levels_sorted:
                if elev < base_z - mm_to_feet(50.0):
                    below_elev = elev
            if below_elev is not None:
                return below_elev + offset
            return base_z - mm_to_feet(3500.0) + offset

        lvl = document.GetElement(lid)
        if isinstance(lvl, Level):
            return lvl.Elevation + offset

    return base_z + offset


def get_plan_view_z_band(document, view):
    """Return (z_lo, z_hi, cut_z) in Host feet for filtering walls visible in this Plan view."""
    base_z = get_view_elevation(view)
    if isinstance(view, ViewPlan):
        try:
            vr = view.GetViewRange()
            levels_sorted = _get_sorted_levels(document)
            cut_z = _resolve_plan_range_plane_z(
                document, view, vr, PlanViewPlane.CutPlane, base_z, levels_sorted, mm_to_feet(1200.0)
            )
            if cut_z is None:
                cut_z = base_z + mm_to_feet(1200.0)

            bottom_z = _resolve_plan_range_plane_z(
                document, view, vr, PlanViewPlane.BottomClipPlane, base_z, levels_sorted, 0.0
            )
            top_z = _resolve_plan_range_plane_z(
                document, view, vr, PlanViewPlane.TopClipPlane, base_z, levels_sorted, mm_to_feet(2300.0)
            )

            if view.ViewType == ViewType.CeilingPlan:
                z_lo = cut_z
                z_hi = top_z if top_z is not None else (cut_z + mm_to_feet(2500.0))
                if z_hi <= z_lo + mm_to_feet(50.0):
                    z_hi = z_lo + mm_to_feet(2000.0)
                return z_lo, z_hi, cut_z

            # FloorPlan / AreaPlan / EngineeringPlan: walls visible between Bottom and CutPlane
            z_lo = bottom_z if bottom_z is not None else base_z
            z_hi = cut_z
            if z_lo >= z_hi - mm_to_feet(50.0):
                z_lo = z_hi - mm_to_feet(1200.0)
            return z_lo, z_hi, cut_z
        except Exception:
            pass

    cut_z = base_z + mm_to_feet(1200.0)
    return base_z, cut_z, cut_z


def get_view_crop_info(view):
    """Return dict describing active CropBox in View local XY, or None if CropBox inactive."""
    try:
        if not view.CropBoxActive:
            return None
        cb = view.CropBox
        if cb is None or cb.Transform is None:
            return None
        tf = cb.Transform
        inv_tf = tf.Inverse
        return {
            "min_x": min(cb.Min.X, cb.Max.X),
            "max_x": max(cb.Min.X, cb.Max.X),
            "min_y": min(cb.Min.Y, cb.Max.Y),
            "max_y": max(cb.Min.Y, cb.Max.Y),
            "tf": tf,
            "inv_tf": inv_tf,
        }
    except Exception:
        return None


def segment_intersects_crop_2d(p0_host, p1_host, z_ref, crop_info, pad_ft=CROP_PAD_FT):
    """Liang-Barsky 2D segment-rectangle intersection in View CropBox local coordinates."""
    if crop_info is None:
        return True
    try:
        inv_tf = crop_info["inv_tf"]
        q0 = inv_tf.OfPoint(XYZ(p0_host.X, p0_host.Y, z_ref))
        q1 = inv_tf.OfPoint(XYZ(p1_host.X, p1_host.Y, z_ref))
    except Exception:
        return True

    xmin = crop_info["min_x"] - pad_ft
    xmax = crop_info["max_x"] + pad_ft
    ymin = crop_info["min_y"] - pad_ft
    ymax = crop_info["max_y"] + pad_ft

    dx = q1.X - q0.X
    dy = q1.Y - q0.Y
    t0 = 0.0
    t1 = 1.0

    for p, q in (
        (-dx, q0.X - xmin),
        (dx, xmax - q0.X),
        (-dy, q0.Y - ymin),
        (dy, ymax - q0.Y),
    ):
        if abs(p) < 1e-12:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def build_link_outline(link_inv_tf, z_lo, z_hi, crop_info):
    """Build a Link-space Outline from active View CropBox & Z band for fast spatial pre-filtering."""
    if crop_info is None:
        return None
    try:
        cb_tf = crop_info["tf"]
        pad_xy = mm_to_feet(1500.0)
        pad_z = mm_to_feet(1500.0)
        xs = (crop_info["min_x"] - pad_xy, crop_info["max_x"] + pad_xy)
        ys = (crop_info["min_y"] - pad_xy, crop_info["max_y"] + pad_xy)
        zs_host = (z_lo - pad_z, z_hi + pad_z)

        pts_link = []
        for vx in xs:
            for vy in ys:
                hp_xy = cb_tf.OfPoint(XYZ(vx, vy, 0.0))
                for hz in zs_host:
                    pts_link.append(link_inv_tf.OfPoint(XYZ(hp_xy.X, hp_xy.Y, hz)))

        eps = mm_to_feet(50.0)
        p_min = XYZ(
            min(p.X for p in pts_link) - eps,
            min(p.Y for p in pts_link) - eps,
            min(p.Z for p in pts_link) - eps,
        )
        p_max = XYZ(
            max(p.X for p in pts_link) + eps,
            max(p.Y for p in pts_link) + eps,
            max(p.Z for p in pts_link) + eps,
        )
        if p_max.X > p_min.X and p_max.Y > p_min.Y and p_max.Z > p_min.Z:
            return Outline(p_min, p_max)
    except Exception:
        pass
    return None


def collect_visible_link_contexts(document, view, z_lo, z_hi, crop_info):
    """Collect all loaded, visible RevitLinkInstance contexts in the active view."""
    contexts = []
    try:
        link_insts = list(
            FilteredElementCollector(document, view.Id)
            .OfClass(RevitLinkInstance)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        return contexts

    for li in link_insts:
        try:
            if li.IsHidden(view):
                continue
        except Exception:
            pass
        try:
            if li.get_BoundingBox(view) is None:
                continue
        except Exception:
            pass
        try:
            ldoc = li.GetLinkDocument()
            if ldoc is None:
                continue
            tf = li.GetTotalTransform()
            inv_tf = tf.Inverse
        except Exception:
            continue

        outline = build_link_outline(inv_tf, z_lo, z_hi, crop_info)
        contexts.append({
            "link_inst": li,
            "link_doc": ldoc,
            "tf": tf,
            "inv_tf": inv_tf,
            "link_uid": to_unicode(li.UniqueId),
            "name": get_element_name(li),
            "outline": outline,
        })
    return contexts


def get_element_host_z_range(elem, tf=None):
    """Return (z_min, z_max) of elem's model BoundingBox transformed into Host coordinates."""
    try:
        bb = elem.get_BoundingBox(None)
    except Exception:
        bb = None
    if bb is None:
        return None, None
    if tf is None or tf.IsIdentity:
        if (bb.Max.Z - bb.Min.Z) > TOL_DIST:
            return bb.Min.Z, bb.Max.Z
        return None, None
    zs = []
    for x in (bb.Min.X, bb.Max.X):
        for y in (bb.Min.Y, bb.Max.Y):
            for z in (bb.Min.Z, bb.Max.Z):
                zs.append(tf.OfPoint(XYZ(x, y, z)).Z)
    z0 = min(zs)
    z1 = max(zs)
    if (z1 - z0) > TOL_DIST:
        return z0, z1
    return None, None


# ---------------------------------------------------------------------------
# Wall Parameter Filtering & Core Centerline Geometry (Host & Link)
# ---------------------------------------------------------------------------

def _read_param_str(elem, target_name):
    if elem is None:
        return None
    # Direct exact lookup first
    try:
        p = elem.LookupParameter(target_name)
        if p is not None and p.HasValue:
            val = p.AsString()
            if val is None:
                val = p.AsValueString()
            if val is not None:
                return to_unicode(val)
    except Exception:
        pass

    # Normalized lookup (handles full-width vs half-width spaces)
    target_norm = normalize_for_match(target_name).lower()
    target_compact = target_norm.replace(u" ", u"")
    try:
        for p in elem.Parameters:
            try:
                defn = p.Definition
                if defn is None or not defn.Name:
                    continue
                pname_norm = normalize_for_match(defn.Name).lower()
                if pname_norm == target_norm or pname_norm.replace(u" ", u"") == target_compact:
                    if p.HasValue:
                        val = p.AsString()
                        if val is None:
                            val = p.AsValueString()
                        if val is not None:
                            return to_unicode(val)
            except Exception:
                continue
    except Exception:
        pass
    return None


def wall_matches_gw_filter(wall, param_name, keyword):
    """Return True if wall (Type first, then Instance) has param_name containing keyword."""
    kw_norm = normalize_for_match(keyword).upper()
    if not kw_norm:
        return False

    wt = None
    try:
        wt = wall.WallType
    except Exception:
        wt = None

    val = _read_param_str(wt, param_name)
    if val is None or not val.strip():
        val = _read_param_str(wall, param_name)

    if not val:
        return False

    val_norm = normalize_for_match(val).upper()
    return kw_norm in val_norm


def _is_non_curtain_wall(w):
    try:
        if w.WallType and w.WallType.Kind == WallKind.Curtain:
            return False
    except Exception:
        pass
    try:
        if w.CurtainGrid is not None:
            return False
    except Exception:
        pass
    return True


def get_visible_host_gw_walls(document, view, param_name, keyword):
    """Collect visible, non-curtain Basic Walls in Host view matching the GW parameter filter."""
    collector = (
        FilteredElementCollector(document, view.Id)
        .OfCategory(BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
    )

    candidate_walls = []
    seen_ids = set()

    def _add_candidate(w):
        if not isinstance(w, Wall):
            return
        wid = get_id_val(w.Id)
        if wid in seen_ids:
            return
        seen_ids.add(wid)
        candidate_walls.append(w)

    for el in collector:
        if not isinstance(el, Wall):
            continue
        try:
            if el.IsHidden(view):
                continue
        except Exception:
            pass
        if el.get_BoundingBox(view) is None:
            continue

        is_stacked = False
        try:
            is_stacked = bool(el.IsStackedWall)
        except Exception:
            is_stacked = False

        if is_stacked:
            try:
                for mid in el.GetStackedWallMemberIds():
                    m_el = document.GetElement(mid)
                    if isinstance(m_el, Wall):
                        _add_candidate(m_el)
            except Exception:
                pass
            continue

        _add_candidate(el)

    gw_walls = []
    for w in candidate_walls:
        if not _is_non_curtain_wall(w):
            continue
        if wall_matches_gw_filter(w, param_name, keyword):
            gw_walls.append(w)

    return gw_walls


def get_visible_link_gw_walls(link_ctx, z_lo, z_hi, param_name, keyword):
    """Collect non-curtain GW Basic Walls from a RevitLinkInstance intersecting Host View Z-band."""
    ldoc = link_ctx["link_doc"]
    tf = link_ctx["tf"]
    outline = link_ctx["outline"]

    col = (
        FilteredElementCollector(ldoc)
        .OfCategory(BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
    )
    if outline is not None:
        try:
            col = col.WherePasses(BoundingBoxIntersectsFilter(outline))
        except Exception:
            pass

    candidate_walls = []
    seen_ids = set()

    def _add_candidate(w):
        if not isinstance(w, Wall):
            return
        wid = get_id_val(w.Id)
        if wid in seen_ids:
            return
        seen_ids.add(wid)
        candidate_walls.append(w)

    for el in col:
        if not isinstance(el, Wall):
            continue
        is_stacked = False
        try:
            is_stacked = bool(el.IsStackedWall)
        except Exception:
            is_stacked = False

        if is_stacked:
            try:
                for mid in el.GetStackedWallMemberIds():
                    m_el = ldoc.GetElement(mid)
                    if isinstance(m_el, Wall):
                        _add_candidate(m_el)
            except Exception:
                pass
            continue

        _add_candidate(el)

    gw_walls = []
    for w in candidate_walls:
        if not _is_non_curtain_wall(w):
            continue
        if not wall_matches_gw_filter(w, param_name, keyword):
            continue

        # Filter strictly by Host Plan View Z-band (avoids pulling walls from floors above/below)
        hz0, hz1 = get_element_host_z_range(w, tf)
        if hz0 is None or hz1 is None:
            continue
        if hz1 <= z_lo + Z_BAND_EPS_FT or hz0 >= z_hi - Z_BAND_EPS_FT:
            continue

        gw_walls.append(w)

    return gw_walls


def _get_core_center_from_exterior(wall):
    """Return (core_center_from_ext, core_width, total_width) in feet from CompoundStructure."""
    wt = wall.WallType
    cs = wt.GetCompoundStructure() if wt else None
    if cs is None:
        w = wall.Width if wall.Width > 1e-9 else 0.0
        return 0.5 * w, w, w

    layer_count = cs.LayerCount
    if layer_count <= 0:
        w = wall.Width if wall.Width > 1e-9 else 0.0
        return 0.5 * w, w, w

    cursor = 0.0
    layer_spans = []
    for i in range(layer_count):
        lw = cs.GetLayerWidth(i)
        fn = cs.GetLayerFunction(i)
        layer_spans.append((cursor, cursor + lw, fn))
        cursor += lw

    total_width = cursor
    if total_width <= 1e-9:
        w = wall.Width if wall.Width > 1e-9 else 0.0
        return 0.5 * w, w, w

    try:
        first_core = cs.GetFirstCoreLayerIndex()
        last_core = cs.GetLastCoreLayerIndex()
        if 0 <= first_core <= last_core < layer_count:
            c_start = layer_spans[first_core][0]
            c_end = layer_spans[last_core][1]
            core_w = c_end - c_start
            if core_w > 1e-9:
                return 0.5 * (c_start + c_end), core_w, total_width
    except Exception:
        pass

    struct_spans = [sp for sp in layer_spans if sp[2] == MaterialFunctionAssignment.Structure]
    if struct_spans:
        s_start = min(sp[0] for sp in struct_spans)
        s_end = max(sp[1] for sp in struct_spans)
        return 0.5 * (s_start + s_end), (s_end - s_start), total_width

    return 0.5 * total_width, total_width, total_width


def _get_exterior_side_face_point(wall):
    """Return a 3D point on the Exterior planar side face of the wall, or None."""
    try:
        refs = HostObjectUtils.GetSideFaces(wall, ShellLayerType.Exterior)
        if refs and len(refs) > 0:
            geom_obj = wall.GetGeometryObjectFromReference(refs[0])
            if isinstance(geom_obj, PlanarFace):
                return geom_obj.Origin
    except Exception:
        pass
    return None


def compute_wall_core_geometry(wall, source_doc, link_ctx=None):
    """Return dict describing the wall's straight Core Centerline in both source & Host XY.

    For Host walls: link_ctx is None and source == Host coordinates.
    For Link walls: src_* fields live in Link native coordinates, while p0/p1/u_dir live in Host XY.
    """
    loc = wall.Location
    if not isinstance(loc, LocationCurve):
        return None
    curve = loc.Curve
    if not isinstance(curve, Line):
        return None

    p0 = curve.GetEndPoint(0)
    p1 = curve.GetEndPoint(1)
    seg_vec = p1 - p0
    seg_xy = XYZ(seg_vec.X, seg_vec.Y, 0.0)
    length = seg_xy.GetLength()
    if length < TOL_DIST:
        return None

    src_u_dir = seg_xy.Normalize()

    ext_dir = None
    try:
        ori = wall.Orientation
        ori_xy = XYZ(ori.X, ori.Y, 0.0)
        if ori_xy.GetLength() > 1e-9:
            ext_dir = ori_xy.Normalize()
    except Exception:
        ext_dir = None

    if ext_dir is None:
        ext_dir = XYZ(-src_u_dir.Y, src_u_dir.X, 0.0)

    core_from_ext, core_w, total_w = _get_core_center_from_exterior(wall)
    ext_face_pt = _get_exterior_side_face_point(wall)

    if ext_face_pt is not None:
        loc_to_ext = (
            (ext_face_pt.X - p0.X) * ext_dir.X +
            (ext_face_pt.Y - p0.Y) * ext_dir.Y
        )
        shift_along_ext = loc_to_ext - core_from_ext
        shift_vec = ext_dir.Multiply(shift_along_ext)
        p0 = p0 + shift_vec
        p1 = p1 + shift_vec
    else:
        loc_line_int = int(WallLocationLine.WallCenterline)
        try:
            p_loc = wall.get_Parameter(BuiltInParameter.WALL_KEY_REF_PARAM)
            if p_loc and p_loc.HasValue:
                loc_line_int = p_loc.AsInteger()
        except Exception:
            pass

        if loc_line_int == int(WallLocationLine.CoreCenterline):
            loc_from_ext = core_from_ext
        elif loc_line_int == int(WallLocationLine.FinishFaceExterior):
            loc_from_ext = 0.0
        elif loc_line_int == int(WallLocationLine.FinishFaceInterior):
            loc_from_ext = total_w
        elif loc_line_int == int(WallLocationLine.CoreFaceExterior):
            loc_from_ext = core_from_ext - 0.5 * core_w
        elif loc_line_int == int(WallLocationLine.CoreFaceInterior):
            loc_from_ext = core_from_ext + 0.5 * core_w
        else:
            loc_from_ext = 0.5 * total_w

        shift_dist_inward = core_from_ext - loc_from_ext
        if abs(shift_dist_inward) > 1e-9:
            shift_vec = -ext_dir.Multiply(shift_dist_inward)
            p0 = p0 + shift_vec
            p1 = p1 + shift_vec

    src_p0 = XYZ(p0.X, p0.Y, 0.0)
    src_p1 = XYZ(p1.X, p1.Y, 0.0)

    is_link = (link_ctx is not None)
    if is_link:
        tf = link_ctx["tf"]
        inv_tf = link_ctx["inv_tf"]
        hp0 = tf.OfPoint(p0)
        hp1 = tf.OfPoint(p1)
        host_p0 = XYZ(hp0.X, hp0.Y, 0.0)
        host_p1 = XYZ(hp1.X, hp1.Y, 0.0)
        h_vec = host_p1 - host_p0
        h_len = h_vec.GetLength()
        if h_len < TOL_DIST:
            return None
        host_u_dir = h_vec.Normalize()
        wall_uid = u"LINK:{}|{}".format(link_ctx["link_uid"], to_unicode(wall.UniqueId))
    else:
        tf = Transform.Identity
        inv_tf = Transform.Identity
        host_p0 = src_p0
        host_p1 = src_p1
        h_len = length
        host_u_dir = src_u_dir
        wall_uid = to_unicode(wall.UniqueId)

    return {
        "wall": wall,
        "source_doc": source_doc,
        "is_link": is_link,
        "link_ctx": link_ctx,
        "tf": tf,
        "inv_tf": inv_tf,
        "wall_uid": wall_uid,
        # Source-document coordinates (used for solid/door geometry intersection)
        "src_p0": src_p0,
        "src_p1": src_p1,
        "src_z_ref": p0.Z,
        "src_length": length,
        "src_u_dir": src_u_dir,
        "src_n_dir": ext_dir,
        # Host coordinates (used for CropBox check, adoption, and drawing)
        "p0": host_p0,
        "p1": host_p1,
        "length": h_len,
        "u_dir": host_u_dir,
        "core_w": core_w,
        "total_w": total_w,
    }


# ---------------------------------------------------------------------------
# 1D Interval Algebra
# ---------------------------------------------------------------------------

def merge_intervals(intervals, gap_tol=0.0):
    if not intervals:
        return []
    cleaned = []
    for a, b in intervals:
        if b > a + TOL_DIST:
            cleaned.append([a, b])
    if not cleaned:
        return []
    cleaned.sort(key=lambda iv: iv[0])
    merged = [cleaned[0][:]]
    for a, b in cleaned[1:]:
        if a <= merged[-1][1] + gap_tol:
            if b > merged[-1][1]:
                merged[-1][1] = b
        else:
            merged.append([a, b])
    return [(iv[0], iv[1]) for iv in merged]


def complement_intervals(intervals, total_len):
    merged = merge_intervals(intervals, gap_tol=TOL_DIST)
    gaps = []
    cursor = 0.0
    for a, b in merged:
        a_c = max(0.0, min(total_len, a))
        b_c = max(0.0, min(total_len, b))
        if a_c > cursor + TOL_DIST:
            gaps.append((cursor, a_c))
        if b_c > cursor:
            cursor = b_c
    if total_len > cursor + TOL_DIST:
        gaps.append((cursor, total_len))
    return gaps


def subtract_intervals(base_len, exclusions, min_seg_len):
    """Subtract exclusion intervals from [0, base_len] and keep segments >= min_seg_len."""
    merged_ex = merge_intervals(exclusions, gap_tol=MERGE_INTERVAL_GAP_FT)
    rem = complement_intervals(merged_ex, base_len)
    return [(a, b) for (a, b) in rem if (b - a) >= min_seg_len]


# ---------------------------------------------------------------------------
# Solid Extraction & Door/Opening Exclusion Calculation (Host & Link)
# ---------------------------------------------------------------------------

def get_element_z_range(elem):
    try:
        bb = elem.get_BoundingBox(None)
        if bb is not None and (bb.Max.Z - bb.Min.Z) > TOL_DIST:
            return bb.Min.Z, bb.Max.Z
    except Exception:
        pass
    return None, None


def extract_solids(elem, geom_opt):
    """Extract all positive-volume 3D Solids from element (including GeometryInstances)."""
    solids = []
    try:
        geom = elem.get_Geometry(geom_opt)
    except Exception:
        return solids
    if geom is None:
        return solids

    def _walk(g_enum):
        for g_obj in g_enum:
            if isinstance(g_obj, Solid):
                try:
                    if g_obj.Volume > 1e-9 and g_obj.Faces.Size > 0:
                        solids.append(g_obj)
                except Exception:
                    pass
            elif isinstance(g_obj, GeometryInstance):
                try:
                    inst_geom = g_obj.GetInstanceGeometry()
                    if inst_geom is not None:
                        _walk(inst_geom)
                except Exception:
                    pass

    _walk(geom)
    return solids


def intersect_solids_with_line(solids, p0_xy, u_dir, length, offset_n_vec, z_val):
    """Intersect solids with line (p0_xy + offset_n_vec) at Z=z_val; return list of (t0, t1)."""
    if not solids or length < TOL_DIST:
        return []
    pt_a = XYZ(p0_xy.X + offset_n_vec.X, p0_xy.Y + offset_n_vec.Y, z_val)
    pt_b = XYZ(
        pt_a.X + u_dir.X * length,
        pt_a.Y + u_dir.Y * length,
        z_val,
    )
    if pt_a.DistanceTo(pt_b) < TOL_DIST:
        return []

    probe_line = Line.CreateBound(pt_a, pt_b)
    sci_opt = SolidCurveIntersectionOptions()
    sci_opt.ResultType = SolidCurveIntersectionMode.CurveSegmentsInside

    hits = []
    for solid in solids:
        try:
            res = solid.IntersectWithCurve(probe_line, sci_opt)
            if res is None or res.SegmentCount <= 0:
                continue
            for idx in range(res.SegmentCount):
                seg = res.GetCurveSegment(idx)
                if seg is None:
                    continue
                sa = seg.GetEndPoint(0)
                sb = seg.GetEndPoint(1)
                ta = (sa.X - pt_a.X) * u_dir.X + (sa.Y - pt_a.Y) * u_dir.Y
                tb = (sb.X - pt_a.X) * u_dir.X + (sb.Y - pt_a.Y) * u_dir.Y
                t_lo = max(0.0, min(length, min(ta, tb)))
                t_hi = max(0.0, min(length, max(ta, tb)))
                if t_hi > t_lo + TOL_DIST:
                    hits.append((t_lo, t_hi))
        except Exception:
            continue
    return hits


def project_bbox_along_wall(elem, p0_xy, u_dir):
    """Return (t_min, t_max) projection of elem's model BoundingBox onto wall axis, or None."""
    try:
        bb = elem.get_BoundingBox(None)
    except Exception:
        bb = None
    if bb is None:
        return None
    xs = (bb.Min.X, bb.Max.X)
    ys = (bb.Min.Y, bb.Max.Y)
    ts = []
    for x in xs:
        for y in ys:
            ts.append((x - p0_xy.X) * u_dir.X + (y - p0_xy.Y) * u_dir.Y)
    return min(ts), max(ts)


def get_insert_center_t(elem, p0_xy, u_dir, bb_span):
    try:
        loc = elem.Location
        if isinstance(loc, LocationPoint) and loc.Point is not None:
            pt = loc.Point
            return (pt.X - p0_xy.X) * u_dir.X + (pt.Y - p0_xy.Y) * u_dir.Y
    except Exception:
        pass
    if bb_span is not None:
        return 0.5 * (bb_span[0] + bb_span[1])
    return None


def get_door_width_fallback(door):
    """Read width (feet) from door Instance or Symbol parameters as last-resort fallback."""
    targets = [door]
    try:
        sym = getattr(door, "Symbol", None)
        if sym is not None:
            targets.append(sym)
    except Exception:
        pass

    bips = (
        BuiltInParameter.DOOR_WIDTH,
        BuiltInParameter.FAMILY_WIDTH_PARAM,
        BuiltInParameter.FAMILY_ROUGH_WIDTH_PARAM,
    )
    for obj in targets:
        for bip in bips:
            try:
                p = obj.get_Parameter(bip)
                if p and p.HasValue:
                    val = p.AsDouble()
                    if val > mm_to_feet(50.0):
                        return val
            except Exception:
                pass

    param_names = (u"Width", u"W", u"幅", u"開口幅", u"建具幅", u"有効開口幅")
    for obj in targets:
        for pname in param_names:
            try:
                p = obj.LookupParameter(pname)
                if p and p.HasValue:
                    val = p.AsDouble()
                    if val > mm_to_feet(50.0):
                        return val
            except Exception:
                pass
    return 0.0


def build_host_doors_map(document, view):
    """Map host_wall_id_int -> list of visible Door FamilyInstances in Host view."""
    host_map = {}
    col = (
        FilteredElementCollector(document, view.Id)
        .OfCategory(BuiltInCategory.OST_Doors)
        .WhereElementIsNotElementType()
    )
    for el in col:
        try:
            host = getattr(el, "Host", None)
            if host is not None:
                hid = get_id_val(host.Id)
                host_map.setdefault(hid, []).append(el)
        except Exception:
            continue
    return host_map


def build_link_doors_map(link_ctx, target_wall_id_set):
    """Map link_wall_id_int -> list of Door FamilyInstances hosted on target GW walls in Link."""
    host_map = {}
    if not target_wall_id_set:
        return host_map
    ldoc = link_ctx["link_doc"]
    outline = link_ctx["outline"]
    col = (
        FilteredElementCollector(ldoc)
        .OfCategory(BuiltInCategory.OST_Doors)
        .WhereElementIsNotElementType()
    )
    if outline is not None:
        try:
            col = col.WherePasses(BoundingBoxIntersectsFilter(outline))
        except Exception:
            pass

    for el in col:
        try:
            host = getattr(el, "Host", None)
            if host is not None:
                hid = get_id_val(host.Id)
                if hid in target_wall_id_set:
                    host_map.setdefault(hid, []).append(el)
        except Exception:
            continue
    return host_map


def collect_wall_inserts(source_doc, wall, doors_map):
    """Return deduplicated list of insert elements (Doors, Windows, Openings, Embedded Curtain Walls)."""
    inserts = []
    seen = set()

    def _add(el):
        if el is None:
            return
        eid = get_id_val(el.Id)
        if eid in seen:
            return
        seen.add(eid)
        inserts.append(el)

    try:
        for ins_id in wall.FindInserts(True, False, True, True):
            _add(source_doc.GetElement(ins_id))
    except Exception:
        pass

    for d in doors_map.get(get_id_val(wall.Id), []):
        _add(d)

    return inserts


def _compute_source_cut_z(winfo, host_cut_z):
    """Transform Host view cut_z into the wall's source document Z coordinate."""
    if not winfo["is_link"]:
        return host_cut_z
    try:
        tf = winfo["tf"]
        inv_tf = winfo["inv_tf"]
        mid_src = XYZ(
            0.5 * (winfo["src_p0"].X + winfo["src_p1"].X),
            0.5 * (winfo["src_p0"].Y + winfo["src_p1"].Y),
            winfo["src_z_ref"],
        )
        mid_host = tf.OfPoint(mid_src)
        cut_src = inv_tf.OfPoint(XYZ(mid_host.X, mid_host.Y, host_cut_z))
        return cut_src.Z
    except Exception:
        return host_cut_z


def compute_wall_insulation_segments(winfo, host_cut_z, doors_map, opt_fine, opt_view, settings):
    """Compute final insulation batting segments (in Host XY) along a GW wall's Core Centerline,
    excluding all door openings, door frames, pocket sliding door blades, and cut wall openings.
    Works seamlessly for both Host walls and Revit Link walls.
    """
    source_doc = winfo["source_doc"]
    wall = winfo["wall"]
    is_link = winfo["is_link"]
    tf = winfo["tf"]
    p0 = winfo["src_p0"]
    u_dir = winfo["src_u_dir"]
    n_dir = winfo["src_n_dir"]
    length = winfo["src_length"]
    core_w = winfo["core_w"]
    total_w = winfo["total_w"]

    src_cut_z = _compute_source_cut_z(winfo, host_cut_z)
    w_z0, w_z1 = get_element_z_range(wall)
    if w_z0 is not None and w_z1 is not None and (w_z1 - w_z0) > mm_to_feet(100.0):
        margin = mm_to_feet(50.0)
        if src_cut_z < w_z0 + margin or src_cut_z > w_z1 - margin:
            slice_z = w_z0 + min(mm_to_feet(1000.0), 0.5 * (w_z1 - w_z0))
        else:
            slice_z = src_cut_z
        low_z = w_z0 + min(mm_to_feet(500.0), 0.35 * (w_z1 - w_z0))
    else:
        slice_z = src_cut_z
        low_z = src_cut_z

    # Target insulation width for this wall
    if settings["use_core_width"] and core_w > mm_to_feet(5.0):
        target_width_ft = core_w
    else:
        target_width_ft = mm_to_feet(settings["width_mm"])
    target_bulge = settings["bulge_ratio"]

    def _to_host_xy(pt_src_xy):
        if not is_link:
            return XYZ(pt_src_xy.X, pt_src_xy.Y, 0.0)
        hp = tf.OfPoint(XYZ(pt_src_xy.X, pt_src_xy.Y, slice_z))
        return XYZ(hp.X, hp.Y, 0.0)

    inserts = collect_wall_inserts(source_doc, wall, doors_map)
    if not inserts:
        if length >= MIN_SEGMENT_FT:
            return [{
                "p0": _to_host_xy(p0),
                "p1": _to_host_xy(winfo["src_p1"]),
                "width_ft": target_width_ft,
                "bulge": target_bulge,
                "wall_uid": winfo["wall_uid"],
            }]
        return []

    # Step 1: Wall solid void gaps at slice_z (in source document coordinates)
    wall_solids = extract_solids(wall, opt_fine)
    wall_solid_hits = intersect_solids_with_line(wall_solids, p0, u_dir, length, XYZ.Zero, slice_z)
    if not wall_solid_hits and wall_solids and total_w > mm_to_feet(10.0):
        # Fallback if exact core centerline lies inside an air gap layer
        off = min(0.25 * total_w, mm_to_feet(25.0))
        wall_solid_hits.extend(
            intersect_solids_with_line(wall_solids, p0, u_dir, length, n_dir.Multiply(off), slice_z)
        )
        wall_solid_hits.extend(
            intersect_solids_with_line(wall_solids, p0, u_dir, length, n_dir.Multiply(-off), slice_z)
        )

    wall_void_gaps = complement_intervals(wall_solid_hits, length) if wall_solid_hits else []

    # Probe band strictly inside wall core (never reaching exterior face where surface sliding doors sit)
    band = min(0.30 * core_w, 0.25 * total_w, mm_to_feet(20.0)) if (core_w > 0 and total_w > 0) else 0.0
    if band > mm_to_feet(2.0):
        probe_offsets = [XYZ.Zero, n_dir.Multiply(band), n_dir.Multiply(-band)]
    else:
        probe_offsets = [XYZ.Zero]

    door_z_levels = [slice_z]
    if abs(low_z - slice_z) > mm_to_feet(100.0):
        door_z_levels.append(low_z)

    door_cat_int = int(BuiltInCategory.OST_Doors)
    win_cat_int = int(BuiltInCategory.OST_Windows)

    exclusions = []

    for ins in inserts:
        cat_int = get_cat_id_val(ins)
        is_door = (cat_int == door_cat_int)
        is_window = (cat_int == win_cat_int)
        is_opening = isinstance(ins, Opening)
        is_embedded_curtain = (
            isinstance(ins, Wall)
            and getattr(ins, "WallType", None) is not None
            and ins.WallType.Kind == WallKind.Curtain
        )

        if not (is_door or is_window or is_opening or is_embedded_curtain):
            continue

        bb_span = project_bbox_along_wall(ins, p0, u_dir)
        t_center = get_insert_center_t(ins, p0, u_dir, bb_span)
        if bb_span is None and t_center is None:
            continue

        match_lo = (bb_span[0] if bb_span else t_center) - BBOX_MATCH_PAD_FT
        match_hi = (bb_span[1] if bb_span else t_center) + BBOX_MATCH_PAD_FT

        # Signal 1: Matching void gaps in wall solid at cut plane
        gap_hits = []
        for g0, g1 in wall_void_gaps:
            if g1 < match_lo or g0 > match_hi:
                continue
            # Guard against falsely matching a wall-corner butt-join trim gap at t=0 or t=L
            touches_end = (g0 <= mm_to_feet(5.0)) or (g1 >= length - mm_to_feet(5.0))
            if touches_end and t_center is not None:
                if g0 <= mm_to_feet(5.0) and bb_span is not None and bb_span[0] > g1 + mm_to_feet(5.0):
                    continue
                if g1 >= length - mm_to_feet(5.0) and bb_span is not None and bb_span[1] < g0 - mm_to_feet(5.0):
                    continue
                if (g1 - g0) < (total_w + mm_to_feet(30.0)):
                    dist_to_gap = 0.0 if (g0 <= t_center <= g1) else min(abs(t_center - g0), abs(t_center - g1))
                    if dist_to_gap > mm_to_feet(250.0):
                        continue
            gap_hits.append((g0, g1))

        # For windows/openings/embedded curtain walls: only exclude if they actually cut the wall at cut_z
        if not is_door and not gap_hits:
            continue

        # Signal 2: Insert 3D & Plan-cut solids intersecting strictly inside wall core band
        # Note: opt_view belongs to Host doc, so only use opt_view for Host elements!
        solid_hits = []
        if isinstance(ins, FamilyInstance):
            ins_solids = extract_solids(ins, opt_fine)
            if (not is_link) and (opt_view is not None):
                view_solids = extract_solids(ins, opt_view)
                if view_solids:
                    ins_solids.extend(view_solids)
            z_list = door_z_levels if is_door else [slice_z]
            for zv in z_list:
                for off_vec in probe_offsets:
                    hits = intersect_solids_with_line(ins_solids, p0, u_dir, length, off_vec, zv)
                    for h0, h1 in hits:
                        if bb_span is None or (h1 >= match_lo and h0 <= match_hi):
                            solid_hits.append((h0, h1))

        combined = gap_hits + solid_hits
        if combined:
            d_min = max(0.0, min(iv[0] for iv in combined))
            d_max = min(length, max(iv[1] for iv in combined))
            if d_max > d_min + mm_to_feet(5.0):
                exclusions.append((d_min, d_max))
        elif is_door and t_center is not None:
            # Signal 3: Parameter width fallback for doors if geometry produced no hits
            w_fb = get_door_width_fallback(ins)
            if w_fb > mm_to_feet(50.0):
                d_min = max(0.0, t_center - 0.5 * w_fb)
                d_max = min(length, t_center + 0.5 * w_fb)
                if d_max > d_min + mm_to_feet(5.0):
                    exclusions.append((d_min, d_max))

    keep_intervals = subtract_intervals(length, exclusions, MIN_SEGMENT_FT)
    segments = []
    for t0, t1 in keep_intervals:
        sp0_src = XYZ(p0.X + u_dir.X * t0, p0.Y + u_dir.Y * t0, 0.0)
        sp1_src = XYZ(p0.X + u_dir.X * t1, p0.Y + u_dir.Y * t1, 0.0)
        segments.append({
            "p0": _to_host_xy(sp0_src),
            "p1": _to_host_xy(sp1_src),
            "width_ft": target_width_ft,
            "bulge": target_bulge,
            "wall_uid": winfo["wall_uid"],
        })
    return segments


def deduplicate_target_segments(segments):
    """Remove duplicate or overlapping collinear target segments (e.g. stacked/overlapping Host+Link walls)."""
    if len(segments) <= 1:
        return segments

    groups = []
    for seg in segments:
        p0 = seg["p0"]
        p1 = seg["p1"]
        dx = p1.X - p0.X
        dy = p1.Y - p0.Y
        seg_len = math.hypot(dx, dy)
        if seg_len < MIN_SEGMENT_FT:
            continue
        ux = dx / seg_len
        uy = dy / seg_len
        if ux < -1e-7 or (abs(ux) <= 1e-7 and uy < 0.0):
            ux = -ux
            uy = -uy

        matched = None
        for grp in groups:
            gux, guy = grp["dir"]
            if abs(ux * gux + uy * guy) >= 0.9999:
                ref_p = grp["ref"]
                rx = p0.X - ref_p.X
                ry = p0.Y - ref_p.Y
                proj = rx * gux + ry * guy
                perp = math.hypot(rx - proj * gux, ry - proj * guy)
                if perp <= mm_to_feet(2.0):
                    matched = grp
                    break

        if matched is not None:
            matched["items"].append(seg)
        else:
            groups.append({"dir": (ux, uy), "ref": p0, "items": [seg]})

    result = []
    for grp in groups:
        ux, uy = grp["dir"]
        ref = grp["ref"]
        intervals = []
        for seg in grp["items"]:
            s0 = (seg["p0"].X - ref.X) * ux + (seg["p0"].Y - ref.Y) * uy
            s1 = (seg["p1"].X - ref.X) * ux + (seg["p1"].Y - ref.Y) * uy
            intervals.append([min(s0, s1), max(s0, s1), seg])
        intervals.sort(key=lambda iv: iv[0])

        merged = [intervals[0][:]]
        for a, b, seg in intervals[1:]:
            last = merged[-1]
            # Merge only if truly overlapping (not separate door-split segments!)
            if a < last[1] - mm_to_feet(1.0) and abs(seg["width_ft"] - last[2]["width_ft"]) <= WIDTH_TOL_FT:
                if b > last[1]:
                    last[1] = b
            else:
                merged.append([a, b, seg])

        for a, b, seg in merged:
            if (b - a) >= MIN_SEGMENT_FT:
                result.append({
                    "p0": XYZ(ref.X + a * ux, ref.Y + a * uy, 0.0),
                    "p1": XYZ(ref.X + b * ux, ref.Y + b * uy, 0.0),
                    "width_ft": seg["width_ft"],
                    "bulge": seg["bulge"],
                    "wall_uid": seg["wall_uid"],
                })
    return result


# ---------------------------------------------------------------------------
# Native 2D Insulation Batting Detection, Cloning, Updating & Parameters
# ---------------------------------------------------------------------------

def get_insulation_width_param(elem):
    if elem is None:
        return None
    try:
        if hasattr(DB, "ParameterTypeId") and hasattr(DB.ParameterTypeId, "InsulationWidth"):
            p = elem.GetParameter(DB.ParameterTypeId.InsulationWidth)
            if p is not None:
                return p
    except Exception:
        pass
    try:
        p = elem.get_Parameter(BuiltInParameter.INSULATION_WIDTH)
        if p is not None:
            return p
    except Exception:
        pass
    for name in (u"Insulation Width", u"断熱材の幅"):
        try:
            p = elem.LookupParameter(name)
            if p is not None:
                return p
        except Exception:
            pass
    return None


def get_insulation_bulge_param(elem):
    if elem is None:
        return None
    try:
        if hasattr(DB, "ParameterTypeId") and hasattr(DB.ParameterTypeId, "InsulationScale"):
            p = elem.GetParameter(DB.ParameterTypeId.InsulationScale)
            if p is not None:
                return p
    except Exception:
        pass
    for bip_name in ("INSULATION_SCALE", "INSULATION_BULGE_RATIO"):
        bip = getattr(BuiltInParameter, bip_name, None)
        if bip is not None:
            try:
                p = elem.get_Parameter(bip)
                if p is not None:
                    return p
            except Exception:
                pass
    try:
        for p in elem.Parameters:
            try:
                if p.IsReadOnly or p.StorageType != StorageType.Double:
                    continue
                pname = to_unicode(p.Definition.Name).lower()
                if u"bulge" in pname or u"ふくらみ" in pname or u"比率" in pname:
                    return p
            except Exception:
                continue
    except Exception:
        pass
    return None


def is_insulation_batting_element(elem):
    """Return True if elem is a 2D view-specific Insulation Batting line."""
    if elem is None:
        return False
    if INSULATION_LINING_BASE is not None and isinstance(elem, INSULATION_LINING_BASE):
        return False
    try:
        if elem.OwnerViewId is None or elem.OwnerViewId == ElementId.InvalidElementId:
            return False
    except Exception:
        return False

    if get_insulation_width_param(elem) is not None:
        return True

    if get_cat_id_val(elem) == int(BuiltInCategory.OST_InsulationLines):
        return True

    if isinstance(elem, CurveElement):
        try:
            ls = elem.LineStyle
            if ls is not None:
                gs_cat = getattr(ls, "GraphicsStyleCategory", None)
                if gs_cat is not None and get_id_val(gs_cat.Id) == int(BuiltInCategory.OST_InsulationLines):
                    return True
                lname = to_unicode(get_element_name(ls)).lower()
                if u"insulation batting" in lname or u"断熱" in lname:
                    return True
        except Exception:
            pass

    return False


def get_insulation_curve(elem):
    try:
        if isinstance(elem, CurveElement):
            c = elem.GeometryCurve
            if c is not None:
                return c
    except Exception:
        pass
    try:
        loc = elem.Location
        if isinstance(loc, LocationCurve) and loc.Curve is not None:
            return loc.Curve
    except Exception:
        pass
    return None


def set_insulation_curve(elem, p0_xy, p1_xy, plane_z):
    """Update an insulation batting element's geometry curve on plane_z."""
    try:
        if elem.Pinned:
            elem.Pinned = False
    except Exception:
        pass

    cur = get_insulation_curve(elem)
    z_use = plane_z
    if cur is not None:
        try:
            z_use = cur.GetEndPoint(0).Z
        except Exception:
            z_use = plane_z

    target_line = Line.CreateBound(XYZ(p0_xy.X, p0_xy.Y, z_use), XYZ(p1_xy.X, p1_xy.Y, z_use))

    if isinstance(elem, CurveElement):
        try:
            elem.SetGeometryCurve(target_line, True)
            return True
        except Exception:
            pass
        try:
            elem.GeometryCurve = target_line
            return True
        except Exception:
            pass

    try:
        loc = elem.Location
        if isinstance(loc, LocationCurve):
            loc.Curve = target_line
            return True
    except Exception:
        pass

    return False


def set_insulation_params(elem, width_ft, bulge_ratio):
    """Set Insulation Width & Bulge Ratio; return True if any value was changed."""
    changed = False
    p_w = get_insulation_width_param(elem)
    if p_w is not None and not p_w.IsReadOnly:
        try:
            cur_w = p_w.AsDouble() if p_w.HasValue else -1.0
            if abs(cur_w - width_ft) > WIDTH_TOL_FT:
                p_w.Set(width_ft)
                changed = True
        except Exception:
            pass

    p_b = get_insulation_bulge_param(elem)
    if p_b is not None and not p_b.IsReadOnly:
        try:
            cur_b = p_b.AsDouble() if p_b.HasValue else -1.0
            if abs(cur_b - bulge_ratio) > BULGE_TOL:
                p_b.Set(bulge_ratio)
                changed = True
        except Exception:
            pass

    return changed


def collect_insulation_elements_in_view(document, view):
    """Return all 2D Insulation Batting elements in the given Host view."""
    results = []
    seen = set()

    for collector in (
        FilteredElementCollector(document, view.Id)
        .OfCategory(BuiltInCategory.OST_InsulationLines)
        .WhereElementIsNotElementType(),
        FilteredElementCollector(document, view.Id)
        .OfClass(CurveElement)
        .WhereElementIsNotElementType(),
    ):
        for el in collector:
            eid = get_id_val(el.Id)
            if eid in seen:
                continue
            if is_insulation_batting_element(el):
                seen.add(eid)
                results.append(el)
    return results


def _find_insulation_graphics_style(document):
    """Find <Insulation Batting Lines> GraphicsStyle if exposed."""
    try:
        lines_cat = document.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
        if lines_cat is not None:
            for sub in lines_cat.SubCategories:
                if get_id_val(sub.Id) == int(BuiltInCategory.OST_InsulationLines):
                    gs = sub.GetGraphicsStyle(GraphicsStyleType.Projection)
                    if gs is not None:
                        return gs
                sname = to_unicode(sub.Name).lower()
                if u"insulation batting" in sname:
                    gs = sub.GetGraphicsStyle(GraphicsStyleType.Projection)
                    if gs is not None:
                        return gs
    except Exception:
        pass

    for gs in FilteredElementCollector(document).OfClass(GraphicsStyle):
        try:
            if gs.GraphicsStyleType != GraphicsStyleType.Projection:
                continue
            cat = gs.GraphicsStyleCategory
            if cat is not None and get_id_val(cat.Id) == int(BuiltInCategory.OST_InsulationLines):
                return gs
        except Exception:
            continue
    return None


def probe_direct_creation(document, view, plane_z):
    """Test in a rolled-back SubTransaction if NewDetailCurve + LineStyle creates real Insulation."""
    ins_gs = _find_insulation_graphics_style(document)
    if ins_gs is None:
        return None

    st = SubTransaction(document)
    st.Start()
    works = False
    try:
        test_line = Line.CreateBound(XYZ(0.0, 0.0, plane_z), XYZ(1.0, 0.0, plane_z))
        dc = document.Create.NewDetailCurve(view, test_line)
        if dc is not None:
            dc.LineStyle = ins_gs
            if get_insulation_width_param(dc) is not None:
                works = True
    except Exception:
        works = False
    finally:
        try:
            if st.HasStarted() and not st.HasEnded():
                st.RollBack()
        except Exception:
            pass

    return ins_gs if works else None


def _try_copy_seed_from_document(src_doc, dst_doc, active_view, active_dir):
    """Search src_doc for a compatible 2D Insulation Batting element and copy one into active_view."""
    candidates = []
    seen = set()

    for collector in (
        FilteredElementCollector(src_doc)
        .OfCategory(BuiltInCategory.OST_InsulationLines)
        .WhereElementIsNotElementType(),
        FilteredElementCollector(src_doc)
        .OfClass(CurveElement)
        .WhereElementIsNotElementType(),
    ):
        for el in collector:
            eid = get_id_val(el.Id)
            if eid in seen:
                continue
            if not is_insulation_batting_element(el):
                continue
            seen.add(eid)
            src_view = src_doc.GetElement(el.OwnerViewId)
            if not isinstance(src_view, View) or src_view.IsTemplate:
                continue
            try:
                dot = abs(src_view.ViewDirection.Normalize().DotProduct(active_dir))
            except Exception:
                dot = 0.0
            candidates.append((dot, el, src_view))

    candidates.sort(key=lambda item: item[0], reverse=True)

    for dot, el, src_view in candidates:
        if dot < 0.99:
            continue
        try:
            id_list = List[ElementId]()
            id_list.Add(el.Id)
            copied = ElementTransformUtils.CopyElements(
                src_view, id_list, active_view, Transform.Identity, CopyPasteOptions()
            )
            copied_list = list(copied) if copied is not None else []
            if copied_list:
                new_el = dst_doc.GetElement(copied_list[0])
                if new_el is not None and is_insulation_batting_element(new_el):
                    return new_el
        except Exception as ex:
            logger.debug("Copy seed from view {} failed: {}".format(src_view.Name, ex))
            continue
    return None


def find_or_import_local_seed(document, active_view, existing_in_view, link_contexts=None):
    """Return (seed_elem_in_active_view, is_temp_imported_copy).

    Priority:
      1. Existing ungrouped insulation element in active_view.
      2. Copy one from a compatible 2D view in Host document.
      3. Copy one from a compatible 2D view in any loaded Revit Link document.
    """
    if existing_in_view:
        for el in existing_in_view:
            try:
                if el.GroupId == ElementId.InvalidElementId:
                    return el, False
            except Exception:
                return el, False
        return existing_in_view[0], False

    active_dir = active_view.ViewDirection.Normalize()

    # Priority 2: Other 2D views in Host document
    imported = _try_copy_seed_from_document(document, document, active_view, active_dir)
    if imported is not None:
        return imported, True

    # Priority 3: Compatible 2D views in loaded Revit Link documents
    if link_contexts:
        seen_docs = set()
        for lctx in link_contexts:
            ldoc = lctx.get("link_doc")
            if ldoc is None:
                continue
            dkey = to_unicode(getattr(ldoc, "PathName", u"")) or to_unicode(getattr(ldoc, "Title", u""))
            if dkey in seen_docs:
                continue
            seen_docs.add(dkey)
            imported = _try_copy_seed_from_document(ldoc, document, active_view, active_dir)
            if imported is not None:
                return imported, True

    return None, False


def create_insulation_from_strategy(document, active_view, direct_gs, local_seed, p0_xy, p1_xy, plane_z):
    """Create a new native Insulation Batting element placed on [p0_xy, p1_xy]."""
    if direct_gs is not None:
        line = Line.CreateBound(XYZ(p0_xy.X, p0_xy.Y, plane_z), XYZ(p1_xy.X, p1_xy.Y, plane_z))
        dc = document.Create.NewDetailCurve(active_view, line)
        if dc is not None:
            dc.LineStyle = direct_gs
            return dc
        return None

    if local_seed is None:
        return None

    copied = ElementTransformUtils.CopyElement(document, local_seed.Id, XYZ.Zero)
    copied_list = list(copied) if copied is not None else []
    if not copied_list:
        return None
    new_el = document.GetElement(copied_list[0])
    if new_el is None:
        return None
    if not set_insulation_curve(new_el, p0_xy, p1_xy, plane_z):
        try:
            document.Delete(new_el.Id)
        except Exception:
            pass
        return None
    return new_el


# ---------------------------------------------------------------------------
# Geometric Matching & Adoption Helpers
# ---------------------------------------------------------------------------

def curves_match_2d(cur, p0_xy, p1_xy, tol):
    if cur is None:
        return False
    try:
        a = cur.GetEndPoint(0)
        b = cur.GetEndPoint(1)
    except Exception:
        return False
    d_fwd = max(
        math.hypot(a.X - p0_xy.X, a.Y - p0_xy.Y),
        math.hypot(b.X - p1_xy.X, b.Y - p1_xy.Y),
    )
    if d_fwd <= tol:
        return True
    d_rev = max(
        math.hypot(a.X - p1_xy.X, a.Y - p1_xy.Y),
        math.hypot(b.X - p0_xy.X, b.Y - p0_xy.Y),
    )
    return d_rev <= tol


def element_lies_on_gw_wall(elem, gw_wall_infos):
    """Return True if an untracked insulation line lies collinearly on any GW wall's Core Centerline (Host XY)."""
    cur = get_insulation_curve(elem)
    if cur is None:
        return False
    try:
        a = cur.GetEndPoint(0)
        b = cur.GetEndPoint(1)
    except Exception:
        return False
    dx = b.X - a.X
    dy = b.Y - a.Y
    elen = math.hypot(dx, dy)
    if elen < TOL_DIST:
        return False
    eux = dx / elen
    euy = dy / elen

    for wi in gw_wall_infos:
        u = wi["u_dir"]
        if abs(eux * u.X + euy * u.Y) < 0.998:
            continue
        p0 = wi["p0"]
        ax = a.X - p0.X
        ay = a.Y - p0.Y
        ta = ax * u.X + ay * u.Y
        perp_a = math.hypot(ax - ta * u.X, ay - ta * u.Y)
        if perp_a > ADOPT_PERP_TOL_FT:
            continue

        bx = b.X - p0.X
        by = b.Y - p0.Y
        tb = bx * u.X + by * u.Y
        perp_b = math.hypot(bx - tb * u.X, by - tb * u.Y)
        if perp_b > ADOPT_PERP_TOL_FT:
            continue

        lo = min(ta, tb)
        hi = max(ta, tb)
        overlap = min(hi, wi["length"]) - max(lo, 0.0)
        if overlap >= ADOPT_OVERLAP_MIN_FT:
            return True
    return False


def midpoint_dist_2d(cur, p0_xy, p1_xy):
    if cur is None:
        return 1e12
    try:
        a = cur.GetEndPoint(0)
        b = cur.GetEndPoint(1)
    except Exception:
        return 1e12
    mx1 = 0.5 * (a.X + b.X)
    my1 = 0.5 * (a.Y + b.Y)
    mx2 = 0.5 * (p0_xy.X + p1_xy.X)
    my2 = 0.5 * (p0_xy.Y + p1_xy.Y)
    return math.hypot(mx1 - mx2, my1 - my2)


def get_view_sketch_plane_z(view, existing_in_view):
    if existing_in_view:
        cur = get_insulation_curve(existing_in_view[0])
        if cur is not None:
            try:
                return cur.GetEndPoint(0).Z
            except Exception:
                pass
    try:
        sp = view.SketchPlane
        if sp is not None:
            return sp.GetPlane().Origin.Z
    except Exception:
        pass
    return get_view_elevation(view)


# ---------------------------------------------------------------------------
# Main Execution
# ---------------------------------------------------------------------------

def main():
    active_view = doc.ActiveView
    if not is_valid_plan_view(active_view):
        forms.alert(
            u"Vui lòng mở một View Mặt bằng hợp lệ (Floor Plan / Ceiling Plan / Area Plan) trước khi chạy tool GW.",
            title=u"GW Insulation",
            exitscript=True,
        )

    settings = load_settings()

    # Shift + Click opens configuration dialog
    if EXEC_PARAMS.config_mode:
        xaml_path = script.get_bundle_file("config_ui.xaml")
        win = GWConfigWindow(xaml_path, settings)
        win.ShowDialog()
        if not win.result:
            script.exit()
        settings = win.result
        save_settings(settings)

    param_name = settings["param_name"]
    keyword = settings["keyword"]
    include_host = settings["include_host"]
    include_links = settings["include_links"]

    z_lo, z_hi, host_cut_z = get_plan_view_z_band(doc, active_view)
    crop_info = get_view_crop_info(active_view)

    opt_fine = Options()
    opt_fine.ComputeReferences = False
    opt_fine.DetailLevel = ViewDetailLevel.Fine
    opt_fine.IncludeNonVisibleObjects = False

    opt_view = Options()
    opt_view.ComputeReferences = False
    opt_view.View = active_view
    opt_view.IncludeNonVisibleObjects = False

    gw_wall_infos = []
    raw_targets = []
    host_wall_count = 0
    link_wall_count = 0
    active_link_names = []
    link_contexts = []
    curved_skipped = 0

    # 1A. Process Host GW walls
    if include_host:
        host_gw_walls = get_visible_host_gw_walls(doc, active_view, param_name, keyword)
        host_infos = []
        for w in host_gw_walls:
            winfo = compute_wall_core_geometry(w, doc, link_ctx=None)
            if winfo is None:
                curved_skipped += 1
            else:
                host_infos.append(winfo)

        if host_infos:
            host_doors_map = build_host_doors_map(doc, active_view)
            for winfo in host_infos:
                segs = compute_wall_insulation_segments(
                    winfo, host_cut_z, host_doors_map, opt_fine, opt_view, settings
                )
                raw_targets.extend(segs)
            gw_wall_infos.extend(host_infos)
            host_wall_count = len(host_infos)

    # 1B. Process Revit Link GW walls
    if include_links:
        link_contexts = collect_visible_link_contexts(doc, active_view, z_lo, z_hi, crop_info)
        for lctx in link_contexts:
            link_gw_walls = get_visible_link_gw_walls(lctx, z_lo, z_hi, param_name, keyword)
            if not link_gw_walls:
                continue

            link_infos = []
            link_wall_ids = set()
            for w in link_gw_walls:
                winfo = compute_wall_core_geometry(w, lctx["link_doc"], link_ctx=lctx)
                if winfo is None:
                    curved_skipped += 1
                    continue
                if crop_info is not None and not segment_intersects_crop_2d(
                    winfo["p0"], winfo["p1"], host_cut_z, crop_info, CROP_PAD_FT
                ):
                    continue
                link_infos.append(winfo)
                link_wall_ids.add(get_id_val(w.Id))

            if not link_infos:
                continue

            link_doors_map = build_link_doors_map(lctx, link_wall_ids)
            for winfo in link_infos:
                segs = compute_wall_insulation_segments(
                    winfo, host_cut_z, link_doors_map, opt_fine, None, settings
                )
                raw_targets.extend(segs)

            gw_wall_infos.extend(link_infos)
            link_wall_count += len(link_infos)
            active_link_names.append(lctx["name"])

    target_segments = deduplicate_target_segments(raw_targets)

    # 2. Inspect existing Insulation Batting lines & GW registry in active Host view
    existing_in_view = collect_insulation_elements_in_view(doc, active_view)
    plane_z = get_view_sketch_plane_z(active_view, existing_in_view)

    registry = read_view_registry(doc)
    view_uid = active_view.UniqueId
    tracked_uids = set(registry.get(view_uid, []))

    managed_pool = []
    managed_ids = set()
    adopted_count = 0

    for el in existing_in_view:
        try:
            if el.GroupId != ElementId.InvalidElementId:
                continue
        except Exception:
            pass
        eid = get_id_val(el.Id)
        if el.UniqueId in tracked_uids or is_gw_tagged_element(el):
            managed_pool.append(el)
            managed_ids.add(eid)

    # Adopt untracked insulation lines already sitting on GW wall Core Centerlines (no duplicates!)
    for el in existing_in_view:
        try:
            if el.GroupId != ElementId.InvalidElementId:
                continue
        except Exception:
            pass
        eid = get_id_val(el.Id)
        if eid in managed_ids:
            continue
        if gw_wall_infos and element_lies_on_gw_wall(el, gw_wall_infos):
            managed_pool.append(el)
            managed_ids.add(eid)
            adopted_count += 1

    if not target_segments and not managed_pool:
        src_desc = (
            u"Host & Revit Link"
            if (include_host and include_links)
            else (u"Host" if include_host else u"Revit Link")
        )
        forms.alert(
            u"Không tìm thấy tường nào ({}) trong View '{}' có tham số '{}' chứa '{}'.\n"
            u"(Giữ Shift + Click vào nút GW nếu muốn đổi cấu hình.)".format(
                src_desc, active_view.Name, param_name, keyword
            ),
            title=u"GW Insulation",
            exitscript=True,
        )

    # 3. Run atomic sync transaction (reuse in-place, clone new, delete obsolete)
    unchanged_count = 0
    updated_count = 0
    created_count = 0
    deleted_count = 0
    need_seed_prompt = False

    t = Transaction(doc, u"GW Insulation Sync")
    t.Start()
    try:
        fail_opt = t.GetFailureHandlingOptions()
        fail_opt.SetFailuresPreprocessor(WarningSwallower())
        t.SetFailureHandlingOptions(fail_opt)

        direct_gs = None
        local_seed = None
        temp_seed_imported = False

        if len(target_segments) > len(managed_pool):
            direct_gs = probe_direct_creation(doc, active_view, plane_z)
            if direct_gs is None:
                local_seed, temp_seed_imported = find_or_import_local_seed(
                    doc, active_view, existing_in_view, link_contexts=link_contexts
                )
                if local_seed is None:
                    need_seed_prompt = True
                elif temp_seed_imported:
                    sc = get_insulation_curve(local_seed)
                    if sc is not None:
                        try:
                            plane_z = sc.GetEndPoint(0).Z
                        except Exception:
                            pass

        if need_seed_prompt:
            t.RollBack()
        else:
            pool_avail = list(managed_pool)
            if temp_seed_imported and local_seed is not None:
                pool_avail.append(local_seed)

            clone_seed = local_seed
            if clone_seed is None and pool_avail:
                clone_seed = pool_avail[0]

            active_uids = []
            used_pool_ids = set()
            unmatched_targets = []

            # Pass 1: Exact geometric match (within 1 mm) -> preserve unchanged
            for seg in target_segments:
                matched_el = None
                for el in pool_avail:
                    eid = get_id_val(el.Id)
                    if eid in used_pool_ids:
                        continue
                    cur = get_insulation_curve(el)
                    if curves_match_2d(cur, seg["p0"], seg["p1"], MATCH_ENDPOINT_TOL_FT):
                        matched_el = el
                        break

                if matched_el is not None:
                    used_pool_ids.add(get_id_val(matched_el.Id))
                    params_changed = set_insulation_params(matched_el, seg["width_ft"], seg["bulge"])
                    tag_gw_element(matched_el, seg["wall_uid"])
                    active_uids.append(matched_el.UniqueId)
                    if params_changed:
                        updated_count += 1
                    else:
                        unchanged_count += 1
                else:
                    unmatched_targets.append(seg)

            # Pass 2: Reuse remaining managed elements in-place (closest midpoint match)
            remaining_pool = [el for el in pool_avail if get_id_val(el.Id) not in used_pool_ids]
            still_unmatched = []
            failed_pool = []

            for seg in unmatched_targets:
                if not remaining_pool:
                    still_unmatched.append(seg)
                    continue

                best_idx = 0
                best_dist = midpoint_dist_2d(get_insulation_curve(remaining_pool[0]), seg["p0"], seg["p1"])
                for idx in range(1, len(remaining_pool)):
                    d = midpoint_dist_2d(get_insulation_curve(remaining_pool[idx]), seg["p0"], seg["p1"])
                    if d < best_dist:
                        best_dist = d
                        best_idx = idx

                el = remaining_pool.pop(best_idx)
                used_pool_ids.add(get_id_val(el.Id))
                if set_insulation_curve(el, seg["p0"], seg["p1"], plane_z):
                    set_insulation_params(el, seg["width_ft"], seg["bulge"])
                    tag_gw_element(el, seg["wall_uid"])
                    active_uids.append(el.UniqueId)
                    updated_count += 1
                else:
                    failed_pool.append(el)
                    still_unmatched.append(seg)

            # Pass 3: Create any remaining segments
            for seg in still_unmatched:
                new_el = create_insulation_from_strategy(
                    doc, active_view, direct_gs, clone_seed, seg["p0"], seg["p1"], plane_z
                )
                if new_el is not None:
                    set_insulation_params(new_el, seg["width_ft"], seg["bulge"])
                    tag_gw_element(new_el, seg["wall_uid"])
                    active_uids.append(new_el.UniqueId)
                    created_count += 1

            # Pass 4: Delete obsolete unused managed lines (and unused temp seed / failed updates)
            ids_to_delete = List[ElementId]()
            for el in remaining_pool + failed_pool:
                ids_to_delete.Add(el.Id)
            if ids_to_delete.Count > 0:
                doc.Delete(ids_to_delete)
                deleted_count = ids_to_delete.Count

            # Pass 5: Persist registry in DataStorage
            if active_uids:
                registry[view_uid] = active_uids
            elif view_uid in registry:
                del registry[view_uid]
            write_view_registry(doc, registry)

            t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert(
            u"Lỗi khi vẽ/cập nhật GW Insulation:\n{}".format(ex),
            title=u"GW Insulation",
            exitscript=True,
        )

    if need_seed_prompt:
        launch = forms.alert(
            u"Dự án Host hiện chưa có sẵn đường Insulation Batting mẫu nào.\n"
            u"(Revit API không cho tạo mới trực tiếp đối tượng Insulation Batting từ đầu.)\n\n"
            u"Vui lòng vẽ tạm 1 đoạn Annotate → Detail → Insulation bất kỳ trên View, "
            u"sau đó bấm lại tool GW.\nTừ các lần chạy sau tool sẽ tự động sao chép & cập nhật hoàn toàn.\n\n"
            u"Bạn có muốn mở lệnh Insulation ngay bây giờ không?",
            title=u"GW Insulation",
            yes=True,
            no=True,
        )
        if launch:
            try:
                cmd_id = RevitCommandId.LookupPostableCommandId(PostableCommand.Insulation)
                if cmd_id is not None:
                    uidoc.Application.PostCommand(cmd_id)
            except Exception:
                pass
        script.exit()

    # 4. Summary report
    width_label = (
        u"Theo lớp Core tường"
        if settings["use_core_width"]
        else u"{:g} mm".format(settings["width_mm"])
    )
    wall_breakdown = u"Host: {} | Link: {}".format(host_wall_count, link_wall_count)
    if active_link_names:
        wall_breakdown += u" ({} link)".format(len(active_link_names))

    lines_msg = [
        u"Hoàn tất cập nhật GW Insulation!",
        u"- View: {}".format(active_view.Name),
        u"- Tường GW ({} chứa '{}'): {} ({})".format(
            param_name, keyword, len(gw_wall_infos), wall_breakdown
        ),
        u"- Tổng đoạn Insulation: {}".format(len(target_segments)),
        u"  • Tạo mới: {}   |   Cập nhật: {}   |   Giữ nguyên: {}   |   Xóa cũ: {}".format(
            created_count, updated_count, unchanged_count, deleted_count
        ),
        u"- Width: {}   |   Bulge Ratio: {:g}".format(width_label, settings["bulge_ratio"]),
    ]
    if adopted_count > 0:
        lines_msg.append(
            u"- Đã gộp quản lý {} đường Insulation sẵn có trên tường GW (tránh trùng lặp).".format(adopted_count)
        )
    if curved_skipped > 0:
        lines_msg.append(
            u"- Bỏ qua {} tường cong (Insulation Batting mặc định chỉ hỗ trợ đoạn thẳng).".format(curved_skipped)
        )

    forms.alert(u"\n".join(lines_msg), title=u"GW Insulation")


if __name__ == "__main__":
    main()
