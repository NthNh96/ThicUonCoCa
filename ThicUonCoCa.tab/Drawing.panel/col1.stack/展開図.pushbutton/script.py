# -*- coding: utf-8 -*-
__title__ = "展開図"
__doc__ = "Tự động triển khai 2D Elevation phòng (Masking Region 0-3, Core Centerline, Dim cửa & ライニング, Tag cửa & Multi-Category)"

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

LINING_KEYWORD = u"ライニング"
MULTICAT_NAME_PARAM = u"仕様 名称"

ZERO_TOL_MM = 1.0
GRID_TOL_MM = 10.0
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


def get_family_name(el):
    if el is None:
        return u""
    try:
        if hasattr(el, "Symbol") and el.Symbol:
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


def has_valid_opening_type_code(opening):
    """Chỉ nhận cửa đi / cửa sổ thực (có mã 建具 種類 như SD, AW...), bỏ qua tấm kính FIX trống."""
    sym = opening.Symbol if hasattr(opening, "Symbol") else None
    code = get_param_str(opening, u"建具 種類") or get_param_str(sym, u"建具 種類")
    if code and code not in (u"-", u"－"):
        return True
    return False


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


def get_bb_corners_uv(view, bb):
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
    uvs = [view_coords(view, p) for p in world_pts]
    u_min = min(x[0] for x in uvs)
    u_max = max(x[0] for x in uvs)
    v_min = min(x[1] for x in uvs)
    v_max = max(x[1] for x in uvs)
    w_min = min(x[2] for x in uvs)
    w_max = max(x[2] for x in uvs)
    return u_min, u_max, v_min, v_max, w_min, w_max


def get_view_level_z(view, elems):
    if view.GenLevel and eid_int(view.GenLevel.Id) > 0:
        lvl = doc.GetElement(view.GenLevel.Id)
        if isinstance(lvl, DB.Level):
            return lvl.Elevation, lvl

    levels = sorted(
        list(FilteredElementCollector(doc).OfClass(DB.Level).ToElements()),
        key=lambda l: l.Elevation
    )
    if elems:
        bbs = [w.get_BoundingBox(view) or w.get_BoundingBox(None) for w in elems]
        bbs = [b for b in bbs if b]
        if bbs:
            z_min_world = min(
                point_from_uv(view, 0.0, get_bb_corners_uv(view, b)[2], 0.0).Z
                for b in bbs
            )
            candidates = [l for l in levels if l.Elevation <= z_min_world + mm_to_ft(50)]
            if candidates:
                return candidates[-1].Elevation, candidates[-1]
    if levels:
        return levels[0].Elevation, levels[0]
    return 0.0, None


def get_level_reference(view, level_elem):
    if not level_elem:
        return None
    # Ưu tiên GetPlaneReference() (:0:SURFACE) chuẩn mặt phẳng Level cho Dimension trong Revit
    try:
        if hasattr(level_elem, "GetPlaneReference"):
            r = level_elem.GetPlaneReference()
            if is_valid_ref(r):
                return r
    except Exception:
        pass
    try:
        opt = Options()
        opt.ComputeReferences = True
        opt.View = view
        geom = level_elem.get_Geometry(opt)
        if geom:
            for obj in geom:
                if isinstance(obj, Line) and is_valid_ref(obj.Reference):
                    return obj.Reference
    except Exception:
        pass
    try:
        r = Reference(level_elem)
        if is_valid_ref(r):
            return r
    except Exception:
        pass
    return None


def adjust_level_extent_left(view, level_elem, inner_bounds, level_z):
    if not level_elem:
        return
    u_left_target = inner_bounds["u_left"] - paper_mm_to_ft(LEVEL_LINE_EXT_PAPER_MM, view)
    u_right_target = inner_bounds["u_right"] + paper_mm_to_ft(LEVEL_LINE_EXT_RIGHT_PAPER_MM, view)
    p_left = point_from_uv(view, u_left_target, 0.0, 0.0)
    p_right = point_from_uv(view, u_right_target, 0.0, 0.0)
    try:
        level_elem.SetDatumExtentType(DB.DatumEnds.End0, view, DatumExtentType.ViewSpecific)
        level_elem.SetDatumExtentType(DB.DatumEnds.End1, view, DatumExtentType.ViewSpecific)
        curves = level_elem.GetCurvesInView(DatumExtentType.ViewSpecific, view)
        if curves:
            c = curves[0]
            pa = c.GetEndPoint(0)
            pb = c.GetEndPoint(1)
            ua, _, _ = view_coords(view, pa)
            ub, _, _ = view_coords(view, pb)
            if ua < ub:
                new_l = safe_create_line(
                    XYZ(p_left.X, p_left.Y, level_z),
                    XYZ(p_right.X, p_right.Y, level_z)
                )
            else:
                new_l = safe_create_line(
                    XYZ(p_right.X, p_right.Y, level_z),
                    XYZ(p_left.X, p_left.Y, level_z)
                )
            if new_l:
                level_elem.SetCurveInView(DatumExtentType.ViewSpecific, view, new_l)
    except Exception:
        pass


def adjust_crop_box_top(view, inner_bounds, level_z, ceiling_bottom_z):
    """Chỉnh Crop View phía trên cách độ cao trần đúng 3.0mm × view.Scale (300mm ở tỉ lệ 1:100)."""
    try:
        cb = view.CropBox
        if not cb:
            return
        t_inv = cb.Transform.Inverse
        v_bot_target = (level_z - mm_to_ft(CROP_BOTTOM_OFFSET_MM)) - view.Origin.Z
        v_top_target = (ceiling_bottom_z + paper_mm_to_ft(CROP_TOP_PAPER_MM, view)) - view.Origin.Z

        p_min_w = point_from_uv(view, inner_bounds["u_left"], v_bot_target, 0.0)
        p_max_w = point_from_uv(view, inner_bounds["u_right"], v_top_target, 0.0)
        p_min_l = t_inv.OfPoint(p_min_w)
        p_max_l = t_inv.OfPoint(p_max_w)

        new_crop = BoundingBoxXYZ()
        new_crop.Transform = cb.Transform
        new_crop.Min = XYZ(min(p_min_l.X, p_max_l.X), min(p_min_l.Y, p_max_l.Y), cb.Min.Z)
        new_crop.Max = XYZ(max(p_min_l.X, p_max_l.X), max(p_min_l.Y, p_max_l.Y), cb.Max.Z)

        view.CropBoxActive = True
        view.CropBoxVisible = False
        view.CropBox = new_crop
    except Exception:
        pass


