# -*- coding: utf-8 -*-
from System.Collections.Generic import List
from pyrevit import revit, DB, forms, script
from Autodesk.Revit.DB import (
    FilteredElementCollector, BuiltInCategory, ViewType,
    XYZ, Line, CurveLoop, FilledRegion, Reference,
    UnitUtils, UnitTypeId,
    Options, DetailCurve, GraphicsStyleType,
    DatumExtentType, MaterialFunctionAssignment, HostObjectUtils, ShellLayerType
)

doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()

ZERO_TOL_MM = 1.0
GRID_TOL_MM = 10.0
OUTER_OFFSET_MM = 500.0

# Khoảng cách dim, level & lưới trục theo chuẩn (mm)
GRID_TOP_GAP_MM = 300.0             # Trục phía trên cách mép trần 300mm
GRID_BELOW_LEVEL_GAP_MM = 1100.0    # Trục phía dưới cách level 1,100mm
DIM_BELOW_LEVEL_1_MM = 500.0        # Đường dim ngang 1 (trục/tường) cách level 500mm
DIM_STEP_GAP_MM = 300.0             # Khoảng cách giữa 2 đường dim ngang dưới level = 300mm
CH_DIM_OFFSET_MM = 1100.0           # Dim chiều cao trần (CH) cách mép hoàn thiện tường 1,100mm
LEVEL_LINE_EXT_MM = 2000.0          # Đường Level kéo dài sang trái tính từ mép hoàn thiện tường 2,000mm


def mm_to_ft(mm):
    return UnitUtils.ConvertToInternalUnits(mm, UnitTypeId.Millimeters)


def ft_to_mm(ft):
    return UnitUtils.ConvertFromInternalUnits(ft, UnitTypeId.Millimeters)


def is_valid_ref(ref):
    if not ref:
        return False
    try:
        eid = ref.ElementId
        return eid is not None and eid != DB.ElementId.InvalidElementId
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
            if el.Id.IntegerValue not in seen_ids:
                seen_ids.add(el.Id.IntegerValue)
                picked_elevs.append(el)

        elif isinstance(el, DB.Viewport):
            v = doc.GetElement(el.ViewId)
            if v and v.ViewType == ViewType.Elevation and not v.IsTemplate:
                if v.Id.IntegerValue not in seen_ids:
                    seen_ids.add(v.Id.IntegerValue)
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
            if v and v.ViewType == ViewType.Elevation and not v.IsTemplate and v.Id.IntegerValue not in seen_ids:
                seen_ids.add(v.Id.IntegerValue)
                candidate_elevs.append(v)

    if not candidate_elevs:
        candidate_elevs = [
            v for v in FilteredElementCollector(doc).OfClass(DB.View)
            if v.ViewType == ViewType.Elevation and not v.IsTemplate
        ]

    if not candidate_elevs:
        return []

    choice_map = {
        "{} (Id: {})".format(v.Name, v.Id.IntegerValue): v
        for v in candidate_elevs
    }
    selected = forms.SelectFromList.show(
        sorted(choice_map.keys()),
        title="Chọn Elevation để chạy 展開図",
        multiselect=True
    )
    if selected:
        return [choice_map[k] for k in selected]
    return []


# ==============================================================================
# HỖ TRỢ LẤY TYPE / LINE STYLE / TỌA ĐỘ 2D TRÊN VIEW
# ==============================================================================
def get_filled_region_type(preferred_name="白"):
    fr_types = list(FilteredElementCollector(doc).OfClass(DB.FilledRegionType).ToElements())
    for t in fr_types:
        t_name = DB.Element.Name.__get__(t)
        if t_name == preferred_name:
            return t
    for t in fr_types:
        t_name = DB.Element.Name.__get__(t) or ""
        if preferred_name in t_name:
            return t
    return fr_types[0] if fr_types else None


def get_line_style_by_name(name):
    try:
        lines_cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
        if lines_cat and lines_cat.SubCategories.Contains(name):
            subcat = lines_cat.SubCategories.Item[name]
            return subcat.GetGraphicsStyle(GraphicsStyleType.Projection)
    except Exception:
        pass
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
    if view.GenLevel and view.GenLevel.Id != DB.ElementId.InvalidElementId:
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


def adjust_level_extent_left(view, level_elem, inner_bounds, level_z):
    if not level_elem:
        return
    u_left_target = inner_bounds["u_left"] - mm_to_ft(LEVEL_LINE_EXT_MM)
    p_left = point_from_uv(view, u_left_target, 0.0, 0.0)
    p_right = point_from_uv(view, inner_bounds["u_right"] + mm_to_ft(300.0), 0.0, 0.0)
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


