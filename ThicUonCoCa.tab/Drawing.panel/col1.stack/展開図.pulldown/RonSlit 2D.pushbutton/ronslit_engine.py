# -*- coding: utf-8 -*-
"""Geometry analysis, Wall Sweep / Ceiling height resolver, placement,
Alignment-lock and diff-based sync engine for RonSlit 2D (Revit 2024.3.6 / pyRevit).
"""
from __future__ import division, print_function

import math
import unicodedata

from System import Guid, String
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    BoundingBoxIntersectsFilter,
    BuiltInCategory,
    BuiltInParameter,
    DetailElementOrderUtils,
    Dimension,
    DistanceMeasuredFrom,
    ElementCategoryFilter,
    ElementClassFilter,
    ElementId,
    ElementTransformUtils,
    FailureProcessingResult,
    FailureSeverity,
    FamilyInstance,
    FamilyInstanceReferenceType,
    FamilySymbol,
    FilteredElementCollector,
    GeometryInstance,
    HostObjectUtils,
    IFailuresPreprocessor,
    Line,
    LocationCurve,
    LocationPoint,
    Options,
    Outline,
    PlanarFace,
    Reference,
    RevitLinkInstance,
    ShellLayerType,
    Solid,
    SolidCurveIntersectionOptions,
    StorageType,
    SubTransaction,
    Transform,
    UV,
    UnitTypeId,
    UnitUtils,
    ViewDetailLevel,
    Wall,
    WallKind,
    WallSide,
    WallSweep,
    WallSweepType,
    XYZ,
)
from Autodesk.Revit.DB.ExtensibleStorage import (
    AccessLevel,
    Entity,
    Schema,
    SchemaBuilder,
)


# ==============================================================================
# CẤU HÌNH HẰNG SỐ & SCHEMA
# ==============================================================================
TARGET_FAMILY_KEYWORD = u"スリット目地"

# Loại trừ cửa nằm trên Basic Wall có Type Name chứa các từ khóa này
EXCLUDED_WALL_KEYWORDS = (
    u"トイレブース",
    u"パーティション",
)

# Từ khóa cửa trượt dạng treo (hanger) hoặc âm tường (pocket) cần cắt theo lỗ mở tường
# (riêng cửa 片引 có khung nổi nguyên bộ như D2 giữ toàn bộ viền ngoài khung thấy được)
TRIM_SLIDING_DOOR_KEYWORDS = (
    u"ハンガー",
    u"引込",
)

# Tên parameter chiều cao của family スリット目地 (ưu tiên đúng tên "Hieght" trong family mẫu;
# tuyệt đối KHÔNG dùng "H" hay "L" vì đó là kích thước tam giác đỉnh!)
HEIGHT_PARAM_CANDIDATES = (
    u"Hieght",
    u"Height",
    u"高さ",
    u"Length",
    u"長さ",
)

# Dung sai chuẩn (mm)
POS_MATCH_TOL_MM = 0.5
HEIGHT_MATCH_TOL_MM = 0.5
ADOPT_U_TOL_MM = 30.0
DEDUP_SLOT_U_TOL_MM = 10.0
ALIGN_VERIFY_TOL_MM = 5.0
SWEEP_SEARCH_MARGIN_MM = 500.0
SWEEP_W_TOL_MM = 300.0

# ExtensibleStorage Schema gắn lên FamilyInstance スリット目地
_LINK_SCHEMA_GUID = Guid("A7D4E812-3F6B-4C91-9E25-8B1A6D4F3C20")
_LINK_SCHEMA_NAME = "ThicUonCoCa_RonSlit2D_Link"
_TOOL_KEY_VALUE = u"RONSLIT_2D"


# ==============================================================================
# TIỆN ÍCH CƠ BẢN & TỌA ĐỘ VIEW
# ==============================================================================
class WarningSwallower(IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        try:
            for fma in list(failuresAccessor.GetFailureMessages()):
                if fma.GetSeverity() == FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(fma)
        except Exception:
            pass
        return FailureProcessingResult.Continue


def eid_int(eid):
    if eid is None or eid == ElementId.InvalidElementId:
        return -1
    return int(eid.Value)


def to_unicode(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)
    except Exception:
        return u""


def normalize_text(val):
    txt = to_unicode(val).strip()
    if not txt:
        return u""
    try:
        txt = unicodedata.normalize("NFKC", txt)
    except Exception:
        pass
    return u" ".join(txt.replace(u"\u3000", u" ").split())


def mm_to_ft(mm):
    return UnitUtils.ConvertToInternalUnits(float(mm), UnitTypeId.Millimeters)


def ft_to_mm(ft):
    return UnitUtils.ConvertFromInternalUnits(float(ft), UnitTypeId.Millimeters)


def get_el_name(el):
    if el is None:
        return u""
    try:
        p = el.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        if p and p.HasValue and p.AsString():
            return to_unicode(p.AsString())
    except Exception:
        pass
    try:
        from Autodesk.Revit.DB import Element
        return to_unicode(Element.Name.GetValue(el))
    except Exception:
        pass
    try:
        return to_unicode(el.Name)
    except Exception:
        return u""


def get_family_name(el):
    if el is None:
        return u""
    try:
        if isinstance(el, FamilySymbol):
            return to_unicode(el.FamilyName)
        if hasattr(el, "Symbol") and el.Symbol is not None:
            return to_unicode(el.Symbol.FamilyName)
    except Exception:
        pass
    return u""


def get_param_str(el, pname):
    if el is None:
        return u""
    try:
        p = el.LookupParameter(pname)
        if p and p.HasValue:
            if p.StorageType == StorageType.String:
                s = p.AsString()
                return to_unicode(s).strip() if s is not None else u""
            vs = p.AsValueString()
            return to_unicode(vs).strip() if vs is not None else u""
    except Exception:
        pass
    return u""


def get_double_param_ft(obj, bips=(), names=()):
    if obj is None:
        return None
    for bip in bips:
        try:
            p = obj.get_Parameter(bip)
            if p and p.HasValue and p.StorageType == StorageType.Double:
                val = p.AsDouble()
                if val > 1e-6:
                    return val
        except Exception:
            pass
    for name in names:
        try:
            p = obj.LookupParameter(name)
            if p and p.HasValue and p.StorageType == StorageType.Double:
                val = p.AsDouble()
                if val > 1e-6:
                    return val
        except Exception:
            pass
    return None


def is_valid_ref(ref):
    if ref is None:
        return False
    try:
        eid = ref.ElementId
        return eid is not None and eid_int(eid) > 0
    except Exception:
        return False


def safe_create_line(doc, p1, p2):
    if p1 is None or p2 is None:
        return None
    min_len = doc.Application.ShortCurveTolerance * 2.0
    if p1.DistanceTo(p2) <= min_len:
        return None
    try:
        return Line.CreateBound(p1, p2)
    except Exception:
        return None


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
    # Hỗ trợ cả View chuẩn (UpDirection = (0,0,1)) lẫn view tổng quát
    up = view.UpDirection
    if abs(up.Z) > 0.99:
        v = (z_world - view.Origin.Z) / up.Z
    else:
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
    world_pts = []
    for p in local_pts:
        wp = xf.OfPoint(p) if xf else p
        if extra_tf is not None:
            wp = extra_tf.OfPoint(wp)
        world_pts.append(wp)
    uvs = [view_coords(view, p) for p in world_pts]
    return (
        min(x[0] for x in uvs),
        max(x[0] for x in uvs),
        min(x[1] for x in uvs),
        max(x[1] for x in uvs),
        min(x[2] for x in uvs),
        max(x[2] for x in uvs),
    )


# ==============================================================================
# HỖ TRỢ ĐỒNG THỜI FILE REVIT HOST & FILE REVIT LINK (RevitLinkInstance)
# ==============================================================================
_ACTIVE_LINK_CTXS = []
_DOC_TO_CTXS = {}
_OBJ_CTX_MAP = {}
_HOST_DOC_REF = None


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


def refresh_link_contexts(doc, view):
    """Quét toàn bộ RevitLinkInstance hiển thị trong View hiện tại và tạo Outline lọc không gian."""
    global _HOST_DOC_REF
    _HOST_DOC_REF = doc
    del _ACTIVE_LINK_CTXS[:]
    _DOC_TO_CTXS.clear()
    _OBJ_CTX_MAP.clear()

    if doc is None or view is None:
        return []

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
            .OfClass(RevitLinkInstance)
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
                    min(p.Z for p in pts_l) - eps,
                )
                p_max = XYZ(
                    max(p.X for p in pts_l) + eps,
                    max(p.Y for p in pts_l) + eps,
                    max(p.Z for p in pts_l) + eps,
                )
                outline = Outline(p_min, p_max)
            except Exception:
                outline = None

        ctx = {
            "link_inst": li,
            "link_doc": ldoc,
            "tf": ltf,
            "inv_tf": inv_tf,
            "id": eid_int(li.Id),
            "link_uid": to_unicode(li.UniqueId),
            "name": get_el_name(li),
            "outline": outline,
            "far_clip": far_clip,
            "crop_uv": crop_uv,
        }
        _ACTIVE_LINK_CTXS.append(ctx)
        dk = _doc_key(ldoc)
        if dk not in _DOC_TO_CTXS:
            _DOC_TO_CTXS[dk] = []
        _DOC_TO_CTXS[dk].append(ctx)

    return list(_ACTIVE_LINK_CTXS)


def get_active_link_contexts():
    return list(_ACTIVE_LINK_CTXS)


def register_el_ctx(el, ctx):
    if el is not None and ctx is not None:
        _OBJ_CTX_MAP[id(el)] = ctx
    return el


def get_el_ctx(el):
    if el is None or not _ACTIVE_LINK_CTXS:
        return None
    try:
        ed = el.Document
        if ed is None or (_HOST_DOC_REF is not None and ed.Equals(_HOST_DOC_REF)):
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


def get_el_doc(host_doc, el):
    ctx = get_el_ctx(el)
    return ctx["link_doc"] if ctx is not None else host_doc


def get_el_tf(el):
    ctx = get_el_ctx(el)
    return ctx["tf"] if ctx is not None else Transform.Identity


def get_el_inv_tf(el):
    ctx = get_el_ctx(el)
    return ctx["inv_tf"] if ctx is not None else Transform.Identity


def el_key(el):
    """Khóa định danh duy nhất cho phần tử trong cả Host (0, id) và Link (link_inst_id, id)."""
    if el is None:
        return (-1, -1)
    ctx = get_el_ctx(el)
    return (ctx["id"] if ctx is not None else 0, eid_int(el.Id))


def el_lock_key(el):
    """Khóa đối chiếu Reference trên OST_Constraints: Host -> (el_id, -1), Link -> (link_inst_id, el_id)."""
    if el is None:
        return (-1, -1)
    ctx = get_el_ctx(el)
    if ctx is None:
        return (eid_int(el.Id), -1)
    return (ctx["id"], eid_int(el.Id))


def el_stable_uid(el):
    """UniqueId bền vững phân biệt rõ phần tử Host và phần tử thuộc từng RevitLinkInstance."""
    if el is None:
        return u""
    uid = to_unicode(el.UniqueId)
    ctx = get_el_ctx(el)
    if ctx is None:
        return uid
    return u"LINK:{}|{}".format(ctx["link_uid"], uid)


def get_el_host(el):
    if el is None:
        return None
    host = getattr(el, "Host", None)
    if host is not None:
        register_el_ctx(host, get_el_ctx(el))
    return host


def is_el_hidden_in_view(doc, view, el):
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


def make_geom_options(view, el, compute_refs=True, include_non_visible=False, force_fine=False):
    opt = Options()
    opt.ComputeReferences = compute_refs
    opt.IncludeNonVisibleObjects = include_non_visible
    if is_host_el(el) and (not force_fine):
        opt.View = view
    else:
        try:
            opt.DetailLevel = ViewDetailLevel.Fine if force_fine else view.DetailLevel
        except Exception:
            opt.DetailLevel = ViewDetailLevel.Fine
    return opt


def get_el_bb_uv(view, el, prefer_view=False):
    if el is None:
        return None
    ctx = get_el_ctx(el)
    if ctx is None:
        bb = (
            (el.get_BoundingBox(view) or el.get_BoundingBox(None))
            if prefer_view
            else (el.get_BoundingBox(None) or el.get_BoundingBox(view))
        )
        return get_bb_corners_uv(view, bb) if bb is not None else None
    bb = el.get_BoundingBox(None)
    return get_bb_corners_uv(view, bb, extra_tf=ctx["tf"]) if bb is not None else None


def _is_cat_hidden_in_view(doc, view, bic):
    try:
        cat = doc.Settings.Categories.get_Item(bic)
        if cat is not None and view.GetCategoryHidden(cat.Id):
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


def collect_cat_in_view(doc, view, bic, use_outline=True):
    """Thu thập đối tượng thuộc BuiltInCategory bic từ cả file Host và mọi RevitLinkInstance hiển thị trong View."""
    res = []
    try:
        for e in FilteredElementCollector(doc, view.Id).OfCategory(bic).WhereElementIsNotElementType().ToElements():
            if not is_el_hidden_in_view(doc, view, e):
                res.append(e)
    except Exception:
        pass

    if not _ACTIVE_LINK_CTXS or _is_cat_hidden_in_view(doc, view, bic):
        return res

    for ctx in _ACTIVE_LINK_CTXS:
        try:
            col = FilteredElementCollector(ctx["link_doc"]).OfCategory(bic).WhereElementIsNotElementType()
            if use_outline and ctx["outline"] is not None:
                col = col.WherePasses(BoundingBoxIntersectsFilter(ctx["outline"]))
            for e in col.ToElements():
                register_el_ctx(e, ctx)
                if (not use_outline) or _link_el_in_view_frustum(view, e, ctx):
                    res.append(e)
        except Exception:
            continue
    return res


