# -*- coding: utf-8 -*-
from __future__ import division

__title__ = "DIM Meji\nCeiling"
__doc__ = (
    "Dat ky hieu chia tran 4方向 vao tam hinh chu nhat lon nhat cua tran, "
    "align hatch vat lieu tran khop tam family va tu dong dim 2 mep bien tran."
)

import codecs
import math
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from System.Collections.Generic import List
from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Dimension,
    ElementId,
    ElementTransformUtils,
    ElementTypeGroup,
    FamilyInstance,
    FamilyInstanceReferenceType,
    FamilySymbol,
    FillPatternElement,
    FillPatternTarget,
    FilteredElementCollector,
    GeometryInstance,
    GraphicsStyleType,
    HostObjectUtils,
    Line,
    LocationPoint,
    Options,
    PlanarFace,
    Reference,
    ReferenceArray,
    Solid,
    SubTransaction,
    Transaction,
    ViewType,
    XYZ,
)
from pyrevit import EXEC_PARAMS, forms, revit, script

from inspect_meji_view import run_inspect_meji_view

doc = revit.doc
active_view = doc.ActiveView
output = script.get_output()

TARGET_FAMILY_NAME = u"d注釈_記号_図面_天井割付"
TARGET_TYPE_NAME = u"4方向"

MM_PER_FOOT = 304.8


def mm_to_feet(mm_val):
    return float(mm_val) / MM_PER_FOOT


def feet_to_mm(ft_val):
    return float(ft_val) * MM_PER_FOOT


def get_id_val(elem_id):
    if elem_id is None or elem_id == ElementId.InvalidElementId:
        return -1
    try:
        return int(elem_id.Value)
    except AttributeError:
        return int(elem_id.IntegerValue)


def is_valid_id(elem_id):
    return get_id_val(elem_id) > 0


def _safe_text(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)


# ---------------------------------------------------------------------------
# 1. Nhan dien vat lieu tran co hatch dan luoi 90 do & Family 4方向
# ---------------------------------------------------------------------------

def _is_pattern_90_deg_crosshatch(pat_id, require_model=False):
    if not is_valid_id(pat_id):
        return False
    pat_elem = doc.GetElement(pat_id)
    if not isinstance(pat_elem, FillPatternElement):
        return False
    fill_pat = pat_elem.GetFillPattern()
    if not fill_pat:
        return False
    if require_model and fill_pat.Target != FillPatternTarget.Model:
        return False
    grids = fill_pat.GetFillGrids()
    if not grids or len(grids) < 2:
        return False
    for i in range(len(grids)):
        for j in range(i + 1, len(grids)):
            if abs(math.sin(grids[i].Angle - grids[j].Angle)) > 0.999:
                return True
    return False


def is_90_deg_crosshatch(ceiling):
    """Kiem tra tran co vat lieu chua hatch luoi dan nhau 90 do khong (ke ca mat Paint)."""
    mat_id_map = {}
    for painted_flag in (False, True):
        try:
            for mid in ceiling.GetMaterialIds(painted_flag):
                if is_valid_id(mid):
                    mat_id_map[get_id_val(mid)] = mid
        except Exception:
            pass

    for mid in mat_id_map.values():
        mat = doc.GetElement(mid)
        if not mat:
            continue
        for pat_id in (mat.SurfaceForegroundPatternId, mat.SurfaceBackgroundPatternId):
            if _is_pattern_90_deg_crosshatch(pat_id, require_model=False):
                return True
    return False


def get_face_model_crosshatch_spacings(ceiling, bottom_face, right_dir, up_dir):
    """
    Kiem tra mat day tran co Model FillPattern 90 do khong va lay buoc luoi (spacing) theo 2 phuong:
    - spacing_u: khoang cach giua cac duong hatch DOC (chay theo up_dir, lap lai theo right_dir)
    - spacing_v: khoang cach giua cac duong hatch NGANG (chay theo right_dir, lap lai theo up_dir)
    Tra ve (has_model_pattern, spacing_u, spacing_v).
    """
    mat_ids = []
    if bottom_face is not None and is_valid_id(bottom_face.MaterialElementId):
        mat_ids.append(bottom_face.MaterialElementId)
    for painted_flag in (True, False):
        try:
            for mid in ceiling.GetMaterialIds(painted_flag):
                if is_valid_id(mid):
                    mat_ids.append(mid)
        except Exception:
            pass

    seen = set()
    for mid in mat_ids:
        k = get_id_val(mid)
        if k in seen:
            continue
        seen.add(k)
        mat = doc.GetElement(mid)
        if not mat:
            continue
        for pat_id in (mat.SurfaceForegroundPatternId, mat.SurfaceBackgroundPatternId):
            if not _is_pattern_90_deg_crosshatch(pat_id, require_model=True):
                continue
            pat_elem = doc.GetElement(pat_id)
            fill_pat = pat_elem.GetFillPattern()
            grids = fill_pat.GetFillGrids()
            spacing_u = None
            spacing_v = None
            for g in grids:
                g_off = abs(float(g.Offset))
                if g_off <= 1e-6:
                    continue
                # Vector huong cua duong grid trong mat phang XY (Angle=0 -> truc X, Angle=90 -> truc Y)
                g_dir = XYZ(math.cos(g.Angle), math.sin(g.Angle), 0.0)
                # Neu duong grid chay doc theo up_dir -> no lap lai theo right_dir (spacing_u)
                if abs(g_dir.DotProduct(up_dir)) > 0.98:
                    if spacing_u is None or g_off < spacing_u:
                        spacing_u = g_off
                # Neu duong grid chay ngang theo right_dir -> no lap lai theo up_dir (spacing_v)
                elif abs(g_dir.DotProduct(right_dir)) > 0.98:
                    if spacing_v is None or g_off < spacing_v:
                        spacing_v = g_off
            return True, spacing_u, spacing_v

    return False, None, None


def get_target_family_symbol():
    """Tim FamilySymbol d注釈_記号_図面_天井割付 - 4方向 trong du an."""
    symbols = (
        FilteredElementCollector(doc)
        .OfClass(FamilySymbol)
        .OfCategory(BuiltInCategory.OST_GenericAnnotation)
    )
    for sym in symbols:
        fam_name = sym.Family.Name if sym.Family else u""
        type_param = sym.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        type_name = type_param.AsString() if (type_param and type_param.HasValue) else u""
        if not type_name:
            type_name = getattr(sym, "Name", u"")
        if fam_name == TARGET_FAMILY_NAME and type_name == TARGET_TYPE_NAME:
            return sym
    return None


# ---------------------------------------------------------------------------
# 2. Trich xuat hinh hoc tran & Tim hinh chu nhat noi tiep lon nhat
# ---------------------------------------------------------------------------

def get_ceiling_solids_and_bottom_faces(ceiling):
    """Trich xuat cac cap (solid, bottom_face) cua Ceiling voi ComputeReferences = True."""
    opt = Options()
    opt.ComputeReferences = True
    opt.IncludeNonVisibleObjects = False
    geom_elem = ceiling.get_Geometry(opt)
    if not geom_elem:
        return []

    solids = []
    for geom_obj in geom_elem:
        if isinstance(geom_obj, Solid) and geom_obj.Volume > 1e-9 and geom_obj.Faces.Size > 0:
            solids.append(geom_obj)
        elif isinstance(geom_obj, GeometryInstance):
            inst_geom = geom_obj.GetInstanceGeometry()
            if inst_geom:
                for sub_obj in inst_geom:
                    if isinstance(sub_obj, Solid) and sub_obj.Volume > 1e-9 and sub_obj.Faces.Size > 0:
                        solids.append(sub_obj)

    if not solids:
        return []

    downward_pairs = []
    horiz_pairs = []
    for solid in solids:
        for face in solid.Faces:
            if isinstance(face, PlanarFace):
                nz = face.FaceNormal.Z
                if nz < -0.99:
                    downward_pairs.append((solid, face))
                elif abs(nz) > 0.99:
                    horiz_pairs.append((solid, face))

    if downward_pairs:
        min_z = min(pair[1].Origin.Z for pair in downward_pairs)
        lowest = [pair for pair in downward_pairs if abs(pair[1].Origin.Z - min_z) <= mm_to_feet(50.0)]
        lowest.sort(key=lambda pair: pair[1].Area, reverse=True)
        return lowest

    if horiz_pairs:
        min_z = min(pair[1].Origin.Z for pair in horiz_pairs)
        lowest = [pair for pair in horiz_pairs if abs(pair[1].Origin.Z - min_z) <= mm_to_feet(5.0)]
        lowest.sort(key=lambda pair: pair[1].Area, reverse=True)
        return lowest

    return []


def extract_face_loops_uv(bottom_face, right_dir, up_dir):
    """Chuyen toan bo CurveLoops (bien ngoai + lo mo trong) sang danh sach da giac 2D (u, v)."""
    loops_uv = []
    try:
        curve_loops = bottom_face.GetEdgesAsCurveLoops()
    except Exception:
        curve_loops = None

    if curve_loops:
        for cloop in curve_loops:
            ring = []
            for curve in cloop:
                pts = curve.Tessellate()
                if not pts or len(pts) < 2:
                    continue
                for pt in pts[:-1]:
                    u = pt.DotProduct(right_dir)
                    v = pt.DotProduct(up_dir)
                    if not ring or abs(u - ring[-1][0]) > 1e-6 or abs(v - ring[-1][1]) > 1e-6:
                        ring.append((u, v))
            if len(ring) >= 2 and abs(ring[0][0] - ring[-1][0]) <= 1e-6 and abs(ring[0][1] - ring[-1][1]) <= 1e-6:
                ring.pop()
            if len(ring) >= 3:
                loops_uv.append(ring)

    return loops_uv


