# -*- coding: utf-8 -*-
__title__ = "展開図"
__doc__ = "Tự động triển khai 2D Elevation phòng cho cả file Revit Host và Revit Link (Masking Region 0-3, Core Centerline, Dim cửa/Railing/ライニング, Tag cửa & Multi-Category)"

import io
import json
import os
import re
from System.Collections.Generic import List
from pyrevit import revit, DB, forms, script
from Autodesk.Revit.DB import (
    FilteredElementCollector, BuiltInCategory, BuiltInParameter, ViewType,
    XYZ, Line, CurveLoop, FilledRegion, Reference, FamilySymbol, IndependentTag,
    TagMode, TagOrientation, LeaderEndCondition, DimensionStyleType, WallKind,
    UnitUtils, UnitTypeId, BoundingBoxXYZ, SolidCurveIntersectionOptions,
    Options, DetailCurve, DetailElementOrderUtils, GraphicsStyleType,
    DatumExtentType, MaterialFunctionAssignment, HostObjectUtils, ShellLayerType
)

doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()

# ==============================================================================
# CẤU HÌNH STYLE, FAMILY, PARAMETER & KÍCH THƯỚC CHUẨN SHEET A17-1 (TK1)
# ==============================================================================
MASKING_LINE_STYLE_NAME = "0-3"
CENTERLINE_STYLE_NAME = "1TS02-1"
CENTERLINE_STYLE_FALLBACK = "1TS01-1"
FILLED_REGION_FALLBACK_TYPE = u"白"
PREFERRED_DIM_TYPE_NAME = u"Meiryo 1.5mm"

DOOR_TAG_FAMILY = u"dタグ_建具_ドア"
DOOR_TAG_TYPE = u"STD"
WINDOW_TAG_FAMILY = u"dタグ_建具_窓"
WINDOW_TAG_TYPE = u"STD"
MULTICAT_TAG_FAMILY = u"dタグ_マルチカテゴリ"
MULTICAT_TAG_TYPE = u"名称 1.3"
ROOM_TAG_FAMILY = u"dタグ_部屋_仕上_リスト_2段_備考欄"
ROOM_TAG_TYPE = u"壁床仕上2段 30mm"
ROOM_TAG_CROP_LEFT_PAPER_MM = 65.9   # Mép trái Room Tag cách mép trái Crop View 6,590mm ở tỉ lệ 1:100 (65.9mm × Scale)
ROOM_TAG_LEADER_INSET_MM = 500.0     # Đầu leader ngang của Room Tag đi vào cách mép trái Crop View 500mm
NONE_TAG_LABEL = u"(Không đặt)"
SETTINGS_FILE_NAME = "last_settings.json"

LINING_KEYWORD = u"ライニング"
MULTICAT_NAME_PARAM = u"仕様 名称"

ZERO_TOL_MM = 1.0
GRID_TOL_MM = 50.0
OUTER_OFFSET_MM = 500.0
CROP_BOTTOM_OFFSET_MM = 150.0       # Crop đáy dưới level 150mm (VD: -50 khi 1FL=100)

# Kích thước theo khổ giấy (mm trên giấy × view.Scale)
CROP_TOP_PAPER_MM = 3.0             # Crop phía trên cách độ cao trần 300mm ở tỉ lệ 1:100
GRID_TOP_PAPER_MM = 3.0             # Trục phía trên cách mép trần 300mm ở tỉ lệ 1:100
GRID_BELOW_LEVEL_PAPER_MM = 11.0    # Trục phía dưới cách level 1,100mm ở tỉ lệ 1:100
DIM_BELOW_LEVEL_1_PAPER_MM = 5.0    # Đường dim ngang 1 cách level 500mm ở tỉ lệ 1:100
DIM_LAYER_STEP_PAPER_MM = 3.0       # Khoảng cách giữa 2 lớp dim = 3.0mm × Scale (300mm ở 1:100)
CH_DIM_OFFSET_PAPER_MM = 11.0       # Dim CH cách mép ngoài tường trái 1,100mm ở tỉ lệ 1:100
RIGHT_DIM_OFFSET_PAPER_MM = 10.5    # Dim cao độ bên phải cách mép ngoài tường phải 1,050mm ở tỉ lệ 1:100
SIDE_LINING_DIM_PAPER_MM = 8.0      # Dim cao độ ライニング (900) cách mép ngoài tường 800mm (cách CH 300mm)
LEVEL_LINE_EXT_PAPER_MM = 20.0      # Đường Level kéo dài sang trái 2,000mm ở tỉ lệ 1:100
LEVEL_LINE_EXT_RIGHT_PAPER_MM = 13.5  # Đường Level kéo dài sang phải 1,350mm ở tỉ lệ 1:100 (vượt dim phải thêm 300mm)
SIDE_TAG_OFFSET_PAPER_MM = 4.2      # Tag cửa cắt bên (SD) cách mép tường 420mm ở tỉ lệ 1:100
TOP_TAG_OFFSET_PAPER_MM = 4.0       # Tag cửa đi mặt chính (SD) nằm trên trần 400mm ở tỉ lệ 1:100
TOP_WIN_TAG_OFFSET_PAPER_MM = 4.9   # Tag cửa sổ mặt chính (AW) nằm trên trần 490mm ở tỉ lệ 1:100
DIM_SMALL_SEG_PAPER_MM = 2.5        # Đoạn dim < 2.5mm trên giấy tự đẩy số tránh đè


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


def to_unicode(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)
    except Exception:
        return u""


def mm_to_ft(mm):
    return UnitUtils.ConvertToInternalUnits(float(mm), UnitTypeId.Millimeters)


def ft_to_mm(ft):
    return UnitUtils.ConvertFromInternalUnits(float(ft), UnitTypeId.Millimeters)


def paper_mm_to_ft(paper_mm, view):
    scale = float(view.Scale) if (view and view.Scale > 0) else 100.0
    return mm_to_ft(float(paper_mm) * scale)


def get_el_name(el):
    if el is None:
        return u""
    try:
        p = el.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        if p and p.AsString():
            return to_unicode(p.AsString())
    except Exception:
        pass
    try:
        return to_unicode(DB.Element.Name.GetValue(el))
    except Exception:
        pass
    try:
        return to_unicode(el.Name)
    except Exception:
        return u""


# ==============================================================================
# HỖ TRỢ ĐỒNG THỜI FILE REVIT HOST & REVIT LINK (RevitLinkInstance)
# ==============================================================================
_ACTIVE_LINK_CTXS = []
_DOC_TO_CTXS = {}
_OBJ_CTX_MAP = {}


def _doc_key(d):
    if d is None:
        return u""
    try:
        pn = to_unicode(d.PathName)
        if pn:
            return pn
    except Exception:
        pass
    try:
        return u"{}#{}".format(to_unicode(d.Title), d.GetHashCode())
    except Exception:
        return to_unicode(id(d))


def get_view_far_clip_ft(view):
    try:
        p_clip = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_FAR_CLIPPING)
        if p_clip and p_clip.HasValue and p_clip.AsInteger() > 0:
            p_off = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_OFFSET_FAR)
            if p_off and p_off.HasValue and p_off.AsDouble() > mm_to_ft(50.0):
                return p_off.AsDouble()
    except Exception:
        pass
    return mm_to_ft(30000.0)


def refresh_link_contexts(view):
    """Quét toàn bộ RevitLinkInstance hiển thị trong view hiện tại và tạo bộ lọc không gian theo CropBox."""
    del _ACTIVE_LINK_CTXS[:]
    _DOC_TO_CTXS.clear()
    _OBJ_CTX_MAP.clear()

    if view is None:
        return

    far_clip = get_view_far_clip_ft(view)
    crop_uv = None
    if view.CropBoxActive and view.CropBox:
        try:
            crop_uv = get_bb_corners_uv(view, view.CropBox)
        except Exception:
            crop_uv = None

    try:
        link_insts = list(
            FilteredElementCollector(doc, view.Id)
            .OfClass(DB.RevitLinkInstance)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        link_insts = []

    for li in link_insts:
        try:
            if li.IsHidden(view):
                continue
            ldoc = li.GetLinkDocument()
            if ldoc is None:
                continue
            ltf = li.GetTotalTransform()
            inv_tf = ltf.Inverse
        except Exception:
            continue

        outline = None
        if crop_uv is not None:
            try:
                pad_u = mm_to_ft(2500.0)
                pad_v = mm_to_ft(2500.0)
                u0 = crop_uv[0] - pad_u
                u1 = crop_uv[1] + pad_u
                v0 = crop_uv[2] - pad_v
                v1 = crop_uv[3] + pad_v
                w0 = -(far_clip + mm_to_ft(1500.0))
                w1 = mm_to_ft(1500.0)
                pts_l = []
                for uu in (u0, u1):
                    for vv in (v0, v1):
                        for ww in (w0, w1):
                            wp = point_from_uv(view, uu, vv, ww)
                            pts_l.append(inv_tf.OfPoint(wp))
                eps = mm_to_ft(50.0)
                p_min = XYZ(
                    min(p.X for p in pts_l) - eps,
                    min(p.Y for p in pts_l) - eps,
                    min(p.Z for p in pts_l) - eps
                )
                p_max = XYZ(
                    max(p.X for p in pts_l) + eps,
                    max(p.Y for p in pts_l) + eps,
                    max(p.Z for p in pts_l) + eps
                )
                outline = DB.Outline(p_min, p_max)
            except Exception:
                outline = None

        ctx = {
            "link_inst": li,
            "link_doc": ldoc,
            "tf": ltf,
            "inv_tf": inv_tf,
            "id": eid_int(li.Id),
            "outline": outline,
            "far_clip": far_clip,
            "crop_uv": crop_uv,
        }
        _ACTIVE_LINK_CTXS.append(ctx)
        dk = _doc_key(ldoc)
        if dk not in _DOC_TO_CTXS:
            _DOC_TO_CTXS[dk] = []
        _DOC_TO_CTXS[dk].append(ctx)


def register_el_ctx(el, ctx):
    if el is not None and ctx is not None:
        _OBJ_CTX_MAP[id(el)] = ctx
    return el


def get_el_ctx(el):
    if el is None or not _ACTIVE_LINK_CTXS:
        return None
    try:
        ed = el.Document
        if ed is None or ed.Equals(doc):
            return None
    except Exception:
        return None
    ctx = _OBJ_CTX_MAP.get(id(el))
    if ctx is not None:
        return ctx
    ctxs = _DOC_TO_CTXS.get(_doc_key(ed))
    return ctxs[0] if ctxs else None


def is_host_el(el):
    return get_el_ctx(el) is None


def get_el_doc(el):
    ctx = get_el_ctx(el)
    return ctx["link_doc"] if ctx is not None else doc


def get_el_tf(el):
    ctx = get_el_ctx(el)
    return ctx["tf"] if ctx is not None else DB.Transform.Identity


def get_el_inv_tf(el):
    ctx = get_el_ctx(el)
    return ctx["inv_tf"] if ctx is not None else DB.Transform.Identity


def el_uid(el):
    if el is None:
        return (-1, -1)
    ctx = get_el_ctx(el)
    return (ctx["id"] if ctx is not None else 0, eid_int(el.Id))


def is_el_hidden_in_view(view, el):
    if el is None:
        return True
    if is_host_el(el):
        try:
            return bool(el.IsHidden(view))
        except Exception:
            return False
    try:
        if el.Category is not None:
            return bool(view.GetCategoryHidden(el.Category.Id))
    except Exception:
        pass
    return False


def to_host_ref(ref, el):
    """Chuyển Reference từ file Link sang Reference hợp lệ trong file Host qua CreateLinkReference."""
    if not is_valid_ref(ref):
        return None
    ctx = get_el_ctx(el)
    if ctx is None:
        return ref
    try:
        if hasattr(ref, "LinkedElementId") and eid_int(ref.LinkedElementId) > 0:
            return ref
    except Exception:
        pass
    try:
        lref = ref.CreateLinkReference(ctx["link_inst"])
        return lref if is_valid_ref(lref) else None
    except Exception:
        return None


def make_element_ref(el):
    if el is None:
        return None
    try:
        return to_host_ref(Reference(el), el)
    except Exception:
        return None


def make_geom_options(view, el, compute_refs=True, include_non_visible=False, force_fine=False):
    opt = Options()
    opt.ComputeReferences = compute_refs
    opt.IncludeNonVisibleObjects = include_non_visible
    if is_host_el(el) and (not force_fine):
        opt.View = view
    else:
        try:
            opt.DetailLevel = DB.ViewDetailLevel.Fine if force_fine else view.DetailLevel
        except Exception:
            opt.DetailLevel = DB.ViewDetailLevel.Fine
    return opt


def get_el_bb_uv(view, el, prefer_view=False):
    if el is None:
        return None
    ctx = get_el_ctx(el)
    if ctx is None:
        bb = (el.get_BoundingBox(view) or el.get_BoundingBox(None)) if prefer_view else (el.get_BoundingBox(None) or el.get_BoundingBox(view))
        return get_bb_corners_uv(view, bb) if bb else None
    bb = el.get_BoundingBox(None)
    return get_bb_corners_uv(view, bb, extra_tf=ctx["tf"]) if bb else None


def _is_cat_hidden_in_view(view, bic):
    try:
        cat = doc.Settings.Categories.get_Item(bic)
        if cat and view.GetCategoryHidden(cat.Id):
            return True
    except Exception:
        pass
    return False


def _link_el_in_view_frustum(view, el, ctx):
    uvw = get_el_bb_uv(view, el, prefer_view=False)
    if uvw is None:
        return False
    u0, u1, v0, v1, w0, w1 = uvw
    if w0 > mm_to_ft(200.0):
        return False
    if w1 < -(ctx["far_clip"] + mm_to_ft(200.0)):
        return False
    c_uv = ctx["crop_uv"]
    if c_uv is not None:
        if u1 < c_uv[0] - mm_to_ft(1200.0) or u0 > c_uv[1] + mm_to_ft(1200.0):
            return False
        if v1 < c_uv[2] - mm_to_ft(1500.0) or v0 > c_uv[3] + mm_to_ft(1500.0):
            return False
    return True


def collect_cat_in_view(view, bic, use_outline=True):
    """Thu thập toàn bộ đối tượng thuộc category bic từ cả file Host và các RevitLinkInstance hiển thị trong view."""
    res = []
    try:
        for e in FilteredElementCollector(doc, view.Id).OfCategory(bic).WhereElementIsNotElementType().ToElements():
            if not is_el_hidden_in_view(view, e):
                res.append(e)
    except Exception:
        pass

    if not _ACTIVE_LINK_CTXS or _is_cat_hidden_in_view(view, bic):
        return res

    for ctx in _ACTIVE_LINK_CTXS:
        try:
            col = FilteredElementCollector(ctx["link_doc"]).OfCategory(bic).WhereElementIsNotElementType()
            if use_outline and ctx["outline"] is not None:
                col = col.WherePasses(DB.BoundingBoxIntersectsFilter(ctx["outline"]))
            for e in col.ToElements():
                register_el_ctx(e, ctx)
                if (not use_outline) or _link_el_in_view_frustum(view, e, ctx):
                    res.append(e)
        except Exception:
            continue
    return res


def get_element_type_obj(el):
    if el is None:
        return None
    ctx = get_el_ctx(el)
    try:
        if hasattr(el, "Symbol") and el.Symbol:
            return register_el_ctx(el.Symbol, ctx)
    except Exception:
        pass
    try:
        tid = el.GetTypeId()
        if tid and eid_int(tid) > 0:
            et = get_el_doc(el).GetElement(tid)
            return register_el_ctx(et, ctx)
    except Exception:
        pass
    return None


def get_family_name(el):
    if el is None:
        return u""
    try:
        if hasattr(el, "Symbol") and el.Symbol:
            return to_unicode(el.Symbol.FamilyName)
    except Exception:
        pass
    et = get_element_type_obj(el)
    if et is not None:
        try:
            if hasattr(et, "FamilyName") and et.FamilyName:
                return to_unicode(et.FamilyName)
        except Exception:
            pass
    return u""


def is_railing_elem(el):
    if el is None:
        return False
    try:
        if el.Category and eid_int(el.Category.Id) == int(BuiltInCategory.OST_StairsRailing):
            return True
    except Exception:
        pass
    return False


def is_casework_elem(el):
    if el is None:
        return False
    try:
        if el.Category and eid_int(el.Category.Id) == int(BuiltInCategory.OST_Casework):
            return True
    except Exception:
        pass
    return False


def get_param_str(el, pname):
    if el is None:
        return u""
    try:
        p = el.LookupParameter(pname)
        if p and p.HasValue:
            if p.StorageType == DB.StorageType.String:
                s = p.AsString()
                return to_unicode(s).strip() if s is not None else u""
            vs = p.AsValueString()
            return to_unicode(vs).strip() if vs is not None else u""
    except Exception:
        pass
    return u""


def is_valid_ref(ref):
    if not ref:
        return False
    try:
        eid = ref.ElementId
        return eid is not None and eid_int(eid) > 0
    except Exception:
        return False


def safe_create_line(p1, p2):
    if not p1 or not p2:
        return None
    min_len = doc.Application.ShortCurveTolerance * 2.0
    if p1.DistanceTo(p2) <= min_len:
        return None
    try:
        return Line.CreateBound(p1, p2)
    except Exception:
        return None


# ==============================================================================
# BƯỚC 1: CHỌN ELEVATION VIEW
# ==============================================================================
def get_target_elevations():
    selected_ids = list(uidoc.Selection.GetElementIds())
    picked_elevs = []
    seen_ids = set()

    for eid in selected_ids:
        el = doc.GetElement(eid)
        if not el:
            continue

        if isinstance(el, DB.View) and el.ViewType == ViewType.Elevation and not el.IsTemplate:
            vid = eid_int(el.Id)
            if vid not in seen_ids:
                seen_ids.add(vid)
                picked_elevs.append(el)

        elif isinstance(el, DB.Viewport):
            v = doc.GetElement(el.ViewId)
            if v and v.ViewType == ViewType.Elevation and not v.IsTemplate:
                vid = eid_int(v.Id)
                if vid not in seen_ids:
                    seen_ids.add(vid)
                    picked_elevs.append(v)

    if picked_elevs:
        return picked_elevs

    active_view = uidoc.ActiveView
    if active_view and active_view.ViewType == ViewType.Elevation and not active_view.IsTemplate:
        return [active_view]

    candidate_elevs = []
    if active_view and active_view.ViewType == ViewType.DrawingSheet:
        for vpid in active_view.GetAllViewports():
            vp = doc.GetElement(vpid)
            if not vp:
                continue
            v = doc.GetElement(vp.ViewId)
            if v and v.ViewType == ViewType.Elevation and not v.IsTemplate and eid_int(v.Id) not in seen_ids:
                seen_ids.add(eid_int(v.Id))
                candidate_elevs.append(v)

    if not candidate_elevs:
        candidate_elevs = [
            v for v in FilteredElementCollector(doc).OfClass(DB.View)
            if v.ViewType == ViewType.Elevation and not v.IsTemplate
        ]

    if not candidate_elevs:
        return []

    choice_map = {
        u"{} (Id: {})".format(to_unicode(v.Name), eid_int(v.Id)): v
        for v in candidate_elevs
    }
    selected = forms.SelectFromList.show(
        sorted(choice_map.keys()),
        title=u"Chọn Elevation để chạy 展開図",
        multiselect=True
    )
    if selected:
        return [choice_map[k] for k in selected]
    return []


# ==============================================================================
# HỖ TRỢ LẤY TYPE / LINE STYLE / TAG SYMBOL / TỌA ĐỘ 2D TRÊN VIEW
# ==============================================================================
def get_filled_region_type(preferred_name=FILLED_REGION_FALLBACK_TYPE):
    fr_types = list(FilteredElementCollector(doc).OfClass(DB.FilledRegionType).ToElements())
    for t in fr_types:
        if get_el_name(t) == preferred_name:
            return t
    for t in fr_types:
        if preferred_name in get_el_name(t):
            return t
    return fr_types[0] if fr_types else None


def get_line_style_by_name(name):
    try:
        lines_cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
        if not lines_cat:
            return None
        for subcat in lines_cat.SubCategories:
            if get_el_name(subcat) == name:
                return subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
    except Exception:
        pass
    return None


def get_invisible_line_style():
    """Lấy GraphicsStyle <Invisible lines> (tương thích cả Revit tiếng Anh & tiếng Nhật <非表示線>)."""
    try:
        if hasattr(FilledRegion, "GetValidLineStyleIdsForFilledRegion"):
            for gid in FilledRegion.GetValidLineStyleIdsForFilledRegion(doc):
                gs = doc.GetElement(gid)
                if isinstance(gs, DB.GraphicsStyle) and gs.GraphicsStyleCategory:
                    if eid_int(gs.GraphicsStyleCategory.Id) == int(BuiltInCategory.OST_InvisibleLines):
                        return gs
    except Exception:
        pass
    try:
        cat_inv = doc.Settings.Categories.get_Item(BuiltInCategory.OST_InvisibleLines)
        if cat_inv:
            gs = cat_inv.GetGraphicsStyle(GraphicsStyleType.Projection)
            if gs:
                return gs
    except Exception:
        pass
    for nm in (u"<Invisible lines>", u"<非表示線>", u"Invisible lines"):
        gs = get_line_style_by_name(nm)
        if gs:
            return gs
    try:
        for gs in FilteredElementCollector(doc).OfClass(DB.GraphicsStyle).ToElements():
            if gs.GraphicsStyleType == GraphicsStyleType.Projection:
                gn = get_el_name(gs)
                if u"Invisible" in gn or u"非表示" in gn:
                    return gs
    except Exception:
        pass
    return None


def normalize_spaces(s):
    return u" ".join(to_unicode(s).replace(u"\u3000", u" ").split())


def get_dimension_type(type_name=PREFERRED_DIM_TYPE_NAME):
    target = normalize_spaces(type_name)
    for t in FilteredElementCollector(doc).OfClass(DB.DimensionType).ToElements():
        if t.StyleType == DimensionStyleType.Linear and normalize_spaces(get_el_name(t)) == target:
            return t
    return None


def get_tag_symbol(bic, fam_name, type_name):
    t_fam = normalize_spaces(fam_name)
    t_typ = normalize_spaces(type_name)
    for sym in FilteredElementCollector(doc).OfCategory(bic).OfClass(FamilySymbol):
        if normalize_spaces(sym.FamilyName) == t_fam and normalize_spaces(get_el_name(sym)) == t_typ:
            return sym
    # Fallback: quét toàn bộ FamilySymbol phòng trường hợp khác category lọc hoặc khác khoảng trắng
    fallback_same_fam = None
    for sym in FilteredElementCollector(doc).OfClass(FamilySymbol):
        if normalize_spaces(sym.FamilyName) == t_fam:
            sn = normalize_spaces(get_el_name(sym))
            if sn == t_typ:
                return sym
            if t_typ in sn and fallback_same_fam is None:
                fallback_same_fam = sym
    return fallback_same_fam


def get_curtain_wall_host(el):
    try:
        if hasattr(el, "Host") and isinstance(el.Host, DB.Wall):
            if el.Host.CurtainGrid is not None or (el.Host.WallType and el.Host.WallType.Kind == WallKind.Curtain):
                return el.Host
    except Exception:
        pass
    return None


def disable_dimension_leader(dim):
    if dim is None:
        return
    try:
        p = dim.get_Parameter(BuiltInParameter.DIM_LEADER)
        if p and not p.IsReadOnly:
            p.Set(0)
    except Exception:
        pass


def adjust_small_dim_texts(dim, view):
    if dim is None or dim.NumberOfSegments < 2:
        return
    disable_dimension_leader(dim)
    try:
        dc = dim.Curve
        if not isinstance(dc, Line):
            return
        ddir = dc.Direction.Normalize()
        r_dir = view.RightDirection.Normalize()
        u_dir = view.UpDirection.Normalize()
        orig = view.Origin

        if abs(ddir.DotProduct(r_dir)) > 0.85:
            axis_dir = r_dir
        elif abs(ddir.DotProduct(u_dir)) > 0.85:
            axis_dir = u_dir
        else:
            return

        segs = list(dim.Segments)
        if len(segs) < 2:
            return
        segs.sort(key=lambda s: (s.Origin - orig).DotProduct(axis_dir))

        small_ft = paper_mm_to_ft(DIM_SMALL_SEG_PAPER_MM, view)

        def calc_shift(seg):
            tlen = len(to_unicode(seg.ValueString).strip())
            clear_p = 1.9 if tlen <= 2 else (2.2 if tlen == 3 else 2.6)
            return 0.5 * seg.Value + paper_mm_to_ft(clear_p, view)

        if segs[0].Value is not None and segs[0].Value < small_ft and segs[0].IsTextPositionAdjustable():
            segs[0].TextPosition = segs[0].TextPosition - axis_dir * calc_shift(segs[0])
        if segs[-1].Value is not None and segs[-1].Value < small_ft and segs[-1].IsTextPositionAdjustable():
            segs[-1].TextPosition = segs[-1].TextPosition + axis_dir * calc_shift(segs[-1])

        # Đẩy nhẹ đoạn nhỏ nằm ở giữa (VD: 50 trong 1,975|50|450|25 hoặc 175 trong 2,000|175|325) về phía đoạn kề lớn hơn
        for idx in range(1, len(segs) - 1):
            seg = segs[idx]
            if seg.Value is not None and seg.Value < small_ft and seg.IsTextPositionAdjustable():
                prev_v = segs[idx - 1].Value or 0.0
                next_v = segs[idx + 1].Value or 0.0
                nudge_dir = -axis_dir if prev_v >= next_v else axis_dir
                nudge_dist = 0.5 * seg.Value + paper_mm_to_ft(1.3, view)
                seg.TextPosition = seg.TextPosition + nudge_dir * nudge_dist
    except Exception:
        pass


def view_coords(view, pt_3d):
    delta = pt_3d - view.Origin
    u = delta.DotProduct(view.RightDirection)
    v = delta.DotProduct(view.UpDirection)
    w = delta.DotProduct(view.ViewDirection)
    return u, v, w


def point_from_uv(view, u, v, w=0.0):
    return (
        view.Origin
        + view.RightDirection * u
        + view.UpDirection * v
        + view.ViewDirection * w
    )


def point_from_uz(view, u, z_world, w=0.0):
    v = z_world - view.Origin.Z
    return point_from_uv(view, u, v, w)


def get_bb_corners_uv(view, bb, extra_tf=None):
    local_pts = [
        XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z),
        XYZ(bb.Max.X, bb.Min.Y, bb.Min.Z),
        XYZ(bb.Min.X, bb.Max.Y, bb.Min.Z),
        XYZ(bb.Max.X, bb.Max.Y, bb.Min.Z),
        XYZ(bb.Min.X, bb.Min.Y, bb.Max.Z),
        XYZ(bb.Max.X, bb.Min.Y, bb.Max.Z),
        XYZ(bb.Min.X, bb.Max.Y, bb.Max.Z),
        XYZ(bb.Max.X, bb.Max.Y, bb.Max.Z),
    ]
    xf = bb.Transform
    world_pts = [xf.OfPoint(p) if xf else p for p in local_pts]
    if extra_tf is not None and (not extra_tf.IsIdentity):
        world_pts = [extra_tf.OfPoint(p) for p in world_pts]
    uvs = [view_coords(view, p) for p in world_pts]
    u_min = min(x[0] for x in uvs)
    u_max = max(x[0] for x in uvs)
    v_min = min(x[1] for x in uvs)
    v_max = max(x[1] for x in uvs)
    w_min = min(x[2] for x in uvs)
    w_max = max(x[2] for x in uvs)
    return u_min, u_max, v_min, v_max, w_min, w_max


def _get_view_crop_z_intervals(view):
    """Lấy danh sách khoảng cao độ (z_min, z_max) của Crop View (hỗ trợ cả Split Crop Region / Split Segment / Custom Crop)."""
    intervals = []
    if view is None or (not view.CropBoxActive):
        return intervals

    # 1. Ưu tiên đọc từ CropRegionShapeManager.GetCropShape() (chính xác tuyệt đối cho mọi loại Split Crop / Custom Crop)
    try:
        csm = view.GetCropRegionShapeManager()
        if csm is not None and csm.CanHaveShape:
            loops = csm.GetCropShape()
            if loops and loops.Count > 0:
                for lp in loops:
                    zs = []
                    for c in lp:
                        try:
                            zs.append(c.GetEndPoint(0).Z)
                            zs.append(c.GetEndPoint(1).Z)
                        except Exception:
                            continue
                    if zs:
                        intervals.append((min(zs), max(zs)))
    except Exception:
        pass

    if intervals:
        return intervals

    # 2. Fallback đọc từ view.CropBox
    try:
        cb = view.CropBox
        if cb is not None:
            _, _, v_min, v_max, _, _ = get_bb_corners_uv(view, cb)
            z0 = point_from_uv(view, 0.0, v_min, 0.0).Z
            z1 = point_from_uv(view, 0.0, v_max, 0.0).Z
            intervals.append((min(z0, z1), max(z0, z1)))
    except Exception:
        pass
    return intervals


def _level_has_visible_bubble(view, lvl):
    if lvl is None or (not is_host_el(lvl)):
        return False
    try:
        if lvl.IsBubbleVisibleInView(DB.DatumEnds.End0, view):
            return True
    except Exception:
        pass
    try:
        if lvl.IsBubbleVisibleInView(DB.DatumEnds.End1, view):
            return True
    except Exception:
        pass
    return False


def _is_fl_level_name(lvl):
    name = to_unicode(get_el_name(lvl)).upper()
    if not name:
        return False
    if u"FL" in name and (u"SL" not in name) and (u"CH" not in name) and (u"CL" not in name):
        return True
    return False


