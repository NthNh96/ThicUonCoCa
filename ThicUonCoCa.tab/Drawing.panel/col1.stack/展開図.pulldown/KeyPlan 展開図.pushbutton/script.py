# -*- coding: utf-8 -*-
"""KeyPlan 展開図 (Phương án C + Auto Room Tag):
Tự động nhận diện các Room (hỗ trợ cả file Host và file Revit Link) xuất hiện trong
các View Elevation đặt trên cùng Sheet, vẽ Filled Region tô màu theo biên dạng Room
và tự động gắn Room Tag (mặc định dタグ_部屋_一般 : 名前 1.5mm) trên View mặt bằng KeyPlan.
Hỗ trợ chạy cho Sheet đang mở hoặc chạy hàng loạt nhiều Sheet, tự động đồng bộ
(xóa vùng tô & Tag cũ, cập nhật mới) khi move/thêm/bớt Elevation giữa các Sheet.
"""
from __future__ import division, print_function

import math
import os
import re

import clr

clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")
clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

from System import Guid, String
from System.Collections.Generic import List
from System.Drawing import Color as DrawingColor
from System.Windows import FontWeights, Thickness, VerticalAlignment
from System.Windows.Controls import CheckBox, Orientation, StackPanel, TextBlock
from System.Windows.Forms import ColorDialog, DialogResult
from System.Windows.Media import BrushConverter, SolidColorBrush, Color as MediaColor

from Autodesk.Revit.DB import (
    Arc,
    BuiltInCategory,
    BuiltInParameter,
    Color as RevitColor,
    CurveLoop,
    DetailElementOrderUtils,
    ElementId,
    ElevationMarker,
    FamilySymbol,
    FillPatternElement,
    FillPatternTarget,
    FilledRegion,
    FilledRegionType,
    FilteredElementCollector,
    GraphicsStyle,
    GraphicsStyleType,
    Line,
    LinkElementId,
    RevitLinkInstance,
    SpatialElementBoundaryLocation,
    SpatialElementBoundaryOptions,
    Transaction,
    Transform,
    UV,
    ViewSheet,
    ViewType,
    Viewport,
    XYZ,
)
from Autodesk.Revit.DB.Architecture import RoomTag, RoomTagType
from Autodesk.Revit.DB.ExtensibleStorage import AccessLevel, Entity, Schema, SchemaBuilder

from pyrevit import DB, forms, revit, script

try:
    from revit_compat import get_element_name, get_id_val, get_view_elevation, mm_to_feet
except Exception:
    def get_id_val(element_id):
        if element_id is None:
            return -1
        if hasattr(element_id, "Value"):
            return int(element_id.Value)
        return int(element_id.IntegerValue)

    def mm_to_feet(mm_value):
        val = float(mm_value)
        if hasattr(DB, "UnitTypeId"):
            return DB.UnitUtils.ConvertToInternalUnits(val, DB.UnitTypeId.Millimeters)
        return val / 304.8

    def get_element_name(elem):
        if elem is None:
            return u""
        try:
            return DB.Element.Name.__get__(elem)
        except Exception:
            try:
                return elem.Name
            except Exception:
                return u""

    def get_view_elevation(view):
        try:
            if view.GenLevel is not None:
                return view.GenLevel.Elevation
        except Exception:
            pass
        try:
            return view.Origin.Z
        except Exception:
            return 0.0


doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()

# ==============================================================================
# CẤU HÌNH MẶC ĐỊNH & SCHEMA EXTENSIBLE STORAGE
# ==============================================================================
CONFIG_SECTION = "keyplan_tenkaizu_v2"
AUTO_FR_TYPE_LABEL = u"<Tự động tạo/dùng Type theo màu chọn bên dưới>"
AUTO_FR_TYPE_PREFIX = u"KeyPlan_展開図_"

DEFAULT_HEX_COLOR = u"#F9B0D0"
DEFAULT_INVISIBLE_BORDER = True
DEFAULT_SEND_TO_BACK = True
DEFAULT_AUTO_TAG = True
DEFAULT_TAG_LEADER = True
DEFAULT_SYNC_CLEANUP = True

PREFERRED_ROOM_TAG_FAMILY = u"dタグ_部屋_一般"
PREFERRED_ROOM_TAG_TYPE = u"名前 1.5mm"

KEYPLAN_NAME_KEYWORDS = (
    u"keyplan",
    u"key plan",
    u"key",
    u"キー",
    u"案内",
    u"配置",
    u"kp",
)

PLAN_VIEW_TYPES = (
    ViewType.FloorPlan,
    ViewType.AreaPlan,
    ViewType.CeilingPlan,
    ViewType.EngineeringPlan,
)

# ExtensibleStorage Schema dùng để đánh dấu FilledRegion & RoomTag do tool tạo ra
_TAG_SCHEMA_GUID = Guid("A7C4D912-3E5B-48F1-9C26-1D8E7F4A5B23")
_TAG_SCHEMA_NAME = "ThicUonCoCa_KeyPlan_Tenkaizu_Item"
_FIELD_TOOL_KEY = "ToolKey"
_FIELD_ROOM_KEY = "RoomKey"
_TOOL_KEY_VALUE = u"KEYPLAN_TENKAIZU"

_BRUSH_CONVERTER = BrushConverter()


# ==============================================================================
# HÀM TIỆN ÍCH CƠ BẢN
# ==============================================================================
def to_unicode(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)
    except Exception:
        return u""


def normalize_spaces(s):
    return u" ".join(to_unicode(s).replace(u"\u3000", u" ").split())


def make_brush(hex_str):
    try:
        b = _BRUSH_CONVERTER.ConvertFromString(hex_str)
        if b is not None:
            return b
    except Exception:
        pass
    return SolidColorBrush(MediaColor.FromRgb(249, 176, 208))


def parse_hex_color(hex_str):
    s = to_unicode(hex_str).strip()
    if s.startswith(u"#"):
        s = s[1:]
    if len(s) == 3 and re.match(r"^[0-9A-Fa-f]{3}$", s):
        s = u"".join(ch * 2 for ch in s)
    if len(s) != 6 or not re.match(r"^[0-9A-Fa-f]{6}$", s):
        return None
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def rgb_to_hex(r, g, b):
    return u"#{:02X}{:02X}{:02X}".format(
        max(0, min(255, int(r))),
        max(0, min(255, int(g))),
        max(0, min(255, int(b))),
    )


def natural_sort_key(text):
    parts = re.split(r"([0-9]+)", to_unicode(text))
    key = []
    for p in parts:
        if p and p.isdigit():
            try:
                key.append((0, int(p)))
                continue
            except Exception:
                pass
        key.append((1, p.lower()))
    return key


def load_settings():
    cfg = script.get_config(CONFIG_SECTION)
    hex_col = to_unicode(cfg.get_option("hex_color", DEFAULT_HEX_COLOR)).strip()
    if parse_hex_color(hex_col) is None:
        hex_col = DEFAULT_HEX_COLOR

    def _get_bool(key, default):
        val = cfg.get_option(key, default)
        if isinstance(val, bool):
            return val
        return to_unicode(val).strip().lower() in (u"true", u"1", u"yes")

    return {
        "fr_type_name": to_unicode(cfg.get_option("fr_type_name", AUTO_FR_TYPE_LABEL)).strip() or AUTO_FR_TYPE_LABEL,
        "hex_color": hex_col.upper(),
        "invisible_border": _get_bool("invisible_border", DEFAULT_INVISIBLE_BORDER),
        "send_to_back": _get_bool("send_to_back", DEFAULT_SEND_TO_BACK),
        "auto_tag": _get_bool("auto_tag", DEFAULT_AUTO_TAG),
        "tag_leader": _get_bool("tag_leader", DEFAULT_TAG_LEADER),
        "room_tag_label": to_unicode(cfg.get_option("room_tag_label", u"")).strip(),
        "sync_cleanup": _get_bool("sync_cleanup", DEFAULT_SYNC_CLEANUP),
    }


def save_settings(settings):
    cfg = script.get_config(CONFIG_SECTION)
    cfg.fr_type_name = settings["fr_type_name"]
    cfg.hex_color = settings["hex_color"]
    cfg.invisible_border = bool(settings["invisible_border"])
    cfg.send_to_back = bool(settings["send_to_back"])
    cfg.auto_tag = bool(settings["auto_tag"])
    cfg.tag_leader = bool(settings["tag_leader"])
    cfg.room_tag_label = settings["room_tag_label"]
    cfg.sync_cleanup = bool(settings["sync_cleanup"])
    script.save_config()


# ==============================================================================
# EXTENSIBLE STORAGE — ĐÁNH DẤU & NHẬN DIỆN ĐỐI TƯỢNG DO TOOL TẠO
# ==============================================================================
def get_or_create_tag_schema():
    schema = Schema.Lookup(_TAG_SCHEMA_GUID)
    if schema is not None:
        return schema
    sb = SchemaBuilder(_TAG_SCHEMA_GUID)
    sb.SetReadAccessLevel(AccessLevel.Public)
    sb.SetWriteAccessLevel(AccessLevel.Public)
    sb.SetSchemaName(_TAG_SCHEMA_NAME)
    sb.AddSimpleField(_FIELD_TOOL_KEY, String)
    sb.AddSimpleField(_FIELD_ROOM_KEY, String)
    return sb.Finish()


def stamp_tool_entity(elem, room_key):
    if elem is None:
        return
    try:
        schema = get_or_create_tag_schema()
        ent = Entity(schema)
        ent.Set[String](_FIELD_TOOL_KEY, String(_TOOL_KEY_VALUE))
        ent.Set[String](_FIELD_ROOM_KEY, String(to_unicode(room_key)))
        elem.SetEntity(ent)
    except Exception:
        pass


def read_tool_entity_room_key(elem):
    """Nếu elem do tool này tạo ra, trả về chuỗi room_key; ngược lại trả về None."""
    if elem is None:
        return None
    try:
        schema = Schema.Lookup(_TAG_SCHEMA_GUID)
        if schema is None:
            return None
        ent = elem.GetEntity(schema)
        if ent is None or (not ent.IsValid()):
            return None
        tkey = to_unicode(ent.Get[String](_FIELD_TOOL_KEY))
        if tkey != _TOOL_KEY_VALUE:
            return None
        return to_unicode(ent.Get[String](_FIELD_ROOM_KEY))
    except Exception:
        pass
    return None


# ==============================================================================
# THU THẬP DỮ LIỆU FILLED REGION TYPE, ROOM TAG TYPE, LINE STYLE, SHEET, ROOM
# ==============================================================================
def get_filled_region_types():
    """Trả về danh sách (label, FilledRegionType_or_None) với mục Auto-create ở đầu."""
    items = [(AUTO_FR_TYPE_LABEL, None)]
    existing = []
    try:
        frts = FilteredElementCollector(doc).OfClass(FilledRegionType).ToElements()
    except Exception:
        frts = []
    for t in frts:
        name = to_unicode(get_element_name(t))
        if name:
            existing.append((name, t))
    existing.sort(key=lambda x: natural_sort_key(x[0]))
    items.extend(existing)
    return items


def get_solid_fill_pattern_id():
    try:
        for fpe in FilteredElementCollector(doc).OfClass(FillPatternElement).ToElements():
            fp = fpe.GetFillPattern()
            if fp is not None and fp.IsSolidFill:
                return fpe.Id
    except Exception:
        pass
    return ElementId.InvalidElementId


def get_or_create_auto_fr_type(hex_color):
    """Tìm hoặc tạo FilledRegionType Solid Fill (Transparent) theo mã màu #RRGGBB."""
    rgb = parse_hex_color(hex_color) or (249, 176, 208)
    clean_hex = rgb_to_hex(rgb[0], rgb[1], rgb[2]).lstrip(u"#")
    target_name = u"{}{}".format(AUTO_FR_TYPE_PREFIX, clean_hex)

    all_frts = list(FilteredElementCollector(doc).OfClass(FilledRegionType).ToElements())
    for frt in all_frts:
        if to_unicode(get_element_name(frt)) == target_name:
            return frt

    if not all_frts:
        return None

    base_frt = all_frts[0]
    new_frt = base_frt.Duplicate(target_name)
    solid_id = get_solid_fill_pattern_id()
    col = RevitColor(int(rgb[0]), int(rgb[1]), int(rgb[2]))

    try:
        if solid_id != ElementId.InvalidElementId:
            new_frt.ForegroundPatternId = solid_id
        new_frt.ForegroundPatternColor = col
    except Exception:
        try:
            if solid_id != ElementId.InvalidElementId:
                new_frt.FillPatternId = solid_id
            new_frt.Color = col
        except Exception:
            pass

    try:
        new_frt.BackgroundPatternId = ElementId.InvalidElementId
    except Exception:
        pass

    try:
        new_frt.IsMasking = False
    except Exception:
        pass

    return new_frt