def collect_class_in_view(doc, view, cls, use_outline=True, check_bic=None):
    """Thu thập đối tượng thuộc class cls từ cả file Host và mọi RevitLinkInstance hiển thị trong View."""
    res = []
    try:
        for e in FilteredElementCollector(doc, view.Id).OfClass(cls).ToElements():
            if not is_el_hidden_in_view(doc, view, e):
                res.append(e)
    except Exception:
        pass

    if not _ACTIVE_LINK_CTXS:
        return res
    if check_bic is not None and _is_cat_hidden_in_view(doc, view, check_bic):
        return res

    for ctx in _ACTIVE_LINK_CTXS:
        try:
            col = FilteredElementCollector(ctx["link_doc"]).OfClass(cls)
            if use_outline and ctx["outline"] is not None:
                col = col.WherePasses(BoundingBoxIntersectsFilter(ctx["outline"]))
            for e in col.ToElements():
                register_el_ctx(e, ctx)
                if (not use_outline) or _link_el_in_view_frustum(view, e, ctx):
                    res.append(e)
        except Exception:
            continue
    return res


# ==============================================================================
# EXTENSIBLE STORAGE METADATA (LIÊN KẾT SLIT <-> CỬA & CẠNH)
# ==============================================================================
def _get_or_create_link_schema():
    schema = Schema.Lookup(_LINK_SCHEMA_GUID)
    if schema is not None:
        return schema
    sb = SchemaBuilder(_LINK_SCHEMA_GUID)
    sb.SetReadAccessLevel(AccessLevel.Public)
    sb.SetWriteAccessLevel(AccessLevel.Public)
    sb.SetSchemaName(_LINK_SCHEMA_NAME)
    sb.AddSimpleField("ToolKey", String)
    sb.AddSimpleField("OpeningUniqueId", String)
    sb.AddSimpleField("EdgeSide", String)
    sb.AddSimpleField("HostWallUniqueId", String)
    return sb.Finish()


def read_ronslit_link(inst):
    if inst is None or not inst.IsValidObject:
        return None
    try:
        schema = Schema.Lookup(_LINK_SCHEMA_GUID)
        if schema is None:
            return None
        entity = inst.GetEntity(schema)
        if not entity.IsValid():
            return None
        key = to_unicode(entity.Get[String]("ToolKey"))
        if key != _TOOL_KEY_VALUE:
            return None
        opening_uid = to_unicode(entity.Get[String]("OpeningUniqueId")).strip()
        edge_side = to_unicode(entity.Get[String]("EdgeSide")).strip().upper()
        host_uid = to_unicode(entity.Get[String]("HostWallUniqueId")).strip()
        if not opening_uid or edge_side not in (u"LEFT", u"RIGHT"):
            return None
        return {
            "opening_uid": opening_uid,
            "edge_side": edge_side,
            "host_wall_uid": host_uid,
        }
    except Exception:
        return None


def write_ronslit_link(inst, opening_uid, edge_side, host_wall_uid=u""):
    if inst is None or not inst.IsValidObject:
        return
    try:
        schema = _get_or_create_link_schema()
        entity = Entity(schema)
        entity.Set[String]("ToolKey", String(_TOOL_KEY_VALUE))
        entity.Set[String]("OpeningUniqueId", String(to_unicode(opening_uid)))
        entity.Set[String]("EdgeSide", String(to_unicode(edge_side).upper()))
        entity.Set[String]("HostWallUniqueId", String(to_unicode(host_wall_uid or u"")))
        inst.SetEntity(entity)
    except Exception:
        pass


# ==============================================================================
# TÌM FAMILY DETAIL ITEM "スリット目地" & PARAMETER CHIỀU CAO
# ==============================================================================
def _contains_slit_keyword(text):
    if not text:
        return False
    if TARGET_FAMILY_KEYWORD in text:
        return True
    norm = normalize_text(text)
    return normalize_text(TARGET_FAMILY_KEYWORD) in norm


def find_slit_detail_symbols(doc):
    """Tìm tất cả FamilySymbol thuộc Detail Items có Family Name hoặc Type Name chứa スリット目地."""
    matches = []
    seen = set()
    collector = (
        FilteredElementCollector(doc)
        .OfCategory(BuiltInCategory.OST_DetailComponents)
        .OfClass(FamilySymbol)
    )
    for sym in collector:
        sid = eid_int(sym.Id)
        if sid in seen:
            continue
        fam_name = get_family_name(sym)
        typ_name = get_el_name(sym)
        if _contains_slit_keyword(fam_name) or _contains_slit_keyword(typ_name):
            seen.add(sid)
            matches.append(sym)
    return matches


def choose_default_slit_symbol(symbols):
    """Ưu tiên chọn đúng symbol tên スリット目地 nếu có nhiều ứng viên."""
    if not symbols:
        return None
    if len(symbols) == 1:
        return symbols[0]
    exact_both = []
    exact_fam = []
    for sym in symbols:
        fn = normalize_text(get_family_name(sym))
        tn = normalize_text(get_el_name(sym))
        kw = normalize_text(TARGET_FAMILY_KEYWORD)
        if fn == kw and tn == kw:
            exact_both.append(sym)
        elif fn == kw:
            exact_fam.append(sym)
    if len(exact_both) == 1:
        return exact_both[0]
    if len(exact_fam) == 1:
        return exact_fam[0]
    return None


def is_slit_detail_instance(el):
    if el is None or not isinstance(el, FamilyInstance):
        return False
    try:
        if el.Category is None or eid_int(el.Category.Id) != int(BuiltInCategory.OST_DetailComponents):
            return False
    except Exception:
        return False
    return _contains_slit_keyword(get_family_name(el)) or _contains_slit_keyword(get_el_name(el.Symbol))


def get_instance_height_param(inst):
    if inst is None:
        return None
    for pname in HEIGHT_PARAM_CANDIDATES:
        try:
            p = inst.LookupParameter(pname)
            if p is not None and not p.IsReadOnly and p.StorageType == StorageType.Double:
                return p
        except Exception:
            pass
    # Fallback không phân biệt hoa thường cho Hieght / Height
    try:
        for p in inst.Parameters:
            if p is None or p.IsReadOnly or p.StorageType != StorageType.Double:
                continue
            dname = normalize_text(p.Definition.Name).lower()
            if dname in (u"hieght", u"height", u"高さ"):
                return p
    except Exception:
        pass
    return None


def get_instance_height_ft(inst):
    p = get_instance_height_param(inst)
    if p is not None and p.HasValue:
        try:
            return p.AsDouble()
        except Exception:
            pass
    return None


def set_instance_height_ft(inst, height_ft):
    p = get_instance_height_param(inst)
    if p is None:
        return False
    try:
        p.Set(float(height_ft))
        return True
    except Exception:
        return False


def get_instance_location_point(inst):
    if inst is None or not inst.IsValidObject:
        return None
    loc = getattr(inst, "Location", None)
    if isinstance(loc, LocationPoint) and loc.Point is not None:
        return loc.Point
    return None


# ==============================================================================
# XÁC ĐỊNH BIÊN PHÒNG, CAO ĐỘ LEVEL, CAO ĐỘ TRẦN & TƯỜNG CHE KHUẤT
# ==============================================================================
def _get_perp_wall_bounds(doc, view, el):
    uvw_model = get_el_bb_uv(view, el, prefer_view=False)
    uvw_view = get_el_bb_uv(view, el, prefer_view=True) if is_host_el(el) else uvw_model
    if not uvw_model or not uvw_view:
        return None, False

    u_min, u_max, v_min, v_max, w_min, w_max = uvw_model
    vu_min, vu_max, vv_min, vv_max, _, _ = uvw_view

    if view.CropBoxActive and view.CropBox:
        c_umin, c_umax, c_vmin, c_vmax, _, _ = get_bb_corners_uv(view, view.CropBox)
        if vu_max < c_umin - mm_to_ft(50.0) or vu_min > c_umax + mm_to_ft(50.0):
            return None, False
        if vv_max < c_vmin - mm_to_ft(200.0) or vv_min > c_vmax + mm_to_ft(200.0):
            return None, False

    if (v_max - v_min) <= mm_to_ft(50.0):
        return None, False

    is_perp = False
    if isinstance(el, Wall) and isinstance(el.Location, LocationCurve):
        c = el.Location.Curve
        if isinstance(c, Line):
            tf = get_el_tf(el)
            dir_vec = tf.OfVector(c.Direction).Normalize()
            if abs(dir_vec.DotProduct(view.ViewDirection)) > 0.7:
                is_perp = True
            else:
                return None, False
    else:
        if (w_max - w_min) > (u_max - u_min) and (u_max - u_min) <= mm_to_ft(600.0):
            is_perp = True

    if not is_perp:
        return None, False

    tol_w = doc.Application.ShortCurveTolerance * 4.0
    is_cut = (w_min <= tol_w) and (w_max >= -tol_w)
    return (vu_min, vu_max, vv_min, vv_max, w_min, w_max), is_cut


def get_view_room_context(doc, view):
    """Xác định phạm vi ngang [u_left, u_right], tường biên trái/phải (nếu có) và CropBox (Host + Link)."""
    crop_bounds = None
    if view.CropBoxActive and view.CropBox:
        c_u0, c_u1, c_v0, c_v1, _, _ = get_bb_corners_uv(view, view.CropBox)
        crop_bounds = (c_u0, c_u1, c_v0, c_v1)

    walls_in_view = [
        e for e in collect_cat_in_view(doc, view, BuiltInCategory.OST_Walls, use_outline=True)
        if isinstance(e, Wall) and not is_el_hidden_in_view(doc, view, e)
    ]

    cut_basic_tall = []
    cut_items = []
    for w in walls_in_view:
        try:
            if w.CurtainGrid is not None or (w.WallType and w.WallType.Kind == WallKind.Curtain):
                continue
        except Exception:
            pass
        uvw, is_cut = _get_perp_wall_bounds(doc, view, w)
        if uvw is None or not is_cut:
            continue
        cut_items.append((w, uvw))
        if (uvw[3] - uvw[2]) >= mm_to_ft(1000.0):
            cut_basic_tall.append((w, uvw))

    if len(cut_basic_tall) >= 2:
        cut_items = cut_basic_tall

    left_el = right_el = None
    u_left = u_right = None
    u_left_inner = u_right_inner = None

    if len(cut_items) >= 2:
        if crop_bounds is not None:
            c_u0, c_u1 = crop_bounds[0], crop_bounds[1]
            left_el, left_uvw = min(cut_items, key=lambda x: abs(x[1][0] - c_u0))
            right_el, right_uvw = min(cut_items, key=lambda x: abs(x[1][1] - c_u1))
            if left_uvw[0] >= right_uvw[1] - mm_to_ft(20.0):
                left_el, left_uvw = min(cut_items, key=lambda x: x[1][0])
                right_el, right_uvw = max(cut_items, key=lambda x: x[1][1])
        else:
            left_el, left_uvw = min(cut_items, key=lambda x: x[1][0])
            right_el, right_uvw = max(cut_items, key=lambda x: x[1][1])

        u_left = left_uvw[0]
        u_left_inner = left_uvw[1]
        u_right_inner = right_uvw[0]
        u_right = right_uvw[1]
    elif crop_bounds is not None:
        u_left = u_left_inner = crop_bounds[0]
        u_right = u_right_inner = crop_bounds[1]
    else:
        # Fallback theo toàn bộ tường hiển thị trong view (Host + Link)
        us = []
        for w in walls_in_view:
            uvw = get_el_bb_uv(view, w, prefer_view=True)
            if uvw is not None:
                us.extend([uvw[0], uvw[1]])
        if us:
            u_left = u_left_inner = min(us)
            u_right = u_right_inner = max(us)
        else:
            u_left = u_left_inner = -mm_to_ft(50000.0)
            u_right = u_right_inner = mm_to_ft(50000.0)

    return {
        "u_left": u_left,
        "u_right": u_right,
        "u_left_inner": u_left_inner,
        "u_right_inner": u_right_inner,
        "left_el": left_el,
        "right_el": right_el,
        "crop_bounds": crop_bounds,
        "walls_in_view": walls_in_view,
    }


def get_view_level_z(doc, view, ref_elems, crop_bounds=None):
    """Xác định chính xác cao độ Level hiển thị trong View hiện tại (ưu tiên Level trong khung View -> Host -> Link)."""
    try:
        if view.GenLevel is not None and eid_int(view.GenLevel.Id) > 0:
            lvl = doc.GetElement(view.GenLevel.Id)
            if lvl is not None:
                return lvl.Elevation, lvl
    except Exception:
        pass

    # 1. Thu thập các Level hiển thị trực tiếp trong View (Host) và tất cả Level (Host + Link)
    view_host_levels = []  # (z_world, lvl_elem, priority=0)
    seen_host_ids = set()
    try:
        for lvl in (
            FilteredElementCollector(doc, view.Id)
            .OfCategory(BuiltInCategory.OST_Levels)
            .WhereElementIsNotElementType()
            .ToElements()
        ):
            if not is_el_hidden_in_view(doc, view, lvl):
                lid = eid_int(lvl.Id)
                seen_host_ids.add(lid)
                view_host_levels.append((lvl.Elevation, lvl, 0))
    except Exception:
        pass

    all_level_pairs = list(view_host_levels)
    for lvl in (
        FilteredElementCollector(doc)
        .OfCategory(BuiltInCategory.OST_Levels)
        .WhereElementIsNotElementType()
        .ToElements()
    ):
        if eid_int(lvl.Id) not in seen_host_ids:
            all_level_pairs.append((lvl.Elevation, lvl, 1))

    for ctx in _ACTIVE_LINK_CTXS:
        try:
            tf = ctx["tf"]
            for lvl in (
                FilteredElementCollector(ctx["link_doc"])
                .OfCategory(BuiltInCategory.OST_Levels)
                .WhereElementIsNotElementType()
                .ToElements()
            ):
                register_el_ctx(lvl, ctx)
                z_w = tf.OfPoint(XYZ(0.0, 0.0, lvl.Elevation)).Z
                all_level_pairs.append((z_w, lvl, 2))
        except Exception:
            continue

    # 2. Nếu View có CropBox -> ưu tiên Level nằm trực tiếp trong phạm vi Z của CropBox View đó
    if crop_bounds is not None and all_level_pairs:
        z_crop_min = point_from_uv(view, 0.0, crop_bounds[2], 0.0).Z
        z_crop_max = point_from_uv(view, 0.0, crop_bounds[3], 0.0).Z
        in_crop = [
            lp for lp in all_level_pairs
            if (z_crop_min - mm_to_ft(50.0)) <= lp[0] <= (z_crop_max - mm_to_ft(400.0))
        ]
        if in_crop:
            # Ưu tiên Level hiển thị trong View (priority 0) trước; nếu có nhiều Level trong khung Crop,
            # chọn Level gần đáy sàn phòng nhất (thường cao hơn đáy Crop ~150mm)
            min_prio = min(lp[2] for lp in in_crop)
            best_tier = [lp for lp in in_crop if lp[2] == min_prio]
            z_expected = z_crop_min + mm_to_ft(150.0)
            best_tier.sort(key=lambda lp: (abs(lp[0] - z_expected), lp[0]))
            return best_tier[0][0], best_tier[0][1]

    # 3. Fallback theo cao độ đáy tường/đối tượng tham chiếu
    all_level_pairs.sort(key=lambda x: (x[0], x[2]))
    if ref_elems:
        z_mins = []
        for w in ref_elems:
            if w is None:
                continue
            uvw = get_el_bb_uv(view, w, prefer_view=True)
            if uvw is not None:
                z_mins.append(point_from_uv(view, 0.0, uvw[2], 0.0).Z)
        if z_mins:
            z_min_world = min(z_mins)
            candidates = [lp for lp in all_level_pairs if lp[0] <= z_min_world + mm_to_ft(50.0)]
            if candidates:
                return candidates[-1][0], candidates[-1][1]
            return z_min_world, None
    if all_level_pairs:
        return all_level_pairs[0][0], all_level_pairs[0][1]
    return 0.0, None