def point_in_face_uv(u, v, loops_uv):
    """Kiem tra diem (u, v) co nam trong phan dac cua mat tran (tinh ca lo mo) bang Even-Odd rule."""
    inside = False
    for ring in loops_uv:
        n = len(ring)
        if n < 3:
            continue
        j = n - 1
        for i in range(n):
            ui, vi = ring[i]
            uj, vj = ring[j]
            if (vi > v) != (vj > v):
                u_cross = (uj - ui) * (v - vi) / (vj - vi) + ui
                if u < u_cross:
                    inside = not inside
            j = i
    return inside


def _point_to_segment_dist_uv(pu, pv, au, av, bu, bv):
    du = bu - au
    dv = bv - av
    len_sq = du * du + dv * dv
    if len_sq <= 1e-12:
        return math.hypot(pu - au, pv - av)
    t = ((pu - au) * du + (pv - av) * dv) / len_sq
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    cu = au + t * du
    cv = av + t * dv
    return math.hypot(pu - cu, pv - cv)


def point_in_or_near_face_uv(u, v, loops_uv, tol_ft):
    """Kiem tra diem (u, v) nam ben trong hoac sat bien da giac mat tran trong dung sai tol_ft."""
    if point_in_face_uv(u, v, loops_uv):
        return True
    if tol_ft <= 0.0:
        return False
    for ring in loops_uv:
        n = len(ring)
        for i in range(n):
            au, av = ring[i]
            bu, bv = ring[(i + 1) % n]
            if _point_to_segment_dist_uv(u, v, au, av, bu, bv) <= tol_ft:
                return True
    return False


def _segment_intersects_open_box(au, av, bu, bv, u0, u1, v0, v1):
    """Kiem tra doan thang (au, av)-(bu, bv) co cat qua phan trong hinh chu nhat mo (u0, u1) x (v0, v1) khong."""
    if max(au, bu) <= u0 or min(au, bu) >= u1 or max(av, bv) <= v0 or min(av, bv) >= v1:
        return False

    du = bu - au
    dv = bv - av
    t0, t1 = 0.0, 1.0
    for p, q in ((-du, au - u0), (du, u1 - au), (-dv, av - v0), (dv, v1 - av)):
        if abs(p) <= 1e-12:
            if q <= 0.0:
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
    return t0 < t1


def _cluster_sorted_coords(raw_vals, mandatory_vals, max_count=150, merge_tol=1e-4):
    """Gom cum toa do sat nhau (<= merge_tol) va gioi han so luong luoi ma van giu nguyen canh thang goc."""
    def _dedup(vals):
        if not vals:
            return []
        s = sorted(vals)
        out = [s[0]]
        for x in s[1:]:
            if x - out[-1] > merge_tol:
                out.append(x)
        return out

    must = _dedup(mandatory_vals)
    all_pts = _dedup(list(raw_vals) + must)
    if len(all_pts) <= max_count or len(must) >= max_count:
        return all_pts

    must_set = set(must)
    extras = [x for x in all_pts if x not in must_set]
    keep_extra = max(0, max_count - len(must))
    if keep_extra <= 0 or not extras:
        return must

    step = float(len(extras)) / float(keep_extra)
    sampled = [extras[int(i * step)] for i in range(keep_extra)]
    return _dedup(must + sampled)


def _largest_rectangle_in_loops_uv(loops_uv):
    """
    Tim hinh chu nhat noi tiep lon nhat (song song truc u, v) ben trong da giac phuc tap (co lo mo, canh xien/cong).
    Tra ve (best_area, (u_min, u_max, v_min, v_max)) hoac (0.0, None).
    """
    if not loops_uv:
        return 0.0, None

    raw_u = []
    raw_v = []
    ortho_u = []
    ortho_v = []
    slanted_segments = []

    all_u_for_centroid = []
    all_v_for_centroid = []

    ortho_tol = 1e-4
    sample_step_ft = mm_to_feet(150.0)

    for ring in loops_uv:
        n = len(ring)
        for i in range(n):
            u1, v1 = ring[i]
            u2, v2 = ring[(i + 1) % n]
            raw_u.append(u1)
            raw_v.append(v1)
            all_u_for_centroid.append(u1)
            all_v_for_centroid.append(v1)

            du = abs(u2 - u1)
            dv = abs(v2 - v1)
            if du <= ortho_tol and dv > ortho_tol:
                ortho_u.append(0.5 * (u1 + u2))
                ortho_v.extend((v1, v2))
            elif dv <= ortho_tol and du > ortho_tol:
                ortho_v.append(0.5 * (v1 + v2))
                ortho_u.extend((u1, u2))
            elif du > ortho_tol and dv > ortho_tol:
                slanted_segments.append((u1, v1, u2, v2))
                seg_len = math.hypot(u2 - u1, v2 - v1)
                n_div = min(16, max(2, int(math.ceil(seg_len / sample_step_ft))))
                for k in range(1, n_div):
                    t = float(k) / float(n_div)
                    raw_u.append(u1 + (u2 - u1) * t)
                    raw_v.append(v1 + (v2 - v1) * t)

    if not all_u_for_centroid:
        return 0.0, None

    us = _cluster_sorted_coords(raw_u, ortho_u, max_count=150, merge_tol=ortho_tol)
    vs = _cluster_sorted_coords(raw_v, ortho_v, max_count=150, merge_tol=ortho_tol)

    if len(us) < 2 or len(vs) < 2:
        return 0.0, None

    centroid_u = 0.5 * (min(all_u_for_centroid) + max(all_u_for_centroid))
    centroid_v = 0.5 * (min(all_v_for_centroid) + max(all_v_for_centroid))

    num_cols = len(us) - 1
    num_rows = len(vs) - 1
    has_slanted = len(slanted_segments) > 0

    heights = [0.0] * num_cols
    best_area = -1.0
    best_score = None
    best_rect = None
    area_tie_tol = 1e-5

    for r in range(num_rows):
        v0 = vs[r]
        v1 = vs[r + 1]
        row_h = v1 - v0
        if row_h <= 1e-7:
            continue
        v_mid = 0.5 * (v0 + v1)
        eps_v = min(1e-4, 0.05 * row_h)

        row_slanted = None
        if has_slanted:
            row_slanted = [
                seg for seg in slanted_segments
                if max(seg[1], seg[3]) > v0 + eps_v and min(seg[1], seg[3]) < v1 - eps_v
            ]

        for c in range(num_cols):
            u0 = us[c]
            u1 = us[c + 1]
            col_w = u1 - u0
            if col_w <= 1e-7:
                heights[c] = 0.0
                continue

            u_mid = 0.5 * (u0 + u1)
            cell_ok = point_in_face_uv(u_mid, v_mid, loops_uv)

            if cell_ok and row_slanted:
                eps_u = min(1e-4, 0.05 * col_w)
                iu0, iu1 = u0 + eps_u, u1 - eps_u
                iv0, iv1 = v0 + eps_v, v1 - eps_v
                for cu, cv in ((iu0, iv0), (iu1, iv0), (iu0, iv1), (iu1, iv1)):
                    if not point_in_face_uv(cu, cv, loops_uv):
                        cell_ok = False
                        break
                if cell_ok:
                    for au, av, bu, bv in row_slanted:
                        if _segment_intersects_open_box(au, av, bu, bv, iu0, iu1, iv0, iv1):
                            cell_ok = False
                            break

            if cell_ok:
                heights[c] += row_h
            else:
                heights[c] = 0.0

        stack = []
        for c in range(num_cols + 1):
            cur_h = heights[c] if c < num_cols else 0.0
            start_idx = c
            while stack and stack[-1][1] > cur_h:
                c_left, h_val = stack.pop()
                if h_val > 1e-7:
                    rect_u0 = us[c_left]
                    rect_u1 = us[c]
                    rect_w = rect_u1 - rect_u0
                    area = rect_w * h_val
                    if area >= best_area - area_tie_tol:
                        rect_v1 = v1
                        rect_v0 = rect_v1 - h_val
                        aspect = min(rect_w, h_val) / max(rect_w, h_val) if max(rect_w, h_val) > 1e-9 else 0.0
                        rc_u = 0.5 * (rect_u0 + rect_u1)
                        rc_v = 0.5 * (rect_v0 + rect_v1)
                        dist_cent = math.hypot(rc_u - centroid_u, rc_v - centroid_v)
                        tie_key = (round(aspect, 4), -dist_cent)
                        if area > best_area + area_tie_tol:
                            best_area = area
                            best_score = tie_key
                            best_rect = (rect_u0, rect_u1, rect_v0, rect_v1)
                        elif best_score is None or tie_key > best_score:
                            if area > best_area:
                                best_area = area
                            best_score = tie_key
                            best_rect = (rect_u0, rect_u1, rect_v0, rect_v1)
                start_idx = c_left
            if not stack or stack[-1][1] < cur_h:
                stack.append((start_idx, cur_h))

    if best_rect is None or best_area <= 1e-6:
        return 0.0, None
    return best_area, best_rect