def get_invisible_line_style_id():
    """Tìm GraphicsStyle của <Invisible lines> / <非表示線> chuẩn cho FilledRegion.SetLineStyleId."""
    inv_bic_int = int(BuiltInCategory.OST_InvisibleLines)

    # Cách 1: Lọc trực tiếp từ danh sách LineStyle hợp lệ cho FilledRegion (chính xác nhất)
    if hasattr(FilledRegion, "GetValidLineStyleIdsForFilledRegion"):
        try:
            fallback_id = ElementId.InvalidElementId
            for gs_id in FilledRegion.GetValidLineStyleIdsForFilledRegion(doc):
                gs = doc.GetElement(gs_id)
                if gs is None:
                    continue
                cat = getattr(gs, "GraphicsStyleCategory", None)
                if cat is not None and get_id_val(cat.Id) == inv_bic_int:
                    return gs_id
                gname = to_unicode(get_element_name(gs)).lower()
                if u"invisible" in gname or u"非表示" in gname:
                    fallback_id = gs_id
            if fallback_id != ElementId.InvalidElementId:
                return fallback_id
        except Exception:
            pass

    # Cách 2: Lấy trực tiếp Category gốc BuiltInCategory.OST_InvisibleLines
    try:
        inv_cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_InvisibleLines)
        if inv_cat is not None:
            gs = inv_cat.GetGraphicsStyle(GraphicsStyleType.Projection)
            if gs is not None:
                return gs.Id
    except Exception:
        pass

    # Cách 3: Quét toàn bộ GraphicsStyle trong Document
    try:
        fallback_id = ElementId.InvalidElementId
        for gs in FilteredElementCollector(doc).OfClass(GraphicsStyle).ToElements():
            cat = getattr(gs, "GraphicsStyleCategory", None)
            if cat is not None and get_id_val(cat.Id) == inv_bic_int:
                if gs.GraphicsStyleType == GraphicsStyleType.Projection:
                    return gs.Id
                fallback_id = gs.Id
            else:
                gname = to_unicode(get_element_name(gs)).lower()
                if (u"invisible" in gname or u"非表示" in gname) and gs.GraphicsStyleType == GraphicsStyleType.Projection:
                    fallback_id = gs.Id
        if fallback_id != ElementId.InvalidElementId:
            return fallback_id
    except Exception:
        pass

    return ElementId.InvalidElementId


def get_room_tag_types():
    """Trả về danh sách (display_label, RoomTagType, is_preferred)."""
    results = []
    seen = set()

    collectors = []
    try:
        collectors.extend(FilteredElementCollector(doc).OfClass(RoomTagType).ToElements())
    except Exception:
        pass
    try:
        collectors.extend(
            FilteredElementCollector(doc)
            .OfCategory(BuiltInCategory.OST_RoomTags)
            .OfClass(FamilySymbol)
            .ToElements()
        )
    except Exception:
        pass

    pref_fam = normalize_spaces(PREFERRED_ROOM_TAG_FAMILY)
    pref_typ = normalize_spaces(PREFERRED_ROOM_TAG_TYPE)

    for sym in collectors:
        sid = get_id_val(sym.Id)
        if sid <= 0 or sid in seen:
            continue
        seen.add(sid)
        try:
            fam_name = to_unicode(sym.FamilyName)
        except Exception:
            fam_name = u""
        typ_name = to_unicode(get_element_name(sym))
        label = u"{} : {}".format(fam_name, typ_name) if fam_name else typ_name
        is_pref = (
            normalize_spaces(fam_name) == pref_fam
            and normalize_spaces(typ_name) == pref_typ
        )
        results.append((label, sym, is_pref))

    results.sort(key=lambda x: (0 if x[2] else 1, natural_sort_key(x[0])))
    return results


def get_preselected_plan_view_id():
    try:
        sel_ids = list(uidoc.Selection.GetElementIds())
    except Exception:
        return None
    for eid in sel_ids:
        el = doc.GetElement(eid)
        if isinstance(el, Viewport):
            v = doc.GetElement(el.ViewId)
            if v is not None and (not v.IsTemplate) and v.ViewType in PLAN_VIEW_TYPES:
                return get_id_val(v.Id)
    return None


def get_sheet_views_breakdown(sheet):
    plan_views = []
    elev_views = []
    if sheet is None:
        return plan_views, elev_views

    seen = set()
    try:
        placed_ids = list(sheet.GetAllPlacedViews())
    except Exception:
        placed_ids = []

    for vid in placed_ids:
        vid_int = get_id_val(vid)
        if vid_int <= 0 or vid_int in seen:
            continue
        seen.add(vid_int)
        v = doc.GetElement(vid)
        if v is None or v.IsTemplate:
            continue
        if v.ViewType in PLAN_VIEW_TYPES:
            plan_views.append(v)
        elif v.ViewType == ViewType.Elevation:
            elev_views.append(v)

    return plan_views, elev_views


def pick_keyplan_view(plan_views, preselected_view_id=None):
    if not plan_views:
        return None
    if len(plan_views) == 1:
        return plan_views[0]

    if preselected_view_id is not None:
        for pv in plan_views:
            if get_id_val(pv.Id) == preselected_view_id:
                return pv

    def _score(v):
        score = 0
        vname = to_unicode(get_element_name(v)).lower()
        for kw in KEYPLAN_NAME_KEYWORDS:
            if kw in vname:
                score += 1000
                break
        if v.ViewType == ViewType.FloorPlan:
            score += 200
        elif v.ViewType == ViewType.AreaPlan:
            score += 100
        try:
            score += int(v.Scale)
        except Exception:
            pass
        return score

    ranked = sorted(plan_views, key=_score, reverse=True)
    return ranked[0]


def build_sheet_entries():
    entries = []
    try:
        sheets = FilteredElementCollector(doc).OfClass(ViewSheet).ToElements()
    except Exception:
        sheets = []

    for sh in sheets:
        try:
            if sh.IsPlaceholder:
                continue
        except Exception:
            pass
        plan_views, elev_views = get_sheet_views_breakdown(sh)
        entries.append({
            "sheet": sh,
            "sheet_id": get_id_val(sh.Id),
            "number": to_unicode(sh.SheetNumber),
            "name": to_unicode(sh.Name),
            "plan_views": plan_views,
            "elev_views": elev_views,
            "is_valid": bool(plan_views and elev_views),
        })

    entries.sort(key=lambda e: (natural_sort_key(e["number"]), natural_sort_key(e["name"])))
    return entries


def build_elevation_marker_map():
    marker_map = {}
    try:
        markers = FilteredElementCollector(doc).OfClass(ElevationMarker).ToElements()
    except Exception:
        markers = []

    for marker in markers:
        try:
            max_cnt = int(marker.MaximumViewCount)
        except Exception:
            max_cnt = 4
        for idx in range(max_cnt):
            try:
                vid = marker.GetViewId(idx)
                vid_int = get_id_val(vid)
                if vid_int > 0:
                    marker_map[vid_int] = marker
            except Exception:
                continue
    return marker_map


def get_view_phase(view):
    if view is None:
        return None
    try:
        p = view.get_Parameter(BuiltInParameter.VIEW_PHASE)
        if p and p.HasValue:
            pid = p.AsElementId()
            if pid and get_id_val(pid) > 0:
                return doc.GetElement(pid)
    except Exception:
        pass
    return None


def get_room_phase_id(room):
    try:
        p = room.get_Parameter(BuiltInParameter.ROOM_PHASE)
        if p and p.HasValue:
            return get_id_val(p.AsElementId())
    except Exception:
        pass
    return -1


def get_room_display_name(room):
    num = u""
    name = u""
    try:
        p_num = room.get_Parameter(BuiltInParameter.ROOM_NUMBER)
        if p_num and p_num.HasValue:
            num = to_unicode(p_num.AsString()).strip()
    except Exception:
        pass
    try:
        p_name = room.get_Parameter(BuiltInParameter.ROOM_NAME)
        if p_name and p_name.HasValue:
            name = to_unicode(p_name.AsString()).strip()
    except Exception:
        pass
    if num and name:
        return u"{} - {}".format(num, name)
    return name or num or u"Room #{}".format(get_id_val(room.Id))


def make_room_key(link_inst_id_int, room_id_int):
    return u"{}:{}".format(int(link_inst_id_int), int(room_id_int))


def transform_bb_to_world_tuple(bb, tf):
    if bb is None:
        return None
    if tf is None or tf.IsIdentity:
        return (bb.Min.X, bb.Min.Y, bb.Min.Z, bb.Max.X, bb.Max.Y, bb.Max.Z)
    corners = (
        XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z),
        XYZ(bb.Max.X, bb.Min.Y, bb.Min.Z),
        XYZ(bb.Min.X, bb.Max.Y, bb.Min.Z),
        XYZ(bb.Max.X, bb.Max.Y, bb.Min.Z),
        XYZ(bb.Min.X, bb.Min.Y, bb.Max.Z),
        XYZ(bb.Max.X, bb.Min.Y, bb.Max.Z),
        XYZ(bb.Min.X, bb.Max.Y, bb.Max.Z),
        XYZ(bb.Max.X, bb.Max.Y, bb.Max.Z),
    )
    wpts = [tf.OfPoint(c) for c in corners]
    return (
        min(p.X for p in wpts),
        min(p.Y for p in wpts),
        min(p.Z for p in wpts),
        max(p.X for p in wpts),
        max(p.Y for p in wpts),
        max(p.Z for p in wpts),
    )


def collect_all_rooms_and_links():
    """Thu thập toàn bộ Host Rooms và Linked Rooms (Area > 0) cho cả dự án."""
    host_rooms = []
    room_by_key = {}

    try:
        h_elems = (
            FilteredElementCollector(doc)
            .OfCategory(BuiltInCategory.OST_Rooms)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        h_elems = []

    for rm in h_elems:
        try:
            if getattr(rm, "Area", 0.0) <= 1e-6:
                continue
            rid = get_id_val(rm.Id)
            rkey = make_room_key(0, rid)
            rn_norm, rnum_norm = get_room_norm_name_and_number(rm)
            item = {
                "room": rm,
                "room_id": rm.Id,
                "room_id_int": rid,
                "link_inst": None,
                "link_inst_id_int": 0,
                "link_doc": None,
                "tf": Transform.Identity,
                "inv_tf": Transform.Identity,
                "is_link": False,
                "room_key": rkey,
                "phase_id": get_room_phase_id(rm),
                "bb_world": transform_bb_to_world_tuple(rm.get_BoundingBox(None), None),
                "norm_name": rn_norm,
                "norm_number": rnum_norm,
                "label": get_room_display_name(rm),
            }
            host_rooms.append(item)
            room_by_key[rkey] = item
        except Exception:
            continue

    link_contexts = []
    try:
        link_insts = (
            FilteredElementCollector(doc)
            .OfClass(RevitLinkInstance)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        link_insts = []

    for li in link_insts:
        try:
            ldoc = li.GetLinkDocument()
            if ldoc is None:
                continue
            ltf = li.GetTotalTransform()
            inv_tf = ltf.Inverse
            li_id_int = get_id_val(li.Id)
        except Exception:
            continue

        l_rooms = []
        try:
            l_elems = (
                FilteredElementCollector(ldoc)
                .OfCategory(BuiltInCategory.OST_Rooms)
                .WhereElementIsNotElementType()
                .ToElements()
            )
        except Exception:
            l_elems = []

        for rm in l_elems:
            try:
                if getattr(rm, "Area", 0.0) <= 1e-6:
                    continue
                rid = get_id_val(rm.Id)
                rkey = make_room_key(li_id_int, rid)
                rn_norm, rnum_norm = get_room_norm_name_and_number(rm)
                item = {
                    "room": rm,
                    "room_id": rm.Id,
                    "room_id_int": rid,
                    "link_inst": li,
                    "link_inst_id_int": li_id_int,
                    "link_doc": ldoc,
                    "tf": ltf,
                    "inv_tf": inv_tf,
                    "is_link": True,
                    "room_key": rkey,
                    "phase_id": get_room_phase_id(rm),
                    "bb_world": transform_bb_to_world_tuple(rm.get_BoundingBox(None), ltf),
                    "norm_name": rn_norm,
                    "norm_number": rnum_norm,
                    "label": u"{} [Link]".format(get_room_display_name(rm)),
                }
                l_rooms.append(item)
                room_by_key[rkey] = item
            except Exception:
                continue

        if l_rooms:
            link_contexts.append({
                "link_inst": li,
                "link_inst_id_int": li_id_int,
                "link_doc": ldoc,
                "tf": ltf,
                "inv_tf": inv_tf,
                "rooms": l_rooms,
            })

    return host_rooms, link_contexts, room_by_key


# ==============================================================================
# HÌNH HỌC: XÁC ĐỊNH CÁC ROOM TRONG MỘT VIEW ELEVATION CHUẨN (HOST + LINK)
# ==============================================================================
def view_coords(view, pt_3d):
    delta = pt_3d - view.Origin
    u = delta.DotProduct(view.RightDirection)
    v = delta.DotProduct(view.UpDirection)
    w = delta.DotProduct(view.ViewDirection)
    return u, v, w


def point_from_uz(view, u, z_world, w=0.0):
    v = z_world - view.Origin.Z
    return (
        view.Origin
        + view.RightDirection * u
        + view.UpDirection * v
        + view.ViewDirection * w
    )


def get_crop_uvw_bounds(view):
    cb = view.CropBox
    if cb is None:
        return None
    local_pts = (
        XYZ(cb.Min.X, cb.Min.Y, cb.Min.Z),
        XYZ(cb.Max.X, cb.Min.Y, cb.Min.Z),
        XYZ(cb.Min.X, cb.Max.Y, cb.Min.Z),
        XYZ(cb.Max.X, cb.Max.Y, cb.Min.Z),
        XYZ(cb.Min.X, cb.Min.Y, cb.Max.Z),
        XYZ(cb.Max.X, cb.Min.Y, cb.Max.Z),
        XYZ(cb.Min.X, cb.Max.Y, cb.Max.Z),
        XYZ(cb.Max.X, cb.Max.Y, cb.Max.Z),
    )
    xf = cb.Transform
    world_pts = [xf.OfPoint(p) if xf is not None else p for p in local_pts]
    uvs = [view_coords(view, p) for p in world_pts]
    return (
        min(x[0] for x in uvs),
        max(x[0] for x in uvs),
        min(x[1] for x in uvs),
        max(x[1] for x in uvs),
        min(x[2] for x in uvs),
        max(x[2] for x in uvs),
    )


def get_elevation_far_clip_ft(view, w_min_bb):
    try:
        p_clip = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_FAR_CLIPPING)
        if p_clip and p_clip.HasValue and p_clip.AsInteger() > 0:
            p_off = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_OFFSET_FAR)
            if p_off and p_off.HasValue and p_off.AsDouble() > mm_to_feet(50.0):
                return p_off.AsDouble()
    except Exception:
        pass
    return max(abs(w_min_bb), mm_to_feet(12000.0))