# ==============================================================================
# XÁC ĐỊNH ĐÚNG MẶT ĐÁY TRẦN BỊ ELEVATION CẮT QUA (CHO CẢ FILLED REGION & DIM CH)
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
    cut_items = []
    perp_items = []

    for el in all_elems:
        uvw, is_cut = get_element_orientation_and_bounds(view, el)
        if uvw is not None:
            perp_items.append((el, uvw))
            if is_cut:
                cut_items.append((el, uvw))

    if len(cut_items) < 2 and len(perp_items) >= 2:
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
    u_out_min = u1 - pad
    u_out_max = u2 + pad
    v_out_min = v4 - pad
    v_out_max = v3 + pad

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
# TẠO DUY NHẤT 1 FILLED REGION CÓ 2 BIÊN DẠNG TRONG VÀ NGOÀI
# ==============================================================================
def create_single_filled_region_with_two_loops(view, inner_loop, outer_loop):
    fr_type = get_filled_region_type("白")
    if not fr_type or not inner_loop or not outer_loop:
        return None

    loops = List[CurveLoop]()
    loops.Add(outer_loop)
    loops.Add(inner_loop)
    return FilledRegion.Create(doc, fr_type.Id, view.Id, loops)


# ==============================================================================
# TÍNH TÂM LỚP STRUCTURE (TỰ ĐỘNG THEO HƯỚNG FACE / FLIPPED CẢ 2 CHIỀU)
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


def get_structure_center_u(view, elem, fallback_u):
    if not isinstance(elem, DB.Wall) or not isinstance(elem.Location, DB.LocationCurve):
        return fallback_u

    curve = elem.Location.Curve
    if not isinstance(curve, DB.Line):
        return fallback_u

    wall_type = elem.WallType
    if not wall_type:
        return fallback_u

    cs = wall_type.GetCompoundStructure()
    if not cs:
        return fallback_u

    layers = list(cs.GetLayers())
    if not layers:
        return fallback_u

    total_thick = sum(lyr.Width for lyr in layers if lyr.Width > 0)
    if total_thick <= 0:
        return fallback_u

    struct_indices = [
        idx for idx, lyr in enumerate(layers)
        if lyr.Function == MaterialFunctionAssignment.Structure and lyr.Width > 0
    ]
    if not struct_indices:
        return fallback_u

    first_s = struct_indices[0]
    last_s = struct_indices[-1]
    pos_start = sum(layers[i].Width for i in range(0, first_s))
    pos_end = sum(layers[i].Width for i in range(0, last_s + 1))
    struct_mid_from_ext = 0.5 * (pos_start + pos_end)

    signed_dist_ext_to_int = struct_mid_from_ext - 0.5 * total_thick

    ext_to_int_dir = get_exterior_to_interior_vector(elem)
    right_xy = XYZ(view.RightDirection.X, view.RightDirection.Y, 0.0)
    if right_xy.GetLength() > 1e-9:
        right_xy = right_xy.Normalize()
    else:
        right_xy = view.RightDirection

    delta_u = signed_dist_ext_to_int * ext_to_int_dir.DotProduct(right_xy)
    return fallback_u + delta_u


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
    v_top_grid = inner_bounds["v_top"] + mm_to_ft(GRID_TOP_GAP_MM)
    v_level_view = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, level_z))[1]
    v_bot_grid = v_level_view - mm_to_ft(GRID_BELOW_LEVEL_GAP_MM)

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
    line_style = get_line_style_by_name("1TS01-1")
    v_start = outer_bounds["v_bottom"] - mm_to_ft(150)
    v_end = outer_bounds["v_top"] + mm_to_ft(150)

    outer_refs = []
    for w, b in [(left_el, left_b), (right_el, right_b)]:
        u_c = get_structure_center_u(view, w, b[2])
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
            line_ref = dc.GeometryCurve.Reference if isinstance(dc, DetailCurve) else None
            if is_valid_ref(line_ref):
                outer_refs.append({
                    "u": u_c,
                    "ref": line_ref,
                    "is_grid": False,
                    "wall": w,
                    "detail_curve": dc
                })

    outer_refs.sort(key=lambda item: item["u"])
    return outer_refs


# ==============================================================================
# DIMENSION TRẦN (CH KHỚP MẶT ĐÁY TRẦN BỊ CẮT QUA) & DIMENSION NGANG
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