def _pick_best_visible_level(candidates, crop_z_min, crop_z_max):
    """Chọn đúng 1 Level đáy phòng từ danh sách Level đang hiển thị trong Crop View."""
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    # Nếu Crop View thấy nhiều Level (VD: cả 2FL ở sàn và 3FL ở trần), chỉ lấy các Level ở nửa dưới Crop View
    pool = list(candidates)
    if crop_z_min is not None and crop_z_max is not None and (crop_z_max - crop_z_min) > mm_to_ft(500.0):
        z_mid = crop_z_min + 0.55 * (crop_z_max - crop_z_min)
        lower_half = [c for c in pool if c["z"] <= z_mid]
        if lower_half:
            pool = lower_half

    if len(pool) == 1:
        return pool[0]

    # Nếu có >= 2 Level cùng nằm ở nửa dưới (VD: 1SL và 1FL), ưu tiên Level có bật tên (bubble) & tên FL
    with_bubble = [c for c in pool if c["has_bubble"]]
    if with_bubble:
        pool = with_bubble
    if len(pool) == 1:
        return pool[0]

    fl_only = [c for c in pool if _is_fl_level_name(c["level"])]
    if fl_only:
        pool = fl_only
    if len(pool) == 1:
        return pool[0]

    # Trong cùng vùng đáy sát nhau (VD 1SL thấp hơn 1FL 100mm), ưu tiên Level cao hơn nếu chênh <= 400mm;
    # nếu chênh lớn hơn (2 tầng khác nhau), lấy Level thấp hơn (tầng đáy của view)
    pool.sort(key=lambda c: c["z"])
    if (pool[-1]["z"] - pool[0]["z"]) <= mm_to_ft(400.0):
        return pool[-1]
    return pool[0]


def get_view_level_z(view, elems):
    """Ưu tiên tuyệt đối Level đang thực sự hiển thị (thấy tên/đường Level) bên trong Crop View
    của Elevation (hỗ trợ cả view thường và view Split Segment / Split Crop Region).
    """
    crop_intervals = _get_view_crop_z_intervals(view)
    crop_z_min = min([iv[0] for iv in crop_intervals]) if crop_intervals else None
    crop_z_max = max([iv[1] for iv in crop_intervals]) if crop_intervals else None
    z_tol = mm_to_ft(50.0)

    def _z_in_crop(z_val):
        if not crop_intervals:
            return True
        for z0, z1 in crop_intervals:
            if (z0 - z_tol) <= z_val <= (z1 + z_tol):
                return True
        return False

    # 1. Quét tất cả Host Level đang thực sự HIỂN THỊ trong view hiện tại
    visible_in_crop = []
    visible_any = []
    if not _is_cat_hidden_in_view(view, BuiltInCategory.OST_Levels):
        try:
            view_levels = FilteredElementCollector(doc, view.Id).OfClass(DB.Level).ToElements()
        except Exception:
            view_levels = []

        for lv in view_levels:
            try:
                if is_el_hidden_in_view(view, lv):
                    continue
                z_val = lv.Elevation
                item = {
                    "z": z_val,
                    "level": lv,
                    "has_bubble": _level_has_visible_bubble(view, lv),
                    "is_host": True,
                }
                visible_any.append(item)
                if _z_in_crop(z_val):
                    visible_in_crop.append(item)
            except Exception:
                continue

    # Ưu tiên 1A: Host Level hiển thị trong Crop View và CÓ bật tên Level (bubble)
    bubble_in_crop = [c for c in visible_in_crop if c["has_bubble"]]
    if bubble_in_crop:
        chosen = _pick_best_visible_level(bubble_in_crop, crop_z_min, crop_z_max)
        if chosen is not None:
            return chosen["z"], chosen["level"]

    # Ưu tiên 1B: Nếu Host không có Level bật tên trong Crop View, kiểm tra Linked Level nằm trong Crop View
    link_in_crop = []
    if _ACTIVE_LINK_CTXS:
        for ctx in _ACTIVE_LINK_CTXS:
            try:
                for lv in FilteredElementCollector(ctx["link_doc"]).OfClass(DB.Level).ToElements():
                    register_el_ctx(lv, ctx)
                    z_w = ctx["tf"].OfPoint(XYZ(0.0, 0.0, lv.Elevation)).Z
                    if _z_in_crop(z_w):
                        link_in_crop.append({
                            "z": z_w,
                            "level": lv,
                            "has_bubble": True,
                            "is_host": False,
                        })
            except Exception:
                continue

    if visible_in_crop:
        chosen = _pick_best_visible_level(visible_in_crop, crop_z_min, crop_z_max)
        if chosen is not None:
            return chosen["z"], chosen["level"]

    if link_in_crop:
        chosen = _pick_best_visible_level(link_in_crop, crop_z_min, crop_z_max)
        if chosen is not None:
            return chosen["z"], chosen["level"]

    # Ưu tiên 2: Level hiển thị trong view gần vùng Crop View nhất (khi đường Level nằm sát ngay dưới đáy Crop)
    if visible_any and crop_z_min is not None:
        near_below = [c for c in visible_any if c["z"] <= crop_z_min + mm_to_ft(200.0)]
        if near_below:
            chosen = max(near_below, key=lambda c: c["z"])
            return chosen["z"], chosen["level"]
        chosen = min(visible_any, key=lambda c: abs(c["z"] - crop_z_min))
        return chosen["z"], chosen["level"]

    # Fallback cuối: dùng GenLevel hoặc toàn bộ Level trong doc/link
    if view.GenLevel and eid_int(view.GenLevel.Id) > 0:
        lvl = doc.GetElement(view.GenLevel.Id)
        if isinstance(lvl, DB.Level):
            return lvl.Elevation, lvl

    level_pairs = [
        (l.Elevation, l)
        for l in FilteredElementCollector(doc).OfClass(DB.Level).ToElements()
    ]
    if not level_pairs and _ACTIVE_LINK_CTXS:
        for ctx in _ACTIVE_LINK_CTXS:
            try:
                for l in FilteredElementCollector(ctx["link_doc"]).OfClass(DB.Level).ToElements():
                    register_el_ctx(l, ctx)
                    z_w = ctx["tf"].OfPoint(XYZ(0.0, 0.0, l.Elevation)).Z
                    level_pairs.append((z_w, l))
            except Exception:
                continue
    level_pairs.sort(key=lambda item: item[0])

    if elems and level_pairs:
        uvws = []
        for w in elems:
            u_bb = get_el_bb_uv(view, w, prefer_view=True)
            if u_bb is None:
                u_bb = get_el_bb_uv(view, w, prefer_view=False)
            if u_bb is not None:
                uvws.append(u_bb)
        if uvws:
            z_min_world = min([point_from_uv(view, 0.0, u[2], 0.0).Z for u in uvws])
            candidates = [lp for lp in level_pairs if lp[0] <= z_min_world + mm_to_ft(50)]
            if candidates:
                return candidates[-1][0], candidates[-1][1]
    if level_pairs:
        return level_pairs[0][0], level_pairs[0][1]
    return 0.0, None


def get_level_reference(view, level_elem):
    if not level_elem:
        return None
    # Ưu tiên GetPlaneReference() (:0:SURFACE) chuẩn mặt phẳng Level cho Dimension trong Revit (hỗ trợ cả Link)
    try:
        if hasattr(level_elem, "GetPlaneReference"):
            r = to_host_ref(level_elem.GetPlaneReference(), level_elem)
            if is_valid_ref(r):
                return r
    except Exception:
        pass
    try:
        opt = make_geom_options(view, level_elem, compute_refs=True)
        geom = level_elem.get_Geometry(opt)
        if geom:
            for obj in geom:
                if isinstance(obj, Line) and is_valid_ref(obj.Reference):
                    r = to_host_ref(obj.Reference, level_elem)
                    if is_valid_ref(r):
                        return r
    except Exception:
        pass
    try:
        r = make_element_ref(level_elem)
        if is_valid_ref(r):
            return r
    except Exception:
        pass
    return None


def adjust_level_extent_left(view, level_elem, inner_bounds, level_z):
    u_left_target = inner_bounds["u_left"] - paper_mm_to_ft(LEVEL_LINE_EXT_PAPER_MM, view)
    u_right_target = inner_bounds["u_right"] + paper_mm_to_ft(LEVEL_LINE_EXT_RIGHT_PAPER_MM, view)

    # Xử lý toàn bộ Level của file Host đang hiển thị trong view (ưu tiên level_elem + mọi Level khác trong view)
    target_levels = []
    seen_lids = set()
    if level_elem and is_host_el(level_elem):
        target_levels.append(level_elem)
        seen_lids.add(eid_int(level_elem.Id))
    try:
        for lv in FilteredElementCollector(doc, view.Id).OfClass(DB.Level).ToElements():
            lid = eid_int(lv.Id)
            if lid not in seen_lids and not is_el_hidden_in_view(view, lv):
                seen_lids.add(lid)
                target_levels.append(lv)
    except Exception:
        pass

    r_dir = view.RightDirection.Normalize()
    for lv in target_levels:
        try:
            lv.SetDatumExtentType(DB.DatumEnds.End0, view, DatumExtentType.ViewSpecific)
            lv.SetDatumExtentType(DB.DatumEnds.End1, view, DatumExtentType.ViewSpecific)
            curves = lv.GetCurvesInView(DatumExtentType.ViewSpecific, view)
            if not curves or curves.Count == 0:
                curves = lv.GetCurvesInView(DatumExtentType.Model, view)
            if not curves or curves.Count == 0:
                continue
            c = curves[0]
            pa = c.GetEndPoint(0)
            pb = c.GetEndPoint(1)
            line_vec = pb - pa
            if line_vec.GetLength() <= 1e-6:
                continue
            line_dir = line_vec.Normalize()
            dir_u = line_dir.DotProduct(r_dir)
            if abs(dir_u) <= 1e-4:
                continue

            # Trượt 2 đầu mút CHÍNH XÁC dọc theo chính đường thẳng gốc c (giữ nguyên độ sâu W & Z -> SetCurveInView không bao giờ lỗi)
            ua, _, _ = view_coords(view, pa)
            if dir_u > 0.0:
                p_new0 = pa + line_dir * ((u_left_target - ua) / dir_u)
                p_new1 = pa + line_dir * ((u_right_target - ua) / dir_u)
            else:
                p_new0 = pa + line_dir * ((u_right_target - ua) / dir_u)
                p_new1 = pa + line_dir * ((u_left_target - ua) / dir_u)

            new_l = safe_create_line(p_new0, p_new1)
            if new_l:
                lv.SetCurveInView(DatumExtentType.ViewSpecific, view, new_l)
        except Exception:
            pass


def _is_view_split_segment(view):
    """Kiểm tra view có đang bị Split Segment (đường cắt nét đứt bẻ khúc trên mặt bằng) hoặc Split Crop Region / Crop tùy chỉnh hay không."""
    try:
        csm = view.GetCropRegionShapeManager()
        if csm is not None:
            if getattr(csm, "Split", False) or getattr(csm, "ShapeSet", False):
                return True
            if hasattr(csm, "NumberOfSplitRegions") and csm.NumberOfSplitRegions > 1:
                return True
            try:
                loops = csm.GetCropShape()
                if loops and (loops.Count > 1 or (loops.Count == 1 and loops[0].NumberOfCurves() > 4)):
                    return True
            except Exception:
                pass
    except Exception:
        pass

    try:
        if hasattr(view, "GetModelToProjectionTransforms"):
            m2p = view.GetModelToProjectionTransforms()
            if m2p is not None and m2p.Count > 1:
                return True
    except Exception:
        pass

    # Kiểm tra trực tiếp hình học đường cắt Viewer (OST_Viewers) trên FloorPlan (nét đứt xanh bẻ khúc Split Segment)
    try:
        vname = to_unicode(view.Name)
        r_dir = view.RightDirection.Normalize()
        v_dir = view.ViewDirection.Normalize()
        cu0, cu1 = None, None
        if view.CropBox:
            cb_uv = get_bb_corners_uv(view, view.CropBox)
            cu0, cu1 = cb_uv[0], cb_uv[1]
        crop_w = (cu1 - cu0) if (cu0 is not None and cu1 is not None) else 0.0

        gen_lvl_id = eid_int(view.GenLevel.Id) if (view.GenLevel and eid_int(view.GenLevel.Id) > 0) else -1
        plan_views = []
        for v in FilteredElementCollector(doc).OfClass(DB.ViewPlan).ToElements():
            if v.IsTemplate:
                continue
            if v.ViewType not in (ViewType.FloorPlan, ViewType.CeilingPlan):
                continue
            same_lvl = 0 if (v.GenLevel and eid_int(v.GenLevel.Id) == gen_lvl_id) else 1
            plan_views.append((same_lvl, v))
        plan_views.sort(key=lambda item: item[0])

        dep_viewer_ids = set()
        try:
            for did in view.GetDependentElements(DB.ElementCategoryFilter(BuiltInCategory.OST_Viewers)):
                dep_viewer_ids.add(eid_int(did))
        except Exception:
            pass

        def _collect_lines(geom, out_lines):
            if not geom:
                return
            for obj in geom:
                if isinstance(obj, Line):
                    out_lines.append(obj)
                elif isinstance(obj, DB.GeometryInstance):
                    _collect_lines(obj.GetInstanceGeometry(), out_lines)

        for _, pv in plan_views[:12]:
            try:
                viewers = FilteredElementCollector(doc, pv.Id).OfCategory(BuiltInCategory.OST_Viewers).ToElements()
            except Exception:
                continue
            matched_ves = []
            for ve in viewers:
                if (eid_int(ve.Id) in dep_viewer_ids) or (to_unicode(ve.Name) == vname):
                    matched_ves.append(ve)
            if not matched_ves:
                continue

            opt = Options()
            opt.ComputeReferences = False
            opt.IncludeNonVisibleObjects = True
            opt.View = pv

            found_any_geom = False
            for ve in matched_ves:
                lines = []
                try:
                    _collect_lines(ve.get_Geometry(opt), lines)
                except Exception:
                    continue
                if not lines:
                    continue
                found_any_geom = True

                r_segs = []
                for ln in lines:
                    if ln.Length < mm_to_ft(20.0):
                        continue
                    d = ln.Direction.Normalize()
                    mid = ln.Evaluate(0.5, True)
                    um, _, wm = view_coords(view, mid)
                    # Đoạn nối bẻ khúc chạy song song ViewDirection nằm BÊN TRONG lòng [cu0, cu1] -> chắc chắn có Split Segment
                    if abs(d.DotProduct(v_dir)) > 0.9:
                        if cu0 is not None and cu1 is not None and (cu0 + mm_to_ft(50.0)) < um < (cu1 - mm_to_ft(50.0)):
                            return True
                    elif abs(d.DotProduct(r_dir)) > 0.9:
                        r_segs.append((ln.Length, wm))

                # Kiểm tra có >= 2 đoạn cắt song song RightDirection ngắn hơn bề rộng crop và lệch độ sâu W
                if crop_w > mm_to_ft(200.0) and len(r_segs) >= 2:
                    short_ws = []
                    for slen, sw in r_segs:
                        if slen < crop_w * 0.92:
                            if not any(abs(sw - ow) <= mm_to_ft(20.0) for ow in short_ws):
                                short_ws.append(sw)
                    if len(short_ws) >= 2:
                        return True

            if found_any_geom:
                break
    except Exception:
        pass

    return False


def adjust_crop_box_top(view, inner_bounds, min_floor_z, max_ceiling_z):
    """
    Chỉnh Crop View phía trên cách độ cao trần cao nhất 3.0mm × view.Scale (300mm ở tỉ lệ 1:100), đáy dưới sàn thấp nhất 150mm.
    Dùng CropRegionShapeManager.SetCropShape thay cho gán view.CropBox để KHÔNG BAO GIỜ duỗi thẳng đường cắt nét đứt Split Segment.
    """
    try:
        cb = view.CropBox
        if not cb:
            return

        view.CropBoxActive = True
        view.CropBoxVisible = False

        csm = None
        try:
            csm = view.GetCropRegionShapeManager()
        except Exception:
            csm = None

        # Nếu view đang có Split Crop Region (chia nhiều khung crop) thì giữ nguyên
        if csm is not None:
            if getattr(csm, "Split", False) or (hasattr(csm, "NumberOfSplitRegions") and csm.NumberOfSplitRegions > 1):
                return

        v_bot_target = (min_floor_z - mm_to_ft(CROP_BOTTOM_OFFSET_MM)) - view.Origin.Z
        v_top_target = (max_ceiling_z + paper_mm_to_ft(CROP_TOP_PAPER_MM, view)) - view.Origin.Z
        u_l = inner_bounds["u_left"]
        u_r = inner_bounds["u_right"]

        # Ưu tiên dùng csm.SetCropShape(...) vì không chạm vào mặt cắt W và giữ nguyên 100% đường cắt nét đứt Split Segment
        if csm is not None and getattr(csm, "CanHaveShape", False):
            crop_loop = build_rect_loop(view, u_l, u_r, v_bot_target, v_top_target)
            if crop_loop is not None:
                try:
                    if (not hasattr(csm, "IsCropRegionShapeValid")) or csm.IsCropRegionShapeValid(crop_loop):
                        csm.SetCropShape(crop_loop)
                        return
                except Exception:
                    pass

        # Nếu phát hiện Split Segment thì tuyệt đối không gán view.CropBox (vì gán view.CropBox sẽ duỗi thẳng đường cắt)
        if _is_view_split_segment(view):
            return

        t_inv = cb.Transform.Inverse
        p_min_w = point_from_uv(view, u_l, v_bot_target, 0.0)
        p_max_w = point_from_uv(view, u_r, v_top_target, 0.0)
        p_min_l = t_inv.OfPoint(p_min_w)
        p_max_l = t_inv.OfPoint(p_max_w)

        new_crop = BoundingBoxXYZ()
        new_crop.Transform = cb.Transform
        new_crop.Min = XYZ(min(p_min_l.X, p_max_l.X), min(p_min_l.Y, p_max_l.Y), cb.Min.Z)
        new_crop.Max = XYZ(max(p_min_l.X, p_max_l.X), max(p_min_l.Y, p_max_l.Y), cb.Max.Z)
        view.CropBox = new_crop
    except Exception:
        pass


# ==============================================================================
# XÁC ĐỊNH ĐÚNG MẶT ĐÁY TRẦN BỊ ELEVATION CẮT QUA
# ==============================================================================
def extract_bottom_face_info_from_element(view, el, u_target, w_target=0.0):
    if not el:
        return None

    opt = make_geom_options(view, el, compute_refs=True)
    el_tf = get_el_tf(el)
    el_inv_tf = get_el_inv_tf(el)
    has_tf = (el_tf is not None and not el_tf.IsIdentity)

    state = {"best_info": None, "best_score": None}

    def _scan_geom(geom):
        if not geom:
            return
        for obj in geom:
            if isinstance(obj, DB.Solid) and obj.Volume > 1e-8:
                for face in obj.Faces:
                    if not isinstance(face, DB.PlanarFace):
                        continue
                    n = el_tf.OfVector(face.FaceNormal).Normalize() if has_tf else face.FaceNormal
                    if n.Z >= -0.90:
                        continue
                    fref = to_host_ref(face.Reference, el)
                    if not is_valid_ref(fref):
                        continue

                    orig_w = el_tf.OfPoint(face.Origin) if has_tf else face.Origin
                    pt_ref = point_from_uv(view, u_target, 0.0, w_target)
                    denom = n.Z
                    if abs(denom) > 1e-6:
                        z_at_pt = orig_w.Z - (
                            n.X * (pt_ref.X - orig_w.X) + n.Y * (pt_ref.Y - orig_w.Y)
                        ) / denom
                    else:
                        z_at_pt = orig_w.Z

                    pt_test_3d = XYZ(pt_ref.X, pt_ref.Y, z_at_pt)
                    pt_test_local = el_inv_tf.OfPoint(pt_test_3d) if has_tf else pt_test_3d
                    proj_res = face.Project(pt_test_local)
                    dist_to_face_uv = proj_res.Distance if proj_res else mm_to_ft(200.0)

                    _, _, fw = view_coords(view, orig_w)
                    score = abs(fw - w_target) + dist_to_face_uv
                    if state["best_score"] is None or score < state["best_score"]:
                        state["best_score"] = score
                        state["best_info"] = (z_at_pt, fref, el)

            elif isinstance(obj, DB.GeometryInstance):
                _scan_geom(obj.GetInstanceGeometry())

    try:
        _scan_geom(el.get_Geometry(opt))
    except Exception:
        pass

    return state["best_info"]


def get_host_face_ref(el, is_bottom=True):
    if el is None or not isinstance(el, DB.HostObject):
        return None
    try:
        refs = HostObjectUtils.GetBottomFaces(el) if is_bottom else HostObjectUtils.GetTopFaces(el)
        if refs and len(refs) > 0:
            href = to_host_ref(refs[0], el)
            if is_valid_ref(href):
                return href
    except Exception:
        pass
    return None


def _build_piecewise_profile(raw_items, u_left, u_right, fallback_z, prefer_highest_z=False):
    """
    Từ danh sách ứng viên (u0, u1, z, el, ref, w_score) trong [u_left, u_right],
    xây dựng dãy đoạn liên tục không chồng chéo phủ trọn [u_left, u_right].
    Nếu prefer_highest_z=True (dùng cho Sàn): tại vị trí có nhiều sàn chồng lên nhau, luôn lấy mép trên của sàn cao nhất phía trên.
    Trả về list dict: [{"u0":..., "u1":..., "z":..., "el":..., "ref":...}, ...].
    """
    if not raw_items:
        return [{"u0": u_left, "u1": u_right, "z": fallback_z, "el": None, "ref": None}]

    tol_u = mm_to_ft(5.0)
    tol_z = mm_to_ft(3.0) if prefer_highest_z else mm_to_ft(5.0)

    def _pick_best(cands):
        if prefer_highest_z:
            # Ưu tiên tuyệt đối sàn có cao độ mép trên lớn nhất (sàn phía trên cùng trong chồng sàn)
            return min(cands, key=lambda r: (-round(ft_to_mm(r["z"]), 1), r["w_score"], -(r["u1"] - r["u0"])))
        return min(cands, key=lambda r: (r["w_score"], -(r["u1"] - r["u0"])))

    # Thu thập tất cả mốc u cắt đoạn bên trong [u_left, u_right]
    xs = [u_left, u_right]
    for it in raw_items:
        a = max(it["u0"], u_left)
        b = min(it["u1"], u_right)
        if b - a > tol_u:
            xs.append(a)
            xs.append(b)
    xs.sort()
    uniq_xs = []
    for x in xs:
        if not uniq_xs or abs(x - uniq_xs[-1]) > tol_u:
            uniq_xs.append(x)
    if len(uniq_xs) < 2:
        best = _pick_best(raw_items)
        return [{"u0": u_left, "u1": u_right, "z": best["z"], "el": best["el"], "ref": best["ref"]}]

    # Với từng khoảng con [x0, x1], chọn phần tử phủ khoảng đó
    sub_segs = []
    for i in range(len(uniq_xs) - 1):
        xa, xb = uniq_xs[i], uniq_xs[i + 1]
        xm = 0.5 * (xa + xb)
        covering = [it for it in raw_items if it["u0"] - tol_u <= xm <= it["u1"] + tol_u]
        if covering:
            best = _pick_best(covering)
            sub_segs.append({
                "u0": xa, "u1": xb, "z": best["z"], "el": best["el"], "ref": best["ref"],
                "_w_score": best["w_score"], "_el_span": (xb - xa)
            })
        else:
            sub_segs.append({
                "u0": xa, "u1": xb, "z": None, "el": None, "ref": None,
                "_w_score": 1e12, "_el_span": 0.0
            })

    # Lấp các khe hở nhỏ (ví dụ vị trí tường biên / tường ngăn giữa 2 trần hoặc 2 sàn) bằng đoạn kề gần nhất
    filled = [s for s in sub_segs if s["z"] is not None]
    if not filled:
        best = _pick_best(raw_items)
        return [{"u0": u_left, "u1": u_right, "z": best["z"], "el": best["el"], "ref": best["ref"]}]

    for i, s in enumerate(sub_segs):
        if s["z"] is not None:
            continue
        left_nb = next((sub_segs[j] for j in range(i - 1, -1, -1) if sub_segs[j]["z"] is not None), None)
        right_nb = next((sub_segs[j] for j in range(i + 1, len(sub_segs)) if sub_segs[j]["z"] is not None), None)
        chosen = left_nb if left_nb is not None else right_nb
        if chosen is not None:
            s["z"] = chosen["z"]
            s["el"] = chosen["el"]
            s["ref"] = chosen["ref"]
            s["_w_score"] = chosen["_w_score"]
        else:
            s["z"] = fallback_z

    # Gộp các đoạn kề nhau có cùng cao độ z (|dz| <= 5mm), ưu tiên giữ phần tử có điểm w_score tốt hơn / rộng hơn
    merged = []
    for s in sub_segs:
        if merged and abs(s["z"] - merged[-1]["z"]) <= tol_z:
            prev = merged[-1]
            prev["u1"] = s["u1"]
            if s["el"] is not None:
                if (
                    prev["el"] is None
                    or s["_w_score"] < prev["_w_score"] - mm_to_ft(50.0)
                    or (abs(s["_w_score"] - prev["_w_score"]) <= mm_to_ft(50.0) and s["_el_span"] > prev["_el_span"])
                ):
                    prev["el"] = s["el"]
                    prev["ref"] = s["ref"]
                    prev["_w_score"] = s["_w_score"]
                    prev["_el_span"] = s["_el_span"]
        else:
            merged.append(dict(s))

    merged[0]["u0"] = u_left
    merged[-1]["u1"] = u_right
    return [{"u0": m["u0"], "u1": m["u1"], "z": m["z"], "el": m["el"], "ref": m["ref"]} for m in merged]


def get_segment_at_u(u_pos, segs):
    if not segs:
        return None
    for s in segs:
        if s["u0"] - mm_to_ft(5.0) <= u_pos <= s["u1"] + mm_to_ft(5.0):
            return s
    return min(segs, key=lambda s: abs(0.5 * (s["u0"] + s["u1"]) - u_pos))


def get_view_cut_plane_segments(view, u_left_inner, u_right_inner):
    """
    Lấy danh sách các đoạn đường cắt thực tế của Elevation view dạng [(u0, u1, w_cut), ...]
    trong phạm vi [u_left_inner, u_right_inner].
    - Elevation thường: trả về [(u_left_inner, u_right_inner, 0.0)].
    - Elevation bị Split Segment: đọc chính xác các đoạn nét cắt nối với w ≈ 0 từ OST_Viewers trên ViewPlan.
    """
    default_segs = [(u_left_inner, u_right_inner, 0.0)]
    if u_right_inner <= u_left_inner + mm_to_ft(20.0):
        return default_segs
    if not _is_view_split_segment(view):
        return default_segs

    try:
        vname = to_unicode(view.Name)
        r_dir = view.RightDirection.Normalize()
        v_dir = view.ViewDirection.Normalize()
        cu0, cu1 = None, None
        if view.CropBox:
            cb_uv = get_bb_corners_uv(view, view.CropBox)
            cu0, cu1 = cb_uv[0], cb_uv[1]

        far_clip = None
        try:
            p_fc = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_OFFSET_FAR)
            if p_fc and p_fc.HasValue:
                far_clip = p_fc.AsDouble()
        except Exception:
            far_clip = None

        gen_lvl_id = eid_int(view.GenLevel.Id) if (view.GenLevel and eid_int(view.GenLevel.Id) > 0) else -1
        plan_views = []
        for v in FilteredElementCollector(doc).OfClass(DB.ViewPlan).ToElements():
            if v.IsTemplate:
                continue
            if v.ViewType not in (ViewType.FloorPlan, ViewType.CeilingPlan):
                continue
            same_lvl = 0 if (v.GenLevel and eid_int(v.GenLevel.Id) == gen_lvl_id) else 1
            plan_views.append((same_lvl, v))
        plan_views.sort(key=lambda item: item[0])

        dep_viewer_ids = set()
        try:
            for did in view.GetDependentElements(DB.ElementCategoryFilter(BuiltInCategory.OST_Viewers)):
                dep_viewer_ids.add(eid_int(did))
        except Exception:
            pass

        def _collect_viewer_lines(geom, out_lines):
            if not geom:
                return
            for obj in geom:
                if isinstance(obj, Line):
                    out_lines.append(obj)
                elif isinstance(obj, DB.GeometryInstance):
                    _collect_viewer_lines(obj.GetInstanceGeometry(), out_lines)

        tol_join = mm_to_ft(30.0)
        for _, pv in plan_views[:12]:
            try:
                viewers = FilteredElementCollector(doc, pv.Id).OfCategory(BuiltInCategory.OST_Viewers).ToElements()
            except Exception:
                continue
            matched_ves = []
            for ve in viewers:
                if (eid_int(ve.Id) in dep_viewer_ids) or (to_unicode(ve.Name) == vname):
                    matched_ves.append(ve)
            if not matched_ves:
                continue

            opt = Options()
            opt.ComputeReferences = False
            opt.IncludeNonVisibleObjects = True
            opt.View = pv

            r_lines = []
            jog_v_lines = []
            found_any = False
            for ve in matched_ves:
                lines = []
                try:
                    _collect_viewer_lines(ve.get_Geometry(opt), lines)
                except Exception:
                    continue
                if not lines:
                    continue
                found_any = True
                for ln in lines:
                    if ln.Length < mm_to_ft(20.0):
                        continue
                    d = ln.Direction.Normalize()
                    p0 = ln.GetEndPoint(0)
                    p1 = ln.GetEndPoint(1)
                    u0, _, w0 = view_coords(view, p0)
                    u1, _, w1 = view_coords(view, p1)
                    if abs(d.DotProduct(r_dir)) > 0.9:
                        wm = 0.5 * (w0 + w1)
                        # Loại đường Far Clip ở phía sau
                        if far_clip is not None and far_clip > mm_to_ft(100.0) and abs(wm + far_clip) <= mm_to_ft(50.0):
                            continue
                        r_lines.append((min(u0, u1), max(u0, u1), wm))
                    elif abs(d.DotProduct(v_dir)) > 0.9:
                        um = 0.5 * (u0 + u1)
                        # Chỉ lấy đoạn bẻ khúc jog nằm bên trong bề rộng crop (bỏ 2 cạnh biên trái/phải crop box)
                        if cu0 is not None and cu1 is not None:
                            if not ((cu0 + mm_to_ft(30.0)) < um < (cu1 - mm_to_ft(30.0))):
                                continue
                        jog_v_lines.append((um, min(w0, w1), max(w0, w1)))

            if found_any and r_lines:
                # Truy vết thành phần liên thông của đường cắt xuất phát từ đoạn nằm tại w ≈ 0
                visited_r = set()
                queue = []
                for idx_r, seg_r in enumerate(r_lines):
                    if abs(seg_r[2]) <= tol_join:
                        visited_r.add(idx_r)
                        queue.append(idx_r)
                while queue:
                    cur_i = queue.pop(0)
                    ru0, ru1, rw = r_lines[cur_i]
                    for jum, jw0, jw1 in jog_v_lines:
                        touches_cur = (
                            (abs(jum - ru0) <= tol_join or abs(jum - ru1) <= tol_join)
                            and (abs(rw - jw0) <= tol_join or abs(rw - jw1) <= tol_join)
                        )
                        if not touches_cur:
                            continue
                        for nxt_i, nxt_r in enumerate(r_lines):
                            if nxt_i in visited_r:
                                continue
                            nu0, nu1, nw = nxt_r
                            touches_nxt = (
                                (abs(jum - nu0) <= tol_join or abs(jum - nu1) <= tol_join)
                                and (abs(nw - jw0) <= tol_join or abs(nw - jw1) <= tol_join)
                            )
                            if touches_nxt:
                                visited_r.add(nxt_i)
                                queue.append(nxt_i)

                cut_segs = []
                for idx_r in visited_r:
                    ru0, ru1, rw = r_lines[idx_r]
                    cu_a = max(ru0, u_left_inner)
                    cu_b = min(ru1, u_right_inner)
                    if cu_b - cu_a > mm_to_ft(20.0):
                        cut_segs.append((cu_a, cu_b, rw))
                if cut_segs:
                    cut_segs.sort(key=lambda item: item[0])
                    return cut_segs
                break
    except Exception:
        pass

    return default_segs


