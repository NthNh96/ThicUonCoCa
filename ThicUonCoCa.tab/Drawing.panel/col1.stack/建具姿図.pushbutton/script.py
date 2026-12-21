# -*- coding: utf-8 -*-
__title__ = "建具姿図"
__doc__ = "Tự động tạo 2D mặt đứng cửa đi / cửa sổ / Curtain Wall (Masking Region, Dim, Tag, Line trần & khung lùa âm tường)"

import io
import json
import os
import tempfile

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from System.Collections.Generic import List
from Autodesk.Revit.DB import *
from Autodesk.Revit.UI import *
from pyrevit import revit, DB, UI, forms

doc = revit.doc
uidoc = revit.uidoc

# ==============================================================================
# CẤU HÌNH TÊN STYLE, FAMILY, PARAMETER & KÍCH THƯỚC
# ==============================================================================
CEILING_LINE_STYLE_NAME = "1TS02-1"
MASKING_LINE_STYLE_NAME = "0-1"
POCKET_LINE_STYLE_NAME = "3HA01-1"
FILLED_REGION_FALLBACK_TYPE = u"白"

PREFERRED_DIM_TYPE_NAME = u"Meiryo 1.5mm"

DOOR_TAG_FAMILY = u"dタグ_建具_ドア"
DOOR_TAG_TYPE = u"STD"
DOOR_HOUKI_TAG_TYPE = u"法規"

WINDOW_TAG_FAMILY = u"dタグ_建具_窓"
WINDOW_TAG_TYPE = u"STD"
WINDOW_HOUKI_TAG_TYPE = u"法規"

HOUKI_PARAM_KEYWORD = u"法"
HOUKI_EXCLUDE_KEYWORDS = (u"寸法",)
HOUKI_EMPTY_VALUES = set([u"", u"-", u"－", u"ー", u"—", u"–", u"―", u"−"])
HOUKI_DASH_CHARS = set([u"-", u"－", u"ー", u"—", u"–", u"―", u"−", u"‐", u"‑"])

NONE_TAG_LABEL = u"(Không đặt)"
SETTINGS_FILE_NAME = "last_settings.json"
DIM_POS_ABOVE_CEILING = u"above_ceiling"
DIM_POS_BELOW_LEVEL = u"below_level"

POCKET_KEYWORD = u"引込"
HIKINOKOSHI_PARAM_KEYWORD = u"引残し"
SLIDING_KEYWORDS = (u"引分", u"引戸", u"片引", u"ハンガー")

DIM_PREFIX_CH = "CH"
DIM_PREFIX_YUKO = u"有効"

# Kích thước mô hình cố định (mm)
CROP_OFFSET_MM = 500.0
MASK_OUTER_OFFSET_MM = 100.0
CEIL_EXT_MM = 500.0
DEFAULT_FRAME_WIDTH_MM = 25.0

# Kích thước tỉ lệ theo khổ giấy (mm trên giấy × view.Scale)
DIM_FIRST_OFFSET_PAPER_MM = 6.0     # 600mm ở tỉ lệ 1:100
DIM_LAYER_STEP_PAPER_MM = 3.0       # 300mm ở tỉ lệ 1:100 (3.0 * view.Scale)
LEVEL_LEFT_PAST_DIM_PAPER_MM = 7.0  # 700mm ở tỉ lệ 1:100

TAG_STD_DX_PAPER_MM = 13.5          # 1350mm bên trái x_min ở tỉ lệ 1:100 (dịch trái thêm 400mm)
TAG_STD_DZ_1DIM_PAPER_MM = 7.5      # 750mm trên trần khi có 1 lớp dim ngang
TAG_STD_DZ_2DIM_DOOR_PAPER_MM = 8.7 # 870mm trên trần khi có 2 lớp dim ngang (Door)
TAG_STD_DZ_2DIM_WIN_PAPER_MM = 9.1  # 910mm trên trần khi có 2 lớp dim ngang (Window)

DIM_SMALL_SEG_PAPER_MM = 2.5        # Đoạn dim ở đầu/cuối < 2.5mm trên giấy (250mm ở 1:100) sẽ đẩy số ra ngoài

TAG_HOUKI_DX_DOOR_PAPER_MM = 6.0    # 600mm bên phải tag STD (Door)
TAG_HOUKI_DZ_DOOR_PAPER_MM = 0.4    # +40mm lệch Z so với tâm tag tam giác (Door)
TAG_HOUKI_DX_WIN_PAPER_MM = 5.35    # 535mm bên phải tag STD (Window)
TAG_HOUKI_DZ_WIN_PAPER_MM = 0.0     # Ngang hàng với tag tròn (Window)


def eid_int(eid):
    if eid is None:
        return -1
    try:
        return int(eid.Value)
    except Exception:
        try:
            return int(eid.IntegerValue)
        except Exception:
            return -1


def mm_to_ft(mm):
    return UnitUtils.ConvertToInternalUnits(float(mm), UnitTypeId.Millimeters)


def ft_to_mm(ft):
    return UnitUtils.ConvertFromInternalUnits(float(ft), UnitTypeId.Millimeters)


def paper_mm_to_ft(paper_mm, view):
    scale = float(view.Scale) if (view and view.Scale > 0) else 100.0
    return mm_to_ft(float(paper_mm) * scale)


def to_unicode(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)
    except Exception:
        return u""


def get_element_name(el):
    if el is None:
        return u""
    try:
        param = el.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        if param and param.AsString():
            return to_unicode(param.AsString())
    except Exception:
        pass
    try:
        return to_unicode(Element.Name.GetValue(el))
    except Exception:
        pass
    try:
        return to_unicode(el.Name)
    except Exception:
        return u""


def _read_single_param_string(p):
    if p is None:
        return u""
    try:
        if not p.HasValue:
            return u""
        if p.StorageType == StorageType.String:
            val = p.AsString()
            return to_unicode(val).strip() if val is not None else u""
        vs = p.AsValueString()
        return to_unicode(vs).strip() if vs is not None else u""
    except Exception:
        return u""


def get_param_string(el, param_name):
    if el is None or not param_name:
        return u""
    try:
        params = el.GetParameters(param_name)
        if params:
            for p in params:
                val = _read_single_param_string(p)
                if val:
                    return val
    except Exception:
        pass
    try:
        p = el.LookupParameter(param_name)
        return _read_single_param_string(p)
    except Exception:
        pass
    return u""


def get_param_double_ft(el, param_name):
    if el is None:
        return None
    try:
        p = el.LookupParameter(param_name)
        if p and p.HasValue and p.StorageType == StorageType.Double:
            return p.AsDouble()
    except Exception:
        pass
    return None


def _is_yesno_param(p):
    try:
        if hasattr(p.Definition, "GetDataType") and hasattr(SpecTypeId, "Boolean"):
            return p.Definition.GetDataType() == SpecTypeId.Boolean.YesNo
    except Exception:
        pass
    try:
        return str(p.Definition.ParameterType) == "YesNo"
    except Exception:
        pass
    return False


def is_valid_houki_text(val):
    """Kiểm tra giá trị có chứa ít nhất 1 ký tự chữ hoặc số (loại bỏ trống và dấu gạch '-')."""
    s = to_unicode(val).strip()
    if not s or s in HOUKI_EMPTY_VALUES:
        return False
    for ch in s:
        if ch in HOUKI_DASH_CHARS or ch.isspace():
            continue
        if ch.isalnum():
            return True
    return False


def get_houki_value(opening):
    """Tìm giá trị hợp lệ (chữ hoặc số) từ bất kỳ parameter nào của cửa (Instance/Type) có tên chứa '法' (trừ '寸法')."""
    if opening is None:
        return u""
    targets = [opening]
    if hasattr(opening, "Symbol") and opening.Symbol:
        targets.append(opening.Symbol)
    for el in targets:
        try:
            for p in el.Parameters:
                try:
                    defn = p.Definition
                    if defn is None:
                        continue
                    pname = to_unicode(defn.Name).strip()
                    if not pname or (HOUKI_PARAM_KEYWORD not in pname):
                        continue
                    if any(ex in pname for ex in HOUKI_EXCLUDE_KEYWORDS):
                        continue
                    if p.StorageType == StorageType.String:
                        val = _read_single_param_string(p)
                    elif p.StorageType == StorageType.Integer and p.HasValue and not _is_yesno_param(p):
                        val = to_unicode(p.AsInteger())
                    else:
                        continue
                    if is_valid_houki_text(val):
                        return val
                except Exception:
                    continue
        except Exception:
            continue
    return u""


def should_place_houki_tag(opening):
    return len(get_houki_value(opening)) > 0


def get_hikinokoshi_ft(opening):
    """Tìm giá trị (feet > 1mm) của parameter (Instance/Type) chứa chữ '引残し' trên cửa."""
    if opening is None:
        return None
    targets = [opening]
    if hasattr(opening, "Symbol") and opening.Symbol:
        targets.append(opening.Symbol)
    for el in targets:
        try:
            for p in el.Parameters:
                try:
                    defn = p.Definition
                    if defn is None:
                        continue
                    pname = to_unicode(defn.Name).strip()
                    if not pname or (HIKINOKOSHI_PARAM_KEYWORD not in pname):
                        continue
                    if p.StorageType == StorageType.Double and p.HasValue:
                        val = p.AsDouble()
                        if val > mm_to_ft(1.0):
                            return val
                except Exception:
                    continue
        except Exception:
            continue
    return None


# ==============================================================================
# LẤY SECTION VIEW TỪ PROJECT BROWSER HOẶC TRÊN SHEET
# ==============================================================================
def get_selected_sections():
    sel_ids = uidoc.Selection.GetElementIds()
    sections = []
    seen_ids = set()

    def add_view_if_section(v):
        if isinstance(v, ViewSection) and not v.IsTemplate and eid_int(v.Id) not in seen_ids:
            seen_ids.add(eid_int(v.Id))
            sections.append(v)

    for eid in sel_ids:
        el = doc.GetElement(eid)
        if isinstance(el, ViewSection):
            add_view_if_section(el)
        elif isinstance(el, Viewport):
            linked_view = doc.GetElement(el.ViewId)
            add_view_if_section(linked_view)

    if not sections and isinstance(doc.ActiveView, ViewSheet):
        sheet = doc.ActiveView
        vp_ids = sheet.GetAllViewports()
        sheet_sections = []
        for vpid in vp_ids:
            vp = doc.GetElement(vpid)
            if vp:
                v = doc.GetElement(vp.ViewId)
                if isinstance(v, ViewSection) and not v.IsTemplate:
                    sheet_sections.append(v)
        if sheet_sections:
            selected = forms.SelectFromList.show(
                sheet_sections,
                title=u"Chọn Section View trên Sheet: {}".format(to_unicode(sheet.SheetNumber)),
                name_attr="Name",
                multiselect=True,
                button_name=u"Chạy tự động 2D"
            )
            if selected:
                for v in selected:
                    add_view_if_section(v)

    if not sections and isinstance(doc.ActiveView, ViewSection):
        add_view_if_section(doc.ActiveView)

    return sections


# ==============================================================================
# TÌM LINE STYLE, DIMENSION TYPE, FALLBACK REGION TYPE & TAG SYMBOL
# ==============================================================================
def get_line_style_id(name):
    cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
    if not cat:
        return ElementId.InvalidElementId
    for subcat in cat.SubCategories:
        if get_element_name(subcat) == name:
            gs = subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
            if gs:
                return gs.Id
    return ElementId.InvalidElementId


def get_existing_region_type(type_name=FILLED_REGION_FALLBACK_TYPE):
    types = FilteredElementCollector(doc).OfClass(FilledRegionType).ToElements()
    for t in types:
        if get_element_name(t) == type_name:
            return t
    return None


def get_dimension_type(type_name=PREFERRED_DIM_TYPE_NAME):
    types = FilteredElementCollector(doc).OfClass(DimensionType).ToElements()
    for t in types:
        if t.StyleType == DimensionStyleType.Linear and get_element_name(t) == type_name:
            return t
    return None


def get_tag_symbol(bic, fam_name, type_name):
    collector = FilteredElementCollector(doc).OfCategory(bic).OfClass(FamilySymbol)
    for sym in collector:
        if to_unicode(sym.FamilyName) == fam_name and get_element_name(sym) == type_name:
            return sym
    return None


def disable_dimension_leader(dim):
    if dim is None:
        return
    try:
        p_leader = dim.get_Parameter(BuiltInParameter.DIM_LEADER)
        if p_leader and not p_leader.IsReadOnly:
            p_leader.Set(0)
    except Exception:
        pass