# ==============================================================================
# XÁC ĐỊNH ĐÚNG MẶT ĐÁY TRẦN BỊ ELEVATION CẮT QUA
# ==============================================================================
def extract_bottom_face_info_from_element(view, el, u_target, w_target=0.0):
    if not el:
        return None

    opt = Options()
    opt.ComputeReferences = True
    opt.View = view

    state = {"best_info": None, "best_score": None}

    def _scan_geom(geom):
        if not geom:
            return
        for obj in geom:
            if isinstance(obj, DB.Solid) and obj.Volume > 1e-8:
                for face in obj.Faces:
                    if not isinstance(face, DB.PlanarFace):
                        continue
                    n = face.FaceNormal
                    if n.Z >= -0.90:
                        continue
                    if not is_valid_ref(face.Reference):
                        continue

                    pt_ref = point_from_uv(view, u_target, 0.0, w_target)
                    denom = n.Z
                    if abs(denom) > 1e-6:
                        z_at_pt = face.Origin.Z - (
                            n.X * (pt_ref.X - face.Origin.X) + n.Y * (pt_ref.Y - face.Origin.Y)
                        ) / denom
                    else:
                        z_at_pt = face.Origin.Z

                    pt_test_3d = XYZ(pt_ref.X, pt_ref.Y, z_at_pt)
                    proj_res = face.Project(pt_test_3d)
                    dist_to_face_uv = proj_res.Distance if proj_res else mm_to_ft(200.0)

                    _, _, fw = view_coords(view, face.Origin)
                    score = abs(fw - w_target) + dist_to_face_uv
                    if state["best_score"] is None or score < state["best_score"]:
                        state["best_score"] = score
                        state["best_info"] = (z_at_pt, face.Reference, el)

            elif isinstance(obj, DB.GeometryInstance):
                _scan_geom(obj.GetInstanceGeometry())

    try:
        _scan_geom(el.get_Geometry(opt))
    except Exception:
        pass

    return state["best_info"]


def get_ceiling_at_elevation_location(view, level_z, left_b, right_b, elems):
    u_left = left_b[0]
    u_right = right_b[1]
    u_mid = 0.5 * (u_left + u_right)

    ceilings = list(
        FilteredElementCollector(doc, view.Id)
        .OfCategory(BuiltInCategory.OST_Ceilings)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    if not ceilings:
        ceilings = [
            c for c in FilteredElementCollector(doc).OfClass(DB.Ceiling).ToElements()
            if not c.IsHidden(view)
        ]

    cut_ceilings = []
    near_cut_ceilings = []

    for c in ceilings:
        if c.IsHidden(view):
            continue
        bb = c.get_BoundingBox(None) or c.get_BoundingBox(view)
        if not bb:
            continue
        cu_min, cu_max, cv_min, cv_max, cw_min, cw_max = get_bb_corners_uv(view, bb)

        if cu_max < u_left - mm_to_ft(50.0) or cu_min > u_right + mm_to_ft(50.0):
            continue
        z_bot_bb = point_from_uv(view, 0.0, cv_min, 0.0).Z
        if z_bot_bb <= level_z + mm_to_ft(500.0):
            continue

        u_overlap = min(cu_max, u_right) - max(cu_min, u_left)
        if u_overlap <= mm_to_ft(20.0):
            continue

        if cw_min <= mm_to_ft(20.0) and cw_max >= -mm_to_ft(20.0):
            cut_ceilings.append((abs(0.5 * (cw_min + cw_max)), -u_overlap, c))
        else:
            w_dist = min(abs(cw_min), abs(cw_max))
            near_cut_ceilings.append((w_dist, -u_overlap, c))

    chosen_ceiling = None
    if cut_ceilings:
        cut_ceilings.sort(key=lambda x: (x[0], x[1]))
        chosen_ceiling = cut_ceilings[0][2]
    elif near_cut_ceilings:
        near_cut_ceilings.sort(key=lambda x: (x[0], x[1]))
        chosen_ceiling = near_cut_ceilings[0][2]

    if chosen_ceiling:
        bb = chosen_ceiling.get_BoundingBox(None) or chosen_ceiling.get_BoundingBox(view)
        cu_min, cu_max, cv_min, _, _, _ = get_bb_corners_uv(view, bb)
        u_sample = min(max(u_mid, cu_min + mm_to_ft(10.0)), cu_max - mm_to_ft(10.0))
        face_info = extract_bottom_face_info_from_element(view, chosen_ceiling, u_sample, w_target=0.0)
        if face_info:
            z_bot, f_ref, c_el = face_info
            return z_bot, c_el, f_ref

        z_bot_fallback = point_from_uv(view, 0.0, cv_min, 0.0).Z
        return z_bot_fallback, chosen_ceiling, None

    if elems:
        bbs = [w.get_BoundingBox(view) or w.get_BoundingBox(None) for w in elems]
        bbs = [b for b in bbs if b]
        if bbs:
            wall_max_z = max(
                point_from_uv(view, 0.0, get_bb_corners_uv(view, b)[3], 0.0).Z
                for b in bbs
            )
            if wall_max_z > level_z + mm_to_ft(200):
                return wall_max_z, None, None

    return level_z + mm_to_ft(2400), None, None


# ==============================================================================
# XÁC ĐỊNH TƯỜNG / PART BỊ VIEW CẮT NGANG QUA VÀ GẦN BIÊN CROP VIEW NHẤT
# ==============================================================================
def get_element_orientation_and_bounds(view, el):
    bb_model = el.get_BoundingBox(None)
    bb_view = el.get_BoundingBox(view)
    if not bb_model or not bb_view:
        return None, False

    u_min, u_max, v_min, v_max, w_min, w_max = get_bb_corners_uv(view, bb_model)
    vu_min, vu_max, vv_min, vv_max, _, _ = get_bb_corners_uv(view, bb_view)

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
            dir_vec = c.Direction.Normalize()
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


def step1_find_cut_walls_and_parts(view):
    walls_in_view = [
        e for e in FilteredElementCollector(doc, view.Id)
        .OfCategory(BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
        .ToElements()
        if isinstance(e, DB.Wall) and not e.IsHidden(view)
    ]
    parts_in_view = [
        e for e in FilteredElementCollector(doc, view.Id)
        .OfCategory(BuiltInCategory.OST_Parts)
        .WhereElementIsNotElementType()
        .ToElements()
        if isinstance(e, DB.Part) and not e.IsHidden(view)
    ]

    all_elems = walls_in_view + parts_in_view
    cut_basic_tall = []
    cut_items = []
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
            cut_items.append((el, uvw))
            if (uvw[3] - uvw[2]) >= mm_to_ft(1000.0):
                cut_basic_tall.append((el, uvw))

    if len(cut_basic_tall) >= 2:
        cut_items = cut_basic_tall
    elif len(cut_items) < 2 and len(perp_items) >= 2:
        cut_items = perp_items

    return cut_items, len(walls_in_view), len(parts_in_view)


def step2_find_two_outer_cut_walls_near_crop(view, cut_items):
    crop = view.CropBox if view.CropBoxActive else None
    if crop:
        c_u_min, c_u_max, _, _, _, _ = get_bb_corners_uv(view, crop)
        left_el, left_uvw = min(cut_items, key=lambda x: abs(x[1][0] - c_u_min))
        right_el, right_uvw = min(cut_items, key=lambda x: abs(x[1][1] - c_u_max))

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


def step3_4_5_build_inner_and_outer_loops(view, left_b, right_b, level_z, ceiling_bottom_z):
    u1 = left_b[0]
    u2 = right_b[1]
    _, v4, _ = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, level_z))
    _, v3, _ = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, ceiling_bottom_z))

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
    }
    outer_bounds = {
        "u_left": u_out_min,
        "u_right": u_out_max,
        "v_bottom": v_out_min,
        "v_top": v_out_max,
    }
    return inner_loop, outer_loop, inner_bounds, outer_bounds