def extract_ceiling_cut_u_spans(view, ceil_el, u_left_inner, u_right_inner, z_bot, z_top, cut_planes):
    """
    Cắt trực tiếp Solid 3D của trần tại đúng đường cắt thực tế của Elevation view (cut_planes).
    Trả về:
      - list [(ua, ub, seg_w), ...] nếu trần thực sự bị cắt qua tại vị trí cắt của view.
      - [] nếu trần có Solid nhưng KHÔNG bị cắt qua tại vị trí cắt của view.
      - None nếu không trích xuất được Solid (để fallback sang kiểm tra BoundingBox).
    """
    if u_right_inner <= u_left_inner + mm_to_ft(20.0):
        return []
    opt = make_geom_options(view, ceil_el, compute_refs=False, include_non_visible=False)
    el_tf = get_el_tf(ceil_el)
    has_tf = (el_tf is not None and not el_tf.IsIdentity)
    solids = []
    try:
        geom = ceil_el.get_Geometry(opt)
        if geom:
            for obj in geom:
                if isinstance(obj, DB.Solid) and obj.Volume > 1e-8:
                    solids.append(DB.SolidUtils.CreateTransformed(obj, el_tf) if has_tf else obj)
                elif isinstance(obj, DB.GeometryInstance):
                    for sub in obj.GetInstanceGeometry():
                        if isinstance(sub, DB.Solid) and sub.Volume > 1e-8:
                            solids.append(DB.SolidUtils.CreateTransformed(sub, el_tf) if has_tf else sub)
    except Exception:
        return None

    if not solids:
        return None

    thick = z_top - z_bot
    if thick > mm_to_ft(10.0):
        z_probes = [z_bot + min(mm_to_ft(10.0), 0.35 * thick), 0.5 * (z_bot + z_top)]
    else:
        z_probes = [0.5 * (z_bot + z_top)]

    sci_opts = SolidCurveIntersectionOptions()
    all_spans = []
    for seg_u0, seg_u1, seg_w in cut_planes:
        pu0 = max(seg_u0, u_left_inner)
        pu1 = min(seg_u1, u_right_inner)
        if pu1 <= pu0 + mm_to_ft(20.0):
            continue
        seg_hits = []
        for w_off_mm in (0.0, -5.0, 5.0):
            w_p = seg_w + mm_to_ft(w_off_mm)
            for z_probe in z_probes:
                probe_line = safe_create_line(
                    point_from_uz(view, pu0, z_probe, w_p),
                    point_from_uz(view, pu1, z_probe, w_p)
                )
                if not probe_line:
                    continue
                for s in solids:
                    try:
                        res = s.IntersectWithCurve(probe_line, sci_opts)
                        if res and res.SegmentCount > 0:
                            for k in range(res.SegmentCount):
                                seg = res.GetCurveSegment(k)
                                if seg and seg.Length >= mm_to_ft(20.0):
                                    ua = view_coords(view, seg.GetEndPoint(0))[0]
                                    ub = view_coords(view, seg.GetEndPoint(1))[0]
                                    seg_hits.append((min(ua, ub), max(ua, ub), seg_w))
                    except Exception:
                        continue
                if seg_hits:
                    break
            if seg_hits:
                break
        if seg_hits:
            all_spans.extend(seg_hits)
    return all_spans


def get_ceiling_segments_in_room(view, level_z, left_b, right_b, elems):
    """
    Thu thập toàn bộ các đoạn độ cao trần (1 hoặc nhiều bậc trần) thực sự bị cắt qua tại vị trí cắt của view
    trong lòng phòng [u_left_inner, u_right_inner].
    Khi có nhiều trần chồng nhau tại vị trí cắt, ưu tiên lấy trần cao nhất (prefer_highest_z=True).
    Trả về list dict [{"u0", "u1", "z", "el", "ref"}, ...] sắp xếp từ trái sang phải.
    """
    u_left = left_b[0]
    u_left_inner = left_b[1]
    u_right_inner = right_b[0]
    u_right = right_b[1]

    ceilings = collect_cat_in_view(view, BuiltInCategory.OST_Ceilings)
    if not ceilings:
        ceilings = [
            c for c in FilteredElementCollector(doc).OfClass(DB.Ceiling).ToElements()
            if not is_el_hidden_in_view(view, c)
        ]

    cut_planes = get_view_cut_plane_segments(view, u_left_inner, u_right_inner)

    # Xác định sàn tầng trên bị cắt qua (nếu view chưa crop chặt chiều cao) để tránh nhận nhầm trần tầng trên
    min_upper_slab_top = None
    try:
        floors_chk = collect_cat_in_view(view, BuiltInCategory.OST_Floors)
        for fl in floors_chk:
            if is_el_hidden_in_view(view, fl):
                continue
            uvw_fl = get_el_bb_uv(view, fl, prefer_view=False)
            if not uvw_fl:
                continue
            fu0, fu1, fv0, fv1, fw0, fw1 = uvw_fl
            if min(fu1, u_right_inner) - max(fu0, u_left_inner) <= mm_to_ft(50.0):
                continue
            fl_z_top = point_from_uv(view, 0.0, fv1, 0.0).Z
            if fl_z_top <= level_z + mm_to_ft(2000.0):
                continue
            fl_cut = False
            for seg_u0, seg_u1, seg_w in cut_planes:
                if min(fu1, seg_u1) - max(fu0, seg_u0) > mm_to_ft(50.0):
                    if fw0 <= seg_w + mm_to_ft(20.0) and fw1 >= seg_w - mm_to_ft(20.0):
                        fl_cut = True
                        break
            if fl_cut:
                if min_upper_slab_top is None or fl_z_top < min_upper_slab_top:
                    min_upper_slab_top = fl_z_top
    except Exception:
        min_upper_slab_top = None

    cut_items = []
    near_items = []

    for c in ceilings:
        if is_el_hidden_in_view(view, c):
            continue
        uvw_c = get_el_bb_uv(view, c, prefer_view=False)
        if not uvw_c:
            continue
        cu_min, cu_max, cv_min, cv_max, cw_min, cw_max = uvw_c

        # Phải thực sự nằm trong lòng phòng [u_left_inner, u_right_inner] (bỏ qua trần phòng kế bên ngoài tường biên)
        u_overlap = min(cu_max, u_right_inner) - max(cu_min, u_left_inner)
        if u_overlap <= mm_to_ft(50.0):
            continue

        z_bot_bb = point_from_uv(view, 0.0, cv_min, 0.0).Z
        z_top_bb = point_from_uv(view, 0.0, cv_max, 0.0).Z
        if z_bot_bb <= level_z + mm_to_ft(500.0):
            continue

        # Cắt trực tiếp Solid 3D của trần tại đúng đường cắt của view (hỗ trợ cả Split Segment)
        cut_spans = extract_ceiling_cut_u_spans(
            view, c, u_left_inner, u_right_inner, z_bot_bb, z_top_bb, cut_planes
        )
        if cut_spans is None:
            # Fallback khi trần không có Solid: kiểm tra BoundingBox với cut_planes
            cut_spans = []
            for seg_u0, seg_u1, seg_w in cut_planes:
                ov_a = max(cu_min, seg_u0)
                ov_b = min(cu_max, seg_u1)
                if ov_b - ov_a > mm_to_ft(50.0):
                    if cw_min <= seg_w + mm_to_ft(20.0) and cw_max >= seg_w - mm_to_ft(20.0):
                        cut_spans.append((ov_a, ov_b, seg_w))

        ref_c = get_host_face_ref(c, is_bottom=True)
        overflow_u = max(0.0, u_left_inner - cu_min) + max(0.0, cu_max - u_right_inner)

        if cut_spans:
            for su0, su1, sw in cut_spans:
                if su1 - su0 <= mm_to_ft(50.0):
                    continue
                z_bot = z_bot_bb
                ref_span = ref_c
                u_sample = 0.5 * (su0 + su1)
                face_info = extract_bottom_face_info_from_element(view, c, u_sample, w_target=sw)
                if face_info:
                    z_bot = face_info[0]
                    if ref_span is None:
                        ref_span = face_info[1]
                w_score = overflow_u * 2.0 + abs(cw_min - sw)
                cut_items.append({
                    "u0": su0,
                    "u1": su1,
                    "z": z_bot,
                    "el": c,
                    "ref": ref_span,
                    "w_score": w_score,
                })
        else:
            # Không bị cắt tại đường cắt của view -> chỉ giữ làm fallback nếu phía trước mặt cắt (trong lòng phòng)
            max_cut_w = max([cp[2] for cp in cut_planes])
            if cw_min > max_cut_w + mm_to_ft(20.0):
                continue
            z_bot = z_bot_bb
            ref_near = ref_c
            u_sample = 0.5 * (max(cu_min, u_left_inner) + min(cu_max, u_right_inner))
            face_info = extract_bottom_face_info_from_element(view, c, u_sample, w_target=0.0)
            if face_info:
                z_bot = face_info[0]
                if ref_near is None:
                    ref_near = face_info[1]
            w_score = mm_to_ft(100000.0) + overflow_u * 2.0 + min(abs(cw_min), abs(cw_max))
            near_items.append({
                "u0": max(cu_min, u_left_inner),
                "u1": min(cu_max, u_right_inner),
                "z": z_bot,
                "el": c,
                "ref": ref_near,
                "w_score": w_score,
            })

    use_items = cut_items if cut_items else near_items
    if use_items and min_upper_slab_top is not None:
        in_story = [it for it in use_items if it["z"] <= min_upper_slab_top]
        if in_story:
            use_items = in_story

    if use_items:
        segs = _build_piecewise_profile(
            use_items, u_left_inner, u_right_inner, level_z + mm_to_ft(2400.0), prefer_highest_z=True
        )
        segs[0]["u0"] = u_left
        segs[-1]["u1"] = u_right
        return segs

    # Fallback: chiều cao tường
    fallback_z = level_z + mm_to_ft(2400.0)
    if elems:
        uvws = [get_el_bb_uv(view, w, prefer_view=True) for w in elems]
        uvws = [u for u in uvws if u]
        if uvws:
            wall_max_z = max([point_from_uv(view, 0.0, u[3], 0.0).Z for u in uvws])
            if wall_max_z > level_z + mm_to_ft(200.0):
                fallback_z = wall_max_z
    return [{"u0": u_left, "u1": u_right, "z": fallback_z, "el": None, "ref": None}]


def extract_floor_cut_u_spans(view, floor_el, u_left_inner, u_right_inner, z_bot, z_top):
    """
    Cắt trực tiếp Solid 3D của sàn tại mặt cắt Elevation (w ≈ 0) để lấy chính xác các đoạn [u0, u1]
    nơi sàn thực sự tồn tại (loại bỏ phần khoét lỗ / sàn chữ U bị BoundingBox che trùm lên sàn thấp hơn).
    """
    if u_right_inner <= u_left_inner + mm_to_ft(20.0):
        return []
    opt = make_geom_options(view, floor_el, compute_refs=False, include_non_visible=False)
    el_tf = get_el_tf(floor_el)
    has_tf = (el_tf is not None and not el_tf.IsIdentity)
    solids = []
    try:
        geom = floor_el.get_Geometry(opt)
        if geom:
            for obj in geom:
                if isinstance(obj, DB.Solid) and obj.Volume > 1e-8:
                    solids.append(DB.SolidUtils.CreateTransformed(obj, el_tf) if has_tf else obj)
                elif isinstance(obj, DB.GeometryInstance):
                    for sub in obj.GetInstanceGeometry():
                        if isinstance(sub, DB.Solid) and sub.Volume > 1e-8:
                            solids.append(DB.SolidUtils.CreateTransformed(sub, el_tf) if has_tf else sub)
    except Exception:
        return []

    if not solids:
        return []

    thick = z_top - z_bot
    if thick > mm_to_ft(10.0):
        z_probe = z_top - min(mm_to_ft(10.0), 0.35 * thick)
    else:
        z_probe = 0.5 * (z_bot + z_top)

    sci_opts = SolidCurveIntersectionOptions()
    for w_off_mm in (0.0, -25.0, -80.0, -150.0):
        w_p = mm_to_ft(w_off_mm)
        probe_line = safe_create_line(
            point_from_uz(view, u_left_inner, z_probe, w_p),
            point_from_uz(view, u_right_inner, z_probe, w_p)
        )
        if not probe_line:
            continue
        spans = []
        for s in solids:
            try:
                res = s.IntersectWithCurve(probe_line, sci_opts)
                if res and res.SegmentCount > 0:
                    for k in range(res.SegmentCount):
                        seg = res.GetCurveSegment(k)
                        if seg and seg.Length >= mm_to_ft(20.0):
                            ua = view_coords(view, seg.GetEndPoint(0))[0]
                            ub = view_coords(view, seg.GetEndPoint(1))[0]
                            spans.append((min(ua, ub), max(ua, ub)))
            except Exception:
                continue
        if spans:
            return spans
    return []


def get_floor_segments_in_room(view, level_z, left_b, right_b):
    """
    Thu thập toàn bộ các đoạn cao độ mặt sàn hoàn thiện (1 hoặc nhiều bậc sàn / sàn chồng nhau) trong phòng [u_left, u_right].
    Cắt trực tiếp Solid sàn tại mặt phẳng view (w ≈ 0) để bắt chính xác từng bậc giật cấp kể cả sàn khoét lỗ hình chữ U.
    """
    u_left = left_b[0]
    u_left_inner = left_b[1]
    u_right_inner = right_b[0]
    u_right = right_b[1]

    floors = collect_cat_in_view(view, BuiltInCategory.OST_Floors)
    if not floors:
        return [{"u0": u_left, "u1": u_right, "z": level_z, "el": None, "ref": None}]

    cut_items = []
    near_items = []
    for f in floors:
        if is_el_hidden_in_view(view, f):
            continue
        uvw_f = get_el_bb_uv(view, f, prefer_view=False)
        if not uvw_f:
            continue
        fu_min, fu_max, fv_min, fv_max, fw_min, fw_max = uvw_f
        u_overlap = min(fu_max, u_right_inner) - max(fu_min, u_left_inner)
        if u_overlap <= mm_to_ft(50.0):
            continue
        if fw_min > mm_to_ft(20.0):
            continue

        z_bot = point_from_uv(view, 0.0, fv_min, 0.0).Z
        z_top = point_from_uv(view, 0.0, fv_max, 0.0).Z
        # Chỉ nhận sàn thuộc tầng hiện tại (trong phạm vi ±1,500mm quanh level_z)
        if abs(z_top - level_z) > mm_to_ft(1500.0):
            continue

        ref_f = get_host_face_ref(f, is_bottom=False)
        is_cut = (fw_min <= mm_to_ft(20.0) and fw_max >= -mm_to_ft(200.0))
        overflow_u = max(0.0, u_left_inner - fu_min) + max(0.0, fu_max - u_right_inner)
        w_score = (
            (overflow_u * 2.0 + abs(fw_min))
            if is_cut
            else (mm_to_ft(100000.0) + overflow_u * 2.0 + min(abs(fw_min), abs(fw_max)))
        )

        # Lấy các đoạn [u0, u1] thực sự bị cắt qua trên Solid 3D của sàn (tránh BoundingBox sàn chữ U trùm lên ô khoét)
        u_spans = extract_floor_cut_u_spans(view, f, u_left_inner, u_right_inner, z_bot, z_top) if is_cut else []
        if not u_spans:
            u_spans = [(max(fu_min, u_left_inner), min(fu_max, u_right_inner))]

        for su0, su1 in u_spans:
            entry = {
                "u0": su0,
                "u1": su1,
                "z": z_top,
                "el": f,
                "ref": ref_f,
                "w_score": w_score,
            }
            if is_cut:
                cut_items.append(entry)
            else:
                near_items.append(entry)

    use_items = cut_items if cut_items else near_items
    if not use_items:
        return [{"u0": u_left, "u1": u_right, "z": level_z, "el": None, "ref": None}]

    segs = _build_piecewise_profile(use_items, u_left_inner, u_right_inner, level_z, prefer_highest_z=True)
    segs[0]["u0"] = u_left
    segs[-1]["u1"] = u_right
    return segs


def get_ceiling_at_elevation_location(view, level_z, left_b, right_b, elems):
    segs = get_ceiling_segments_in_room(view, level_z, left_b, right_b, elems)
    s0 = segs[0]
    return s0["z"], s0["el"], s0["ref"]


# ==============================================================================
# XÁC ĐỊNH TƯỜNG / PART BỊ VIEW CẮT NGANG QUA VÀ GẦN BIÊN CROP VIEW NHẤT
# ==============================================================================
def get_element_orientation_and_bounds(view, el):
    uvw_mod = get_el_bb_uv(view, el, prefer_view=False)
    if not uvw_mod:
        return None, False
    uvw_view = get_el_bb_uv(view, el, prefer_view=True) if is_host_el(el) else uvw_mod
    if not uvw_view:
        uvw_view = uvw_mod

    u_min, u_max, v_min, v_max, w_min, w_max = uvw_mod
    vu_min, vu_max, vv_min, vv_max, _, _ = uvw_view

    if view.CropBoxActive and view.CropBox:
        c_umin, c_umax, c_vmin, c_vmax, _, _ = get_bb_corners_uv(view, view.CropBox)
        if vu_max < c_umin - mm_to_ft(50) or vu_min > c_umax + mm_to_ft(50):
            return None, False
        if vv_max < c_vmin - mm_to_ft(200) or vv_min > c_vmax + mm_to_ft(200):
            return None, False

    width_u = u_max - u_min
    depth_w = w_max - w_min
    height_v = v_max - v_min

    if height_v <= mm_to_ft(50):
        return None, False

    is_perp_to_view = False
    if isinstance(el, DB.Wall) and isinstance(el.Location, DB.LocationCurve):
        c = el.Location.Curve
        if isinstance(c, DB.Line):
            el_tf = get_el_tf(el)
            dir_vec = el_tf.OfVector(c.Direction).Normalize() if (el_tf and not el_tf.IsIdentity) else c.Direction.Normalize()
            if abs(dir_vec.DotProduct(view.ViewDirection)) > 0.7:
                is_perp_to_view = True
            else:
                return None, False
    else:
        if depth_w > width_u and width_u <= mm_to_ft(600):
            is_perp_to_view = True

    if not is_perp_to_view:
        return None, False

    tol_w = doc.Application.ShortCurveTolerance * 4.0
    is_cut_by_view = (w_min <= tol_w) and (w_max >= -tol_w)

    return (vu_min, vu_max, vv_min, vv_max, w_min, w_max), is_cut_by_view


def is_room_sep_el(el):
    if el is None:
        return False
    try:
        cat = el.Category
        if cat and eid_int(cat.Id) == int(BuiltInCategory.OST_RoomSeparationLines):
            return True
    except Exception:
        pass
    return False


def collect_cut_room_separators(view):
    """
    Thu thập các đường Room Separation Line (OST_RoomSeparationLines, cả Host & Link)
    vuông góc mặt cắt và thực sự bị đường cắt của Elevation view cắt qua (hỗ trợ cả Split Segment).
    Trả về (cut_rs_items, perp_rs_items) dạng [(el, uvw), ...].
    """
    rs_elems = []
    try:
        for e in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_RoomSeparationLines).WhereElementIsNotElementType().ToElements():
            try:
                if e.IsHidden(view):
                    continue
            except Exception:
                pass
            rs_elems.append(e)
    except Exception:
        pass

    if _ACTIVE_LINK_CTXS:
        for ctx in _ACTIVE_LINK_CTXS:
            try:
                for e in FilteredElementCollector(ctx["link_doc"]).OfCategory(BuiltInCategory.OST_RoomSeparationLines).WhereElementIsNotElementType().ToElements():
                    register_el_ctx(e, ctx)
                    rs_elems.append(e)
            except Exception:
                continue

    if not rs_elems:
        return [], []

    crop_uv = None
    if view.CropBoxActive and view.CropBox:
        crop_uv = get_bb_corners_uv(view, view.CropBox)
    if crop_uv is not None:
        c_umin, c_umax, c_vmin, c_vmax, _, _ = crop_uv
        cut_planes = get_view_cut_plane_segments(view, c_umin - mm_to_ft(200.0), c_umax + mm_to_ft(200.0))
    else:
        c_umin, c_umax, c_vmin, c_vmax = None, None, None, None
        cut_planes = [(-1e6, 1e6, 0.0)]

    gen_lvl_z = None
    try:
        if view.GenLevel and eid_int(view.GenLevel.Id) > 0:
            lvl_obj = doc.GetElement(view.GenLevel.Id)
            if isinstance(lvl_obj, DB.Level):
                gen_lvl_z = lvl_obj.Elevation
    except Exception:
        gen_lvl_z = None

    v_dir = view.ViewDirection.Normalize()
    cut_rs_items = []
    perp_rs_items = []

    for rs in rs_elems:
        crv = None
        try:
            if hasattr(rs, "GeometryCurve") and rs.GeometryCurve is not None:
                crv = rs.GeometryCurve
            elif isinstance(rs.Location, DB.LocationCurve):
                crv = rs.Location.Curve
        except Exception:
            crv = None
        if not isinstance(crv, DB.Line):
            continue

        el_tf = get_el_tf(rs)
        has_tf = (el_tf is not None and not el_tf.IsIdentity)
        p0 = el_tf.OfPoint(crv.GetEndPoint(0)) if has_tf else crv.GetEndPoint(0)
        p1 = el_tf.OfPoint(crv.GetEndPoint(1)) if has_tf else crv.GetEndPoint(1)

        d_xy = XYZ(p1.X - p0.X, p1.Y - p0.Y, 0.0)
        if d_xy.GetLength() < mm_to_ft(20.0):
            continue
        d_xy = d_xy.Normalize()
        if abs(d_xy.DotProduct(v_dir)) <= 0.7:
            continue

        z_rs = 0.5 * (p0.Z + p1.Z)
        v_rs = view_coords(view, XYZ(0.0, 0.0, z_rs))[1]
        if gen_lvl_z is not None and abs(z_rs - gen_lvl_z) > mm_to_ft(1500.0):
            continue
        if crop_uv is not None:
            if v_rs < c_vmin - mm_to_ft(500.0) or v_rs > c_vmax + mm_to_ft(500.0):
                continue

        u0, _, w0 = view_coords(view, p0)
        u1, _, w1 = view_coords(view, p1)
        u_min_rs, u_max_rs = min(u0, u1), max(u0, u1)
        w_min_rs, w_max_rs = min(w0, w1), max(w0, w1)

        if crop_uv is not None:
            if u_max_rs < c_umin - mm_to_ft(200.0) or u_min_rs > c_umax + mm_to_ft(200.0):
                continue

        matched_cut = False
        for seg_u0, seg_u1, seg_w in cut_planes:
            if w_min_rs <= seg_w + mm_to_ft(20.0) and w_max_rs >= seg_w - mm_to_ft(20.0):
                if abs(w1 - w0) > 1e-6:
                    t = (seg_w - w0) / (w1 - w0)
                    t = max(0.0, min(1.0, t))
                    u_cut = u0 + t * (u1 - u0)
                else:
                    u_cut = 0.5 * (u0 + u1)
                if seg_u0 - mm_to_ft(200.0) <= u_cut <= seg_u1 + mm_to_ft(200.0):
                    uvw = (u_cut, u_cut, v_rs, v_rs + mm_to_ft(2400.0), w_min_rs, w_max_rs)
                    cut_rs_items.append((rs, uvw))
                    matched_cut = True
                    break

        if not matched_cut:
            max_cut_w = max([cp[2] for cp in cut_planes])
            if w_min_rs <= max_cut_w + mm_to_ft(20.0):
                u_mid = 0.5 * (u0 + u1)
                uvw = (u_mid, u_mid, v_rs, v_rs + mm_to_ft(2400.0), w_min_rs, w_max_rs)
                perp_rs_items.append((rs, uvw))

    return cut_rs_items, perp_rs_items


def step1_find_cut_walls_and_parts(view):
    walls_in_view = [
        e for e in collect_cat_in_view(view, BuiltInCategory.OST_Walls)
        if isinstance(e, DB.Wall)
    ]
    parts_in_view = [
        e for e in collect_cat_in_view(view, BuiltInCategory.OST_Parts)
        if isinstance(e, DB.Part)
    ]

    all_elems = walls_in_view + parts_in_view
    cut_basic_tall = []
    cut_wall_items = []
    perp_items = []

    for el in all_elems:
        uvw, is_cut = get_element_orientation_and_bounds(view, el)
        if uvw is None:
            continue
        is_cw = False
        if isinstance(el, DB.Wall):
            try:
                if el.CurtainGrid is not None or (el.WallType and el.WallType.Kind == WallKind.Curtain):
                    is_cw = True
            except Exception:
                pass
        if is_cw:
            continue
        perp_items.append((el, uvw))
        if is_cut:
            cut_wall_items.append((el, uvw))
            if (uvw[3] - uvw[2]) >= mm_to_ft(1000.0):
                cut_basic_tall.append((el, uvw))

    primary_walls = cut_basic_tall if cut_basic_tall else cut_wall_items
    cut_rs_items, perp_rs_items = collect_cut_room_separators(view)

    # Loại bỏ Room Separator nằm trùng lên tường/Part cắt thực (trong phạm vi 150mm) để luôn ưu tiên tường thực
    filtered_cut_rs = []
    for rs_el, rs_uvw in cut_rs_items:
        u_rs = rs_uvw[0]
        overlaps_wall = False
        for _, w_uvw in primary_walls:
            if w_uvw[0] - mm_to_ft(150.0) <= u_rs <= w_uvw[1] + mm_to_ft(150.0):
                overlaps_wall = True
                break
        if not overlaps_wall:
            filtered_cut_rs.append((rs_el, rs_uvw))

    combined_cut = primary_walls + filtered_cut_rs
    if len(combined_cut) >= 2:
        cut_items = combined_cut
    else:
        filtered_perp_rs = []
        for rs_el, rs_uvw in perp_rs_items:
            u_rs = rs_uvw[0]
            overlaps_wall = False
            for _, w_uvw in perp_items:
                if w_uvw[0] - mm_to_ft(150.0) <= u_rs <= w_uvw[1] + mm_to_ft(150.0):
                    overlaps_wall = True
                    break
            if not overlaps_wall:
                filtered_perp_rs.append((rs_el, rs_uvw))
        cut_items = perp_items + filtered_cut_rs + filtered_perp_rs

    return cut_items, len(walls_in_view), len(parts_in_view)


def step2_find_two_outer_cut_walls_near_crop(view, cut_items):
    crop = view.CropBox if view.CropBoxActive else None
    if crop:
        c_u_min, c_u_max, _, _, _, _ = get_bb_corners_uv(view, crop)
        left_el, left_uvw = min(
            cut_items,
            key=lambda x: (abs(x[1][0] - c_u_min) + (mm_to_ft(50.0) if is_room_sep_el(x[0]) else 0.0))
        )
        right_el, right_uvw = min(
            cut_items,
            key=lambda x: (abs(x[1][1] - c_u_max) + (mm_to_ft(50.0) if is_room_sep_el(x[0]) else 0.0))
        )

        if left_uvw[0] >= right_uvw[1] - mm_to_ft(20):
            left_el, left_uvw = min(cut_items, key=lambda x: x[1][0])
            right_el, right_uvw = max(cut_items, key=lambda x: x[1][1])
    else:
        left_el, left_uvw = min(cut_items, key=lambda x: x[1][0])
        right_el, right_uvw = max(cut_items, key=lambda x: x[1][1])

    left_b = (
        left_uvw[0],
        left_uvw[1],
        0.5 * (left_uvw[0] + left_uvw[1]),
        point_from_uv(view, 0.5 * (left_uvw[0] + left_uvw[1]), 0.5 * (left_uvw[2] + left_uvw[3]), 0.0),
        view.RightDirection
    )
    right_b = (
        right_uvw[0],
        right_uvw[1],
        0.5 * (right_uvw[0] + right_uvw[1]),
        point_from_uv(view, 0.5 * (right_uvw[0] + right_uvw[1]), 0.5 * (right_uvw[2] + right_uvw[3]), 0.0),
        view.RightDirection
    )
    return left_el, left_b, right_el, right_b


def build_rect_loop(view, u_min, u_max, v_min, v_max):
    if u_max <= u_min + mm_to_ft(50) or v_max <= v_min + mm_to_ft(50):
        return None

    p_bl = point_from_uv(view, u_min, v_min, 0.0)
    p_br = point_from_uv(view, u_max, v_min, 0.0)
    p_tr = point_from_uv(view, u_max, v_max, 0.0)
    p_tl = point_from_uv(view, u_min, v_max, 0.0)

    l_bottom = safe_create_line(p_bl, p_br)
    l_right = safe_create_line(p_br, p_tr)
    l_top = safe_create_line(p_tr, p_tl)
    l_left = safe_create_line(p_tl, p_bl)

    if not (l_bottom and l_right and l_top and l_left):
        return None

    loop = CurveLoop()
    loop.Append(l_bottom)
    loop.Append(l_right)
    loop.Append(l_top)
    loop.Append(l_left)
    return loop