def uv_to_view_xyz(u_val, v_val, right_dir, up_dir):
    """Chuyen toa do (u, v) sang XYZ nam tren mat phang cua active_view."""
    view_dir = active_view.ViewDirection
    z_proj = active_view.Origin.DotProduct(view_dir)
    return (right_dir * u_val) + (up_dir * v_val) + (view_dir * z_proj)


def analyze_ceiling_geometry(ceiling, right_dir, up_dir):
    """
    Phan tich tat ca mat day cua Ceiling, tim mat day & solid co hinh chu nhat noi tiep lon nhat.
    Tra ve dict {'solid', 'bottom_face', 'loops_uv', 'all_loops_uv', 'best_rect', 'center_u', 'center_v', 'center_pt', 'bbox_uv'}
    hoac None neu khong hop le.
    """
    pairs = get_ceiling_solids_and_bottom_faces(ceiling)
    if not pairs:
        return None

    best_solid = None
    best_face = None
    best_loops = None
    best_rect = None
    best_area = -1.0
    all_loops_uv = []

    for solid, face in pairs:
        loops_uv = extract_face_loops_uv(face, right_dir, up_dir)
        if not loops_uv:
            continue
        all_loops_uv.extend(loops_uv)
        area, rect = _largest_rectangle_in_loops_uv(loops_uv)
        if rect is not None and area > best_area:
            best_area = area
            best_solid = solid
            best_face = face
            best_loops = loops_uv
            best_rect = rect

    if best_face is None or best_rect is None:
        return None

    center_u = 0.5 * (best_rect[0] + best_rect[1])
    center_v = 0.5 * (best_rect[2] + best_rect[3])
    center_pt = uv_to_view_xyz(center_u, center_v, right_dir, up_dir)

    all_u = [p[0] for ring in all_loops_uv for p in ring]
    all_v = [p[1] for ring in all_loops_uv for p in ring]
    bbox_uv = (min(all_u), max(all_u), min(all_v), max(all_v))

    return {
        "solid": best_solid,
        "bottom_face": best_face,
        "loops_uv": best_loops,
        "all_loops_uv": all_loops_uv,
        "best_rect": best_rect,
        "center_u": center_u,
        "center_v": center_v,
        "center_pt": center_pt,
        "bbox_uv": bbox_uv,
    }


# ---------------------------------------------------------------------------
# 3. Kiem tra Family 4方向 & Dimension da ton tai tren tran (tranh dat/dim lai)
# ---------------------------------------------------------------------------

def collect_existing_meji_symbols_in_view(symbol_id, right_dir, up_dir):
    """Thu thap toan bo FamilyInstance cua 4方向 dang co trong active_view."""
    target_sid = get_id_val(symbol_id)
    instances = []
    col = (
        FilteredElementCollector(doc, active_view.Id)
        .OfClass(FamilyInstance)
        .OfCategory(BuiltInCategory.OST_GenericAnnotation)
        .WhereElementIsNotElementType()
    )
    for fi in col:
        try:
            if get_id_val(fi.GetTypeId()) != target_sid:
                continue
            if fi.IsHidden(active_view):
                continue
            bb = fi.get_BoundingBox(active_view)
            if bb is None:
                continue
            pt = None
            loc = fi.Location
            if isinstance(loc, LocationPoint) and loc.Point is not None:
                pt = loc.Point
            else:
                pt = 0.5 * (bb.Min + bb.Max)
            if pt is None:
                continue
            u = pt.DotProduct(right_dir)
            v = pt.DotProduct(up_dir)
            instances.append({
                "elem": fi,
                "id_val": get_id_val(fi.Id),
                "pt": uv_to_view_xyz(u, v, right_dir, up_dir),
                "u": u,
                "v": v,
            })
        except Exception:
            continue
    return instances


def _extract_dim_witness_coords(dim, axis_dir):
    """Trich xuat danh sach toa do 1D cac chan giong cua mot Dimension tuyen tinh doc theo axis_dir."""
    coords = []
    try:
        if dim.Segments is not None and not dim.Segments.IsEmpty:
            for seg in dim.Segments:
                if seg.Value is None or seg.Origin is None:
                    continue
                mid_t = seg.Origin.DotProduct(axis_dir)
                half_v = 0.5 * float(seg.Value)
                coords.append(mid_t - half_v)
                coords.append(mid_t + half_v)
        elif dim.Value is not None and dim.Origin is not None:
            mid_t = dim.Origin.DotProduct(axis_dir)
            half_v = 0.5 * float(dim.Value)
            coords.append(mid_t - half_v)
            coords.append(mid_t + half_v)
    except Exception:
        pass
    return coords


def collect_existing_linear_dims_in_view(right_dir, up_dir):
    """Thu thap cac Dimension ngang/doc dang co trong active_view de kiem tra tran da dim chua."""
    dims_info = []
    col = (
        FilteredElementCollector(doc, active_view.Id)
        .OfCategory(BuiltInCategory.OST_Dimensions)
        .WhereElementIsNotElementType()
    )
    for elem in col:
        if not isinstance(elem, Dimension):
            continue
        try:
            if elem.IsHidden(active_view):
                continue
            if elem.get_BoundingBox(active_view) is None:
                continue
            # Loai bo cac Dimension la khoa rang buoc (Alignment / Equality / Constraint khong hien thi gia tri)
            if elem.Segments is not None and not elem.Segments.IsEmpty:
                seg_count = elem.Segments.Size
            elif elem.Value is not None:
                seg_count = 1
            else:
                continue
            curve = elem.Curve
            if not isinstance(curve, Line):
                continue
            d_dir = curve.Direction
            orient = None
            axis_dir = None
            perp_dir = None
            if abs(d_dir.DotProduct(right_dir)) > 0.98:
                orient = "H"
                axis_dir = right_dir
                perp_dir = up_dir
            elif abs(d_dir.DotProduct(up_dir)) > 0.98:
                orient = "V"
                axis_dir = up_dir
                perp_dir = right_dir
            else:
                continue

            ref_elem_ids = set()
            if elem.References is not None:
                for i in range(elem.References.Size):
                    r = elem.References.get_Item(i)
                    if r is not None and is_valid_id(r.ElementId):
                        ref_elem_ids.add(get_id_val(r.ElementId))

            witness_t = _extract_dim_witness_coords(elem, axis_dir)
            if not witness_t:
                continue
            perp_coord = curve.Origin.DotProduct(perp_dir)

            dims_info.append({
                "elem": elem,
                "id_val": get_id_val(elem.Id),
                "dim_type": elem.DimensionType,
                "orient": orient,
                "seg_count": seg_count,
                "ref_elem_ids": ref_elem_ids,
                "witness_t": witness_t,
                "perp_coord": perp_coord,
            })
        except Exception:
            continue
    return dims_info


def detect_preferred_dim_type(existing_dims, existing_symbols):
    """Ke thua DimensionType tu cac Dim mau da gan vao 4方向 trong view (neu co, VD: Meiryo 1.3mm)."""
    sym_ids = set(item["id_val"] for item in existing_symbols)
    if not sym_ids:
        return None
    type_counts = {}
    type_objs = {}
    for d in existing_dims:
        if d["dim_type"] is None:
            continue
        if sym_ids.intersection(d["ref_elem_ids"]):
            tid = get_id_val(d["dim_type"].Id)
            type_counts[tid] = type_counts.get(tid, 0) + 1
            type_objs[tid] = d["dim_type"]
    if not type_counts:
        return None
    best_tid = max(type_counts.keys(), key=lambda k: type_counts[k])
    return type_objs[best_tid]


def find_existing_symbol_for_ceiling(ceiling_geom, existing_symbols, used_sym_ids):
    """Tim FamilyInstance 4方向 da dat san ben trong pham vi mat day cua tran (neu co)."""
    near_tol = mm_to_feet(10.0)
    all_loops = ceiling_geom["all_loops_uv"]
    c_u = ceiling_geom["center_u"]
    c_v = ceiling_geom["center_v"]

    strict_matched = []
    near_matched = []
    for item in existing_symbols:
        if item["id_val"] in used_sym_ids:
            continue
        dist = math.hypot(item["u"] - c_u, item["v"] - c_v)
        if point_in_face_uv(item["u"], item["v"], all_loops):
            strict_matched.append((dist, item))
        elif point_in_or_near_face_uv(item["u"], item["v"], all_loops, near_tol):
            near_matched.append((dist, item))

    matched = strict_matched if strict_matched else near_matched
    if not matched:
        return None
    matched.sort(key=lambda pair: pair[0])
    chosen = matched[0][1]
    used_sym_ids.add(chosen["id_val"])
    return chosen


def check_existing_dims_for_ceiling(ceiling_id_val, sym_id_val, target_u, target_v, bbox_uv, existing_dims, view_scale):
    """
    Kiem tra xem tran DA CO Family 4方向 (sym_id_val > 0) da co Dim ngang va Dim doc hien thi chua.
    Chi tinh la da dim khi:
    - Dim bat truc tiep vao Family 4方向 (sym_id_val in ref_elem_ids), HOAC
    - Dim chuoi (>= 2 doan) bat vao Ceiling (ceiling_id_val in ref_elem_ids) co chan giong di qua tam 4方向.
    Tra ve (has_horiz_dim, has_vert_dim).
    """
    if sym_id_val <= 0:
        return False, False

    witness_tol = mm_to_feet(20.0)
    bbox_pad = mm_to_feet(max(1500.0, 20.0 * view_scale))
    u_min, u_max, v_min, v_max = bbox_uv

    has_horiz = False
    has_vert = False

    for d in existing_dims:
        hits_sym = sym_id_val in d["ref_elem_ids"]
        hits_ceil_chain = (ceiling_id_val in d["ref_elem_ids"]) and (d.get("seg_count", 1) >= 2)
        if not (hits_sym or hits_ceil_chain):
            continue

        if d["orient"] == "H":
            if not (v_min - bbox_pad <= d["perp_coord"] <= v_max + bbox_pad):
                continue
            if hits_sym or any(abs(wt - target_u) <= witness_tol for wt in d["witness_t"]):
                has_horiz = True

        elif d["orient"] == "V":
            if not (u_min - bbox_pad <= d["perp_coord"] <= u_max + bbox_pad):
                continue
            if hits_sym or any(abs(wt - target_v) <= witness_tol for wt in d["witness_t"]):
                has_vert = True

        if has_horiz and has_vert:
            break

    return has_horiz, has_vert