def _extract_bottom_face_z_from_ceiling(view, ceiling, u_target, w_target=0.0):
    if ceiling is None:
        return None

    opt = make_geom_options(view, ceiling, compute_refs=False, include_non_visible=False, force_fine=False)
    base_tf = get_el_tf(ceiling)
    best = {"z": None, "score": None}

    def _scan_geom(geom, tf):
        if not geom:
            return
        for obj in geom:
            if isinstance(obj, Solid) and obj.Volume > 1e-8:
                for face in obj.Faces:
                    if not isinstance(face, PlanarFace):
                        continue
                    n = tf.OfVector(face.FaceNormal).Normalize() if tf else face.FaceNormal.Normalize()
                    if n.Z >= -0.90:
                        continue
                    orig = tf.OfPoint(face.Origin) if tf else face.Origin
                    pt_ref = point_from_uv(view, u_target, 0.0, w_target)
                    if abs(n.Z) > 1e-6:
                        z_at_pt = orig.Z - (
                            n.X * (pt_ref.X - orig.X) + n.Y * (pt_ref.Y - orig.Y)
                        ) / n.Z
                    else:
                        z_at_pt = orig.Z

                    # Kiểm tra khoảng cách hình chiếu lên mặt phẳng trần (tránh nhận nhầm trần phòng khác)
                    pt_test = XYZ(pt_ref.X, pt_ref.Y, z_at_pt)
                    try:
                        pt_local = tf.Inverse.OfPoint(pt_test) if tf else pt_test
                        proj = face.Project(pt_local)
                        dist_uv = proj.Distance if proj else mm_to_ft(300.0)
                    except Exception:
                        dist_uv = mm_to_ft(300.0)

                    _, _, fw = view_coords(view, orig)
                    score = dist_uv * 4.0 + abs(fw - w_target)
                    if best["score"] is None or score < best["score"]:
                        best["score"] = score
                        best["z"] = z_at_pt
            elif isinstance(obj, GeometryInstance):
                sub_tf = tf.Multiply(obj.Transform) if tf else obj.Transform
                _scan_geom(obj.GetSymbolGeometry(), sub_tf)

    try:
        _scan_geom(ceiling.get_Geometry(opt), base_tf)
    except Exception:
        pass

    if best["z"] is None:
        # Fallback với DetailLevel.Fine trong trường hợp trần nằm ngoài View Cut nhưng vẫn là trần phòng
        try:
            opt2 = make_geom_options(view, ceiling, compute_refs=False, include_non_visible=False, force_fine=True)
            _scan_geom(ceiling.get_Geometry(opt2), base_tf)
        except Exception:
            pass

    return best["z"]


def collect_view_ceilings(doc, view):
    ceilings = collect_cat_in_view(doc, view, BuiltInCategory.OST_Ceilings, use_outline=True)
    if not ceilings:
        ceilings = collect_cat_in_view(doc, view, BuiltInCategory.OST_Ceilings, use_outline=False)

    cache = []
    for c in ceilings:
        if is_el_hidden_in_view(doc, view, c):
            continue
        uvw = get_el_bb_uv(view, c, prefer_view=False)
        if uvw is None:
            continue
        cu0, cu1, cv0, cv1, cw0, cw1 = uvw
        z_bot_bb = point_from_uv(view, 0.0, cv0, 0.0).Z
        cache.append({
            "el": c,
            "u0": cu0,
            "u1": cu1,
            "z_bot_bb": z_bot_bb,
            "w0": cw0,
            "w1": cw1,
        })
    return cache


def get_room_default_ceiling_z(view, level_z, room_ctx, ceilings_cache):
    u_left = room_ctx["u_left"]
    u_right = room_ctx["u_right"]
    u_mid = 0.5 * (u_left + u_right)

    cut_cands = []
    near_cands = []
    for item in ceilings_cache:
        if item["u1"] < u_left - mm_to_ft(50.0) or item["u0"] > u_right + mm_to_ft(50.0):
            continue
        if item["z_bot_bb"] <= level_z + mm_to_ft(500.0):
            continue
        u_ov = min(item["u1"], u_right) - max(item["u0"], u_left)
        if u_ov <= mm_to_ft(20.0):
            continue
        cw0, cw1 = item["w0"], item["w1"]
        if cw0 <= mm_to_ft(20.0) and cw1 >= -mm_to_ft(20.0):
            cut_cands.append((abs(0.5 * (cw0 + cw1)), -u_ov, item))
        else:
            near_cands.append((min(abs(cw0), abs(cw1)), -u_ov, item))

    chosen = None
    if cut_cands:
        cut_cands.sort(key=lambda x: (x[0], x[1]))
        chosen = cut_cands[0][2]
    elif near_cands:
        near_cands.sort(key=lambda x: (x[0], x[1]))
        chosen = near_cands[0][2]

    if chosen is not None:
        u_sample = min(max(u_mid, chosen["u0"] + mm_to_ft(10.0)), chosen["u1"] - mm_to_ft(10.0))
        z_face = _extract_bottom_face_z_from_ceiling(view, chosen["el"], u_sample, w_target=0.0)
        return z_face if z_face is not None else chosen["z_bot_bb"]

    # Fallback theo tường biên (Host + Link)
    ref_walls = [w for w in (room_ctx["left_el"], room_ctx["right_el"]) if w is not None]
    if not ref_walls:
        ref_walls = room_ctx["walls_in_view"]
    if ref_walls:
        z_tops = []
        for w in ref_walls:
            uvw = get_el_bb_uv(view, w, prefer_view=True)
            if uvw is not None:
                z_tops.append(point_from_uv(view, 0.0, uvw[3], 0.0).Z)
        if z_tops and max(z_tops) > level_z + mm_to_ft(200.0):
            return max(z_tops)

    return level_z + mm_to_ft(2400.0)


def get_ceiling_z_at_edge(
    view, u_edge, w_wall_front, level_z, door_top_z, host_wall, room_ctx, ceilings_cache, default_ceiling_z
):
    """Tìm chính xác cao độ đáy trần tại vị trí u_edge của từng cửa (hỗ trợ cả trần giật cấp, Host + Link)."""
    # Điểm thăm dò ngay phía trong phòng trước mặt tường (w_wall_front < 0, tiến về 0 là vào trong phòng)
    w_probe = min(-mm_to_ft(20.0), w_wall_front + mm_to_ft(150.0))
    if w_wall_front >= -mm_to_ft(20.0):
        w_probe = -mm_to_ft(50.0)

    candidates = []
    min_valid_z = max(level_z + mm_to_ft(500.0), door_top_z - mm_to_ft(100.0))
    max_valid_z = level_z + mm_to_ft(8000.0)

    for item in ceilings_cache:
        if item["u1"] < u_edge - mm_to_ft(80.0) or item["u0"] > u_edge + mm_to_ft(80.0):
            continue
        if item["z_bot_bb"] < min_valid_z or item["z_bot_bb"] > max_valid_z:
            continue

        # Kiểm tra trần nằm phía trong phòng giữa camera (w=0) và tường chứa cửa (w_wall_front)
        cw0, cw1 = item["w0"], item["w1"]
        if cw1 < w_wall_front - mm_to_ft(150.0):
            # Trần ở phòng phía sau tường chứa cửa -> bỏ qua
            continue
        if cw0 > mm_to_ft(150.0):
            # Trần hoàn toàn ở phía sau lưng camera -> bỏ qua
            continue

        # Tính khoảng cách theo chiều sâu W từ w_probe tới khoảng [cw0, cw1]
        if cw0 <= w_probe <= cw1:
            w_dist = 0.0
        else:
            w_dist = min(abs(w_probe - cw0), abs(w_probe - cw1))

        # Kiểm tra xem u_edge có lọt hẳn trong [u0, u1] không
        if item["u0"] <= u_edge <= item["u1"]:
            u_dist = 0.0
        else:
            u_dist = min(abs(u_edge - item["u0"]), abs(u_edge - item["u1"]))

        z_face = _extract_bottom_face_z_from_ceiling(view, item["el"], u_edge, w_target=w_probe)
        z_val = z_face if z_face is not None else item["z_bot_bb"]
        if z_val < min_valid_z or z_val > max_valid_z:
            continue

        # Ưu tiên trần phủ đúng (u_dist, w_dist nhỏ nhất), sau đó trần thấp nhất (trần tầng hiện hành)
        candidates.append((round(ft_to_mm(u_dist) / 10.0), round(ft_to_mm(w_dist) / 20.0), z_val))

    if candidates:
        candidates.sort(key=lambda x: (x[0], x[1], x[2]))
        return candidates[0][2]

    if default_ceiling_z is not None and default_ceiling_z > level_z + mm_to_ft(200.0):
        return default_ceiling_z

    if host_wall is not None:
        uvw = get_el_bb_uv(view, host_wall, prefer_view=True)
        if uvw is not None:
            wz = point_from_uv(view, 0.0, uvw[3], 0.0).Z
            if wz > level_z + mm_to_ft(200.0):
                return wz

    return level_z + mm_to_ft(2400.0)


def collect_occluder_wall_solids(doc, view):
    """Thu thập tường đặc & curtain wall song song mặt cắt (Host + Link) để ray-cast lọc cửa bị che khuất."""
    occluders = []
    walls = collect_cat_in_view(doc, view, BuiltInCategory.OST_Walls, use_outline=True)
    r_dir = view.RightDirection.Normalize()

    for w in walls:
        if not isinstance(w, Wall) or is_el_hidden_in_view(doc, view, w):
            continue
        uvw = get_el_bb_uv(view, w, prefer_view=False)
        if uvw is None:
            continue
        if uvw[4] > mm_to_ft(20.0):
            continue

        wkey = el_key(w)
        tf = get_el_tf(w)
        inv_tf = get_el_inv_tf(w)

        is_cw = False
        try:
            if w.CurtainGrid is not None or (w.WallType and w.WallType.Kind == WallKind.Curtain):
                is_cw = True
        except Exception:
            pass

        if is_cw:
            if isinstance(w.Location, LocationCurve) and isinstance(w.Location.Curve, Line):
                d = tf.OfVector(w.Location.Curve.Direction).Normalize()
                if abs(d.DotProduct(r_dir)) > 0.7:
                    occluders.append((wkey, [], uvw, True, inv_tf))
            continue

        opt = make_geom_options(view, w, compute_refs=False, include_non_visible=False, force_fine=False)
        solids = []
        try:
            geom = w.get_Geometry(opt)
            if geom:
                for obj in geom:
                    if isinstance(obj, Solid) and obj.Volume > 1e-6:
                        solids.append(obj)
                    elif isinstance(obj, GeometryInstance):
                        for sub in obj.GetInstanceGeometry():
                            if isinstance(sub, Solid) and sub.Volume > 1e-6:
                                solids.append(sub)
        except Exception:
            pass

        if solids:
            occluders.append((wkey, solids, uvw, False, inv_tf))
    return occluders


def is_ray_blocked_by_walls(doc, view, pt_start, pt_end, occluders, ignore_wall_keys):
    ray_host = safe_create_line(doc, pt_start, pt_end)
    if not ray_host:
        return False

    u_s, v_s, w_s = view_coords(view, pt_start)
    u_e, v_e, w_e = view_coords(view, pt_end)
    u_lo, u_hi = min(u_s, u_e), max(u_s, u_e)
    v_lo, v_hi = min(v_s, v_e), max(v_s, v_e)
    w_lo, w_hi = min(w_s, w_e), max(w_s, w_e)

    sci_opts = SolidCurveIntersectionOptions()
    for wkey, solids, uvw, is_cw, inv_tf in occluders:
        if wkey in ignore_wall_keys:
            continue
        if uvw[1] < u_lo - mm_to_ft(5.0) or uvw[0] > u_hi + mm_to_ft(5.0):
            continue
        if uvw[3] < v_lo - mm_to_ft(5.0) or uvw[2] > v_hi + mm_to_ft(5.0):
            continue
        if uvw[5] < w_lo - mm_to_ft(5.0) or uvw[4] > w_hi + mm_to_ft(5.0):
            continue

        if is_cw:
            cw_w = 0.5 * (uvw[4] + uvw[5])
            if w_lo < cw_w - mm_to_ft(30.0) and w_hi > cw_w + mm_to_ft(10.0):
                return True
            continue

        # Chuyển tia về hệ tọa độ của tường (nếu tường nằm trong Revit Link) để cắt Solid chính xác
        if inv_tf is not None and (not inv_tf.IsIdentity):
            ray = safe_create_line(doc, inv_tf.OfPoint(pt_start), inv_tf.OfPoint(pt_end))
            if ray is None:
                continue
        else:
            ray = ray_host

        for s in solids:
            try:
                res = s.IntersectWithCurve(ray, sci_opts)
                if res and res.SegmentCount > 0:
                    for i in range(res.SegmentCount):
                        seg = res.GetCurveSegment(i)
                        if seg and seg.Length > mm_to_ft(15.0):
                            return True
            except Exception:
                continue
    return False