def build_stepped_inner_loop(view, u_left, u_right, floor_segs, ceiling_segs):
    """Tạo vòng kín Masking Region bên trong: đáy bám nhiều bậc sàn, mép trên phẳng ngang theo trần cao nhất bị cắt qua."""
    if u_right <= u_left + mm_to_ft(50.0):
        return None
    if not floor_segs or not ceiling_segs:
        return None

    pts_uv = []
    # 1. Cạnh đáy đi từ trái sang phải theo từng đoạn sàn
    for idx, fs in enumerate(floor_segs):
        v_f = fs["z"] - view.Origin.Z
        u0 = u_left if idx == 0 else fs["u0"]
        u1 = u_right if idx == len(floor_segs) - 1 else fs["u1"]
        pts_uv.append((u0, v_f))
        pts_uv.append((u1, v_f))

    # 2. Mép trên Masking Region phẳng ngang trùng với độ cao trần cao nhất được cắt qua tại vị trí cắt của view
    max_ceil_z = max([cs["z"] for cs in ceiling_segs])
    v_c = max_ceil_z - view.Origin.Z
    pts_uv.append((u_right, v_c))
    pts_uv.append((u_left, v_c))

    # Lọc các điểm trùng liên tiếp hoặc thẳng hàng thừa
    min_d = doc.Application.ShortCurveTolerance * 4.0
    clean_pts = []
    for pt in pts_uv:
        if not clean_pts:
            clean_pts.append(pt)
            continue
        pu, pv = clean_pts[-1]
        if abs(pt[0] - pu) <= min_d and abs(pt[1] - pv) <= min_d:
            continue
        clean_pts.append(pt)

    while len(clean_pts) > 2:
        if abs(clean_pts[0][0] - clean_pts[-1][0]) <= min_d and abs(clean_pts[0][1] - clean_pts[-1][1]) <= min_d:
            clean_pts.pop()
        else:
            break

    # Xóa điểm giữa nằm thẳng hàng (cùng u hoặc cùng v)
    simplified = []
    n = len(clean_pts)
    for i in range(n):
        p_prev = clean_pts[(i - 1) % n]
        p_curr = clean_pts[i]
        p_next = clean_pts[(i + 1) % n]
        same_u = abs(p_prev[0] - p_curr[0]) <= min_d and abs(p_curr[0] - p_next[0]) <= min_d
        same_v = abs(p_prev[1] - p_curr[1]) <= min_d and abs(p_curr[1] - p_next[1]) <= min_d
        if not (same_u or same_v):
            simplified.append(p_curr)

    if len(simplified) < 4:
        return None

    loop = CurveLoop()
    m = len(simplified)
    for i in range(m):
        a = simplified[i]
        b = simplified[(i + 1) % m]
        p1 = point_from_uv(view, a[0], a[1], 0.0)
        p2 = point_from_uv(view, b[0], b[1], 0.0)
        ln = safe_create_line(p1, p2)
        if not ln:
            return None
        loop.Append(ln)
    return loop


def step3_4_5_build_inner_and_outer_loops(view, left_b, right_b, level_z, floor_segs, ceiling_segs):
    u1 = left_b[0]
    u2 = right_b[1]
    max_ceil_z = max([cs["z"] for cs in ceiling_segs])

    # Mép dưới Masking Region trùng với Level (không giật cấp theo sàn), mép trên trùng với trần cao nhất bị cắt qua
    _, v4, _ = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, level_z))
    _, v3, _ = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, max_ceil_z))

    inner_loop = build_rect_loop(view, u1, u2, v4, v3)
    if not inner_loop:
        return None

    pad = mm_to_ft(OUTER_OFFSET_MM)
    top_pad = max(pad, paper_mm_to_ft(CROP_TOP_PAPER_MM, view) + mm_to_ft(200.0))
    u_out_min = u1 - pad
    u_out_max = u2 + pad
    v_out_min = v4 - pad
    v_out_max = v3 + top_pad

    outer_loop = build_rect_loop(view, u_out_min, u_out_max, v_out_min, v_out_max)

    inner_bounds = {
        "u_left": u1,
        "u_right": u2,
        "v_bottom": v4,
        "v_top": v3,
        "origin": view.Origin,
    }
    outer_bounds = {
        "u_left": u_out_min,
        "u_right": u_out_max,
        "v_bottom": v_out_min,
        "v_top": v_out_max,
    }
    return inner_loop, outer_loop, inner_bounds, outer_bounds


# ==============================================================================
# TẠO MASKING REGION 2 BIÊN DẠNG, LINE STYLE MẶC ĐỊNH 0-3 (HỖ TRỢ <Invisible lines> PHÍA ROOM SEPARATOR)
# ==============================================================================
class _SilentSketchFailures(DB.IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        try:
            for fm in failuresAccessor.GetFailureMessages():
                if fm.GetSeverity() == DB.FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(fm)
        except Exception:
            pass
        return DB.FailureProcessingResult.Continue


def build_planar_rect_loop_in_view(view, u_min, u_max, v_min, v_max, reverse=False, ref_origin=None):
    """Dựng vòng chữ nhật phẳng tuyệt đối trên mặt phẳng detail sketch plane hiện hành của view."""
    if u_max <= u_min + mm_to_ft(20.0) or v_max <= v_min + mm_to_ft(20.0):
        return None

    try:
        n_dir = view.ViewDirection.Normalize()
        r_raw = view.RightDirection
        r_proj = r_raw - n_dir * r_raw.DotProduct(n_dir)
        if r_proj.GetLength() <= 1e-9:
            return None
        r_dir = r_proj.Normalize()
        u_dir = n_dir.CrossProduct(r_dir)
        if u_dir.GetLength() <= 1e-9:
            return None
        u_dir = u_dir.Normalize()
        if u_dir.DotProduct(view.UpDirection) < 0.0:
            u_dir = -u_dir

        plane_orig = view.Origin
        try:
            sp = view.SketchPlane
            if sp is not None:
                pl = sp.GetPlane()
                if pl is not None and abs(pl.Normal.DotProduct(n_dir)) > 0.9999:
                    plane_orig = pl.Origin
        except Exception:
            pass

        base_orig = ref_origin if ref_origin is not None else view.Origin
        orig = base_orig - n_dir * (base_orig - plane_orig).DotProduct(n_dir)
    except Exception:
        return build_rect_loop(view, u_min, u_max, v_min, v_max)

    def _pt(u, v):
        return orig + r_dir * u + u_dir * v

    p_bl = _pt(u_min, v_min)
    p_br = _pt(u_max, v_min)
    p_tr = _pt(u_max, v_max)
    p_tl = _pt(u_min, v_max)

    if reverse:
        corners = (p_bl, p_tl, p_tr, p_br)
    else:
        corners = (p_bl, p_br, p_tr, p_tl)

    loop = CurveLoop()
    for i in range(4):
        ln = safe_create_line(corners[i], corners[(i + 1) % 4])
        if ln is None:
            return None
        loop.Append(ln)
    if loop.IsOpen():
        return None
    return loop


def create_masking_region_with_two_loops(
    view, inner_loop, outer_loop, mask_line_style, inner_bounds=None, outer_bounds=None
):
    candidate_pairs = []

    # Ưu tiên dựng lại 2 vòng phẳng tuyệt đối trên mặt phẳng view SAU khi đã chỉnh CropBox & Regenerate
    if inner_bounds is not None and outer_bounds is not None:
        in_u0 = float(inner_bounds["u_left"])
        in_u1 = float(inner_bounds["u_right"])
        in_v0 = float(inner_bounds["v_bottom"])
        in_v1 = float(inner_bounds["v_top"])

        min_margin = mm_to_ft(50.0)
        out_u0 = min(float(outer_bounds["u_left"]), in_u0 - min_margin)
        out_u1 = max(float(outer_bounds["u_right"]), in_u1 + min_margin)
        out_v0 = min(float(outer_bounds["v_bottom"]), in_v0 - min_margin)
        out_v1 = max(float(outer_bounds["v_top"]), in_v1 + min_margin)

        ref_orig = inner_bounds.get("origin")
        out_ccw = build_planar_rect_loop_in_view(view, out_u0, out_u1, out_v0, out_v1, reverse=False, ref_origin=ref_orig)
        in_cw = build_planar_rect_loop_in_view(view, in_u0, in_u1, in_v0, in_v1, reverse=True, ref_origin=ref_orig)
        in_ccw = build_planar_rect_loop_in_view(view, in_u0, in_u1, in_v0, in_v1, reverse=False, ref_origin=ref_orig)

        if out_ccw is not None and in_cw is not None:
            candidate_pairs.append((out_ccw, in_cw))
        if out_ccw is not None and in_ccw is not None:
            candidate_pairs.append((out_ccw, in_ccw))

    if outer_loop is not None and inner_loop is not None:
        candidate_pairs.append((outer_loop, inner_loop))

    if not candidate_pairs:
        return None

    region = None
    last_err = None

    for out_l, in_l in candidate_pairs:
        loops = List[CurveLoop]()
        loops.Add(out_l)
        loops.Add(in_l)

        if hasattr(FilledRegion, "CreateMaskingRegion"):
            try:
                region = FilledRegion.CreateMaskingRegion(doc, view.Id, loops)
                if region is not None:
                    break
            except Exception as ex:
                last_err = ex

        fr_type = get_filled_region_type(FILLED_REGION_FALLBACK_TYPE)
        if fr_type is not None:
            try:
                region = FilledRegion.Create(doc, fr_type.Id, view.Id, loops)
                if region is not None:
                    break
            except Exception as ex:
                last_err = ex

    if region is None:
        output.print_md(
            u"- **{}**: Không tạo được Masking Region ({}).".format(
                to_unicode(view.Name), to_unicode(last_err)
            )
        )
        return None

    if mask_line_style is not None:
        try:
            region.SetLineStyleId(mask_line_style.Id)
        except Exception:
            pass
    return region


def _set_curve_el_linestyle(ce, style_obj):
    try:
        ce.LineStyle = style_obj
        return True
    except Exception:
        pass
    try:
        p = ce.get_Parameter(BuiltInParameter.BUILDING_CURVE_GSTYLE)
        if p and not p.IsReadOnly:
            p.Set(style_obj.Id)
            return True
    except Exception:
        pass
    return False


def apply_invisible_edges_to_masking_region(view, region, invisible_us, v_bottom, v_top, invisible_style, centerline_ids=None):
    """
    Đổi LineStyle của cạnh đứng phía Room Separator trên vòng trong của Masking Region sang <Invisible lines>.
    Chạy sau khi đóng Transaction chính (nằm trong cùng TransactionGroup) để hỗ trợ SketchEditScope (Revit 2022+).
    """
    if region is None or not region.IsValidObject or not invisible_us or invisible_style is None:
        return

    sketch_id = None
    try:
        if hasattr(region, "SketchId") and region.SketchId and eid_int(region.SketchId) > 0:
            sketch_id = region.SketchId
    except Exception:
        sketch_id = None
    if sketch_id is None:
        try:
            s_ids = region.GetDependentElements(DB.ElementClassFilter(DB.Sketch))
            if s_ids:
                for sid in s_ids:
                    sketch_id = sid
                    break
        except Exception:
            pass

    curve_ids = []
    seen_cids = set()
    if sketch_id is not None:
        try:
            sk = doc.GetElement(sketch_id)
            if sk is not None and hasattr(sk, "GetAllElements"):
                for cid in sk.GetAllElements():
                    el_c = doc.GetElement(cid)
                    if isinstance(el_c, DB.CurveElement) and eid_int(cid) not in seen_cids:
                        seen_cids.add(eid_int(cid))
                        curve_ids.append(cid)
        except Exception:
            pass
    try:
        dep_cids = region.GetDependentElements(DB.ElementClassFilter(DB.CurveElement))
        if dep_cids:
            for cid in dep_cids:
                if eid_int(cid) not in seen_cids:
                    seen_cids.add(eid_int(cid))
                    curve_ids.append(cid)
    except Exception:
        pass

    tol_u = mm_to_ft(20.0)
    tol_v = mm_to_ft(30.0)
    target_cids = []
    for cid in curve_ids:
        ce = doc.GetElement(cid)
        if not isinstance(ce, DB.CurveElement):
            continue
        crv = None
        try:
            crv = ce.GeometryCurve
        except Exception:
            crv = None
        if crv is None:
            continue
        p0 = crv.GetEndPoint(0)
        p1 = crv.GetEndPoint(1)
        u0, v0, _ = view_coords(view, p0)
        u1, v1, _ = view_coords(view, p1)
        # Chỉ lấy cạnh đứng thuộc vòng trong (trùng U với Room Separator và cao độ nằm trong [v_bottom, v_top])
        if abs(u0 - u1) > tol_u or abs(v1 - v0) <= mm_to_ft(50.0):
            continue
        if min(v0, v1) < v_bottom - tol_v or max(v0, v1) > v_top + tol_v:
            continue
        um_e = 0.5 * (u0 + u1)
        for tu in invisible_us:
            if abs(um_e - tu) <= tol_u:
                target_cids.append(cid)
                break

    if not target_cids:
        return

    updated = False
    if hasattr(DB, "SketchEditScope") and sketch_id is not None:
        ses = None
        try:
            ses = DB.SketchEditScope(doc, u"Ẩn cạnh Room Separator trên Masking Region")
            can_edit = True
            if hasattr(ses, "IsSketchEditingSupported"):
                can_edit = ses.IsSketchEditingSupported(sketch_id)
            if can_edit:
                ses.Start(sketch_id)
                tx = DB.Transaction(doc, u"Đặt <Invisible lines> cho cạnh Room Separator")
                tx.Start()
                try:
                    for cid in target_cids:
                        ce = doc.GetElement(cid)
                        if isinstance(ce, DB.CurveElement):
                            if _set_curve_el_linestyle(ce, invisible_style):
                                updated = True
                    tx.Commit()
                except Exception:
                    if tx.HasStarted():
                        tx.RollBack()
                    raise
                ses.Commit(_SilentSketchFailures())
        except Exception:
            try:
                if ses is not None and ses.IsActive:
                    ses.Cancel()
            except Exception:
                pass

    if not updated:
        tx = DB.Transaction(doc, u"Đặt <Invisible lines> cho cạnh Room Separator")
        tx.Start()
        try:
            for cid in target_cids:
                ce = doc.GetElement(cid)
                if isinstance(ce, DB.CurveElement):
                    _set_curve_el_linestyle(ce, invisible_style)
            tx.Commit()
        except Exception:
            if tx.HasStarted():
                tx.RollBack()

    # Đảm bảo đường 1TS02-1 luôn nằm trên cùng sau khi chỉnh Sketch của Masking Region
    if centerline_ids is not None and centerline_ids.Count > 0:
        tx_ord = DB.Transaction(doc, u"Đưa 1TS02-1 lên trên cùng")
        tx_ord.Start()
        try:
            DetailElementOrderUtils.BringToFront(doc, view, centerline_ids)
            tx_ord.Commit()
        except Exception:
            if tx_ord.HasStarted():
                tx_ord.RollBack()


# ==============================================================================
# TÍNH ĐÚNG LOCATION LINE CORE CENTERLINE CỦA TƯỜNG
# ==============================================================================
def get_exterior_to_interior_vector(wall):
    el_tf = get_el_tf(wall)
    has_tf = (el_tf is not None and not el_tf.IsIdentity)
    ext_normal = None
    try:
        ext_refs = HostObjectUtils.GetSideFaces(wall, ShellLayerType.Exterior)
        if ext_refs and len(ext_refs) > 0:
            geom_obj = wall.GetGeometryObjectFromReference(ext_refs[0])
            if isinstance(geom_obj, DB.PlanarFace):
                n = el_tf.OfVector(geom_obj.FaceNormal) if has_tf else geom_obj.FaceNormal
                ext_normal = XYZ(n.X, n.Y, 0.0)
                if ext_normal.GetLength() > 1e-9:
                    ext_normal = ext_normal.Normalize()
    except Exception:
        ext_normal = None

    if not ext_normal or ext_normal.GetLength() <= 1e-9:
        ori = el_tf.OfVector(wall.Orientation) if has_tf else wall.Orientation
        ext_normal = XYZ(ori.X, ori.Y, 0.0)
        if wall.Flipped:
            ext_normal = -ext_normal
        if ext_normal.GetLength() > 1e-9:
            ext_normal = ext_normal.Normalize()
        elif isinstance(wall.Location, DB.LocationCurve) and isinstance(wall.Location.Curve, DB.Line):
            d = el_tf.OfVector(wall.Location.Curve.Direction) if has_tf else wall.Location.Curve.Direction
            ext_normal = XYZ(-d.Y, d.X, 0.0).Normalize()
            if wall.Flipped:
                ext_normal = -ext_normal
        else:
            return XYZ(1.0, 0.0, 0.0)

    ext_to_int = -ext_normal
    return XYZ(ext_to_int.X, ext_to_int.Y, 0.0).Normalize()


def get_core_centerline_u(view, elem, fallback_u):
    """Tính tọa độ U trùng chính xác với Location Line: Core Centerline của tường (hỗ trợ cả Host & Link)."""
    if not isinstance(elem, DB.Wall) or not isinstance(elem.Location, DB.LocationCurve):
        return fallback_u

    curve = elem.Location.Curve
    if not isinstance(curve, DB.Line):
        return fallback_u

    el_tf = get_el_tf(elem)
    mid_pt = curve.Evaluate(0.5, True)
    if el_tf is not None and not el_tf.IsIdentity:
        mid_pt = el_tf.OfPoint(mid_pt)
    # Vị trí trung tâm hình học tổng của tường lấy từ Location.Curve (Wall Centerline)
    u_wall_mid, _, _ = view_coords(view, mid_pt)

    wall_type = elem.WallType
    if not wall_type:
        return u_wall_mid

    cs = wall_type.GetCompoundStructure()
    if not cs:
        return u_wall_mid

    layers = list(cs.GetLayers())
    if not layers:
        return u_wall_mid

    total_thick = sum(lyr.Width for lyr in layers if lyr.Width > 0)
    if total_thick <= 0:
        return u_wall_mid

    # Ưu tiên đúng Core Boundaries của Revit (GetFirstCoreLayerIndex .. GetLastCoreLayerIndex)
    first_c = -1
    last_c = -1
    try:
        fc = cs.GetFirstCoreLayerIndex()
        lc = cs.GetLastCoreLayerIndex()
        if 0 <= fc <= lc < len(layers):
            core_w = sum(layers[i].Width for i in range(fc, lc + 1))
            if core_w > 1e-9:
                first_c, last_c = fc, lc
    except Exception:
        pass

    if first_c < 0:
        struct_indices = [
            idx for idx, lyr in enumerate(layers)
            if lyr.Function == MaterialFunctionAssignment.Structure and lyr.Width > 0
        ]
        if not struct_indices:
            return u_wall_mid
        first_c = struct_indices[0]
        last_c = struct_indices[-1]

    pos_start = sum(layers[i].Width for i in range(0, first_c))
    pos_end = sum(layers[i].Width for i in range(0, last_c + 1))
    core_mid_from_ext = 0.5 * (pos_start + pos_end)
    signed_dist_ext_to_int = core_mid_from_ext - 0.5 * total_thick

    ext_to_int_dir = get_exterior_to_interior_vector(elem)
    right_xy = XYZ(view.RightDirection.X, view.RightDirection.Y, 0.0)
    if right_xy.GetLength() > 1e-9:
        right_xy = right_xy.Normalize()
    else:
        right_xy = view.RightDirection

    delta_u = signed_dist_ext_to_int * ext_to_int_dir.DotProduct(right_xy)
    return u_wall_mid + delta_u


def get_grids_in_view(view):
    grids = list(
        FilteredElementCollector(doc, view.Id)
        .OfClass(DB.Grid)
        .ToElements()
    )
    grid_infos = []
    host_grid_us = []
    for g in grids:
        curve = g.Curve
        if not curve:
            continue
        ref = Reference(g)
        if not is_valid_ref(ref):
            continue
        mid = curve.Evaluate(0.5, True)
        u_g, _, _ = view_coords(view, mid)
        host_grid_us.append(u_g)
        grid_infos.append({
            "grid": g,
            "u": u_g,
            "ref": ref,
            "name": g.Name,
            "is_host": True
        })

    # Thu thập thêm Grid từ file Link (nếu category Grids đang hiển thị và chưa có Grid Host trùng vị trí)
    if _ACTIVE_LINK_CTXS and (not _is_cat_hidden_in_view(view, BuiltInCategory.OST_Grids)):
        v_dir = view.ViewDirection.Normalize()
        crop_uv = None
        if view.CropBoxActive and view.CropBox:
            try:
                crop_uv = get_bb_corners_uv(view, view.CropBox)
            except Exception:
                crop_uv = None
        for ctx in _ACTIVE_LINK_CTXS:
            try:
                lgrids = FilteredElementCollector(ctx["link_doc"]).OfClass(DB.Grid).ToElements()
            except Exception:
                continue
            for g in lgrids:
                register_el_ctx(g, ctx)
                curve = g.Curve
                if not isinstance(curve, DB.Line):
                    continue
                g_dir = ctx["tf"].OfVector(curve.Direction).Normalize()
                # Chỉ lấy trục vuông góc mặt chiếu Elevation (chạy song song view.ViewDirection)
                if abs(g_dir.DotProduct(v_dir)) <= 0.7:
                    continue
                mid = ctx["tf"].OfPoint(curve.Evaluate(0.5, True))
                u_g, _, _ = view_coords(view, mid)
                if crop_uv is not None and (u_g < crop_uv[0] - mm_to_ft(2000.0) or u_g > crop_uv[1] + mm_to_ft(2000.0)):
                    continue
                if _has_close_u(u_g, host_grid_us, mm_to_ft(10.0)):
                    continue
                ref = make_element_ref(g)
                if not is_valid_ref(ref):
                    continue
                host_grid_us.append(u_g)
                grid_infos.append({
                    "grid": g,
                    "u": u_g,
                    "ref": ref,
                    "name": g.Name,
                    "is_host": False
                })

    grid_infos.sort(key=lambda item: item["u"])
    return grid_infos


def adjust_grid_extents_for_elevation(view, grid_infos, inner_bounds, level_z):
    v_top_grid = inner_bounds["v_top"] + paper_mm_to_ft(GRID_TOP_PAPER_MM, view)
    v_level_view = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, level_z))[1]
    v_bot_grid = v_level_view - paper_mm_to_ft(GRID_BELOW_LEVEL_PAPER_MM, view)

    if v_top_grid <= v_bot_grid + mm_to_ft(100.0):
        return

    for gi in grid_infos:
        if not gi.get("is_host", True):
            continue
        g = gi["grid"]
        u_g = gi["u"]
        try:
            g.SetDatumExtentType(DB.DatumEnds.End0, view, DatumExtentType.ViewSpecific)
            g.SetDatumExtentType(DB.DatumEnds.End1, view, DatumExtentType.ViewSpecific)
            curves = g.GetCurvesInView(DatumExtentType.ViewSpecific, view)
            if not curves:
                continue
            c = curves[0]
            p_a = c.GetEndPoint(0)
            p_b = c.GetEndPoint(1)
            _, v_a, w_a = view_coords(view, p_a)
            _, v_b, w_b = view_coords(view, p_b)

            if v_a < v_b:
                new_p0 = point_from_uv(view, u_g, v_bot_grid, w_a)
                new_p1 = point_from_uv(view, u_g, v_top_grid, w_b)
            else:
                new_p0 = point_from_uv(view, u_g, v_top_grid, w_a)
                new_p1 = point_from_uv(view, u_g, v_bot_grid, w_b)

            new_line = safe_create_line(new_p0, new_p1)
            if new_line:
                g.SetCurveInView(DatumExtentType.ViewSpecific, view, new_line)
        except Exception:
            pass


def find_matching_grid(u_target, grid_infos, tol_mm=GRID_TOL_MM):
    tol_ft = mm_to_ft(tol_mm)
    best_gi = None
    best_dist = None
    for gi in grid_infos:
        dist = abs(gi["u"] - u_target)
        if dist < tol_ft and (best_dist is None or dist < best_dist):
            best_dist = dist
            best_gi = gi
    return best_gi


def create_outer_wall_centerlines(view, left_el, left_b, right_el, right_b, outer_bounds, grid_infos):
    line_style = get_line_style_by_name(CENTERLINE_STYLE_NAME) or get_line_style_by_name(CENTERLINE_STYLE_FALLBACK)
    v_start = outer_bounds["v_bottom"] - mm_to_ft(150)
    v_end = outer_bounds["v_top"] + mm_to_ft(150)

    outer_refs = []
    detail_ids = List[DB.ElementId]()

    for w, b in [(left_el, left_b), (right_el, right_b)]:
        u_c = get_core_centerline_u(view, w, b[2])
        matched_grid = find_matching_grid(u_c, grid_infos, tol_mm=GRID_TOL_MM)
        if matched_grid and is_valid_ref(matched_grid["ref"]):
            outer_refs.append({
                "u": matched_grid["u"],
                "ref": matched_grid["ref"],
                "is_grid": True,
                "wall": w,
                "detail_curve": None
            })
        else:
            p1 = point_from_uv(view, u_c, v_start, 0.0)
            p2 = point_from_uv(view, u_c, v_end, 0.0)
            line = safe_create_line(p1, p2)
            if not line:
                continue
            dc = doc.Create.NewDetailCurve(view, line)
            if line_style and isinstance(dc, DetailCurve):
                dc.LineStyle = line_style
            if dc:
                detail_ids.Add(dc.Id)
            line_ref = dc.GeometryCurve.Reference if isinstance(dc, DetailCurve) else None
            if is_valid_ref(line_ref):
                outer_refs.append({
                    "u": u_c,
                    "ref": line_ref,
                    "is_grid": False,
                    "wall": w,
                    "detail_curve": dc
                })

    if detail_ids.Count > 0:
        try:
            DetailElementOrderUtils.BringToFront(doc, view, detail_ids)
        except Exception:
            pass

    outer_refs.sort(key=lambda item: item["u"])
    return outer_refs


# ==============================================================================
# KIỂM TRA CHE KHUẤT 3D (CHỈ LẤY CỬA / VẬT DỤNG THẤY RÕ BẰNG MẮT THƯỜNG)
# ==============================================================================
def collect_occluder_wall_solids(view):
    """
    Thu thập danh sách (uid, solids, bb_uvw, is_plane) của tường, Part, cột trong view (cả Host & Link) để kiểm tra che khuất:
      - Tường đặc / Part / Cột: kiểm tra giao cắt chính xác bằng Solid.IntersectWithCurve (xuyên qua được ô cửa mở).
      - Curtain Wall: dùng làm mặt chắn phòng (ngăn không tag/dim cửa ở phòng kế bên phía sau vách kính).
    """
    occluders = []
    walls = collect_cat_in_view(view, BuiltInCategory.OST_Walls)
    r_dir = view.RightDirection.Normalize()
    for w in walls:
        if not isinstance(w, DB.Wall) or is_el_hidden_in_view(view, w):
            continue
        uvw = get_el_bb_uv(view, w, prefer_view=False)
        if not uvw:
            continue
        if uvw[4] > mm_to_ft(20.0):
            continue

        el_tf = get_el_tf(w)
        has_tf = (el_tf is not None and not el_tf.IsIdentity)
        w_uid = el_uid(w)

        is_cw = False
        try:
            if w.CurtainGrid is not None or (w.WallType and w.WallType.Kind == WallKind.Curtain):
                is_cw = True
        except Exception:
            pass

        if is_cw:
            # Chỉ coi Curtain Wall là vách chắn nếu nó song song với mặt cắt view (vách chắn phía sau)
            if isinstance(w.Location, DB.LocationCurve) and isinstance(w.Location.Curve, DB.Line):
                d = w.Location.Curve.Direction
                d = el_tf.OfVector(d).Normalize() if has_tf else d.Normalize()
                if abs(d.DotProduct(r_dir)) > 0.7:
                    occluders.append((w_uid, [], uvw, True))
            continue

        solids = []
        for force_fine in (False, True):
            opt = make_geom_options(view, w, compute_refs=False, include_non_visible=False, force_fine=force_fine)
            try:
                geom = w.get_Geometry(opt)
                if geom:
                    for obj in geom:
                        if isinstance(obj, DB.Solid) and obj.Volume > 1e-6:
                            s_add = DB.SolidUtils.CreateTransformed(obj, el_tf) if has_tf else obj
                            solids.append(s_add)
                        elif isinstance(obj, DB.GeometryInstance):
                            for sub in obj.GetInstanceGeometry():
                                if isinstance(sub, DB.Solid) and sub.Volume > 1e-6:
                                    s_add = DB.SolidUtils.CreateTransformed(sub, el_tf) if has_tf else sub
                                    solids.append(s_add)
            except Exception:
                pass
            if solids:
                break

        if solids:
            occluders.append((w_uid, solids, uvw, False))

    # Bổ sung Part & Cột (trường hợp tường chia Parts hoặc cột chắn tầm nhìn ở Hình 3)
    for extra_bic in (BuiltInCategory.OST_Parts, BuiltInCategory.OST_Columns, BuiltInCategory.OST_StructuralColumns):
        for el in collect_cat_in_view(view, extra_bic):
            if is_el_hidden_in_view(view, el):
                continue
            uvw = get_el_bb_uv(view, el, prefer_view=False)
            if not uvw or uvw[4] > mm_to_ft(20.0):
                continue
            el_tf = get_el_tf(el)
            has_tf = (el_tf is not None and not el_tf.IsIdentity)
            solids = []
            opt = make_geom_options(view, el, compute_refs=False, include_non_visible=False)
            try:
                geom = el.get_Geometry(opt)
                if geom:
                    for obj in geom:
                        if isinstance(obj, DB.Solid) and obj.Volume > 1e-6:
                            solids.append(DB.SolidUtils.CreateTransformed(obj, el_tf) if has_tf else obj)
                        elif isinstance(obj, DB.GeometryInstance):
                            for sub in obj.GetInstanceGeometry():
                                if isinstance(sub, DB.Solid) and sub.Volume > 1e-6:
                                    solids.append(DB.SolidUtils.CreateTransformed(sub, el_tf) if has_tf else sub)
            except Exception:
                pass
            if solids:
                occluders.append((el_uid(el), solids, uvw, False))

    return occluders