# ---------------------------------------------------------------------------
# 4. Align Hatch Pattern cua Material Tran khop voi tam Family 4方向
# ---------------------------------------------------------------------------

def _get_bottom_face_stable_strings(ceiling, bottom_face):
    """Lay danh sach StableRepresentation cua mat day tran."""
    stable_list = []
    seen = set()

    try:
        host_refs = HostObjectUtils.GetBottomFaces(ceiling)
        if host_refs:
            scored = []
            for r in host_refs:
                if r is None:
                    continue
                try:
                    gobj = ceiling.GetGeometryObjectFromReference(r)
                    if isinstance(gobj, PlanarFace):
                        dz = abs(gobj.Origin.Z - bottom_face.Origin.Z)
                        da = abs(gobj.Area - bottom_face.Area)
                        scored.append((dz + da * 1e-3, r))
                    else:
                        scored.append((10.0, r))
                except Exception:
                    scored.append((10.0, r))
            scored.sort(key=lambda x: x[0])
            for _, r in scored:
                try:
                    s = r.ConvertToStableRepresentation(doc)
                    if s and s not in seen:
                        seen.add(s)
                        stable_list.append(s)
                except Exception:
                    pass
    except Exception:
        pass

    if bottom_face is not None and bottom_face.Reference is not None:
        try:
            s = bottom_face.Reference.ConvertToStableRepresentation(doc)
            if s and s not in seen:
                seen.add(s)
                stable_list.append(s)
        except Exception:
            pass

    return stable_list


def _measure_ref_distance_to_plane(rp_ref, target_ref, dim_line):
    """Do khoang cach giua ReferencePlane va duong Hatch bang SubTransaction an toan."""
    val = None
    st = SubTransaction(doc)
    try:
        st.Start()
        ra = ReferenceArray()
        ra.Append(rp_ref)
        ra.Append(target_ref)
        d = doc.Create.NewDimension(active_view, dim_line, ra)
        if d is not None:
            doc.Regenerate()
            if d.Value is not None:
                val = float(d.Value)
    except Exception:
        val = None
    finally:
        try:
            if st.HasStarted() and not st.HasEnded():
                st.RollBack()
        except Exception:
            pass
    return val


def _residual_mod_spacing(dist_val, spacing_ft):
    """Khoang cach du toi duong luoi hatch gan nhat (tinh theo chu ky spacing_ft)."""
    if spacing_ft is None or spacing_ft <= 1e-5:
        return abs(dist_val)
    rem = abs(dist_val) % spacing_ft
    return min(rem, spacing_ft - rem)


def _shortest_signed_shift(signed_delta_to_center, spacing_ft):
    """
    Tinh do dich chuyen ngan nhat theo chu ky spacing_ft (|shift| <= spacing_ft / 2)
    de mot duong hatch trong luoi di qua dung center_pt.
    """
    if spacing_ft is None or spacing_ft <= 1e-5:
        return signed_delta_to_center
    rem = signed_delta_to_center % spacing_ft
    if rem > 0.5 * spacing_ft:
        rem -= spacing_ft
    return rem


def _shift_single_hatch_ref_to_center(
    stable_face, idx, axis_dir, measure_dir, center_pt, anchor_rp_ref, dim_line, spacing_ft
):
    """
    Dich chuyen luoi hatch '{stable_face}/{idx}' sao cho co 1 duong hatch trung khit center_pt.
    Su dung chu ky spacing_ft de chi dich doan ngan nhat (<= spacing/2) va bo qua ngay neu da khop.
    Tra ve (is_aligned_at_center, was_moved).
    """
    tol_aligned = mm_to_feet(0.3)
    hatch_str = "{}/{}".format(stable_face, idx)

    try:
        h_ref = Reference.ParseFromStableRepresentation(doc, hatch_str)
    except Exception:
        return False, False
    if h_ref is None:
        return False, False

    init_dist = _measure_ref_distance_to_plane(anchor_rp_ref, h_ref, dim_line)
    if init_dist is None:
        return False, False
    if _residual_mod_spacing(init_dist, spacing_ft) <= tol_aligned:
        return True, False

    temp_ids = []
    try:
        rp_move = doc.Create.NewReferencePlane(
            center_pt - axis_dir * 2.0,
            center_pt + axis_dir * 2.0,
            XYZ.BasisZ,
            active_view,
        )
        temp_ids.append(rp_move.Id)
        doc.Regenerate()

        ra_check = ReferenceArray()
        ra_check.Append(rp_move.GetReference())
        ra_check.Append(h_ref)
        d_check = doc.Create.NewDimension(active_view, dim_line, ra_check)
        if d_check is None or d_check.Value is None:
            return False, False
        doc.Regenerate()
        v_cur = float(d_check.Value)

        # Buoc 1: Di chuyen rp_move (khi dim CHUA khoa) de xac dinh chinh xac phia (+ hay -) cua duong hatch
        # va dua rp_move nam trung khit len duong hatch.
        ElementTransformUtils.MoveElement(doc, rp_move.Id, measure_dir * v_cur)
        doc.Regenerate()

        if d_check.Value is not None and float(d_check.Value) <= mm_to_feet(0.2):
            # h_ref nam o +v_cur so voi center_pt -> can dich -v_cur (hoac modulo spacing_ft)
            raw_signed_delta = -v_cur
        else:
            ElementTransformUtils.MoveElement(doc, rp_move.Id, -measure_dir * (2.0 * v_cur))
            doc.Regenerate()
            # h_ref nam o -v_cur so voi center_pt -> can dich +v_cur
            raw_signed_delta = v_cur

        doc.Delete(d_check.Id)
        doc.Regenerate()

        opt_delta = _shortest_signed_shift(raw_signed_delta, spacing_ft)
        if abs(opt_delta) <= tol_aligned:
            return True, False
        shift_vec = measure_dir * opt_delta

        # Buoc 2 (Phuong an A): NewAlignment khi rp_move va h_ref trung khit, roi keo theo shift_vec
        aligned_ok = False
        try:
            h_ref_now = Reference.ParseFromStableRepresentation(doc, hatch_str)
            align_dim = doc.Create.NewAlignment(active_view, rp_move.GetReference(), h_ref_now)
            doc.Regenerate()
            ElementTransformUtils.MoveElement(doc, rp_move.Id, shift_vec)
            doc.Regenerate()
            if align_dim is not None and doc.GetElement(align_dim.Id) is not None:
                doc.Delete(align_dim.Id)
                doc.Regenerate()

            h_ref_after = Reference.ParseFromStableRepresentation(doc, hatch_str)
            rem_dist = _measure_ref_distance_to_plane(anchor_rp_ref, h_ref_after, dim_line)
            if rem_dist is not None and _residual_mod_spacing(rem_dist, spacing_ft) <= tol_aligned:
                aligned_ok = True
        except Exception:
            aligned_ok = False

        # Buoc 3 (Phuong an B du phong): Khoa Dimension (IsLocked = True) o khoang cach != 0 roi MoveElement
        if not aligned_ok:
            h_ref_fb = Reference.ParseFromStableRepresentation(doc, hatch_str)
            cur_d = _measure_ref_distance_to_plane(anchor_rp_ref, h_ref_fb, dim_line)
            if cur_d is not None and _residual_mod_spacing(cur_d, spacing_ft) > tol_aligned:
                fb_offset = 2.37 if abs(cur_d - 1.13) < 0.2 else 1.13
                rp_fb = doc.Create.NewReferencePlane(
                    center_pt + measure_dir * fb_offset - axis_dir * 2.0,
                    center_pt + measure_dir * fb_offset + axis_dir * 2.0,
                    XYZ.BasisZ,
                    active_view,
                )
                temp_ids.append(rp_fb.Id)
                doc.Regenerate()

                d_to_fb = _measure_ref_distance_to_plane(rp_fb.GetReference(), h_ref_fb, dim_line)
                if d_to_fb is not None and d_to_fb > mm_to_feet(0.5):
                    if abs(abs(fb_offset - cur_d) - d_to_fb) <= abs(abs(fb_offset + cur_d) - d_to_fb):
                        fb_raw_delta = -cur_d
                    else:
                        fb_raw_delta = cur_d
                    fb_shift = measure_dir * _shortest_signed_shift(fb_raw_delta, spacing_ft)

                    ra_lock = ReferenceArray()
                    ra_lock.Append(rp_fb.GetReference())
                    ra_lock.Append(h_ref_fb)
                    d_lock = doc.Create.NewDimension(active_view, dim_line, ra_lock)
                    if d_lock is not None:
                        doc.Regenerate()
                        d_lock.IsLocked = True
                        doc.Regenerate()
                        ElementTransformUtils.MoveElement(doc, rp_fb.Id, fb_shift)
                        doc.Regenerate()
                        if doc.GetElement(d_lock.Id) is not None:
                            doc.Delete(d_lock.Id)
                            doc.Regenerate()

            h_ref_final = Reference.ParseFromStableRepresentation(doc, hatch_str)
            rem2 = _measure_ref_distance_to_plane(anchor_rp_ref, h_ref_final, dim_line)
            if rem2 is not None and _residual_mod_spacing(rem2, spacing_ft) <= tol_aligned:
                aligned_ok = True

        return aligned_ok, aligned_ok
    finally:
        del_ids = List[ElementId]()
        for tid in temp_ids:
            if doc.GetElement(tid) is not None:
                del_ids.Add(tid)
        if del_ids.Count > 0:
            try:
                doc.Delete(del_ids)
                doc.Regenerate()
            except Exception:
                pass