def _pt_in_bb(pt, bb_tuple, tol=0.05):
    if bb_tuple is None:
        return True
    return (
        (bb_tuple[0] - tol) <= pt.X <= (bb_tuple[3] + tol)
        and (bb_tuple[1] - tol) <= pt.Y <= (bb_tuple[4] + tol)
        and (bb_tuple[2] - tol) <= pt.Z <= (bb_tuple[5] + tol)
    )


def find_room_info_at_point(pt_world, target_phase, candidate_host_rooms, link_contexts, room_by_key):
    """Tìm Room (Host ưu tiên, sau đó Link) chứa điểm 3D pt_world. Trả về room_info dict hoặc None."""
    # 1. Host Room qua GetRoomAtPoint
    rm = None
    if target_phase is not None:
        try:
            rm = doc.GetRoomAtPoint(pt_world, target_phase)
        except Exception:
            rm = None
    if rm is None:
        try:
            rm = doc.GetRoomAtPoint(pt_world)
        except Exception:
            rm = None
    if rm is not None and getattr(rm, "Area", 0.0) > 1e-6:
        if target_phase is None or get_room_phase_id(rm) == get_id_val(target_phase.Id):
            rkey = make_room_key(0, get_id_val(rm.Id))
            info = room_by_key.get(rkey)
            if info is not None:
                return info

    # 2. Fallback Host Room qua IsPointInRoom có lọc BBox
    for item in candidate_host_rooms:
        if not _pt_in_bb(pt_world, item["bb_world"]):
            continue
        try:
            if item["room"].IsPointInRoom(pt_world):
                return item
        except Exception:
            continue

    # 3. Linked Rooms
    for ctx in link_contexts:
        ldoc = ctx["link_doc"]
        inv_tf = ctx["inv_tf"]
        pt_l = inv_tf.OfPoint(pt_world)
        lrm = None
        try:
            lrm = ldoc.GetRoomAtPoint(pt_l)
        except Exception:
            lrm = None
        if lrm is not None and getattr(lrm, "Area", 0.0) > 1e-6:
            rkey = make_room_key(ctx["link_inst_id_int"], get_id_val(lrm.Id))
            info = room_by_key.get(rkey)
            if info is not None:
                return info

        for item in ctx["rooms"]:
            if not _pt_in_bb(pt_world, item["bb_world"]):
                continue
            try:
                if item["room"].IsPointInRoom(pt_l):
                    return item
            except Exception:
                continue

    return None


def build_z_probes(elev_view, plan_view, v_min, v_max):
    z_bot = elev_view.Origin.Z + v_min
    z_top = elev_view.Origin.Z + v_max
    height = max(0.0, z_top - z_bot)

    raw_zs = []
    for v_ref in (elev_view, plan_view):
        try:
            if v_ref is not None and v_ref.GenLevel is not None:
                lvl_z = v_ref.GenLevel.Elevation
                if (z_bot - mm_to_feet(500.0)) <= lvl_z <= (z_top - mm_to_feet(150.0)):
                    raw_zs.append(lvl_z + mm_to_feet(1000.0))
                    raw_zs.append(lvl_z + mm_to_feet(500.0))
        except Exception:
            pass

    if height > mm_to_feet(200.0):
        raw_zs.append(z_bot + 0.38 * height)
        raw_zs.append(z_bot + 0.58 * height)
    else:
        raw_zs.append(0.5 * (z_bot + z_top))

    margin_z = mm_to_feet(80.0) if height > mm_to_feet(300.0) else 0.0
    z_lo = z_bot + margin_z
    z_hi = z_top - margin_z

    dedup = []
    min_gap = mm_to_feet(180.0)
    for z in raw_zs:
        zc = max(z_lo, min(z_hi, z))
        if all(abs(zc - ez) >= min_gap for ez in dedup):
            dedup.append(zc)
    return dedup or [elev_view.Origin.Z]


def build_u_samples(u_min, u_max):
    width = u_max - u_min
    if width <= 1e-4:
        return [0.5 * (u_min + u_max)]

    margin_u = min(mm_to_feet(250.0), 0.15 * width)
    u_lo = u_min + margin_u
    u_hi = u_max - margin_u
    if u_hi <= u_lo:
        u_lo, u_hi = u_min, u_max

    span = u_hi - u_lo
    if span <= mm_to_feet(200.0):
        return [0.5 * (u_lo + u_hi)]

    n_steps = int(round(span / mm_to_feet(450.0)))
    n_steps = max(4, min(20, n_steps))
    return [u_lo + span * (float(i) / float(n_steps)) for i in range(n_steps + 1)]


def build_w_depth_steps(far_clip_ft):
    max_probe_ft = min(far_clip_ft, mm_to_feet(8000.0))
    base_mm = (0.0, -50.0, -150.0, -300.0, -500.0, -800.0, -1200.0, -1800.0, -2500.0, -3500.0, -5000.0, -7000.0)
    steps = []
    for wm in base_mm:
        wf = mm_to_feet(wm)
        if abs(wf) <= max_probe_ft + mm_to_feet(20.0):
            steps.append(wf)
    if not steps or abs(steps[-1]) < max_probe_ft - mm_to_feet(150.0):
        steps.append(-max_probe_ft)
    return steps