def collect_opening_occluders(view):
    """
    Thu thập các mặt chắn của Cửa đi / Cửa sổ (cả Host & Link) để kiểm tra che khuất vật dụng & tay vịn phía sau cửa
    (tránh tag/dim đối tượng ở phòng/hành lang phía sau xuyên qua ô cửa trên tường — Hình 6).
    """
    door_occs = []
    r_dir = view.RightDirection.Normalize()
    for bic in (BuiltInCategory.OST_Doors, BuiltInCategory.OST_Windows):
        els = collect_cat_in_view(view, bic)
        for el in els:
            if is_el_hidden_in_view(view, el):
                continue
            uvw = get_el_bb_uv(view, el, prefer_view=False)
            if not uvw:
                continue
            if uvw[4] > mm_to_ft(20.0):
                continue

            el_ctx = get_el_ctx(el)
            el_tf = get_el_tf(el)
            has_tf = (el_tf is not None and not el_tf.IsIdentity)

            # Dùng mặt phẳng tường Host (khi song song mặt cắt) để không vô tình chặn vật dụng nằm phía trước cửa
            w_plane = None
            try:
                host = el.Host if hasattr(el, "Host") else None
                if isinstance(host, DB.Wall):
                    register_el_ctx(host, el_ctx)
                    if isinstance(host.Location, DB.LocationCurve) and isinstance(host.Location.Curve, DB.Line):
                        hd = host.Location.Curve.Direction
                        hd = el_tf.OfVector(hd).Normalize() if has_tf else hd.Normalize()
                        if abs(hd.DotProduct(r_dir)) <= 0.7:
                            # Cửa gắn trên tường cắt bên (vuông góc mặt chiếu) -> không làm mặt chắn chính diện
                            continue
                    huvw = get_el_bb_uv(view, host, prefer_view=False)
                    if huvw:
                        w_plane = 0.5 * (huvw[4] + huvw[5])
            except Exception:
                w_plane = None

            if w_plane is None:
                # Nếu không xác định được tường Host song song, bỏ qua cửa xoay dọc theo phương nhìn
                if (uvw[5] - uvw[4]) > (uvw[1] - uvw[0]) * 1.4:
                    continue
                w_plane = 0.5 * (uvw[4] + uvw[5])

            if w_plane > -mm_to_ft(10.0):
                continue
            uvw_plane = (uvw[0], uvw[1], uvw[2], uvw[3], w_plane - mm_to_ft(15.0), w_plane + mm_to_ft(15.0))
            door_occs.append((el_uid(el), [], uvw_plane, True))
    return door_occs


def get_visible_opening_u_bounds(view, op, cu0, cu1, z0, z1, occluders):
    """
    Với cửa lùa âm tường (Family có chữ '引込'), trả về phạm vi [vis_u0, vis_u1] của khung mở cửa thực tế
    (loại bỏ phần cánh lùa ẩn trong tường) để đặt Dim & Tag sát đúng khung cửa trong (Hình 1, 2, 3).
    """
    fam = get_family_name(op)
    if u"引込" not in fam:
        return cu0, cu1

    el_ctx = get_el_ctx(op)
    el_tf = get_el_tf(op)
    has_tf = (el_tf is not None and not el_tf.IsIdentity)

    # Cách 1: Bắn tia kiểm tra trực tiếp lỗ mở trên Solid tường Host (vùng có tường đặc che là hốc lùa âm tường)
    host_uid = (-1, -1)
    host_solids = None
    host_uvw = None
    try:
        if hasattr(op, "Host") and op.Host:
            register_el_ctx(op.Host, el_ctx)
            host_uid = el_uid(op.Host)
    except Exception:
        pass

    if host_uid[1] > 0:
        for wid, solids, uvw, is_cw in occluders:
            if wid == host_uid and (not is_cw) and solids:
                host_solids = solids
                host_uvw = uvw
                break

    if host_solids and host_uvw and (cu1 - cu0) > mm_to_ft(400.0):
        z_mid = z0 + 0.5 * (z1 - z0)
        w_start = max(-mm_to_ft(5.0), host_uvw[5] + mm_to_ft(80.0))
        w_end = host_uvw[4] - mm_to_ft(80.0)
        sci_opts = SolidCurveIntersectionOptions()
        n_samples = 29
        open_us = []
        for i in range(n_samples):
            frac = float(i) / float(n_samples - 1)
            us = cu0 + (cu1 - cu0) * frac
            ray = safe_create_line(
                point_from_uz(view, us, z_mid, w_start),
                point_from_uz(view, us, z_mid, w_end)
            )
            if not ray:
                continue
            hit_wall = False
            for s in host_solids:
                try:
                    res = s.IntersectWithCurve(ray, sci_opts)
                    if res and res.SegmentCount > 0:
                        for k in range(res.SegmentCount):
                            seg = res.GetCurveSegment(k)
                            if seg and seg.Length > mm_to_ft(3.0):
                                hit_wall = True
                                break
                except Exception:
                    continue
                if hit_wall:
                    break
            if not hit_wall:
                open_us.append(us)

        if len(open_us) >= 2:
            span = max(open_us) - min(open_us)
            if mm_to_ft(300.0) <= span < (cu1 - cu0) * 0.85:
                margin = mm_to_ft(45.0)
                return max(cu0, min(open_us) - margin), min(cu1, max(open_us) + margin)

    # Cách 2 (Fallback): Dùng Location.Point (tâm khung cửa) ± 0.5 * Width
    try:
        if isinstance(op.Location, DB.LocationPoint):
            lp = el_tf.OfPoint(op.Location.Point) if has_tf else op.Location.Point
            u_loc, _, _ = view_coords(view, lp)
            sym = get_element_type_obj(op)
            w_ft = get_double_param_ft(
                sym,
                bips=(BuiltInParameter.DOOR_WIDTH, BuiltInParameter.FAMILY_WIDTH_PARAM),
                names=(u"幅", u"有効幅", u"W", u"Width")
            ) or get_double_param_ft(
                op,
                bips=(BuiltInParameter.DOOR_WIDTH, BuiltInParameter.FAMILY_WIDTH_PARAM),
                names=(u"幅", u"有効幅", u"W", u"Width")
            )
            if w_ft is not None and mm_to_ft(300.0) <= w_ft < (cu1 - cu0) * 0.85:
                half_w = 0.5 * w_ft + mm_to_ft(45.0)
                return max(cu0, u_loc - half_w), min(cu1, u_loc + half_w)
    except Exception:
        pass

    return cu0, cu1


def get_element_visible_solid_box(view, el):
    """Lấy bounding box 3D thực (u_min, u_max, z_min, z_max, w_min, w_max) từ các Solid hiển thị của đối tượng (Host & Link)."""
    opt = make_geom_options(view, el, compute_refs=False, include_non_visible=False)
    init_tf = get_el_tf(el)
    el_ctx = get_el_ctx(el)

    us, zs, ws = [], [], []

    def walk(geom, tf):
        if not geom:
            return
        for obj in geom:
            if isinstance(obj, DB.GeometryInstance):
                sub_tf = tf.Multiply(obj.Transform) if tf else obj.Transform
                walk(obj.GetSymbolGeometry(), sub_tf)
            elif isinstance(obj, DB.Solid) and obj.Volume > 1e-8:
                for face in obj.Faces:
                    try:
                        fbb = face.GetBoundingBox()
                        for u in (fbb.Min.U, fbb.Max.U):
                            for v in (fbb.Min.V, fbb.Max.V):
                                p = face.Evaluate(DB.UV(u, v))
                                wp = tf.OfPoint(p) if tf else p
                                uu, _, ww = view_coords(view, wp)
                                us.append(uu)
                                zs.append(wp.Z)
                                ws.append(ww)
                    except Exception:
                        continue

    try:
        walk(el.get_Geometry(opt), init_tf)
    except Exception:
        pass

    # Với Railing: hình học thanh tay vịn nằm trên TopRail riêng
    if (not us) and is_railing_elem(el):
        try:
            tr_id = el.TopRail if hasattr(el, "TopRail") else None
            tr = get_el_doc(el).GetElement(tr_id) if (tr_id and eid_int(tr_id) > 0) else None
            if tr is not None:
                register_el_ctx(tr, el_ctx)
                tr_opt = make_geom_options(view, tr, compute_refs=False, include_non_visible=False)
                walk(tr.get_Geometry(tr_opt), init_tf)
        except Exception:
            pass

    if us and zs and ws:
        return min(us), max(us), min(zs), max(zs), min(ws), max(ws)

    uvw = get_el_bb_uv(view, el, prefer_view=True)
    if not uvw:
        return None
    u0, u1, v0, v1, w0, w1 = uvw
    z0 = point_from_uv(view, 0.0, v0, 0.0).Z
    z1 = point_from_uv(view, 0.0, v1, 0.0).Z
    return u0, u1, z0, z1, w0, w1


def is_point_in_other_room(pt_world, elev_room_info):
    """Trả về True nếu điểm 3D nằm trong một Room KHÁC với Room của view hiện tại (tức nằm sau tường/cửa ở phòng kế bên)."""
    if not elev_room_info:
        return False
    elev_rm, elev_ctx, view_phase = elev_room_info
    if elev_rm is None:
        return False
    elev_rid = eid_int(elev_rm.Id)
    try:
        if elev_ctx is not None:
            pt_l = elev_ctx["inv_tf"].OfPoint(pt_world)
            rm = elev_ctx["link_doc"].GetRoomAtPoint(pt_l)
            if rm is not None and getattr(rm, "Area", 0.0) > 1e-6 and eid_int(rm.Id) != elev_rid:
                return True
        else:
            rm = None
            if view_phase is not None:
                try:
                    rm = doc.GetRoomAtPoint(pt_world, view_phase)
                except Exception:
                    rm = None
            if rm is None:
                try:
                    rm = doc.GetRoomAtPoint(pt_world)
                except Exception:
                    rm = None
            if rm is not None and getattr(rm, "Area", 0.0) > 1e-6 and eid_int(rm.Id) != elev_rid:
                return True
    except Exception:
        pass
    return False


def is_railing_clearly_visible(
    view, rail_el, inner_bounds, left_b, right_b, level_z, ceiling_z, occluders, elev_room_info=None
):
    """
    Kiểm tra Railing (tay vịn, cả Host & Link) có hiển thị rõ trong phòng hay nằm sau tường/cửa phòng kế bên.
    Lấy mẫu điểm trực tiếp trên GetPath() của Railing trong phạm vi lòng phòng [u_left_inner, u_right_inner],
    kiểm tra Room sở hữu và bắn tia 3D tới đúng điểm đó -> trả về (True, visible_box) hoặc (False, None).
    """
    uvw = get_el_bb_uv(view, rail_el, prefer_view=True)
    if not uvw:
        return False, None
    u0, u1, v0, v1, w0, w1 = uvw
    z0 = point_from_uv(view, 0.0, v0, 0.0).Z
    z1 = point_from_uv(view, 0.0, v1, 0.0).Z

    u_left_inner = left_b[1]
    u_right_inner = right_b[0]

    if z1 <= level_z + mm_to_ft(100.0) or z0 >= ceiling_z - mm_to_ft(20.0):
        return False, None
    if u1 < u_left_inner + mm_to_ft(10.0) or u0 > u_right_inner - mm_to_ft(10.0):
        return False, None
    if w0 >= -mm_to_ft(5.0):
        return False, None

    el_tf = get_el_tf(rail_el)
    has_tf = (el_tf is not None and not el_tf.IsIdentity)
    z_mid = 0.5 * (z0 + z1)
    ignore_ids = set()
    runs = []

    def _pt_is_visible(uu, ww):
        pt_real = point_from_uz(view, uu, z_mid, ww)
        if is_point_in_other_room(pt_real, elev_room_info):
            return False
        if ww >= -mm_to_ft(8.0):
            return True
        p_cam = point_from_uz(view, uu, z_mid, -mm_to_ft(2.0))
        p_tgt = point_from_uz(view, uu, z_mid, ww + mm_to_ft(5.0))
        return not is_ray_blocked_by_walls(view, p_cam, p_tgt, occluders, ignore_ids)

    has_path = False
    try:
        path = rail_el.GetPath() if hasattr(rail_el, "GetPath") else None
        if path:
            path_curves = list(path)
            if path_curves:
                has_path = True
            for crv in path_curves:
                clen = crv.Length
                n_steps = max(3, min(40, int(ft_to_mm(clen) / 150.0) + 2))
                cur_us = []
                cur_ws = []
                for i in range(n_steps):
                    t = float(i) / float(n_steps - 1) if n_steps > 1 else 0.5
                    p = crv.Evaluate(t, True)
                    if has_tf:
                        p = el_tf.OfPoint(p)
                    uu, _, ww = view_coords(view, p)
                    in_room = (u_left_inner + mm_to_ft(15.0)) <= uu <= (u_right_inner - mm_to_ft(15.0)) and ww <= -mm_to_ft(5.0)
                    if in_room and _pt_is_visible(uu, ww):
                        if cur_us and abs(uu - cur_us[-1]) > mm_to_ft(350.0):
                            runs.append((min(cur_us), max(cur_us), min(cur_ws), max(cur_ws)))
                            cur_us = []
                            cur_ws = []
                        cur_us.append(uu)
                        cur_ws.append(ww)
                    else:
                        if cur_us:
                            runs.append((min(cur_us), max(cur_us), min(cur_ws), max(cur_ws)))
                            cur_us = []
                            cur_ws = []
                if cur_us:
                    runs.append((min(cur_us), max(cur_us), min(cur_ws), max(cur_ws)))
    except Exception:
        pass

    if not runs:
        # Nếu Railing đã có GetPath nhưng toàn bộ các điểm trên đường dẫn đều bị che/ngoài phòng -> loại bỏ ngay, KHÔNG fallback theo BoundingBox!
        if has_path:
            return False, None
        cu0 = max(u0, u_left_inner)
        cu1 = min(u1, u_right_inner)
        if (cu1 - cu0) < mm_to_ft(30.0):
            return False, None
        w_test = 0.5 * (w0 + w1)
        if w_test >= -mm_to_ft(5.0):
            return False, None
        u_mid_fb = 0.5 * (cu0 + cu1)
        if not _pt_is_visible(u_mid_fb, w_test):
            return False, None
        runs.append((cu0, cu1, w_test, w_test))

    # Gộp các đoạn con liên tiếp thực sự chạm nhau (khe <= 100mm), giữ tách biệt các đoạn cách nhau bởi ô cửa
    runs.sort(key=lambda r: r[0])
    merged_runs = []
    for r in runs:
        if merged_runs and r[0] <= merged_runs[-1][1] + mm_to_ft(100.0):
            prev = merged_runs[-1]
            merged_runs[-1] = (min(prev[0], r[0]), max(prev[1], r[1]), min(prev[2], r[2]), max(prev[3], r[3]))
        else:
            merged_runs.append(r)

    # Ưu tiên đoạn tay vịn ngang thực tế đầu tiên bên trái có chiều dài >= 150mm (tránh trả về khoảng trống qua cửa)
    horiz_runs = [r for r in merged_runs if (r[1] - r[0]) >= mm_to_ft(150.0)]
    chosen = horiz_runs[0] if horiz_runs else max(merged_runs, key=lambda r: (r[1] - r[0]))
    return True, (chosen[0], chosen[1], z0, z1, chosen[2], chosen[3])


def get_railing_top_dim_refs(view, rail_el, z_top_expected):
    """
    Lấy danh sách các Reference ứng viên tại đỉnh tay vịn (TopRail) để tạo dim chiều cao (VD: 800mm).
    Hỗ trợ cả file Host & Link, tay vịn dạng ống tròn (CylindricalFace) và thanh phẳng (PlanarFace).
    """
    el_ctx = get_el_ctx(rail_el)
    tr = None
    try:
        tr_id = rail_el.TopRail if hasattr(rail_el, "TopRail") else None
        if tr_id and eid_int(tr_id) > 0:
            tr = get_el_doc(rail_el).GetElement(tr_id)
            if tr is not None:
                register_el_ctx(tr, el_ctx)
    except Exception:
        tr = None

    target_el = tr if tr is not None else rail_el
    opt = make_geom_options(view, target_el, compute_refs=True, include_non_visible=True)
    init_tf = get_el_tf(target_el)

    planar_refs = []
    cyl_refs = []
    seen = set()

    def _add_ref(bucket, raw_ref, priority):
        ref = to_host_ref(raw_ref, target_el)
        if not is_valid_ref(ref):
            return
        try:
            st = ref.ConvertToStableRepresentation(doc)
        except Exception:
            st = None
        if st and st in seen:
            return
        if st:
            seen.add(st)
        bucket.append((priority, ref))

    def walk(geom, tf):
        if not geom:
            return
        for obj in geom:
            if isinstance(obj, DB.GeometryInstance):
                sub_tf = tf.Multiply(obj.Transform) if tf else obj.Transform
                walk(obj.GetSymbolGeometry(), sub_tf)
            elif isinstance(obj, DB.Solid) and obj.Volume > 1e-8:
                for f in obj.Faces:
                    try:
                        if not is_valid_ref(f.Reference):
                            continue
                        if isinstance(f, DB.PlanarFace):
                            n = tf.OfVector(f.FaceNormal).Normalize() if tf else f.FaceNormal.Normalize()
                            orig = tf.OfPoint(f.Origin) if tf else f.Origin
                            if n.Z > 0.85 and abs(orig.Z - z_top_expected) <= mm_to_ft(40.0):
                                _add_ref(planar_refs, f.Reference, abs(orig.Z - z_top_expected))
                        elif isinstance(f, DB.CylindricalFace):
                            ax = tf.OfVector(f.Axis).Normalize() if tf else f.Axis.Normalize()
                            if abs(ax.Z) < 0.25:
                                # Ưu tiên ống chạy ngang song song view.RightDirection (độ dài lớn nhất trên elevation)
                                dot_r = abs(ax.DotProduct(view.RightDirection.Normalize()))
                                _add_ref(cyl_refs, f.Reference, -dot_r)
                    except Exception:
                        continue

    try:
        walk(target_el.get_Geometry(opt), init_tf)
    except Exception:
        pass

    planar_refs.sort(key=lambda x: x[0])
    cyl_refs.sort(key=lambda x: x[0])
    return [r for _, r in planar_refs] + [r for _, r in cyl_refs]


def is_ray_blocked_by_walls(view, pt_start, pt_end, occluders, ignore_wall_ids):
    ray = safe_create_line(pt_start, pt_end)
    if not ray:
        return False

    u_s, v_s, w_s = view_coords(view, pt_start)
    u_e, v_e, w_e = view_coords(view, pt_end)
    u_lo, u_hi = min(u_s, u_e), max(u_s, u_e)
    v_lo, v_hi = min(v_s, v_e), max(v_s, v_e)
    w_lo, w_hi = min(w_s, w_e), max(w_s, w_e)

    sci_opts = SolidCurveIntersectionOptions()
    for wid, solids, uvw, is_cw in occluders:
        if wid in ignore_wall_ids:
            continue
        # Kiểm tra nhanh bounding box tường trước khi giao cắt Solid
        if uvw[1] < u_lo - mm_to_ft(5.0) or uvw[0] > u_hi + mm_to_ft(5.0):
            continue
        if uvw[3] < v_lo - mm_to_ft(5.0) or uvw[2] > v_hi + mm_to_ft(5.0):
            continue
        if uvw[5] < w_lo - mm_to_ft(5.0) or uvw[4] > w_hi + mm_to_ft(5.0):
            continue

        if is_cw:
            # Nếu vách Curtain Wall hoặc mặt phẳng Cửa nằm giữa camera (w_s) và mục tiêu (w_e) thì chặn các đối tượng phía sau
            cw_w = 0.5 * (uvw[4] + uvw[5])
            if w_lo < cw_w - mm_to_ft(15.0) and w_hi > cw_w + mm_to_ft(10.0):
                return True
            continue

        for s in solids:
            try:
                res = s.IntersectWithCurve(ray, sci_opts)
                if res and res.SegmentCount > 0:
                    for i in range(res.SegmentCount):
                        seg = res.GetCurveSegment(i)
                        if seg and seg.Length > mm_to_ft(3.0):
                            return True
            except Exception:
                continue
    return False