def _align_hatch_along_one_axis(stable_faces, axis_dir, measure_dir, center_pt, spacing_ft):
    """
    Do va align duong hatch song song axis_dir ve khop voi center_pt (dich chuyen theo phuong measure_dir).
    Tra ve (is_aligned, was_moved, hatch_ref_if_at_exact_center).
    """
    dim_line = Line.CreateBound(center_pt - measure_dir * 5.0, center_pt + measure_dir * 5.0)
    anchor_rp = None
    try:
        anchor_rp = doc.Create.NewReferencePlane(
            center_pt - axis_dir * 2.0,
            center_pt + axis_dir * 2.0,
            XYZ.BasisZ,
            active_view,
        )
        doc.Regenerate()
        anchor_ref = anchor_rp.GetReference()

        for stable_face in stable_faces:
            candidates = []
            for idx in range(1, 17):
                hatch_str = "{}/{}".format(stable_face, idx)
                try:
                    cand_ref = Reference.ParseFromStableRepresentation(doc, hatch_str)
                except Exception:
                    continue
                if cand_ref is None:
                    continue
                dist_val = _measure_ref_distance_to_plane(anchor_ref, cand_ref, dim_line)
                if dist_val is not None:
                    candidates.append((idx, dist_val))

            if not candidates:
                continue

            primary_idx, _ = candidates[0]
            ok_primary, moved_primary = _shift_single_hatch_ref_to_center(
                stable_face, primary_idx, axis_dir, measure_dir, center_pt, anchor_ref, dim_line, spacing_ft
            )
            moved_any = moved_primary

            if len(candidates) > 1:
                for extra_idx, prev_dist in candidates[1:]:
                    if _residual_mod_spacing(prev_dist, spacing_ft) <= mm_to_feet(0.3):
                        continue
                    try:
                        extra_ref = Reference.ParseFromStableRepresentation(
                            doc, "{}/{}".format(stable_face, extra_idx)
                        )
                        new_dist = _measure_ref_distance_to_plane(anchor_ref, extra_ref, dim_line)
                        if new_dist is not None and abs(new_dist - prev_dist) <= mm_to_feet(0.05):
                            _, moved_extra = _shift_single_hatch_ref_to_center(
                                stable_face, extra_idx, axis_dir, measure_dir, center_pt, anchor_ref, dim_line, spacing_ft
                            )
                            if moved_extra:
                                moved_any = True
                    except Exception:
                        continue

            if ok_primary:
                exact_ref = None
                try:
                    cand_final = Reference.ParseFromStableRepresentation(
                        doc, "{}/{}".format(stable_face, primary_idx)
                    )
                    d_final = _measure_ref_distance_to_plane(anchor_ref, cand_final, dim_line)
                    if d_final is not None and d_final <= mm_to_feet(0.3):
                        exact_ref = cand_final
                except Exception:
                    exact_ref = None
                return True, moved_any, exact_ref

        return False, False, None
    finally:
        if anchor_rp is not None and doc.GetElement(anchor_rp.Id) is not None:
            try:
                doc.Delete(anchor_rp.Id)
                doc.Regenerate()
            except Exception:
                pass


def align_ceiling_hatch_to_center(ceiling, bottom_face, center_pt, right_dir, up_dir):
    """
    Align line hatch pattern trong material cua tran khop voi tam family 4方向 theo 2 huong ngang va doc.
    Tra ve (aligned_ready, moved_any, exact_vert_hatch_ref, exact_horiz_hatch_ref).
    """
    has_model, spacing_u, spacing_v = get_face_model_crosshatch_spacings(ceiling, bottom_face, right_dir, up_dir)
    if not has_model:
        return False, False, None, None

    stable_faces = _get_bottom_face_stable_strings(ceiling, bottom_face)
    if not stable_faces:
        return False, False, None, None

    # 1. Align duong hatch DOC (chay theo up_dir, dich ngang theo right_dir, chu ky spacing_u)
    ok_v, moved_v, vert_hatch_ref = _align_hatch_along_one_axis(
        stable_faces, up_dir, right_dir, center_pt, spacing_u
    )

    # 2. Align duong hatch NGANG (chay theo right_dir, dich doc theo up_dir, chu ky spacing_v)
    ok_h, moved_h, horiz_hatch_ref = _align_hatch_along_one_axis(
        stable_faces, right_dir, up_dir, center_pt, spacing_v
    )

    return (ok_v or ok_h), (moved_v or moved_h), vert_hatch_ref, horiz_hatch_ref


# ---------------------------------------------------------------------------
# 5. Trich xuat Side Face bien tran, Reference Family 4方向 & Tao chuoi Dim
# ---------------------------------------------------------------------------

def _collect_vertical_side_face_candidates(solid, right_dir, up_dir):
    """
    Trich xuat cac mat dung (Side PlanarFace - REFERENCE_TYPE_SURFACE) cua Solid Ceiling,
    khop 100% voi chuan Dim mau cua Revit UI (Ref[0]/Ref[2] deu la Side SURFACE cua Ceiling).
    """
    vert_items = []
    horiz_items = []
    if solid is None:
        return vert_items, horiz_items

    min_span = mm_to_feet(5.0)
    for face in solid.Faces:
        if not isinstance(face, PlanarFace) or face.Reference is None:
            continue
        normal = face.FaceNormal
        if abs(normal.Z) > 0.05:
            continue

        pts_u = []
        pts_v = []
        try:
            for loop in face.EdgeLoops:
                for edge in loop:
                    for pt in edge.Tessellate():
                        pts_u.append(pt.DotProduct(right_dir))
                        pts_v.append(pt.DotProduct(up_dir))
        except Exception:
            continue
        if not pts_u:
            continue

        u_min, u_max = min(pts_u), max(pts_u)
        v_min, v_max = min(pts_v), max(pts_v)

        # Mat dung phap tuyen song song right_dir -> bien Trai hoac Phai (dung cho Dim ngang)
        if abs(normal.DotProduct(right_dir)) > 0.99 and (v_max - v_min) > min_span:
            vert_items.append({
                "ref": face.Reference,
                "u": 0.5 * (u_min + u_max),
                "v_min": v_min,
                "v_max": v_max,
            })
        # Mat dung phap tuyen song song up_dir -> bien Duoi hoac Tren (dung cho Dim doc)
        elif abs(normal.DotProduct(up_dir)) > 0.99 and (u_max - u_min) > min_span:
            horiz_items.append({
                "ref": face.Reference,
                "v": 0.5 * (v_min + v_max),
                "u_min": u_min,
                "u_max": u_max,
            })

    return vert_items, horiz_items


def _collect_bottom_edge_candidates(bottom_face, right_dir, up_dir):
    """Du phong: trich xuat canh bien tu EdgeLoops mat day neu Ceiling khong co mat dung Side Face."""
    vert_items = []
    horiz_items = []
    if bottom_face is None:
        return vert_items, horiz_items

    angle_tol = 1e-3
    min_len = mm_to_feet(5.0)
    for loop in bottom_face.EdgeLoops:
        for edge in loop:
            if not edge.Reference:
                continue
            try:
                curve = edge.AsCurve()
            except Exception:
                curve = None
            if not isinstance(curve, Line):
                continue
            p0 = curve.GetEndPoint(0)
            p1 = curve.GetEndPoint(1)
            if p0.DistanceTo(p1) <= min_len:
                continue

            dir_vec = curve.Direction
            u0, u1 = p0.DotProduct(right_dir), p1.DotProduct(right_dir)
            v0, v1 = p0.DotProduct(up_dir), p1.DotProduct(up_dir)
            u_min, u_max = min(u0, u1), max(u0, u1)
            v_min, v_max = min(v0, v1), max(v0, v1)

            if abs(dir_vec.DotProduct(right_dir)) <= angle_tol and abs(dir_vec.DotProduct(up_dir)) > 0.99:
                vert_items.append({
                    "ref": edge.Reference,
                    "u": 0.5 * (u_min + u_max),
                    "v_min": v_min,
                    "v_max": v_max,
                })
            elif abs(dir_vec.DotProduct(up_dir)) <= angle_tol and abs(dir_vec.DotProduct(right_dir)) > 0.99:
                horiz_items.append({
                    "ref": edge.Reference,
                    "v": 0.5 * (v_min + v_max),
                    "u_min": u_min,
                    "u_max": u_max,
                })

    return vert_items, horiz_items