def adjust_small_dim_segment_texts(dim, view):
    """Đẩy số dim ở đoạn đầu/cuối quá nhỏ (< 2.5mm trên giấy) ra ngoài đường gióng để tránh đè nét và không hiện leader."""
    if dim is None or dim.NumberOfSegments < 2:
        return
    disable_dimension_leader(dim)

    try:
        d_curve = dim.Curve
        if not isinstance(d_curve, Line):
            return
        d_dir = d_curve.Direction.Normalize()
        r_dir = view.RightDirection.Normalize()
        u_dir = view.UpDirection.Normalize()
        orig = view.Origin

        if abs(d_dir.DotProduct(r_dir)) > 0.85:
            axis_dir = r_dir
        elif abs(d_dir.DotProduct(u_dir)) > 0.85:
            axis_dir = u_dir
        else:
            return

        segs = list(dim.Segments)
        if len(segs) < 2:
            return
        segs.sort(key=lambda s: (s.Origin - orig).DotProduct(axis_dir))

        small_thresh_ft = paper_mm_to_ft(DIM_SMALL_SEG_PAPER_MM, view)

        def calc_shift(seg):
            txt = to_unicode(seg.ValueString).strip()
            tlen = len(txt)
            clear_paper = 1.9 if tlen <= 2 else (2.2 if tlen == 3 else 2.6)
            return 0.5 * seg.Value + paper_mm_to_ft(clear_paper, view)

        first_seg = segs[0]
        if first_seg.Value is not None and first_seg.Value < small_thresh_ft and first_seg.IsTextPositionAdjustable():
            first_seg.TextPosition = first_seg.TextPosition - axis_dir * calc_shift(first_seg)

        last_seg = segs[-1]
        if last_seg.Value is not None and last_seg.Value < small_thresh_ft and last_seg.IsTextPositionAdjustable():
            last_seg.TextPosition = last_seg.TextPosition + axis_dir * calc_shift(last_seg)

        # Với đoạn rất nhỏ ở giữa (< 1.0mm trên giấy, VD: 50mm) nằm sát đoạn hơi chật (< 5.0mm trên giấy như 400/450mm):
        # nhích nhẹ về phía đoạn lớn bên cạnh (>= 6.0mm trên giấy) để số không dính nhau
        tiny_ft = paper_mm_to_ft(1.0, view)
        tight_ft = paper_mm_to_ft(5.0, view)
        roomy_ft = paper_mm_to_ft(6.0, view)
        nudge_ft = paper_mm_to_ft(0.8, view)
        for i in range(1, len(segs) - 1):
            cur = segs[i]
            prev_s = segs[i - 1]
            next_s = segs[i + 1]
            if cur.Value is None or prev_s.Value is None or next_s.Value is None:
                continue
            if cur.Value < tiny_ft and cur.IsTextPositionAdjustable():
                if next_s.Value < tight_ft and prev_s.Value >= roomy_ft:
                    cur.TextPosition = cur.TextPosition - axis_dir * nudge_ft
                elif prev_s.Value < tight_ft and next_s.Value >= roomy_ft:
                    cur.TextPosition = cur.TextPosition + axis_dir * nudge_ft
    except Exception:
        pass


def create_dimension_safe(view, line, ref_arr, dim_type=None):
    if ref_arr is None or ref_arr.Size < 2:
        return None
    # Loại bỏ reference trùng lặp (nếu có) để tránh lỗi "dimension references are invalid"
    clean_arr = ReferenceArray()
    seen_stables = set()
    for r in ref_arr:
        if r is None:
            continue
        try:
            st = r.ConvertToStableRepresentation(doc)
        except Exception:
            st = None
        if st and st in seen_stables:
            continue
        if st:
            seen_stables.add(st)
        clean_arr.Append(r)
    if clean_arr.Size < 2:
        return None
    dim = None
    try:
        if dim_type is not None:
            dim = doc.Create.NewDimension(view, line, clean_arr, dim_type)
        else:
            dim = doc.Create.NewDimension(view, line, clean_arr)
    except Exception:
        try:
            dim = doc.Create.NewDimension(view, line, clean_arr)
        except Exception:
            dim = None
    if dim is not None:
        disable_dimension_leader(dim)
    return dim


def get_curtain_wall_host(opening):
    """Trả về Wall kiểu Curtain nếu cửa là panel nằm trong Curtain Wall."""
    try:
        host = opening.Host
        if isinstance(host, Wall):
            if host.CurtainGrid is not None:
                return host
            if host.WallType and host.WallType.Kind == WallKind.Curtain:
                return host
    except Exception:
        pass
    return None


# ==============================================================================
# LẤY CỬA MỤC TIÊU, THÔNG SỐ & PHÂN TÍCH HÌNH HỌC CỬA / CURTAIN WALL
# ==============================================================================
def get_target_opening(view):
    doors = FilteredElementCollector(doc, view.Id).OfCategory(BuiltInCategory.OST_Doors).WhereElementIsNotElementType().ToElements()
    windows = FilteredElementCollector(doc, view.Id).OfCategory(BuiltInCategory.OST_Windows).WhereElementIsNotElementType().ToElements()
    candidates = list(doors) + list(windows)
    if not candidates:
        return None

    right_dir = view.RightDirection.Normalize()
    origin = view.Origin

    ref_x = 0.0
    try:
        if view.CropBoxActive and view.CropBox:
            cb = view.CropBox
            mid_local = (cb.Min + cb.Max) * 0.5
            mid_world = cb.Transform.OfPoint(mid_local)
            ref_x = (mid_world - origin).DotProduct(right_dir)
    except Exception:
        ref_x = 0.0

    def score_opening(el):
        # Nếu là cửa trong Curtain Wall, dùng tâm của cả Curtain Wall để so khớp với view
        target_el = get_curtain_wall_host(el) or el
        bb = target_el.get_BoundingBox(view)
        if bb:
            tf = bb.Transform
            xs = []
            for cx in (bb.Min.X, bb.Max.X):
                for cy in (bb.Min.Y, bb.Max.Y):
                    for cz in (bb.Min.Z, bb.Max.Z):
                        pw = tf.OfPoint(XYZ(cx, cy, cz))
                        xs.append((pw - origin).DotProduct(right_dir))
            cx_val = 0.5 * (min(xs) + max(xs))
            return abs(cx_val - ref_x)
        loc = el.Location
        if isinstance(loc, LocationPoint):
            return abs((loc.Point - origin).DotProduct(right_dir) - ref_x)
        return 999999.0

    candidates.sort(key=score_opening)
    return candidates[0]


def get_type_width_and_height_ft(opening):
    sym = opening.Symbol

    width_ft = None
    if sym:
        for bip in [BuiltInParameter.DOOR_WIDTH, BuiltInParameter.WINDOW_WIDTH]:
            p = sym.get_Parameter(bip)
            if p and p.HasValue:
                width_ft = p.AsDouble()
                break
        if width_ft is None:
            for pname in ["Width", u"幅"]:
                val = get_param_double_ft(sym, pname)
                if val is not None:
                    width_ft = val
                    break
    if width_ft is None:
        for bip in [BuiltInParameter.DOOR_WIDTH, BuiltInParameter.WINDOW_WIDTH]:
            p = opening.get_Parameter(bip)
            if p and p.HasValue:
                width_ft = p.AsDouble()
                break
    if width_ft is None:
        width_ft = mm_to_ft(900)

    height_ft = None
    if sym:
        for bip in [BuiltInParameter.DOOR_HEIGHT, BuiltInParameter.WINDOW_HEIGHT]:
            p = sym.get_Parameter(bip)
            if p and p.HasValue:
                height_ft = p.AsDouble()
                break
        if height_ft is None:
            for pname in ["Height", u"高さ"]:
                val = get_param_double_ft(sym, pname)
                if val is not None:
                    height_ft = val
                    break
    if height_ft is None:
        for bip in [BuiltInParameter.DOOR_HEIGHT, BuiltInParameter.WINDOW_HEIGHT]:
            p = opening.get_Parameter(bip)
            if p and p.HasValue:
                height_ft = p.AsDouble()
                break
    if height_ft is None:
        height_ft = mm_to_ft(2100)

    return width_ft, height_ft


def get_solid_category_name(gobj):
    try:
        if gobj.GraphicsStyleId and eid_int(gobj.GraphicsStyleId) > 0:
            gs = doc.GetElement(gobj.GraphicsStyleId)
            if gs and gs.GraphicsStyleCategory:
                return get_element_name(gs.GraphicsStyleCategory)
    except Exception:
        pass
    try:
        for face in gobj.Faces:
            if face.GraphicsStyleId and eid_int(face.GraphicsStyleId) > 0:
                gs = doc.GetElement(face.GraphicsStyleId)
                if gs and gs.GraphicsStyleCategory:
                    return get_element_name(gs.GraphicsStyleCategory)
    except Exception:
        pass
    return u""


def classify_style_kind(style_name):
    st = style_name.lower()
    if ("glass" in st) or (u"ガラス" in st):
        return "glass"
    if ("frame" in st) or ("mullion" in st) or (u"枠" in st):
        return "frame"
    if ("panel" in st) or (u"扉" in st) or (u"パネル" in st):
        return "panel"
    return "other"


def get_opening_outer_contour(opening, view):
    right_dir = view.RightDirection.Normalize()
    origin = view.Origin

    def x_of(pt):
        return (pt - origin).DotProduct(right_dir)

    x_vals = []
    z_vals = []
    solids_info = []
    solid_points = []  # (x, z) lấy từ các Solid hiển thị để phát hiện biên dạng chữ T

    bb = opening.get_BoundingBox(view)
    if bb:
        tf_bb = bb.Transform
        for cx in (bb.Min.X, bb.Max.X):
            for cy in (bb.Min.Y, bb.Max.Y):
                for cz in (bb.Min.Z, bb.Max.Z):
                    pw = tf_bb.OfPoint(XYZ(cx, cy, cz))
                    x_vals.append(x_of(pw))
                    z_vals.append(pw.Z)

    opts = Options()
    opts.ComputeReferences = False
    opts.View = view
    opts.IncludeNonVisibleObjects = False
    geom = opening.get_Geometry(opts)

    def collect_geom(gobj, tf):
        if isinstance(gobj, GeometryInstance):
            inst_tf = tf.Multiply(gobj.Transform) if tf else gobj.Transform
            for sub in gobj.GetSymbolGeometry():
                collect_geom(sub, inst_tf)
        elif isinstance(gobj, Solid) and gobj.Volume > 1e-9:
            s_xs = []
            s_zs = []
            for face in gobj.Faces:
                fbb = face.GetBoundingBox()
                u_mid = 0.5 * (fbb.Min.U + fbb.Max.U)
                v_mid = 0.5 * (fbb.Min.V + fbb.Max.V)
                for uv in [
                    UV(fbb.Min.U, fbb.Min.V),
                    UV(fbb.Max.U, fbb.Min.V),
                    UV(fbb.Max.U, fbb.Max.V),
                    UV(fbb.Min.U, fbb.Max.V),
                    UV(u_mid, v_mid),
                ]:
                    p = face.Evaluate(uv)
                    wp = tf.OfPoint(p) if tf else p
                    xv = x_of(wp)
                    x_vals.append(xv)
                    z_vals.append(wp.Z)
                    s_xs.append(xv)
                    s_zs.append(wp.Z)
                    solid_points.append((xv, wp.Z))
            if s_xs and s_zs:
                solids_info.append({
                    "style": get_solid_category_name(gobj),
                    "x_min": min(s_xs),
                    "x_max": max(s_xs),
                    "z_min": min(s_zs),
                    "z_max": max(s_zs),
                })
        elif isinstance(gobj, Curve):
            for t_val in (0.0, 0.5, 1.0):
                p = gobj.Evaluate(t_val, True)
                wp = tf.OfPoint(p) if tf else p
                x_vals.append(x_of(wp))
                z_vals.append(wp.Z)

    if geom:
        for obj in geom:
            collect_geom(obj, Transform.Identity)

    level = None
    if opening.LevelId and eid_int(opening.LevelId) > 0:
        level = doc.GetElement(opening.LevelId)
    level_elev = level.Elevation if level else 0.0

    sill_p = opening.get_Parameter(BuiltInParameter.INSTANCE_SILL_HEIGHT_PARAM)
    sill_height = sill_p.AsDouble() if (sill_p and sill_p.HasValue) else 0.0

    width_ft, height_ft = get_type_width_and_height_ft(opening)

    x_loc = None
    if isinstance(opening.Location, LocationPoint):
        x_loc = x_of(opening.Location.Point)

    # Ưu tiên lấy biên dạng sát khung từ các khối Solid hiển thị (tránh BoundingBox/Curve ẩn rộng hơn khung cửa sổ)
    if solid_points:
        sx_vals = [p[0] for p in solid_points]
        sz_vals = [p[1] for p in solid_points]
        x_min = min(sx_vals)
        x_max = max(sx_vals)
        x_center = 0.5 * (x_min + x_max)
        bot_z = min(sz_vals)
        top_z = max(sz_vals)
    else:
        if x_vals:
            x_min = min(x_vals)
            x_max = max(x_vals)
            x_center = 0.5 * (x_min + x_max)
        else:
            x_center = x_loc if x_loc is not None else 0.0
            x_min = x_center - 0.5 * width_ft
            x_max = x_center + 0.5 * width_ft

        if z_vals:
            bot_z = min(z_vals)
            top_z = max(z_vals)
        else:
            bot_z = level_elev + sill_height
            top_z = bot_z + height_ft

    sym = opening.Symbol if hasattr(opening, "Symbol") else None
    fam_name = to_unicode(sym.FamilyName) if sym else u""
    typ_name = get_element_name(sym) if sym else get_element_name(opening)

    frame_w_ft = get_param_double_ft(opening, u"枠見付")
    if frame_w_ft is None and sym:
        frame_w_ft = get_param_double_ft(sym, u"枠見付")

    panel_w_ft = get_param_double_ft(opening, u"パネル幅")
    if panel_w_ft is None and sym:
        panel_w_ft = get_param_double_ft(sym, u"パネル幅")

    return {
        "x_min": x_min,
        "x_max": x_max,
        "x_center": x_center,
        "x_loc": x_loc,
        "bot_z": bot_z,
        "top_z": top_z,
        "width_ft": width_ft,
        "height_ft": height_ft,
        "level": level,
        "level_elev": level_elev,
        "sill_height": sill_height,
        "solids": solids_info,
        "solid_points": solid_points,
        "family_name": fam_name,
        "type_name": typ_name,
        "frame_w_ft": frame_w_ft,
        "panel_w_ft": panel_w_ft,
    }