def is_element_clearly_visible(
    view, el, inner_bounds, level_z, ceiling_z, occluders, left_el, right_el,
    allow_side_cut=True, elev_room_info=None
):
    """
    Kiểm tra đối tượng có hiển thị rõ ràng bằng mắt thường trong phạm vi phòng hay bị tường/cửa che khuất.
    Trả về (True, box_tuple, side_flag) hoặc (False, None, None).
    side_flag: 'left', 'right', hoặc 'front'.
    allow_side_cut: True cho Cửa đi/Cửa sổ (kiểm tra cắt ngang tường biên w=0 & loại bỏ cửa quay ngang bên trong); False cho vật dụng nội thất.
    """
    box = get_element_visible_solid_box(view, el)
    if not box:
        return False, None, None

    u0, u1, z0, z1, w0, w1 = box
    u_left = inner_bounds["u_left"]
    u_right = inner_bounds["u_right"]

    # Phải nằm trong phạm vi chiều cao phòng và phía trước mặt cắt view (w0 < -10mm)
    if z1 <= level_z + mm_to_ft(30.0) or z0 >= ceiling_z - mm_to_ft(20.0):
        return False, None, None
    if w0 >= -mm_to_ft(10.0):
        return False, None, None

    # Kiểm tra xem có phải cửa gắn trên tường cắt bên trái / bên phải không
    el_ctx = get_el_ctx(el)
    host_wall = None
    host_uid = (-1, -1)
    try:
        if hasattr(el, "Host") and el.Host:
            register_el_ctx(el.Host, el_ctx)
            host_wall = el.Host
            host_uid = el_uid(el.Host)
    except Exception:
        pass

    left_uid = el_uid(left_el) if left_el else (-2, -2)
    right_uid = el_uid(right_el) if right_el else (-3, -3)
    is_left_hosted = (host_uid[1] > 0 and host_uid == left_uid)
    is_right_hosted = (host_uid[1] > 0 and host_uid == right_uid)

    # Xác định cửa nằm trên tường cắt trái/phải ngay cả khi là Curtain Wall Panel (chỉ áp dụng cho cửa đi/cửa sổ)
    side_flag = "front"
    if allow_side_cut:
        if is_left_hosted or (u0 <= u_left + mm_to_ft(150.0) and u1 <= u_left + mm_to_ft(450.0) and (w1 - w0) > (u1 - u0) * 1.4):
            side_flag = "left"
        elif is_right_hosted or (u1 >= u_right - mm_to_ft(150.0) and u0 >= u_right - mm_to_ft(450.0) and (w1 - w0) > (u1 - u0) * 1.4):
            side_flag = "right"

    # Kiểm tra lọt trong bề ngang phòng [u_left, u_right]
    cu0 = max(u0, u_left)
    cu1 = min(u1, u_right)
    cz0 = max(z0, level_z)
    cz1 = min(z1, ceiling_z)

    if side_flag == "front":
        if (cu1 - cu0) < mm_to_ft(40.0) or (cz1 - cz0) < mm_to_ft(40.0):
            return False, None, None
        # Với cửa đi/cửa sổ mặt chính: loại bỏ cửa gắn trên tường vuông góc mặt chiếu nằm bên trong phòng (nhìn ngang mép / bị khuất — Hình 1, 2)
        if allow_side_cut:
            try:
                if isinstance(host_wall, DB.Wall) and isinstance(host_wall.Location, DB.LocationCurve) and isinstance(host_wall.Location.Curve, DB.Line):
                    h_tf = get_el_tf(host_wall)
                    hd = host_wall.Location.Curve.Direction
                    hd = h_tf.OfVector(hd).Normalize() if (h_tf and not h_tf.IsIdentity) else hd.Normalize()
                    if abs(hd.DotProduct(view.RightDirection.Normalize())) < 0.7:
                        return False, None, None
            except Exception:
                pass
            if (w1 - w0) > (u1 - u0) * 1.4 and (u1 - u0) < mm_to_ft(450.0):
                return False, None, None
    else:
        if (cz1 - cz0) < mm_to_ft(200.0):
            return False, None, None

    ignore_ids = set([el_uid(el)])
    if host_uid[1] > 0:
        ignore_ids.add(host_uid)
    if side_flag == "left" and left_uid[1] > 0:
        ignore_ids.add(left_uid)
    elif side_flag == "right" and right_uid[1] > 0:
        ignore_ids.add(right_uid)

    # Bắn tia kiểm tra từ mặt cắt camera (w = -5mm) đến mặt trước của đối tượng
    if side_flag in ("left", "right"):
        # Quy tắc Ảnh 4: Cửa trên tường cắt bên PHẢI thực sự bị mặt cắt Elevation (w = 0) cắt ngang qua!
        # Dùng BoundingBox tổng của đối tượng (vì mặt cắt w=0 có thể đi xuyên qua khoảng trống kính/cánh mở)
        uvw_full = get_el_bb_uv(view, el, prefer_view=False)
        if uvw_full:
            fw0, fw1 = uvw_full[4], uvw_full[5]
        else:
            fw0, fw1 = w0, w1
        if not (fw0 <= mm_to_ft(20.0) and fw1 >= -mm_to_ft(20.0)):
            return False, None, None
        return True, box, side_flag

    # Đối tượng mặt chính (cửa trên tường đối diện hoặc vật dụng trong phòng)
    # Với cửa gắn trên tường mặt chính: dùng mặt trước của tường Host (tránh cánh mở / đường cung nhô ra phía trước vượt tường chắn)
    w_target = min(w1, -mm_to_ft(15.0))
    if allow_side_cut and isinstance(host_wall, DB.Wall):
        try:
            huvw = get_el_bb_uv(view, host_wall, prefer_view=False)
            if huvw and huvw[5] < -mm_to_ft(15.0):
                w_target = min(w_target, huvw[5])
        except Exception:
            pass

    if (not allow_side_cut) and w_target >= -mm_to_ft(10.0):
        # Đối tượng cắt ngang mặt phẳng view (như bồn cầu / ライニング nằm sát camera) -> kiểm tra không thuộc phòng khác
        pt_chk = point_from_uz(view, 0.5 * (cu0 + cu1), 0.5 * (cz0 + cz1), min(w0, -mm_to_ft(20.0)))
        if is_point_in_other_room(pt_chk, elev_room_info):
            return False, None, None
        return True, box, side_flag

    u_fracs = (0.2, 0.5, 0.8) if (cu1 - cu0) > mm_to_ft(200.0) else (0.5,)
    z_fracs = (0.2, 0.5, 0.8) if (cz1 - cz0) > mm_to_ft(200.0) else (0.5,)
    clear_hits = 0
    total_rays = 0
    for uf in u_fracs:
        us = cu0 + (cu1 - cu0) * uf
        for zf in z_fracs:
            zs = cz0 + (cz1 - cz0) * zf
            total_rays += 1
            if not allow_side_cut:
                pt_obj = point_from_uz(view, us, zs, 0.5 * (w0 + w1))
                if is_point_in_other_room(pt_obj, elev_room_info):
                    continue
            p_cam = point_from_uz(view, us, zs, -mm_to_ft(5.0))
            p_tgt = point_from_uz(view, us, zs, w_target + mm_to_ft(10.0))
            if not is_ray_blocked_by_walls(view, p_cam, p_tgt, occluders, ignore_ids):
                clear_hits += 1

    if allow_side_cut:
        min_needed = max(1, (total_rays + 1) // 2) if total_rays >= 4 else 1
    else:
        min_needed = 2 if total_rays >= 6 else 1
    return (clear_hits >= min_needed), box, side_flag


# ==============================================================================
# DIMENSION: PHÒNG (CH & NGANG), CỬA ĐI/CỬA SỔ & VẬT DỤNG ライニング
# ==============================================================================
def collect_horizontal_face_refs(view, elems):
    refs_by_z = []

    def _scan_geom(geom, el, el_tf, has_tf):
        if not geom:
            return
        for obj in geom:
            if isinstance(obj, DB.Solid) and obj.Volume > 1e-8:
                for face in obj.Faces:
                    if isinstance(face, DB.PlanarFace) and is_valid_ref(face.Reference):
                        n = el_tf.OfVector(face.FaceNormal).Normalize() if has_tf else face.FaceNormal
                        if abs(n.Z) > 0.90:
                            orig = el_tf.OfPoint(face.Origin) if has_tf else face.Origin
                            fref = to_host_ref(face.Reference, el)
                            if is_valid_ref(fref):
                                refs_by_z.append((orig.Z, fref, n.Z))
            elif isinstance(obj, DB.GeometryInstance):
                _scan_geom(obj.GetInstanceGeometry(), el, el_tf, has_tf)

    for el in elems:
        if not el:
            continue
        try:
            opt = make_geom_options(view, el, compute_refs=True)
            el_tf = get_el_tf(el)
            has_tf = (el_tf is not None and not el_tf.IsIdentity)
            _scan_geom(el.get_Geometry(opt), el, el_tf, has_tf)
        except Exception:
            pass

    return refs_by_z


def collect_element_face_refs_uv(view, el, use_fine_model=False):
    """Thu thập mặt đứng (U) và mặt ngang (Z) kèm diện tích (area) có Reference hợp lệ (hỗ trợ cả Host & Link)."""
    opt = make_geom_options(view, el, compute_refs=True, include_non_visible=False, force_fine=use_fine_model)
    init_tf = get_el_tf(el)

    r_dir = view.RightDirection.Normalize()
    v_faces = []  # (u_val, ref, area)
    h_faces = []  # (z_val, ref, area, fu_min, fu_max)

    def walk(geom, tf):
        if not geom:
            return
        for obj in geom:
            if isinstance(obj, DB.GeometryInstance):
                # Bắt buộc dùng GetSymbolGeometry() để giữ nguyên :0:INSTANCE: Reference của FamilyInstance
                sub_tf = tf.Multiply(obj.Transform) if tf else obj.Transform
                walk(obj.GetSymbolGeometry(), sub_tf)
            elif isinstance(obj, DB.Solid) and obj.Volume > 1e-8:
                for face in obj.Faces:
                    try:
                        fref = to_host_ref(face.Reference, el)
                        if not is_valid_ref(fref):
                            continue
                        fbb = face.GetBoundingBox()
                        uv = DB.UV(0.5 * (fbb.Min.U + fbb.Max.U), 0.5 * (fbb.Min.V + fbb.Max.V))
                        wp = face.Evaluate(uv)
                        n = face.ComputeNormal(uv)
                        if tf:
                            wp = tf.OfPoint(wp)
                            n = tf.OfVector(n).Normalize()
                        else:
                            n = n.Normalize()
                        area = getattr(face, "Area", 0.0) or 0.0
                        if abs(n.DotProduct(r_dir)) > 0.85:
                            uu, _, _ = view_coords(view, wp)
                            v_faces.append((uu, fref, area))
                        elif abs(n.Z) > 0.85:
                            fus = []
                            for cu in (fbb.Min.U, fbb.Max.U):
                                for cv in (fbb.Min.V, fbb.Max.V):
                                    try:
                                        cp = face.Evaluate(DB.UV(cu, cv))
                                        if tf:
                                            cp = tf.OfPoint(cp)
                                        fus.append(view_coords(view, cp)[0])
                                    except Exception:
                                        pass
                            if fus:
                                fu_min, fu_max = min(fus), max(fus)
                            else:
                                fu_min = fu_max = view_coords(view, wp)[0]
                            h_faces.append((wp.Z, fref, area, fu_min, fu_max))
                    except Exception:
                        continue

    try:
        walk(el.get_Geometry(opt), init_tf)
    except Exception:
        pass

    return v_faces, h_faces


def find_best_face_ref_near_z(refs_by_z, target_z, tol_mm=35.0, prefer_downward=False):
    tol_ft = mm_to_ft(tol_mm)
    best = None
    best_score = None
    for item in refs_by_z:
        z_val = item[0]
        ref = item[1]
        nz = item[2] if len(item) > 2 else 0.0
        if not is_valid_ref(ref):
            continue
        diff = abs(z_val - target_z)
        if diff <= tol_ft:
            penalty = 0.0 if (not prefer_downward or nz < -0.90) else mm_to_ft(20.0)
            score = diff + penalty
            if best_score is None or score < best_score:
                best_score = score
                best = (target_z if diff <= mm_to_ft(2.0) else z_val, ref)
    return best


def create_vertical_dim_from_refs(view, u_pos, z_ref_pairs, dim_type=None, prefix_first=None):
    min_gap = max(mm_to_ft(ZERO_TOL_MM), doc.Application.ShortCurveTolerance * 4.0)
    sorted_pairs = sorted(
        [(z_val, ref) for z_val, ref in z_ref_pairs if is_valid_ref(ref)],
        key=lambda x: x[0]
    )

    clean_pairs = []
    seen_stables = set()
    for z_val, ref in sorted_pairs:
        try:
            st = ref.ConvertToStableRepresentation(doc)
        except Exception:
            st = None
        if st and st in seen_stables:
            continue
        if not clean_pairs or abs(z_val - clean_pairs[-1][0]) > min_gap:
            clean_pairs.append((z_val, ref))
            if st:
                seen_stables.add(st)

    if len(clean_pairs) < 2:
        return None

    ref_arr = DB.ReferenceArray()
    for _, ref in clean_pairs:
        ref_arr.Append(ref)

    v_start = view_coords(view, XYZ(0.0, 0.0, clean_pairs[0][0]))[1] - mm_to_ft(300.0)
    v_end = view_coords(view, XYZ(0.0, 0.0, clean_pairs[-1][0]))[1] + mm_to_ft(300.0)
    p_start = point_from_uv(view, u_pos, v_start, 0.0)
    p_end = point_from_uv(view, u_pos, v_end, 0.0)
    dim_line = safe_create_line(p_start, p_end)
    if not dim_line:
        return None

    try:
        if dim_type is not None:
            dim = doc.Create.NewDimension(view, dim_line, ref_arr, dim_type)
        else:
            dim = doc.Create.NewDimension(view, dim_line, ref_arr)
    except Exception:
        try:
            dim = doc.Create.NewDimension(view, dim_line, ref_arr)
        except Exception:
            return None

    if dim and dim.IsValidObject:
        disable_dimension_leader(dim)
        if prefix_first:
            try:
                dim.Prefix = prefix_first
            except Exception:
                pass
    return dim


def create_horizontal_dim_safe(view, pts_refs, v_pos, dim_type=None):
    if not pts_refs or len(pts_refs) < 2:
        return None

    min_gap = max(doc.Application.ShortCurveTolerance * 4.0, mm_to_ft(2.0))
    filtered = []
    seen_stables = set()
    for item in sorted(pts_refs, key=lambda x: x["u"]):
        ref = item.get("ref")
        if not is_valid_ref(ref):
            continue
        try:
            st = ref.ConvertToStableRepresentation(doc)
        except Exception:
            st = None
        if st and st in seen_stables:
            continue
        if not filtered or abs(item["u"] - filtered[-1]["u"]) > min_gap:
            filtered.append(item)
            if st:
                seen_stables.add(st)

    if len(filtered) < 2:
        return None

    p_start = point_from_uv(view, filtered[0]["u"], v_pos, 0.0)
    p_end = point_from_uv(view, filtered[-1]["u"], v_pos, 0.0)
    dim_line = safe_create_line(p_start, p_end)
    if not dim_line:
        return None

    ref_arr = DB.ReferenceArray()
    for sp in filtered:
        ref_arr.Append(sp["ref"])

    try:
        if dim_type is not None:
            dim = doc.Create.NewDimension(view, dim_line, ref_arr, dim_type)
        else:
            dim = doc.Create.NewDimension(view, dim_line, ref_arr)
    except Exception:
        try:
            dim = doc.Create.NewDimension(view, dim_line, ref_arr)
        except Exception:
            return None

    if dim and dim.IsValidObject:
        disable_dimension_leader(dim)
    return dim


def get_curtain_wall_height_pairs(
    view, cw_wall, level_z, ceiling_bottom_z, ref_lvl_el, ceiling_face_ref, side_flag="front", inner_bounds=None
):
    """Lấy danh sách (z, ref) các thanh đố ngang của Curtain Wall để dim chính xác 1,975 | 50 | 450 | 25."""
    cgrid = cw_wall.CurtainGrid
    if cgrid is None:
        return None

    u_left = inner_bounds["u_left"] if inner_bounds else None
    u_right = inner_bounds["u_right"] if inner_bounds else None

    cw_doc = get_el_doc(cw_wall)
    cw_ctx = get_el_ctx(cw_wall)
    horiz_raw = []
    for mid in cgrid.GetMullionIds():
        m = cw_doc.GetElement(mid)
        if not m:
            continue
        register_el_ctx(m, cw_ctx)
        if is_el_hidden_in_view(view, m):
            continue
        uvw_view = get_el_bb_uv(view, m, prefer_view=True)
        uvw_mod = get_el_bb_uv(view, m, prefer_view=False) or uvw_view
        if not uvw_view or not uvw_mod:
            continue
        vu0, vu1, vv0, vv1, _, _ = uvw_view
        _, _, _, _, mw0, mw1 = uvw_mod
        mh = vv1 - vv0
        # Chỉ lấy đố ngang (chiều cao thanh <= 150mm) và nằm phía trước mặt cắt view
        if mh > mm_to_ft(150.0) or mw0 > mm_to_ft(20.0):
            continue
        if side_flag in ("left", "right"):
            # Với Curtain Wall cắt bên: ưu tiên các đố ngang bị mặt cắt w=0 cắt qua hoặc sát w=0 nhất
            w_score = 0.0 if (mw0 <= mm_to_ft(20.0) and mw1 >= -mm_to_ft(20.0)) else abs(mw1)
        else:
            if u_left is not None and (vu1 < u_left - mm_to_ft(50.0) or vu0 > u_right + mm_to_ft(50.0)):
                continue
            w_score = abs(mw1)

        _, h_faces = collect_element_face_refs_uv(view, m)
        if h_faces:
            h_faces.sort(key=lambda x: x[0])
            horiz_raw.append((h_faces[0][0], h_faces[-1][0], h_faces[0][1], h_faces[-1][1], w_score))

    if not horiz_raw:
        return None

    # Sắp xếp theo cao độ trung bình, đồng thời ưu tiên thanh đố có w_score nhỏ nhất (cắt qua w=0)
    horiz_raw.sort(key=lambda x: (round(ft_to_mm(0.5 * (x[0] + x[1])) / 20.0), x[4]))
    rows = []
    for item in horiz_raw:
        mid_z = 0.5 * (item[0] + item[1])
        if rows and abs(mid_z - rows[-1]["mid"]) <= mm_to_ft(15.0):
            continue
        rows.append({"mid": mid_z, "min": item[0], "max": item[1], "ref_min": item[2], "ref_max": item[3]})

    rows.sort(key=lambda x: x["mid"])
    cw_top_z = None
    try:
        uvw_cw = get_el_bb_uv(view, cw_wall, prefer_view=False)
        if uvw_cw:
            cw_top_z = point_from_uv(view, 0.0, uvw_cw[3], 0.0).Z
    except Exception:
        cw_top_z = None

    valid_rows = [
        row for row in rows
        if row["min"] > level_z + mm_to_ft(15.0) and row["min"] < ceiling_bottom_z - mm_to_ft(5.0)
    ]
    pairs = [(level_z, ref_lvl_el)]
    for idx_r, row in enumerate(valid_rows):
        is_top_mullion = (
            row["max"] >= ceiling_bottom_z - mm_to_ft(15.0)
            or (
                idx_r == len(valid_rows) - 1
                and (cw_top_z is None or row["max"] >= cw_top_z - mm_to_ft(50.0))
            )
        )
        if is_top_mullion:
            # Curtain Wall: không dim độ dày mullion phía trên cùng, chỉ dim mép dưới của mullion trên cùng (Hình 5)
            pairs.append((row["min"], row["ref_min"]))
        else:
            pairs.append((row["min"], row["ref_min"]))
            pairs.append((row["max"], row["ref_max"]))
    pairs.append((ceiling_bottom_z, ceiling_face_ref))
    return pairs if len(pairs) >= 3 else None


def get_double_param_ft(obj, bips=(), names=()):
    if not obj:
        return None
    for bip in bips:
        try:
            p = obj.get_Parameter(bip)
            if p and p.HasValue and p.StorageType == DB.StorageType.Double:
                val = p.AsDouble()
                if val > 1e-6:
                    return val
        except Exception:
            pass
    for n in names:
        try:
            p = obj.LookupParameter(n)
            if p and p.HasValue and p.StorageType == DB.StorageType.Double:
                val = p.AsDouble()
                if val > 1e-6:
                    return val
        except Exception:
            pass
    return None


def get_opening_height_refs(view, opening, level_z, vis_u_bounds=None):
    """Lấy (z_bot, ref_bot), (z_top, ref_top), face_top_alt, header_pair (VD: エンジンボックスH 175mm), sill_ft."""
    sill_p = opening.get_Parameter(BuiltInParameter.INSTANCE_SILL_HEIGHT_PARAM)
    sill_ft = sill_p.AsDouble() if (sill_p and sill_p.HasValue) else 0.0

    sym = opening.Symbol if hasattr(opening, "Symbol") else None
    h_ft = get_double_param_ft(
        sym,
        bips=(BuiltInParameter.DOOR_HEIGHT, BuiltInParameter.WINDOW_HEIGHT, BuiltInParameter.FAMILY_HEIGHT_PARAM),
        names=(u"Height", u"高さ", u"有効高さ")
    )
    if h_ft is None:
        h_ft = get_double_param_ft(
            opening,
            bips=(BuiltInParameter.DOOR_HEIGHT, BuiltInParameter.WINDOW_HEIGHT, BuiltInParameter.FAMILY_HEIGHT_PARAM),
            names=(u"Height", u"高さ", u"有効高さ")
        )
    if h_ft is None:
        head_ft = get_double_param_ft(opening, bips=(BuiltInParameter.INSTANCE_HEAD_HEIGHT_PARAM,), names=(u"Head Height",))
        if head_ft is not None and head_ft > sill_ft + mm_to_ft(100.0):
            h_ft = head_ft - sill_ft
    if h_ft is None:
        h_ft = mm_to_ft(2100.0)

    z_bot = level_z + sill_ft
    z_top = z_bot + h_ft

    _, h_faces = collect_element_face_refs_uv(view, opening, use_fine_model=False)

    # Nếu cắt bên (như cửa tự động 57525104 trên 0-b/0-d) làm mất mặt ngang ở z_top khi lọc theo View -> quét bổ sung bằng Fine model
    has_top_in_view = any(abs(f[0] - z_top) <= mm_to_ft(20.0) for f in h_faces)
    if not has_top_in_view:
        _, h_faces_fine = collect_element_face_refs_uv(view, opening, use_fine_model=True)
        if h_faces_fine:
            h_faces = h_faces + h_faces_fine

    ref_bot = None
    ref_top = None
    try:
        b_refs = opening.GetReferences(DB.FamilyInstanceReferenceType.Bottom)
        if b_refs and b_refs.Count > 0:
            rb = to_host_ref(b_refs[0], opening)
            if is_valid_ref(rb):
                ref_bot = rb
    except Exception:
        pass
    try:
        t_refs = opening.GetReferences(DB.FamilyInstanceReferenceType.Top)
        if t_refs and t_refs.Count > 0:
            rt = to_host_ref(t_refs[0], opening)
            if is_valid_ref(rt):
                ref_top = rt
    except Exception:
        pass

    face_top_alt = None
    top_candidates = []
    if h_faces:
        # Ưu tiên mặt gần target_z nhất và có diện tích lớn nhất (tránh chọn mặt nhỏ ẩn/không hợp lệ ở góc nhìn cắt bên)
        b_cands = [f for f in h_faces if abs(f[0] - z_bot) <= mm_to_ft(35.0)]
        if ref_bot is None and b_cands:
            b_cands.sort(key=lambda x: (round(ft_to_mm(abs(x[0] - z_bot)) / 2.0), -x[2]))
            ref_bot = b_cands[0][1]

        t_cands = [f for f in h_faces if abs(f[0] - z_top) <= mm_to_ft(35.0)]
        if t_cands:
            t_cands.sort(key=lambda x: (round(ft_to_mm(abs(x[0] - z_top)) / 2.0), -x[2]))
            # Với cửa lùa âm tường (vis_u_bounds): chỉ chọn mặt ngang có TOÀN BỘ bề rộng [fu_min, fu_max]
            # nằm gọn trong khung cửa mở (loại bỏ thanh ray/khung trên kéo dài vào hốc âm tường)
            # để đường gióng (witness line) luôn hướng thẳng vào khung cửa mở (Hình 1)
            if vis_u_bounds is not None:
                vu0, vu1 = vis_u_bounds
                tol_vis = mm_to_ft(40.0)
                vis_t = [
                    f for f in t_cands
                    if len(f) >= 5
                    and abs(f[0] - z_top) <= mm_to_ft(3.0)
                    and f[3] >= (vu0 - tol_vis)
                    and f[4] <= (vu1 + tol_vis)
                ]
                if vis_t:
                    vis_t.sort(key=lambda x: (round(ft_to_mm(abs(x[0] - z_top)) / 2.0), -x[2]))
                    rest_t = [f for f in t_cands if f not in vis_t]
                    t_cands = vis_t + rest_t
                    ref_top = vis_t[0][1]
            top_candidates = [x[1] for x in t_cands]
            face_top_alt = t_cands[0][1]
            if ref_top is None:
                ref_top = t_cands[0][1]

    # Kiểm tra hộp khung trên (như cửa tự động có エンジンボックスH = 175mm -> tạo đủ 2,000 | 175 | 325)
    # và ô kính/khung trên của cửa có 欄間付 (VD: 玄関ドア_片開_欄間付(FIX) -> tạo đủ 2,000 | 100 | 475 | 25 — Hình 4)
    extra_top_pairs = []
    box_h = get_double_param_ft(
        sym, names=(u"エンジンボックスH", u"ボックスH", u"上枠H")
    ) or get_double_param_ft(
        opening, names=(u"エンジンボックスH", u"ボックスH", u"上枠H")
    )
    if box_h is not None and box_h >= mm_to_ft(40.0) and h_faces:
        z_hdr_target = z_top + box_h
        hdr_cands = [f for f in h_faces if abs(f[0] - z_hdr_target) <= mm_to_ft(25.0)]
        if hdr_cands:
            hdr_cands.sort(key=lambda x: (round(ft_to_mm(abs(x[0] - z_hdr_target)) / 2.0), -x[2]))
            extra_top_pairs.append((hdr_cands[0][0], hdr_cands[0][1]))

    fam_op = get_family_name(opening)
    if (not extra_top_pairs) and ((u"欄間" in fam_op) or (u"ランマ" in fam_op)):
        scan_h = list(h_faces) if h_faces else []
        if not scan_h:
            _, scan_h = collect_element_face_refs_uv(view, opening, use_fine_model=True)
        if scan_h:
            z_door_top = max(f[0] for f in scan_h)
            mid_faces = [
                f for f in scan_h
                if (z_top + mm_to_ft(25.0)) <= f[0] <= (z_door_top - mm_to_ft(10.0))
            ]
            if mid_faces:
                max_mid_area = max(f[2] for f in mid_faces)
                major_mid = [f for f in mid_faces if f[2] >= max_mid_area * 0.20] if max_mid_area > 1e-6 else mid_faces
                major_mid.sort(key=lambda x: x[0])
                clusters = []
                for f in major_mid:
                    if clusters and abs(f[0] - clusters[-1]["z"]) <= mm_to_ft(10.0):
                        if f[2] > clusters[-1]["area"]:
                            clusters[-1] = {"z": f[0], "ref": f[1], "area": f[2]}
                    else:
                        clusters.append({"z": f[0], "ref": f[1], "area": f[2]})

                # Lấy mặt trên thanh đố ngang (transom bar, cách z_top từ 30..250mm)
                bar_cands = [c for c in clusters if (z_top + mm_to_ft(30.0)) <= c["z"] <= (z_top + mm_to_ft(250.0))]
                # Lấy mặt dưới khung trên cùng (cách đỉnh cửa z_door_top từ 10..150mm)
                top_frame_cands = [c for c in clusters if (z_door_top - mm_to_ft(150.0)) <= c["z"] <= (z_door_top - mm_to_ft(10.0))]

                picked = []
                if bar_cands:
                    picked.append((bar_cands[0]["z"], bar_cands[0]["ref"]))
                if top_frame_cands:
                    tf_c = top_frame_cands[-1]
                    if (not picked) or (tf_c["z"] - picked[-1][0] >= mm_to_ft(40.0)):
                        picked.append((tf_c["z"], tf_c["ref"]))
                extra_top_pairs.extend(picked)

    return (z_bot, ref_bot), (z_top, ref_top), face_top_alt, extra_top_pairs, sill_ft, top_candidates


def _has_close_u(u_val, used_list, min_gap_ft):
    for uu in used_list:
        if abs(u_val - uu) < min_gap_ft:
            return True
    return False


def _pick_clear_u_in_room(preferred_u, u_min_lim, u_max_lim, used_us, min_gap_ft):
    """Chọn tọa độ u thoáng gần preferred_u nhất trong [u_min_lim, u_max_lim] không trùng với used_us."""
    u_clamped = min(max(preferred_u, u_min_lim), u_max_lim)
    if not _has_close_u(u_clamped, used_us, min_gap_ft):
        return u_clamped
    step = min_gap_ft * 0.75
    for k in range(1, 12):
        for sgn in (1.0, -1.0):
            cand = u_clamped + sgn * step * k
            if u_min_lim <= cand <= u_max_lim and (not _has_close_u(cand, used_us, min_gap_ft)):
                return cand
    return u_clamped


def dim_and_tag_visible_elements(
    view, inner_bounds, left_b, right_b, level_z, ceiling_segs, floor_segs, level_elem,
    occluders, left_el, right_el, dim_type, door_tag_sym, window_tag_sym, multicat_tag_sym,
    resolved_lvl_ref=None, resolved_ceil_ref=None
):
    """
    Chỉ Dim & Tag các cửa đi, cửa sổ, Railing và vật dụng (gồm ライニング, Casework) THẤY RÕ RÀNG BẰNG MẮT THƯỜNG.
    Hỗ trợ đầy đủ nhiều độ cao trần (dim cửa & CH theo đúng từng bậc trần), nhiều độ cao sàn, dim Railing & tag multi Railing/Casework.
    """
    u_left = inner_bounds["u_left"]
    u_right = inner_bounds["u_right"]
    u_left_inner = left_b[1]
    u_right_inner = right_b[0]
    u_mid_room = 0.5 * (u_left + u_right)

    max_ceil_z = max([cs["z"] for cs in ceiling_segs])
    min_floor_z = min([level_z] + [fs["z"] for fs in floor_segs])
    has_multi_ceiling = (len(ceiling_segs) >= 2)

    ref_lvl_el = resolved_lvl_ref if is_valid_ref(resolved_lvl_ref) else get_level_reference(view, level_elem)
    created_dims = []

    left_dim_used = False
    right_dim_used = False
    step_ft = paper_mm_to_ft(DIM_LAYER_STEP_PAPER_MM, view)
    used_inside_dim_us = []

    def _get_local_ceil(u_pos):
        seg = get_segment_at_u(u_pos, ceiling_segs)
        if seg is None:
            seg = ceiling_segs[0]
        c_ref = seg["ref"]
        if not is_valid_ref(c_ref) and seg["el"] is not None:
            c_ref = get_host_face_ref(seg["el"], is_bottom=True)
        if not is_valid_ref(c_ref):
            c_ref = resolved_ceil_ref
        return seg["z"], c_ref

    # Xác định Room hiện tại của Elevation (dùng để loại bỏ vật dụng/tay vịn nằm ở phòng khác phía sau tường hoặc cửa — Hình 3)
    elev_rm, elev_rm_ctx, _ = find_room_for_elevation(view, left_b, right_b, level_z)
    elev_room_info = (elev_rm, elev_rm_ctx, _get_view_phase(view)) if elev_rm is not None else None

    # 1. THU THẬP TRƯỚC VẬT DỤNG & RAILING THẤY RÕ TRONG PHÒNG (ray-cast 3D + kiểm tra Room: bị che bởi Tường/Part/Cột HOẶC Cửa đều loại bỏ)
    fixture_occluders = list(occluders) + collect_opening_occluders(view)
    fixture_cats = [
        BuiltInCategory.OST_PlumbingFixtures,
        BuiltInCategory.OST_Furniture,
        BuiltInCategory.OST_Casework,
        BuiltInCategory.OST_SpecialityEquipment,
        BuiltInCategory.OST_GenericModel,
    ]
    if hasattr(BuiltInCategory, "OST_PlumbingEquipment"):
        fixture_cats.append(BuiltInCategory.OST_PlumbingEquipment)
    visible_fixtures = []
    seen_fids = set()

    for bic in fixture_cats:
        els = collect_cat_in_view(view, bic)
        for el in els:
            fid = el_uid(el)
            if fid in seen_fids or is_el_hidden_in_view(view, el):
                continue
            ok, box, _ = is_element_clearly_visible(
                view, el, inner_bounds, min_floor_z, max_ceil_z, fixture_occluders, left_el, right_el,
                allow_side_cut=False, elev_room_info=elev_room_info
            )
            if ok:
                seen_fids.add(fid)
                visible_fixtures.append((el, box))

    # Thu thập Railing thấy rõ trong phòng (lấy mẫu trên GetPath + ray-cast 3D + kiểm tra Room loại bỏ tay vịn sau tường hoặc sau cửa)
    visible_railings = []
    for r_el in collect_cat_in_view(view, BuiltInCategory.OST_StairsRailing):
        fid = el_uid(r_el)
        if fid in seen_fids or is_el_hidden_in_view(view, r_el):
            continue
        ok_r, r_box = is_railing_clearly_visible(
            view, r_el, inner_bounds, left_b, right_b, min_floor_z, max_ceil_z, fixture_occluders,
            elev_room_info=elev_room_info
        )
        if ok_r:
            seen_fids.add(fid)
            visible_railings.append((r_el, r_box))
            visible_fixtures.append((r_el, r_box))

    # Kiểm tra trước xem tường phải có ライニング cắt bên không (VD: 0 - b, 1 - c) để ưu tiên giữ slot phải cho dim 900
    has_right_side_lining = False
    for el, box in visible_fixtures:
        if LINING_KEYWORD in get_family_name(el):
            cu0 = max(box[0], u_left_inner)
            cu1 = min(box[1], u_right_inner)
            if (cu1 - cu0) <= mm_to_ft(420.0) and (0.5 * (cu0 + cu1) > u_mid_room):
                has_right_side_lining = True
                break

    # 2. THU THẬP CỬA ĐI & CỬA SỔ THẤY RÕ TRONG PHÒNG (BỎ QUA PANEL KÍNH FIX, CỬA XOAY NGANG & CỬA BỊ KHUẤT)
    visible_openings = []
    for bic, is_door in ((BuiltInCategory.OST_Doors, True), (BuiltInCategory.OST_Windows, False)):
        els = collect_cat_in_view(view, bic)
        for el in els:
            if is_el_hidden_in_view(view, el):
                continue
            fam_chk = get_family_name(el)
            # Bỏ qua tấm kính FIX trên Curtain Wall
            if u"パネル_FIX" in fam_chk:
                continue
            ok, box, side_flag = is_element_clearly_visible(
                view, el, inner_bounds, min_floor_z, max_ceil_z, fixture_occluders, left_el, right_el,
                allow_side_cut=True, elev_room_info=elev_room_info
            )
            if ok:
                visible_openings.append((el, is_door, box, side_flag))

    order_map = {"left": 0, "right": 1, "front": 2}
    visible_openings.sort(key=lambda item: (order_map.get(item[3], 2), item[2][0]))

    front_openings_count = len([item for item in visible_openings if item[3] == "front"])
    dimmed_cw_ids = set()

    for op, is_door, box, side_flag in visible_openings:
        u0, u1, z0, z1, _, _ = box
        cu0_op = max(u0, u_left_inner)
        cu1_op = min(u1, u_right_inner)
        # Với cửa lùa âm tường ('引込'): thu gọn phạm vi về đúng khung cửa trong thực tế (Hình 1, 2, 3)
        if side_flag == "front" and is_door:
            cu0_op, cu1_op = get_visible_opening_u_bounds(view, op, cu0_op, cu1_op, z0, z1, occluders)
        u_op_mid = 0.5 * (cu0_op + cu1_op)
        local_ceil_z, local_ceil_ref = _get_local_ceil(u_op_mid)

        # 2a. Đặt Tag cửa (không leader, không phụ thuộc parameter)
        tag_sym = door_tag_sym if is_door else window_tag_sym
        if tag_sym:
            try:
                if side_flag == "left":
                    tu = u_left - paper_mm_to_ft(SIDE_TAG_OFFSET_PAPER_MM, view)
                    tz = level_z + mm_to_ft(1080.0)
                elif side_flag == "right":
                    tu = u_right + paper_mm_to_ft(SIDE_TAG_OFFSET_PAPER_MM, view)
                    tz = level_z + mm_to_ft(1080.0)
                else:
                    if is_door and (u"引込" in get_family_name(op)):
                        tu = u_op_mid
                    else:
                        tu = 0.5 * (max(u0, u_left) + min(u1, u_right))
                    top_off = TOP_TAG_OFFSET_PAPER_MM if is_door else TOP_WIN_TAG_OFFSET_PAPER_MM
                    # Khi có nhiều độ cao trần: căn thẳng hàng toàn bộ tag cửa trên trần cao nhất (đúng mẫu A17-3 3-a)
                    tz = max_ceil_z + paper_mm_to_ft(top_off, view)

                op_ref = make_element_ref(op)
                if is_valid_ref(op_ref):
                    IndependentTag.Create(
                        doc,
                        tag_sym.Id,
                        view.Id,
                        op_ref,
                        False,
                        TagOrientation.Horizontal,
                        point_from_uz(view, tu, tz, 0.0)
                    )
            except Exception:
                pass

        # 2b. Dim chiều cao cửa lên đúng mặt trần cục bộ (local_ceil_z, local_ceil_ref) ngay trên cửa
        if is_valid_ref(ref_lvl_el) and is_valid_ref(local_ceil_ref):
            cw_host = get_curtain_wall_host(op)
            if cw_host is not None:
                register_el_ctx(cw_host, get_el_ctx(op))
            pairs = None
            face_top_alt = None
            zt = 0.0
            r_top = None

            if cw_host is not None:
                cwid = el_uid(cw_host)
                if cwid in dimmed_cw_ids:
                    continue
                dimmed_cw_ids.add(cwid)
                pairs = get_curtain_wall_height_pairs(
                    view, cw_host, level_z, local_ceil_z, ref_lvl_el, local_ceil_ref,
                    side_flag=side_flag, inner_bounds=inner_bounds
                )

            if pairs is None:
                vis_u_arg = (cu0_op, cu1_op) if (is_door and side_flag == "front" and (u"引込" in get_family_name(op))) else None
                (zb, r_bot), (zt, r_top), face_top_alt, extra_top_pairs, sill_ft, top_cands = get_opening_height_refs(
                    view, op, level_z, vis_u_bounds=vis_u_arg
                )
                pairs = [(level_z, ref_lvl_el)]
                if (not is_door) and abs(ft_to_mm(sill_ft)) > 5.0 and is_valid_ref(r_bot):
                    pairs.append((zb, r_bot))
                if is_valid_ref(r_top) and zt < local_ceil_z - mm_to_ft(10.0):
                    pairs.append((zt, r_top))
                if is_door and extra_top_pairs:
                    for ep_z, ep_ref in extra_top_pairs:
                        if is_valid_ref(ep_ref) and ep_z < local_ceil_z - mm_to_ft(10.0):
                            pairs.append((ep_z, ep_ref))
                pairs.append((local_ceil_z, local_ceil_ref))
            else:
                top_cands = []

            if len(pairs) >= 3:
                min_gap_inside = paper_mm_to_ft(3.5, view)
                if side_flag == "left":
                    u_dim = u_left - paper_mm_to_ft(SIDE_LINING_DIM_PAPER_MM, view)
                    if left_dim_used:
                        u_dim += step_ft
                    left_dim_used = True
                elif side_flag == "right":
                    u_dim = u_right + paper_mm_to_ft(RIGHT_DIM_OFFSET_PAPER_MM, view)
                    if right_dim_used:
                        u_dim += step_ft
                    right_dim_used = True
                else:
                    if cw_host is not None:
                        cw_uvw = get_el_bb_uv(view, cw_host, prefer_view=True)
                        if cw_uvw:
                            cw_u0, cw_u1 = cw_uvw[0], cw_uvw[1]
                            cw_u0 = max(cw_u0, u_left_inner)
                            cw_u1 = min(cw_u1, u_right_inner)
                        else:
                            cw_u0, cw_u1 = u_left_inner, u_right_inner
                        door_mid = 0.5 * (u0 + u1)
                        cw_mid = 0.5 * (cw_u0 + cw_u1)
                        if has_multi_ceiling and (cw_u0 - u_left_inner) >= paper_mm_to_ft(4.5, view):
                            pref_u = cw_u0 - paper_mm_to_ft(4.0, view)
                        elif door_mid <= cw_mid:
                            pref_u = min(u1 + paper_mm_to_ft(4.5, view), cw_u1 - paper_mm_to_ft(4.0, view))
                        else:
                            pref_u = max(u0 - paper_mm_to_ft(4.5, view), cw_u0 + paper_mm_to_ft(4.0, view))
                        u_dim = _pick_clear_u_in_room(pref_u, u_left_inner + mm_to_ft(200.0), u_right_inner - mm_to_ft(200.0), used_inside_dim_us, min_gap_inside)
                        used_inside_dim_us.append(u_dim)
                    elif (
                        is_door
                        and front_openings_count == 1
                        and (not has_multi_ceiling)
                        and (not right_dim_used)
                        and (not has_right_side_lining)
                    ):
                        # Cửa đi đơn mặt chính khi bên phải trống và 1 độ cao trần (VD: 1 - a) -> đặt ngoài tường phải
                        u_dim = u_right + paper_mm_to_ft(RIGHT_DIM_OFFSET_PAPER_MM, view)
                        right_dim_used = True
                    elif is_door:
                        # Nhiều cửa mặt chính (VD: 3 - a, 2 - b) hoặc 2 bên đã kín (0 - a): đặt gọn sát cạnh cửa, tránh chồng dim
                        if front_openings_count >= 2:
                            if (cu0_op - u_left_inner) >= paper_mm_to_ft(4.5, view):
                                pref_u = cu0_op - paper_mm_to_ft(4.0, view)
                            elif (u_right_inner - cu1_op) >= paper_mm_to_ft(4.5, view):
                                pref_u = cu1_op + paper_mm_to_ft(4.0, view)
                            else:
                                pref_u = cu0_op + min(paper_mm_to_ft(5.0, view), 0.25 * (cu1_op - cu0_op))
                        else:
                            pref_u = cu0_op + min(paper_mm_to_ft(5.0, view), 0.25 * (cu1_op - cu0_op))
                        u_dim = _pick_clear_u_in_room(pref_u, u_left_inner + mm_to_ft(200.0), u_right_inner - mm_to_ft(200.0), used_inside_dim_us, min_gap_inside)
                        used_inside_dim_us.append(u_dim)
                    else:
                        # Cửa sổ mặt chính: ưu tiên đặt bên TRÁI cửa sổ tương tự cửa đi (Hình 1), thiếu chỗ mới sang phải/bên trong
                        if (cu0_op - u_left_inner) >= paper_mm_to_ft(4.5, view):
                            pref_u = cu0_op - paper_mm_to_ft(4.0, view)
                        elif (u_right_inner - cu1_op) >= paper_mm_to_ft(4.5, view):
                            pref_u = cu1_op + paper_mm_to_ft(4.0, view)
                        else:
                            pref_u = cu0_op + min(paper_mm_to_ft(5.0, view), 0.25 * (cu1_op - cu0_op))
                        u_dim = _pick_clear_u_in_room(pref_u, u_left_inner + mm_to_ft(200.0), u_right_inner - mm_to_ft(200.0), used_inside_dim_us, min_gap_inside)
                        used_inside_dim_us.append(u_dim)

                d_op = create_vertical_dim_from_refs(view, u_dim, pairs, dim_type=dim_type)
                # Kiểm tra nếu Revit bỏ sót đoạn -> thử các face ứng viên khác tại zt
                if d_op is not None and len(pairs) >= 3:
                    try:
                        doc.Regenerate()
                        cur_segs = d_op.NumberOfSegments if d_op.NumberOfSegments > 0 else 1
                        if cur_segs < (len(pairs) - 1) and top_cands:
                            for cand_ref in top_cands[1:]:
                                alt_pairs = [(p[0], cand_ref if (abs(p[0] - zt) < mm_to_ft(5.0)) else p[1]) for p in pairs]
                                d_alt = create_vertical_dim_from_refs(view, u_dim, alt_pairs, dim_type=dim_type)
                                if d_alt is not None:
                                    doc.Regenerate()
                                    alt_segs = d_alt.NumberOfSegments if d_alt.NumberOfSegments > 0 else 1
                                    if alt_segs > cur_segs:
                                        doc.Delete(d_op.Id)
                                        d_op = d_alt
                                        cur_segs = alt_segs
                                        if cur_segs >= (len(pairs) - 1):
                                            break
                                    else:
                                        doc.Delete(d_alt.Id)
                    except Exception:
                        pass
                if d_op is not None:
                    created_dims.append(d_op)

    # 2c. Dim CH bổ sung cho các bậc trần khác nhau khi phòng có NHIỀU ĐỘ CAO TRẦN (VD: 3 - a có CH2,600 / CH2,500 / CH2,400)
    if has_multi_ceiling and is_valid_ref(ref_lvl_el):
        dimmed_ch_heights = set([round(ft_to_mm(ceiling_segs[0]["z"]) / 5.0)])
        for idx in range(1, len(ceiling_segs)):
            seg = ceiling_segs[idx]
            h_key = round(ft_to_mm(seg["z"]) / 5.0)
            if h_key in dimmed_ch_heights:
                continue
            c_ref = seg["ref"]
            if not is_valid_ref(c_ref) and seg["el"] is not None:
                c_ref = get_host_face_ref(seg["el"], is_bottom=True)
            if not is_valid_ref(c_ref):
                continue

            is_last = (idx == len(ceiling_segs) - 1)
            if is_last and (not right_dim_used) and (not has_right_side_lining):
                u_ch_extra = u_right + paper_mm_to_ft(RIGHT_DIM_OFFSET_PAPER_MM, view)
                right_dim_used = True
            else:
                pref_u = seg["u0"] + paper_mm_to_ft(6.5, view)
                u_ch_extra = _pick_clear_u_in_room(
                    pref_u,
                    max(seg["u0"] + mm_to_ft(250.0), u_left_inner + mm_to_ft(250.0)),
                    min(seg["u1"] - mm_to_ft(250.0), u_right_inner - mm_to_ft(250.0)),
                    used_inside_dim_us,
                    paper_mm_to_ft(3.5, view)
                )
                used_inside_dim_us.append(u_ch_extra)

            d_ch_x = create_vertical_dim_from_refs(
                view, u_ch_extra, [(level_z, ref_lvl_el), (seg["z"], c_ref)], dim_type=dim_type, prefix_first="CH"
            )
            if d_ch_x is not None:
                dimmed_ch_heights.add(h_key)

    # 3a. Dim cho vật dụng có tên Family chứa chữ "ライニング"
    lining_side = None  # 'left', 'right', hoặc 'front'
    for el, box in visible_fixtures:
        fam = get_family_name(el)
        if LINING_KEYWORD not in fam:
            continue

        v_faces, h_faces = collect_element_face_refs_uv(view, el)
        u0, u1, z0, z1, _, _ = box
        cu0 = max(u0, u_left_inner)
        cu1 = min(u1, u_right_inner)
        is_side_profile = (cu1 - cu0) <= mm_to_ft(420.0)
        u_el_mid = 0.5 * (cu0 + cu1)
        if is_side_profile:
            lining_side = "right" if u_el_mid > u_mid_room else "left"
        else:
            lining_side = "front"

        # Dim chiều cao ライニング (VD: 900 từ 1FL lên mặt trên cùng)
        if is_valid_ref(ref_lvl_el) and h_faces:
            h_faces.sort(key=lambda x: x[0])
            top_z_f, top_ref_f = h_faces[-1][0], h_faces[-1][1]
            if top_z_f > level_z + mm_to_ft(50.0):
                if is_side_profile and (u_el_mid > u_mid_room):
                    if not right_dim_used:
                        u_dim_l = u_right + paper_mm_to_ft(SIDE_LINING_DIM_PAPER_MM, view)
                        right_dim_used = True
                    else:
                        u_dim_l = u_right + paper_mm_to_ft(RIGHT_DIM_OFFSET_PAPER_MM, view) + step_ft
                elif not left_dim_used:
                    u_dim_l = u_left - paper_mm_to_ft(SIDE_LINING_DIM_PAPER_MM, view)
                    left_dim_used = True
                else:
                    if (u_right_inner - cu1) >= mm_to_ft(500.0):
                        u_dim_l = cu1 + paper_mm_to_ft(5.5, view)
                    else:
                        u_dim_l = cu0 - paper_mm_to_ft(5.5, view)
                    used_inside_dim_us.append(u_dim_l)

                create_vertical_dim_from_refs(
                    view, u_dim_l, [(level_z, ref_lvl_el), (top_z_f, top_ref_f)], dim_type=dim_type
                )

        # Dim chiều dày ngang ライニング (VD: 110mm) — lọc mặt diện tích lớn tránh mép nắp nhô 10mm
        if v_faces and is_side_profile:
            inner_v = [
                f for f in v_faces
                if (u_left_inner - mm_to_ft(2.0)) <= f[0] <= (u_right_inner + mm_to_ft(2.0))
            ]
            use_v = inner_v if len(inner_v) >= 2 else v_faces
            max_area = max([f[2] for f in use_v]) if use_v else 0.0
            major_v = [f for f in use_v if f[2] >= max_area * 0.30] if max_area > 1e-6 else use_v
            if len(major_v) >= 2:
                use_v = major_v
            use_v.sort(key=lambda x: x[0])
            f_umin, ref_umin = use_v[0][0], use_v[0][1]
            f_umax, ref_umax = use_v[-1][0], use_v[-1][1]
            span_u = f_umax - f_umin
            if mm_to_ft(40.0) <= span_u <= mm_to_ft(400.0):
                v_hdim = (z1 + paper_mm_to_ft(3.5, view)) - view.Origin.Z
                d_h = create_horizontal_dim_safe(
                    view,
                    [{"u": f_umin, "ref": ref_umin}, {"u": f_umax, "ref": ref_umax}],
                    v_hdim,
                    dim_type=dim_type
                )
                if d_h is not None:
                    try:
                        doc.Regenerate()
                        disable_dimension_leader(d_h)
                        if d_h.IsTextPositionAdjustable():
                            tp = d_h.TextPosition
                            _, tp_v, tp_w = view_coords(view, tp)
                            clear_u = paper_mm_to_ft(1.0, view)
                            if u_el_mid <= u_mid_room:
                                u_text = f_umax + clear_u
                            else:
                                u_text = f_umin - clear_u
                            d_h.TextPosition = point_from_uv(view, u_text, tp_v, tp_w)
                    except Exception:
                        pass

    # 3b. Dim độ cao Railing (VD: 800mm từ 1FL đến đỉnh TopRail — 1 dim đại diện cho mỗi cao độ tay vịn trong view)
    rail_dim_u_map = {}  # rail_id -> u_dim (để đặt tag tay vịn ngay gần vị trí dim)
    if visible_railings and is_valid_ref(ref_lvl_el):
        visible_railings.sort(key=lambda item: (-(item[1][1] - item[1][0]), item[1][0]))
        dimmed_rail_heights = set()
        for r_el, r_box in visible_railings:
            ru0, ru1, rz0, rz1, _, _ = r_box
            expected_h = rz1 - level_z
            if expected_h <= mm_to_ft(150.0):
                continue
            h_key = round(ft_to_mm(expected_h) / 10.0)
            if h_key in dimmed_rail_heights:
                continue

            cand_refs = get_railing_top_dim_refs(view, r_el, rz1)
            if not cand_refs:
                continue

            # Chọn vị trí u thoáng gần tay vịn (cho phép dịch ra toàn lòng phòng để không đè lên dim cửa/cửa sổ bên cạnh)
            if (ru1 - ru0) >= mm_to_ft(500.0):
                pref_u = ru0 + min(paper_mm_to_ft(4.5, view), 0.35 * (ru1 - ru0))
            else:
                r_mid = 0.5 * (ru0 + ru1)
                if r_mid <= u_mid_room:
                    pref_u = ru1 + paper_mm_to_ft(4.0, view)
                else:
                    pref_u = ru0 - paper_mm_to_ft(4.0, view)
            u_rdim = _pick_clear_u_in_room(
                pref_u,
                u_left_inner + mm_to_ft(250.0),
                u_right_inner - mm_to_ft(250.0),
                used_inside_dim_us,
                paper_mm_to_ft(3.5, view)
            )
            for cref_r in cand_refs[:12]:
                d_r = create_vertical_dim_from_refs(
                    view, u_rdim, [(level_z, ref_lvl_el), (rz1, cref_r)], dim_type=dim_type
                )
                if d_r is not None:
                    try:
                        doc.Regenerate()
                        val_r = d_r.Value
                        if val_r is not None and val_r > mm_to_ft(100.0) and abs(val_r - expected_h) <= mm_to_ft(60.0):
                            dimmed_rail_heights.add(h_key)
                            used_inside_dim_us.append(u_rdim)
                            rail_dim_u_map[el_uid(r_el)] = u_rdim
                            break
                        else:
                            doc.Delete(d_r.Id)
                    except Exception:
                        try:
                            doc.Delete(d_r.Id)
                        except Exception:
                            pass

    # 3c. Đặt Multi-Category Tag (dタグ_マルチカテゴリ :: 名称 1.3) cho vật dụng thấy rõ (gồm Plumbing, Casework, Railing...)
    if multicat_tag_sym:
        taggable = []
        seen_railing_names = set()

        # Đưa Railing đã dim lên trước để gắn 1 tag đại diện duy nhất cho mỗi tên 仕様 名称 của Railing
        ordered_fixtures = sorted(
            visible_fixtures,
            key=lambda item: (0 if (el_uid(item[0]) in rail_dim_u_map) else 1, item[1][0])
        )
        for el, box in ordered_fixtures:
            et = get_element_type_obj(el)
            name_val = get_param_str(el, MULTICAT_NAME_PARAM) or get_param_str(et, MULTICAT_NAME_PARAM)
            if not name_val:
                continue
            if is_railing_elem(el):
                if name_val in seen_railing_names:
                    continue
                seen_railing_names.add(name_val)
            taggable.append((el, box, name_val))

        # Sắp xếp từ trái sang phải, ưu tiên ライニング trước để xếp tầng leader gọn gàng
        taggable.sort(key=lambda item: (0 if (LINING_KEYWORD in get_family_name(item[0])) else 1, item[1][0], item[1][2]))

        high_right_idx = 0
        high_inside_idx = 0
        used_bottom_tag_us = []
        min_bottom_tag_gap = paper_mm_to_ft(8.0, view)

        for el, box, _ in taggable:
            u0, u1, z0, z1, _, _ = box
            cu0 = max(u0, u_left_inner)
            cu1 = min(u1, u_right_inner)
            u_el = 0.5 * (cu0 + cu1)
            local_ceil_z, _ = _get_local_ceil(u_el)

            is_lining = (LINING_KEYWORD in get_family_name(el))
            is_rail = is_railing_elem(el)
            is_case = is_casework_elem(el)
            is_grab_bar = (u"手摺" in get_family_name(el))
            local_floor_seg = get_segment_at_u(u_el, floor_segs)
            local_floor_z = local_floor_seg["z"] if local_floor_seg else level_z
            # Các đối tượng kéo tag xuống sát dưới sàn cục bộ (local_floor_z - 130mm): TOLET, Casework (cao to), Railing (tay vin), tay vịn gắn tường (手摺)
            is_low_floor = (z0 <= local_floor_z + mm_to_ft(150.0)) and (z1 <= local_floor_z + mm_to_ft(720.0)) and (not is_lining)
            is_bottom_tag = is_low_floor or is_rail or is_grab_bar or (is_case and z0 <= local_floor_z + mm_to_ft(250.0))

            if is_bottom_tag:
                rail_tag_dir = 1
                if is_rail:
                    u_rdim = rail_dim_u_map.get(el_uid(el), None)
                    # Neo leader đúng vào thân thanh tay vịn thực tế [cu0, cu1] và tách khỏi đường dim 800 (Hình 2 & Hình 7)
                    pad_r = min(mm_to_ft(60.0), 0.20 * max(cu1 - cu0, mm_to_ft(20.0)))
                    r_lo = cu0 + pad_r
                    r_hi = cu1 - pad_r
                    if r_lo > r_hi:
                        r_lo = r_hi = 0.5 * (cu0 + cu1)

                    if u_rdim is not None:
                        sep_ft = paper_mm_to_ft(4.5, view)
                        if (cu0 - mm_to_ft(50.0)) <= u_rdim <= (cu1 + mm_to_ft(50.0)):
                            if u_rdim + sep_ft <= r_hi:
                                u_anchor = u_rdim + sep_ft
                                rail_tag_dir = 1
                            elif u_rdim - sep_ft >= r_lo:
                                u_anchor = u_rdim - sep_ft
                                rail_tag_dir = -1
                            else:
                                if abs(r_hi - u_rdim) >= abs(u_rdim - r_lo):
                                    u_anchor = r_hi
                                    rail_tag_dir = 1
                                else:
                                    u_anchor = r_lo
                                    rail_tag_dir = -1
                        else:
                            # Đường dim 800 nằm ngoài thanh tay vịn -> gắn leader vào phần thoáng trên thân thanh tay vịn (né dim cửa kề bên)
                            pref_anchor = (r_lo + 0.35 * (r_hi - r_lo)) if u_rdim > r_hi else (r_hi - 0.35 * (r_hi - r_lo))
                            u_anchor = _pick_clear_u_in_room(pref_anchor, r_lo, r_hi, used_inside_dim_us, paper_mm_to_ft(2.5, view))
                            rail_tag_dir = 1 if (u_anchor <= u_mid_room) else -1
                    else:
                        u_anchor = _pick_clear_u_in_room(0.5 * (r_lo + r_hi), r_lo, r_hi, used_inside_dim_us, paper_mm_to_ft(2.5, view))
                        rail_tag_dir = 1
                    u_el = min(max(u_anchor, r_lo), r_hi)
                    z_end = z1 - mm_to_ft(15.0)
                elif is_grab_bar:
                    z_end = z0 + mm_to_ft(30.0)
                elif is_case:
                    # Gắn đầu leader vào phần thấp mặt trước quầy Casework (đúng mẫu A17-3 'cao to')
                    z_end = z0 + min(mm_to_ft(220.0), 0.30 * max(z1 - z0, mm_to_ft(100.0)))
                else:
                    z_end = z0 + 0.35 * (z1 - z0)

                # Tính cao độ sàn cục bộ tại đúng điểm neo u_el cuối cùng (tránh lấy nhầm sàn bậc khác với Railing dài)
                local_floor_seg = get_segment_at_u(u_el, floor_segs)
                local_floor_z = local_floor_seg["z"] if local_floor_seg else level_z
                z_head = local_floor_z - paper_mm_to_ft(1.3, view)

                if is_rail:
                    if rail_tag_dir >= 0:
                        pref_elb = u_el + paper_mm_to_ft(3.5, view)
                        pref_head = pref_elb + paper_mm_to_ft(4.5, view)
                    else:
                        pref_elb = u_el - paper_mm_to_ft(3.5, view)
                        pref_head = pref_elb - paper_mm_to_ft(4.5, view)
                elif u_el > u_mid_room:
                    pref_elb = u_el - paper_mm_to_ft(3.0, view)
                    pref_head = pref_elb - paper_mm_to_ft(5.0, view)
                else:
                    pref_elb = u_el + paper_mm_to_ft(2.5, view)
                    pref_head = pref_elb + paper_mm_to_ft(4.5, view)

                # Tránh chồng chữ ngang với các tag khác trên cùng hàng dưới 1FL mà không cắt chéo leader tag bên cạnh (Hình 7)
                u_head = pref_head
                u_elbow = pref_elb
                if _has_close_u(u_head, used_bottom_tag_us, min_bottom_tag_gap):
                    # Ưu tiên dịch thêm theo đúng hướng leader hiện tại để không bắt chéo qua leader của tag bên cạnh
                    dir_sign = 1.0 if pref_head >= u_el else -1.0
                    shifted = False
                    for step_k in range(1, 8):
                        cand_head = pref_head + dir_sign * paper_mm_to_ft(2.5 * step_k, view)
                        if (u_left - mm_to_ft(500.0)) <= cand_head <= (u_right + mm_to_ft(500.0)) and (not _has_close_u(cand_head, used_bottom_tag_us, min_bottom_tag_gap)):
                            u_head = cand_head
                            u_elbow = u_head - dir_sign * paper_mm_to_ft(4.5, view)
                            shifted = True
                            break
                    if not shifted:
                        alt_elb = u_el - dir_sign * paper_mm_to_ft(2.5, view)
                        alt_head = alt_elb - dir_sign * paper_mm_to_ft(4.5, view)
                        if not _has_close_u(alt_head, used_bottom_tag_us, min_bottom_tag_gap):
                            u_elbow = alt_elb
                            u_head = alt_head
                        else:
                            u_head = _pick_clear_u_in_room(pref_head, u_left - mm_to_ft(500.0), u_right + mm_to_ft(500.0), used_bottom_tag_us, min_bottom_tag_gap)
                            u_elbow = u_head - dir_sign * paper_mm_to_ft(4.5, view)
                used_bottom_tag_us.append(u_head)
            elif is_lining and lining_side == "left":
                z_end = z0 + 0.35 * (z1 - z0)
                z_head = min_floor_z - paper_mm_to_ft(1.5, view)
                u_elbow = u_left - paper_mm_to_ft(2.3, view)
                u_head = u_elbow - paper_mm_to_ft(5.0, view)
                used_bottom_tag_us.append(u_head)
            elif (lining_side == "right") or (u_el > u_right_inner - mm_to_ft(500.0)):
                z_end = (z0 + 0.65 * (z1 - z0)) if is_lining else (0.5 * (z0 + z1))
                z_head = min(
                    level_z + paper_mm_to_ft(12.2 + 5.0 * high_right_idx, view),
                    local_ceil_z - paper_mm_to_ft(2.5, view)
                )
                high_right_idx += 1
                u_elbow = u_right + paper_mm_to_ft(2.4, view)
                u_head = u_elbow + paper_mm_to_ft(5.5, view)
            else:
                z_end = (z1 - mm_to_ft(20.0)) if is_lining else (0.5 * (z0 + z1))
                z_head = min(
                    max(z1 + paper_mm_to_ft(3.5, view), level_z + paper_mm_to_ft(13.0, view))
                    + paper_mm_to_ft(5.0 * high_inside_idx, view),
                    local_ceil_z - paper_mm_to_ft(2.5, view)
                )
                high_inside_idx += 1
                u_elbow = u_el + paper_mm_to_ft(3.0, view)
                u_head = u_elbow + paper_mm_to_ft(5.5, view)

            pt_head = point_from_uz(view, u_head, z_head, 0.0)
            el_tag_ref = make_element_ref(el)
            tg = None
            if is_valid_ref(el_tag_ref):
                try:
                    tg = IndependentTag.Create(
                        doc,
                        multicat_tag_sym.Id,
                        view.Id,
                        el_tag_ref,
                        True,
                        TagOrientation.Horizontal,
                        pt_head
                    )
                except Exception:
                    tg = None

                if tg is None:
                    try:
                        tg = IndependentTag.Create(
                            doc,
                            view.Id,
                            el_tag_ref,
                            True,
                            TagMode.TM_ADDBY_MULTICATEGORY,
                            TagOrientation.Horizontal,
                            pt_head
                        )
                        if tg and tg.GetTypeId() != multicat_tag_sym.Id:
                            tg.ChangeTypeId(multicat_tag_sym.Id)
                    except Exception:
                        tg = None

            if tg:
                try:
                    tg.LeaderEndCondition = LeaderEndCondition.Free
                    pt_end = point_from_uz(view, u_el, z_end, 0.0)
                    pt_elbow = point_from_uz(view, u_elbow, z_head, 0.0)
                    tg.TagHeadPosition = pt_head
                    if hasattr(tg, "GetTaggedReferences"):
                        for tr in tg.GetTaggedReferences():
                            try:
                                tg.SetLeaderEnd(tr, pt_end)
                                tg.SetLeaderElbow(tr, pt_elbow)
                            except Exception:
                                pass
                    else:
                        try:
                            tg.LeaderEnd = pt_end
                            tg.LeaderElbow = pt_elbow
                        except Exception:
                            pass
                    tg.TagHeadPosition = pt_head
                except Exception:
                    pass
    else:
        output.print_md(
            u"  - *Cảnh báo:* Không tìm thấy Multi-Category Tag `{}` :: `{}` trong project.".format(
                MULTICAT_TAG_FAMILY, MULTICAT_TAG_TYPE
            )
        )

    return created_dims


def create_room_dimensions(
    view, cut_items, outer_refs, grid_infos, inner_bounds,
    level_z, min_floor_z, ceiling_segs, level_elem, dim_type
):
    u_left = inner_bounds["u_left"]
    created_dims = []

    left_ceil_seg = ceiling_segs[0]
    ceiling_bottom_z = left_ceil_seg["z"]
    target_ceiling = left_ceil_seg["el"]
    ceiling_face_ref = left_ceil_seg["ref"]

    ceil_refs = collect_horizontal_face_refs(view, [target_ceiling]) if target_ceiling else []
    scan_elems = [item[0] for item in cut_items]
    floors = collect_cat_in_view(view, BuiltInCategory.OST_Floors)
    scan_elems.extend(floors)
    if not ceil_refs:
        ceilings = collect_cat_in_view(view, BuiltInCategory.OST_Ceilings)
        scan_elems.extend(ceilings)

    horiz_refs = collect_horizontal_face_refs(view, scan_elems)

    ref_lvl_el = get_level_reference(view, level_elem)
    ref_lvl_face = find_best_face_ref_near_z(horiz_refs, level_z, tol_mm=35.0)
    ref_lvl = (level_z, ref_lvl_el) if is_valid_ref(ref_lvl_el) else ref_lvl_face

    # Làm mới HostObjectUtils.GetBottomFaces cho toàn bộ các đoạn trần sau Regenerate
    for seg in ceiling_segs:
        if seg["el"] is not None:
            href = get_host_face_ref(seg["el"], is_bottom=True)
            if is_valid_ref(href):
                seg["ref"] = href

    host_ceil_ref = left_ceil_seg["ref"]
    if is_valid_ref(host_ceil_ref):
        ref_ceil = (ceiling_bottom_z, host_ceil_ref)
    elif is_valid_ref(ceiling_face_ref):
        ref_ceil = (ceiling_bottom_z, ceiling_face_ref)
    else:
        ref_ceil = find_best_face_ref_near_z(
            ceil_refs if ceil_refs else horiz_refs,
            ceiling_bottom_z,
            tol_mm=35.0,
            prefer_downward=True
        )

    working_lvl_ref = ref_lvl[1] if ref_lvl else None
    working_ceil_ref = ref_ceil[1] if ref_ceil else None

    if ref_lvl and ref_ceil:
        u_ch = u_left - paper_mm_to_ft(CH_DIM_OFFSET_PAPER_MM, view)
        d_ch = create_vertical_dim_from_refs(view, u_ch, [ref_lvl, ref_ceil], dim_type=dim_type, prefix_first="CH")
        if d_ch is None and ref_lvl_face and ref_lvl_face != ref_lvl:
            d_ch = create_vertical_dim_from_refs(view, u_ch, [ref_lvl_face, ref_ceil], dim_type=dim_type, prefix_first="CH")
            if d_ch is not None:
                working_lvl_ref = ref_lvl_face[1]
        if d_ch is None:
            alt_ceil = find_best_face_ref_near_z(horiz_refs, ceiling_bottom_z, tol_mm=35.0, prefer_downward=True)
            if alt_ceil:
                for cand_l in (ref_lvl, ref_lvl_face):
                    if cand_l:
                        d_ch = create_vertical_dim_from_refs(view, u_ch, [cand_l, alt_ceil], dim_type=dim_type, prefix_first="CH")
                        if d_ch is not None:
                            working_lvl_ref = cand_l[1]
                            working_ceil_ref = alt_ceil[1]
                            break

    v_base_view = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, min_floor_z))[1]
    v_dim_upper = v_base_view - paper_mm_to_ft(DIM_BELOW_LEVEL_1_PAPER_MM, view)
    v_dim_bottom = v_dim_upper - paper_mm_to_ft(DIM_LAYER_STEP_PAPER_MM, view)

    if len(outer_refs) >= 2:
        r_left = outer_refs[0]
        r_right = outer_refs[-1]

        create_horizontal_dim_safe(view, [r_left, r_right], v_dim_bottom, dim_type=dim_type)

        mid_grids = [
            gi for gi in grid_infos
            if r_left["u"] + mm_to_ft(5) < gi["u"] < r_right["u"] - mm_to_ft(5)
            and is_valid_ref(gi["ref"])
        ]

        combined_map = {}
        for item in [r_left, r_right] + mid_grids:
            if is_valid_ref(item.get("ref")):
                key = round(ft_to_mm(item["u"]), 1)
                combined_map[key] = {"u": item["u"], "ref": item["ref"]}

        sorted_pts = sorted(combined_map.values(), key=lambda x: x["u"])
        if len(sorted_pts) >= 3:
            d_up = create_horizontal_dim_safe(view, sorted_pts, v_dim_upper, dim_type=dim_type)
            if d_up is not None:
                created_dims.append(d_up)

    return created_dims, working_ceil_ref, working_lvl_ref