def _select_four_sides_from_items(vert_items, horiz_items, center_u, center_v, best_rect):
    rect_u0, rect_u1, rect_v0, rect_v1 = best_rect
    span_tol = mm_to_feet(1.0)
    min_side_dist = mm_to_feet(5.0)
    res = {"left": None, "right": None, "up": None, "down": None}

    # Tim mep Trai & Phai cat truc tiep tia ngang qua center_v
    best_left_d = float("inf")
    best_right_d = float("inf")
    for ve in vert_items:
        if (ve["v_min"] - span_tol) <= center_v <= (ve["v_max"] + span_tol):
            if ve["u"] < center_u - min_side_dist:
                d = center_u - ve["u"]
                if d < best_left_d:
                    best_left_d = d
                    res["left"] = (ve["ref"], ve["u"])
            elif ve["u"] > center_u + min_side_dist:
                d = ve["u"] - center_u
                if d < best_right_d:
                    best_right_d = d
                    res["right"] = (ve["ref"], ve["u"])

    # Fallback theo bien best_rect neu tai dung center_v bi vat/khuyet
    if res["left"] is None:
        cands = []
        for ve in vert_items:
            ov = min(ve["v_max"], rect_v1) - max(ve["v_min"], rect_v0)
            if ov > span_tol and ve["u"] < center_u - min_side_dist:
                cands.append((abs(ve["u"] - rect_u0), -ov, ve))
        if cands:
            cands.sort(key=lambda x: (round(x[0], 4), x[1]))
            res["left"] = (cands[0][2]["ref"], cands[0][2]["u"])

    if res["right"] is None:
        cands = []
        for ve in vert_items:
            ov = min(ve["v_max"], rect_v1) - max(ve["v_min"], rect_v0)
            if ov > span_tol and ve["u"] > center_u + min_side_dist:
                cands.append((abs(ve["u"] - rect_u1), -ov, ve))
        if cands:
            cands.sort(key=lambda x: (round(x[0], 4), x[1]))
            res["right"] = (cands[0][2]["ref"], cands[0][2]["u"])

    # Tim mep Duoi & Tren cat truc tiep tia doc qua center_u
    best_down_d = float("inf")
    best_up_d = float("inf")
    for he in horiz_items:
        if (he["u_min"] - span_tol) <= center_u <= (he["u_max"] + span_tol):
            if he["v"] < center_v - min_side_dist:
                d = center_v - he["v"]
                if d < best_down_d:
                    best_down_d = d
                    res["down"] = (he["ref"], he["v"])
            elif he["v"] > center_v + min_side_dist:
                d = he["v"] - center_v
                if d < best_up_d:
                    best_up_d = d
                    res["up"] = (he["ref"], he["v"])

    if res["down"] is None:
        cands = []
        for he in horiz_items:
            ov = min(he["u_max"], rect_u1) - max(he["u_min"], rect_u0)
            if ov > span_tol and he["v"] < center_v - min_side_dist:
                cands.append((abs(he["v"] - rect_v0), -ov, he))
        if cands:
            cands.sort(key=lambda x: (round(x[0], 4), x[1]))
            res["down"] = (cands[0][2]["ref"], cands[0][2]["v"])

    if res["up"] is None:
        cands = []
        for he in horiz_items:
            ov = min(he["u_max"], rect_u1) - max(he["u_min"], rect_u0)
            if ov > span_tol and he["v"] > center_v + min_side_dist:
                cands.append((abs(he["v"] - rect_v1), -ov, he))
        if cands:
            cands.sort(key=lambda x: (round(x[0], 4), x[1]))
            res["up"] = (cands[0][2]["ref"], cands[0][2]["v"])

    return res


def find_boundary_references(solid, bottom_face, center_u, center_v, best_rect, right_dir, up_dir):
    """
    Tim Reference cho 4 mep bien (Trai, Phai, Duoi, Tren).
    Tra ve (face_sides_dict, edge_sides_dict) de uu tien Side PlanarFace SURFACE va du phong Edge.
    """
    f_vert, f_horiz = _collect_vertical_side_face_candidates(solid, right_dir, up_dir)
    e_vert, e_horiz = _collect_bottom_edge_candidates(bottom_face, right_dir, up_dir)

    face_res = _select_four_sides_from_items(f_vert, f_horiz, center_u, center_v, best_rect)
    edge_res = _select_four_sides_from_items(e_vert, e_horiz, center_u, center_v, best_rect)

    # Bo sung ben nao thieu trong face_res bang edge_res
    for k in ("left", "right", "down", "up"):
        if face_res[k] is None and edge_res[k] is not None:
            face_res[k] = edge_res[k]

    return face_res, edge_res


def get_family_center_candidate_refs(fam_inst):
    """
    Lay tat ca Reference tam ben trong FamilyInstance 4方向 (uu tien WeakReference / CenterLeftRight / CenterFrontBack).
    Trong mau thuc te, d注釈_記号_図面_天井割付 (4方向) co 2 WeakReference (:9:SURFACE va :10:SURFACE) bat Dim truc tiep duoc!
    """
    if fam_inst is None:
        return []
    refs_out = []
    seen = set()
    ref_types = (
        FamilyInstanceReferenceType.WeakReference,
        FamilyInstanceReferenceType.CenterLeftRight,
        FamilyInstanceReferenceType.CenterFrontBack,
        FamilyInstanceReferenceType.StrongReference,
    )
    for rt in ref_types:
        try:
            rlist = fam_inst.GetReferences(rt)
        except Exception:
            rlist = None
        if not rlist:
            continue
        for r in rlist:
            if r is None:
                continue
            try:
                rep = r.ConvertToStableRepresentation(doc)
            except Exception:
                rep = None
            if rep and rep in seen:
                continue
            if rep:
                seen.add(rep)
            refs_out.append(r)
    return refs_out


def _get_invisible_line_style():
    """Lay GraphicsStyle <Invisible lines> cua Revit lam du phong khi Family & Hatch deu khong co Reference."""
    try:
        inv_cat = doc.Settings.Categories.get_Item(BuiltInCategory.OST_InvisibleLines)
        if inv_cat is not None:
            return inv_cat.GetGraphicsStyle(GraphicsStyleType.Projection)
    except Exception:
        pass
    return None


def _create_invisible_axis_curve_ref(center_pt, axis_dir, inv_style):
    """Tao DetailCurve ngan vo hinh (<Invisible lines>) qua center_pt lam Reference du phong."""
    half_len = max(mm_to_feet(2.5), doc.Application.ShortCurveTolerance * 1.5)
    seg = Line.CreateBound(center_pt - axis_dir * half_len, center_pt + axis_dir * half_len)
    dcurve = doc.Create.NewDetailCurve(active_view, seg)
    if inv_style is not None:
        try:
            dcurve.LineStyle = inv_style
        except Exception:
            pass
    doc.Regenerate()
    return dcurve.GeometryCurve.Reference, dcurve.Id


def _verify_created_dim_matches_center(dim, axis_dir, center_coord, expected_count):
    """Kiem tra Dimension vua tao co du so doan va chan giong di dung qua center_coord khong."""
    if dim is None:
        return False, u"dim is None"
    seg_cnt = dim.Segments.Size if (dim.Segments is not None) else 0
    if expected_count >= 3 and seg_cnt < 2:
        return False, u"seg_cnt={} < 2 (Value={})".format(seg_cnt, dim.Value)
    witness_coords = _extract_dim_witness_coords(dim, axis_dir)
    if not witness_coords:
        # Trong mot so truong hop truoc Commit, seg.Origin co the chua tinh; neu du 2 segments thi van hop le
        if expected_count >= 3 and seg_cnt >= 2:
            return True, u"ok(seg_cnt={})".format(seg_cnt)
        if expected_count == 2 and dim.Value is not None and float(dim.Value) > mm_to_feet(1.0):
            return True, u"ok(single_val={:.1f}mm)".format(feet_to_mm(dim.Value))
        return False, u"no witness_coords"
    tol = mm_to_feet(5.0)
    min_err = min(abs(w - center_coord) for w in witness_coords)
    if min_err <= tol:
        return True, u"ok(err={:.2f}mm)".format(feet_to_mm(min_err))
    return False, u"center_err={:.1f}mm witnesses=[{}] vs center={:.1f}mm".format(
        feet_to_mm(min_err),
        u", ".join(u"{:.1f}".format(feet_to_mm(w)) for w in witness_coords),
        feet_to_mm(center_coord),
    )


def _get_dim_text_band_paper_mm(dim_type):
    """
    Doc chieu cao chu (TEXT_SIZE) va khoang ho chu den duong dim (TEXT_DIST_TO_LINE)
    tinh bang mm tren kho giay tu DimensionType de dam bao chu so Dim khong de len Family 4方向.
    """
    text_h_mm = 2.0
    text_off_mm = 0.8
    target_dt = dim_type
    if target_dt is None:
        try:
            default_id = doc.GetDefaultElementTypeId(ElementTypeGroup.LinearDimensionType)
            if is_valid_id(default_id):
                target_dt = doc.GetElement(default_id)
        except Exception:
            target_dt = None

    if target_dt is not None:
        try:
            p_size = target_dt.get_Parameter(BuiltInParameter.TEXT_SIZE)
            if p_size and p_size.HasValue:
                val = feet_to_mm(p_size.AsDouble())
                if val > 0.3:
                    text_h_mm = val
        except Exception:
            pass
        try:
            p_off = target_dt.get_Parameter(BuiltInParameter.TEXT_DIST_TO_LINE)
            if p_off and p_off.HasValue:
                val = feet_to_mm(p_off.AsDouble())
                if val >= 0.0:
                    text_off_mm = val
        except Exception:
            pass

    return text_h_mm + text_off_mm