def analyze_pocket_door(opening, info):
    """Phân tích cửa lùa âm tường (引込): xác định khung lùa ẩn trong tường và vùng mở lỗ Masking."""
    fam = info["family_name"]
    typ = info["type_name"]
    if (POCKET_KEYWORD not in fam) and (POCKET_KEYWORD not in typ):
        return None

    solids = info["solids"]
    if not solids:
        return None

    frame_solids = []
    panel_solids = []
    for s in solids:
        k = classify_style_kind(s["style"])
        if k == "frame":
            frame_solids.append(s)
        elif k == "panel":
            panel_solids.append(s)

    if not frame_solids:
        sorted_s = sorted(solids, key=lambda item: (item["x_max"] - item["x_min"]), reverse=True)
        frame_solids = [sorted_s[0]]
        if not panel_solids and len(sorted_s) > 1:
            panel_solids = [
                s for s in sorted_s[1:]
                if (s["x_max"] - s["x_min"]) > mm_to_ft(200.0) and (s["z_max"] - s["z_min"]) > mm_to_ft(500.0)
            ]

    if not panel_solids:
        return None

    f_xmin = min(s["x_min"] for s in frame_solids)
    f_xmax = max(s["x_max"] for s in frame_solids)
    f_zmin = min(s["z_min"] for s in frame_solids)
    f_zmax = max(s["z_max"] for s in frame_solids)

    p_xmin = min(s["x_min"] for s in panel_solids)
    p_xmax = max(s["x_max"] for s in panel_solids)
    p_zmax = max(s["z_max"] for s in panel_solids)

    frame_t = info["frame_w_ft"]
    if frame_t is None or frame_t <= 1e-6:
        dz_top = f_zmax - p_zmax
        if mm_to_ft(5.0) <= dz_top <= mm_to_ft(150.0):
            frame_t = dz_top
        else:
            frame_t = mm_to_ft(DEFAULT_FRAME_WIDTH_MM)

    pocket_min_gap = max(frame_t * 2.5, mm_to_ft(100.0))
    has_left_pocket = (p_xmin - f_xmin) > pocket_min_gap
    has_right_pocket = (f_xmax - p_xmax) > pocket_min_gap

    if not has_left_pocket and not has_right_pocket:
        return None

    z_top_in = p_zmax if (mm_to_ft(5.0) <= (f_zmax - p_zmax) <= mm_to_ft(150.0)) else (f_zmax - frame_t)

    mask_x_min = p_xmin if has_left_pocket else info["x_min"]
    mask_x_max = p_xmax if has_right_pocket else info["x_max"]

    pocket_segments = []
    if has_left_pocket:
        x_out = f_xmin
        x_in = f_xmin + frame_t
        x_cut = p_xmin
        pocket_segments.extend([
            ((x_in, z_top_in), (x_cut, z_top_in)),
            ((x_cut, z_top_in), (x_cut, f_zmax)),
            ((x_cut, f_zmax), (x_out, f_zmax)),
            ((x_out, f_zmax), (x_out, f_zmin)),
            ((x_out, f_zmin), (x_in, f_zmin)),
            ((x_in, f_zmin), (x_in, z_top_in)),
        ])

    if has_right_pocket:
        x_out = f_xmax
        x_in = f_xmax - frame_t
        x_cut = p_xmax
        pocket_segments.extend([
            ((x_cut, z_top_in), (x_in, z_top_in)),
            ((x_cut, z_top_in), (x_cut, f_zmax)),
            ((x_cut, f_zmax), (x_out, f_zmax)),
            ((x_out, f_zmax), (x_out, f_zmin)),
            ((x_out, f_zmin), (x_in, f_zmin)),
            ((x_in, f_zmin), (x_in, z_top_in)),
        ])

    open_l = (p_xmin + frame_t) if has_left_pocket else (f_xmin + frame_t)
    open_r = (p_xmax - frame_t) if has_right_pocket else (f_xmax - frame_t)

    return {
        "has_left_pocket": has_left_pocket,
        "has_right_pocket": has_right_pocket,
        "frame_t": frame_t,
        "mask_x_min": mask_x_min,
        "mask_x_max": mask_x_max,
        "open_l": open_l,
        "open_r": open_r,
        "z_bot": f_zmin,
        "z_top_in": z_top_in,
        "pocket_segments": pocket_segments,
    }


def build_inner_mask_polygon(info, pocket_info):
    """
    Trả về danh sách đỉnh [(x, z), ...] theo vòng khép kín cho lỗ khoét bên trong của Masking Region.
    Hỗ trợ:
      - Cửa lùa âm tường (引込): che phần túi lùa, chỉ khoét phần cửa nhìn thấy.
      - Cửa ray treo (ハンガー / 引分...): tự động khoét biên dạng chữ T (rộng ở hộp ray trên, ôm sát cánh cửa ở dưới).
      - Cửa tiêu chuẩn: hình chữ nhật 4 đỉnh.
    """
    bot_z = info["bot_z"]
    top_z = info["top_z"]

    if pocket_info is not None:
        lx = pocket_info["mask_x_min"]
        rx = pocket_info["mask_x_max"]
        return [(lx, bot_z), (lx, top_z), (rx, top_z), (rx, bot_z)]

    # Kiểm tra biên dạng chữ T (hộp ray treo phía trên rộng hơn thân cửa phía dưới)
    z_split = info["level_elev"] + info["sill_height"] + info["height_ft"]
    if (top_z - z_split) > mm_to_ft(80.0) and info["solid_points"]:
        body_pts = [pt for pt in info["solid_points"] if pt[1] < (z_split - mm_to_ft(30.0))]
        top_pts = [pt for pt in info["solid_points"] if pt[1] >= (z_split - mm_to_ft(30.0))]
        if body_pts and top_pts:
            b_xmin = min(p[0] for p in body_pts)
            b_xmax = max(p[0] for p in body_pts)
            t_xmin = min(p[0] for p in top_pts)
            t_xmax = max(p[0] for p in top_pts)

            # Tìm đáy thực của hộp ray phía trên
            rail_solids = [
                s for s in info["solids"]
                if s["z_max"] > (z_split + mm_to_ft(50.0)) and s["z_min"] >= (z_split - mm_to_ft(80.0))
            ]
            t_zmin = min(s["z_min"] for s in rail_solids) if rail_solids else z_split

            over_l = (b_xmin - t_xmin) > mm_to_ft(150.0)
            over_r = (t_xmax - b_xmax) > mm_to_ft(150.0)
            if (over_l or over_r) and (t_zmin > bot_z + mm_to_ft(100.0)) and (top_z > t_zmin + mm_to_ft(20.0)):
                pts = [(b_xmin, bot_z)]
                if over_l:
                    pts.append((b_xmin, t_zmin))
                    pts.append((t_xmin, t_zmin))
                    pts.append((t_xmin, top_z))
                else:
                    pts.append((b_xmin, top_z))
                if over_r:
                    pts.append((t_xmax, top_z))
                    pts.append((t_xmax, t_zmin))
                    pts.append((b_xmax, t_zmin))
                    pts.append((b_xmax, bot_z))
                else:
                    pts.append((b_xmax, top_z))
                    pts.append((b_xmax, bot_z))
                return pts

    lx = info["x_min"]
    rx = info["x_max"]
    return [(lx, bot_z), (lx, top_z), (rx, top_z), (rx, bot_z)]


def make_curveloop_from_pts(pts_xz, pt_on_view):
    loop = CurveLoop()
    n = len(pts_xz)
    for i in range(n):
        p0 = pt_on_view(pts_xz[i][0], pts_xz[i][1])
        p1 = pt_on_view(pts_xz[(i + 1) % n][0], pts_xz[(i + 1) % n][1])
        if p0.DistanceTo(p1) > 1e-5:
            loop.Append(Line.CreateBound(p0, p1))
    return loop


# ==============================================================================
# PHÂN TÍCH CURTAIN WALL (NHƯ 断面 09: MULLIONS + DOOR PANEL)
# ==============================================================================
def analyze_curtain_wall(cw_wall, opening, view):
    right_dir = view.RightDirection.Normalize()
    origin = view.Origin

    def x_of(pt):
        return (pt - origin).DotProduct(right_dir)

    cgrid = cw_wall.CurtainGrid
    if cgrid is None:
        return None

    mullion_ids = list(cgrid.GetMullionIds())
    panel_ids = list(cgrid.GetPanelIds())

    all_xs = []
    all_zs = []

    def add_bb_of(el):
        bb = el.get_BoundingBox(view)
        if not bb:
            return None
        tf = bb.Transform
        xs, zs = [], []
        for cx in (bb.Min.X, bb.Max.X):
            for cy in (bb.Min.Y, bb.Max.Y):
                for cz in (bb.Min.Z, bb.Max.Z):
                    pw = tf.OfPoint(XYZ(cx, cy, cz))
                    xv = x_of(pw)
                    xs.append(xv)
                    zs.append(pw.Z)
                    all_xs.append(xv)
                    all_zs.append(pw.Z)
        return min(xs), max(xs), min(zs), max(zs)

    vert_mullions_raw = []   # (x_min, x_max, ref_left, ref_right)
    horiz_mullions_raw = []  # (z_min, z_max, ref_bot, ref_top)

    opts = Options()
    opts.ComputeReferences = True
    opts.View = view
    opts.IncludeNonVisibleObjects = False

    for mid in mullion_ids:
        m = doc.GetElement(mid)
        if not m:
            continue
        mbb = add_bb_of(m)
        if not mbb:
            continue
        mx0, mx1, mz0, mz1 = mbb
        mw = mx1 - mx0
        mh = mz1 - mz0

        # Thu thập face references từ hình học của Mullion
        v_faces = []
        h_faces = []
        try:
            geom = m.get_Geometry(opts)

            def walk_m(gobj, tf):
                if isinstance(gobj, GeometryInstance):
                    sub_tf = tf.Multiply(gobj.Transform) if tf else gobj.Transform
                    for sub in gobj.GetSymbolGeometry():
                        walk_m(sub, sub_tf)
                elif isinstance(gobj, Solid) and gobj.Volume > 1e-9:
                    for face in gobj.Faces:
                        try:
                            fref = face.Reference
                            if not fref:
                                continue
                            fbb = face.GetBoundingBox()
                            uv = UV(0.5 * (fbb.Min.U + fbb.Max.U), 0.5 * (fbb.Min.V + fbb.Max.V))
                            wp = face.Evaluate(uv)
                            n = face.ComputeNormal(uv)
                            if tf:
                                wp = tf.OfPoint(wp)
                                n = tf.OfVector(n).Normalize()
                            if abs(n.DotProduct(right_dir)) > 0.85:
                                v_faces.append((x_of(wp), fref))
                            elif abs(n.Z) > 0.85:
                                h_faces.append((wp.Z, fref))
                        except Exception:
                            continue

            if geom:
                for obj in geom:
                    walk_m(obj, Transform.Identity)
        except Exception:
            pass

        if mh > mw * 1.5 and v_faces:
            v_faces.sort(key=lambda it: it[0])
            vert_mullions_raw.append((v_faces[0][0], v_faces[-1][0], v_faces[0][1], v_faces[-1][1]))
        elif mw > mh * 1.5 and h_faces:
            h_faces.sort(key=lambda it: it[0])
            horiz_mullions_raw.append((h_faces[0][0], h_faces[-1][0], h_faces[0][1], h_faces[-1][1]))

    for pid in panel_ids:
        pel = doc.GetElement(pid)
        if pel:
            add_bb_of(pel)

    if not all_xs or not all_zs:
        add_bb_of(cw_wall)
    if not all_xs or not all_zs:
        return None

    cw_xmin = min(all_xs)
    cw_xmax = max(all_xs)
    cw_zmin = min(all_zs)
    cw_zmax = max(all_zs)

    # Gộp các đoạn mullion đứng cùng cột (sai số 15mm)
    vert_mullions_raw.sort(key=lambda it: 0.5 * (it[0] + it[1]))
    vert_cols = []
    for item in vert_mullions_raw:
        mid_x = 0.5 * (item[0] + item[1])
        if vert_cols and abs(mid_x - vert_cols[-1]["mid"]) <= mm_to_ft(15.0):
            continue
        vert_cols.append({
            "mid": mid_x,
            "min": item[0],
            "max": item[1],
            "ref_min": item[2],
            "ref_max": item[3],
        })

    # Gộp các đoạn mullion ngang cùng hàng (sai số 15mm)
    horiz_mullions_raw.sort(key=lambda it: 0.5 * (it[0] + it[1]))
    horiz_rows = []
    for item in horiz_mullions_raw:
        mid_z = 0.5 * (item[0] + item[1])
        if horiz_rows and abs(mid_z - horiz_rows[-1]["mid"]) <= mm_to_ft(15.0):
            continue
        horiz_rows.append({
            "mid": mid_z,
            "min": item[0],
            "max": item[1],
            "ref_min": item[2],
            "ref_max": item[3],
        })

    level = None
    if cw_wall.LevelId and eid_int(cw_wall.LevelId) > 0:
        level = doc.GetElement(cw_wall.LevelId)
    elif opening.LevelId and eid_int(opening.LevelId) > 0:
        level = doc.GetElement(opening.LevelId)
    level_elev = level.Elevation if level else cw_zmin

    return {
        "x_min": cw_xmin,
        "x_max": cw_xmax,
        "x_center": 0.5 * (cw_xmin + cw_xmax),
        "bot_z": min(cw_zmin, level_elev),
        "top_z": cw_zmax,
        "level": level,
        "level_elev": level_elev,
        "vert_cols": vert_cols,
        "horiz_rows": horiz_rows,
    }