# ==============================================================================
# TỰ ĐỘNG ĐẶT ROOM TAG CHO VIEW CÓ CHỨA _A / _ A / -a / - a
# ==============================================================================
def should_add_room_tag_for_view(view):
    if view is None:
        return False
    vname = to_unicode(view.Name)
    # Chuẩn hóa dấu gạch ngang/gạch dưới toàn giác (fullwidth) và khoảng trắng tiếng Nhật
    norm = (
        vname
        .replace(u"\uff0d", u"-")
        .replace(u"\u2212", u"-")
        .replace(u"\u2010", u"-")
        .replace(u"\u2013", u"-")
        .replace(u"\u2014", u"-")
        .replace(u"\u30fc", u"-")
        .replace(u"\uff3f", u"_")
        .replace(u"\u3000", u" ")
    )
    return bool(re.search(r"(?:_|-) ?[aA](?![a-zA-Z0-9])", norm))


def get_room_tag_type(fam_name=ROOM_TAG_FAMILY, type_name=ROOM_TAG_TYPE):
    t_fam = normalize_spaces(fam_name)
    t_typ = normalize_spaces(type_name)
    fallback_same_fam = None
    try:
        syms = FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_RoomTags).OfClass(FamilySymbol).ToElements()
    except Exception:
        syms = []
    for sym in syms:
        try:
            if normalize_spaces(sym.FamilyName) == t_fam:
                sn = normalize_spaces(get_el_name(sym))
                if sn == t_typ:
                    return sym
                if fallback_same_fam is None:
                    fallback_same_fam = sym
        except Exception:
            continue
    return fallback_same_fam