# ==============================================================================
# XÁC ĐỊNH ĐỘ CAO MÉP TRÊN WALL: SWEEP TẠI TỪNG VỊ TRÍ CỬA
# ==============================================================================
def get_wall_exterior_normal_xy(wall):
    if wall is None or not isinstance(wall, Wall):
        return None
    tf = get_el_tf(wall)
    try:
        ext_refs = HostObjectUtils.GetSideFaces(wall, ShellLayerType.Exterior)
        if ext_refs and len(ext_refs) > 0:
            geom_obj = wall.GetGeometryObjectFromReference(ext_refs[0])
            if isinstance(geom_obj, PlanarFace):
                n = tf.OfVector(geom_obj.FaceNormal)
                v = XYZ(n.X, n.Y, 0.0)
                if v.GetLength() > 1e-6:
                    return v.Normalize()
    except Exception:
        pass
    try:
        ori = tf.OfVector(wall.Orientation)
        v = XYZ(ori.X, ori.Y, 0.0)
        if v.GetLength() > 1e-6:
            return v.Normalize()
    except Exception:
        pass
    return None


def get_wall_camera_side(wall, view):
    """Xác định mặt tường (WallSide.Exterior hay WallSide.Interior) đang hướng về phía camera của View."""
    ext_n = get_wall_exterior_normal_xy(wall)
    if ext_n is None:
        return None
    vdir = XYZ(view.ViewDirection.X, view.ViewDirection.Y, 0.0)
    if vdir.GetLength() <= 1e-6:
        return None
    vdir = vdir.Normalize()
    dot = ext_n.DotProduct(vdir)
    if dot > 0.5:
        return WallSide.Exterior
    if dot < -0.5:
        return WallSide.Interior
    return None


def _extract_solid_boxes_uvz(view, el):
    """Trích xuất danh sách box chặt (u0, u1, z0, z1, w0, w1) cho từng Solid riêng biệt (Host + Link)."""
    boxes = []
    base_tf = get_el_tf(el)

    def _collect_with_opt(opt):
        local_boxes = []

        def _walk(geom, tf):
            if not geom:
                return
            for obj in geom:
                if isinstance(obj, GeometryInstance):
                    sub_tf = tf.Multiply(obj.Transform) if tf else obj.Transform
                    _walk(obj.GetSymbolGeometry(), sub_tf)
                elif isinstance(obj, Solid) and obj.Volume > 1e-8:
                    us, zs, ws = [], [], []
                    for edge in obj.Edges:
                        try:
                            for p in edge.Tessellate():
                                wp = tf.OfPoint(p) if tf else p
                                uu, _, ww = view_coords(view, wp)
                                us.append(uu)
                                zs.append(wp.Z)
                                ws.append(ww)
                        except Exception:
                            continue
                    if not us:
                        for face in obj.Faces:
                            try:
                                fbb = face.GetBoundingBox()
                                for fu in (fbb.Min.U, fbb.Max.U):
                                    for fv in (fbb.Min.V, fbb.Max.V):
                                        p = face.Evaluate(UV(fu, fv))
                                        wp = tf.OfPoint(p) if tf else p
                                        uu, _, ww = view_coords(view, wp)
                                        us.append(uu)
                                        zs.append(wp.Z)
                                        ws.append(ww)
                            except Exception:
                                continue
                    if us and zs and ws:
                        local_boxes.append((min(us), max(us), min(zs), max(zs), min(ws), max(ws)))

        try:
            _walk(el.get_Geometry(opt), base_tf)
        except Exception:
            pass
        return local_boxes

    opt1 = make_geom_options(view, el, compute_refs=False, include_non_visible=False, force_fine=False)
    boxes = _collect_with_opt(opt1)

    if not boxes:
        opt2 = make_geom_options(view, el, compute_refs=False, include_non_visible=False, force_fine=True)
        boxes = _collect_with_opt(opt2)

    if not boxes:
        uvw = get_el_bb_uv(view, el, prefer_view=True)
        if uvw is not None:
            u0, u1, v0, v1, w0, w1 = uvw
            z0 = point_from_uv(view, 0.0, v0, 0.0).Z
            z1 = point_from_uv(view, 0.0, v1, 0.0).Z
            boxes.append((u0, u1, z0, z1, w0, w1))

    return boxes


def collect_view_wall_sweeps(doc, view, extra_host_walls=None):
    """Thu thập toàn bộ Wall: Sweep nằm ngang (không phải Reveal) từ cả file Host và Revit Link."""
    sweep_map = {}

    # 1. Quét theo View (Host + Link)
    for sw in collect_class_in_view(doc, view, WallSweep, use_outline=True, check_bic=BuiltInCategory.OST_Cornices):
        sweep_map[el_key(sw)] = sw

    # 2. Bổ sung WallSweep trực tiếp từ các tường hiển thị (cả tường Host lẫn tường Link)
    if extra_host_walls:
        sw_filter = ElementClassFilter(WallSweep)
        for w in extra_host_walls:
            if not isinstance(w, Wall):
                continue
            w_ctx = get_el_ctx(w)
            w_doc = get_el_doc(doc, w)
            try:
                for sid in w.GetDependentElements(sw_filter):
                    el = w_doc.GetElement(sid)
                    if isinstance(el, WallSweep):
                        register_el_ctx(el, w_ctx)
                        sk = el_key(el)
                        if sk not in sweep_map:
                            sweep_map[sk] = el
            except Exception:
                pass

    sweeps_cache = []
    r_dir = view.RightDirection.Normalize()

    for sw in sweep_map.values():
        try:
            if is_el_hidden_in_view(doc, view, sw):
                continue
            info = sw.GetWallSweepInfo()
            if info is None:
                continue
            if info.WallSweepType != WallSweepType.Sweep:
                continue
            if info.IsVertical:
                continue
        except Exception:
            continue

        sw_ctx = get_el_ctx(sw)
        sw_doc = get_el_doc(doc, sw)
        host_keys = set()
        host_w_ranges = []
        has_parallel_host = False

        try:
            for hid in sw.GetHostIds():
                hw = sw_doc.GetElement(hid)
                if isinstance(hw, Wall):
                    register_el_ctx(hw, sw_ctx)
                    host_keys.add(el_key(hw))
                    hw_tf = get_el_tf(hw)
                    is_par = True
                    if isinstance(hw.Location, LocationCurve) and isinstance(hw.Location.Curve, Line):
                        hdir = hw_tf.OfVector(hw.Location.Curve.Direction).Normalize()
                        is_par = abs(hdir.DotProduct(r_dir)) > 0.70
                    if is_par:
                        has_parallel_host = True
                        huvw = get_el_bb_uv(view, hw, prefer_view=False)
                        if huvw is not None:
                            host_w_ranges.append((huvw[4], huvw[5]))
                else:
                    host_keys.add((sw_ctx["id"] if sw_ctx is not None else 0, eid_int(hid)))
        except Exception:
            pass

        # Bỏ qua WallSweep nằm trên tường vuông góc mặt cắt View (tránh bắt nhầm 巾木 tường bên gần góc phòng)
        if host_keys and not has_parallel_host:
            continue

        raw_boxes = _extract_solid_boxes_uvz(view, sw)
        if not raw_boxes:
            continue

        # Lọc theo tọa độ chiều sâu 3D thực (W) thay vì info.WallSide (do WallSide không đổi khi tường bị Flip):
        # chỉ giữ Sweep nằm ở mặt hướng về phía camera của tường host!
        front_boxes = []
        w_front_tol = mm_to_ft(5.0)
        for box in raw_boxes:
            su0, su1, sz0, sz1, sw0, sw1 = box
            if host_w_ranges:
                sw_mid = 0.5 * (sw0 + sw1)
                on_front_face = any(
                    sw_mid >= 0.5 * (hw0 + hw1) - w_front_tol
                    for (hw0, hw1) in host_w_ranges
                )
                if not on_front_face:
                    continue
            front_boxes.append(box)

        if not front_boxes:
            continue

        sweeps_cache.append({
            "el": sw,
            "wall_side": info.WallSide,
            "host_keys": host_keys,
            "host_w_ranges": host_w_ranges,
            "boxes": front_boxes,
        })

    return sweeps_cache


def _get_integral_wall_sweep_top_z(doc, host_wall, camera_side, level_z, ceiling_z):
    """Fallback: kiểm tra Sweep tích hợp trong CompoundStructure của Basic Wall (Host + Link)."""
    if host_wall is None or not isinstance(host_wall, Wall):
        return None
    w_doc = get_el_doc(doc, host_wall)
    try:
        wt = host_wall.WallType
        if wt is None or wt.Kind != WallKind.Basic:
            return None
        cs = wt.GetCompoundStructure()
        if cs is None:
            return None
        infos = cs.GetWallSweepsInfo(WallSweepType.Sweep)
        if not infos:
            return None
    except Exception:
        return None

    best_top_z = None
    for info in infos:
        try:
            if info.WallSweepType != WallSweepType.Sweep:
                continue
            if camera_side is not None and info.WallSide != camera_side:
                continue
            if info.DistanceMeasuredFrom != DistanceMeasuredFrom.Base:
                continue
            base_dist = info.Distance
            prof_h = 0.0
            prof_el = w_doc.GetElement(info.ProfileId)
            if prof_el is not None:
                p_h = get_double_param_ft(
                    prof_el,
                    names=(u"Height", u"H", u"高さ", u"巾木高さ", u"Width")
                )
                if p_h is not None:
                    prof_h = p_h
            z_top = level_z + base_dist + prof_h
            if level_z + mm_to_ft(5.0) <= z_top < ceiling_z - mm_to_ft(200.0):
                if best_top_z is None or z_top > best_top_z:
                    best_top_z = z_top
        except Exception:
            continue
    return best_top_z


def get_wall_sweep_top_z_at_edge(
    doc, view, host_wall, camera_side, w_wall_front, u_edge, edge_side, is_door,
    level_z, ceiling_z, sweeps_cache, room_ctx=None
):
    """
    Tìm cao độ mép trên của Wall: Sweep (巾木) tại đúng vị trí (u_edge, edge_side) của cửa / Curtain Wall (Host + Link).
    - Xác định Sweep trên mặt hướng về camera bằng tọa độ chiều sâu 3D thực (W), không bị lỗi khi tường Flip.
    - Ưu tiên Sweep gắn trực tiếp trên host_wall; tiếp theo Sweep đồng phẳng trên tường hoàn thiện/tường kề
      hoặc tường Basic bao quanh Curtain Wall (chênh W <= 300mm, hỗ trợ chéo Host <-> Link).
    - Hỗ trợ trường hợp 2 bên trái/phải của cùng 1 cửa có 2 Wall: Sweep cao độ khác nhau (VD: H60 và H100).
    - Nếu trên chính tường đó có Wall: Sweep nhưng bị cắt xa quá 500mm -> fallback về Sweep gần nhất trên cùng mặt tường.
    - Nếu thực sự không có Wall: Sweep trên mặt tường này -> trả về level_z.
    """
    host_k = el_key(host_wall) if host_wall is not None else (-1, -1)
    search_margin = mm_to_ft(SWEEP_SEARCH_MARGIN_MM)
    w_tol = mm_to_ft(SWEEP_W_TOL_MM)
    cover_tol = mm_to_ft(25.0)
    near_floor_min = level_z - mm_to_ft(150.0)
    near_floor_max_bot = level_z + mm_to_ft(450.0)
    max_sweep_top = ceiling_z - mm_to_ft(200.0)

    candidates = []          # (tier, dist_u_bucket, w_diff_bucket, -z_top, z_top)
    same_wall_fallback = []  # (tier, dist_u_bucket, w_diff_bucket, -z_top, z_top)

    u_room_min = room_ctx["u_left"] - mm_to_ft(200.0) if room_ctx else None
    u_room_max = room_ctx["u_right"] + mm_to_ft(200.0) if room_ctx else None

    for sw_item in sweeps_cache:
        is_direct_host = (host_k[1] > 0 and host_k in sw_item["host_keys"])
        tier = 0 if is_direct_host else 1

        for su0, su1, sz0, sz1, sw0, sw1 in sw_item["boxes"]:
            # Chỉ lấy Sweep chân tường / 巾木 (đáy gần sàn, đỉnh thấp hơn trần)
            if sz0 < near_floor_min or sz0 > near_floor_max_bot:
                continue
            if sz1 <= level_z + mm_to_ft(3.0) or sz1 >= max_sweep_top:
                continue

            # Kiểm tra chiều sâu W (cùng mặt tường hướng camera, loại Sweep phòng phía sau)
            w_diff = abs(sw1 - w_wall_front)
            if tier == 1 and w_diff > w_tol:
                continue
            if tier == 0 and w_diff > mm_to_ft(350.0):
                continue

            # Tính khoảng cách theo phương ngang U tại đúng cạnh LEFT / RIGHT
            if su0 - cover_tol <= u_edge <= su1 + cover_tol:
                dist_u = 0.0
            elif edge_side == u"LEFT":
                if su0 <= u_edge + cover_tol and su1 >= u_edge - search_margin:
                    dist_u = max(0.0, u_edge - su1)
                elif (not is_door) and su0 <= u_edge + search_margin and su1 >= u_edge - search_margin:
                    dist_u = min(abs(u_edge - su0), abs(u_edge - su1))
                else:
                    dist_u = None
            else:
                if su1 >= u_edge - cover_tol and su0 <= u_edge + search_margin:
                    dist_u = max(0.0, su0 - u_edge)
                elif (not is_door) and su0 <= u_edge + search_margin and su1 >= u_edge - search_margin:
                    dist_u = min(abs(u_edge - su0), abs(u_edge - su1))
                else:
                    dist_u = None

            if dist_u is not None:
                candidates.append((
                    tier,
                    round(ft_to_mm(dist_u) / 5.0),
                    round(ft_to_mm(w_diff) / 10.0),
                    -sz1,
                    sz1,
                ))
            else:
                # Fallback dự phòng cho Sweep nằm trên chính mặt tường này trong phạm vi phòng
                in_room_u = True
                if u_room_min is not None and u_room_max is not None:
                    if su1 < u_room_min or su0 > u_room_max:
                        in_room_u = False
                if in_room_u and (is_direct_host or w_diff <= mm_to_ft(100.0)):
                    raw_du = min(abs(u_edge - su0), abs(u_edge - su1))
                    same_wall_fallback.append((
                        tier,
                        round(ft_to_mm(raw_du) / 10.0),
                        round(ft_to_mm(w_diff) / 10.0),
                        -sz1,
                        sz1,
                    ))

    if candidates:
        candidates.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
        return candidates[0][4], True

    if same_wall_fallback:
        same_wall_fallback.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
        return same_wall_fallback[0][4], True

    # Fallback: Sweep tích hợp trong CompoundStructure của Basic Wall
    integral_z = _get_integral_wall_sweep_top_z(doc, host_wall, camera_side, level_z, ceiling_z)
    if integral_z is not None:
        return integral_z, True

    return level_z, False