def _signed_dist_to_cut_plane(pt, view_origin, view_dir):
    return (pt - view_origin).DotProduct(view_dir)


def _extract_ceiling_cut_bottom_z(ceiling_el, target_doc, tf_world, view, min_z, x_min, x_max, x_center):
    right_dir = view.RightDirection.Normalize()
    view_dir = view.ViewDirection.Normalize()
    view_origin = view.Origin

    x_pad = mm_to_ft(250.0)
    x_lo = x_min - x_pad
    x_hi = x_max + x_pad

    cut_tol_strict = mm_to_ft(50.0)
    cut_tol_loose = mm_to_ft(300.0)

    opts = Options()
    opts.ComputeReferences = False
    opts.View = view
    opts.IncludeNonVisibleObjects = False

    geom = None
    try:
        geom = ceiling_el.get_Geometry(opts)
    except Exception:
        pass

    if not geom:
        opts_no_view = Options()
        opts_no_view.ComputeReferences = False
        opts_no_view.IncludeNonVisibleObjects = False
        try:
            geom = ceiling_el.get_Geometry(opts_no_view)
        except Exception:
            return None

    candidates = []

    def eval_point(w_pt, is_bottom_face=False):
        if w_pt.Z <= min_z + 1e-5:
            return
        d_cut = abs(_signed_dist_to_cut_plane(w_pt, view_origin, view_dir))
        x_val = (w_pt - view_origin).DotProduct(right_dir)
        in_x_span = (x_lo <= x_val <= x_hi)
        dist_x = abs(x_val - x_center)

        if d_cut <= cut_tol_strict and in_x_span:
            tier = 0 if is_bottom_face else 1
        elif d_cut <= cut_tol_loose and in_x_span:
            tier = 2 if is_bottom_face else 3
        elif d_cut <= cut_tol_strict:
            tier = 4 if is_bottom_face else 5
        elif d_cut <= cut_tol_loose:
            tier = 6 if is_bottom_face else 7
        else:
            return

        candidates.append((tier, d_cut, dist_x, w_pt.Z))

    def walk_geom(gobj, cur_tf):
        if isinstance(gobj, GeometryInstance):
            sub_tf = cur_tf.Multiply(gobj.Transform) if cur_tf else gobj.Transform
            for sub in gobj.GetSymbolGeometry():
                walk_geom(sub, sub_tf)
        elif isinstance(gobj, Solid) and gobj.Volume > 1e-9:
            for face in gobj.Faces:
                fbb = face.GetBoundingBox()
                u_vals = [fbb.Min.U, 0.5 * (fbb.Min.U + fbb.Max.U), fbb.Max.U]
                v_vals = [fbb.Min.V, 0.5 * (fbb.Min.V + fbb.Max.V), fbb.Max.V]
                for u in u_vals:
                    for v in v_vals:
                        try:
                            uv = UV(u, v)
                            p = face.Evaluate(uv)
                            w_pt = cur_tf.OfPoint(p) if cur_tf else p
                            n = face.ComputeNormal(uv)
                            if cur_tf:
                                n = cur_tf.OfVector(n).Normalize()
                            is_bot = (n.Z < -0.7)
                            eval_point(w_pt, is_bot)
                        except Exception:
                            continue

    if geom:
        for obj in geom:
            walk_geom(obj, tf_world if tf_world else Transform.Identity)

    if not candidates:
        return None

    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    best = candidates[0]
    return best[3], (best[0], best[1], best[2])