# ==============================================================================
# TẠO MASKING REGION 2 BIÊN DẠNG, LINE STYLE MẶC ĐỊNH 0-3
# ==============================================================================
def create_masking_region_with_two_loops(view, inner_loop, outer_loop, mask_line_style):
    if not inner_loop or not outer_loop:
        return None

    loops = List[CurveLoop]()
    loops.Add(outer_loop)
    loops.Add(inner_loop)

    region = None
    if hasattr(FilledRegion, "CreateMaskingRegion"):
        region = FilledRegion.CreateMaskingRegion(doc, view.Id, loops)
    else:
        fr_type = get_filled_region_type(FILLED_REGION_FALLBACK_TYPE)
        if fr_type:
            region = FilledRegion.Create(doc, fr_type.Id, view.Id, loops)

    if region is not None and mask_line_style is not None:
        try:
            region.SetLineStyleId(mask_line_style.Id)
        except Exception:
            pass
    return region


# ==============================================================================
# TÍNH ĐÚNG LOCATION LINE CORE CENTERLINE CỦA TƯỜNG
# ==============================================================================
def get_exterior_to_interior_vector(wall):
    ext_normal = None
    try:
        ext_refs = HostObjectUtils.GetSideFaces(wall, ShellLayerType.Exterior)
        if ext_refs and len(ext_refs) > 0:
            geom_obj = wall.GetGeometryObjectFromReference(ext_refs[0])
            if isinstance(geom_obj, DB.PlanarFace):
                n = geom_obj.FaceNormal
                ext_normal = XYZ(n.X, n.Y, 0.0)
                if ext_normal.GetLength() > 1e-9:
                    ext_normal = ext_normal.Normalize()
    except Exception:
        ext_normal = None

    if not ext_normal or ext_normal.GetLength() <= 1e-9:
        ori = wall.Orientation
        ext_normal = XYZ(ori.X, ori.Y, 0.0)
        if wall.Flipped:
            ext_normal = -ext_normal
        if ext_normal.GetLength() > 1e-9:
            ext_normal = ext_normal.Normalize()
        elif isinstance(wall.Location, DB.LocationCurve) and isinstance(wall.Location.Curve, DB.Line):
            d = wall.Location.Curve.Direction
            ext_normal = XYZ(-d.Y, d.X, 0.0).Normalize()
            if wall.Flipped:
                ext_normal = -ext_normal
        else:
            return XYZ(1.0, 0.0, 0.0)

    ext_to_int = -ext_normal
    return XYZ(ext_to_int.X, ext_to_int.Y, 0.0).Normalize()