# ==============================================================================
# LỌC CỬA ĐI / CỬA SỔ & TRÍCH XUẤT VIỀN NGOÀI KHUNG CỬA + REFERENCE ĐỂ LOCK
# ==============================================================================
def is_excluded_host_wall(opening):
    """Trả về True nếu cửa nằm trên Basic Wall có Type Name chứa トイレブース hoặc パーティション."""
    host = get_el_host(opening)
    if host is None or not isinstance(host, Wall):
        return False
    wt = getattr(host, "WallType", None)
    if wt is None:
        return False
    try:
        if wt.Kind != WallKind.Basic:
            return False
    except Exception:
        return False

    raw_names = [get_el_name(wt), get_el_name(host)]
    for raw in raw_names:
        if not raw:
            continue
        norm = normalize_text(raw)
        for kw in EXCLUDED_WALL_KEYWORDS:
            if kw in raw or normalize_text(kw) in norm:
                return True
    return False


def is_blank_curtain_fix_panel(opening):
    """Loại bỏ các tấm kính FIX trống thuộc Curtain Wall nếu vô tình nằm trong category Doors/Windows."""
    host = get_el_host(opening)
    is_cw_host = False
    if isinstance(host, Wall):
        try:
            if host.CurtainGrid is not None or (host.WallType and host.WallType.Kind == WallKind.Curtain):
                is_cw_host = True
        except Exception:
            pass
    if not is_cw_host:
        return False

    sym = opening.Symbol if hasattr(opening, "Symbol") else None
    code = get_param_str(opening, u"建具 種類") or get_param_str(sym, u"建具 種類")
    if code and code not in (u"-", u"－"):
        return False

    # Nếu có parameter 建具 種類 nhưng để trống / "-" trên Curtain Wall -> là panel FIX trống
    has_code_param = (
        (opening.LookupParameter(u"建具 種類") is not None)
        or (sym is not None and sym.LookupParameter(u"建具 種類") is not None)
    )
    if has_code_param:
        return True
    return False


def is_front_facing_opening(view, opening):
    """Chỉ nhận cửa mặt chính (khung song song mặt phẳng View), loại bỏ cửa bị cắt ngang trên tường bên (Host + Link)."""
    r_dir = view.RightDirection.Normalize()
    v_dir = view.ViewDirection.Normalize()
    tf = get_el_tf(opening)

    host = get_el_host(opening)
    if isinstance(host, Wall) and isinstance(host.Location, LocationCurve):
        c = host.Location.Curve
        if isinstance(c, Line):
            wdir = get_el_tf(host).OfVector(c.Direction).Normalize()
            return abs(wdir.DotProduct(r_dir)) > 0.70

    try:
        hand = opening.HandOrientation
        if hand is not None and hand.GetLength() > 1e-6:
            h_w = tf.OfVector(hand).Normalize()
            if abs(h_w.DotProduct(r_dir)) > 0.70:
                return True
            if abs(h_w.DotProduct(v_dir)) > 0.70:
                return False
    except Exception:
        pass

    try:
        facing = opening.FacingOrientation
        if facing is not None and facing.GetLength() > 1e-6:
            f_w = tf.OfVector(facing).Normalize()
            return abs(f_w.DotProduct(v_dir)) > 0.70
    except Exception:
        pass

    return True


def _get_element_solid_box_uvzw(view, el):
    boxes = _extract_solid_boxes_uvz(view, el)
    if not boxes:
        return None
    return (
        min(b[0] for b in boxes),
        max(b[1] for b in boxes),
        min(b[2] for b in boxes),
        max(b[3] for b in boxes),
        min(b[4] for b in boxes),
        max(b[5] for b in boxes),
    )


def _is_opening_visible_in_room(doc, view, opening, box, room_ctx, level_z, ceiling_z, occluders):
    u0, u1, z0, z1, w0, w1 = box
    u_left = room_ctx["u_left"]
    u_right = room_ctx["u_right"]

    # Phải nằm trước mặt cắt camera (w0 < -10mm) và trong chiều cao phòng
    if w0 >= -mm_to_ft(10.0):
        return False
    if z1 <= level_z + mm_to_ft(30.0) or z0 >= ceiling_z - mm_to_ft(20.0):
        return False

    # Kiểm tra lọt trong vùng ngang phòng / CropBox
    cu0 = max(u0, u_left)
    cu1 = min(u1, u_right)
    if room_ctx["crop_bounds"] is not None:
        cb_u0, cb_u1, _, _ = room_ctx["crop_bounds"]
        cu0 = max(cu0, cb_u0)
        cu1 = min(cu1, cb_u1)

    cz0 = max(z0, level_z)
    cz1 = min(z1, ceiling_z)
    if (cu1 - cu0) < mm_to_ft(40.0) or (cz1 - cz0) < mm_to_ft(40.0):
        return False

    # Kiểm tra che khuất 3D bằng ray-cast qua tường (không tính đồ nội thất / TOLET)
    ignore_keys = set([el_key(opening)])
    host = get_el_host(opening)
    if host is not None:
        ignore_keys.add(el_key(host))
    if room_ctx["left_el"] is not None:
        ignore_keys.add(el_key(room_ctx["left_el"]))
    if room_ctx["right_el"] is not None:
        ignore_keys.add(el_key(room_ctx["right_el"]))

    w_front = min(w1, -mm_to_ft(15.0))
    if w_front >= -mm_to_ft(10.0):
        return True

    u_fracs = (0.2, 0.5, 0.8) if (cu1 - cu0) > mm_to_ft(200.0) else (0.5,)
    z_fracs = (0.2, 0.5, 0.8) if (cz1 - cz0) > mm_to_ft(200.0) else (0.5,)
    clear_hits = 0
    total_rays = 0
    for uf in u_fracs:
        us = cu0 + (cu1 - cu0) * uf
        for zf in z_fracs:
            zs = cz0 + (cz1 - cz0) * zf
            total_rays += 1
            p_cam = point_from_uz(view, us, zs, -mm_to_ft(5.0))
            p_tgt = point_from_uz(view, us, zs, w_front + mm_to_ft(15.0))
            if not is_ray_blocked_by_walls(doc, view, p_cam, p_tgt, occluders, ignore_keys):
                clear_hits += 1

    min_needed = 2 if total_rays >= 6 else 1
    return clear_hits >= min_needed


def _collect_vertical_face_and_line_refs(view, el, use_fine=False):
    """
    Thu thập tất cả mặt đứng (PlanarFace, pháp tuyến song song RightDirection)
    và đường đứng (Line) có Reference hợp lệ từ GetSymbolGeometry() (hỗ trợ cả Host và Revit Link).
    Mọi Reference từ Link đều được tự động chuyển qua CreateLinkReference sang hệ Host.
    Trả về (v_faces, v_lines):
      - v_faces: list of dict {u, z0, z1, w0, w1, z_span, area, n_dot_r, ref}
      - v_lines: list of dict {u, z0, z1, z_span, ref}
    """
    opt = make_geom_options(view, el, compute_refs=True, include_non_visible=False, force_fine=use_fine)
    base_tf = get_el_tf(el)

    r_dir = view.RightDirection.Normalize()
    u_dir = view.UpDirection.Normalize()
    v_faces = []
    v_lines = []

    def _walk(geom, tf):
        if not geom:
            return
        for obj in geom:
            if isinstance(obj, GeometryInstance):
                sub_tf = tf.Multiply(obj.Transform) if tf else obj.Transform
                _walk(obj.GetSymbolGeometry(), sub_tf)
            elif isinstance(obj, Solid) and obj.Volume > 1e-8:
                for face in obj.Faces:
                    if not isinstance(face, PlanarFace):
                        continue
                    try:
                        fref = to_host_ref(face.Reference, el)
                        if not is_valid_ref(fref):
                            continue
                        n = tf.OfVector(face.FaceNormal).Normalize() if tf else face.FaceNormal.Normalize()
                        n_dot = n.DotProduct(r_dir)
                        if abs(n_dot) < 0.95:
                            continue

                        zs = []
                        us = []
                        ws = []
                        for loop in face.EdgeLoops:
                            for edge in loop:
                                for pt in edge.Tessellate():
                                    wp = tf.OfPoint(pt) if tf else pt
                                    uu, _, ww = view_coords(view, wp)
                                    us.append(uu)
                                    zs.append(wp.Z)
                                    ws.append(ww)
                        if not us or not zs:
                            wp = tf.OfPoint(face.Origin) if tf else face.Origin
                            uu, _, ww = view_coords(view, wp)
                            us = [uu]
                            zs = [wp.Z]
                            ws = [ww]

                        u_val = sum(us) / float(len(us))
                        z0, z1 = min(zs), max(zs)
                        w0_f, w1_f = min(ws), max(ws)
                        area = getattr(face, "Area", 0.0) or 0.0
                        v_faces.append({
                            "u": u_val,
                            "z0": z0,
                            "z1": z1,
                            "w0": w0_f,
                            "w1": w1_f,
                            "z_span": z1 - z0,
                            "area": area,
                            "n_dot_r": n_dot,
                            "ref": fref,
                        })
                    except Exception:
                        continue
            elif isinstance(obj, Line):
                try:
                    lref = to_host_ref(obj.Reference, el)
                    if not is_valid_ref(lref):
                        continue
                    p0 = tf.OfPoint(obj.GetEndPoint(0)) if tf else obj.GetEndPoint(0)
                    p1 = tf.OfPoint(obj.GetEndPoint(1)) if tf else obj.GetEndPoint(1)
                    d = (p1 - p0)
                    length = d.GetLength()
                    if length <= mm_to_ft(20.0):
                        continue
                    if abs(d.Normalize().DotProduct(u_dir)) < 0.98:
                        continue
                    u0, _, _ = view_coords(view, p0)
                    u1, _, _ = view_coords(view, p1)
                    v_lines.append({
                        "u": 0.5 * (u0 + u1),
                        "z0": min(p0.Z, p1.Z),
                        "z1": max(p0.Z, p1.Z),
                        "z_span": abs(p1.Z - p0.Z),
                        "ref": lref,
                    })
                except Exception:
                    continue

    try:
        _walk(el.get_Geometry(opt), base_tf)
    except Exception:
        pass

    return v_faces, v_lines


def _collect_wall_opening_cut_faces(view, wall, u_min, u_max, z_min, z_max):
    """Thu thập mặt đứng của tường tại lỗ mở cửa (fallback reference để Lock nếu mặt cửa không lock được)."""
    if wall is None or not isinstance(wall, Wall):
        return []
    v_faces, _ = _collect_vertical_face_and_line_refs(view, wall, use_fine=False)
    margin_u = mm_to_ft(80.0)
    margin_z = mm_to_ft(150.0)
    matched = []
    for f in v_faces:
        if f["u"] < u_min - margin_u or f["u"] > u_max + margin_u:
            continue
        if f["z1"] < z_min + mm_to_ft(100.0) or f["z0"] > z_max - mm_to_ft(100.0):
            continue
        if f["z_span"] < mm_to_ft(200.0):
            continue
        if f["z0"] < z_min - margin_z and f["z1"] > z_max + margin_z:
            # Mặt đầu tường cao suốt chiều cao tầng (không phải lỗ mở) -> vẫn giữ điểm thấp hơn
            pass
        matched.append(f)
    return matched


def _get_opening_nominal_width(opening):
    sym = opening.Symbol if hasattr(opening, "Symbol") else None
    w = get_double_param_ft(
        sym,
        bips=(BuiltInParameter.DOOR_WIDTH, BuiltInParameter.WINDOW_WIDTH, BuiltInParameter.FAMILY_WIDTH_PARAM),
        names=(u"Width", u"幅", u"有効幅", u"開口幅", u"W"),
    )
    if w is None:
        w = get_double_param_ft(
            opening,
            bips=(BuiltInParameter.DOOR_WIDTH, BuiltInParameter.WINDOW_WIDTH, BuiltInParameter.FAMILY_WIDTH_PARAM),
            names=(u"Width", u"幅", u"有効幅", u"開口幅", u"W"),
        )
    return w