def get_ceiling_cut_bottom_z(view, min_z, x_min, x_max, x_center):
    all_hits = []

    ceilings = (
        FilteredElementCollector(doc, view.Id)
        .OfCategory(BuiltInCategory.OST_Ceilings)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    for c in ceilings:
        res = _extract_ceiling_cut_bottom_z(c, doc, Transform.Identity, view, min_z, x_min, x_max, x_center)
        if res is not None:
            z_val, score = res
            all_hits.append((score, z_val))

    links = FilteredElementCollector(doc).OfClass(RevitLinkInstance).ToElements()
    for link in links:
        link_doc = link.GetLinkDocument()
        if not link_doc:
            continue
        tf = link.GetTotalTransform()
        link_ceilings = (
            FilteredElementCollector(link_doc)
            .OfCategory(BuiltInCategory.OST_Ceilings)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        for lc in link_ceilings:
            res = _extract_ceiling_cut_bottom_z(lc, link_doc, tf, view, min_z, x_min, x_max, x_center)
            if res is not None:
                z_val, score = res
                adj_score = (score[0], score[1] + 1e-6, score[2])
                all_hits.append((adj_score, z_val))

    if all_hits:
        all_hits.sort(key=lambda item: item[0])
        return all_hits[0][1]

    fallback_z = []
    for c in ceilings:
        bb = c.get_BoundingBox(view)
        if bb and bb.Min.Z > min_z:
            fallback_z.append(bb.Min.Z)
    if not fallback_z:
        for link in links:
            link_doc = link.GetLinkDocument()
            if not link_doc:
                continue
            tf = link.GetTotalTransform()
            for lc in FilteredElementCollector(link_doc).OfCategory(BuiltInCategory.OST_Ceilings).WhereElementIsNotElementType().ToElements():
                bb = lc.get_BoundingBox(None)
                if bb:
                    z_b = tf.OfPoint(bb.Min).Z
                    if z_b > min_z:
                        fallback_z.append(z_b)

    return min(fallback_z) if fallback_z else None


def get_level_reference_in_view(view, level):
    if not level:
        return None
    try:
        opts = Options()
        opts.ComputeReferences = True
        opts.View = view
        geom = level.get_Geometry(opts)
        if geom:
            for obj in geom:
                if isinstance(obj, Line) and obj.Reference:
                    return obj.Reference
    except Exception:
        pass
    try:
        return Reference(level)
    except Exception:
        return None


def adjust_level_ends_in_view(view, level, x_left_target, x_ceil_right, pt_on_view):
    if not level:
        return
    try:
        datum_ext = level.GetCurvesInView(DatumExtentType.ViewSpecific, view)
        if not datum_ext:
            datum_ext = level.GetCurvesInView(DatumExtentType.Model, view)
        if datum_ext:
            p_left = pt_on_view(x_left_target, level.Elevation)
            p_right = pt_on_view(x_ceil_right, level.Elevation)
            new_line = Line.CreateBound(p_left, p_right)
            level.SetCurveInView(DatumExtentType.ViewSpecific, view, new_line)
    except Exception:
        pass


# ==============================================================================
# THU THẬP FACE & REFERENCE PLANE REFERENCES PHỤC VỤ DIMENSION CHÍNH XÁC
# ==============================================================================
def collect_opening_refs(opening, view):
    """
    Thu thập toàn bộ tham chiếu đứng (X) và ngang (Z) của cửa:
      - Solid Faces (phân loại frame / panel / glass / other)
      - Reference Plane Lines khi IncludeNonVisibleObjects = True (rất quan trọng cho cửa 引込 / 引分)
    Trả về list các tuple: (coord_ft, priority, kind, ref)
    """
    r_dir = view.RightDirection.Normalize()
    u_dir = view.UpDirection.Normalize()
    orig = view.Origin

    def x_local(pt):
        return (pt - orig).DotProduct(r_dir)

    vert_refs = []
    horiz_refs = []

    for pass_prio, inc_non_vis in ((0, False), (1, True)):
        try:
            opts = Options()
            opts.ComputeReferences = True
            opts.View = view
            opts.IncludeNonVisibleObjects = inc_non_vis
            g_elem = opening.get_Geometry(opts)
        except Exception:
            g_elem = None
        if not g_elem:
            continue

        def walk_refs(gobj, tf):
            if isinstance(gobj, GeometryInstance):
                sub_tf = tf.Multiply(gobj.Transform) if tf else gobj.Transform
                for sub in gobj.GetSymbolGeometry():
                    walk_refs(sub, sub_tf)
            elif isinstance(gobj, Solid) and gobj.Volume > 1e-9:
                kind = classify_style_kind(get_solid_category_name(gobj))
                for face in gobj.Faces:
                    try:
                        fref = face.Reference
                        if not fref:
                            continue
                        if fref.ElementReferenceType != ElementReferenceType.REFERENCE_TYPE_SURFACE:
                            continue
                        fbb = face.GetBoundingBox()
                        u_m = 0.5 * (fbb.Min.U + fbb.Max.U)
                        v_m = 0.5 * (fbb.Min.V + fbb.Max.V)
                        w_pt = face.Evaluate(UV(u_m, v_m))
                        n = face.ComputeNormal(UV(u_m, v_m))
                        if tf:
                            w_pt = tf.OfPoint(w_pt)
                            n = tf.OfVector(n).Normalize()

                        if abs(n.DotProduct(r_dir)) > 0.85:
                            vert_refs.append((x_local(w_pt), pass_prio, kind, fref))
                        elif abs(n.Z) > 0.85:
                            horiz_refs.append((w_pt.Z, pass_prio, kind, fref))
                    except Exception:
                        continue
            elif inc_non_vis and isinstance(gobj, Line):
                # Lấy các Reference Plane đứng/ngang toàn chiều cao (>= 500mm) trong Family (phục vụ dim 有効 cửa 引込 / 引分)
                try:
                    lref = gobj.Reference
                    if not lref:
                        return
                    p0 = tf.OfPoint(gobj.GetEndPoint(0)) if tf else gobj.GetEndPoint(0)
                    p1 = tf.OfPoint(gobj.GetEndPoint(1)) if tf else gobj.GetEndPoint(1)
                    vec = p1 - p0
                    if vec.GetLength() < mm_to_ft(500.0):
                        return
                    dn = vec.Normalize()
                    if abs(dn.DotProduct(u_dir)) > 0.9:
                        xv = x_local((p0 + p1) * 0.5)
                        vert_refs.append((xv, 1, "refplane", lref))
                    elif abs(dn.DotProduct(r_dir)) > 0.9:
                        zv = 0.5 * (p0.Z + p1.Z)
                        horiz_refs.append((zv, 1, "refplane", lref))
                except Exception:
                    pass

        for obj in g_elem:
            walk_refs(obj, Transform.Identity)

    return vert_refs, horiz_refs


def find_nearest_ref(ref_list, target_coord, tol_ft, prefer_kinds=None, exclude_kinds=None):
    best = None
    for coord, prio, kind, fref in ref_list:
        if exclude_kinds and (kind in exclude_kinds):
            continue
        dist = abs(coord - target_coord)
        if dist <= tol_ft:
            kind_rank = 0 if (prefer_kinds is None or kind in prefer_kinds) else 1
            score = (round(dist, 4), kind_rank, prio)
            if best is None or score < best[0]:
                best = (score, fref, coord)
    return best[1] if best is not None else None


def find_nearest_ref_with_coord(ref_list, target_coord, tol_ft, prefer_kinds=None, exclude_kinds=None):
    best = None
    for coord, prio, kind, fref in ref_list:
        if exclude_kinds and (kind in exclude_kinds):
            continue
        dist = abs(coord - target_coord)
        if dist <= tol_ft:
            kind_rank = 0 if (prefer_kinds is None or kind in prefer_kinds) else 1
            score = (round(dist, 4), kind_rank, prio)
            if best is None or score < best[0]:
                best = (score, fref, coord)
    if best is None:
        return None, None
    return best[1], best[2]


def find_multipane_window_refs(info, vert_refs):
    """
    Phát hiện cửa sổ nhiều ô có đố đứng (như d窓_面一枠_1x4):
    Tìm các khoảng kính tách biệt, sau đó bám vào mặt Frame/Mullion & Reference Plane (KHÔNG bám mặt kính)
    để cho đúng kích thước đố 70mm & ô 800mm (tổng 3,410mm).
    """
    if u"引違" in info["family_name"] or u"引違" in info["type_name"]:
        return None

    glass_spans = []
    for s in info["solids"]:
        if classify_style_kind(s["style"]) == "glass":
            if (s["x_max"] - s["x_min"]) > mm_to_ft(80.0):
                glass_spans.append((s["x_min"], s["x_max"]))

    if len(glass_spans) < 2:
        return None

    glass_spans.sort(key=lambda item: item[0])
    merged = [list(glass_spans[0])]
    for x0, x1 in glass_spans[1:]:
        if x0 <= merged[-1][1] + mm_to_ft(15.0):
            if x1 > merged[-1][1]:
                merged[-1][1] = x1
        else:
            merged.append([x0, x1])

    if len(merged) < 2:
        return None

    for idx in range(len(merged) - 1):
        if (merged[idx + 1][0] - merged[idx][1]) < mm_to_ft(30.0):
            return None

    # Chỉ dùng mặt Solid hiển thị (pass_prio == 0) không phải kính để khớp chính xác 800|70 và tránh ref ẩn
    non_glass_refs = [r for r in vert_refs if r[1] == 0 and r[2] != "glass"]
    if not non_glass_refs:
        non_glass_refs = [r for r in vert_refs if r[1] == 0]
    if not non_glass_refs:
        non_glass_refs = vert_refs

    pane_refs = []

    # 1. Cạnh trong khung trái (nằm ngay ngoài hoặc sát cạnh trái ô kính đầu tiên trong vòng 15mm)
    gx_first = merged[0][0]
    left_cands = [
        r for r in non_glass_refs
        if (gx_first - mm_to_ft(18.0)) <= r[0] <= (gx_first + mm_to_ft(3.0))
    ]
    if left_cands:
        # Ưu tiên mặt refplane/frame nằm sát bên trái kính (chính là mép trong khung, lệch ~5mm)
        left_cands.sort(key=lambda r: (0 if r[2] == "refplane" else 1, abs(r[0] - (gx_first - mm_to_ft(5.0))), r[1]))
        pane_refs.append(left_cands[0][3])
    else:
        r0 = find_nearest_ref(vert_refs, gx_first, mm_to_ft(20.0))
        if not r0:
            return None
        pane_refs.append(r0)

    # 2. Hai mặt của từng đố đứng nằm giữa 2 ô kính liên tiếp
    for idx in range(len(merged) - 1):
        g_left_edge = merged[idx][1]
        g_right_edge = merged[idx + 1][0]
        gap_mid = 0.5 * (g_left_edge + g_right_edge)

        # Mặt trái của đố đứng: nằm sát cạnh phải ô kính trước (lùi vào ~5mm, trong [g_left_edge, g_left_edge + 18mm])
        m_left_cands = [
            r for r in non_glass_refs
            if (g_left_edge - mm_to_ft(1.0)) <= r[0] <= min(gap_mid - mm_to_ft(5.0), g_left_edge + mm_to_ft(18.0))
        ]
        # Mặt phải của đố đứng: nằm sát cạnh trái ô kính sau (lùi vào ~5mm, trong [g_right_edge - 18mm, g_right_edge])
        m_right_cands = [
            r for r in non_glass_refs
            if max(gap_mid + mm_to_ft(5.0), g_right_edge - mm_to_ft(18.0)) <= r[0] <= (g_right_edge + mm_to_ft(1.0))
        ]

        if m_left_cands and m_right_cands:
            m_left_cands.sort(key=lambda r: (0 if r[2] == "frame" else 1, abs(r[0] - (g_left_edge + mm_to_ft(5.0))), r[1]))
            m_right_cands.sort(key=lambda r: (0 if r[2] == "frame" else 1, abs(r[0] - (g_right_edge - mm_to_ft(5.0))), r[1]))
            pane_refs.append(m_left_cands[0][3])
            pane_refs.append(m_right_cands[0][3])
        else:
            rl = find_nearest_ref(vert_refs, g_left_edge, mm_to_ft(20.0))
            rr = find_nearest_ref(vert_refs, g_right_edge, mm_to_ft(20.0))
            if not rl or not rr:
                return None
            pane_refs.append(rl)
            pane_refs.append(rr)

    # 3. Cạnh trong khung phải (nằm ngay ngoài hoặc sát cạnh phải ô kính cuối cùng trong vòng 15mm)
    gx_last = merged[-1][1]
    right_cands = [
        r for r in non_glass_refs
        if (gx_last - mm_to_ft(3.0)) <= r[0] <= (gx_last + mm_to_ft(18.0))
    ]
    if right_cands:
        right_cands.sort(key=lambda r: (0 if r[2] == "refplane" else 1, abs(r[0] - (gx_last + mm_to_ft(5.0))), r[1]))
        pane_refs.append(right_cands[0][3])
    else:
        rn = find_nearest_ref(vert_refs, gx_last, mm_to_ft(20.0))
        if not rn:
            return None
        pane_refs.append(rn)

    return pane_refs if len(pane_refs) >= 4 else None


def find_sliding_door_dim_plan(info, vert_refs):
    """
    Tìm kế hoạch 2 lớp dim ngang cho cửa đi lùa (引分 / ハンガー / 片引...):
      - Lớp trong: [phần lẹm trái | 有効 Width | phần lẹm phải] (VD: 130 | 有効1,500 | 130)
      - Lớp ngoài: [tổng lỗ mở] (VD: 1,760)
    Tìm cặp ref cách nhau đúng Width (sai số 2mm) rồi tìm cặp mép lỗ mở đối xứng bên ngoài.
    """
    width_ft = info["width_ft"]
    frame_t = info["frame_w_ft"] if (info["frame_w_ft"] is not None) else mm_to_ft(DEFAULT_FRAME_WIDTH_MM)

    # Tâm ưu tiên: điểm Location của cửa -> tâm phần thân cửa -> tâm tổng
    center_ref = info["x_loc"] if (info["x_loc"] is not None) else info["x_center"]
    z_split = info["level_elev"] + info["sill_height"] + info["height_ft"]
    body_pts = [pt for pt in info["solid_points"] if pt[1] < (z_split - mm_to_ft(30.0))]
    if body_pts:
        b_xmin = min(p[0] for p in body_pts)
        b_xmax = max(p[0] for p in body_pts)
        body_center = 0.5 * (b_xmin + b_xmax)
    else:
        b_xmin = info["x_min"]
        b_xmax = info["x_max"]
        body_center = center_ref

    # Gom các vị trí X duy nhất từ vert_refs (ưu tiên refplane / frame)
    sorted_v = sorted(vert_refs, key=lambda r: (r[0], 0 if r[2] in ("refplane", "frame") else 1, r[1]))
    unique_v = []
    for r in sorted_v:
        if not unique_v or abs(r[0] - unique_v[-1][0]) > mm_to_ft(1.5):
            unique_v.append(r)

    # 1. Tìm cặp (eff_l, eff_r) có khoảng cách đúng bằng Width (sai số <= 3mm) và đối xứng quanh tâm thân cửa (lệch <= 150mm)
    best_eff = None
    for i in range(len(unique_v)):
        xl = unique_v[i][0]
        for j in range(i + 1, len(unique_v)):
            xr = unique_v[j][0]
            diff = abs((xr - xl) - width_ft)
            if diff <= mm_to_ft(3.0):
                mid = 0.5 * (xl + xr)
                off_c = abs(mid - body_center)
                if off_c <= mm_to_ft(150.0):
                    score = (off_c, diff)
                    if best_eff is None or score < best_eff[0]:
                        best_eff = (score, unique_v[i], unique_v[j])

    if best_eff is None:
        return None, None, False

    ref_el_item = best_eff[1]
    ref_er_item = best_eff[2]
    eff_l = ref_el_item[0]
    eff_r = ref_er_item[0]
    mid_eff = 0.5 * (eff_l + eff_r)

    # 2. Tìm mép lỗ mở bên ngoài eff_l và eff_r
    # Ước lượng độ rộng tổng lỗ mở: từ 2 * パネル幅 - 2 * 枠見付 (nếu là 引分) hoặc body span - 2 * frame_t
    target_overlaps = []
    if (u"引分" in info["family_name"] or u"引分" in info["type_name"]) and info["panel_w_ft"]:
        est_open = 2.0 * info["panel_w_ft"] - 2.0 * frame_t
        if est_open > width_ft + mm_to_ft(20.0):
            target_overlaps.append(0.5 * (est_open - width_ft))
    est_body_open = (b_xmax - b_xmin) - 2.0 * frame_t
    if est_body_open > width_ft + mm_to_ft(20.0):
        target_overlaps.append(0.5 * (est_body_open - width_ft))

    tol = mm_to_ft(15.0)
    for ov in target_overlaps:
        r_ol = find_nearest_ref(vert_refs, eff_l - ov, tol, prefer_kinds=("refplane", "frame"))
        r_or = find_nearest_ref(vert_refs, eff_r + ov, tol, prefer_kinds=("refplane", "frame"))
        if r_ol and r_or:
            return [r_ol, ref_el_item[3], ref_er_item[3], r_or], (r_ol, r_or), True

    # Fallback: quét cặp đối xứng bất kỳ nằm ngoài eff_l/eff_r từ 40mm đến 300mm
    for item_l in unique_v:
        ov_l = eff_l - item_l[0]
        if mm_to_ft(40.0) <= ov_l <= mm_to_ft(300.0):
            r_or = find_nearest_ref(vert_refs, eff_r + ov_l, mm_to_ft(5.0), prefer_kinds=("refplane", "frame"))
            if r_or:
                return [item_l[3], ref_el_item[3], ref_er_item[3], r_or], (item_l[3], r_or), True

    # Nếu không tìm thấy phần lẹm ngoài -> trả về 1 lớp dim Width sạch sẽ
    return [ref_el_item[3], ref_er_item[3]], None, False


def build_horizontal_dim_plan(opening, info, pocket_info, vert_refs, is_door):
    """
    Trả về kế hoạch dim ngang theo chuẩn sheet A18-3:
      - inner_refs: list các Reference cho lớp dim ngang bên trong (hoặc lớp duy nhất)
      - outer_refs: (ref_start, ref_end) cho lớp dim ngang tổng bên ngoài (None nếu chỉ có 1 lớp)
      - mark_yuko: True nếu cần gắn prefix '有効' vào đoạn bằng Width
    """
    tol = mm_to_ft(20.0)
    width_ft = info["width_ft"]

    # Trường hợp 1: Cửa lùa âm tường (引込) -> 2 lớp dim: [100 | 有効900] + [1,000]
    if pocket_info is not None:
        open_l = pocket_info["open_l"]
        open_r = pocket_info["open_r"]
        span = open_r - open_l

        ref_l = find_nearest_ref(vert_refs, open_l, tol, prefer_kinds=("refplane", "frame"))
        ref_r = find_nearest_ref(vert_refs, open_r, tol, prefer_kinds=("refplane", "frame"))

        if ref_l and ref_r and span > width_ft + mm_to_ft(10.0):
            inner_coords = [open_l]
            if pocket_info["has_left_pocket"] and not pocket_info["has_right_pocket"]:
                inner_coords.append(open_r - width_ft)
            elif pocket_info["has_right_pocket"] and not pocket_info["has_left_pocket"]:
                inner_coords.append(open_l + width_ft)
            else:
                mid = 0.5 * (open_l + open_r)
                inner_coords.extend([mid - 0.5 * width_ft, mid + 0.5 * width_ft])
            inner_coords.append(open_r)

            inner_refs = [
                find_nearest_ref(vert_refs, cx, tol, prefer_kinds=("refplane", "frame"))
                for cx in inner_coords
            ]
            if all(r is not None for r in inner_refs) and len(inner_refs) >= 3:
                return inner_refs, (ref_l, ref_r), True

        if ref_l and ref_r:
            return [ref_l, ref_r], None, False

    # Trường hợp 2: Cửa đi lùa (引分 / ハンガー / 片引...) -> [130 | 有効1,500 | 130] + [1,760]
    fam_typ = info["family_name"] + u" " + info["type_name"]
    if is_door and any(kw in fam_typ for kw in SLIDING_KEYWORDS):
        in_r, out_r, yuko = find_sliding_door_dim_plan(info, vert_refs)
        if in_r and len(in_r) >= 2:
            return in_r, out_r, yuko

    # Trường hợp 3: Cửa sổ nhiều ô có đố đứng (như 1x4 -> 800|70|800... + 3,410)
    if not is_door:
        pane_refs = find_multipane_window_refs(info, vert_refs)
        if pane_refs and len(pane_refs) >= 4:
            return pane_refs, (pane_refs[0], pane_refs[-1]), False

    # Trường hợp 4: Cửa đi / cửa sổ tiêu chuẩn -> 1 lớp dim ngang Width
    center_x = info["x_loc"] if (info["x_loc"] is not None) else info["x_center"]
    w_left_x = center_x - 0.5 * width_ft
    w_right_x = center_x + 0.5 * width_ft
    ref_l = find_nearest_ref(vert_refs, w_left_x, mm_to_ft(35.0), prefer_kinds=("refplane", "frame"))
    ref_r = find_nearest_ref(vert_refs, w_right_x, mm_to_ft(35.0), prefer_kinds=("refplane", "frame"))

    if (ref_l is None) or (ref_r is None):
        try:
            l_refs = opening.GetReferences(FamilyInstanceReferenceType.Left)
            r_refs = opening.GetReferences(FamilyInstanceReferenceType.Right)
            if ref_l is None and l_refs and l_refs.Count > 0:
                ref_l = l_refs[0]
            if ref_r is None and r_refs and r_refs.Count > 0:
                ref_r = r_refs[0]
        except Exception:
            pass

    if ref_l and ref_r:
        return [ref_l, ref_r], None, False

    return None, None, False


def get_vertical_opening_refs(opening, horiz_refs, h_bot_z, h_top_z):
    """
    Lấy Reference đáy (Sill) và đỉnh (Head) chính xác 0.0mm:
    Ưu tiên FamilyInstanceReferenceType.Bottom/Top -> RefPlane/Face khớp <= 2mm -> fallback 30mm.
    """
    ref_bot = None
    ref_top = None

    try:
        b_refs = opening.GetReferences(FamilyInstanceReferenceType.Bottom)
        if b_refs and b_refs.Count > 0:
            ref_bot = b_refs[0]
    except Exception:
        pass
    try:
        t_refs = opening.GetReferences(FamilyInstanceReferenceType.Top)
        if t_refs and t_refs.Count > 0:
            ref_top = t_refs[0]
    except Exception:
        pass

    if ref_bot is None:
        ref_bot = find_nearest_ref(horiz_refs, h_bot_z, mm_to_ft(3.0), prefer_kinds=("refplane", "frame"))
    if ref_bot is None:
        ref_bot = find_nearest_ref(horiz_refs, h_bot_z, mm_to_ft(30.0), prefer_kinds=("refplane", "frame"))

    if ref_top is None:
        ref_top = find_nearest_ref(horiz_refs, h_top_z, mm_to_ft(3.0), prefer_kinds=("refplane", "frame"))
    if ref_top is None:
        ref_top = find_nearest_ref(horiz_refs, h_top_z, mm_to_ft(30.0), prefer_kinds=("refplane", "frame"))

    return ref_bot, ref_top


def _collect_lock_candidates(vert_refs, target_x, tol_ft):
    """Thu thập danh sách Reference đứng gần target_x để align/lock (ưu tiên refplane trước panel/frame)."""
    kind_order = {"refplane": 0, "panel": 1, "frame": 2, "other": 3, "glass": 4}
    raw = []
    seen_stables = set()
    for coord, prio, kind, fref in vert_refs:
        if fref is None:
            continue
        dist = abs(coord - target_x)
        if dist > tol_ft:
            continue
        try:
            st = fref.ConvertToStableRepresentation(doc)
        except Exception:
            st = None
        if st and st in seen_stables:
            continue
        if st:
            seen_stables.add(st)
        # Nhóm theo sai số 0.5mm để cùng vị trí sẽ ưu tiên tuyệt đối refplane
        dist_bucket = round(dist / mm_to_ft(0.5))
        raw.append(((dist_bucket, kind_order.get(kind, 5), prio, dist), coord, prio, kind, fref))
    raw.sort(key=lambda item: item[0])
    return [(it[1], it[2], it[3], it[4]) for it in raw]


def _find_hikinokoshi_line_plan(opening, info, pocket_info, vert_refs, h_top_z):
    """
    Nếu cửa lùa có parameter chứa '引残し' (> 1mm), trả về (z_bot, z_top, target_xs)
    để vẽ Detail Line 3HA01-1 và lock vào Reference Plane tương ứng.
    """
    hiki_ft = get_hikinokoshi_ft(opening)
    if hiki_ft is None:
        return None

    # Xác định chiều cao đường nét đứt (từ đáy cửa tới mép dưới thanh khung trên / đỉnh cánh)
    if pocket_info is not None:
        z_bot = pocket_info["z_bot"]
        z_top = pocket_info["z_top_in"]
        open_l = pocket_info["open_l"]
        open_r = pocket_info["open_r"]
        target_xs = []
        if pocket_info["has_left_pocket"]:
            target_xs.append(open_l + hiki_ft)
        if pocket_info["has_right_pocket"]:
            target_xs.append(open_r - hiki_ft)
        return (z_bot, z_top, target_xs) if target_xs else None

    # Trường hợp cửa lùa không âm tường (引分 / 片引 / ハンガー / 引戸...) có parameter chứa 引残し
    z_bot = info["bot_z"]
    panel_solids = [s for s in info["solids"] if classify_style_kind(s["style"]) == "panel"]
    if panel_solids:
        p_zmax = max(s["z_max"] for s in panel_solids)
        z_top = p_zmax if (z_bot + mm_to_ft(100.0) < p_zmax <= h_top_z + mm_to_ft(20.0)) else h_top_z
    else:
        z_top = h_top_z

    width_ft = info["width_ft"]
    frame_t = info["frame_w_ft"] if (info["frame_w_ft"] is not None) else mm_to_ft(DEFAULT_FRAME_WIDTH_MM)
    center_ref = info["x_loc"] if (info["x_loc"] is not None) else info["x_center"]

    z_split = info["level_elev"] + info["sill_height"] + info["height_ft"]
    body_pts = [pt for pt in info["solid_points"] if pt[1] < (z_split - mm_to_ft(30.0))]
    if body_pts:
        b_xmin = min(p[0] for p in body_pts)
        b_xmax = max(p[0] for p in body_pts)
        body_center = 0.5 * (b_xmin + b_xmax)
    else:
        b_xmin = info["x_min"]
        b_xmax = info["x_max"]
        body_center = center_ref

    sorted_v = sorted(vert_refs, key=lambda r: (r[0], 0 if r[2] in ("refplane", "frame") else 1, r[1]))
    unique_v = []
    for r in sorted_v:
        if not unique_v or abs(r[0] - unique_v[-1][0]) > mm_to_ft(1.5):
            unique_v.append(r)

    best_eff = None
    for i in range(len(unique_v)):
        xl = unique_v[i][0]
        for j in range(i + 1, len(unique_v)):
            xr = unique_v[j][0]
            diff = abs((xr - xl) - width_ft)
            if diff <= mm_to_ft(3.0):
                mid = 0.5 * (xl + xr)
                off_c = abs(mid - body_center)
                if off_c <= mm_to_ft(150.0):
                    score = (off_c, diff)
                    if best_eff is None or score < best_eff[0]:
                        best_eff = (score, xl, xr)

    target_xs = []
    tol_check = mm_to_ft(15.0)
    if best_eff is not None:
        eff_l = best_eff[1]
        eff_r = best_eff[2]
        if find_nearest_ref(vert_refs, eff_l - hiki_ft, tol_check, prefer_kinds=("refplane", "frame")) is not None:
            target_xs.append(eff_l)
        if find_nearest_ref(vert_refs, eff_r + hiki_ft, tol_check, prefer_kinds=("refplane", "frame")) is not None:
            target_xs.append(eff_r)

    if not target_xs:
        open_l_est = b_xmin + frame_t
        open_r_est = b_xmax - frame_t
        if find_nearest_ref(vert_refs, open_l_est + hiki_ft, tol_check, prefer_kinds=("refplane",)) is not None:
            target_xs.append(open_l_est + hiki_ft)
        if find_nearest_ref(vert_refs, open_r_est - hiki_ft, tol_check, prefer_kinds=("refplane",)) is not None:
            target_xs.append(open_r_est - hiki_ft)

    # Khử trùng tọa độ X gần nhau (< 5mm)
    dedup_xs = []
    for tx in target_xs:
        if all(abs(tx - ux) > mm_to_ft(5.0) for ux in dedup_xs):
            dedup_xs.append(tx)

    return (z_bot, z_top, dedup_xs) if dedup_xs else None


def draw_and_lock_hikinokoshi_lines(view, opening, info, pocket_info, vert_refs, h_top_z, pocket_gs, pt_on_view, front_detail_ids):
    """Vẽ Detail Line 3HA01-1 tại vị trí 引残し và lock (NewAlignment) vào Reference Plane của parameter đó."""
    plan = _find_hikinokoshi_line_plan(opening, info, pocket_info, vert_refs, h_top_z)
    if plan is None:
        return
    z_bot, z_top, target_xs = plan
    if (z_top - z_bot) <= mm_to_ft(10.0):
        return

    pending_locks = []
    for tx in target_xs:
        cands = _collect_lock_candidates(vert_refs, tx, mm_to_ft(20.0))
        draw_x = cands[0][0] if cands else tx
        try:
            p0 = pt_on_view(draw_x, z_bot)
            p1 = pt_on_view(draw_x, z_top)
            if p0.DistanceTo(p1) <= mm_to_ft(1.0):
                continue
            dline = doc.Create.NewDetailCurve(view, Line.CreateBound(p0, p1))
            if dline is not None:
                if pocket_gs is not None:
                    dline.LineStyle = pocket_gs
                front_detail_ids.Add(dline.Id)
                if cands:
                    pending_locks.append((dline, draw_x, cands))
        except Exception:
            continue

    if pending_locks:
        try:
            doc.Regenerate()
        except Exception:
            pass
        for dline, draw_x, cands in pending_locks:
            try:
                line_ref = dline.GeometryCurve.Reference
            except Exception:
                line_ref = None
            if line_ref is None:
                continue
            for cx, prio, kind, cand_ref in cands:
                if abs(cx - draw_x) > mm_to_ft(2.0):
                    continue
                try:
                    align_dim = doc.Create.NewAlignment(view, cand_ref, line_ref)
                    if align_dim is not None:
                        try:
                            if not align_dim.IsLocked:
                                align_dim.IsLocked = True
                        except Exception:
                            pass
                        break
                except Exception:
                    continue


# ==============================================================================
# XỬ LÝ TỪNG SECTION VIEW
# ==============================================================================
def process_section_view(
    view,
    ceil_line_id,
    mask_line_id,
    pocket_line_id,
    fallback_region_type,
    dim_type,
    door_tag_sym,
    door_houki_sym,
    window_tag_sym,
    window_houki_sym,
    dim_position=DIM_POS_ABOVE_CEILING,
):
    opening = get_target_opening(view)
    if not opening:
        return False, u"Không tìm thấy cửa đi/cửa sổ trong view."

    is_door = (eid_int(opening.Category.Id) == int(BuiltInCategory.OST_Doors))
    cw_host = get_curtain_wall_host(opening)
    cw_info = analyze_curtain_wall(cw_host, opening, view) if cw_host is not None else None

    if cw_info is not None:
        x_min = cw_info["x_min"]
        x_max = cw_info["x_max"]
        x_center = cw_info["x_center"]
        bot_z = cw_info["bot_z"]
        top_z = cw_info["top_z"]
        level = cw_info["level"]
        level_elev = cw_info["level_elev"]
        h_top_z = top_z
        info = None
        pocket_info = None
        # Nếu Curtain Wall đụng trần thì lấy mặt trần >= top_z - 50mm
        ceiling_z = get_ceiling_cut_bottom_z(view, top_z - mm_to_ft(50.0), x_min, x_max, x_center)
        if ceiling_z is None or abs(ceiling_z - top_z) <= mm_to_ft(5.0):
            ceiling_z = top_z
    else:
        info = get_opening_outer_contour(opening, view)
        x_min = info["x_min"]
        x_max = info["x_max"]
        x_center = info["x_center"]
        bot_z = info["bot_z"]
        top_z = info["top_z"]
        level = info["level"]
        level_elev = info["level_elev"]
        h_top_z = level_elev + info["sill_height"] + info["height_ft"]
        pocket_info = analyze_pocket_door(opening, info) if is_door else None

        ceiling_z = get_ceiling_cut_bottom_z(view, top_z, x_min, x_max, x_center)
        if ceiling_z is None:
            ceiling_z = top_z + mm_to_ft(600.0)

    right_dir = view.RightDirection.Normalize()
    up_dir = view.UpDirection.Normalize()
    view_dir = view.ViewDirection.Normalize()
    origin = view.Origin

    sketch_plane = SketchPlane.Create(doc, Plane.CreateByNormalAndOrigin(view_dir, origin))
    view.SketchPlane = sketch_plane

    def pt_on_view(x_local, z_world):
        z_local = z_world - origin.Z
        return origin + right_dir * x_local + up_dir * z_local

    off_crop = mm_to_ft(CROP_OFFSET_MM)
    off_mask = mm_to_ft(MASK_OUTER_OFFSET_MM)
    ext_ceil = mm_to_ft(CEIL_EXT_MM)

    dim_first_off = paper_mm_to_ft(DIM_FIRST_OFFSET_PAPER_MM, view)
    dim_step = paper_mm_to_ft(DIM_LAYER_STEP_PAPER_MM, view)

    # 1. CROP VIEW: offset 500mm cách cửa, trần và level
    crop_x_min = x_min - off_crop
    crop_x_max = x_max + off_crop
    crop_z_min = min(bot_z - off_crop, level_elev - off_crop)
    crop_z_max = max(top_z + off_crop, ceiling_z + off_crop)

    try:
        t_inv = view.CropBox.Transform.Inverse
        p_min_local = t_inv.OfPoint(pt_on_view(crop_x_min, crop_z_min))
        p_max_local = t_inv.OfPoint(pt_on_view(crop_x_max, crop_z_max))

        new_crop = BoundingBoxXYZ()
        new_crop.Transform = view.CropBox.Transform
        new_crop.Min = XYZ(min(p_min_local.X, p_max_local.X), min(p_min_local.Y, p_max_local.Y), view.CropBox.Min.Z)
        new_crop.Max = XYZ(max(p_min_local.X, p_max_local.X), max(p_min_local.Y, p_max_local.Y), view.CropBox.Max.Z)

        view.CropBoxActive = True
        view.CropBoxVisible = False
        view.CropBox = new_crop
    except Exception:
        pass

    front_detail_ids = List[ElementId]()

    # 2. VẼ LINE TRẦN 1TS02-1 KHỚP CAO ĐỘ MODEL TRẦN ĐƯỢC CẮT QUA
    x_ceil_left = x_min - ext_ceil
    x_ceil_right = x_max + ext_ceil
    p_ceil_left = pt_on_view(x_ceil_left, ceiling_z)
    p_ceil_right = pt_on_view(x_ceil_right, ceiling_z)
    ceil_detail_line = doc.Create.NewDetailCurve(view, Line.CreateBound(p_ceil_left, p_ceil_right))
    if ceil_line_id != ElementId.InvalidElementId:
        try:
            ceil_detail_line.LineStyle = doc.GetElement(ceil_line_id)
        except Exception:
            pass
    if ceil_detail_line:
        front_detail_ids.Add(ceil_detail_line.Id)

    # 3. MASKING REGION CHE VÙNG XUNG QUANH (LINE STYLE MẶC ĐỊNH 0-1)
    try:
        m_x_min = crop_x_min - off_mask
        m_x_max = crop_x_max + off_mask
        m_z_min = crop_z_min - off_mask
        m_z_max = crop_z_max + off_mask

        outer_pts = [
            (m_x_min, m_z_min),
            (m_x_max, m_z_min),
            (m_x_max, m_z_max),
            (m_x_min, m_z_max),
        ]
        outer_loop = make_curveloop_from_pts(outer_pts, pt_on_view)

        if cw_info is not None:
            inner_pts = [
                (x_min, bot_z),
                (x_min, top_z),
                (x_max, top_z),
                (x_max, bot_z),
            ]
        else:
            inner_pts = build_inner_mask_polygon(info, pocket_info)
        inner_loop = make_curveloop_from_pts(inner_pts, pt_on_view)

        loops = List[CurveLoop]()
        loops.Add(outer_loop)
        loops.Add(inner_loop)

        mask_region = None
        if hasattr(FilledRegion, "CreateMaskingRegion"):
            mask_region = FilledRegion.CreateMaskingRegion(doc, view.Id, loops)
        elif fallback_region_type is not None:
            mask_region = FilledRegion.Create(doc, fallback_region_type.Id, view.Id, loops)

        if mask_region is not None and mask_line_id != ElementId.InvalidElementId:
            mask_region.SetLineStyleId(mask_line_id)
    except Exception:
        pass

    # 4. VẼ THÊM LINE NÉT 3HA01-1 KHỚP KHUNG LÙA ÂM TƯỜNG (CỬA 引込) & ĐƯỜNG 引残し (LOCK VÀO PARAMETER)
    pocket_gs = doc.GetElement(pocket_line_id) if pocket_line_id != ElementId.InvalidElementId else None
    if pocket_info and pocket_info["pocket_segments"]:
        for (x0, z0), (x1, z1) in pocket_info["pocket_segments"]:
            try:
                p0 = pt_on_view(x0, z0)
                p1 = pt_on_view(x1, z1)
                if p0.DistanceTo(p1) <= mm_to_ft(1.0):
                    continue
                dline = doc.Create.NewDetailCurve(view, Line.CreateBound(p0, p1))
                if dline:
                    if pocket_gs is not None:
                        dline.LineStyle = pocket_gs
                    front_detail_ids.Add(dline.Id)
            except Exception:
                continue

    vert_refs = []
    horiz_refs = []
    if cw_info is None:
        vert_refs, horiz_refs = collect_opening_refs(opening, view)
        draw_and_lock_hikinokoshi_lines(
            view, opening, info, pocket_info, vert_refs, h_top_z, pocket_gs, pt_on_view, front_detail_ids
        )

    if front_detail_ids.Count > 0:
        try:
            DetailElementOrderUtils.BringToFront(doc, view, front_detail_ids)
        except Exception:
            pass

    # 5. DIMENSION THEO QUY TẮC SHEET A18-3 (KHOẢNG CÁCH LỚP = 3.0mm × SCALE, TYPE = Meiryo 1.5mm)
    ref_level = get_level_reference_in_view(view, level)
    ref_ceil = ceil_detail_line.GeometryCurve.Reference if ceil_detail_line else None

    has_two_h_dims = False
    created_multi_dims = []
    if dim_position == DIM_POS_BELOW_LEVEL:
        dim_w1_z = level_elev - dim_first_off
        dim_w2_z = dim_w1_z - dim_step
    else:
        dim_w1_z = ceiling_z + dim_first_off
        dim_w2_z = dim_w1_z + dim_step
    dim_h2_x = x_min - dim_first_off
    dim_h1_x = dim_h2_x - dim_step

    if cw_info is not None:
        # 5A. DIMENSION CHO CURTAIN WALL (NHƯ 断面 09)
        v_cols = cw_info["vert_cols"]
        if len(v_cols) >= 2:
            cw_h_refs = []
            for idx, col in enumerate(v_cols):
                is_left_border = (idx == 0 and col["min"] <= x_min + mm_to_ft(30.0))
                is_right_border = (idx == len(v_cols) - 1 and col["max"] >= x_max - mm_to_ft(30.0))
                if is_left_border:
                    cw_h_refs.append(col["ref_max"])
                elif is_right_border:
                    cw_h_refs.append(col["ref_min"])
                else:
                    cw_h_refs.append(col["ref_min"])
                    cw_h_refs.append(col["ref_max"])

            if len(cw_h_refs) >= 2:
                ref_arr_w1 = ReferenceArray()
                for r in cw_h_refs:
                    ref_arr_w1.Append(r)
                dim_w1_line = Line.CreateBound(pt_on_view(x_min, dim_w1_z), pt_on_view(x_max, dim_w1_z))
                dim_cw_w1 = create_dimension_safe(view, dim_w1_line, ref_arr_w1, dim_type)
                if dim_cw_w1 is not None:
                    created_multi_dims.append(dim_cw_w1)

                if len(cw_h_refs) >= 3:
                    ref_arr_w2 = ReferenceArray()
                    ref_arr_w2.Append(cw_h_refs[0])
                    ref_arr_w2.Append(cw_h_refs[-1])
                    dim_w2_line = Line.CreateBound(pt_on_view(x_min, dim_w2_z), pt_on_view(x_max, dim_w2_z))
                    if create_dimension_safe(view, dim_w2_line, ref_arr_w2, dim_type) is not None:
                        has_two_h_dims = True

        # Dim đứng chi tiết các thanh đố ngang của Curtain Wall
        if ref_ceil and abs(ft_to_mm(ceiling_z - level_elev)) > 1.0:
            ref_arr_h2 = ReferenceArray()
            if ref_level:
                ref_arr_h2.Append(ref_level)
            for row in cw_info["horiz_rows"]:
                if row["min"] <= level_elev + mm_to_ft(15.0):
                    # Bỏ qua thanh đố chân sát sàn (1FL) để dim thẳng lên đố ngang đầu tiên (1,975)
                    continue
                elif row["max"] >= ceiling_z - mm_to_ft(15.0):
                    if row["min"] < ceiling_z - mm_to_ft(5.0):
                        ref_arr_h2.Append(row["ref_min"])
                else:
                    ref_arr_h2.Append(row["ref_min"])
                    ref_arr_h2.Append(row["ref_max"])
            ref_arr_h2.Append(ref_ceil)
            dim_h2_line = Line.CreateBound(pt_on_view(dim_h2_x, level_elev), pt_on_view(dim_h2_x, ceiling_z))
            dim_cw_h2 = create_dimension_safe(view, dim_h2_line, ref_arr_h2, dim_type)
            if dim_cw_h2 is not None:
                created_multi_dims.append(dim_cw_h2)
    else:
        # 5B. DIMENSION CHO CỬA ĐI / CỬA SỔ ĐỘC LẬP
        h_bot_z = level_elev + info["sill_height"]
        ref_h_bot, ref_h_top = get_vertical_opening_refs(opening, horiz_refs, h_bot_z, h_top_z)

        inner_h_refs, outer_h_refs, mark_yuko = build_horizontal_dim_plan(
            opening, info, pocket_info, vert_refs, is_door
        )

        if inner_h_refs and len(inner_h_refs) >= 2:
            ref_arr_w1 = ReferenceArray()
            for r in inner_h_refs:
                ref_arr_w1.Append(r)
            dim_w1_line = Line.CreateBound(pt_on_view(x_min, dim_w1_z), pt_on_view(x_max, dim_w1_z))
            dim_w1 = create_dimension_safe(view, dim_w1_line, ref_arr_w1, dim_type)
            if dim_w1 is not None:
                created_multi_dims.append(dim_w1)
            if dim_w1 and mark_yuko:
                try:
                    target_w_mm = ft_to_mm(info["width_ft"])
                    if dim_w1.NumberOfSegments > 0:
                        for seg in dim_w1.Segments:
                            if seg.Value is not None and abs(ft_to_mm(seg.Value) - target_w_mm) <= 3.0:
                                seg.Prefix = DIM_PREFIX_YUKO
                                break
                    elif dim_w1.Value is not None and abs(ft_to_mm(dim_w1.Value) - target_w_mm) <= 3.0:
                        dim_w1.Prefix = DIM_PREFIX_YUKO
                except Exception:
                    pass

            if outer_h_refs and outer_h_refs[0] and outer_h_refs[1]:
                ref_arr_w2 = ReferenceArray()
                ref_arr_w2.Append(outer_h_refs[0])
                ref_arr_w2.Append(outer_h_refs[1])
                dim_w2_line = Line.CreateBound(pt_on_view(x_min, dim_w2_z), pt_on_view(x_max, dim_w2_z))
                if create_dimension_safe(view, dim_w2_line, ref_arr_w2, dim_type) is not None:
                    has_two_h_dims = True

        # Dim đứng chi tiết cao độ cửa
        if ref_ceil and abs(ft_to_mm(ceiling_z - level_elev)) > 1.0:
            dim_h2_line = Line.CreateBound(pt_on_view(dim_h2_x, level_elev), pt_on_view(dim_h2_x, ceiling_z))
            ref_arr_h2 = ReferenceArray()
            if ref_level:
                ref_arr_h2.Append(ref_level)
            if abs(ft_to_mm(info["sill_height"])) > 1.0 and ref_h_bot:
                ref_arr_h2.Append(ref_h_bot)
            if ref_h_top:
                ref_arr_h2.Append(ref_h_top)
            ref_arr_h2.Append(ref_ceil)
            dim_op_h2 = create_dimension_safe(view, dim_h2_line, ref_arr_h2, dim_type)
            if dim_op_h2 is not None:
                created_multi_dims.append(dim_op_h2)

    # Đẩy số dim của các đoạn đầu/cuối quá nhỏ ra ngoài (tắt leader, tránh đè nét dim)
    if created_multi_dims:
        try:
            doc.Regenerate()
        except Exception:
            pass
        for d_multi in created_multi_dims:
            adjust_small_dim_segment_texts(d_multi, view)

    # Dim đứng lớp ngoài (tổng CH) — dùng chung cho cả Curtain Wall và Cửa độc lập
    if ref_level and ref_ceil and abs(ft_to_mm(ceiling_z - level_elev)) > 1.0:
        dim_h1_line = Line.CreateBound(pt_on_view(dim_h1_x, level_elev), pt_on_view(dim_h1_x, ceiling_z))
        ref_arr_h1 = ReferenceArray()
        ref_arr_h1.Append(ref_level)
        ref_arr_h1.Append(ref_ceil)
        dim_ch = create_dimension_safe(view, dim_h1_line, ref_arr_h1, dim_type)
        if dim_ch:
            try:
                dim_ch.Prefix = DIM_PREFIX_CH
            except Exception:
                pass

    # 6. CĂN CHỈNH LEVEL: ĐẦU TRÁI CÁCH DIM BÊN TRÁI 7.0mm×SCALE, ĐẦU PHẢI BẰNG LINE 1TS02-1
    x_level_left = dim_h1_x - paper_mm_to_ft(LEVEL_LEFT_PAST_DIM_PAPER_MM, view)
    adjust_level_ends_in_view(view, level, x_level_left, x_ceil_right, pt_on_view)

    # 7. ĐẶT TAG CỬA ĐI / CỬA SỔ (TAG CHÍNH + TAG PHỤ THEO CẤU HÌNH ĐÃ CHỌN)
    std_sym = door_tag_sym if is_door else window_tag_sym
    houki_sym = door_houki_sym if is_door else window_houki_sym

    tag_x = x_min - paper_mm_to_ft(TAG_STD_DX_PAPER_MM, view)
    has_two_top_dims = has_two_h_dims and (dim_position != DIM_POS_BELOW_LEVEL)
    if has_two_top_dims:
        dz_paper = TAG_STD_DZ_2DIM_DOOR_PAPER_MM if is_door else TAG_STD_DZ_2DIM_WIN_PAPER_MM
    else:
        dz_paper = TAG_STD_DZ_1DIM_PAPER_MM
    tag_z = max(h_top_z, ceiling_z) + paper_mm_to_ft(dz_paper, view)

    if std_sym:
        try:
            IndependentTag.Create(
                doc,
                std_sym.Id,
                view.Id,
                Reference(opening),
                False,
                TagOrientation.Horizontal,
                pt_on_view(tag_x, tag_z)
            )
        except Exception:
            pass

    if houki_sym and should_place_houki_tag(opening):
        try:
            dx_h = paper_mm_to_ft(TAG_HOUKI_DX_DOOR_PAPER_MM if is_door else TAG_HOUKI_DX_WIN_PAPER_MM, view)
            dz_h = paper_mm_to_ft(TAG_HOUKI_DZ_DOOR_PAPER_MM if is_door else TAG_HOUKI_DZ_WIN_PAPER_MM, view)
            IndependentTag.Create(
                doc,
                houki_sym.Id,
                view.Id,
                Reference(opening),
                False,
                TagOrientation.Horizontal,
                pt_on_view(tag_x + dx_h, tag_z + dz_h)
            )
        except Exception:
            pass

    return True, u"Thành công"


# ==============================================================================
# HỘP THOẠI CHỌN FAMILY TAG CỬA & PARAMETER MÃ CỬA (LƯU THEO TỪNG PROJECT)
# ==============================================================================
def normalize_spaces(text):
    t = to_unicode(text).replace(u"\u3000", u" ").strip()
    return u" ".join(t.split()).lower()


def _get_doc_key(document):
    if document is None:
        return u""
    try:
        p = to_unicode(document.PathName).strip()
        if p:
            return p.lower()
    except Exception:
        pass
    try:
        t = to_unicode(document.Title).strip()
        if t:
            return u"title:" + t.lower()
    except Exception:
        pass
    return u""


def _get_settings_path():
    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        return os.path.join(base_dir, SETTINGS_FILE_NAME)
    except Exception:
        pass
    app_dir = os.environ.get("APPDATA") or os.path.expanduser("~") or tempfile.gettempdir()
    cfg_dir = os.path.join(app_dir, "ThicUonCoCa")
    try:
        if not os.path.exists(cfg_dir):
            os.makedirs(cfg_dir)
        return os.path.join(cfg_dir, "TateguSugatazu_Settings.json")
    except Exception:
        return os.path.join(tempfile.gettempdir(), "TateguSugatazu_Settings.json")


def _get_fallback_settings_path():
    app_dir = os.environ.get("APPDATA") or os.path.expanduser("~") or tempfile.gettempdir()
    cfg_dir = os.path.join(app_dir, "ThicUonCoCa")
    try:
        if not os.path.exists(cfg_dir):
            os.makedirs(cfg_dir)
        return os.path.join(cfg_dir, "TateguSugatazu_Settings.json")
    except Exception:
        return os.path.join(tempfile.gettempdir(), "TateguSugatazu_Settings.json")


def _read_settings_store():
    for path in (_get_settings_path(), _get_fallback_settings_path()):
        if not path or not os.path.exists(path):
            continue
        try:
            with io.open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            continue
    return {}


def load_project_tag_settings():
    store = _read_settings_store()
    doc_key = _get_doc_key(doc)
    projects = store.get("projects")
    if isinstance(projects, dict) and doc_key and isinstance(projects.get(doc_key), dict):
        return projects.get(doc_key), True
    last_cfg = store.get("last")
    if isinstance(last_cfg, dict):
        return last_cfg, False
    return {}, False


def save_project_tag_settings(cfg):
    store = _read_settings_store()
    if not isinstance(store, dict):
        store = {}
    projects = store.get("projects")
    if not isinstance(projects, dict):
        projects = {}
    doc_key = _get_doc_key(doc)
    if doc_key:
        projects[doc_key] = cfg
    store["projects"] = projects
    store["last"] = cfg

    try:
        raw = json.dumps(store, ensure_ascii=False, indent=2)
    except Exception:
        raw = json.dumps(store, ensure_ascii=True, indent=2)
    if isinstance(raw, bytes) and hasattr(raw, "decode"):
        raw = raw.decode("utf-8")

    for path in (_get_settings_path(), _get_fallback_settings_path()):
        try:
            parent = os.path.dirname(path)
            if parent and not os.path.exists(parent):
                os.makedirs(parent)
            with io.open(path, "w", encoding="utf-8") as f:
                f.write(raw)
            return
        except Exception:
            continue


def collect_tag_symbol_choices(primary_bic):
    """Lấy toàn bộ Family : Type Tag thuộc đúng category cửa (Door Tag hoặc Window Tag) có sẵn trong project."""
    seen = set()
    items = []
    try:
        syms = FilteredElementCollector(doc).OfCategory(primary_bic).OfClass(FamilySymbol).ToElements()
    except Exception:
        syms = []
    for sym in syms:
        try:
            fam = to_unicode(sym.FamilyName).strip()
            typ = to_unicode(get_element_name(sym)).strip()
            label = u"{} : {}".format(fam, typ) if typ else fam
            if label in seen:
                label = u"{} (Id:{})".format(label, eid_int(sym.Id))
            seen.add(label)
            items.append((label, sym))
        except Exception:
            continue
    items.sort(key=lambda x: x[0].lower())
    items.append((NONE_TAG_LABEL, None))
    return items


def _pick_initial_tag_label(choices, saved_label, is_same_project, default_fam, default_typ, fallback_first=True):
    labels = [c[0] for c in choices]
    if saved_label:
        norm_saved = to_unicode(saved_label).replace(u" :: ", u" : ")
        if norm_saved in labels and (norm_saved != NONE_TAG_LABEL or is_same_project):
            return norm_saved

    t_fam = normalize_spaces(default_fam)
    t_typ = normalize_spaces(default_typ)
    fallback_fam = None
    for lbl, sym in choices:
        if sym is None:
            continue
        if normalize_spaces(sym.FamilyName) == t_fam:
            if normalize_spaces(get_element_name(sym)) == t_typ:
                return lbl
            if fallback_fam is None:
                fallback_fam = lbl

    if fallback_first:
        if fallback_fam is not None:
            return fallback_fam
        for lbl, sym in choices:
            if sym is not None:
                return lbl
    return NONE_TAG_LABEL


class TateguTagSettingsWindow(forms.WPFWindow):
    def __init__(self, xaml_path, view_count, sample_openings, door_choices, win_choices, saved_cfg, is_same_project):
        forms.WPFWindow.__init__(self, xaml_path)
        self.confirmed = False
        self.door_map = dict(door_choices)
        self.win_map = dict(win_choices)

        n_doors = 0
        n_wins = 0
        for op in sample_openings:
            try:
                if eid_int(op.Category.Id) == int(BuiltInCategory.OST_Doors):
                    n_doors += 1
                else:
                    n_wins += 1
            except Exception:
                pass

        self.txt_view_summary.Text = u"Sẽ xử lý {} Section View ({} cửa đi, {} cửa sổ)".format(
            view_count, n_doors, n_wins
        )

        self._bind_tag_combo(
            self.cb_door_tag, door_choices,
            saved_cfg.get("door_tag"), is_same_project,
            DOOR_TAG_FAMILY, DOOR_TAG_TYPE, fallback_first=True
        )
        self._bind_tag_combo(
            self.cb_door_houki_tag, door_choices,
            saved_cfg.get("door_houki_tag"), is_same_project,
            DOOR_TAG_FAMILY, DOOR_HOUKI_TAG_TYPE, fallback_first=False
        )
        self._bind_tag_combo(
            self.cb_window_tag, win_choices,
            saved_cfg.get("window_tag"), is_same_project,
            WINDOW_TAG_FAMILY, WINDOW_TAG_TYPE, fallback_first=True
        )
        self._bind_tag_combo(
            self.cb_window_houki_tag, win_choices,
            saved_cfg.get("window_houki_tag"), is_same_project,
            WINDOW_TAG_FAMILY, WINDOW_HOUKI_TAG_TYPE, fallback_first=False
        )

        saved_dim_pos = to_unicode(saved_cfg.get("dim_position")).strip()
        if saved_dim_pos == DIM_POS_BELOW_LEVEL:
            self.rb_dim_below_level.IsChecked = True
            self.rb_dim_above_ceiling.IsChecked = False
        else:
            self.rb_dim_above_ceiling.IsChecked = True
            self.rb_dim_below_level.IsChecked = False

    def _bind_tag_combo(self, combo, choices, saved_label, is_same_project, def_fam, def_typ, fallback_first=True):
        combo.Items.Clear()
        for lbl, _ in choices:
            combo.Items.Add(lbl)
        init_lbl = _pick_initial_tag_label(choices, saved_label, is_same_project, def_fam, def_typ, fallback_first=fallback_first)
        combo.SelectedItem = init_lbl

    def on_cancel(self, sender, args):
        self.confirmed = False
        self.Close()

    def on_run(self, sender, args):
        self.confirmed = True
        self.Close()

    def get_result(self):
        d_lbl = to_unicode(self.cb_door_tag.SelectedItem) if self.cb_door_tag.SelectedItem else NONE_TAG_LABEL
        dh_lbl = to_unicode(self.cb_door_houki_tag.SelectedItem) if self.cb_door_houki_tag.SelectedItem else NONE_TAG_LABEL
        w_lbl = to_unicode(self.cb_window_tag.SelectedItem) if self.cb_window_tag.SelectedItem else NONE_TAG_LABEL
        wh_lbl = to_unicode(self.cb_window_houki_tag.SelectedItem) if self.cb_window_houki_tag.SelectedItem else NONE_TAG_LABEL

        dim_position = DIM_POS_BELOW_LEVEL if bool(self.rb_dim_below_level.IsChecked) else DIM_POS_ABOVE_CEILING

        return {
            "door_label": d_lbl,
            "door_houki_label": dh_lbl,
            "window_label": w_lbl,
            "window_houki_label": wh_lbl,
            "door_sym": self.door_map.get(d_lbl),
            "door_houki_sym": self.door_map.get(dh_lbl),
            "window_sym": self.win_map.get(w_lbl),
            "window_houki_sym": self.win_map.get(wh_lbl),
            "dim_position": dim_position,
        }


def show_tag_selection_dialog(sections, sample_openings):
    door_choices = collect_tag_symbol_choices(BuiltInCategory.OST_DoorTags)
    win_choices = collect_tag_symbol_choices(BuiltInCategory.OST_WindowTags)
    saved_cfg, is_same_project = load_project_tag_settings()

    xaml_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui.xaml")
    if not os.path.exists(xaml_path):
        return {
            "door_sym": get_tag_symbol(BuiltInCategory.OST_DoorTags, DOOR_TAG_FAMILY, DOOR_TAG_TYPE),
            "door_houki_sym": get_tag_symbol(BuiltInCategory.OST_DoorTags, DOOR_TAG_FAMILY, DOOR_HOUKI_TAG_TYPE),
            "window_sym": get_tag_symbol(BuiltInCategory.OST_WindowTags, WINDOW_TAG_FAMILY, WINDOW_TAG_TYPE),
            "window_houki_sym": get_tag_symbol(BuiltInCategory.OST_WindowTags, WINDOW_TAG_FAMILY, WINDOW_HOUKI_TAG_TYPE),
            "dim_position": DIM_POS_ABOVE_CEILING,
        }

    dlg = TateguTagSettingsWindow(
        xaml_path, len(sections), sample_openings,
        door_choices, win_choices,
        saved_cfg, is_same_project
    )
    dlg.ShowDialog()
    if not dlg.confirmed:
        return None

    res = dlg.get_result()
    save_project_tag_settings({
        "door_tag": res["door_label"],
        "door_houki_tag": res["door_houki_label"],
        "window_tag": res["window_label"],
        "window_houki_tag": res["window_houki_label"],
        "dim_position": res["dim_position"],
    })
    return res


# ==============================================================================
# THỰC THI CHÍNH
# ==============================================================================
def main():
    sections = get_selected_sections()
    if not sections:
        forms.alert(
            u"Vui lòng chọn ít nhất một Section View trong Project Browser hoặc chọn Viewport trên Sheet trước khi chạy tool.",
            exitscript=True
        )

    sample_openings = []
    for sec in sections:
        try:
            op = get_target_opening(sec)
            if op is not None:
                sample_openings.append(op)
        except Exception:
            continue

    tag_cfg = show_tag_selection_dialog(sections, sample_openings)
    if tag_cfg is None:
        return

    ceil_line_id = get_line_style_id(CEILING_LINE_STYLE_NAME)
    mask_line_id = get_line_style_id(MASKING_LINE_STYLE_NAME)
    pocket_line_id = get_line_style_id(POCKET_LINE_STYLE_NAME)
    fallback_region_type = None if hasattr(FilledRegion, "CreateMaskingRegion") else get_existing_region_type(FILLED_REGION_FALLBACK_TYPE)
    dim_type = get_dimension_type(PREFERRED_DIM_TYPE_NAME)

    door_tag_sym = tag_cfg.get("door_sym")
    door_houki_sym = tag_cfg.get("door_houki_sym")
    window_tag_sym = tag_cfg.get("window_sym")
    window_houki_sym = tag_cfg.get("window_houki_sym")
    dim_position = tag_cfg.get("dim_position") or DIM_POS_ABOVE_CEILING

    missing = []
    if not hasattr(FilledRegion, "CreateMaskingRegion") and not fallback_region_type:
        missing.append(u"Filled Region Type: {}".format(FILLED_REGION_FALLBACK_TYPE))
    if not dim_type:
        missing.append(u"Dimension Type: {}".format(PREFERRED_DIM_TYPE_NAME))
    if ceil_line_id == ElementId.InvalidElementId:
        missing.append(u"Line Style: {}".format(CEILING_LINE_STYLE_NAME))
    if mask_line_id == ElementId.InvalidElementId:
        missing.append(u"Line Style: {}".format(MASKING_LINE_STYLE_NAME))
    if pocket_line_id == ElementId.InvalidElementId:
        missing.append(u"Line Style: {}".format(POCKET_LINE_STYLE_NAME))

    if missing:
        forms.alert(u"Cảnh báo thiếu thiết lập trong Project (tool vẫn chạy phần còn lại):\n- " + u"\n- ".join(missing))

    success_count = 0
    errors = []

    with revit.Transaction("Auto 2D Section Door/Window"):
        activated_any = False
        for tag_sym in (door_tag_sym, door_houki_sym, window_tag_sym, window_houki_sym):
            if tag_sym and not tag_sym.IsActive:
                tag_sym.Activate()
                activated_any = True
        if activated_any:
            doc.Regenerate()

        for sec in sections:
            try:
                ok, reason = process_section_view(
                    sec,
                    ceil_line_id,
                    mask_line_id,
                    pocket_line_id,
                    fallback_region_type,
                    dim_type,
                    door_tag_sym,
                    door_houki_sym,
                    window_tag_sym,
                    window_houki_sym,
                    dim_position=dim_position,
                )
                if ok:
                    success_count += 1
                else:
                    errors.append(u"{}: {}".format(to_unicode(sec.Name), reason))
            except Exception as e:
                errors.append(u"{}: {}".format(to_unicode(sec.Name), to_unicode(e)))

    summary = u"Đã xử lý xong {}/{} Section View.".format(success_count, len(sections))
    if errors:
        summary += u"\n\nChi tiết lỗi:\n" + u"\n".join(errors)
    forms.alert(summary)


if __name__ == "__main__":
    main()