def _compute_symbol_dim_offsets(fam_inst, center_u, center_v, dim_type, right_dir, up_dir, view_scale):
    """
    Tinh khoang lech dat duong Dim theo dung ti le ban ve (view.Scale) sao cho
    ca duong Dim lan chu so Dim KHONG BAO GIO dung vao Family 4方向 o moi ti le (1:50, 1:100, 1:200...):
    - Doc truc tiep ban kinh thuc te cua 4方向 trong active_view (half_sym_right, half_sym_down).
    - Cong them be day vung chu so Dim (TEXT_SIZE + TEXT_DIST_TO_LINE) nam phia tren Dim ngang / ben trai Dim doc.
    - Cong them khoang ho an toan 1.5 mm tren kho giay (tuong duong ~3.0mm lop dim khi tinh tu bien ky hieu).
    """
    text_band_paper_mm = _get_dim_text_band_paper_mm(dim_type)
    # Khoang ho an toan (mm tren kho giay) giua chu so Dim va dau mui ten cua Family 4方向
    safety_gap_paper_mm = 1.5
    clearance_ft = mm_to_feet((text_band_paper_mm + safety_gap_paper_mm) * view_scale)

    # Ban kinh mac dinh cua ky hieu 4方向 la ~2.5 mm tren kho giay neu khong doc duoc BBox
    half_sym_right = mm_to_feet(2.5 * view_scale)
    half_sym_down = mm_to_feet(2.5 * view_scale)

    if fam_inst is not None:
        try:
            bb = fam_inst.get_BoundingBox(active_view)
            if bb is not None:
                corners = (
                    XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z),
                    XYZ(bb.Max.X, bb.Min.Y, bb.Min.Z),
                    XYZ(bb.Max.X, bb.Max.Y, bb.Min.Z),
                    XYZ(bb.Min.X, bb.Max.Y, bb.Min.Z),
                )
                us = [pt.DotProduct(right_dir) for pt in corners]
                vs = [pt.DotProduct(up_dir) for pt in corners]
                half_sym_right = max(half_sym_right, max(us) - center_u)
                half_sym_down = max(half_sym_down, center_v - min(vs))
        except Exception:
            pass

    # Dam bao toi thieu cach tam 4方向 >= ban kinh ky hieu + vung chu so Dim + khoang ho an toan
    min_layer_ft = mm_to_feet(3.0 * view_scale)
    offset_down = max(half_sym_down + clearance_ft, half_sym_down + min_layer_ft)
    offset_right = max(half_sym_right + clearance_ft, half_sym_right + min_layer_ft)

    return offset_down, offset_right


def _create_dimension_element(dim_line, ref_array, dim_type):
    if dim_type is not None:
        return doc.Create.NewDimension(active_view, dim_line, ref_array, dim_type)
    return doc.Create.NewDimension(active_view, dim_line, ref_array)


def _try_create_dim_in_subtx(dim_line, ref_array, dim_type, axis_dir, center_coord, expected_count):
    """
    Thu tao Dimension trong mot SubTransaction rieng de neu sai huong Reference (VD :9 vs :10)
    thi RollBack sach se, KHONG lam anh huong toi Transaction cha.
    Tra ve (dim_or_None, reason_text).
    """
    st = SubTransaction(doc)
    try:
        st.Start()
        dim = _create_dimension_element(dim_line, ref_array, dim_type)
        doc.Regenerate()
        ok, msg = _verify_created_dim_matches_center(dim, axis_dir, center_coord, expected_count)
        if ok:
            st.Commit()
            return dim, msg
        st.RollBack()
        return None, u"verify_fail: " + msg
    except Exception as ex:
        try:
            if st.HasStarted() and not st.HasEnded():
                st.RollBack()
        except Exception:
            pass
        return None, u"exc: " + _safe_text(ex)


def _create_chain_dim_with_fallback(
    edge_pairs_priority,
    fam_candidate_refs,
    center_pt,
    center_coord,
    dim_dir,
    center_axis_dir,
    dim_line_p1,
    dim_line_p2,
    dim_type,
    inv_style,
    debug_notes=None,
):
    """
    Tao Dimension chuoi [edge_a, center_ref, edge_b] (hoac 2 diem neu 1 phia la canh vat/cong).
    - Thu lan luot bo Reference bien uu tien (Side PlanarFace SURFACE truoc, roi Edge du phong).
    - Moi bo bien thu bat truc tiep vao WeakReference cua Family 4方向 trong SubTransaction an toan.
    - Cuoi cung du phong DetailCurve <Invisible lines> tai center_pt.
    """
    dim_line = Line.CreateBound(dim_line_p1, dim_line_p2)

    def _build_ra(ea, c_ref, eb):
        ra = ReferenceArray()
        if ea is not None:
            ra.Append(ea[0])
        ra.Append(c_ref)
        if eb is not None:
            ra.Append(eb[0])
        return ra

    # Uu tien 1: Bat truc tiep Reference tam cua FamilyInstance 4方向
    for pair_label, edge_a, edge_b in edge_pairs_priority:
        if edge_a is None and edge_b is None:
            continue
        expected_cnt = (1 if edge_a is not None else 0) + 1 + (1 if edge_b is not None else 0)
        for r_idx, fam_ref in enumerate(fam_candidate_refs):
            dim, msg = _try_create_dim_in_subtx(
                dim_line, _build_ra(edge_a, fam_ref, edge_b), dim_type, dim_dir, center_coord, expected_cnt
            )
            if debug_notes is not None:
                debug_notes.append(u"    try({}+fam[{}]): {}".format(pair_label, r_idx, msg))
            if dim is not None:
                return dim

    # Uu tien 2 (Du phong): DetailCurve <Invisible lines> co dinh tai center_pt
    for pair_label, edge_a, edge_b in edge_pairs_priority:
        if edge_a is None and edge_b is None:
            continue
        expected_cnt = (1 if edge_a is not None else 0) + 1 + (1 if edge_b is not None else 0)
        st = SubTransaction(doc)
        try:
            st.Start()
            inv_ref, _ = _create_invisible_axis_curve_ref(center_pt, center_axis_dir, inv_style)
            dim = _create_dimension_element(dim_line, _build_ra(edge_a, inv_ref, edge_b), dim_type)
            doc.Regenerate()
            ok, msg = _verify_created_dim_matches_center(dim, dim_dir, center_coord, expected_cnt)
            if debug_notes is not None:
                debug_notes.append(u"    try({}+invCurve): {}".format(pair_label, msg))
            if ok and dim is not None:
                st.Commit()
                return dim
            st.RollBack()
        except Exception as ex:
            try:
                if st.HasStarted() and not st.HasEnded():
                    st.RollBack()
            except Exception:
                pass
            if debug_notes is not None:
                debug_notes.append(u"    try({}+invCurve): exc: {}".format(pair_label, _safe_text(ex)))

    return None


# ---------------------------------------------------------------------------
# 6. Main Entry Point
# ---------------------------------------------------------------------------