def create_vertical_dim_from_refs(view, u_pos, z_ref_pairs, prefix_first=None):
    min_gap = max(mm_to_ft(ZERO_TOL_MM), doc.Application.ShortCurveTolerance * 4.0)
    sorted_pairs = sorted(
        [(z_val, ref) for z_val, ref in z_ref_pairs if is_valid_ref(ref)],
        key=lambda x: x[0]
    )

    clean_pairs = []
    for z_val, ref in sorted_pairs:
        if not clean_pairs or abs(z_val - clean_pairs[-1][0]) > min_gap:
            clean_pairs.append((z_val, ref))

    if len(clean_pairs) < 2:
        return None

    ref_arr = DB.ReferenceArray()
    for _, ref in clean_pairs:
        ref_arr.Append(ref)

    v_start = view_coords(view, XYZ(0.0, 0.0, clean_pairs[0][0]))[1]
    v_end = view_coords(view, XYZ(0.0, 0.0, clean_pairs[-1][0]))[1]
    p_start = point_from_uv(view, u_pos, v_start, 0.0)
    p_end = point_from_uv(view, u_pos, v_end, 0.0)
    dim_line = safe_create_line(p_start, p_end)
    if not dim_line:
        return None

    try:
        dim = doc.Create.NewDimension(view, dim_line, ref_arr)
        doc.Regenerate()
        if prefix_first and dim and dim.IsValidObject:
            try:
                dim.Prefix = prefix_first
            except Exception:
                pass
        return dim
    except Exception:
        return None


def create_horizontal_dim_safe(view, pts_refs, v_pos):
    if not pts_refs or len(pts_refs) < 2:
        return None

    min_gap = max(doc.Application.ShortCurveTolerance * 4.0, mm_to_ft(2.0))
    filtered = []
    for item in sorted(pts_refs, key=lambda x: x["u"]):
        if not is_valid_ref(item.get("ref")):
            continue
        if not filtered or abs(item["u"] - filtered[-1]["u"]) > min_gap:
            filtered.append(item)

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
        dim = doc.Create.NewDimension(view, dim_line, ref_arr)
        doc.Regenerate()
        return dim
    except Exception:
        return None


def create_dimensions(
    view, cut_items, outer_refs, grid_infos, inner_bounds,
    level_z, ceiling_bottom_z, target_ceiling, ceiling_face_ref
):
    u_left = inner_bounds["u_left"]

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

    ref_lvl = find_best_face_ref_near_z(horiz_refs, level_z, tol_mm=35.0)
    if is_valid_ref(ceiling_face_ref):
        ref_ceil = (ceiling_bottom_z, ceiling_face_ref)
    else:
        ref_ceil = find_best_face_ref_near_z(
            ceil_refs if ceil_refs else horiz_refs,
            ceiling_bottom_z,
            tol_mm=35.0,
            prefer_downward=True
        )

    if ref_lvl and ref_ceil:
        u_ch = u_left - mm_to_ft(CH_DIM_OFFSET_MM)
        create_vertical_dim_from_refs(view, u_ch, [ref_lvl, ref_ceil], prefix_first="CH")

    v_level_view = view_coords(view, XYZ(view.Origin.X, view.Origin.Y, level_z))[1]
    v_dim_upper = v_level_view - mm_to_ft(DIM_BELOW_LEVEL_1_MM)
    v_dim_bottom = v_dim_upper - mm_to_ft(DIM_STEP_GAP_MM)

    if len(outer_refs) >= 2:
        r_left = outer_refs[0]
        r_right = outer_refs[-1]

        create_horizontal_dim_safe(view, [r_left, r_right], v_dim_bottom)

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
            create_horizontal_dim_safe(view, sorted_pts, v_dim_upper)


# ==============================================================================
# ĐIỀU PHỐI CHÍNH
# ==============================================================================
def process_elevation(view):
    cut_items, n_walls, n_parts = step1_find_cut_walls_and_parts(view)
    if len(cut_items) < 2:
        output.print_md(
            "- **{}**: Không tìm thấy đủ 2 tường/Part bị cắt ngang trong view (Walls: `{}`, Parts: `{}`).".format(
                view.Name, n_walls, n_parts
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
        output.print_md("- **{}**: Biên dạng trong không hợp lệ để tạo Filled Region.".format(view.Name))
        return

    inner_loop, outer_loop, inner_bounds, outer_bounds = built
    grid_infos = get_grids_in_view(view)

    create_single_filled_region_with_two_loops(view, inner_loop, outer_loop)
    adjust_level_extent_left(view, level_elem, inner_bounds, level_z)
    adjust_grid_extents_for_elevation(view, grid_infos, inner_bounds, level_z)
    outer_refs = create_outer_wall_centerlines(
        view, left_el, left_b, right_el, right_b, outer_bounds, grid_infos
    )
    create_dimensions(
        view, cut_items, outer_refs, grid_infos,
        inner_bounds, level_z, ceiling_bottom_z, target_ceiling, ceiling_face_ref
    )

    output.print_md("- **{}**: Hoàn tất triển khai 2D (展開図).".format(view.Name))


def main():
    views = get_target_elevations()
    if not views:
        return

    with revit.Transaction("Triển khai 2D Elevation phòng (展開図)"):
        for v in views:
            process_elevation(v)


if __name__ == "__main__":
    main()