def _get_view_phase(view):
    try:
        p = view.get_Parameter(BuiltInParameter.VIEW_PHASE)
        if p and p.HasValue:
            pid = p.AsElementId()
            if pid and eid_int(pid) > 0:
                return doc.GetElement(pid)
    except Exception:
        pass
    return None


def find_room_for_elevation(view, left_b, right_b, level_z):
    """Tìm Room thuộc Elevation view hiện tại (hỗ trợ cả Host Room và Linked Room). Trả về (room, ctx, pt_world)."""
    u_lo = left_b[1]
    u_hi = right_b[0]
    if u_hi <= u_lo:
        u_lo, u_hi = left_b[0], right_b[1]

    z_probe = level_z + mm_to_ft(1000.0)
    probe_pts = []
    for wf in (-100.0, -400.0, -900.0, 50.0, -1500.0):
        for uf in (0.5, 0.3, 0.7):
            uu = u_lo + (u_hi - u_lo) * uf
            probe_pts.append(point_from_uz(view, uu, z_probe, mm_to_ft(wf)))

    view_phase = _get_view_phase(view)

    # 1. Tìm trong file Host trước
    for pt in probe_pts:
        rm = None
        if view_phase is not None:
            try:
                rm = doc.GetRoomAtPoint(pt, view_phase)
            except Exception:
                rm = None
        if rm is None:
            try:
                rm = doc.GetRoomAtPoint(pt)
            except Exception:
                rm = None
        if rm is not None and getattr(rm, "Area", 0.0) > 1e-6:
            return rm, None, pt

    # Fallback Host: duyệt danh sách Room Host kiểm tra IsPointInRoom
    try:
        host_rooms = [
            r for r in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_Rooms).WhereElementIsNotElementType().ToElements()
            if getattr(r, "Area", 0.0) > 1e-6
        ]
    except Exception:
        host_rooms = []
    for pt in probe_pts:
        for r in host_rooms:
            try:
                if r.IsPointInRoom(pt):
                    return r, None, pt
            except Exception:
                continue

    # 2. Tìm trong các file Revit Link đang hiển thị trong view
    for ctx in _ACTIVE_LINK_CTXS:
        ldoc = ctx["link_doc"]
        inv_tf = ctx["inv_tf"]
        for pt in probe_pts:
            pt_l = inv_tf.OfPoint(pt)
            rm = None
            try:
                rm = ldoc.GetRoomAtPoint(pt_l)
            except Exception:
                rm = None
            if rm is not None and getattr(rm, "Area", 0.0) > 1e-6:
                register_el_ctx(rm, ctx)
                return rm, ctx, pt

        # Fallback Link: kiểm tra IsPointInRoom cho các Room có Area > 0
        try:
            lrooms = [
                r for r in FilteredElementCollector(ldoc).OfCategory(BuiltInCategory.OST_Rooms).WhereElementIsNotElementType().ToElements()
                if getattr(r, "Area", 0.0) > 1e-6
            ]
        except Exception:
            lrooms = []
        for pt in probe_pts:
            pt_l = inv_tf.OfPoint(pt)
            for r in lrooms:
                try:
                    if r.IsPointInRoom(pt_l):
                        register_el_ctx(r, ctx)
                        return r, ctx, pt
                except Exception:
                    continue

    return None, None, None


def get_sheet_frame_left_u_in_view(view, offset_paper_mm=3.0):
    """
    Tính tọa độ U trong Elevation view tương ứng với vị trí:
    (mép trái khung sheet bên trong TitleBlock) + offset_paper_mm (VD: 3mm trên khổ giấy).
    Trả về float (feet) hoặc None nếu view chưa được đặt lên Sheet.
    """
    target_vp = None
    try:
        for vp in FilteredElementCollector(doc).OfClass(DB.Viewport).ToElements():
            if vp.ViewId == view.Id:
                target_vp = vp
                break
    except Exception:
        target_vp = None

    if target_vp is None:
        return None

    sheet = doc.GetElement(target_vp.SheetId)
    if sheet is None:
        return None

    # 1. Tìm TitleBlock trên Sheet và xác định đường viền khung trong bên trái (khung sheet)
    tbs = list(
        FilteredElementCollector(doc, sheet.Id)
        .OfCategory(BuiltInCategory.OST_TitleBlocks)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    if not tbs:
        return None

    tb = tbs[0]
    tb_bb = tb.get_BoundingBox(sheet) or tb.get_BoundingBox(None)
    if not tb_bb:
        return None

    tb_min_x = tb_bb.Min.X
    tb_height = tb_bb.Max.Y - tb_bb.Min.Y
    if tb_height <= mm_to_ft(50.0):
        return None

    cand_xs = []

    def _scan_tb_geom(geom):
        if not geom:
            return
        for obj in geom:
            if isinstance(obj, DB.GeometryInstance):
                _scan_tb_geom(obj.GetInstanceGeometry())
            elif isinstance(obj, DB.Line):
                p0 = obj.GetEndPoint(0)
                p1 = obj.GetEndPoint(1)
                if abs(p0.X - p1.X) <= mm_to_ft(0.5) and abs(p1.Y - p0.Y) >= 0.45 * tb_height:
                    x_val = 0.5 * (p0.X + p1.X)
                    if (tb_min_x - mm_to_ft(1.0)) <= x_val <= (tb_min_x + mm_to_ft(45.0)):
                        cand_xs.append(x_val)
            elif isinstance(obj, DB.Solid) and obj.Volume > 1e-12:
                for edge in obj.Edges:
                    try:
                        c = edge.AsCurve()
                        if isinstance(c, DB.Line):
                            p0 = c.GetEndPoint(0)
                            p1 = c.GetEndPoint(1)
                            if abs(p0.X - p1.X) <= mm_to_ft(0.5) and abs(p1.Y - p0.Y) >= 0.45 * tb_height:
                                x_val = 0.5 * (p0.X + p1.X)
                                if (tb_min_x - mm_to_ft(1.0)) <= x_val <= (tb_min_x + mm_to_ft(45.0)):
                                    cand_xs.append(x_val)
                    except Exception:
                        continue

    for use_sheet_view in (True, False):
        try:
            opt = Options()
            opt.ComputeReferences = False
            opt.IncludeNonVisibleObjects = False
            if use_sheet_view:
                opt.View = sheet
            else:
                opt.DetailLevel = DB.ViewDetailLevel.Fine
            _scan_tb_geom(tb.get_Geometry(opt))
            if cand_xs:
                break
        except Exception:
            continue

    frame_left_x = max(cand_xs) if cand_xs else tb_min_x
    sheet_target_x = frame_left_x + mm_to_ft(offset_paper_mm)

    # 2. Chuyển đổi Sheet X -> View U bằng Transform chính xác của Viewport (Revit 2022+)
    try:
        if hasattr(target_vp, "GetProjectionToSheetTransform") and hasattr(view, "GetModelToProjectionTransforms"):
            p2s = target_vp.GetProjectionToSheetTransform()
            m2p_list = view.GetModelToProjectionTransforms()
            if p2s is not None and m2p_list and m2p_list.Count > 0:
                m2p = m2p_list[0].GetModelToProjectionTransform()
                pt0 = point_from_uv(view, 0.0, 0.0, 0.0)
                pt1 = point_from_uv(view, 1.0, 0.0, 0.0)
                sx0 = p2s.OfPoint(m2p.OfPoint(pt0)).X
                sx1 = p2s.OfPoint(m2p.OfPoint(pt1)).X
                scale_x = sx1 - sx0
                if abs(scale_x) > 1e-8:
                    return (sheet_target_x - sx0) / scale_x
    except Exception:
        pass

    return None


def place_room_tag_for_view(view, inner_bounds, left_b, right_b, level_z, max_ceil_z, room_tag_type):
    """
    Với các view có tên chứa _A / _ A / -a / - a:
    - Tạo (hoặc cập nhật) Room Tag (dタグ_部屋_仕上_リスト_2段_備考欄) cho Room trong view (Host hoặc Link).
    - Căn mép trái Room Tag cách khung sheet 3mm (trên khổ giấy).
    - Căn mép trên Room Tag bằng đúng mép trên Crop View của view đó.
    """
    if not should_add_room_tag_for_view(view):
        return
    if room_tag_type is None:
        return

    # Kiểm tra xem view đã có sẵn RoomTag cùng family chưa để tránh tạo trùng
    t_fam = normalize_spaces(room_tag_type.FamilyName)
    rtag = None
    try:
        existing_rtags = list(
            FilteredElementCollector(doc, view.Id)
            .OfCategory(BuiltInCategory.OST_RoomTags)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        for etg in existing_rtags:
            try:
                rt_type = doc.GetElement(etg.GetTypeId())
                if rt_type and normalize_spaces(rt_type.FamilyName) == t_fam:
                    rtag = etg
                    break
            except Exception:
                continue
    except Exception:
        pass

    if rtag is None:
        rm, rm_ctx, pt_w = find_room_for_elevation(view, left_b, right_b, level_z)
        if rm is None:
            return
        if rm_ctx is not None:
            link_eid = DB.LinkElementId(rm_ctx["link_inst"].Id, rm.Id)
        else:
            link_eid = DB.LinkElementId(rm.Id)

        try:
            rtag = doc.Create.NewRoomTag(link_eid, DB.UV(pt_w.X, pt_w.Y), view.Id)
        except Exception:
            try:
                rtag = doc.Create.NewRoomTag(link_eid, DB.UV(0.0, 0.0), view.Id)
            except Exception:
                rtag = None

    if rtag is None:
        return

    try:
        if rtag.GetTypeId() != room_tag_type.Id:
            rtag.ChangeTypeId(room_tag_type.Id)
    except Exception:
        try:
            rtag.RoomTagType = room_tag_type
        except Exception:
            pass

    try:
        rtag.HasLeader = False
    except Exception:
        pass

    # Mép trên Crop View và mép trái Crop View hiện tại
    target_v_top = None
    u_crop_left = inner_bounds["u_left"]
    try:
        if view.CropBox:
            c_u0_now, _, _, target_v_top, _, _ = get_bb_corners_uv(view, view.CropBox)
            u_crop_left = c_u0_now
    except Exception:
        target_v_top = None
    if target_v_top is None:
        v_top_ceil = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, max_ceil_z))[1]
        target_v_top = v_top_ceil + paper_mm_to_ft(CROP_TOP_PAPER_MM, view)

    # Mép trái Room Tag cách mép trái Crop View 6,500mm ở tỉ lệ 1:100 (65.0mm × view.Scale)
    target_u_left = u_crop_left - paper_mm_to_ft(ROOM_TAG_CROP_LEFT_PAPER_MM, view)

    # Nếu Annotation Crop đang bật, mở rộng lề trái để Room Tag không bị cắt mất
    try:
        p_ac = view.get_Parameter(BuiltInParameter.VIEWER_ANNOTATION_CROP_ACTIVE)
        if p_ac and p_ac.AsInteger() == 1 and target_u_left < u_crop_left:
            need_paper = (u_crop_left - target_u_left) / float(max(view.Scale, 1)) + mm_to_ft(5.0)
            csm = view.GetCropRegionShapeManager()
            if csm and csm.LeftAnnotationCropOffset < need_paper:
                csm.LeftAnnotationCropOffset = need_paper
    except Exception:
        pass

    # Đo BoundingBox thực tế của RoomTag trên view và dịch chính xác tới mép trái & mép trên mục tiêu (2 lượt đảm bảo 0 sai số)
    r_dir = view.RightDirection.Normalize()
    u_dir = view.UpDirection.Normalize()
    rt_v_mid = None
    for _ in range(2):
        try:
            doc.Regenerate()
        except Exception:
            pass
        bb_rt = rtag.get_BoundingBox(view)
        if not bb_rt:
            break
        rt_u0, rt_u1, rt_v0, rt_v1, _, _ = get_bb_corners_uv(view, bb_rt)
        du = target_u_left - rt_u0
        dv = target_v_top - rt_v1
        rt_v_mid = 0.5 * (rt_v0 + rt_v1) + dv
        if abs(du) <= mm_to_ft(0.5) and abs(dv) <= mm_to_ft(0.5):
            break
        delta = r_dir * du + u_dir * dv
        moved = False
        try:
            if rtag.Location is not None:
                moved = bool(rtag.Location.Move(delta))
        except Exception:
            moved = False
        if not moved:
            try:
                DB.ElementTransformUtils.MoveElement(doc, rtag.Id, delta)
            except Exception:
                break

    # Bật leader nằm ngang thẳng hàng (ngang đúng giữa thân bảng Room Tag), kết thúc cách mép trái Crop View 500mm vào trong phòng
    try:
        doc.Regenerate()
        bb_rt_final = rtag.get_BoundingBox(view)
        if bb_rt_final:
            _, _, rvf0, rvf1, _, _ = get_bb_corners_uv(view, bb_rt_final)
            rt_v_mid = 0.5 * (rvf0 + rvf1)

        saved_head = rtag.TagHeadPosition
        rtag.HasLeader = True
        doc.Regenerate()

        if saved_head is not None and rtag.TagHeadPosition.DistanceTo(saved_head) > mm_to_ft(0.5):
            rtag.TagHeadPosition = saved_head
            doc.Regenerate()

        u_end = u_crop_left + mm_to_ft(ROOM_TAG_LEADER_INSET_MM)
        if right_b[0] > left_b[1] + mm_to_ft(100.0):
            u_end = min(u_end, right_b[0] - mm_to_ft(50.0))

        u_head, v_head, w_head = view_coords(view, rtag.TagHeadPosition)
        try:
            _, _, w_end = view_coords(view, rtag.LeaderEnd)
        except Exception:
            w_end = w_head

        v_floor = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, level_z))[1]
        v_ceil = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, max_ceil_z))[1]
        v_ldr = rt_v_mid if rt_v_mid is not None else v_head
        if v_ldr < v_floor + mm_to_ft(50.0):
            v_ldr = v_floor + mm_to_ft(50.0)
        elif v_ldr > v_ceil - mm_to_ft(50.0):
            v_ldr = v_ceil - mm_to_ft(50.0)

        pt_end = point_from_uv(view, u_end, v_ldr, w_end)
        try:
            rtag.HasElbow = False
        except Exception:
            pass
        rtag.LeaderEnd = pt_end
        try:
            if rtag.HasElbow:
                rtag.LeaderElbow = point_from_uv(view, 0.5 * (u_head + u_end), v_ldr, w_end)
        except Exception:
            pass
    except Exception:
        pass


# ==============================================================================
# ĐIỀU PHỐI CHÍNH
# ==============================================================================
def process_elevation(
    view, mask_line_style, dim_type, door_tag_sym, window_tag_sym, multicat_tag_sym, room_tag_type=None
):
    refresh_link_contexts(view)
    cut_items, n_walls, n_parts = step1_find_cut_walls_and_parts(view)
    if len(cut_items) < 2:
        output.print_md(
            u"- **{}**: Không tìm thấy đủ 2 biên tường/Part/Room Separator bị cắt ngang trong view (Walls: `{}`, Parts: `{}`).".format(
                to_unicode(view.Name), n_walls, n_parts
            )
        )
        return None

    left_el, left_b, right_el, right_b = step2_find_two_outer_cut_walls_near_crop(view, cut_items)
    left_is_rs = is_room_sep_el(left_el)
    right_is_rs = is_room_sep_el(right_el)
    level_z, level_elem = get_view_level_z(view, [left_el, right_el])
    ceiling_segs = get_ceiling_segments_in_room(view, level_z, left_b, right_b, [left_el, right_el])
    floor_segs = get_floor_segments_in_room(view, level_z, left_b, right_b)
    max_ceil_z = max([cs["z"] for cs in ceiling_segs])

    built = step3_4_5_build_inner_and_outer_loops(view, left_b, right_b, level_z, floor_segs, ceiling_segs)
    if not built or not built[0]:
        output.print_md(u"- **{}**: Biên dạng trong không hợp lệ để tạo Masking Region.".format(to_unicode(view.Name)))
        return None

    inner_loop, outer_loop, inner_bounds, outer_bounds = built
    grid_infos = get_grids_in_view(view)

    # 1. Crop View phía trên cách độ cao trần cao nhất 3.0mm × Scale (300mm ở tỉ lệ 1:100), đáy dưới Level 150mm
    adjust_crop_box_top(view, inner_bounds, level_z, max_ceil_z)

    # 2. Căn chỉnh Level & Grid rồi Regenerate để hình học & crop view cập nhật trước khi tạo Dim
    # (Lưu ý: Tạo Masking Region SAU khi đã tạo hết Dimension để mặt đáy Trần không bị Masking Region che mất khi dim!)
    adjust_level_extent_left(view, level_elem, inner_bounds, level_z)
    adjust_grid_extents_for_elevation(view, grid_infos, inner_bounds, level_z)
    try:
        doc.Regenerate()
    except Exception:
        pass

    # 3. Vẽ tim tường / đường biên Room Separator bằng Detail Line 1TS02-1
    outer_refs = create_outer_wall_centerlines(
        view, left_el, left_b, right_el, right_b, outer_bounds, grid_infos
    )

    # 4. Dim tổng phòng (CH trần trái & dim ngang chân tường/trục)
    room_multi_dims, resolved_ceil_ref, resolved_lvl_ref = create_room_dimensions(
        view, cut_items, outer_refs, grid_infos,
        inner_bounds, level_z, level_z, ceiling_segs, level_elem, dim_type
    )

    # 5. Ray-cast kiểm tra che khuất -> chỉ Tag/Dim cửa, Railing, ライニング & vật dụng (Casework...) thấy rõ
    occluders = collect_occluder_wall_solids(view)
    elem_multi_dims = dim_and_tag_visible_elements(
        view, inner_bounds, left_b, right_b, level_z, ceiling_segs, floor_segs, level_elem,
        occluders, left_el, right_el, dim_type, door_tag_sym, window_tag_sym, multicat_tag_sym,
        resolved_lvl_ref=resolved_lvl_ref, resolved_ceil_ref=resolved_ceil_ref
    )

    # 6. Tạo Masking Region (line style 0-3, đáy trùng Level, đỉnh trùng trần cao nhất bị cắt) SAU khi tạo xong Dimension
    region = create_masking_region_with_two_loops(
        view, inner_loop, outer_loop, mask_line_style,
        inner_bounds=inner_bounds, outer_bounds=outer_bounds
    )
    centerline_ids = List[DB.ElementId]()
    for item in outer_refs:
        dc = item.get("detail_curve")
        if dc is not None and dc.IsValidObject:
            centerline_ids.Add(dc.Id)
    if centerline_ids.Count > 0:
        try:
            DetailElementOrderUtils.BringToFront(doc, view, centerline_ids)
        except Exception:
            pass

    # 7. Đẩy số dim nhỏ ở đầu/cuối ra ngoài & tắt leader
    all_multi_dims = room_multi_dims + elem_multi_dims
    if all_multi_dims:
        try:
            doc.Regenerate()
        except Exception:
            pass
        for dm in all_multi_dims:
            adjust_small_dim_texts(dm, view)

    # 8. Đặt Room Tag (dタグ_部屋_仕上_リスト_2段_備考欄) cho các view có tên chứa _A / _ A / -a / - a
    place_room_tag_for_view(view, inner_bounds, left_b, right_b, level_z, max_ceil_z, room_tag_type)

    output.print_md(u"- **{}**: Hoàn tất triển khai 2D (展開図).".format(to_unicode(view.Name)))

    invisible_us = []
    if left_is_rs:
        invisible_us.append(inner_bounds["u_left"])
    if right_is_rs:
        invisible_us.append(inner_bounds["u_right"])
    if invisible_us and region is not None:
        return {
            "view": view,
            "region": region,
            "invisible_us": invisible_us,
            "v_bottom": inner_bounds["v_bottom"],
            "v_top": inner_bounds["v_top"],
            "centerline_ids": centerline_ids,
        }
    return None


# ==============================================================================
# HỘP THOẠI CHỌN TAG (CỬA ĐI / CỬA SỔ / ROOM TAG) & LƯU LỊCH SỬ LỰA CHỌN GẦN NHẤT
# ==============================================================================
def _get_settings_path():
    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    except Exception:
        base_dir = os.getcwd()
    return os.path.join(base_dir, SETTINGS_FILE_NAME)


def load_last_tag_settings():
    path = _get_settings_path()
    if not os.path.exists(path):
        return {}
    try:
        with io.open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_last_tag_settings(data):
    path = _get_settings_path()
    try:
        raw = json.dumps(data, ensure_ascii=False, indent=2)
        if isinstance(raw, bytes) and hasattr(raw, "decode"):
            raw = raw.decode("utf-8")
        with io.open(path, "w", encoding="utf-8") as f:
            f.write(raw)
    except Exception:
        pass


def collect_tag_symbol_choices(bic):
    """Lấy danh sách toàn bộ Family : Type của category tag có sẵn trong project."""
    items = []
    seen = set()
    try:
        syms = FilteredElementCollector(doc).OfCategory(bic).OfClass(FamilySymbol).ToElements()
    except Exception:
        syms = []
    for sym in syms:
        try:
            fam = to_unicode(sym.FamilyName).strip()
            typ = to_unicode(get_el_name(sym)).strip()
            label = u"{} : {}".format(fam, typ) if typ else fam
            if label in seen:
                label = u"{} (Id:{})".format(label, eid_int(sym.Id))
            seen.add(label)
            items.append((label, sym))
        except Exception:
            continue
    items.sort(key=lambda x: x[0].lower())
    return items


def _pick_initial_tag_label(choices, saved_label, default_fam, default_typ):
    labels = [c[0] for c in choices]
    if saved_label:
        norm_saved = saved_label.replace(u" :: ", u" : ")
        if norm_saved in labels:
            return norm_saved
        if saved_label in labels:
            return saved_label
    if saved_label == NONE_TAG_LABEL:
        return NONE_TAG_LABEL
    t_fam = normalize_spaces(default_fam)
    t_typ = normalize_spaces(default_typ)
    fallback_fam = None
    for lbl, sym in choices:
        if sym is None:
            continue
        if normalize_spaces(sym.FamilyName) == t_fam:
            if normalize_spaces(get_el_name(sym)) == t_typ:
                return lbl
            if fallback_fam is None:
                fallback_fam = lbl
    if fallback_fam is not None:
        return fallback_fam
    for lbl, sym in choices:
        if sym is not None:
            return lbl
    return NONE_TAG_LABEL


class TenkaiTagSettingsWindow(forms.WPFWindow):
    def __init__(self, xaml_path, view_count, door_choices, win_choices, room_choices, last_cfg):
        forms.WPFWindow.__init__(self, xaml_path)
        self.confirmed = False
        self.door_map = dict(door_choices)
        self.win_map = dict(win_choices)
        self.room_map = dict(room_choices)

        self.txt_view_summary.Text = u"Sẽ xử lý {} Elevation View".format(view_count)

        self._bind_combo(
            self.cb_door_tag, door_choices,
            last_cfg.get("door_tag"), DOOR_TAG_FAMILY, DOOR_TAG_TYPE
        )
        self._bind_combo(
            self.cb_window_tag, win_choices,
            last_cfg.get("window_tag"), WINDOW_TAG_FAMILY, WINDOW_TAG_TYPE
        )
        self._bind_combo(
            self.cb_room_tag, room_choices,
            last_cfg.get("room_tag"), ROOM_TAG_FAMILY, ROOM_TAG_TYPE
        )

    def _bind_combo(self, combo, choices, saved_label, def_fam, def_typ):
        combo.Items.Clear()
        for lbl, _ in choices:
            combo.Items.Add(lbl)
        init_lbl = _pick_initial_tag_label(choices, saved_label, def_fam, def_typ)
        combo.SelectedItem = init_lbl

    def on_cancel(self, sender, args):
        self.confirmed = False
        self.Close()

    def on_run(self, sender, args):
        self.confirmed = True
        self.Close()

    def get_result(self):
        d_lbl = to_unicode(self.cb_door_tag.SelectedItem) if self.cb_door_tag.SelectedItem else NONE_TAG_LABEL
        w_lbl = to_unicode(self.cb_window_tag.SelectedItem) if self.cb_window_tag.SelectedItem else NONE_TAG_LABEL
        r_lbl = to_unicode(self.cb_room_tag.SelectedItem) if self.cb_room_tag.SelectedItem else NONE_TAG_LABEL
        return {
            "door_label": d_lbl,
            "window_label": w_lbl,
            "room_label": r_lbl,
            "door_sym": self.door_map.get(d_lbl),
            "window_sym": self.win_map.get(w_lbl),
            "room_sym": self.room_map.get(r_lbl),
        }


def show_tag_selection_dialog(view_count):
    door_choices = collect_tag_symbol_choices(BuiltInCategory.OST_DoorTags) + [(NONE_TAG_LABEL, None)]
    win_choices = collect_tag_symbol_choices(BuiltInCategory.OST_WindowTags) + [(NONE_TAG_LABEL, None)]
    room_choices = collect_tag_symbol_choices(BuiltInCategory.OST_RoomTags) + [(NONE_TAG_LABEL, None)]
    last_cfg = load_last_tag_settings()

    xaml_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui.xaml")
    if not os.path.exists(xaml_path):
        # Fallback nếu thiếu file ui.xaml
        return {
            "door_sym": get_tag_symbol(BuiltInCategory.OST_DoorTags, DOOR_TAG_FAMILY, DOOR_TAG_TYPE),
            "window_sym": get_tag_symbol(BuiltInCategory.OST_WindowTags, WINDOW_TAG_FAMILY, WINDOW_TAG_TYPE),
            "room_sym": get_room_tag_type(ROOM_TAG_FAMILY, ROOM_TAG_TYPE),
        }

    dlg = TenkaiTagSettingsWindow(xaml_path, view_count, door_choices, win_choices, room_choices, last_cfg)
    dlg.ShowDialog()
    if not dlg.confirmed:
        return None

    res = dlg.get_result()
    save_last_tag_settings({
        "door_tag": res["door_label"],
        "window_tag": res["window_label"],
        "room_tag": res["room_label"],
    })
    return res


def main():
    views = get_target_elevations()
    if not views:
        return

    tag_cfg = show_tag_selection_dialog(len(views))
    if tag_cfg is None:
        return

    mask_line_style = get_line_style_by_name(MASKING_LINE_STYLE_NAME)
    invisible_line_style = get_invisible_line_style()
    dim_type = get_dimension_type(PREFERRED_DIM_TYPE_NAME)
    door_tag_sym = tag_cfg.get("door_sym")
    window_tag_sym = tag_cfg.get("window_sym")
    multicat_tag_sym = get_tag_symbol(BuiltInCategory.OST_MultiCategoryTags, MULTICAT_TAG_FAMILY, MULTICAT_TAG_TYPE)
    room_tag_type = tag_cfg.get("room_sym")

    pending_invisible_edges = []
    ok_count = 0
    err_count = 0

    tg = DB.TransactionGroup(doc, u"Triển khai 2D Elevation phòng (展開図)")
    tg.Start()
    try:
        # 1. Kích hoạt các Tag Symbol trước trong 1 Transaction nhỏ
        need_activate = [
            sym for sym in (door_tag_sym, window_tag_sym, multicat_tag_sym, room_tag_type)
            if sym and (not sym.IsActive)
        ]
        if need_activate:
            t_act = DB.Transaction(doc, u"Kích hoạt Tag Symbol (展開図)")
            t_act.Start()
            try:
                for sym in need_activate:
                    sym.Activate()
                doc.Regenerate()
                t_act.Commit()
            except Exception:
                if t_act.HasStarted():
                    t_act.RollBack()

        # 2. Chạy từng View trong Transaction riêng biệt -> 1 view lỗi không bao giờ dừng hay rollback các view khác
        for v in views:
            v_name = to_unicode(v.Name)
            t_view = DB.Transaction(doc, u"展開図: {}".format(v_name))
            t_view.Start()
            try:
                fho = t_view.GetFailureHandlingOptions()
                fho.SetFailuresPreprocessor(_SilentSketchFailures())
                t_view.SetFailureHandlingOptions(fho)

                inv_task = process_elevation(
                    v, mask_line_style, dim_type, door_tag_sym, window_tag_sym, multicat_tag_sym,
                    room_tag_type=room_tag_type
                )
                status = t_view.Commit()
                if status == DB.TransactionStatus.Committed:
                    ok_count += 1
                    if inv_task:
                        pending_invisible_edges.append(inv_task)
                else:
                    err_count += 1
                    output.print_md(
                        u"- **{}**: Không thể commit thay đổi (đã bỏ qua view này, tiếp tục các view sau).".format(v_name)
                    )
            except Exception as ex:
                err_count += 1
                try:
                    if t_view.HasStarted():
                        t_view.RollBack()
                except Exception:
                    pass
                output.print_md(
                    u"- **{}**: Lỗi khi triển khai 2D (đã bỏ qua view này, tiếp tục các view sau): {}".format(
                        v_name, to_unicode(ex)
                    )
                )

        # 3. Áp dụng nét ẩn cạnh Room Separator cho từng Masking Region (bọc riêng từng view)
        if pending_invisible_edges and invisible_line_style is not None:
            for inv_task in pending_invisible_edges:
                try:
                    apply_invisible_edges_to_masking_region(
                        inv_task["view"],
                        inv_task["region"],
                        inv_task["invisible_us"],
                        inv_task["v_bottom"],
                        inv_task["v_top"],
                        invisible_line_style,
                        centerline_ids=inv_task.get("centerline_ids")
                    )
                except Exception as ex:
                    output.print_md(
                        u"- **{}**: Bỏ qua bước ẩn cạnh Room Separator do lỗi: {}".format(
                            to_unicode(inv_task["view"].Name), to_unicode(ex)
                        )
                    )

        tg.Assimilate()

        if err_count > 0:
            output.print_md(
                u"\n**Tổng kết:** {} view thành công / {} view bị bỏ qua do lỗi.".format(ok_count, err_count)
            )
    except Exception:
        try:
            if tg.HasStarted():
                tg.RollBack()
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