def main():
    if bool(getattr(EXEC_PARAMS, "config_mode", False)) or bool(globals().get("__shiftclick__", False)):
        report_path = os.path.join(_HERE, "inspect_tran_report.txt")
        run_inspect_meji_view(
            doc, active_view, TARGET_FAMILY_NAME, TARGET_TYPE_NAME, report_path, output=output
        )
        forms.alert(
            u"Đã xuất báo cáo phân tích view mẫu '{}'!\nFile: {}".format(
                _safe_text(active_view.Name), report_path
            )
        )
        return

    if active_view.ViewType != ViewType.CeilingPlan:
        forms.alert(
            u"Vui lòng mở mặt bằng trần (Reflected Ceiling Plan) trước khi chạy tool!",
            exitscript=True,
        )

    symbol = get_target_family_symbol()
    if not symbol:
        forms.alert(
            u"Không tìm thấy Family '{}' - Type '{}' trong dự án.\nVui lòng Load Family vào dự án trước!".format(
                TARGET_FAMILY_NAME, TARGET_TYPE_NAME
            ),
            exitscript=True,
        )

    ceilings = (
        FilteredElementCollector(doc, active_view.Id)
        .OfCategory(BuiltInCategory.OST_Ceilings)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    target_ceilings = [c for c in ceilings if is_90_deg_crosshatch(c)]

    if not target_ceilings:
        forms.alert(
            u"Không tìm thấy trần nào có hatch vật liệu đan nhau 90 độ trong view hiện tại!",
            exitscript=True,
        )

    right_dir = active_view.RightDirection
    up_dir = active_view.UpDirection
    view_scale = int(active_view.Scale) if (active_view.Scale and active_view.Scale > 0) else 100
    inv_style = _get_invisible_line_style()
    ext_ft = mm_to_feet(3.0 * view_scale)

    existing_symbols = collect_existing_meji_symbols_in_view(symbol.Id, right_dir, up_dir)
    existing_dims = collect_existing_linear_dims_in_view(right_dir, up_dir)
    preferred_dim_type = detect_preferred_dim_type(existing_dims, existing_symbols)
    used_sym_ids = set()

    placed_family_count = 0
    aligned_hatch_count = 0
    dim_count = 0
    skipped_count = 0
    failed_dim_count = 0
    debug_lines = [
        u"=== DEBUG LOG DIM MEJI CEILING ===",
        u"View: {} | Scale: 1:{} | Target ceilings: {} | Existing 4方向: {} | Existing visible Dims: {}".format(
            _safe_text(active_view.Name), view_scale, len(target_ceilings),
            len(existing_symbols), len(existing_dims)
        ),
    ]

    with Transaction(doc, "DIM Meji Ceiling") as t:
        t.Start()

        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()

        for ceiling in target_ceilings:
            ceil_id_val = get_id_val(ceiling.Id)
            geom_info = analyze_ceiling_geometry(ceiling, right_dir, up_dir)
            if not geom_info:
                msg = u"- Bỏ qua trần ID `{}`: không trích xuất được mặt đáy hoặc hình chữ nhật nội tiếp.".format(
                    ceil_id_val
                )
                debug_lines.append(msg)
                output.print_md(msg)
                continue

            solid = geom_info["solid"]
            bottom_face = geom_info["bottom_face"]
            best_rect = geom_info["best_rect"]
            bbox_uv = geom_info["bbox_uv"]

            # Kiem tra tran da co san Family 4方向 chua
            existing_sym = find_existing_symbol_for_ceiling(geom_info, existing_symbols, used_sym_ids)
            if existing_sym is not None:
                center_u = existing_sym["u"]
                center_v = existing_sym["v"]
                center_pt = existing_sym["pt"]
                fam_inst = existing_sym["elem"]
                sym_id_val = existing_sym["id_val"]
            else:
                center_u = geom_info["center_u"]
                center_v = geom_info["center_v"]
                center_pt = geom_info["center_pt"]
                fam_inst = None
                sym_id_val = -1

            has_horiz_dim, has_vert_dim = check_existing_dims_for_ceiling(
                ceil_id_val, sym_id_val, center_u, center_v, bbox_uv, existing_dims, view_scale
            )
            debug_lines.append(
                u"\n[Ceiling ID={}] center=({:.1f}, {:.1f})mm | existing_sym={} | hasH={} | hasV={}".format(
                    ceil_id_val, feet_to_mm(center_u), feet_to_mm(center_v),
                    sym_id_val, has_horiz_dim, has_vert_dim
                )
            )

            # Neu tran da co Family 4方向 VA da dim du ca 2 phuong -> khong dat lai va khong dim lai
            if existing_sym is not None and has_horiz_dim and has_vert_dim:
                _, moved_ok, _, _ = align_ceiling_hatch_to_center(
                    ceiling, bottom_face, center_pt, right_dir, up_dir
                )
                if moved_ok:
                    aligned_hatch_count += 1
                skipped_count += 1
                debug_lines.append(u"  -> SKIPPED (da co 4方向 & du Dim) | hatch_moved={}".format(moved_ok))
                continue

            # Dat moi Family 4方向 neu tran chua co
            if fam_inst is None:
                fam_inst = doc.Create.NewFamilyInstance(center_pt, symbol, active_view)
                doc.Regenerate()
                placed_family_count += 1

            # Lay Reference Family & Reference bien tran TUOI TRUOC khi Align Hatch (tranh stale geometry!)
            fam_cand_refs = get_family_center_candidate_refs(fam_inst)
            face_edges, edge_edges = find_boundary_references(
                solid, bottom_face, center_u, center_v, best_rect, right_dir, up_dir
            )
            offset_down, offset_right = _compute_symbol_dim_offsets(
                fam_inst, center_u, center_v, preferred_dim_type, right_dir, up_dir, view_scale
            )
            debug_lines.append(
                u"  fam_refs={} | sides(L={}, R={}, D={}, U={}) | offDown={:.1f}mm offRight={:.1f}mm".format(
                    len(fam_cand_refs),
                    u"{:.1f}".format(feet_to_mm(face_edges["left"][1])) if face_edges["left"] else u"None",
                    u"{:.1f}".format(feet_to_mm(face_edges["right"][1])) if face_edges["right"] else u"None",
                    u"{:.1f}".format(feet_to_mm(face_edges["down"][1])) if face_edges["down"] else u"None",
                    u"{:.1f}".format(feet_to_mm(face_edges["up"][1])) if face_edges["up"] else u"None",
                    feet_to_mm(offset_down),
                    feet_to_mm(offset_right),
                )
            )

            # 1. Chuoi Dim ngang (Mep trai <-> Tam 4方向 <-> Mep phai), dat lech ve phia DUOI tam
            if not has_horiz_dim and (face_edges["left"] is not None or face_edges["right"] is not None):
                try:
                    u_start = (face_edges["left"][1] if face_edges["left"] is not None else center_u) - ext_ft
                    u_end = (face_edges["right"][1] if face_edges["right"] is not None else center_u) + ext_ft
                    v_dim_horiz = center_v - offset_down
                    p1_h = uv_to_view_xyz(u_start, v_dim_horiz, right_dir, up_dir)
                    p2_h = uv_to_view_xyz(u_end, v_dim_horiz, right_dir, up_dir)

                    h_notes = []
                    h_pairs = [
                        (u"SideFace", face_edges["left"], face_edges["right"]),
                        (u"BottomEdge", edge_edges["left"], edge_edges["right"]),
                    ]
                    dim_h = _create_chain_dim_with_fallback(
                        h_pairs,
                        fam_cand_refs,
                        center_pt,
                        center_u,
                        right_dir,
                        up_dir,
                        p1_h,
                        p2_h,
                        preferred_dim_type,
                        inv_style,
                        debug_notes=h_notes,
                    )
                    if dim_h is not None:
                        dim_count += 1
                        debug_lines.append(u"  H-Dim OK (ID={})".format(get_id_val(dim_h.Id)))
                    else:
                        failed_dim_count += 1
                        debug_lines.append(u"  H-Dim FAILED:")
                        debug_lines.extend(h_notes)
                except Exception as ex:
                    failed_dim_count += 1
                    err_txt = u"  H-Dim EXC: {}".format(_safe_text(ex))
                    debug_lines.append(err_txt)
                    output.print_md(u"- Lỗi Dim ngang trần ID `{}`: {}".format(ceil_id_val, _safe_text(ex)))

            # 2. Chuoi Dim doc (Mep duoi <-> Tam 4方向 <-> Mep tren), dat lech ve phia PHAI tam
            if not has_vert_dim and (face_edges["down"] is not None or face_edges["up"] is not None):
                try:
                    v_start = (face_edges["down"][1] if face_edges["down"] is not None else center_v) - ext_ft
                    v_end = (face_edges["up"][1] if face_edges["up"] is not None else center_v) + ext_ft
                    u_dim_vert = center_u + offset_right
                    p1_v = uv_to_view_xyz(u_dim_vert, v_start, right_dir, up_dir)
                    p2_v = uv_to_view_xyz(u_dim_vert, v_end, right_dir, up_dir)

                    v_notes = []
                    v_pairs = [
                        (u"SideFace", face_edges["down"], face_edges["up"]),
                        (u"BottomEdge", edge_edges["down"], edge_edges["up"]),
                    ]
                    dim_v = _create_chain_dim_with_fallback(
                        v_pairs,
                        fam_cand_refs,
                        center_pt,
                        center_v,
                        up_dir,
                        right_dir,
                        p1_v,
                        p2_v,
                        preferred_dim_type,
                        inv_style,
                        debug_notes=v_notes,
                    )
                    if dim_v is not None:
                        dim_count += 1
                        debug_lines.append(u"  V-Dim OK (ID={})".format(get_id_val(dim_v.Id)))
                    else:
                        failed_dim_count += 1
                        debug_lines.append(u"  V-Dim FAILED:")
                        debug_lines.extend(v_notes)
                except Exception as ex:
                    failed_dim_count += 1
                    err_txt = u"  V-Dim EXC: {}".format(_safe_text(ex))
                    debug_lines.append(err_txt)
                    output.print_md(u"- Lỗi Dim dọc trần ID `{}`: {}".format(ceil_id_val, _safe_text(ex)))

            # 3. Align line hatch pattern cua vat lieu tran khop voi tam Family 4方向 (thuc hien SAU khi tao Dim)
            aligned_ok, moved_ok, _, _ = align_ceiling_hatch_to_center(
                ceiling, bottom_face, center_pt, right_dir, up_dir
            )
            if moved_ok:
                aligned_hatch_count += 1
            debug_lines.append(u"  HatchAlign: ready={} moved={}".format(aligned_ok, moved_ok))

        t.Commit()

    # Luu debug log de kiem tra nhanh neu co loi
    log_path = os.path.join(_HERE, "debug_dim_log.txt")
    try:
        with codecs.open(log_path, "w", encoding="utf-8") as fp:
            fp.write(u"\n".join(debug_lines))
    except Exception:
        pass

    if failed_dim_count > 0:
        output.print_md(u"### Có {} đường Dim chưa tạo được (chi tiết trong `{}`)".format(failed_dim_count, log_path))
        output.print_md(u"```text\n" + u"\n".join(debug_lines) + u"\n```")

    forms.alert(
        u"Hoàn tất!\n"
        u"- Đặt mới Family 4方向: {} trần\n"
        u"- Đã Align Hatch vật liệu: {} trần\n"
        u"- Đã tạo mới chuỗi Dim: {} đường\n"
        u"- Chưa tạo được Dim: {} đường\n"
        u"- Bỏ qua trần đã có Family & Dim: {} trần".format(
            placed_family_count,
            aligned_hatch_count,
            dim_count,
            failed_dim_count,
            skipped_count,
        )
    )


if __name__ == "__main__":
    main()