def find_rooms_in_elevation(elev_view, plan_view, target_phase, candidate_host_rooms, link_contexts, room_by_key, marker_map):
    """Xác định các Room (Host hoặc Link) xuất hiện trong một View Elevation chuẩn.
    Trả về dict[room_key -> room_info].
    """
    bounds = get_crop_uvw_bounds(elev_view)
    if bounds is None:
        return {}

    u_min, u_max, v_min, v_max, w_min_bb, _ = bounds
    far_clip_ft = get_elevation_far_clip_ft(elev_view, w_min_bb)
    z_probes = build_z_probes(elev_view, plan_view, v_min, v_max)
    u_samples = build_u_samples(u_min, u_max)
    w_steps = build_w_depth_steps(far_clip_ft)

    # Lớp 1: Dò từng tia U từ mặt cắt đi sâu vào (-ViewDirection), dừng ngay tại Room đầu tiên
    hit_stats = {}  # room_key -> {"info": room_info, "count": int, "min_abs_w": float, "edge_only": bool}
    n_u = len(u_samples)

    for idx_u, u_val in enumerate(u_samples):
        is_edge = (n_u >= 3) and (idx_u == 0 or idx_u == n_u - 1)
        found_info = None
        found_w = None

        for w_val in w_steps:
            for z_val in z_probes:
                pt = point_from_uz(elev_view, u_val, z_val, w_val)
                info = find_room_info_at_point(
                    pt, target_phase, candidate_host_rooms, link_contexts, room_by_key
                )
                if info is not None:
                    found_info = info
                    found_w = w_val
                    break
            if found_info is not None:
                break

        if found_info is not None:
            rkey = found_info["room_key"]
            abs_w = abs(found_w)
            st = hit_stats.get(rkey)
            if st is None:
                hit_stats[rkey] = {
                    "info": found_info,
                    "count": 1,
                    "min_abs_w": abs_w,
                    "edge_only": is_edge,
                }
            else:
                st["count"] += 1
                if abs_w < st["min_abs_w"]:
                    st["min_abs_w"] = abs_w
                if not is_edge:
                    st["edge_only"] = False

    if hit_stats:
        if len(hit_stats) == 1:
            return {rk: st["info"] for rk, st in hit_stats.items()}

        filtered = {}
        deep_edge_tol = mm_to_feet(1000.0)
        for rk, st in hit_stats.items():
            if st["count"] == 1 and st["edge_only"] and st["min_abs_w"] > deep_edge_tol:
                continue
            filtered[rk] = st["info"]
        if filtered:
            return filtered
        return {rk: st["info"] for rk, st in hit_stats.items()}

    # Lớp 2A: Dò nhẹ ngay sau mặt cắt (khi đường cắt nằm sát mặt tường hoàn thiện)
    u_mid = 0.5 * (u_min + u_max)
    for w_val in (mm_to_feet(50.0), mm_to_feet(150.0), mm_to_feet(300.0)):
        for u_val in (u_mid, u_samples[0], u_samples[-1]):
            for z_val in z_probes:
                pt = point_from_uz(elev_view, u_val, z_val, w_val)
                info = find_room_info_at_point(
                    pt, target_phase, candidate_host_rooms, link_contexts, room_by_key
                )
                if info is not None:
                    return {info["room_key"]: info}

    # Lớp 2B: Kiểm tra tâm ElevationMarker
    marker = marker_map.get(get_id_val(elev_view.Id))
    if marker is not None:
        m_bb = None
        try:
            m_bb = marker.get_BoundingBox(plan_view) or marker.get_BoundingBox(None)
        except Exception:
            try:
                m_bb = marker.get_BoundingBox(None)
            except Exception:
                m_bb = None
        if m_bb is not None:
            mx = 0.5 * (m_bb.Min.X + m_bb.Max.X)
            my = 0.5 * (m_bb.Min.Y + m_bb.Max.Y)
            for z_val in z_probes:
                info = find_room_info_at_point(
                    XYZ(mx, my, z_val), target_phase, candidate_host_rooms, link_contexts, room_by_key
                )
                if info is not None:
                    return {info["room_key"]: info}

    # Lớp 3: Fallback lấy Host Room visible trực tiếp trong Elevation View
    try:
        vis_rooms = (
            FilteredElementCollector(doc, elev_view.Id)
            .OfCategory(BuiltInCategory.OST_Rooms)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        vis_rooms = []

    target_phase_id = get_id_val(target_phase.Id) if target_phase is not None else -1
    vis_map = {}
    for rm in vis_rooms:
        try:
            if getattr(rm, "Area", 0.0) <= 1e-6:
                continue
            if target_phase_id > 0 and get_room_phase_id(rm) != target_phase_id:
                continue
            rkey = make_room_key(0, get_id_val(rm.Id))
            info = room_by_key.get(rkey)
            if info is not None:
                vis_map[rkey] = info
        except Exception:
            continue
    return vis_map


# ==============================================================================
# VẼ FILLED REGION THEO BIÊN DẠNG ROOM (PHƯƠNG ÁN C)
# ==============================================================================
def safe_unichr(code):
    try:
        return unichr(code)
    except NameError:
        return chr(code)


def normalize_match_text(text):
    """Chuẩn hóa chữ fullwidth -> halfwidth, các dấu gạch ngang Unicode -> '-', gộp khoảng trắng.
    Giữ nguyên dấu kéo dài âm Katakana 'ー' (\u30fc).
    """
    s = to_unicode(text).replace(u"\u3000", u" ")
    for dash in (u"\u2212", u"\u2010", u"\u2011", u"\u2012", u"\u2013", u"\u2014", u"\u2015", u"\uff0d"):
        s = s.replace(dash, u"-")
    chars = []
    for ch in s:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            chars.append(safe_unichr(code - 0xFEE0))
        else:
            chars.append(ch)
    return u" ".join(u"".join(chars).split())


def extract_base_names_from_elevation(elev_view):
    """Trích xuất tên phòng gốc từ tên View mặt đứng (và Title on Sheet nếu có).
    Ví dụ:
      '風防室 - a Copy 2' -> '風防室'
      '居室WC - b Copy 2' -> '居室WC'
      '脱衣室 124_A'       -> '脱衣室 124'
    """
    raw_names = []
    vname = to_unicode(get_element_name(elev_view)).strip()
    if vname:
        raw_names.append(vname)
    try:
        p_title = elev_view.get_Parameter(BuiltInParameter.VIEW_DESCRIPTION)
        if p_title and p_title.HasValue:
            t_str = to_unicode(p_title.AsString()).strip()
            if t_str and t_str not in raw_names:
                raw_names.append(t_str)
    except Exception:
        pass

    base_names = []
    seen = set()

    for raw in raw_names:
        cur = normalize_match_text(raw)
        # Cắt lặp các hậu tố Copy / コピー / (1) ở cuối
        for _ in range(4):
            prev = cur
            cur = re.sub(r"(?i)\s*(?:copy|コピー)(?:\s*\d+)?\s*$", u"", cur).strip()
            cur = re.sub(r"\s*\(\d+\)\s*$", u"", cur).strip()
            if cur == prev:
                break

        # Cắt hậu tố ký hiệu hướng mặt đứng (- a, _A, - b1, _1...) ở cuối
        stripped = re.sub(r"\s*[-_]\s*(?:[a-zA-Z]\d?|\d{1,2})\s*$", u"", cur).strip()
        cand = stripped if stripped else cur
        if cand:
            key = cand.lower()
            if key not in seen:
                seen.add(key)
                base_names.append(cand)

    return base_names


def get_room_norm_name_and_number(room):
    r_name = u""
    r_num = u""
    try:
        p_name = room.get_Parameter(BuiltInParameter.ROOM_NAME)
        if p_name and p_name.HasValue:
            r_name = normalize_match_text(p_name.AsString())
    except Exception:
        pass
    try:
        p_num = room.get_Parameter(BuiltInParameter.ROOM_NUMBER)
        if p_num and p_num.HasValue:
            r_num = normalize_match_text(p_num.AsString())
    except Exception:
        pass
    return r_name, r_num


def score_room_name_match(rinfo, ev_base_names):
    """Chấm điểm khớp giữa tên/số phòng của Room và tên gốc của View mặt đứng.
    Trả về 0 nếu không khớp.
    """
    rn = to_unicode(rinfo.get("norm_name", u"")).lower().strip()
    rnum = to_unicode(rinfo.get("norm_number", u"")).lower().strip()
    if not rn:
        return 0

    rn_compact = rn.replace(u" ", u"")
    best = 0

    for ev_base_raw in ev_base_names:
        ev_base = ev_base_raw.lower().strip()
        if not ev_base:
            continue
        ev_compact = ev_base.replace(u" ", u"")

        # Mức 100: Khớp chính xác cả Tên + Số phòng (VD: '脱衣室 124')
        if rnum:
            combos = (
                u"{} {}".format(rn, rnum),
                u"{} {}".format(rnum, rn),
            )
            combos_compact = (
                u"{}{}".format(rn_compact, rnum),
                u"{}{}".format(rnum, rn_compact),
            )
            if ev_base in combos or ev_compact in combos_compact:
                return 100

        # Mức 90: Khớp chính xác Tên phòng (VD: '風防室', '居室WC')
        if ev_base == rn or ev_compact == rn_compact:
            if best < 90:
                best = 90
            continue

        # Mức 85: Tên + Số phòng xuất hiện trọn vẹn theo ranh giới token
        tokens = [t for t in re.split(r"[\s\-_/\(\)\[\]]+", ev_base) if t]
        if rnum:
            for c_str in (u"{} {}".format(rn, rnum), u"{} {}".format(rnum, rn)):
                if re.search(r"(?:^|[\s\-_/\(\)\[\]])" + re.escape(c_str) + r"(?:$|[\s\-_/\(\)\[\]])", ev_base):
                    if best < 85:
                        best = 85

        # Mức 70: Tên phòng (>= 2 ký tự) xuất hiện trọn vẹn như 1 token/cụm độc lập trong tên view
        # (Phòng tên 1 ký tự như 'a' KHÔNG được khớp chứa để tránh nhầm với hậu tố '- a' hoặc tiền tố 'A棟')
        if len(rn_compact) >= 2:
            if rn in tokens:
                if best < 70:
                    best = 70
            elif re.search(r"(?:^|[\s\-_/\(\)\[\]])" + re.escape(rn) + r"(?:$|[\s\-_/\(\)\[\]])", ev_base):
                if best < 70:
                    best = 70

    return best


def get_rooms_in_plan_view_scope(plan_view, plan_z, candidate_host, link_contexts):
    """Lọc các Room (Host + Link) nằm trên đúng tầng và trong vùng nhìn (CropBox) của plan_view."""
    crop_xy = None
    try:
        if plan_view.CropBoxActive and plan_view.CropBox is not None:
            cb = plan_view.CropBox
            tf = cb.Transform
            corners = (
                XYZ(cb.Min.X, cb.Min.Y, cb.Min.Z),
                XYZ(cb.Max.X, cb.Min.Y, cb.Min.Z),
                XYZ(cb.Min.X, cb.Max.Y, cb.Min.Z),
                XYZ(cb.Max.X, cb.Max.Y, cb.Min.Z),
            )
            wpts = [tf.OfPoint(p) if tf is not None else p for p in corners]
            crop_xy = (
                min(p.X for p in wpts),
                max(p.X for p in wpts),
                min(p.Y for p in wpts),
                max(p.Y for p in wpts),
            )
    except Exception:
        crop_xy = None

    all_rooms = list(candidate_host)
    for ctx in link_contexts:
        try:
            if ctx["link_inst"].IsHidden(plan_view):
                continue
        except Exception:
            pass
        all_rooms.extend(ctx["rooms"])

    z_check = plan_z + mm_to_feet(1000.0)
    z_tol = mm_to_feet(1000.0)
    in_scope = []

    for item in all_rooms:
        bb = item.get("bb_world")
        if bb is None:
            continue
        if not ((bb[2] - z_tol) <= z_check <= (bb[5] + z_tol)):
            continue
        if crop_xy is not None:
            if bb[3] < crop_xy[0] or bb[0] > crop_xy[1] or bb[4] < crop_xy[2] or bb[1] > crop_xy[3]:
                continue
        in_scope.append(item)

    return in_scope if in_scope else all_rooms


def _room_dist2_to_elevation(rinfo, elev_view, plan_view, marker_map):
    bb = rinfo.get("bb_world")
    if bb is None:
        return 1e30
    rx = 0.5 * (bb[0] + bb[3])
    ry = 0.5 * (bb[1] + bb[4])

    ref_x = elev_view.Origin.X
    ref_y = elev_view.Origin.Y
    marker = marker_map.get(get_id_val(elev_view.Id))
    if marker is not None:
        try:
            m_bb = marker.get_BoundingBox(plan_view) or marker.get_BoundingBox(None)
            if m_bb is not None:
                ref_x = 0.5 * (m_bb.Min.X + m_bb.Max.X)
                ref_y = 0.5 * (m_bb.Min.Y + m_bb.Max.Y)
        except Exception:
            pass
    return (rx - ref_x) ** 2 + (ry - ref_y) ** 2


def find_rooms_matching_elevation_by_name(
    elev_view, plan_view, plan_level_rooms, target_phase, candidate_host, link_contexts, room_by_key, marker_map
):
    """Chỉ chọn Room trên View mặt bằng có TÊN xuất hiện trong tên View mặt đứng trên Sheet.
    Khi có nhiều phòng trùng tên trên cùng mặt bằng, kết hợp dò hình học Elevation / khoảng cách Marker
    để chọn đúng phòng thuộc Elevation đó.
    """
    ev_base_names = extract_base_names_from_elevation(elev_view)
    if not ev_base_names:
        return {}

    scored = []
    best_score = 0
    for rinfo in plan_level_rooms:
        sc = score_room_name_match(rinfo, ev_base_names)
        if sc > 0:
            if sc > best_score:
                best_score = sc
                scored = [rinfo]
            elif sc == best_score:
                scored.append(rinfo)

    if not scored:
        return {}

    if len(scored) == 1:
        return {scored[0]["room_key"]: scored[0]}

    # Có nhiều phòng trùng tên trên cùng mặt bằng -> lọc chính xác bằng hình học Elevation
    geom_rooms = find_rooms_in_elevation(
        elev_view, plan_view, target_phase, candidate_host, link_contexts, room_by_key, marker_map
    )
    intersect = {r["room_key"]: r for r in scored if r["room_key"] in geom_rooms}
    if intersect:
        return intersect

    # Fallback: chọn phòng trùng tên gần tâm ElevationMarker / Origin nhất
    nearest = min(scored, key=lambda r: _room_dist2_to_elevation(r, elev_view, plan_view, marker_map))
    return {nearest["room_key"]: nearest}


def get_plan_sketch_z(plan_view):
    try:
        sp = plan_view.SketchPlane
        if sp is not None:
            pl = sp.GetPlane()
            if pl is not None:
                return pl.Origin.Z
    except Exception:
        pass
    return get_view_elevation(plan_view)


def _flatten_pt(pt, z_val):
    return XYZ(pt.X, pt.Y, z_val)


def _flatten_curve_to_list(curve, z_val, short_tol):
    """Chiếu 1 Revit Curve về mặt phẳng z_val, trả về danh sách Curve phẳng hợp lệ."""
    out = []
    if curve is None:
        return out

    if isinstance(curve, Line):
        p0 = _flatten_pt(curve.GetEndPoint(0), z_val)
        p1 = _flatten_pt(curve.GetEndPoint(1), z_val)
        if p0.DistanceTo(p1) > short_tol:
            try:
                out.append(Line.CreateBound(p0, p1))
            except Exception:
                pass
        return out

    if isinstance(curve, Arc):
        p0 = _flatten_pt(curve.GetEndPoint(0), z_val)
        p1 = _flatten_pt(curve.GetEndPoint(1), z_val)
        try:
            pm = _flatten_pt(curve.Evaluate(0.5, True), z_val)
        except Exception:
            pm = None
        if p0.DistanceTo(p1) > short_tol and pm is not None:
            if p0.DistanceTo(pm) > short_tol and p1.DistanceTo(pm) > short_tol:
                try:
                    out.append(Arc.Create(p0, p1, pm))
                    return out
                except Exception:
                    pass
            try:
                out.append(Line.CreateBound(p0, p1))
            except Exception:
                pass
        return out

    # Ellipse / Spline / các đường cong khác -> Tessellate thành chuỗi Line phẳng
    try:
        pts = list(curve.Tessellate())
    except Exception:
        pts = []
    if len(pts) >= 2:
        prev = _flatten_pt(pts[0], z_val)
        for p in pts[1:]:
            cur = _flatten_pt(p, z_val)
            if prev.DistanceTo(cur) > short_tol:
                try:
                    out.append(Line.CreateBound(prev, cur))
                    prev = cur
                except Exception:
                    pass
    return out


def _loop_signed_area_2d(curves):
    """Ước lượng diện tích 2D (Shoelace) của 1 vòng Curve để phân biệt biên ngoài & lỗ."""
    pts = []
    for c in curves:
        try:
            tpts = list(c.Tessellate())
            if tpts:
                pts.extend(tpts[:-1])
        except Exception:
            try:
                pts.append(c.GetEndPoint(0))
            except Exception:
                pass
    n = len(pts)
    if n < 3:
        return 0.0
    area2 = 0.0
    for i in range(n):
        p1 = pts[i]
        p2 = pts[(i + 1) % n]
        area2 += (p1.X * p2.Y - p2.X * p1.Y)
    return 0.5 * area2


def _build_closed_curve_loop(raw_curves, z_val, short_tol):
    """Làm sạch, khép kín khe hở nhỏ và đóng gói thành CurveLoop hợp lệ."""
    flat = []
    for c in raw_curves:
        flat.extend(_flatten_curve_to_list(c, z_val, short_tol))
    if len(flat) < 2:
        return None, 0.0

    # Đảm bảo liên tục đầu-cuối (snap khe hở nhỏ <= 10mm)
    gap_tol = mm_to_feet(10.0)
    cleaned = []
    for idx, c in enumerate(flat):
        if not cleaned:
            cleaned.append(c)
            continue
        prev_end = cleaned[-1].GetEndPoint(1)
        cur_start = c.GetEndPoint(0)
        cur_end = c.GetEndPoint(1)
        dist = prev_end.DistanceTo(cur_start)

        if dist <= 1e-6:
            cleaned.append(c)
        elif dist <= gap_tol:
            if isinstance(c, Line):
                if prev_end.DistanceTo(cur_end) > short_tol:
                    try:
                        cleaned.append(Line.CreateBound(prev_end, cur_end))
                    except Exception:
                        pass
            elif isinstance(c, Arc):
                try:
                    pm = _flatten_pt(c.Evaluate(0.5, True), z_val)
                    cleaned.append(Arc.Create(prev_end, cur_end, pm))
                except Exception:
                    if prev_end.DistanceTo(cur_end) > short_tol:
                        cleaned.append(Line.CreateBound(prev_end, cur_end))
            else:
                if prev_end.DistanceTo(cur_end) > short_tol:
                    cleaned.append(Line.CreateBound(prev_end, cur_end))
        else:
            # Nếu khe hở lớn hơn 10mm, thêm đoạn nối thẳng để khép mạch nếu hợp lý
            if dist > short_tol:
                try:
                    cleaned.append(Line.CreateBound(prev_end, cur_start))
                except Exception:
                    pass
            cleaned.append(c)

    if len(cleaned) < 2:
        return None, 0.0

    # Khép điểm cuối về điểm đầu vòng
    first_start = cleaned[0].GetEndPoint(0)
    last_end = cleaned[-1].GetEndPoint(1)
    close_dist = last_end.DistanceTo(first_start)
    if close_dist > 1e-6:
        if close_dist <= gap_tol and isinstance(cleaned[-1], Line):
            last_start = cleaned[-1].GetEndPoint(0)
            if last_start.DistanceTo(first_start) > short_tol:
                try:
                    cleaned[-1] = Line.CreateBound(last_start, first_start)
                except Exception:
                    pass
        elif close_dist > short_tol:
            try:
                cleaned.append(Line.CreateBound(last_end, first_start))
            except Exception:
                pass

    try:
        cl = CurveLoop()
        for c in cleaned:
            cl.Append(c)
        if cl.IsOpen():
            return None, 0.0
        area = abs(_loop_signed_area_2d(cleaned))
        return cl, area
    except Exception:
        return None, 0.0


def extract_room_boundary_loops(room_info, plan_z):
    """Lấy danh sách (CurveLoop, area) phẳng tại cao độ plan_z từ Room (Host hoặc Link),
    ưu tiên trùng Core Centerline của tường (biên dạng Room chuẩn), fallback Center -> Finish.
    """
    room = room_info["room"]
    tf = room_info["tf"]
    use_tf = (tf is not None) and (not tf.IsIdentity)
    short_tol = max(doc.Application.ShortCurveTolerance * 2.0, mm_to_feet(1.0))

    boundary_modes = (
        SpatialElementBoundaryLocation.CoreCenter,
        SpatialElementBoundaryLocation.Center,
        SpatialElementBoundaryLocation.Finish,
    )

    for b_loc in boundary_modes:
        opts = SpatialElementBoundaryOptions()
        opts.SpatialElementBoundaryLocation = b_loc

        try:
            seg_lists = room.GetBoundarySegments(opts)
        except Exception:
            seg_lists = None

        if not seg_lists:
            continue

        loops_with_area = []
        for seg_list in seg_lists:
            raw_curves = []
            for seg in seg_list:
                try:
                    c = seg.GetCurve()
                    if c is None:
                        continue
                    if use_tf:
                        c = c.CreateTransformed(tf)
                    raw_curves.append(c)
                except Exception:
                    continue
            cl, area = _build_closed_curve_loop(raw_curves, plan_z, short_tol)
            if cl is not None and area > 1e-4:
                loops_with_area.append((cl, area))

        if loops_with_area:
            loops_with_area.sort(key=lambda x: x[1], reverse=True)
            return loops_with_area

    return []


def create_filled_region_for_room(plan_view, fr_type_id, room_info, plan_z, invisible_style_id, send_to_back):
    """Tạo FilledRegion theo biên dạng Room trên plan_view và gắn dấu schema."""
    loops_with_area = extract_room_boundary_loops(room_info, plan_z)
    if not loops_with_area:
        return None

    fr = None
    # Thử tạo với tất cả các vòng (biên ngoài + lỗ cột bên trong nếu có)
    try:
        loop_list = List[CurveLoop]()
        for cl, _ in loops_with_area:
            loop_list.Add(cl)
        fr = FilledRegion.Create(doc, fr_type_id, plan_view.Id, loop_list)
    except Exception:
        fr = None

    # Fallback: chỉ dùng vòng biên ngoài lớn nhất nếu có lỗ nội bộ tự cắt
    if fr is None:
        try:
            outer_list = List[CurveLoop]()
            outer_list.Add(loops_with_area[0][0])
            fr = FilledRegion.Create(doc, fr_type_id, plan_view.Id, outer_list)
        except Exception:
            fr = None

    if fr is None:
        return None

    if invisible_style_id is not None and invisible_style_id != ElementId.InvalidElementId:
        try:
            fr.SetLineStyleId(invisible_style_id)
        except Exception:
            pass

    if send_to_back:
        try:
            DetailElementOrderUtils.SendToBack(doc, plan_view, fr.Id)
        except Exception:
            pass

    stamp_tool_entity(fr, room_info["room_key"])
    return fr


# ==============================================================================
# TÍNH TỌA ĐỘ TỐI ƯU & GẮN ROOM TAG (HỖ TRỢ HOST & LINKED ROOM)
# ==============================================================================
def _room_outer_polygon_2d(room_info):
    """Lấy đa giác 2D biên ngoài (tọa độ World) của Room để hỗ trợ tính tâm nội tiếp."""
    room = room_info["room"]
    tf = room_info["tf"]
    use_tf = (tf is not None) and (not tf.IsIdentity)
    opts = SpatialElementBoundaryOptions()
    opts.SpatialElementBoundaryLocation = SpatialElementBoundaryLocation.Finish
    try:
        seg_lists = room.GetBoundarySegments(opts)
    except Exception:
        return []
    if not seg_lists:
        return []

    best_poly = []
    best_area = -1.0
    for seg_list in seg_lists:
        pts = []
        for seg in seg_list:
            try:
                c = seg.GetCurve()
                if c is None:
                    continue
                if use_tf:
                    c = c.CreateTransformed(tf)
                tpts = list(c.Tessellate())
                if tpts:
                    pts.extend([(p.X, p.Y) for p in tpts[:-1]])
            except Exception:
                continue
        if len(pts) >= 3:
            a2 = 0.0
            n = len(pts)
            for i in range(n):
                x1, y1 = pts[i]
                x2, y2 = pts[(i + 1) % n]
                a2 += (x1 * y2 - x2 * y1)
            area = abs(0.5 * a2)
            if area > best_area:
                best_area = area
                best_poly = pts
    return best_poly


def _point_to_segment_dist2(px, py, ax, ay, bx, by):
    dx = bx - ax
    dy = by - ay
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return (px - ax) ** 2 + (py - ay) ** 2
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    return (px - proj_x) ** 2 + (py - proj_y) ** 2


def _min_dist_to_polygon(px, py, poly):
    n = len(poly)
    if n < 2:
        return 0.0
    best = 1e30
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        d2 = _point_to_segment_dist2(px, py, ax, ay, bx, by)
        if d2 < best:
            best = d2
    return math.sqrt(best)


def compute_room_tag_uv(room_info):
    """Tính tọa độ UV(x, y) nằm gọn bên trong Room để đặt Room Tag đẹp nhất."""
    room = room_info["room"]
    tf = room_info["tf"]
    inv_tf = room_info["inv_tf"]
    use_tf = (tf is not None) and (not tf.IsIdentity)

    # Xác định Z kiểm tra IsPointInRoom (local space của Room)
    bb_local = room.get_BoundingBox(None)
    z_local = None
    try:
        loc = room.Location
        if loc is not None and hasattr(loc, "Point") and loc.Point is not None:
            z_local = loc.Point.Z + mm_to_feet(300.0)
    except Exception:
        z_local = None
    if z_local is None and bb_local is not None:
        z_local = 0.5 * (bb_local.Min.Z + bb_local.Max.Z)
    if z_local is None:
        z_local = 0.0

    def _is_inside_world(wx, wy):
        try:
            if bb_local is not None:
                z_w = tf.OfPoint(XYZ(0.0, 0.0, z_local)).Z if use_tf else z_local
            else:
                z_w = z_local
            pt_l = inv_tf.OfPoint(XYZ(wx, wy, z_w)) if use_tf else XYZ(wx, wy, z_w)
            return bool(room.IsPointInRoom(XYZ(pt_l.X, pt_l.Y, z_local)))
        except Exception:
            return False

    # 1. Thử tâm BoundingBox trước (nếu nằm trong phòng thì rất cân đối cho phòng hình chữ nhật)
    poly = _room_outer_polygon_2d(room_info)
    bb_w = room_info["bb_world"]

    if bb_w is not None:
        cx = 0.5 * (bb_w[0] + bb_w[3])
        cy = 0.5 * (bb_w[1] + bb_w[4])
        if _is_inside_world(cx, cy):
            # Nếu có đa giác và tâm BBox đủ thoáng thì dùng luôn, không thì so với lưới
            if not poly or _min_dist_to_polygon(cx, cy, poly) >= mm_to_feet(250.0):
                return UV(cx, cy)

        # 2. Quét lưới 7x7 tìm điểm sâu nhất trong lòng phòng (chuẩn cho phòng chữ L / hành lang gấp khúc)
        best_pt = None
        best_clearance = -1.0
        span_x = bb_w[3] - bb_w[0]
        span_y = bb_w[4] - bb_w[1]
        if span_x > 1e-3 and span_y > 1e-3:
            steps = 7
            for ix in range(1, steps):
                wx = bb_w[0] + span_x * (float(ix) / float(steps))
                for iy in range(1, steps):
                    wy = bb_w[1] + span_y * (float(iy) / float(steps))
                    if not _is_inside_world(wx, wy):
                        continue
                    clr_d = _min_dist_to_polygon(wx, wy, poly) if poly else 1.0
                    if clr_d > best_clearance:
                        best_clearance = clr_d
                        best_pt = (wx, wy)
            if best_pt is not None:
                return UV(best_pt[0], best_pt[1])

    # 3. Fallback: Location.Point của Room
    try:
        loc = room.Location
        if loc is not None and hasattr(loc, "Point") and loc.Point is not None:
            p = tf.OfPoint(loc.Point) if use_tf else loc.Point
            return UV(p.X, p.Y)
    except Exception:
        pass

    if bb_w is not None:
        return UV(0.5 * (bb_w[0] + bb_w[3]), 0.5 * (bb_w[1] + bb_w[4]))
    return None


def collect_room_tags_in_view(plan_view):
    """Lấy toàn bộ RoomTag trên plan_view (dùng OST_RoomTags vì OfClass(RoomTag) sẽ văng lỗi trong Revit API)."""
    tags = []
    if plan_view is None:
        return tags
    try:
        elems = (
            FilteredElementCollector(doc, plan_view.Id)
            .OfCategory(BuiltInCategory.OST_RoomTags)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        for el in elems:
            if isinstance(el, RoomTag):
                tags.append(el)
    except Exception:
        pass
    return tags


def get_room_tag_target_key(tag):
    """Đọc room_key ('link_id:room_id') từ một RoomTag có sẵn trên view (Host và Link)."""
    if tag is None:
        return None
    try:
        trid = tag.TaggedRoomId
        if trid is not None:
            li_id = get_id_val(trid.LinkInstanceId)
            if li_id > 0:
                le_id = get_id_val(trid.LinkedElementId)
                if le_id > 0:
                    return make_room_key(li_id, le_id)
            h_id = get_id_val(trid.HostElementId)
            if h_id > 0:
                return make_room_key(0, h_id)
    except Exception:
        pass
    try:
        lrid = tag.TaggedLocalRoomId
        if lrid is not None and get_id_val(lrid) > 0:
            return make_room_key(0, get_id_val(lrid))
    except Exception:
        pass
    try:
        rm = tag.Room
        if rm is not None:
            return make_room_key(0, get_id_val(rm.Id))
    except Exception:
        pass
    return None


def paper_mm_to_ft(paper_mm, view):
    scale = float(view.Scale) if (view is not None and view.Scale > 0) else 200.0
    return mm_to_feet(float(paper_mm) * scale)


def compute_plan_building_bounds(plan_view, plan_z, matched_map, host_rooms, link_contexts):
    """Tính khung bao 2D (xmin, xmax, ymin, ymax) của mặt bằng công trình trong plan_view."""
    crop_xy = None
    try:
        if plan_view.CropBoxActive and plan_view.CropBox is not None:
            cb = plan_view.CropBox
            tf = cb.Transform
            corners = (
                XYZ(cb.Min.X, cb.Min.Y, cb.Min.Z),
                XYZ(cb.Max.X, cb.Min.Y, cb.Min.Z),
                XYZ(cb.Min.X, cb.Max.Y, cb.Min.Z),
                XYZ(cb.Max.X, cb.Max.Y, cb.Min.Z),
            )
            wpts = [tf.OfPoint(p) if tf is not None else p for p in corners]
            crop_xy = (
                min(p.X for p in wpts),
                max(p.X for p in wpts),
                min(p.Y for p in wpts),
                max(p.Y for p in wpts),
            )
    except Exception:
        crop_xy = None

    z_check = plan_z + mm_to_feet(1000.0)
    z_tol = mm_to_feet(800.0)
    xs = []
    ys = []

    all_items = list(host_rooms)
    for ctx in link_contexts:
        all_items.extend(ctx["rooms"])

    for item in all_items:
        bb = item.get("bb_world")
        if bb is None:
            continue
        if not ((bb[2] - z_tol) <= z_check <= (bb[5] + z_tol)):
            continue
        if crop_xy is not None:
            if bb[3] < crop_xy[0] or bb[0] > crop_xy[1] or bb[4] < crop_xy[2] or bb[1] > crop_xy[3]:
                continue
        xs.append(bb[0])
        xs.append(bb[3])
        ys.append(bb[1])
        ys.append(bb[4])

    # Luôn đảm bảo khung bao chứa các phòng đang được chọn
    for rinfo in matched_map.values():
        bb = rinfo.get("bb_world")
        if bb is not None:
            xs.append(bb[0])
            xs.append(bb[3])
            ys.append(bb[1])
            ys.append(bb[4])

    if not xs or not ys:
        return None
    return (min(xs), max(xs), min(ys), max(ys))


def _spread_1d_positions(items_pos, min_gap):
    """Đẩy giãn các giá trị 1D để cách nhau ít nhất min_gap nhưng giữ nguyên trung tâm nhóm."""
    n = len(items_pos)
    if n <= 1:
        return list(items_pos)
    orig_center = sum(items_pos) / float(n)
    out = list(items_pos)
    for i in range(1, n):
        if out[i] - out[i - 1] < min_gap:
            out[i] = out[i - 1] + min_gap
    new_center = sum(out) / float(n)
    shift = orig_center - new_center
    return [v + shift for v in out]


def _estimate_tag_text_paper_mm(room_info):
    """Ước lượng bề rộng chữ Room Name trên khổ giấy (mm) theo font 1.5mm."""
    name = u""
    try:
        p_name = room_info["room"].get_Parameter(BuiltInParameter.ROOM_NAME)
        if p_name and p_name.HasValue:
            name = to_unicode(p_name.AsString()).strip()
    except Exception:
        pass
    if not name:
        name = to_unicode(room_info.get("label", u""))
    width_mm = 0.0
    for ch in name:
        width_mm += 1.75 if ord(ch) > 127 else 1.05
    return max(3.5, width_mm)


def compute_leader_tag_layouts(plan_view, tag_targets, building_bounds, room_map, half_widths):
    """Tính tọa độ tâm chữ TagHeadPosition (hx, hy) để đường Leader thẳng tắp 60° (HasElbow = False)
    từ LeaderEnd (rx, ry) ra ngoài biên tòa nhà mà mép chữ không đè tường và không đè nhau.
    tag_targets: list[(rkey, rx, ry)]
    Trả về dict[rkey -> (hx, hy)].
    """
    layouts = {}
    if not tag_targets:
        return layouts

    tan_60 = math.tan(math.radians(60.0))
    anchor_out = paper_mm_to_ft(2.2, plan_view)
    min_dx = paper_mm_to_ft(2.5, plan_view)
    min_gap_y = paper_mm_to_ft(4.5, plan_view)
    over_pad_y = paper_mm_to_ft(7.0, plan_view)

    def _get_half_w(rk):
        hw = half_widths.get(rk)
        if hw is not None and hw > 1e-4:
            return hw
        rinfo = room_map.get(rk, {})
        return paper_mm_to_ft(0.5 * _estimate_tag_text_paper_mm(rinfo), plan_view)

    if building_bounds is None:
        for rkey, rx, ry in tag_targets:
            half_w = _get_half_w(rkey)
            dx = paper_mm_to_ft(3.5, plan_view) + half_w
            hx = rx + dx
            hy = ry + dx * tan_60
            layouts[rkey] = (hx, hy)
        return layouts

    bx_min, bx_max, by_min, by_max = building_bounds
    groups = {"left": [], "right": []}

    for rkey, rx, ry in tag_targets:
        d_left = max(0.0, rx - bx_min)
        d_right = max(0.0, bx_max - rx)
        side = "left" if d_left <= d_right else "right"
        half_w = _get_half_w(rkey)

        if side == "left":
            hx0 = min(bx_min - anchor_out - half_w, rx - min_dx - half_w)
            dx0 = rx - hx0
        else:
            hx0 = max(bx_max + anchor_out + half_w, rx + min_dx + half_w)
            dx0 = hx0 - rx

        dy0 = dx0 * tan_60
        hy_up = ry + dy0
        hy_dn = ry - dy0

        # Ưu tiên hướng thẳng chéo lên 60° (như hình mẫu); chỉ đổi sang -60° nếu vượt quá cao
        if (hy_up > by_max + over_pad_y) and (hy_dn >= by_min - over_pad_y):
            dir_y = -1.0
            hy0 = hy_dn
        else:
            dir_y = 1.0
            hy0 = hy_up

        groups[side].append({
            "rkey": rkey,
            "rx": rx,
            "ry": ry,
            "half_w": half_w,
            "hx": hx0,
            "hy": hy0,
            "dir_y": dir_y,
        })

    # Giãn cách theo Y chống đè chữ trên mỗi phía, đồng thời giữ đúng góc 60° thẳng tắp về TagHeadPosition
    for side in ("left", "right"):
        arr = sorted(groups[side], key=lambda item: item["hy"])
        if not arr:
            continue

        spread_ys = _spread_1d_positions([it["hy"] for it in arr], min_gap_y)

        adjusted = []
        for idx, it in enumerate(arr):
            rx = it["rx"]
            ry = it["ry"]
            half_w = it["half_w"]
            hy = spread_ys[idx]
            min_dx_req = (
                (rx - (bx_min - anchor_out - half_w))
                if side == "left"
                else ((bx_max + anchor_out + half_w) - rx)
            )
            min_dx_req = max(min_dx_req, min_dx + half_w)
            min_dy_req = min_dx_req * tan_60

            dy_cur = hy - ry
            if abs(dy_cur) < min_dy_req:
                sign_y = 1.0 if (dy_cur >= 0.0 if abs(dy_cur) > 1e-6 else it["dir_y"] >= 0.0) else -1.0
                hy = ry + sign_y * min_dy_req

            dx_exact = abs(hy - ry) / tan_60
            hx = (rx - dx_exact) if side == "left" else (rx + dx_exact)
            adjusted.append((it["rkey"], rx, ry, half_w, hx, hy))

        # Lượt kiểm tra giãn cuối đảm bảo không có 2 chữ nào bị chồng nhau
        adjusted.sort(key=lambda x: x[5])
        final_items = []
        for idx, (rk, rx, ry, half_w, hx, hy) in enumerate(adjusted):
            if idx > 0 and (hy - final_items[-1][5]) < min_gap_y:
                hy = final_items[-1][5] + min_gap_y
                dx_exact = abs(hy - ry) / tan_60
                min_dx_req = max(
                    (rx - (bx_min - anchor_out - half_w))
                    if side == "left"
                    else ((bx_max + anchor_out + half_w) - rx),
                    min_dx + half_w,
                )
                if dx_exact < min_dx_req:
                    dx_exact = min_dx_req
                    hy = ry + dx_exact * tan_60
                hx = (rx - dx_exact) if side == "left" else (rx + dx_exact)
            final_items.append((rk, rx, ry, half_w, hx, hy))

        for rk, rx, ry, half_w, hx, hy in final_items:
            layouts[rk] = (hx, hy)

    return layouts


def apply_straight_leaders_batch(plan_view, tags_to_layout, layout_map, plan_z):
    """Bật Leader thẳng tuyệt đối (HasElbow = False — không gán LeaderElbow) cho tất cả Tag."""
    if not tags_to_layout:
        return

    # 1. Reset HasLeader = False (nếu đang bật) để đảm bảo xóa sạch Elbow cũ
    need_reset = False
    for _, tg_obj, _, _ in tags_to_layout:
        try:
            if tg_obj.HasLeader:
                tg_obj.HasLeader = False
                need_reset = True
        except Exception:
            pass
    if need_reset:
        try:
            doc.Regenerate()
        except Exception:
            pass

    # 2. Bật HasLeader = True cho cả nhóm rồi Regenerate 1 lần
    for _, tg_obj, _, _ in tags_to_layout:
        try:
            tg_obj.HasLeader = True
        except Exception:
            pass
    try:
        doc.Regenerate()
    except Exception:
        pass

    # 3. Gán TagHeadPosition và LeaderEnd (KHÔNG gán LeaderElbow -> Revit giữ thẳng 100%!)
    for rk, tg_obj, rx, ry in tags_to_layout:
        head_xy = layout_map.get(rk)
        if head_xy is None:
            continue
        hx, hy = head_xy
        try:
            tg_obj.TagHeadPosition = XYZ(hx, hy, plan_z)
        except Exception:
            pass
        try:
            tg_obj.LeaderEnd = XYZ(rx, ry, plan_z)
        except Exception:
            pass


def ensure_categories_visible(plan_view, check_room_tags):
    """Kiểm tra (và thử bật) Detail Items & Room Tags trên View mặt bằng KeyPlan."""
    warnings = []
    targets = [(BuiltInCategory.OST_DetailComponents, u"Detail Items (Filled Region)")]
    if check_room_tags:
        targets.append((BuiltInCategory.OST_RoomTags, u"Room Tags"))

    for bic, label in targets:
        try:
            cat = doc.Settings.Categories.get_Item(bic)
            if cat is None:
                continue
            if not plan_view.GetCategoryHidden(cat.Id):
                continue
            try:
                plan_view.SetCategoryHidden(cat.Id, False)
            except Exception:
                warnings.append(
                    u"View '{}' đang ẩn '{}' và bị khóa bởi View Template — cần bật trong View Template để hiển thị.".format(
                        to_unicode(get_element_name(plan_view)), label
                    )
                )
        except Exception:
            continue
    return warnings


def clear_tool_items_in_view(plan_view):
    """Xóa toàn bộ FilledRegion và RoomTag do tool này tạo trên plan_view.
    Trả về tuple (deleted_fr_count, deleted_tag_count).
    """
    del_ids = List[ElementId]()
    fr_cnt = 0
    tag_cnt = 0

    try:
        for fr in FilteredElementCollector(doc, plan_view.Id).OfClass(FilledRegion).ToElements():
            if read_tool_entity_room_key(fr) is not None:
                del_ids.Add(fr.Id)
                fr_cnt += 1
    except Exception:
        pass

    for tg in collect_room_tags_in_view(plan_view):
        if read_tool_entity_room_key(tg) is not None:
            del_ids.Add(tg.Id)
            tag_cnt += 1

    if del_ids.Count > 0:
        try:
            doc.Delete(del_ids)
        except Exception:
            for eid in del_ids:
                try:
                    doc.Delete(eid)
                except Exception:
                    pass
    return fr_cnt, tag_cnt


def sync_filled_regions_and_tags_for_sheets(
    sheet_entries,
    settings,
    selected_fr_type,
    selected_tag_type,
    preselected_plan_id=None,
    clear_only=False,
):
    """Thực thi cập nhật FilledRegion & RoomTag (hoặc xóa sạch) cho danh sách Sheet."""
    marker_map = {} if clear_only else build_elevation_marker_map()
    if clear_only:
        host_rooms, link_contexts, room_by_key = [], [], {}
    else:
        host_rooms, link_contexts, room_by_key = collect_all_rooms_and_links()

    invisible_style_id = (
        get_invisible_line_style_id()
        if (not clear_only and settings["invisible_border"])
        else ElementId.InvalidElementId
    )

    results = []
    tx_name = (
        u"KeyPlan 展開図 — Xóa Filled Region & Room Tag"
        if clear_only
        else u"KeyPlan 展開図 — Cập nhật Filled Region & Room Tag"
    )

    tx = Transaction(doc, tx_name)
    tx.Start()
    try:
        # Xác định / tạo FilledRegionType và kích hoạt RoomTagType trong Transaction
        fr_type_id = ElementId.InvalidElementId
        if not clear_only:
            if selected_fr_type is not None:
                fr_type_id = selected_fr_type.Id
            else:
                auto_frt = get_or_create_auto_fr_type(settings["hex_color"])
                if auto_frt is not None:
                    fr_type_id = auto_frt.Id

            if settings["auto_tag"] and selected_tag_type is not None:
                try:
                    if hasattr(selected_tag_type, "IsActive") and (not selected_tag_type.IsActive):
                        selected_tag_type.Activate()
                        doc.Regenerate()
                except Exception:
                    pass

        tag_type_id = selected_tag_type.Id if selected_tag_type is not None else ElementId.InvalidElementId

        for entry in sheet_entries:
            sh_label = u"{} — {}".format(entry["number"], entry["name"])
            plan_views = entry["plan_views"]
            elev_views = entry["elev_views"]

            res = {
                "sheet_label": sh_label,
                "plan_name": u"-",
                "elev_count": len(elev_views),
                "rooms": [],
                "fr_created": 0,
                "tag_created": 0,
                "tag_kept": 0,
                "cleaned": 0,
                "warnings": [],
                "status": u"OK",
            }

            plan_view = pick_keyplan_view(
                plan_views,
                preselected_view_id=preselected_plan_id if len(sheet_entries) == 1 else None,
            )
            if plan_view is None:
                res["status"] = u"Bỏ qua (không có View mặt bằng)"
                results.append(res)
                continue

            res["plan_name"] = to_unicode(get_element_name(plan_view))

            if clear_only:
                del_fr, del_tg = clear_tool_items_in_view(plan_view)
                res["cleaned"] = del_fr + del_tg
                res["status"] = u"Đã xóa {} Fill / {} Tag".format(del_fr, del_tg)
                results.append(res)
                continue

            if fr_type_id == ElementId.InvalidElementId:
                res["warnings"].append(u"Không tìm thấy hoặc không tạo được FilledRegionType.")
                res["status"] = u"Lỗi FilledRegionType"
                results.append(res)
                continue

            if not elev_views:
                if settings["sync_cleanup"]:
                    del_fr, del_tg = clear_tool_items_in_view(plan_view)
                    res["cleaned"] = del_fr + del_tg
                res["warnings"].append(u"Sheet không có View Elevation nào.")
                res["status"] = u"Không có Elevation"
                results.append(res)
                continue

            res["warnings"].extend(ensure_categories_visible(plan_view, settings["auto_tag"]))

            # Lọc Host Rooms theo Phase của plan_view để dò nhanh
            target_phase = get_view_phase(plan_view)
            target_phase_id = get_id_val(target_phase.Id) if target_phase is not None else -1
            if target_phase_id > 0:
                candidate_host = [it for it in host_rooms if it["phase_id"] == target_phase_id]
                if not candidate_host:
                    candidate_host = host_rooms
            else:
                candidate_host = host_rooms

            # Lọc Room thuộc tầng/vùng nhìn của plan_view và chỉ lấy Room có tên nằm trong tên các View mặt đứng
            plan_z = get_plan_sketch_z(plan_view)
            plan_level_rooms = get_rooms_in_plan_view_scope(
                plan_view, plan_z, candidate_host, link_contexts
            )

            matched_map = {}  # room_key -> room_info
            unmatched_elevs = []
            for ev in elev_views:
                ev_rooms = find_rooms_matching_elevation_by_name(
                    ev, plan_view, plan_level_rooms, target_phase, candidate_host, link_contexts, room_by_key, marker_map
                )
                if ev_rooms:
                    matched_map.update(ev_rooms)
                else:
                    unmatched_elevs.append(to_unicode(get_element_name(ev)))

            if unmatched_elevs:
                res["warnings"].append(
                    u"Không tìm thấy Room khớp tên trong View mặt đứng: {}".format(u", ".join(unmatched_elevs))
                )

            # 1. Xóa FilledRegion cũ do tool tạo trên plan_view (vẽ mới lại để luôn khớp biên dạng & màu mới)
            del_fr_ids = List[ElementId]()
            try:
                for fr in FilteredElementCollector(doc, plan_view.Id).OfClass(FilledRegion).ToElements():
                    if read_tool_entity_room_key(fr) is not None:
                        del_fr_ids.Add(fr.Id)
            except Exception:
                pass
            if del_fr_ids.Count > 0:
                try:
                    doc.Delete(del_fr_ids)
                except Exception:
                    for eid in del_fr_ids:
                        try:
                            doc.Delete(eid)
                        except Exception:
                            pass

            # 2. Quét RoomTag hiện có trên plan_view (dùng OST_RoomTags để thấy đủ 100% Tag có sẵn)
            existing_tags = collect_room_tags_in_view(plan_view)
            manual_tagged_keys = set()
            tool_tags = []

            for tg in existing_tags:
                tool_rkey = read_tool_entity_room_key(tg)
                actual_rkey = get_room_tag_target_key(tg)
                if tool_rkey is None:
                    if actual_rkey is not None:
                        manual_tagged_keys.add(actual_rkey)
                else:
                    tool_tags.append((tg, tool_rkey, actual_rkey))

            kept_tool_tags = {}  # room_key -> RoomTag
            del_tag_ids = List[ElementId]()

            for tg, tool_rkey, actual_rkey in tool_tags:
                eff_key = actual_rkey or tool_rkey
                is_orphan = getattr(tg, "IsOrphaned", False)

                # Nếu phòng đã có Tag thủ công sẵn, xóa Tag tool bị tạo trùng thừa
                if eff_key in manual_tagged_keys:
                    del_tag_ids.Add(tg.Id)
                    continue

                if settings["auto_tag"] and (not is_orphan) and (eff_key in matched_map) and (eff_key not in kept_tool_tags):
                    # Giữ nguyên Tag đã có (không tạo thêm), chỉ cập nhật Type nếu người dùng đổi Type
                    if tag_type_id != ElementId.InvalidElementId:
                        try:
                            if tg.GetTypeId() != tag_type_id:
                                tg.ChangeTypeId(tag_type_id)
                        except Exception:
                            pass
                    kept_tool_tags[eff_key] = tg
                    res["tag_kept"] += 1
                elif settings["sync_cleanup"] or (not settings["auto_tag"]) or is_orphan or (eff_key in kept_tool_tags):
                    del_tag_ids.Add(tg.Id)

            if del_tag_ids.Count > 0:
                try:
                    doc.Delete(del_tag_ids)
                except Exception:
                    for eid in del_tag_ids:
                        try:
                            doc.Delete(eid)
                        except Exception:
                            pass

            res["cleaned"] = del_tag_ids.Count

            # 3. Vẽ FilledRegion mới & chuẩn bị danh sách Room cần gắn/cập nhật Leader Tag
            plan_z = get_plan_sketch_z(plan_view)
            room_labels = []
            tags_to_layout = []  # list[(rkey, tag_obj, rx, ry)]
            use_leader = bool(settings.get("tag_leader", DEFAULT_TAG_LEADER))

            if settings["invisible_border"] and invisible_style_id == ElementId.InvalidElementId:
                res["warnings"].append(u"Không tìm thấy Line Style <Invisible lines> trong dự án.")

            for rkey, rinfo in matched_map.items():
                room_labels.append(rinfo["label"])

                # Tạo FilledRegion theo biên dạng Core Centerline của Room
                fr = create_filled_region_for_room(
                    plan_view,
                    fr_type_id,
                    rinfo,
                    plan_z,
                    invisible_style_id,
                    settings["send_to_back"],
                )
                if fr is not None:
                    res["fr_created"] += 1
                else:
                    res["warnings"].append(
                        u"Không lấy được biên dạng kín để vẽ Filled Region cho phòng '{}'.".format(rinfo["label"])
                    )

                # Xử lý RoomTag (tạo mới hoặc đồng bộ trạng thái Leader cho Tag cũ do tool tạo)
                if not settings["auto_tag"]:
                    continue

                if rkey in kept_tool_tags:
                    old_tg = kept_tool_tags[rkey]
                    try:
                        has_ldr = bool(old_tg.HasLeader)
                    except Exception:
                        has_ldr = False
                    if use_leader and (not has_ldr):
                        uv = compute_room_tag_uv(rinfo)
                        if uv is not None:
                            tags_to_layout.append((rkey, old_tg, uv.U, uv.V))
                    elif (not use_leader) and has_ldr:
                        try:
                            old_tg.HasLeader = False
                            uv = compute_room_tag_uv(rinfo)
                            if uv is not None:
                                old_tg.TagHeadPosition = XYZ(uv.U, uv.V, plan_z)
                        except Exception:
                            pass
                elif rkey not in manual_tagged_keys:
                    uv = compute_room_tag_uv(rinfo)
                    if uv is not None:
                        try:
                            if rinfo["is_link"]:
                                link_eid = LinkElementId(rinfo["link_inst"].Id, rinfo["room_id"])
                            else:
                                link_eid = LinkElementId(rinfo["room_id"])
                            new_tag = doc.Create.NewRoomTag(link_eid, uv, plan_view.Id)
                            if new_tag is not None:
                                if tag_type_id != ElementId.InvalidElementId:
                                    try:
                                        if new_tag.GetTypeId() != tag_type_id:
                                            new_tag.ChangeTypeId(tag_type_id)
                                    except Exception:
                                        pass
                                stamp_tool_entity(new_tag, rkey)
                                res["tag_created"] += 1
                                try:
                                    new_tag.HasLeader = False
                                except Exception:
                                    pass
                                if use_leader:
                                    tags_to_layout.append((rkey, new_tag, uv.U, uv.V))
                        except Exception as ex:
                            res["warnings"].append(
                                u"Không thể đặt Room Tag cho phòng '{}': {}".format(
                                    rinfo["label"], to_unicode(ex)
                                )
                            )

            # 4. Đo bề rộng chữ thật của từng RoomTag (khi HasLeader = False) và đặt Leader thẳng tắp 60°
            if tags_to_layout:
                try:
                    doc.Regenerate()
                except Exception:
                    pass
                half_widths = {}
                for rk, tg_obj, _, _ in tags_to_layout:
                    try:
                        bb_t = tg_obj.get_BoundingBox(plan_view)
                        if bb_t is not None and (bb_t.Max.X - bb_t.Min.X) > 1e-4:
                            half_widths[rk] = 0.5 * (bb_t.Max.X - bb_t.Min.X)
                    except Exception:
                        pass

                b_bounds = compute_plan_building_bounds(
                    plan_view, plan_z, matched_map, host_rooms, link_contexts
                )
                layout_map = compute_leader_tag_layouts(
                    plan_view,
                    [(rk, rx, ry) for (rk, _, rx, ry) in tags_to_layout],
                    b_bounds,
                    matched_map,
                    half_widths,
                )
                apply_straight_leaders_batch(plan_view, tags_to_layout, layout_map, plan_z)

            room_labels.sort(key=natural_sort_key)
            res["rooms"] = room_labels

            parts = [u"{} Fill".format(res["fr_created"])]
            if settings["auto_tag"]:
                tag_txt = u"{} Tag mới".format(res["tag_created"])
                if res["tag_kept"] > 0:
                    tag_txt += u" (giữ {})".format(res["tag_kept"])
                parts.append(tag_txt)
            if res["cleaned"] > 0:
                parts.append(u"xóa {} Tag cũ".format(res["cleaned"]))
            res["status"] = u" / ".join(parts)
            results.append(res)

        tx.Commit()
    except Exception:
        if tx.HasStarted():
            tx.RollBack()
        raise

    return results


# ==============================================================================
# GIAO DIỆN WPF
# ==============================================================================
class KeyPlanWindow(forms.WPFWindow):
    def __init__(self, xaml_path, sheet_entries, active_sheet_entry, fr_types, room_tag_types, settings):
        forms.WPFWindow.__init__(self, xaml_path)

        self._sheet_entries = sheet_entries
        self._active_entry = active_sheet_entry
        self._fr_types = fr_types
        self._room_tag_types = room_tag_types
        self._settings = dict(settings)
        self._selected_sheet_ids = set()
        self._visible_checkboxes = []
        self._is_updating_list = False

        self.result_action = None  # "run" | "clear" | None
        self.result_sheets = []
        self.result_settings = None
        self.result_fr_type = None
        self.result_tag_type = None

        self._init_controls()
        self._bind_events()
        self._rebuild_sheet_list()
        self._update_scope_ui()
        self._update_fr_color_ui()
        self._update_tag_ui()
        self._update_selected_count()

    def _init_controls(self):
        # Scope mặc định
        if self._active_entry is not None:
            e = self._active_entry
            self.txt_active_sheet_info.Text = u"Sheet đang mở: {} — {}  (Mặt bằng: {} | Elevation: {})".format(
                e["number"], e["name"], len(e["plan_views"]), len(e["elev_views"])
            )
            self.rb_active_sheet.IsEnabled = True
            self.rb_active_sheet.IsChecked = True
            self._selected_sheet_ids.add(e["sheet_id"])
        else:
            self.txt_active_sheet_info.Text = u"Sheet đang mở (View hiện tại không phải là Sheet)"
            self.rb_active_sheet.IsEnabled = False
            self.rb_multi_sheets.IsChecked = True

        # FilledRegionType ComboBox
        self.cmb_fr_type.Items.Clear()
        saved_fr = self._settings.get("fr_type_name", AUTO_FR_TYPE_LABEL)
        fr_sel_idx = 0
        for idx, (label, _) in enumerate(self._fr_types):
            self.cmb_fr_type.Items.Add(label)
            if label == saved_fr:
                fr_sel_idx = idx
        if self.cmb_fr_type.Items.Count > 0:
            self.cmb_fr_type.SelectedIndex = fr_sel_idx

        # Room Tag Type ComboBox (ưu tiên dタグ_部屋_一般 : 名前 1.5mm)
        self.cmb_room_tag_type.Items.Clear()
        saved_tag = self._settings.get("room_tag_label", u"")
        tag_sel_idx = 0
        found_saved = False
        for idx, (label, _, is_pref) in enumerate(self._room_tag_types):
            self.cmb_room_tag_type.Items.Add(label)
            if saved_tag and label == saved_tag:
                tag_sel_idx = idx
                found_saved = True
            elif (not found_saved) and is_pref:
                tag_sel_idx = idx
        if self.cmb_room_tag_type.Items.Count > 0:
            self.cmb_room_tag_type.SelectedIndex = tag_sel_idx
        else:
            self.cmb_room_tag_type.Items.Add(u"(Không tìm thấy Room Tag Family trong dự án)")
            self.cmb_room_tag_type.SelectedIndex = 0
            self.chk_auto_tag.IsChecked = False

        # Options
        self._set_hex_color(self._settings["hex_color"])
        self.chk_invisible_border.IsChecked = bool(self._settings["invisible_border"])
        self.chk_send_to_back.IsChecked = bool(self._settings["send_to_back"])
        if self._room_tag_types:
            self.chk_auto_tag.IsChecked = bool(self._settings["auto_tag"])
        self.chk_tag_leader.IsChecked = bool(self._settings.get("tag_leader", DEFAULT_TAG_LEADER))
        self.chk_sync_cleanup.IsChecked = bool(self._settings["sync_cleanup"])

    def _bind_events(self):
        self.rb_active_sheet.Checked += self._on_scope_changed
        self.rb_multi_sheets.Checked += self._on_scope_changed

        self.txt_search.TextChanged += self._on_filter_changed
        self.chk_only_valid.Checked += self._on_filter_changed
        self.chk_only_valid.Unchecked += self._on_filter_changed

        self.btn_select_all.Click += self._on_select_all
        self.btn_select_none.Click += self._on_select_none

        self.cmb_fr_type.SelectionChanged += self._on_fr_type_changed
        self.txt_hex_color.TextChanged += self._on_hex_changed

        preset_map = (
            (self.btn_col_pink, u"#F9B0D0"),
            (self.btn_col_magenta, u"#E11D74"),
            (self.btn_col_mint, u"#6EE7B7"),
            (self.btn_col_yellow, u"#FDE68A"),
            (self.btn_col_cyan, u"#99F6E4"),
            (self.btn_col_orange, u"#FDBA74"),
            (self.btn_col_gray, u"#CBD5E1"),
        )
        for btn, hx in preset_map:
            btn.Click += self._make_preset_handler(hx)

        self.btn_col_picker.Click += self._on_pick_color

        self.chk_auto_tag.Checked += self._on_auto_tag_changed
        self.chk_auto_tag.Unchecked += self._on_auto_tag_changed

        self.btn_clear_all.Click += self._on_clear_all
        self.btn_cancel.Click += self._on_cancel
        self.btn_run.Click += self._on_run

    def _make_preset_handler(self, hex_val):
        def _handler(sender, args):
            self._set_hex_color(hex_val)
        return _handler

    def _set_hex_color(self, hex_val):
        self.txt_hex_color.Text = to_unicode(hex_val).upper()
        rgb = parse_hex_color(hex_val)
        if rgb is not None:
            self.brd_color_preview.Background = SolidColorBrush(
                MediaColor.FromRgb(rgb[0], rgb[1], rgb[2])
            )

    def _on_hex_changed(self, sender, args):
        rgb = parse_hex_color(self.txt_hex_color.Text)
        if rgb is not None:
            self.brd_color_preview.Background = SolidColorBrush(
                MediaColor.FromRgb(rgb[0], rgb[1], rgb[2])
            )

    def _on_pick_color(self, sender, args):
        dlg = ColorDialog()
        dlg.FullOpen = True
        rgb = parse_hex_color(self.txt_hex_color.Text)
        if rgb is not None:
            dlg.Color = DrawingColor.FromArgb(rgb[0], rgb[1], rgb[2])
        if dlg.ShowDialog() == DialogResult.OK:
            c = dlg.Color
            self._set_hex_color(rgb_to_hex(c.R, c.G, c.B))

    def _on_scope_changed(self, sender, args):
        self._update_scope_ui()

    def _update_scope_ui(self):
        multi = bool(self.rb_multi_sheets.IsChecked)
        self.panel_sheet_list.IsEnabled = multi
        self.panel_sheet_list.Opacity = 1.0 if multi else 0.52

    def _on_fr_type_changed(self, sender, args):
        self._update_fr_color_ui()

    def _update_fr_color_ui(self):
        is_auto = (self.cmb_fr_type.SelectedIndex == 0)
        self.panel_auto_color.IsEnabled = is_auto
        self.panel_auto_color.Opacity = 1.0 if is_auto else 0.45

    def _on_auto_tag_changed(self, sender, args):
        self._update_tag_ui()

    def _update_tag_ui(self):
        enabled = bool(self.chk_auto_tag.IsChecked) and bool(self._room_tag_types)
        self.panel_tag_options.IsEnabled = enabled
        self.panel_tag_options.Opacity = 1.0 if enabled else 0.45
        self.chk_tag_leader.IsEnabled = enabled
        self.chk_tag_leader.Opacity = 1.0 if enabled else 0.45

    def _on_filter_changed(self, sender, args):
        self._rebuild_sheet_list()

    def _rebuild_sheet_list(self):
        self._is_updating_list = True
        try:
            self.lst_sheets.Items.Clear()
            self._visible_checkboxes = []

            query = to_unicode(self.txt_search.Text).strip().lower()
            only_valid = bool(self.chk_only_valid.IsChecked)

            for entry in self._sheet_entries:
                if only_valid and (not entry["is_valid"]):
                    continue
                if query:
                    hay = u"{} {}".format(entry["number"], entry["name"]).lower()
                    if query not in hay:
                        continue

                cb = CheckBox()
                cb.Margin = Thickness(2, 3, 2, 3)
                cb.VerticalContentAlignment = VerticalAlignment.Center
                cb.Tag = entry["sheet_id"]
                cb.IsChecked = entry["sheet_id"] in self._selected_sheet_ids

                sp = StackPanel()
                sp.Orientation = Orientation.Horizontal

                tb_num = TextBlock()
                tb_num.Text = entry["number"]
                tb_num.FontWeight = FontWeights.SemiBold
                tb_num.Foreground = make_brush("#0F172A")
                tb_num.MinWidth = 74

                tb_sep = TextBlock()
                tb_sep.Text = u" — "
                tb_sep.Foreground = make_brush("#94A3B8")

                tb_name = TextBlock()
                tb_name.Text = entry["name"]
                tb_name.Foreground = make_brush("#334155")

                tb_badge = TextBlock()
                tb_badge.Text = u"  [Plan: {} | Elev: {}]".format(
                    len(entry["plan_views"]), len(entry["elev_views"])
                )
                tb_badge.Foreground = make_brush("#1B6E5E" if entry["is_valid"] else "#94A3B8")
                tb_badge.FontSize = 11

                sp.Children.Add(tb_num)
                sp.Children.Add(tb_sep)
                sp.Children.Add(tb_name)
                sp.Children.Add(tb_badge)
                cb.Content = sp

                cb.Checked += self._on_sheet_checkbox_toggled
                cb.Unchecked += self._on_sheet_checkbox_toggled

                self.lst_sheets.Items.Add(cb)
                self._visible_checkboxes.append(cb)
        finally:
            self._is_updating_list = False
        self._update_selected_count()

    def _on_sheet_checkbox_toggled(self, sender, args):
        if self._is_updating_list:
            return
        sid = sender.Tag
        if bool(sender.IsChecked):
            self._selected_sheet_ids.add(sid)
        else:
            self._selected_sheet_ids.discard(sid)
        self._update_selected_count()

    def _on_select_all(self, sender, args):
        self._is_updating_list = True
        try:
            for cb in self._visible_checkboxes:
                cb.IsChecked = True
                self._selected_sheet_ids.add(cb.Tag)
        finally:
            self._is_updating_list = False
        self._update_selected_count()

    def _on_select_none(self, sender, args):
        self._is_updating_list = True
        try:
            for cb in self._visible_checkboxes:
                cb.IsChecked = False
                self._selected_sheet_ids.discard(cb.Tag)
        finally:
            self._is_updating_list = False
        self._update_selected_count()

    def _update_selected_count(self):
        self.txt_selected_count.Text = u"Đã chọn: {} Sheet".format(len(self._selected_sheet_ids))

    def _collect_target_sheets(self):
        if bool(self.rb_active_sheet.IsChecked) and self._active_entry is not None:
            return [self._active_entry]
        return [e for e in self._sheet_entries if e["sheet_id"] in self._selected_sheet_ids]

    def _collect_validated_settings(self):
        fr_idx = self.cmb_fr_type.SelectedIndex
        if fr_idx < 0 or fr_idx >= len(self._fr_types):
            fr_idx = 0
        fr_label, fr_type_obj = self._fr_types[fr_idx]

        hex_col = to_unicode(self.txt_hex_color.Text).strip()
        rgb = parse_hex_color(hex_col)
        if fr_type_obj is None and rgb is None:
            forms.alert(
                u"Mã màu Hex không hợp lệ (ví dụ hợp lệ: #F9B0D0 hoặc #E11D74).",
                title=u"KeyPlan 展開図",
            )
            return None, None, None
        clean_hex = rgb_to_hex(rgb[0], rgb[1], rgb[2]) if rgb is not None else DEFAULT_HEX_COLOR

        auto_tag = bool(self.chk_auto_tag.IsChecked)
        tag_label = u""
        tag_type_obj = None
        if auto_tag:
            if not self._room_tag_types:
                forms.alert(
                    u"Dự án chưa load Family Room Tag nào. Vui lòng load '{}' hoặc bỏ chọn Tự động gắn Room Tag.".format(
                        PREFERRED_ROOM_TAG_FAMILY
                    ),
                    title=u"KeyPlan 展開図",
                )
                return None, None, None
            t_idx = self.cmb_room_tag_type.SelectedIndex
            if 0 <= t_idx < len(self._room_tag_types):
                tag_label, tag_type_obj, _ = self._room_tag_types[t_idx]

        new_settings = {
            "fr_type_name": fr_label,
            "hex_color": clean_hex,
            "invisible_border": bool(self.chk_invisible_border.IsChecked),
            "send_to_back": bool(self.chk_send_to_back.IsChecked),
            "auto_tag": auto_tag,
            "tag_leader": bool(self.chk_tag_leader.IsChecked),
            "room_tag_label": tag_label,
            "sync_cleanup": bool(self.chk_sync_cleanup.IsChecked),
        }
        return new_settings, fr_type_obj, tag_type_obj

    def _on_run(self, sender, args):
        sheets = self._collect_target_sheets()
        if not sheets:
            forms.alert(u"Vui lòng chọn ít nhất 1 Sheet để cập nhật.", title=u"KeyPlan 展開図")
            return

        new_settings, fr_type_obj, tag_type_obj = self._collect_validated_settings()
        if new_settings is None:
            return

        self.result_action = "run"
        self.result_sheets = sheets
        self.result_settings = new_settings
        self.result_fr_type = fr_type_obj
        self.result_tag_type = tag_type_obj
        self.Close()

    def _on_clear_all(self, sender, args):
        sheets = self._collect_target_sheets()
        if not sheets:
            forms.alert(u"Vui lòng chọn ít nhất 1 Sheet để xóa Fill & Tag.", title=u"KeyPlan 展開図")
            return

        self.result_action = "clear"
        self.result_sheets = sheets
        self.result_settings = self._settings
        self.result_fr_type = None
        self.result_tag_type = None
        self.Close()

    def _on_cancel(self, sender, args):
        self.result_action = None
        self.Close()


# ==============================================================================
# BÁO CÁO KẾT QUẢ
# ==============================================================================
def print_report(results, clear_only=False):
    output.close_others()
    title = (
        u"KeyPlan 展開図 — Kết quả xóa Filled Region & Room Tag"
        if clear_only
        else u"KeyPlan 展開図 — Kết quả cập nhật Filled Region & Room Tag"
    )
    output.print_md(u"### {}".format(title))

    table_data = []
    all_warnings = []

    for r in results:
        rooms_str = u", ".join(r["rooms"]) if r["rooms"] else u"-"
        table_data.append([
            r["sheet_label"],
            r["plan_name"],
            to_unicode(r["elev_count"]),
            r["status"],
            rooms_str,
        ])
        for w in r["warnings"]:
            all_warnings.append((r["sheet_label"], w))

    output.print_table(
        table_data=table_data,
        columns=[u"Sheet", u"View Mặt bằng (KeyPlan)", u"Số Elev", u"Kết quả", u"Danh sách Room"],
    )

    if all_warnings:
        output.print_md(u"#### Lưu ý / Cảnh báo")
        for sh_lbl, msg in all_warnings:
            output.print_md(u"- **{}**: {}".format(sh_lbl, msg))


# ==============================================================================
# MAIN
# ==============================================================================
def main():
    sheet_entries = build_sheet_entries()
    if not sheet_entries:
        forms.alert(u"Dự án hiện chưa có Sheet nào.", title=u"KeyPlan 展開図")
        return

    active_view = uidoc.ActiveView
    active_sheet_entry = None
    if isinstance(active_view, ViewSheet):
        act_id = get_id_val(active_view.Id)
        for e in sheet_entries:
            if e["sheet_id"] == act_id:
                active_sheet_entry = e
                break

    fr_types = get_filled_region_types()
    if len(fr_types) <= 1:
        forms.alert(u"Dự án hiện không có FilledRegionType nào để làm mẫu.", title=u"KeyPlan 展開図")
        return

    room_tag_types = get_room_tag_types()
    settings = load_settings()
    preselected_plan_id = get_preselected_plan_view_id() if active_sheet_entry is not None else None

    xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
    win = KeyPlanWindow(xaml_path, sheet_entries, active_sheet_entry, fr_types, room_tag_types, settings)
    win.ShowDialog()

    if win.result_action is None:
        return

    if win.result_action == "run":
        save_settings(win.result_settings)
        results = sync_filled_regions_and_tags_for_sheets(
            win.result_sheets,
            win.result_settings,
            win.result_fr_type,
            win.result_tag_type,
            preselected_plan_id=preselected_plan_id,
            clear_only=False,
        )
        print_report(results, clear_only=False)
    elif win.result_action == "clear":
        results = sync_filled_regions_and_tags_for_sheets(
            win.result_sheets,
            win.result_settings,
            None,
            None,
            preselected_plan_id=preselected_plan_id,
            clear_only=True,
        )
        print_report(results, clear_only=True)


if __name__ == "__main__":
    main()