def _get_opening_nominal_height(opening, box):
    sym = opening.Symbol if hasattr(opening, "Symbol") else None
    h = get_double_param_ft(
        sym,
        bips=(BuiltInParameter.DOOR_HEIGHT, BuiltInParameter.WINDOW_HEIGHT, BuiltInParameter.FAMILY_HEIGHT_PARAM),
        names=(u"Height", u"高さ", u"有効高さ", u"開口高さ"),
    )
    if h is None:
        h = get_double_param_ft(
            opening,
            bips=(BuiltInParameter.DOOR_HEIGHT, BuiltInParameter.WINDOW_HEIGHT, BuiltInParameter.FAMILY_HEIGHT_PARAM),
            names=(u"Height", u"高さ", u"有効高さ", u"開口高さ"),
        )
    if h is None and box is not None:
        h = max(mm_to_ft(300.0), box[3] - box[2])
    return h if h is not None else mm_to_ft(1200.0)


def _is_trim_sliding_door(opening):
    """Chỉ cắt về lỗ mở tường đối với cửa trượt dạng treo (ハンガー) hoặc âm tường (引込)."""
    fam = normalize_text(get_family_name(opening))
    typ = normalize_text(get_el_name(opening.Symbol)) if hasattr(opening, "Symbol") else u""
    full = fam + u" " + typ
    for kw in TRIM_SLIDING_DOOR_KEYWORDS:
        if normalize_text(kw) in full:
            return True
    return False


def extract_opening_outer_edges(doc, view, opening, box):
    """
    Trích xuất chính xác tọa độ U và danh sách Reference ưu tiên của 2 viền ngoài khung cửa (LEFT & RIGHT).
    - Lọc bỏ các gờ/viền mặt ngoài nhà (nằm hẳn phía sau tường host) để bám đúng khung cửa nhìn thấy trong phòng.
    - Với cửa ハンガー / 引込: giới hạn theo lỗ mở tường; với cửa 片引 khung nổi nguyên bộ (như D2): giữ toàn bộ viền ngoài khung.
    Trả về dict:
      {
        "left":  {"u": u_left,  "refs": [ref1, ref2, ...]},
        "right": {"u": u_right, "refs": [ref1, ref2, ...]},
      }
    """
    u_box0, u_box1, z_box0, z_box1, w_box0, w_box1 = box
    nom_h = _get_opening_nominal_height(opening, box)
    nom_w = _get_opening_nominal_width(opening)
    min_jamb_h = max(mm_to_ft(200.0), 0.42 * nom_h)

    v_faces, v_lines = _collect_vertical_face_and_line_refs(view, opening, use_fine=False)
    if not v_faces:
        v_faces, v_lines_fine = _collect_vertical_face_and_line_refs(view, opening, use_fine=True)
        if not v_lines:
            v_lines = v_lines_fine

    # Chỉ lấy mặt đứng có chiều cao ngang tầm thanh khung đứng (loại tay nắm, bản lề, ray ngắn, gờ bệ cửa)
    frame_faces = [f for f in v_faces if f["z_span"] >= min_jamb_h]
    if not frame_faces:
        frame_faces = list(v_faces)

    host_wall = get_el_host(opening)

    # Lọc các mặt đứng chạm tới mặt trong phòng (loại bỏ gờ mặt ngoài nhà như viền 5mm mặt ngoài của d窓_M1 / d窓_M17)
    if frame_faces and isinstance(host_wall, Wall):
        huvw = get_el_bb_uv(view, host_wall, prefer_view=False)
        if huvw is not None:
            hw0, hw1 = huvw[4], huvw[5]
            w_wall_mid = 0.5 * (hw0 + hw1)
            front_near = [f for f in frame_faces if f.get("w1", w_box1) >= hw1 - mm_to_ft(25.0)]
            if len(front_near) >= 2 and (max(f["u"] for f in front_near) - min(f["u"] for f in front_near)) > mm_to_ft(100.0):
                frame_faces = front_near
            else:
                front_half = [f for f in frame_faces if f.get("w1", w_box1) >= w_wall_mid]
                if len(front_half) >= 2 and (max(f["u"] for f in front_half) - min(f["u"] for f in front_half)) > mm_to_ft(100.0):
                    frame_faces = front_half

    wall_cut_faces = _collect_wall_opening_cut_faces(view, host_wall, u_box0, u_box1, z_box0, z_box1)

    # Chỉ cắt theo lỗ mở tường đối với cửa ハンガー / 引込 (cánh treo ngoài hoặc âm tường)
    if frame_faces and nom_w is not None and _is_trim_sliding_door(opening):
        f_u0 = min(f["u"] for f in frame_faces)
        f_u1 = max(f["u"] for f in frame_faces)
        if (f_u1 - f_u0) > nom_w + mm_to_ft(350.0) and len(wall_cut_faces) >= 2:
            # Tìm cặp mặt cắt tường có bề rộng gần nom_w nhất
            w_us = sorted(set(round(ft_to_mm(f["u"]), 1) for f in wall_cut_faces))
            best_pair = None
            best_err = None
            for i in range(len(w_us)):
                for j in range(i + 1, len(w_us)):
                    span = mm_to_ft(w_us[j] - w_us[i])
                    err = abs(span - nom_w)
                    if err <= mm_to_ft(200.0) and (best_err is None or err < best_err):
                        best_err = err
                        best_pair = (mm_to_ft(w_us[i]), mm_to_ft(w_us[j]))
            if best_pair is not None:
                c0, c1 = best_pair
                trim_pad = mm_to_ft(140.0)
                trimmed = [f for f in frame_faces if (c0 - trim_pad) <= f["u"] <= (c1 + trim_pad)]
                if len(trimmed) >= 2:
                    frame_faces = trimmed

    if frame_faces:
        u_left = min(f["u"] for f in frame_faces)
        u_right = max(f["u"] for f in frame_faces)
    elif v_lines:
        tall_lines = [l for l in v_lines if l["z_span"] >= min_jamb_h] or v_lines
        u_left = min(l["u"] for l in tall_lines)
        u_right = max(l["u"] for l in tall_lines)
    else:
        u_left = u_box0
        u_right = u_box1

    if u_right <= u_left + mm_to_ft(30.0):
        return None

    # Gom FamilyInstanceReferenceType Left/Right để bổ sung ứng viên Lock (chuyển sang Link Reference nếu từ Link)
    fi_lr_refs = []
    for rtype in (FamilyInstanceReferenceType.Left, FamilyInstanceReferenceType.Right):
        try:
            rlist = opening.GetReferences(rtype)
            if rlist:
                for r in rlist:
                    hr = to_host_ref(r, opening)
                    if is_valid_ref(hr):
                        fi_lr_refs.append(hr)
        except Exception:
            pass

    def _build_edge_refs(u_edge, is_left):
        tol_face = mm_to_ft(3.0)
        refs = []
        seen_stable = set()

        def _add(ref):
            if not is_valid_ref(ref):
                return
            try:
                st = ref.ConvertToStableRepresentation(doc)
            except Exception:
                st = None
            if st and st in seen_stable:
                return
            if st:
                seen_stable.add(st)
            refs.append(ref)

        # 1. Mặt đứng khung cửa nằm đúng tại u_edge (ưu tiên pháp tuyến hướng ra ngoài, diện tích & chiều cao lớn)
        near_faces = [f for f in frame_faces if abs(f["u"] - u_edge) <= tol_face]
        outward_sign = -1.0 if is_left else 1.0
        near_faces.sort(
            key=lambda f: (
                0 if (f["n_dot_r"] * outward_sign > 0.5) else 1,
                round(ft_to_mm(abs(f["u"] - u_edge)), 1),
                -f["z_span"],
                -f["area"],
            )
        )
        for f in near_faces:
            _add(f["ref"])

        # 2. Đường đứng 2D/3D nằm đúng tại u_edge
        near_lines = [l for l in v_lines if abs(l["u"] - u_edge) <= tol_face]
        near_lines.sort(key=lambda l: (round(ft_to_mm(abs(l["u"] - u_edge)), 1), -l["z_span"]))
        for l in near_lines:
            _add(l["ref"])

        # 3. Mặt phẳng tham chiếu Left/Right của Family cửa (sẽ được kiểm tra vị trí bằng SubTransaction)
        for r in fi_lr_refs:
            _add(r)

        # 4. Mặt lỗ mở trên tường host trùng tại u_edge
        near_wfaces = [f for f in wall_cut_faces if abs(f["u"] - u_edge) <= tol_face]
        near_wfaces.sort(key=lambda f: (round(ft_to_mm(abs(f["u"] - u_edge)), 1), -f["z_span"]))
        for f in near_wfaces:
            _add(f["ref"])

        return refs

    return {
        "left": {"u": u_left, "refs": _build_edge_refs(u_left, True)},
        "right": {"u": u_right, "refs": _build_edge_refs(u_right, False)},
    }


def is_curtain_wall(el):
    if el is None or not isinstance(el, Wall):
        return False
    try:
        if el.CurtainGrid is not None:
            return True
        if el.WallType is not None and el.WallType.Kind == WallKind.Curtain:
            return True
    except Exception:
        pass
    return False


def is_hosted_on_curtain_wall(opening):
    host = get_el_host(opening)
    return is_curtain_wall(host)


def extract_curtain_wall_outer_mullion_edges(doc, view, cw):
    """
    Trích xuất 2 mép ngoài cùng của Mullion thuộc Curtain Wall (LEFT & RIGHT) kèm hộp bao Mullion chặt
    và danh sách Reference ưu tiên của Mullion ngoài cùng để Lock (hỗ trợ cả Host và Revit Link).
    Trả về dict:
      {
        "box": (u0, u1, z0, z1, w0, w1),
        "left":  {"u": u_left,  "refs": [...], "lock_keys": set(...)},
        "right": {"u": u_right, "refs": [...], "lock_keys": set(...)},
      }
    """
    if not is_curtain_wall(cw) or cw.CurtainGrid is None:
        return None

    cw_ctx = get_el_ctx(cw)
    cw_doc = get_el_doc(doc, cw)
    mullion_ids = list(cw.CurtainGrid.GetMullionIds())
    if not mullion_ids:
        return None

    all_m_boxes = []
    m_entries = []  # (mullion_el, m_box, is_vertical)

    for mid in mullion_ids:
        m = cw_doc.GetElement(mid)
        if m is None:
            continue
        register_el_ctx(m, cw_ctx)
        if is_el_hidden_in_view(doc, view, m):
            continue
        mboxes = _extract_solid_boxes_uvz(view, m)
        if not mboxes:
            muvw = get_el_bb_uv(view, m, prefer_view=True)
            if muvw is None:
                continue
            bu0, bu1, bv0, bv1, bw0, bw1 = muvw
            bz0 = point_from_uv(view, 0.0, bv0, 0.0).Z
            bz1 = point_from_uv(view, 0.0, bv1, 0.0).Z
            mboxes = [(bu0, bu1, bz0, bz1, bw0, bw1)]
        mu0 = min(b[0] for b in mboxes)
        mu1 = max(b[1] for b in mboxes)
        mz0 = min(b[2] for b in mboxes)
        mz1 = max(b[3] for b in mboxes)
        mw0 = min(b[4] for b in mboxes)
        mw1 = max(b[5] for b in mboxes)
        mbox = (mu0, mu1, mz0, mz1, mw0, mw1)
        is_vert = (mz1 - mz0) > (mu1 - mu0)
        all_m_boxes.append(mbox)
        m_entries.append((m, mbox, is_vert))

    if not all_m_boxes:
        return None

    cw_box = (
        min(b[0] for b in all_m_boxes),
        max(b[1] for b in all_m_boxes),
        min(b[2] for b in all_m_boxes),
        max(b[3] for b in all_m_boxes),
        min(b[4] for b in all_m_boxes),
        max(b[5] for b in all_m_boxes),
    )

    u_left = cw_box[0]
    u_right = cw_box[1]
    if u_right <= u_left + mm_to_ft(50.0):
        return None

    edge_tol = mm_to_ft(5.0)

    def _collect_mullion_edge_refs(u_edge, is_left):
        refs = []
        lock_keys = set([el_lock_key(cw)])
        seen_stable = set()

        def _add(ref):
            if not is_valid_ref(ref):
                return
            try:
                st = ref.ConvertToStableRepresentation(doc)
            except Exception:
                st = None
            if st and st in seen_stable:
                return
            if st:
                seen_stable.add(st)
            refs.append(ref)

        # Lấy các Mullion tiếp xúc mép ngoài cùng (ưu tiên thanh đứng dài nhất)
        edge_mullions = []
        for m, mbox, is_vert in m_entries:
            if is_left and abs(mbox[0] - u_edge) <= edge_tol:
                edge_mullions.append((0 if is_vert else 1, -(mbox[3] - mbox[2]), m))
            elif (not is_left) and abs(mbox[1] - u_edge) <= edge_tol:
                edge_mullions.append((0 if is_vert else 1, -(mbox[3] - mbox[2]), m))

        edge_mullions.sort(key=lambda x: (x[0], x[1]))
        outward_sign = -1.0 if is_left else 1.0
        tol_face = mm_to_ft(3.0)

        for _, _, m in edge_mullions:
            lock_keys.add(el_lock_key(m))
            vf, vl = _collect_vertical_face_and_line_refs(view, m, use_fine=False)
            if not vf:
                vf, vl2 = _collect_vertical_face_and_line_refs(view, m, use_fine=True)
                if not vl:
                    vl = vl2
            near_f = [f for f in vf if abs(f["u"] - u_edge) <= tol_face]
            near_f.sort(
                key=lambda f: (
                    0 if (f["n_dot_r"] * outward_sign > 0.5) else 1,
                    round(ft_to_mm(abs(f["u"] - u_edge)), 1),
                    -f["z_span"],
                    -f["area"],
                )
            )
            for f in near_f:
                _add(f["ref"])
            near_l = [l for l in vl if abs(l["u"] - u_edge) <= tol_face]
            near_l.sort(key=lambda l: -l["z_span"])
            for l in near_l:
                _add(l["ref"])

        return refs, lock_keys

    l_refs, l_lock_keys = _collect_mullion_edge_refs(u_left, True)
    r_refs, r_lock_keys = _collect_mullion_edge_refs(u_right, False)

    return {
        "box": cw_box,
        "left": {"u": u_left, "refs": l_refs, "lock_keys": l_lock_keys},
        "right": {"u": u_right, "refs": r_refs, "lock_keys": r_lock_keys},
    }