def get_core_centerline_u(view, elem, fallback_u):
    """Tính tọa độ U trùng chính xác với Location Line: Core Centerline của tường."""
    if not isinstance(elem, DB.Wall) or not isinstance(elem.Location, DB.LocationCurve):
        return fallback_u

    curve = elem.Location.Curve
    if not isinstance(curve, DB.Line):
        return fallback_u

    # Vị trí trung tâm hình học tổng của tường lấy từ Location.Curve (Wall Centerline)
    u_wall_mid, _, _ = view_coords(view, curve.Evaluate(0.5, True))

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
    for g in grids:
        curve = g.Curve
        if not curve:
            continue
        ref = Reference(g)
        if not is_valid_ref(ref):
            continue
        mid = curve.Evaluate(0.5, True)
        u_g, _, _ = view_coords(view, mid)
        grid_infos.append({
            "grid": g,
            "u": u_g,
            "ref": ref,
            "name": g.Name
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
    for gi in grid_infos:
        if abs(gi["u"] - u_target) <= tol_ft:
            return gi
    return None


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
    Thu thập danh sách (wall_id, solids, bb_uvw, is_curtain) của các tường trong view để kiểm tra che khuất:
      - Tường đặc: kiểm tra giao cắt chính xác bằng Solid.IntersectWithCurve (xuyên qua được ô cửa mở).
      - Curtain Wall: dùng làm mặt chắn phòng (ngăn không tag/dim cửa ở phòng kế bên phía sau vách kính).
    """
    opt = Options()
    opt.ComputeReferences = False
    opt.View = view
    opt.IncludeNonVisibleObjects = False

    occluders = []
    walls = FilteredElementCollector(doc, view.Id).OfCategory(BuiltInCategory.OST_Walls).WhereElementIsNotElementType().ToElements()
    for w in walls:
        if not isinstance(w, DB.Wall) or w.IsHidden(view):
            continue
        bb = w.get_BoundingBox(None)
        if not bb:
            continue
        uvw = get_bb_corners_uv(view, bb)
        if uvw[4] > mm_to_ft(20.0):
            continue

        is_cw = False
        try:
            if w.CurtainGrid is not None or (w.WallType and w.WallType.Kind == WallKind.Curtain):
                is_cw = True
        except Exception:
            pass

        if is_cw:
            # Chỉ coi Curtain Wall là vách chắn nếu nó song song với mặt cắt view (vách chắn phía sau)
            if isinstance(w.Location, DB.LocationCurve) and isinstance(w.Location.Curve, DB.Line):
                d = w.Location.Curve.Direction.Normalize()
                if abs(d.DotProduct(view.RightDirection.Normalize())) > 0.7:
                    occluders.append((eid_int(w.Id), [], uvw, True))
            continue

        solids = []
        try:
            geom = w.get_Geometry(opt)
            if geom:
                for obj in geom:
                    if isinstance(obj, DB.Solid) and obj.Volume > 1e-6:
                        solids.append(obj)
                    elif isinstance(obj, DB.GeometryInstance):
                        for sub in obj.GetInstanceGeometry():
                            if isinstance(sub, DB.Solid) and sub.Volume > 1e-6:
                                solids.append(sub)
        except Exception:
            pass

        if solids:
            occluders.append((eid_int(w.Id), solids, uvw, False))
    return occluders


def get_element_visible_solid_box(view, el):
    """Lấy bounding box 3D thực (u_min, u_max, z_min, z_max, w_min, w_max) từ các Solid hiển thị của đối tượng."""
    opt = Options()
    opt.ComputeReferences = False
    opt.View = view
    opt.IncludeNonVisibleObjects = False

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
        walk(el.get_Geometry(opt), DB.Transform.Identity)
    except Exception:
        pass

    if us and zs and ws:
        return min(us), max(us), min(zs), max(zs), min(ws), max(ws)

    bb = el.get_BoundingBox(view) or el.get_BoundingBox(None)
    if not bb:
        return None
    u0, u1, v0, v1, w0, w1 = get_bb_corners_uv(view, bb)
    z0 = point_from_uv(view, 0.0, v0, 0.0).Z
    z1 = point_from_uv(view, 0.0, v1, 0.0).Z
    return u0, u1, z0, z1, w0, w1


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
            # Nếu vách Curtain Wall nằm giữa camera (w_s) và mục tiêu (w_e) thì chặn các đối tượng phía sau vách
            cw_w = 0.5 * (uvw[4] + uvw[5])
            if w_lo < cw_w - mm_to_ft(30.0) and w_hi > cw_w + mm_to_ft(10.0):
                return True
            continue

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


def is_element_clearly_visible(
    view, el, inner_bounds, level_z, ceiling_z, occluders, left_el, right_el, allow_side_cut=True
):
    """
    Kiểm tra đối tượng có hiển thị rõ ràng bằng mắt thường trong phạm vi phòng hay bị tường che khuất.
    Trả về (True, box_tuple, side_flag) hoặc (False, None, None).
    side_flag: 'left', 'right', hoặc 'front'.
    allow_side_cut: True cho Cửa đi/Cửa sổ (kiểm tra cắt ngang tường biên w=0); False cho vật dụng nội thất.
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
    host_id = -1
    try:
        if hasattr(el, "Host") and el.Host:
            host_id = eid_int(el.Host.Id)
    except Exception:
        pass

    left_id = eid_int(left_el.Id) if left_el else -2
    right_id = eid_int(right_el.Id) if right_el else -3
    is_left_hosted = (host_id == left_id)
    is_right_hosted = (host_id == right_id)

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
    else:
        if (cz1 - cz0) < mm_to_ft(200.0):
            return False, None, None

    ignore_ids = set()
    if host_id > 0:
        ignore_ids.add(host_id)
    if side_flag == "left" and left_id > 0:
        ignore_ids.add(left_id)
    elif side_flag == "right" and right_id > 0:
        ignore_ids.add(right_id)

    # Bắn tia kiểm tra từ mặt cắt camera (w = -5mm) đến mặt trước của đối tượng
    if side_flag in ("left", "right"):
        # Quy tắc Ảnh 4: Cửa trên tường cắt bên PHẢI thực sự bị mặt cắt Elevation (w = 0) cắt ngang qua!
        # Dùng BoundingBox tổng của đối tượng (vì mặt cắt w=0 có thể đi xuyên qua khoảng trống kính/cánh mở)
        bb_full = el.get_BoundingBox(None) or el.get_BoundingBox(view)
        if bb_full:
            _, _, _, _, fw0, fw1 = get_bb_corners_uv(view, bb_full)
        else:
            fw0, fw1 = w0, w1
        if not (fw0 <= mm_to_ft(20.0) and fw1 >= -mm_to_ft(20.0)):
            return False, None, None
        return True, box, side_flag

    # Đối tượng mặt chính (cửa trên tường đối diện hoặc vật dụng trong phòng)
    w_front = min(w1, -mm_to_ft(15.0))
    if w_front >= -mm_to_ft(10.0):
        # Đối tượng cắt ngang mặt phẳng view (như bồn cầu / ライニング nằm sát camera) -> luôn thấy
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
            p_cam = point_from_uz(view, us, zs, -mm_to_ft(5.0))
            p_tgt = point_from_uz(view, us, zs, w_front + mm_to_ft(15.0))
            if not is_ray_blocked_by_walls(view, p_cam, p_tgt, occluders, ignore_ids):
                clear_hits += 1

    min_needed = 2 if total_rays >= 6 else 1
    return (clear_hits >= min_needed), box, side_flag


# ==============================================================================
# DIMENSION: PHÒNG (CH & NGANG), CỬA ĐI/CỬA SỔ & VẬT DỤNG ライニング
# ==============================================================================
def collect_horizontal_face_refs(view, elems):
    opt = Options()
    opt.ComputeReferences = True
    opt.View = view
    refs_by_z = []

    def _scan_geom(geom):
        if not geom:
            return
        for obj in geom:
            if isinstance(obj, DB.Solid) and obj.Volume > 1e-8:
                for face in obj.Faces:
                    if isinstance(face, DB.PlanarFace) and is_valid_ref(face.Reference):
                        n = face.FaceNormal
                        if abs(n.Z) > 0.90:
                            refs_by_z.append((face.Origin.Z, face.Reference, n.Z))
            elif isinstance(obj, DB.GeometryInstance):
                _scan_geom(obj.GetInstanceGeometry())

    for el in elems:
        if not el:
            continue
        try:
            _scan_geom(el.get_Geometry(opt))
        except Exception:
            pass

    return refs_by_z


def collect_element_face_refs_uv(view, el, use_fine_model=False):
    """Thu thập mặt đứng (U) và mặt ngang (Z) kèm diện tích (area) có :0:INSTANCE: Reference hợp lệ."""
    opt = Options()
    opt.ComputeReferences = True
    if use_fine_model:
        opt.DetailLevel = DB.ViewDetailLevel.Fine
    else:
        opt.View = view
    opt.IncludeNonVisibleObjects = False

    r_dir = view.RightDirection.Normalize()
    v_faces = []  # (u_val, ref, area)
    h_faces = []  # (z_val, ref, area)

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
                        fref = face.Reference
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
                            h_faces.append((wp.Z, fref, area))
                    except Exception:
                        continue

    try:
        walk(el.get_Geometry(opt), DB.Transform.Identity)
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

    horiz_raw = []
    for mid in cgrid.GetMullionIds():
        m = doc.GetElement(mid)
        if not m or m.IsHidden(view):
            continue
        bb_view = m.get_BoundingBox(view)
        bb_mod = m.get_BoundingBox(None) or bb_view
        if not bb_view or not bb_mod:
            continue
        vu0, vu1, vv0, vv1, _, _ = get_bb_corners_uv(view, bb_view)
        _, _, _, _, mw0, mw1 = get_bb_corners_uv(view, bb_mod)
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
    pairs = [(level_z, ref_lvl_el)]
    for row in rows:
        if row["min"] <= level_z + mm_to_ft(15.0):
            continue
        elif row["max"] >= ceiling_bottom_z - mm_to_ft(15.0):
            if row["min"] < ceiling_bottom_z - mm_to_ft(5.0):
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


def get_opening_height_refs(view, opening, level_z):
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
        if b_refs and b_refs.Count > 0 and is_valid_ref(b_refs[0]):
            ref_bot = b_refs[0]
    except Exception:
        pass
    try:
        t_refs = opening.GetReferences(DB.FamilyInstanceReferenceType.Top)
        if t_refs and t_refs.Count > 0 and is_valid_ref(t_refs[0]):
            ref_top = t_refs[0]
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
            top_candidates = [x[1] for x in t_cands]
            face_top_alt = t_cands[0][1]
            if ref_top is None:
                ref_top = t_cands[0][1]

    # Kiểm tra hộp khung trên (như cửa tự động có エンジンボックスH = 175mm -> tạo đủ 2,000 | 175 | 325)
    header_pair = None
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
            header_pair = (hdr_cands[0][0], hdr_cands[0][1])

    return (z_bot, ref_bot), (z_top, ref_top), face_top_alt, header_pair, sill_ft, top_candidates


def dim_and_tag_visible_elements(
    view, inner_bounds, left_b, right_b, level_z, ceiling_bottom_z, level_elem, ceiling_face_ref,
    occluders, left_el, right_el, dim_type, door_tag_sym, window_tag_sym, multicat_tag_sym,
    resolved_lvl_ref=None
):
    """
    Chỉ Dim & Tag các cửa đi, cửa sổ, và vật dụng (gồm ライニング) THẤY RÕ RÀNG BẰNG MẮT THƯỜNG (không bị tường che).
    Trả về danh sách các multi-segment Dimension vừa tạo để đẩy số dim nhỏ ra ngoài.
    """
    u_left = inner_bounds["u_left"]
    u_right = inner_bounds["u_right"]
    u_left_inner = left_b[1]
    u_right_inner = right_b[0]
    u_mid_room = 0.5 * (u_left + u_right)

    ref_lvl_el = resolved_lvl_ref if is_valid_ref(resolved_lvl_ref) else get_level_reference(view, level_elem)
    created_dims = []

    left_dim_used = False
    right_dim_used = False
    step_ft = paper_mm_to_ft(DIM_LAYER_STEP_PAPER_MM, view)

    # 1. THU THẬP TRƯỚC VẬT DỤNG THẤY RÕ TRONG PHÒNG (dùng allow_side_cut=False để luôn ray-cast 3D)
    fixture_cats = [
        BuiltInCategory.OST_PlumbingFixtures,
        BuiltInCategory.OST_Furniture,
        BuiltInCategory.OST_Casework,
        BuiltInCategory.OST_SpecialityEquipment,
        BuiltInCategory.OST_GenericModel,
    ]
    visible_fixtures = []
    seen_fids = set()

    for bic in fixture_cats:
        els = FilteredElementCollector(doc, view.Id).OfCategory(bic).WhereElementIsNotElementType().ToElements()
        for el in els:
            fid = eid_int(el.Id)
            if fid in seen_fids or el.IsHidden(view):
                continue
            ok, box, _ = is_element_clearly_visible(
                view, el, inner_bounds, level_z, ceiling_bottom_z, occluders, left_el, right_el,
                allow_side_cut=False
            )
            if ok:
                seen_fids.add(fid)
                visible_fixtures.append((el, box))

    # Kiểm tra trước xem tường phải có ライニング cắt bên không (VD: 0 - b, 1 - c) để ưu tiên giữ slot phải cho dim 900
    has_right_side_lining = False
    for el, box in visible_fixtures:
        if LINING_KEYWORD in get_family_name(el):
            cu0 = max(box[0], u_left_inner)
            cu1 = min(box[1], u_right_inner)
            if (cu1 - cu0) <= mm_to_ft(420.0) and (0.5 * (cu0 + cu1) > u_mid_room):
                has_right_side_lining = True
                break

    # 2. THU THẬP CỬA ĐI & CỬA SỔ THỰC THẤY RÕ TRONG PHÒNG (BỎ QUA PANEL KÍNH FIX TRỐNG)
    visible_openings = []
    for bic, is_door in ((BuiltInCategory.OST_Doors, True), (BuiltInCategory.OST_Windows, False)):
        els = FilteredElementCollector(doc, view.Id).OfCategory(bic).WhereElementIsNotElementType().ToElements()
        for el in els:
            if el.IsHidden(view):
                continue
            if not has_valid_opening_type_code(el):
                continue
            ok, box, side_flag = is_element_clearly_visible(
                view, el, inner_bounds, level_z, ceiling_bottom_z, occluders, left_el, right_el,
                allow_side_cut=True
            )
            if ok:
                visible_openings.append((el, is_door, box, side_flag))

    order_map = {"left": 0, "right": 1, "front": 2}
    visible_openings.sort(key=lambda item: (order_map.get(item[3], 2), item[2][0]))

    dimmed_cw_ids = set()

    for op, is_door, box, side_flag in visible_openings:
        u0, u1, z0, z1, _, _ = box
        # 2a. Đặt Tag cửa (STD, không leader)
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
                    tu = 0.5 * (max(u0, u_left) + min(u1, u_right))
                    top_off = TOP_TAG_OFFSET_PAPER_MM if is_door else TOP_WIN_TAG_OFFSET_PAPER_MM
                    tz = ceiling_bottom_z + paper_mm_to_ft(top_off, view)

                IndependentTag.Create(
                    doc,
                    tag_sym.Id,
                    view.Id,
                    Reference(op),
                    False,
                    TagOrientation.Horizontal,
                    point_from_uz(view, tu, tz, 0.0)
                )
            except Exception:
                pass

        # 2b. Dim chiều cao cửa (Curtain Wall -> 1,975|50|450|25; Cửa tự động -> 2,000|175|325; Cửa thường -> 2,100|300; Cửa sổ -> 800|1,200|500)
        if is_valid_ref(ref_lvl_el) and is_valid_ref(ceiling_face_ref):
            cw_host = get_curtain_wall_host(op)
            pairs = None
            face_top_alt = None
            zt = 0.0
            r_top = None

            if cw_host is not None:
                cwid = eid_int(cw_host.Id)
                if cwid in dimmed_cw_ids:
                    continue
                dimmed_cw_ids.add(cwid)
                pairs = get_curtain_wall_height_pairs(
                    view, cw_host, level_z, ceiling_bottom_z, ref_lvl_el, ceiling_face_ref,
                    side_flag=side_flag, inner_bounds=inner_bounds
                )

            if pairs is None:
                (zb, r_bot), (zt, r_top), face_top_alt, header_pair, sill_ft, top_cands = get_opening_height_refs(view, op, level_z)
                pairs = [(level_z, ref_lvl_el)]
                if (not is_door) and abs(ft_to_mm(sill_ft)) > 5.0 and is_valid_ref(r_bot):
                    pairs.append((zb, r_bot))
                if is_valid_ref(r_top) and zt < ceiling_bottom_z - mm_to_ft(10.0):
                    pairs.append((zt, r_top))
                if is_door and header_pair and header_pair[0] < ceiling_bottom_z - mm_to_ft(15.0):
                    pairs.append(header_pair)
                pairs.append((ceiling_bottom_z, ceiling_face_ref))
            else:
                top_cands = []

            if len(pairs) >= 3:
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
                        # Curtain Wall mặt chính (VD: 0 - b, 0 - d): luôn đặt 1 dim gọn BÊN TRONG vách (trên ô kính FIX cạnh cửa)
                        cw_bb = cw_host.get_BoundingBox(view) or cw_host.get_BoundingBox(None)
                        if cw_bb:
                            cw_u0, cw_u1, _, _, _, _ = get_bb_corners_uv(view, cw_bb)
                            cw_u0 = max(cw_u0, u_left_inner)
                            cw_u1 = min(cw_u1, u_right_inner)
                        else:
                            cw_u0, cw_u1 = u_left_inner, u_right_inner
                        door_mid = 0.5 * (u0 + u1)
                        cw_mid = 0.5 * (cw_u0 + cw_u1)
                        if door_mid <= cw_mid:
                            u_dim = min(u1 + paper_mm_to_ft(4.5, view), cw_u1 - paper_mm_to_ft(4.0, view))
                        else:
                            u_dim = max(u0 - paper_mm_to_ft(4.5, view), cw_u0 + paper_mm_to_ft(4.0, view))
                    elif is_door and (not right_dim_used) and (not has_right_side_lining):
                        # Cửa đi thường mặt chính khi bên phải trống (VD: 1 - a) -> đặt ngoài tường phải
                        u_dim = u_right + paper_mm_to_ft(RIGHT_DIM_OFFSET_PAPER_MM, view)
                        right_dim_used = True
                    elif is_door:
                        # Cửa đi mặt chính khi 2 bên đã có dim (VD: cửa tự động 0 - a) -> đặt gọn trong lòng cửa phía trái
                        cu0_op = max(u0, u_left_inner)
                        cu1_op = min(u1, u_right_inner)
                        u_dim = cu0_op + min(paper_mm_to_ft(5.0, view), 0.25 * (cu1_op - cu0_op))
                    else:
                        # Cửa sổ mặt chính (VD: 0 - c): đặt sát mép phải cửa sổ nếu đủ khoảng trống, ngược lại bên trong cửa
                        if (u_right_inner - u1) >= paper_mm_to_ft(4.5, view):
                            u_dim = u1 + paper_mm_to_ft(2.5, view)
                        else:
                            u_dim = min(u1, u_right_inner) - paper_mm_to_ft(2.0, view)

                d_op = create_vertical_dim_from_refs(view, u_dim, pairs, dim_type=dim_type)
                # Kiểm tra nếu Revit bỏ sót đoạn (VD: cắt bên cửa tự động bỏ 2,000|175 thành 2,175) -> thử các face ứng viên khác tại zt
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
                    # ライニング cắt bên ở tường PHẢI (VD: 1 - c, 0 - b)
                    if not right_dim_used:
                        u_dim_l = u_right + paper_mm_to_ft(SIDE_LINING_DIM_PAPER_MM, view)
                        right_dim_used = True
                    else:
                        u_dim_l = u_right + paper_mm_to_ft(RIGHT_DIM_OFFSET_PAPER_MM, view) + step_ft
                elif not left_dim_used:
                    # Slot trái (u_left - 800) còn trống -> đặt gọn giữa CH và tường trái (VD: 1 - a, 1 - d)
                    u_dim_l = u_left - paper_mm_to_ft(SIDE_LINING_DIM_PAPER_MM, view)
                    left_dim_used = True
                else:
                    # Slot trái đã bị cửa chiếm (VD: 0 - c) -> đặt trong phòng ngay sát cạnh ライニング (tránh đè 1FL)
                    if (u_right_inner - cu1) >= mm_to_ft(500.0):
                        u_dim_l = cu1 + paper_mm_to_ft(5.5, view)
                    else:
                        u_dim_l = cu0 - paper_mm_to_ft(5.5, view)

                create_vertical_dim_from_refs(
                    view, u_dim_l, [(level_z, ref_lvl_el), (top_z_f, top_ref_f)], dim_type=dim_type
                )

        # Nếu nhìn mặt bên của ライニング (bề dày mặt cắt ngang <= 420mm, VD: 110mm): dim thêm chiều dày ngang 110
        # Lọc các mặt nằm trong lòng tường hoàn thiện VÀ có diện tích lớn (>= 30% mặt lớn nhất) để bỏ qua mép nắp nhô 10mm (120 -> 110)
        if v_faces and is_side_profile:
            inner_v = [
                f for f in v_faces
                if (u_left_inner - mm_to_ft(2.0)) <= f[0] <= (u_right_inner + mm_to_ft(2.0))
            ]
            use_v = inner_v if len(inner_v) >= 2 else v_faces
            max_area = max(f[2] for f in use_v) if use_v else 0.0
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
                # Đẩy số dim ngang (110) ra phía trong phòng (xa tường) để không bị đụng vào tường hay tick dim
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

    # 3b. Đặt Multi-Category Tag (dタグ_マルチカテゴリ :: 名称 1.3) cho vật dụng thấy rõ có tham số 仕様 名称
    if multicat_tag_sym:
        taggable = []
        for el, box in visible_fixtures:
            sym = el.Symbol if hasattr(el, "Symbol") else None
            name_val = get_param_str(el, MULTICAT_NAME_PARAM) or get_param_str(sym, MULTICAT_NAME_PARAM)
            if name_val:
                taggable.append((el, box, name_val))

        # Sắp xếp từ dưới lên trên (ライニング trước, thiết bị treo tường trên sau) để xếp tầng leader gọn gàng
        taggable.sort(key=lambda item: (0 if (LINING_KEYWORD in get_family_name(item[0])) else 1, item[1][2], item[1][0]))

        high_right_idx = 0
        high_inside_idx = 0
        low_idx = 0
        for el, box, _ in taggable:
            u0, u1, z0, z1, _, _ = box
            cu0 = max(u0, u_left_inner)
            cu1 = min(u1, u_right_inner)
            u_el = 0.5 * (cu0 + cu1)

            is_lining = (LINING_KEYWORD in get_family_name(el))
            # Chỉ coi là vật dụng thấp đặt sàn (như TOLET) nếu đáy chạm sàn (z0 <= level_z + 150mm), KHÔNG áp dụng cho thiết bị treo tường (紙巻器)
            is_low_floor = (z0 <= level_z + mm_to_ft(150.0)) and (z1 <= level_z + mm_to_ft(720.0)) and (not is_lining)

            if is_low_floor:
                # Bồn cầu / thiết bị thấp đặt sàn (TOLET): kéo leader xuống sát dưới 1FL (130mm) để không đụng đường gióng dim ngang
                z_end = z0 + 0.35 * (z1 - z0)
                z_head = level_z - paper_mm_to_ft(1.3 + 1.5 * low_idx, view)
                low_idx += 1
                if u_el > u_mid_room:
                    # Gần tường phải (0 - b, 1 - c): rẽ trái dưới sàn
                    u_elbow = u_el - paper_mm_to_ft(3.0, view)
                    u_head = u_elbow - paper_mm_to_ft(5.5, view)
                else:
                    # Gần tường trái hoặc giữa (0 - c, 1 - a, 1 - d): rẽ phải dưới sàn
                    u_elbow = u_el + paper_mm_to_ft(2.5, view)
                    u_head = u_elbow + paper_mm_to_ft(4.5, view)
            elif is_lining and lining_side == "left":
                # ライニング sát tường trái (1 - a): phía trên có dim 110 -> kéo xuống-trái sát dưới 1FL (150mm) tránh đụng dim ngang
                z_end = z0 + 0.35 * (z1 - z0)
                z_head = level_z - paper_mm_to_ft(1.5, view)
                u_elbow = u_left - paper_mm_to_ft(2.3, view)
                u_head = u_elbow - paper_mm_to_ft(5.0, view)
            elif (lining_side == "right") or (u_el > u_right_inner - mm_to_ft(500.0)):
                # Cụm vật dụng sát tường phải (0 - b, 1 - c): kéo lên trên-phải ra ngoài tường phải, xếp tầng cách 500mm
                z_end = (z0 + 0.65 * (z1 - z0)) if is_lining else (0.5 * (z0 + z1))
                z_head = min(
                    level_z + paper_mm_to_ft(12.2 + 5.0 * high_right_idx, view),
                    ceiling_bottom_z - paper_mm_to_ft(2.5, view)
                )
                high_right_idx += 1
                u_elbow = u_right + paper_mm_to_ft(2.4, view)
                u_head = u_elbow + paper_mm_to_ft(5.5, view)
            else:
                # Vật dụng ở giữa / trái trong phòng (0 - c, 1 - a GIAY DI E, 1 - d): xếp tầng gọn trong phòng hoặc ra phải
                z_end = (z1 - mm_to_ft(20.0)) if is_lining else (0.5 * (z0 + z1))
                z_head = min(
                    max(z1 + paper_mm_to_ft(3.5, view), level_z + paper_mm_to_ft(13.0, view))
                    + paper_mm_to_ft(5.0 * high_inside_idx, view),
                    ceiling_bottom_z - paper_mm_to_ft(2.5, view)
                )
                high_inside_idx += 1
                u_elbow = u_el + paper_mm_to_ft(3.0, view)
                u_head = u_elbow + paper_mm_to_ft(5.5, view)

            pt_head = point_from_uz(view, u_head, z_head, 0.0)
            tg = None
            try:
                tg = IndependentTag.Create(
                    doc,
                    multicat_tag_sym.Id,
                    view.Id,
                    Reference(el),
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
                        Reference(el),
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
                    # Đặt TagHeadPosition trước và sau khi chỉnh Leader để Revit không kéo lệch chữ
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
    level_z, ceiling_bottom_z, target_ceiling, ceiling_face_ref, level_elem, dim_type
):
    u_left = inner_bounds["u_left"]
    created_dims = []

    ceil_refs = collect_horizontal_face_refs(view, [target_ceiling]) if target_ceiling else []
    scan_elems = [item[0] for item in cut_items]
    floors = list(
        FilteredElementCollector(doc, view.Id)
        .OfCategory(BuiltInCategory.OST_Floors)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    scan_elems.extend(floors)
    if not ceil_refs:
        ceilings = list(
            FilteredElementCollector(doc, view.Id)
            .OfCategory(BuiltInCategory.OST_Ceilings)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        scan_elems.extend(ceilings)

    horiz_refs = collect_horizontal_face_refs(view, scan_elems)

    ref_lvl_el = get_level_reference(view, level_elem)
    ref_lvl_face = find_best_face_ref_near_z(horiz_refs, level_z, tol_mm=35.0)
    ref_lvl = (level_z, ref_lvl_el) if is_valid_ref(ref_lvl_el) else ref_lvl_face

    # Ưu tiên HostObjectUtils.GetBottomFaces(target_ceiling) (Reference trực tiếp từ Ceiling, không bị mất sau Regenerate/GC)
    host_ceil_ref = None
    if target_ceiling is not None and isinstance(target_ceiling, DB.HostObject):
        try:
            bot_refs = HostObjectUtils.GetBottomFaces(target_ceiling)
            if bot_refs and len(bot_refs) > 0 and is_valid_ref(bot_refs[0]):
                host_ceil_ref = bot_refs[0]
        except Exception:
            pass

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

    v_level_view = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, level_z))[1]
    v_dim_upper = v_level_view - paper_mm_to_ft(DIM_BELOW_LEVEL_1_PAPER_MM, view)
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
# ĐIỀU PHỐI CHÍNH
# ==============================================================================
def process_elevation(view, mask_line_style, dim_type, door_tag_sym, window_tag_sym, multicat_tag_sym):
    cut_items, n_walls, n_parts = step1_find_cut_walls_and_parts(view)
    if len(cut_items) < 2:
        output.print_md(
            u"- **{}**: Không tìm thấy đủ 2 tường/Part bị cắt ngang trong view (Walls: `{}`, Parts: `{}`).".format(
                to_unicode(view.Name), n_walls, n_parts
            )
        )
        return

    left_el, left_b, right_el, right_b = step2_find_two_outer_cut_walls_near_crop(view, cut_items)
    level_z, level_elem = get_view_level_z(view, [left_el, right_el])
    ceiling_bottom_z, target_ceiling, ceiling_face_ref = get_ceiling_at_elevation_location(
        view, level_z, left_b, right_b, [left_el, right_el]
    )

    built = step3_4_5_build_inner_and_outer_loops(view, left_b, right_b, level_z, ceiling_bottom_z)
    if not built or not built[0]:
        output.print_md(u"- **{}**: Biên dạng trong không hợp lệ để tạo Masking Region.".format(to_unicode(view.Name)))
        return

    inner_loop, outer_loop, inner_bounds, outer_bounds = built
    grid_infos = get_grids_in_view(view)

    # 1. Crop View phía trên cách độ cao trần 3.0mm × Scale (300mm ở tỉ lệ 1:100)
    adjust_crop_box_top(view, inner_bounds, level_z, ceiling_bottom_z)

    # 2. Căn chỉnh Level & Grid rồi Regenerate để hình học & crop view cập nhật trước khi tạo Dim
    # (Lưu ý: Tạo Masking Region SAU khi đã tạo hết Dimension để mặt đáy Trần không bị Masking Region che mất khi dim!)
    adjust_level_extent_left(view, level_elem, inner_bounds, level_z)
    adjust_grid_extents_for_elevation(view, grid_infos, inner_bounds, level_z)
    try:
        doc.Regenerate()
    except Exception:
        pass

    # 3. Vẽ tim tường 1TS01-1 trùng đúng Location Line Core Centerline của tường
    outer_refs = create_outer_wall_centerlines(
        view, left_el, left_b, right_el, right_b, outer_bounds, grid_infos
    )

    # 4. Dim tổng phòng (CH & dim ngang chân tường/trục)
    room_multi_dims, resolved_ceil_ref, resolved_lvl_ref = create_room_dimensions(
        view, cut_items, outer_refs, grid_infos,
        inner_bounds, level_z, ceiling_bottom_z, target_ceiling, ceiling_face_ref, level_elem, dim_type
    )

    # 5. Ray-cast kiểm tra che khuất -> chỉ Tag/Dim cửa & vật dụng (gồm ライニング) thấy rõ bằng mắt thường
    occluders = collect_occluder_wall_solids(view)
    elem_multi_dims = dim_and_tag_visible_elements(
        view, inner_bounds, left_b, right_b, level_z, ceiling_bottom_z, level_elem, resolved_ceil_ref,
        occluders, left_el, right_el, dim_type, door_tag_sym, window_tag_sym, multicat_tag_sym,
        resolved_lvl_ref=resolved_lvl_ref
    )

    # 6. Tạo Masking Region (line style 0-3) SAU khi tạo xong Dimension, sau đó đưa tim tường 1TS01-1 lên trên cùng
    create_masking_region_with_two_loops(view, inner_loop, outer_loop, mask_line_style)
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

    output.print_md(u"- **{}**: Hoàn tất triển khai 2D (展開図).".format(to_unicode(view.Name)))


def main():
    views = get_target_elevations()
    if not views:
        return

    mask_line_style = get_line_style_by_name(MASKING_LINE_STYLE_NAME)
    dim_type = get_dimension_type(PREFERRED_DIM_TYPE_NAME)
    door_tag_sym = get_tag_symbol(BuiltInCategory.OST_DoorTags, DOOR_TAG_FAMILY, DOOR_TAG_TYPE)
    window_tag_sym = get_tag_symbol(BuiltInCategory.OST_WindowTags, WINDOW_TAG_FAMILY, WINDOW_TAG_TYPE)
    multicat_tag_sym = get_tag_symbol(BuiltInCategory.OST_MultiCategoryTags, MULTICAT_TAG_FAMILY, MULTICAT_TAG_TYPE)

    with revit.Transaction("Triển khai 2D Elevation phòng (展開図)"):
        activated_any = False
        for sym in (door_tag_sym, window_tag_sym, multicat_tag_sym):
            if sym and not sym.IsActive:
                sym.Activate()
                activated_any = True
        if activated_any:
            doc.Regenerate()

        for v in views:
            process_elevation(v, mask_line_style, dim_type, door_tag_sym, window_tag_sym, multicat_tag_sym)


if __name__ == "__main__":
    main()