# ==============================================================================
# KHÓA (ALIGNMENT LOCK) DETAIL ITEM VỚI VIỀN NGOÀI KHUNG CỬA / MULLION
# ==============================================================================
def get_detail_item_vertical_refs(doc, view, inst):
    """Lấy danh sách Reference trục đứng của Detail Item スリット目地 (ưu tiên CenterLeftRight)."""
    refs = []
    seen = set()

    def _add(r):
        if not is_valid_ref(r):
            return
        try:
            st = r.ConvertToStableRepresentation(doc)
        except Exception:
            st = None
        if st and st in seen:
            return
        if st:
            seen.add(st)
        refs.append(r)

    # 1. Center (Left/Right) Reference Plane của family Detail Item
    try:
        rlist = inst.GetReferences(FamilyInstanceReferenceType.CenterLeftRight)
        if rlist:
            for r in rlist:
                _add(r)
    except Exception:
        pass

    # 2. Đường đứng (Line) đi qua tâm trục X=0 của Detail Item
    pt_loc = get_instance_location_point(inst)
    u_inst = view_coords(view, pt_loc)[0] if pt_loc is not None else None
    _, v_lines = _collect_vertical_face_and_line_refs(view, inst, use_fine=False)
    if u_inst is not None and v_lines:
        center_lines = [l for l in v_lines if abs(l["u"] - u_inst) <= mm_to_ft(2.0)]
        center_lines.sort(key=lambda l: -l["z_span"])
        for l in center_lines:
            _add(l["ref"])

    # 3. Fallback StrongReference
    try:
        rlist = inst.GetReferences(FamilyInstanceReferenceType.StrongReference)
        if rlist:
            for r in rlist:
                _add(r)
    except Exception:
        pass

    return refs


def is_locked_to_opening(doc, inst, opening, host_wall=None, extra_lock_keys=None):
    """Kiểm tra Detail Item đã có Alignment Constraint (Lock) gắn với cửa / Mullion (Host + Revit Link) chưa."""
    if inst is None or not inst.IsValidObject or opening is None:
        return False
    valid_lock_keys = set([el_lock_key(opening)])
    if host_wall is not None:
        valid_lock_keys.add(el_lock_key(host_wall))
    if extra_lock_keys:
        for lk in extra_lock_keys:
            valid_lock_keys.add(lk)

    try:
        cfilter = ElementCategoryFilter(BuiltInCategory.OST_Constraints)
        dep_ids = inst.GetDependentElements(cfilter)
        if not dep_ids:
            return False
        for cid in dep_ids:
            cel = doc.GetElement(cid)
            if not isinstance(cel, Dimension):
                continue
            try:
                is_locked = False
                if cel.NumberOfSegments > 0:
                    is_locked = any(seg.IsLocked for seg in cel.Segments)
                else:
                    is_locked = bool(cel.IsLocked)
                if not is_locked:
                    continue
                for r in cel.References:
                    e_id = eid_int(r.ElementId)
                    l_id = -1
                    try:
                        if hasattr(r, "LinkedElementId") and r.LinkedElementId is not None:
                            lv = eid_int(r.LinkedElementId)
                            if lv > 0:
                                l_id = lv
                    except Exception:
                        l_id = -1
                    if (e_id, l_id) in valid_lock_keys:
                        return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def clear_inst_constraints(doc, inst):
    """Gỡ các ràng buộc Alignment cũ trên Detail Item trước khi dịch chuyển ngang."""
    if inst is None or not inst.IsValidObject:
        return
    try:
        cfilter = ElementCategoryFilter(BuiltInCategory.OST_Constraints)
        dep_ids = list(inst.GetDependentElements(cfilter))
        for cid in dep_ids:
            cel = doc.GetElement(cid)
            if cel is None or not cel.IsValidObject:
                continue
            try:
                if isinstance(cel, Dimension):
                    if cel.NumberOfSegments > 0:
                        for seg in cel.Segments:
                            if seg.IsLocked:
                                seg.IsLocked = False
                    elif cel.IsLocked:
                        cel.IsLocked = False
                doc.Delete(cid)
            except Exception:
                pass
    except Exception:
        pass


def lock_detail_to_edge(doc, view, inst, u_target, edge_refs):
    """
    Tạo Alignment Lock (doc.Create.NewAlignment) khóa trục đứng Detail Item vào viền ngoài khung cửa.
    Dùng SubTransaction để đảm bảo không bao giờ làm lệch Detail Item ra khỏi u_target.
    """
    if inst is None or not inst.IsValidObject or not edge_refs:
        return False

    try:
        doc.Regenerate()
    except Exception:
        pass

    inst_refs = get_detail_item_vertical_refs(doc, view, inst)
    if not inst_refs:
        return False

    verify_tol = mm_to_ft(ALIGN_VERIFY_TOL_MM)

    for ref_door in edge_refs:
        for ref_inst in inst_refs:
            st = SubTransaction(doc)
            try:
                st.Start()
                align = doc.Create.NewAlignment(view, ref_door, ref_inst)
                if align is None or not align.IsValidObject:
                    st.RollBack()
                    continue
                doc.Regenerate()
                pt_after = get_instance_location_point(inst)
                if pt_after is not None:
                    u_after, _, _ = view_coords(view, pt_after)
                    if abs(u_after - u_target) > verify_tol:
                        st.RollBack()
                        continue
                st.Commit()
                return True
            except Exception:
                try:
                    if st.HasStarted() and not st.HasEnded():
                        st.RollBack()
                except Exception:
                    pass
            finally:
                try:
                    st.Dispose()
                except Exception:
                    pass
    return False


# ==============================================================================
# TÍNH TOÁN DANH SÁCH TARGET SLOT & ĐỒNG BỘ TRONG 1 VIEW
# ==============================================================================
def _compute_target_slots_for_view(doc, view, bottom_offset_mm=None, return_meta=False):
    """Phân tích View (Host + Revit Link) -> trả về (slots, openings_count, excluded_count[, level_meta]).
    - Nếu bottom_offset_mm là số (float): điểm dưới RonSlit = Level của View + bottom_offset_mm (mm).
    - Nếu bottom_offset_mm là None: tự động bắt điểm dưới theo mép trên Wall: Sweep (巾木) tại từng vị trí.
    """
    refresh_link_contexts(doc, view)

    room_ctx = get_view_room_context(doc, view)
    ref_elems = [e for e in (room_ctx["left_el"], room_ctx["right_el"]) if e is not None] or room_ctx["walls_in_view"]
    level_z, level_elem = get_view_level_z(doc, view, ref_elems, crop_bounds=room_ctx["crop_bounds"])
    level_meta = {
        "level_name": get_el_name(level_elem) if level_elem is not None else u"",
        "level_z_mm": round(ft_to_mm(level_z), 1),
    }

    ceilings_cache = collect_view_ceilings(doc, view)
    default_ceiling_z = get_room_default_ceiling_z(view, level_z, room_ctx, ceilings_cache)
    occluders = collect_occluder_wall_solids(doc, view)

    # Thu thập cửa đi & cửa sổ hiển thị trong View từ cả Host và Revit Link (bỏ qua cửa nằm trong Curtain Wall)
    raw_openings = []
    seen_okeys = set()
    for bic, is_door in ((BuiltInCategory.OST_Doors, True), (BuiltInCategory.OST_Windows, False)):
        els = collect_cat_in_view(doc, view, bic, use_outline=True)
        for el in els:
            if not isinstance(el, FamilyInstance):
                continue
            ok = el_key(el)
            if ok in seen_okeys:
                continue
            # Bỏ qua sub-component lồng bên trong family cha
            if getattr(el, "SuperComponent", None) is not None:
                continue
            if is_el_hidden_in_view(doc, view, el):
                continue
            # Cửa nằm trong Curtain Wall sẽ được đặt theo khung mép ngoài cùng Mullion của Curtain Wall
            if is_hosted_on_curtain_wall(el):
                continue
            seen_okeys.add(ok)
            raw_openings.append((el, is_door))

    # Thu thập các Curtain Wall mặt chính hiển thị trong View (Host + Link)
    r_dir = view.RightDirection.Normalize()
    front_curtain_walls = []
    for w in room_ctx["walls_in_view"]:
        if not is_curtain_wall(w):
            continue
        if isinstance(w.Location, LocationCurve) and isinstance(w.Location.Curve, Line):
            wdir = get_el_tf(w).OfVector(w.Location.Curve.Direction).Normalize()
            if abs(wdir.DotProduct(r_dir)) <= 0.70:
                continue
        front_curtain_walls.append(w)

    if not raw_openings and not front_curtain_walls:
        if return_meta:
            return [], 0, 0, level_meta
        return [], 0, 0

    use_fixed_offset = (bottom_offset_mm is not None)
    fixed_z_bottom = (level_z + mm_to_ft(bottom_offset_mm)) if use_fixed_offset else None

    # Chỉ quét WallSweep khi dùng chế độ tự động theo Wall: Sweep
    sweeps_cache = []
    if not use_fixed_offset:
        host_walls = list(room_ctx["walls_in_view"])
        for op, _ in raw_openings:
            hw = get_el_host(op)
            if isinstance(hw, Wall):
                host_walls.append(hw)
        sweeps_cache = collect_view_wall_sweeps(doc, view, extra_host_walls=host_walls)

    raw_slots = []
    valid_openings_count = 0
    excluded_count = 0

    crop_u_min = room_ctx["crop_bounds"][0] if room_ctx["crop_bounds"] is not None else room_ctx["u_left"]
    crop_u_max = room_ctx["crop_bounds"][1] if room_ctx["crop_bounds"] is not None else room_ctx["u_right"]
    room_u_min = min(room_ctx["u_left"], crop_u_min)
    room_u_max = max(room_ctx["u_right"], crop_u_max)
    edge_bound_tol = mm_to_ft(25.0)

    # A. Xử lý Cửa đi & Cửa sổ trên Basic Wall (Host + Link)
    for op, is_door in raw_openings:
        # 1. Loại panel kính FIX trống
        if is_blank_curtain_fix_panel(op):
            continue

        # 2. Chỉ lấy cửa mặt chính (không lấy cửa cắt ngang trên tường bên)
        if not is_front_facing_opening(view, op):
            continue

        # 3. Kiểm tra vị trí & che khuất 3D
        box = _get_element_solid_box_uvzw(view, op)
        if box is None:
            continue
        if not _is_opening_visible_in_room(doc, view, op, box, room_ctx, level_z, default_ceiling_z, occluders):
            continue

        # 4. Loại cửa trên Basic Wall có Type Name chứa トイレブース / パーティション
        if is_excluded_host_wall(op):
            excluded_count += 1
            continue

        # 5. Trích xuất 2 viền ngoài khung cửa (LEFT & RIGHT)
        edges = extract_opening_outer_edges(doc, view, op, box)
        if edges is None:
            continue

        host_wall = get_el_host(op)
        host_wall_uid = el_stable_uid(host_wall) if isinstance(host_wall, Wall) else u""
        camera_side = get_wall_camera_side(host_wall, view) if isinstance(host_wall, Wall) else None

        # Xác định chiều sâu mặt tường hướng camera (w_wall_front)
        w_wall_front = min(box[5], -mm_to_ft(5.0))
        if isinstance(host_wall, Wall):
            huvw = get_el_bb_uv(view, host_wall, prefer_view=False)
            if huvw is not None:
                w_wall_front = min(max(huvw[5], box[5]), -mm_to_ft(5.0))

        door_top_z = box[3]
        op_uid = el_stable_uid(op)
        valid_openings_count += 1

        for side_key, edge_side in (("left", u"LEFT"), ("right", u"RIGHT")):
            u_edge = edges[side_key]["u"]
            edge_refs = edges[side_key]["refs"]

            # Bỏ qua cạnh nằm hẳn ngoài Crop View / biên phòng
            if room_ctx["crop_bounds"] is not None:
                if u_edge < crop_u_min - edge_bound_tol or u_edge > crop_u_max + edge_bound_tol:
                    continue
            if u_edge < room_u_min - edge_bound_tol or u_edge > room_u_max + edge_bound_tol:
                continue

            z_top = get_ceiling_z_at_edge(
                view, u_edge, w_wall_front, level_z, door_top_z,
                host_wall, room_ctx, ceilings_cache, default_ceiling_z
            )
            if use_fixed_offset:
                z_bottom, has_sweep = fixed_z_bottom, False
            else:
                z_bottom, has_sweep = get_wall_sweep_top_z_at_edge(
                    doc, view, host_wall, camera_side, w_wall_front,
                    u_edge, edge_side, is_door, level_z, z_top, sweeps_cache,
                    room_ctx=room_ctx
                )
            height_ft = z_top - z_bottom
            if height_ft <= mm_to_ft(50.0):
                continue

            raw_slots.append({
                "opening": op,
                "opening_uid": op_uid,
                "host_wall": host_wall if isinstance(host_wall, Wall) else None,
                "host_wall_uid": host_wall_uid,
                "edge_side": edge_side,
                "is_door": is_door,
                "u_target": u_edge,
                "z_bottom": z_bottom,
                "z_top": z_top,
                "height_ft": height_ft,
                "has_sweep": has_sweep,
                "edge_refs": edge_refs,
                "lock_keys": set([el_lock_key(op)]),
            })

    # B. Xử lý Curtain Wall mặt chính (Host + Link) -> đặt RonSlit ở khung mép ngoài cùng Mullion
    for cw in front_curtain_walls:
        cw_edges = extract_curtain_wall_outer_mullion_edges(doc, view, cw)
        if cw_edges is None:
            continue
        m_box = cw_edges["box"]
        if not _is_opening_visible_in_room(doc, view, cw, m_box, room_ctx, level_z, default_ceiling_z, occluders):
            continue

        cw_w_front = min(m_box[5], -mm_to_ft(5.0))
        cw_top_z = m_box[3]
        cw_uid = el_stable_uid(cw)
        valid_openings_count += 1

        for side_key, edge_side in (("left", u"LEFT"), ("right", u"RIGHT")):
            u_edge = cw_edges[side_key]["u"]
            edge_refs = cw_edges[side_key]["refs"]
            lock_keys = cw_edges[side_key]["lock_keys"]

            if room_ctx["crop_bounds"] is not None:
                if u_edge < crop_u_min - edge_bound_tol or u_edge > crop_u_max + edge_bound_tol:
                    continue
            if u_edge < room_u_min - edge_bound_tol or u_edge > room_u_max + edge_bound_tol:
                continue

            z_top = get_ceiling_z_at_edge(
                view, u_edge, cw_w_front, level_z, cw_top_z,
                cw, room_ctx, ceilings_cache, default_ceiling_z
            )
            if use_fixed_offset:
                z_bottom, has_sweep = fixed_z_bottom, False
            else:
                z_bottom, has_sweep = get_wall_sweep_top_z_at_edge(
                    doc, view, cw, None, cw_w_front,
                    u_edge, edge_side, True, level_z, z_top, sweeps_cache,
                    room_ctx=room_ctx
                )
            height_ft = z_top - z_bottom
            if height_ft <= mm_to_ft(50.0):
                continue

            raw_slots.append({
                "opening": cw,
                "opening_uid": cw_uid,
                "host_wall": cw,
                "host_wall_uid": cw_uid,
                "edge_side": edge_side,
                "is_door": True,
                "u_target": u_edge,
                "z_bottom": z_bottom,
                "z_top": z_top,
                "height_ft": height_ft,
                "has_sweep": has_sweep,
                "edge_refs": edge_refs,
                "lock_keys": lock_keys,
            })

    # Khử trùng slot nếu 2 cửa đặt sát khít nhau (cùng tọa độ U trong phạm vi 10mm)
    raw_slots.sort(key=lambda s: (s["u_target"], s["opening_uid"], s["edge_side"]))
    dedup_tol = mm_to_ft(DEDUP_SLOT_U_TOL_MM)
    slots = []
    for sl in raw_slots:
        if slots and abs(sl["u_target"] - slots[-1]["u_target"]) <= dedup_tol:
            continue
        slots.append(sl)

    if return_meta:
        return slots, valid_openings_count, excluded_count, level_meta
    return slots, valid_openings_count, excluded_count


def _collect_existing_slits_in_view(doc, view):
    """Thu thập toàn bộ FamilyInstance Detail Item chứa スリット目地 đang có trong View."""
    items = []
    els = (
        FilteredElementCollector(doc, view.Id)
        .OfCategory(BuiltInCategory.OST_DetailComponents)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    vid_int = eid_int(view.Id)
    for el in els:
        if not is_slit_detail_instance(el):
            continue
        try:
            if eid_int(el.OwnerViewId) != vid_int:
                continue
        except Exception:
            continue
        pt = get_instance_location_point(el)
        if pt is None:
            continue
        u_val, _, _ = view_coords(view, pt)
        items.append({
            "inst": el,
            "id_int": eid_int(el.Id),
            "pt": pt,
            "u": u_val,
            "z": pt.Z,
            "height_ft": get_instance_height_ft(el),
            "link": read_ronslit_link(el),
        })
    return items


def _delete_element_safe(doc, el):
    if el is None or not el.IsValidObject:
        return False
    try:
        if el.Pinned:
            el.Pinned = False
    except Exception:
        pass
    clear_inst_constraints(doc, el)
    try:
        doc.Delete(el.Id)
        return True
    except Exception:
        return False


def _create_and_lock_slot(doc, view, symbol, slot):
    """Đặt mới 1 FamilyInstance スリット目地, gán Hieght, Lock vào khung cửa và ghi metadata."""
    pt_insert = point_from_uz(view, slot["u_target"], slot["z_bottom"], 0.0)
    inst = doc.Create.NewFamilyInstance(pt_insert, symbol, view)
    if inst is None or not inst.IsValidObject:
        return None, False

    set_instance_height_ft(inst, slot["height_ft"])
    write_ronslit_link(inst, slot["opening_uid"], slot["edge_side"], slot["host_wall_uid"])
    locked = lock_detail_to_edge(doc, view, inst, slot["u_target"], slot["edge_refs"])
    return inst, locked


def _update_matched_instance(doc, view, symbol, slot, existing):
    """
    Cập nhật một FamilyInstance đã khớp với slot:
      - Nếu đúng vị trí (U, Z), đúng Hieght và đã Lock -> giữ nguyên ('unchanged').
      - Nếu chỉ lệch Z / Hieght và đã Lock đúng U -> chỉnh Z, Hieght trực tiếp ('updated').
      - Nếu lệch U hoặc chưa Lock -> gỡ ràng buộc cũ, dịch chuyển về đúng vị trí, set Hieght và Lock lại;
        nếu gặp lỗi ràng buộc cũ thì xóa đi tạo mới sạch sẽ ('updated').
    Trả về (status_str, final_inst, is_locked).
    """
    inst = existing["inst"]
    pos_tol = mm_to_ft(POS_MATCH_TOL_MM)
    h_tol = mm_to_ft(HEIGHT_MATCH_TOL_MM)

    du = slot["u_target"] - existing["u"]
    dz = slot["z_bottom"] - existing["z"]
    cur_h = existing["height_ft"]
    need_u = abs(du) > pos_tol
    need_z = abs(dz) > pos_tol
    need_h = (cur_h is None) or (abs(slot["height_ft"] - cur_h) > h_tol)
    already_locked = is_locked_to_opening(
        doc, inst, slot["opening"], slot["host_wall"], extra_lock_keys=slot.get("lock_keys")
    )

    # Luôn đảm bảo có metadata link mới nhất
    cur_link = existing["link"]
    need_link = (
        cur_link is None
        or cur_link.get("opening_uid") != slot["opening_uid"]
        or cur_link.get("edge_side") != slot["edge_side"]
    )

    if (not need_u) and (not need_z) and (not need_h) and already_locked:
        if need_link:
            write_ronslit_link(inst, slot["opening_uid"], slot["edge_side"], slot["host_wall_uid"])
        return "unchanged", inst, True

    # Mở Pin nếu đang bị ghim
    try:
        if inst.Pinned:
            inst.Pinned = False
    except Exception:
        pass

    # Trường hợp U đã khớp và đã Lock -> chỉ cần chỉnh Z (dọc) và/hoặc Hieght (không phá Lock ngang)
    if (not need_u) and already_locked:
        moved_ok = True
        if need_z:
            delta_z_vec = XYZ(0.0, 0.0, dz)
            st = SubTransaction(doc)
            try:
                st.Start()
                ElementTransformUtils.MoveElement(doc, inst.Id, delta_z_vec)
                st.Commit()
            except Exception:
                moved_ok = False
                try:
                    if st.HasStarted() and not st.HasEnded():
                        st.RollBack()
                except Exception:
                    pass
            finally:
                try:
                    st.Dispose()
                except Exception:
                    pass
        if moved_ok:
            if need_h:
                set_instance_height_ft(inst, slot["height_ft"])
            write_ronslit_link(inst, slot["opening_uid"], slot["edge_side"], slot["host_wall_uid"])
            return "updated", inst, True

    # Trường hợp cần chỉnh U hoặc chưa Lock (hoặc move Z thất bại) -> gỡ constraint cũ, move về đúng điểm & Lock lại
    if need_u or need_z:
        clear_inst_constraints(doc, inst)
        target_pt = point_from_uz(view, slot["u_target"], slot["z_bottom"], 0.0)
        cur_pt = get_instance_location_point(inst)
        move_ok = False
        if cur_pt is not None:
            delta = target_pt - cur_pt
            st = SubTransaction(doc)
            try:
                st.Start()
                if delta.GetLength() > 1e-6:
                    ElementTransformUtils.MoveElement(doc, inst.Id, delta)
                st.Commit()
                move_ok = True
            except Exception:
                move_ok = False
                try:
                    if st.HasStarted() and not st.HasEnded():
                        st.RollBack()
                except Exception:
                    pass
            finally:
                try:
                    st.Dispose()
                except Exception:
                    pass
        if not move_ok:
            # Fallback an toàn: xóa instance cũ bị kẹt và tạo mới sạch tại đúng tọa độ
            _delete_element_safe(doc, inst)
            new_inst, locked = _create_and_lock_slot(doc, view, symbol, slot)
            return "updated", new_inst, locked

    if need_h:
        set_instance_height_ft(inst, slot["height_ft"])
    write_ronslit_link(inst, slot["opening_uid"], slot["edge_side"], slot["host_wall_uid"])

    locked = already_locked
    if not already_locked or need_u:
        locked = lock_detail_to_edge(doc, view, inst, slot["u_target"], slot["edge_refs"])

    return "updated", inst, locked


def sync_view_ronslit(doc, view, symbol, bottom_offset_mm=None):
    """
    Đồng bộ toàn bộ family スリット目地 trong 1 View (Revit 2024.3.6):
      - Đặt mới cho cửa / Curtain Wall chưa có + Lock theo viền ngoài khung cửa / Mullion
      - Điểm dưới: cách Level trong View theo bottom_offset_mm (mm), hoặc tự động theo Wall: Sweep nếu None
      - Cập nhật nếu cửa bị move / đổi khoảng cách đáy / đổi cao độ trần / mất Lock
      - Xóa các family dư, trùng, hoặc cửa đã bị xóa / đổi tường loại trừ
      - Đưa toàn bộ スリット目地 lên trên cùng (BringToFront) để tam giác đỉnh không bị Masking Region che
    """
    slots, openings_count, excluded_count, level_meta = _compute_target_slots_for_view(
        doc, view, bottom_offset_mm=bottom_offset_mm, return_meta=True
    )
    existing_items = _collect_existing_slits_in_view(doc, view)

    matched_slot_to_existing = {}  # slot_idx -> existing dict
    used_existing_ids = set()

    # Pass 1: Khớp chính xác theo ExtensibleStorage metadata (OpeningUniqueId, EdgeSide)
    key_to_existing = {}
    for ex in existing_items:
        lk = ex["link"]
        if lk is not None:
            k = (lk["opening_uid"], lk["edge_side"])
            key_to_existing.setdefault(k, []).append(ex)

    for idx, sl in enumerate(slots):
        k = (sl["opening_uid"], sl["edge_side"])
        cands = key_to_existing.get(k)
        if not cands:
            continue
        # Nếu có nhiều bản sao trùng cùng metadata -> chọn bản gần nhất, bản dư sẽ tự bị xóa ở cuối
        cands_avail = [c for c in cands if c["id_int"] not in used_existing_ids]
        if not cands_avail:
            continue
        cands_avail.sort(key=lambda c: abs(c["u"] - sl["u_target"]) + abs(c["z"] - sl["z_bottom"]))
        chosen = cands_avail[0]
        matched_slot_to_existing[idx] = chosen
        used_existing_ids.add(chosen["id_int"])

    # Pass 2: Khớp hình học cho các slot chưa khớp (nhận lại family đặt thủ công trùng/sát cạnh khung cửa)
    adopt_tol = mm_to_ft(ADOPT_U_TOL_MM)
    remaining_ex = [ex for ex in existing_items if ex["id_int"] not in used_existing_ids]

    for idx, sl in enumerate(slots):
        if idx in matched_slot_to_existing:
            continue
        best_ex = None
        best_dist = None
        for ex in remaining_ex:
            if ex["id_int"] in used_existing_ids:
                continue
            # Không nhận nhầm instance có metadata thuộc một cửa khác vẫn còn tồn tại
            du = abs(ex["u"] - sl["u_target"])
            if du <= adopt_tol:
                if best_dist is None or du < best_dist:
                    best_dist = du
                    best_ex = ex
        if best_ex is not None:
            matched_slot_to_existing[idx] = best_ex
            used_existing_ids.add(best_ex["id_int"])

    stats = {
        "view_name": to_unicode(view.Name),
        "level_name": level_meta.get("level_name", u""),
        "level_z_mm": level_meta.get("level_z_mm", 0.0),
        "openings": openings_count,
        "excluded": excluded_count,
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "deleted": 0,
        "locked": 0,
        "lock_failed": 0,
    }

    active_ids = List[ElementId]()

    # 1. Xóa các family dư / không khớp cửa / cửa đã bị xóa / bản sao trùng
    for ex in existing_items:
        if ex["id_int"] not in used_existing_ids:
            if _delete_element_safe(doc, ex["inst"]):
                stats["deleted"] += 1

    # 2. Cập nhật các family đã khớp
    for idx, sl in enumerate(slots):
        if idx in matched_slot_to_existing:
            ex = matched_slot_to_existing[idx]
            status, final_inst, locked = _update_matched_instance(doc, view, symbol, sl, ex)
            if status == "unchanged":
                stats["unchanged"] += 1
            else:
                stats["updated"] += 1
            if locked:
                stats["locked"] += 1
            else:
                stats["lock_failed"] += 1
            if final_inst is not None and final_inst.IsValidObject:
                active_ids.Add(final_inst.Id)
        else:
            # 3. Đặt mới cho slot chưa có
            new_inst, locked = _create_and_lock_slot(doc, view, symbol, sl)
            if new_inst is not None and new_inst.IsValidObject:
                stats["created"] += 1
                if locked:
                    stats["locked"] += 1
                else:
                    stats["lock_failed"] += 1
                active_ids.Add(new_inst.Id)

    # 4. Đưa toàn bộ スリット目地 lên lớp trên cùng (hiển thị rõ tam giác đỉnh trên Masking Region)
    if active_ids.Count > 0:
        try:
            DetailElementOrderUtils.BringToFront(doc, view, active_ids)
        except Exception:
            pass

    return stats
