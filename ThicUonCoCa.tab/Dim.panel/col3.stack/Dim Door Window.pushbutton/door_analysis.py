# -*- coding: utf-8 -*-
"""Door, Window, Curtain Wall, Mullion, Grid & Wall Core analysis for Auto Dim Door/Window (Revit 2024)."""
from __future__ import division, print_function

import math
import re
from pyrevit import DB

from revit_compat import (
    feet_to_mm,
    get_element_name,
    get_id_val,
    is_category,
    mm_to_feet,
)
from geom_utils import (
    PARALLEL_TOL,
    VERTICAL_Z_TOL,
    get_wall_line_info,
    normalize_xy,
)


# ---------------------------------------------------------------------------
# Basic 2D projection & interval helpers
# ---------------------------------------------------------------------------

def get_orientation_frame(dir_vec):
    """Return canonical (orient_key, u_vec, v_vec) in XY plane for a unit direction."""
    if abs(dir_vec.X) >= 0.99:
        return ('H', DB.XYZ(1.0, 0.0, 0.0), DB.XYZ(0.0, 1.0, 0.0))
    if abs(dir_vec.Y) >= 0.99:
        return ('V', DB.XYZ(0.0, 1.0, 0.0), DB.XYZ(1.0, 0.0, 0.0))

    u = normalize_xy(dir_vec)
    if u.X < -1e-6 or (abs(u.X) <= 1e-6 and u.Y < 0.0):
        u = u.Negate()

    angle_deg = math.degrees(math.atan2(u.Y, u.X)) % 180.0
    bucket = int(round(angle_deg / 2.0) * 2) % 180
    if bucket == 0:
        return ('H', DB.XYZ(1.0, 0.0, 0.0), DB.XYZ(0.0, 1.0, 0.0))
    if bucket == 90:
        return ('V', DB.XYZ(0.0, 1.0, 0.0), DB.XYZ(1.0, 0.0, 0.0))

    rad = math.radians(bucket)
    u_canon = DB.XYZ(math.cos(rad), math.sin(rad), 0.0)
    v_canon = DB.XYZ(-u_canon.Y, u_canon.X, 0.0)
    return ('A_{}'.format(bucket), u_canon, v_canon)


def proj_u(pt, u_vec):
    return pt.X * u_vec.X + pt.Y * u_vec.Y


def proj_v(pt, v_vec):
    return pt.X * v_vec.X + pt.Y * v_vec.Y


def uv_to_xyz(u_val, v_val, u_vec, v_vec, z_elev):
    return DB.XYZ(
        u_val * u_vec.X + v_val * v_vec.X,
        u_val * u_vec.Y + v_val * v_vec.Y,
        z_elev,
    )


def interval_overlap(a0, a1, b0, b1):
    lo = max(min(a0, a1), min(b0, b1))
    hi = min(max(a0, a1), max(b0, b1))
    return max(0.0, hi - lo)


def _union_overlap_length(u0, u1, intervals):
    lo_t = min(u0, u1)
    hi_t = max(u0, u1)
    if hi_t - lo_t <= 1e-9 or not intervals:
        return 0.0
    clipped = []
    for a, b in intervals:
        ca = max(lo_t, min(a, b))
        cb = min(hi_t, max(a, b))
        if cb > ca:
            clipped.append((ca, cb))
    if not clipped:
        return 0.0
    clipped.sort(key=lambda x: x[0])
    total = 0.0
    cur_a, cur_b = clipped[0]
    for a, b in clipped[1:]:
        if a <= cur_b:
            if b > cur_b:
                cur_b = b
        else:
            total += cur_b - cur_a
            cur_a, cur_b = a, b
    total += cur_b - cur_a
    return total


def bbox_uv_bounds(bbox, u_vec, v_vec):
    xmin, ymin, xmax, ymax = bbox
    u_vals = []
    v_vals = []
    for x, y in ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)):
        u_vals.append(x * u_vec.X + y * u_vec.Y)
        v_vals.append(x * v_vec.X + y * v_vec.Y)
    return (min(u_vals), max(u_vals), min(v_vals), max(v_vals))


def _point_to_segment_dist_2d(px, py, ax, ay, bx, by):
    abx = bx - ax
    aby = by - ay
    ab_sq = abx * abx + aby * aby
    if ab_sq < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * abx + (py - ay) * aby) / ab_sq
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    cx = ax + t * abx
    cy = ay + t * aby
    return math.hypot(px - cx, py - cy)


def _point_to_bbox_dist_2d(px, py, bbox):
    xmin, ymin, xmax, ymax = bbox
    dx = 0.0
    if px < xmin:
        dx = xmin - px
    elif px > xmax:
        dx = px - xmax
    dy = 0.0
    if py < ymin:
        dy = ymin - py
    elif py > ymax:
        dy = py - ymax
    return math.hypot(dx, dy)


def _segment_to_bbox_dist_2d(ax, ay, bx, by, bbox):
    xmin, ymin, xmax, ymax = bbox
    best = _point_to_bbox_dist_2d(ax, ay, bbox)
    for i in range(1, 9):
        t = i / 8.0
        px = ax + (bx - ax) * t
        py = ay + (by - ay) * t
        d = _point_to_bbox_dist_2d(px, py, bbox)
        if d < best:
            best = d
            if best <= 1e-6:
                return 0.0
    for cx, cy in ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)):
        d = _point_to_segment_dist_2d(cx, cy, ax, ay, bx, by)
        if d < best:
            best = d
    return best


def _safe_text(val):
    if val is None:
        return u''
    try:
        return unicode(val)
    except NameError:
        return str(val)


def _get_view_cut_z(view):
    try:
        if view.GenLevel is not None:
            base_z = view.GenLevel.Elevation
            try:
                vr = view.GetViewRange()
                cut_off = vr.GetOffset(DB.PlanViewPlane.CutPlane)
                return base_z + cut_off
            except Exception:
                return base_z + mm_to_feet(1200.0)
    except Exception:
        pass
    try:
        return view.Origin.Z
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Collectors: Grids, Rooms, Columns, Walls (Basic + Curtain)
# ---------------------------------------------------------------------------

def collect_straight_grids(doc, view):
    grids = []
    elems = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfCategory(DB.BuiltInCategory.OST_Grids)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    for g in elems:
        try:
            curve = g.Curve
        except Exception:
            continue
        if not isinstance(curve, DB.Line):
            continue
        p0 = curve.GetEndPoint(0)
        p1 = curve.GetEndPoint(1)
        dir_vec = normalize_xy(p1 - p0)
        if dir_vec is None:
            continue
        orient_key, u_vec, v_vec = get_orientation_frame(dir_vec)
        u0 = proj_u(p0, u_vec)
        u1 = proj_u(p1, u_vec)
        coord_v = 0.5 * (proj_v(p0, v_vec) + proj_v(p1, v_vec))
        grids.append({
            'id_val': get_id_val(g.Id),
            'grid': g,
            'name': _safe_text(get_element_name(g)),
            'orient_key': orient_key,
            'u_vec': u_vec,
            'v_vec': v_vec,
            'coord_v': coord_v,
            'u_min': min(u0, u1),
            'u_max': max(u0, u1),
            'p0': p0,
            'p1': p1,
            'ref': DB.Reference(g),
        })
    return grids


def _point_in_ring(x, y, ring):
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        denom = (yj - yi) if abs(yj - yi) > 1e-12 else 1e-12
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / denom + xi):
            inside = not inside
        j = i
    return inside


def collect_rooms_for_view(doc, view):
    raw_rooms = list(
        DB.FilteredElementCollector(doc, view.Id)
        .OfCategory(DB.BuiltInCategory.OST_Rooms)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    if not raw_rooms:
        try:
            gen_level = view.GenLevel
        except Exception:
            gen_level = None
        if gen_level is not None:
            level_id_val = get_id_val(gen_level.Id)
            all_rooms = (
                DB.FilteredElementCollector(doc)
                .OfCategory(DB.BuiltInCategory.OST_Rooms)
                .WhereElementIsNotElementType()
                .ToElements()
            )
            for r in all_rooms:
                try:
                    if get_id_val(r.LevelId) == level_id_val:
                        raw_rooms.append(r)
                except Exception:
                    continue

    rooms = []
    b_opt = DB.SpatialElementBoundaryOptions()
    for r in raw_rooms:
        try:
            if r.Area <= 1e-6 or r.Location is None:
                continue
            loops = r.GetBoundarySegments(b_opt)
        except Exception:
            continue
        if not loops:
            continue

        rings = []
        xmin = float('inf')
        ymin = float('inf')
        xmax = float('-inf')
        ymax = float('-inf')

        for loop in loops:
            ring = []
            for seg in loop:
                try:
                    pts = seg.GetCurve().Tessellate()
                except Exception:
                    continue
                for pt in pts[:-1]:
                    px, py = pt.X, pt.Y
                    ring.append((px, py))
                    if px < xmin:
                        xmin = px
                    if py < ymin:
                        ymin = py
                    if px > xmax:
                        xmax = px
                    if py > ymax:
                        ymax = py
            if len(ring) >= 3:
                rings.append(ring)

        if rings:
            rooms.append({
                'id_val': get_id_val(r.Id),
                'room': r,
                'area': r.Area,
                'rings': rings,
                'bbox': (xmin, ymin, xmax, ymax),
            })
    return rooms


def find_room_at_xy(x, y, rooms):
    for rm in rooms:
        xmin, ymin, xmax, ymax = rm['bbox']
        if x < xmin or x > xmax or y < ymin or y > ymax:
            continue
        inside = False
        for ring in rm['rings']:
            if _point_in_ring(x, y, ring):
                inside = not inside
        if inside:
            return rm['id_val']
    return None


def collect_columns_in_view(doc, view):
    columns = []
    for bic in (DB.BuiltInCategory.OST_StructuralColumns, DB.BuiltInCategory.OST_Columns):
        elems = (
            DB.FilteredElementCollector(doc, view.Id)
            .OfCategory(bic)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        for col in elems:
            bb = None
            try:
                bb = col.get_BoundingBox(view) or col.get_BoundingBox(None)
            except Exception:
                bb = None
            if bb is None:
                continue
            xmin, xmax = min(bb.Min.X, bb.Max.X), max(bb.Min.X, bb.Max.X)
            ymin, ymax = min(bb.Min.Y, bb.Max.Y), max(bb.Min.Y, bb.Max.Y)
            if (xmax - xmin) < 1e-4 or (ymax - ymin) < 1e-4:
                continue
            columns.append({
                'id_val': get_id_val(col.Id),
                'bbox': (xmin, ymin, xmax, ymax),
            })

    cut_z = _get_view_cut_z(view)
    try:
        link_insts = (
            DB.FilteredElementCollector(doc, view.Id)
            .OfClass(DB.RevitLinkInstance)
            .ToElements()
        )
    except Exception:
        link_insts = []

    for linst in link_insts:
        try:
            ldoc = linst.GetLinkDocument()
            if ldoc is None:
                continue
            tf = linst.GetTotalTransform()
            link_id = get_id_val(linst.Id)
        except Exception:
            continue
        for bic in (DB.BuiltInCategory.OST_StructuralColumns, DB.BuiltInCategory.OST_Columns):
            try:
                lcols = (
                    DB.FilteredElementCollector(ldoc)
                    .OfCategory(bic)
                    .WhereElementIsNotElementType()
                    .ToElements()
                )
            except Exception:
                continue
            for col in lcols:
                try:
                    bb = col.get_BoundingBox(None)
                except Exception:
                    bb = None
                if bb is None:
                    continue
                xs, ys, zs = [], [], []
                for ix in (bb.Min.X, bb.Max.X):
                    for iy in (bb.Min.Y, bb.Max.Y):
                        for iz in (bb.Min.Z, bb.Max.Z):
                            pt = tf.OfPoint(DB.XYZ(ix, iy, iz))
                            xs.append(pt.X)
                            ys.append(pt.Y)
                            zs.append(pt.Z)
                if cut_z is not None:
                    if cut_z < min(zs) - mm_to_feet(300.0) or cut_z > max(zs) + mm_to_feet(300.0):
                        continue
                xmin, xmax = min(xs), max(xs)
                ymin, ymax = min(ys), max(ys)
                if (xmax - xmin) < 1e-4 or (ymax - ymin) < 1e-4:
                    continue
                columns.append({
                    'id_val': 'link_{}_{}'.format(link_id, get_id_val(col.Id)),
                    'bbox': (xmin, ymin, xmax, ymax),
                })

    return columns


def _extract_wall_side_faces_v(wall, v_vec):
    v_ext = ext_ref = v_int = int_ref = None
    for layer, is_ext in (
        (DB.ShellLayerType.Exterior, True),
        (DB.ShellLayerType.Interior, False),
    ):
        try:
            refs = DB.HostObjectUtils.GetSideFaces(wall, layer)
            if not refs or len(refs) == 0:
                continue
            ref = refs[0]
            geom_obj = wall.GetGeometryObjectFromReference(ref)
            if isinstance(geom_obj, DB.PlanarFace):
                v_val = proj_v(geom_obj.Origin, v_vec)
                if is_ext:
                    v_ext, ext_ref = v_val, ref
                else:
                    v_int, int_ref = v_val, ref
        except Exception:
            continue
    return v_ext, ext_ref, v_int, int_ref


def _compute_core_center_v(wall, v_ext, v_int, v_wall_center):
    if v_ext is None or v_int is None:
        return v_wall_center
    try:
        cs = wall.WallType.GetCompoundStructure()
    except Exception:
        cs = None
    if cs is None:
        return v_wall_center
    try:
        layers = cs.GetLayers()
        first_core = cs.GetFirstCoreLayerIndex()
        last_core = cs.GetLastCoreLayerIndex()
    except Exception:
        return v_wall_center
    if first_core < 0 or last_core < first_core or last_core >= len(layers):
        return v_wall_center

    ext_finish_w = 0.0
    core_w = 0.0
    for idx, layer in enumerate(layers):
        w = layer.Width
        if idx < first_core:
            ext_finish_w += w
        elif idx <= last_core:
            core_w += w
    if core_w <= 1e-9:
        return v_wall_center
    sign = 1.0 if v_int >= v_ext else -1.0
    return v_ext + sign * (ext_finish_w + 0.5 * core_w)


def _match_wall_core_to_grid(wall_data, grids):
    """Match wall to parallel Grid whenever Core Centerline coincides with Grid (within 10mm)."""
    tol_v = mm_to_feet(10.0)
    span_tol_u = mm_to_feet(2500.0)
    orient_key = wall_data['orient_key']
    v_core = wall_data['v_core_center']
    wu0 = wall_data['u_min']
    wu1 = wall_data['u_max']

    best_grid = None
    best_dist = tol_v + 1.0
    for g in grids:
        if g['orient_key'] != orient_key:
            continue
        dist = abs(v_core - g['coord_v'])
        if dist > tol_v:
            continue
        if wu1 < g['u_min'] - span_tol_u or wu0 > g['u_max'] + span_tol_u:
            continue
        if dist < best_dist:
            best_dist = dist
            best_grid = g
    return best_grid


def _get_wall_type_name(wall):
    try:
        wt = wall.WallType
        if wt is not None:
            p = wt.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
            if p and p.HasValue and p.AsString():
                return _safe_text(p.AsString())
            s = _safe_text(get_element_name(wt))
            if s:
                return s
    except Exception:
        pass
    return _safe_text(get_element_name(wall))


def collect_walls_and_curtains(doc, view, grids):
    """Collect straight Basic Walls and Curtain Walls visible in active view."""
    raw_walls = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfCategory(DB.BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    min_len_ft = mm_to_feet(50.0)
    basic_walls = []
    curtain_walls = []

    for wall in raw_walls:
        info = get_wall_line_info(wall)
        if info is None or info['length'] < min_len_ft:
            continue
        p0 = info['p0']
        p1 = info['p1']
        orient_key, u_vec, v_vec = get_orientation_frame(info['dir_vec'])
        u0 = proj_u(p0, u_vec)
        u1 = proj_u(p1, u_vec)
        u_min, u_max = min(u0, u1), max(u0, u1)

        is_curtain = info['is_curtain']
        if not is_curtain:
            try:
                if wall.CurtainGrid is not None:
                    is_curtain = True
            except Exception:
                pass

        if is_curtain:
            v_center = 0.5 * (proj_v(p0, v_vec) + proj_v(p1, v_vec))
            curtain_walls.append({
                'id_val': get_id_val(wall.Id),
                'wall': wall,
                'info': info,
                'p0': p0,
                'p1': p1,
                'orient_key': orient_key,
                'u_vec': u_vec,
                'v_vec': v_vec,
                'u_min': u_min,
                'u_max': u_max,
                'length': u_max - u_min,
                'width': max(info['width'], mm_to_feet(100.0)),
                'v_wall_center': v_center,
                'v_core_center': v_center,
                'is_curtain': True,
                'type_name': _get_wall_type_name(wall),
                'role': 'PARTITION_MAIN',
                'ext_out_sign': 0,
                'room_pos': None,
                'room_neg': None,
                'room_side': 0,
                'has_both_rooms': False,
            })
            continue

        wall_function = DB.WallFunction.Interior
        is_basic = True
        try:
            if wall.WallType is not None:
                wall_function = wall.WallType.Function
                is_basic = (wall.WallType.Kind == DB.WallKind.Basic)
        except Exception:
            pass

        type_name = _get_wall_type_name(wall)
        is_gaiheki = bool(is_basic and (u'外壁' in type_name))

        v_ext, ext_ref, v_int, int_ref = _extract_wall_side_faces_v(wall, v_vec)
        if v_ext is not None and v_int is not None:
            v_wall_center = 0.5 * (v_ext + v_int)
        else:
            v_wall_center = 0.5 * (proj_v(p0, v_vec) + proj_v(p1, v_vec))

        v_core_center = _compute_core_center_v(wall, v_ext, v_int, v_wall_center)

        w_data = {
            'id_val': get_id_val(wall.Id),
            'wall': wall,
            'info': info,
            'p0': p0,
            'p1': p1,
            'orient_key': orient_key,
            'u_vec': u_vec,
            'v_vec': v_vec,
            'u_min': u_min,
            'u_max': u_max,
            'length': u_max - u_min,
            'width': info['width'],
            'v_ext': v_ext,
            'ext_ref': ext_ref,
            'v_int': v_int,
            'int_ref': int_ref,
            'v_wall_center': v_wall_center,
            'v_core_center': v_core_center,
            'wall_function': wall_function,
            'type_name': type_name,
            'is_gaiheki': is_gaiheki,
            'is_curtain': False,
            'matched_grid': None,
            'room_pos': None,
            'room_neg': None,
            'room_side': 0,
            'has_both_rooms': False,
            'role': 'PARTITION_MAIN',
            'ext_out_sign': 0,
        }
        w_data['matched_grid'] = _match_wall_core_to_grid(w_data, grids)
        basic_walls.append(w_data)

    return basic_walls, curtain_walls


# ---------------------------------------------------------------------------
# Wall role classification (distinguishes EXTERIOR_MAIN, PARTITION_MAIN vs TH2)
# ---------------------------------------------------------------------------

def _compute_building_bbox(walls, curtain_walls, rooms):
    xmin = ymin = float('inf')
    xmax = ymax = float('-inf')
    for w in (walls + curtain_walls):
        for pt in (w['p0'], w['p1']):
            xmin = min(xmin, pt.X)
            ymin = min(ymin, pt.Y)
            xmax = max(xmax, pt.X)
            ymax = max(ymax, pt.Y)
    for rm in rooms:
        rx0, ry0, rx1, ry1 = rm['bbox']
        xmin = min(xmin, rx0)
        ymin = min(ymin, ry0)
        xmax = max(xmax, rx1)
        ymax = max(ymax, ry1)
    if xmin == float('inf'):
        return (0.0, 0.0, 0.0, 0.0)
    return (xmin, ymin, xmax, ymax)


def _probe_wall_rooms(w, rooms):
    if not rooms:
        return (None, None, 0, False)
    u_vec = w['u_vec']
    v_vec = w['v_vec']
    u0, u1 = w['u_min'], w['u_max']
    vc = w['v_wall_center']
    probe_dist = w['width'] * 0.5 + mm_to_feet(180.0)
    pos_votes = {}
    neg_votes = {}
    for frac in (0.25, 0.50, 0.75):
        u_s = u0 + (u1 - u0) * frac
        for sign, votes in ((1.0, pos_votes), (-1.0, neg_votes)):
            pt = uv_to_xyz(u_s, vc + sign * probe_dist, u_vec, v_vec, 0.0)
            rid = find_room_at_xy(pt.X, pt.Y, rooms)
            if rid is not None:
                votes[rid] = votes.get(rid, 0) + 1
    room_pos = max(pos_votes, key=lambda k: pos_votes[k]) if pos_votes else None
    room_neg = max(neg_votes, key=lambda k: neg_votes[k]) if neg_votes else None
    has_both = (room_pos is not None and room_neg is not None and room_pos != room_neg)
    if room_pos is not None and room_neg is None:
        room_side = 1
    elif room_neg is not None and room_pos is None:
        room_side = -1
    else:
        room_side = 0
    return (room_pos, room_neg, room_side, has_both)


def _ray_hits_room(w, sign, rooms, building_bbox):
    if not rooms:
        return False
    u_mid = 0.5 * (w['u_min'] + w['u_max'])
    vc = w['v_wall_center']
    u_vec, v_vec = w['u_vec'], w['v_vec']
    xmin, ymin, xmax, ymax = building_bbox
    max_span = math.hypot(xmax - xmin, ymax - ymin) + mm_to_feet(1000.0)
    step = mm_to_feet(400.0)
    dist = w['width'] * 0.5 + mm_to_feet(350.0)
    while dist <= max_span:
        pt = uv_to_xyz(u_mid, vc + sign * dist, u_vec, v_vec, 0.0)
        if pt.X < xmin - 1.0 or pt.X > xmax + 1.0 or pt.Y < ymin - 1.0 or pt.Y > ymax + 1.0:
            return False
        if find_room_at_xy(pt.X, pt.Y, rooms) is not None:
            return True
        dist += step
    return False


def _outward_sign_from_bbox(w, building_bbox):
    xmin, ymin, xmax, ymax = building_bbox
    cx, cy = 0.5 * (xmin + xmax), 0.5 * (ymin + ymax)
    u_mid = 0.5 * (w['u_min'] + w['u_max'])
    vc = w['v_wall_center']
    pt_pos = uv_to_xyz(u_mid, vc + 1.0, w['u_vec'], w['v_vec'], 0.0)
    pt_neg = uv_to_xyz(u_mid, vc - 1.0, w['u_vec'], w['v_vec'], 0.0)
    d_pos = (pt_pos.X - cx) ** 2 + (pt_pos.Y - cy) ** 2
    d_neg = (pt_neg.X - cx) ** 2 + (pt_neg.Y - cy) ** 2
    return 1 if d_pos >= d_neg else -1


def _has_different_room_between(w, other, rooms):
    if not rooms:
        return False
    ov_u0 = max(w['u_min'], other['u_min'])
    ov_u1 = min(w['u_max'], other['u_max'])
    if ov_u1 <= ov_u0:
        return False
    own_rooms = set()
    if w['room_pos'] is not None:
        own_rooms.add(w['room_pos'])
    if w['room_neg'] is not None:
        own_rooms.add(w['room_neg'])
    v_mid = 0.5 * (w['v_wall_center'] + other['v_wall_center'])
    for frac in (0.3, 0.5, 0.7):
        u_s = ov_u0 + (ov_u1 - ov_u0) * frac
        pt = uv_to_xyz(u_s, v_mid, w['u_vec'], w['v_vec'], 0.0)
        rid = find_room_at_xy(pt.X, pt.Y, rooms)
        if rid is not None and (own_rooms and rid not in own_rooms):
            return True
    return False


def classify_walls_and_curtains(walls, curtain_walls, rooms, columns):
    """Classify walls & curtain walls into EXTERIOR_MAIN, PARTITION_MAIN, TH2_COLUMN_WRAP, TH2_LINING_WALL."""
    building_bbox = _compute_building_bbox(walls, curtain_walls, rooms)
    has_rooms = len(rooms) > 0

    for w in (walls + curtain_walls):
        r_pos, r_neg, r_side, has_both = _probe_wall_rooms(w, rooms)
        w['room_pos'] = r_pos
        w['room_neg'] = r_neg
        w['room_side'] = r_side
        w['has_both_rooms'] = has_both

    # Classify Curtain Walls as EXTERIOR_MAIN vs PARTITION_MAIN
    for cw in curtain_walls:
        if has_rooms:
            if cw['has_both_rooms']:
                cw['role'] = 'PARTITION_MAIN'
                cw['ext_out_sign'] = 0
            elif cw['room_side'] != 0:
                cand_out = -cw['room_side']
                if not _ray_hits_room(cw, cand_out, rooms, building_bbox):
                    cw['role'] = 'EXTERIOR_MAIN'
                    cw['ext_out_sign'] = cand_out
            else:
                pos_hits = _ray_hits_room(cw, 1, rooms, building_bbox)
                neg_hits = _ray_hits_room(cw, -1, rooms, building_bbox)
                if pos_hits != neg_hits:
                    cw['role'] = 'EXTERIOR_MAIN'
                    cw['ext_out_sign'] = -1 if pos_hits else 1
        else:
            # Fallback using building bbox perimeter proximity
            xmin, ymin, xmax, ymax = building_bbox
            mid = uv_to_xyz(0.5 * (cw['u_min'] + cw['u_max']), cw['v_wall_center'], cw['u_vec'], cw['v_vec'], 0.0)
            tol_edge = mm_to_feet(300.0)
            if (
                abs(mid.X - xmin) <= tol_edge or abs(mid.X - xmax) <= tol_edge or
                abs(mid.Y - ymin) <= tol_edge or abs(mid.Y - ymax) <= tol_edge
            ):
                cw['role'] = 'EXTERIOR_MAIN'
                cw['ext_out_sign'] = _outward_sign_from_bbox(cw, building_bbox)

    gaiheki_walls = []
    exterior_walls = []
    for w in walls:
        if w['is_gaiheki']:
            w['role'] = 'EXTERIOR_MAIN'
            if has_rooms and w['room_side'] != 0:
                w['ext_out_sign'] = -w['room_side']
            elif has_rooms:
                ph = _ray_hits_room(w, 1, rooms, building_bbox)
                nh = _ray_hits_room(w, -1, rooms, building_bbox)
                w['ext_out_sign'] = (-1 if ph else 1) if ph != nh else _outward_sign_from_bbox(w, building_bbox)
            else:
                w['ext_out_sign'] = _outward_sign_from_bbox(w, building_bbox)
            gaiheki_walls.append(w)
            exterior_walls.append(w)

    # Identify TH2_COLUMN_WRAP
    col_tol = mm_to_feet(450.0)
    wrap_ext_u = mm_to_feet(700.0)
    max_wrap_len = mm_to_feet(2000.0)
    for w in walls:
        if w['is_gaiheki'] or w['matched_grid'] is not None or w['has_both_rooms'] or not columns:
            continue
        p0, p1 = w['p0'], w['p1']
        for col in columns:
            if _segment_to_bbox_dist_2d(p0.X, p0.Y, p1.X, p1.Y, col['bbox']) > col_tol:
                continue
            cu0, cu1, cv0, cv1 = bbox_uv_bounds(col['bbox'], w['u_vec'], w['v_vec'])
            col_u_span = max(cu1 - cu0, mm_to_feet(100.0))
            col_v_span = max(cv1 - cv0, mm_to_feet(100.0))
            col_v = 0.5 * (cv0 + cv1)
            if abs(w['v_wall_center'] - col_v) < 0.35 * col_v_span:
                continue
            if w['length'] > max(col_u_span + mm_to_feet(1200.0), max_wrap_len):
                continue
            if w['u_min'] < cu0 - wrap_ext_u or w['u_max'] > cu1 + wrap_ext_u:
                continue
            ov_col = interval_overlap(w['u_min'], w['u_max'], cu0 - mm_to_feet(50.0), cu1 + mm_to_feet(50.0))
            if ov_col >= 0.45 * min(col_u_span, w['length']):
                w['role'] = 'TH2_COLUMN_WRAP'
                break

    # Identify additional EXTERIOR_MAIN
    lining_max_dist = mm_to_feet(650.0)
    lining_min_dist = mm_to_feet(10.0)
    shell_candidates = [w for w in walls if w['role'] != 'TH2_COLUMN_WRAP'] + list(curtain_walls)

    for w in walls:
        if w['role'] in ('EXTERIOR_MAIN', 'TH2_COLUMN_WRAP'):
            continue
        near_explicit = False
        if w['matched_grid'] is None and not w['has_both_rooms']:
            for ew in (gaiheki_walls + [c for c in curtain_walls if c['role'] == 'EXTERIOR_MAIN']):
                if ew['orient_key'] != w['orient_key']:
                    continue
                dv = ew['v_wall_center'] - w['v_wall_center']
                if abs(dv) <= lining_min_dist or abs(dv) > lining_max_dist:
                    continue
                in_dir = -1 if dv > 0.0 else 1
                if ew.get('ext_out_sign', 0) != 0 and in_dir != -ew['ext_out_sign']:
                    continue
                if interval_overlap(w['u_min'], w['u_max'], ew['u_min'], ew['u_max']) > mm_to_feet(20.0):
                    if not _has_different_room_between(w, ew, rooms):
                        near_explicit = True
                        break
        if near_explicit:
            continue

        is_ext = False
        out_sign = 0
        if w['wall_function'] == DB.WallFunction.Exterior:
            is_ext = True
            if has_rooms and w['room_side'] != 0:
                out_sign = -w['room_side']
            else:
                out_sign = _outward_sign_from_bbox(w, building_bbox)
        elif has_rooms and not w['has_both_rooms']:
            if w['room_side'] != 0:
                cand_out = -w['room_side']
                if not _ray_hits_room(w, cand_out, rooms, building_bbox):
                    is_ext = True
                    out_sign = cand_out
            else:
                ph = _ray_hits_room(w, 1, rooms, building_bbox)
                nh = _ray_hits_room(w, -1, rooms, building_bbox)
                if ph != nh:
                    is_ext = True
                    out_sign = -1 if ph else 1

        if not is_ext:
            continue

        shielded = False
        if w['matched_grid'] is None and not w['has_both_rooms'] and out_sign != 0:
            outer_ivs = []
            for other in shell_candidates:
                if other['id_val'] == w['id_val'] and not other.get('is_curtain', False):
                    continue
                if other['orient_key'] != w['orient_key']:
                    continue
                dv = (other['v_wall_center'] - w['v_wall_center']) * out_sign
                if dv <= lining_min_dist or dv > lining_max_dist:
                    continue
                if interval_overlap(w['u_min'], w['u_max'], other['u_min'], other['u_max']) <= mm_to_feet(20.0):
                    continue
                if _has_different_room_between(w, other, rooms):
                    continue
                outer_ivs.append((other['u_min'], other['u_max']))
            if outer_ivs and w['length'] > 1e-6:
                ov_len = _union_overlap_length(w['u_min'], w['u_max'], outer_ivs)
                if (ov_len / w['length']) >= 0.25 or ov_len >= mm_to_feet(150.0):
                    shielded = True
        if not shielded:
            w['role'] = 'EXTERIOR_MAIN'
            w['ext_out_sign'] = out_sign
            exterior_walls.append(w)

    # Identify TH2_LINING_WALL
    outer_shells = exterior_walls + [c for c in curtain_walls if c['role'] == 'EXTERIOR_MAIN']
    for w in walls:
        if w['role'] in ('EXTERIOR_MAIN', 'TH2_COLUMN_WRAP'):
            continue
        if w['matched_grid'] is not None or w['has_both_rooms']:
            w['role'] = 'PARTITION_MAIN'
            continue
        matched = False
        for ew in outer_shells:
            if ew['orient_key'] != w['orient_key']:
                continue
            dv = ew['v_wall_center'] - w['v_wall_center']
            if abs(dv) <= lining_min_dist or abs(dv) > lining_max_dist:
                continue
            in_dir = -1 if dv > 0.0 else 1
            if ew.get('ext_out_sign', 0) != 0 and in_dir != -ew['ext_out_sign']:
                continue
            ov = interval_overlap(w['u_min'], w['u_max'], ew['u_min'], ew['u_max'])
            if ov > mm_to_feet(20.0) and not _has_different_room_between(w, ew, rooms):
                if (ov / max(w['length'], 1e-6)) >= 0.25 or ov >= mm_to_feet(150.0):
                    matched = True
                    break
        w['role'] = 'TH2_LINING_WALL' if matched else 'PARTITION_MAIN'

    return building_bbox


# ---------------------------------------------------------------------------
# Self-calibrating Wall Core Centerline Reference Resolver (Revit 2024)
# ---------------------------------------------------------------------------

class WallCoreCenterlineResolver(object):
    """Obtain exact DB.Reference for Wall Core Centerline (or matched Grid)."""

    STRATEGIES = ('core_4_surf', 'core_9999', 'center_1_surf', 'center_9999', 'wall_elem', 'nonvis_line')

    def __init__(self, doc, view):
        self.doc = doc
        self.view = view
        self.preferred_strategy = None

    def _try_strategy(self, wall_data, strategy):
        wall = wall_data['wall']
        uid = wall.UniqueId

        if strategy == 'core_4_surf':
            try:
                return DB.Reference.ParseFromStableRepresentation(
                    self.doc, '{}:4:SURFACE'.format(uid)
                )
            except Exception:
                return None

        if strategy == 'core_9999':
            try:
                return DB.Reference.ParseFromStableRepresentation(
                    self.doc, '{}:-9999:4'.format(uid)
                )
            except Exception:
                return None

        if strategy == 'center_1_surf':
            try:
                return DB.Reference.ParseFromStableRepresentation(
                    self.doc, '{}:1:SURFACE'.format(uid)
                )
            except Exception:
                return None

        if strategy == 'center_9999':
            try:
                return DB.Reference.ParseFromStableRepresentation(
                    self.doc, '{}:-9999:1'.format(uid)
                )
            except Exception:
                return None

        if strategy == 'wall_elem':
            try:
                return DB.Reference(wall)
            except Exception:
                return None

        if strategy == 'nonvis_line':
            try:
                opt = DB.Options()
                opt.ComputeReferences = True
                opt.IncludeNonVisibleObjects = True
                opt.DetailLevel = DB.ViewDetailLevel.Coarse
                geom_elem = wall.get_Geometry(opt)
                if geom_elem is None:
                    return None
                u_vec = wall_data['u_vec']
                for g_obj in geom_elem:
                    if isinstance(g_obj, DB.Line) and g_obj.Reference is not None:
                        ldir = normalize_xy(g_obj.Direction)
                        if ldir is not None and abs(ldir.DotProduct(u_vec)) > 0.99:
                            return g_obj.Reference
            except Exception:
                return None
            return None

        return None

    def calibrate(self, walls, grids, z_elev):
        sample_wall = None
        anchor_ref = None
        anchor_v = None
        min_gap = mm_to_feet(300.0)

        for w in walls:
            if w['matched_grid'] is not None:
                continue
            for g in grids:
                if g['orient_key'] == w['orient_key'] and abs(w['v_core_center'] - g['coord_v']) >= min_gap:
                    sample_wall = w
                    anchor_ref = g['ref']
                    anchor_v = g['coord_v']
                    break
            if sample_wall is not None:
                break

        if sample_wall is None:
            for w in walls:
                if w['ext_ref'] is None:
                    continue
                for other in walls:
                    if other['id_val'] == w['id_val'] or other['orient_key'] != w['orient_key']:
                        continue
                    if other['ext_ref'] is not None and abs(w['v_core_center'] - other['v_ext']) >= min_gap:
                        sample_wall = w
                        anchor_ref = other['ext_ref']
                        anchor_v = other['v_ext']
                        break
                if sample_wall is not None:
                    break

        if sample_wall is None or anchor_ref is None:
            self.preferred_strategy = 'core_4_surf'
            return

        expected_core = abs(sample_wall['v_core_center'] - anchor_v)
        expected_wall = abs(sample_wall['v_wall_center'] - anchor_v)
        tol = mm_to_feet(2.5)

        u_mid = 0.5 * (sample_wall['u_min'] + sample_wall['u_max'])
        p_a = uv_to_xyz(u_mid, anchor_v, sample_wall['u_vec'], sample_wall['v_vec'], z_elev)
        p_b = uv_to_xyz(u_mid, sample_wall['v_core_center'], sample_wall['u_vec'], sample_wall['v_vec'], z_elev)
        test_line = DB.Line.CreateBound(p_a, p_b)

        fallback_strategy = None
        for strat in self.STRATEGIES:
            cand_ref = self._try_strategy(sample_wall, strat)
            if cand_ref is None:
                continue
            st = DB.SubTransaction(self.doc)
            dim_val = None
            try:
                st.Start()
                ra = DB.ReferenceArray()
                ra.Append(anchor_ref)
                ra.Append(cand_ref)
                dim = self.doc.Create.NewDimension(self.view, test_line, ra)
                if dim is not None and dim.Value is not None:
                    dim_val = dim.Value
            except Exception:
                dim_val = None
            finally:
                try:
                    if st.HasStarted() and not st.HasEnded():
                        st.RollBack()
                except Exception:
                    pass

            if dim_val is not None:
                if abs(dim_val - expected_core) <= tol:
                    self.preferred_strategy = strat
                    return
                if fallback_strategy is None and abs(dim_val - expected_wall) <= tol:
                    fallback_strategy = strat

        self.preferred_strategy = fallback_strategy if fallback_strategy is not None else 'core_4_surf'

    def get_ref(self, wall_data):
        """Return (coord_v, DB.Reference, is_grid) preferring Grid if Core Centerline matches Grid."""
        g = wall_data['matched_grid']
        if g is not None:
            return (g['coord_v'], g['ref'], True)

        order = []
        if self.preferred_strategy in self.STRATEGIES:
            order.append(self.preferred_strategy)
        for s in self.STRATEGIES:
            if s not in order:
                order.append(s)

        for strat in order:
            ref = self._try_strategy(wall_data, strat)
            if ref is not None:
                return (wall_data['v_core_center'], ref, False)

        if wall_data['ext_ref'] is not None:
            return (wall_data['v_ext'], wall_data['ext_ref'], False)
        if wall_data['int_ref'] is not None:
            return (wall_data['v_int'], wall_data['int_ref'], False)
        return (None, None, False)


# ---------------------------------------------------------------------------
# Parameter reading & FamilyInstance reference probing for Doors / Windows
# ---------------------------------------------------------------------------

def _get_double_param_by_names(elem, names):
    """Search Instance then Symbol for first positive double parameter matching any name."""
    targets = [elem, getattr(elem, 'Symbol', None)]
    for obj in targets:
        if obj is None:
            continue
        for name in names:
            try:
                p = obj.LookupParameter(name)
                if p and p.HasValue and p.StorageType == DB.StorageType.Double:
                    val = p.AsDouble()
                    if val > 1e-6:
                        return val
            except Exception:
                continue
    return None


def _get_double_param_by_bips(elem, bips):
    targets = [elem, getattr(elem, 'Symbol', None)]
    for obj in targets:
        if obj is None:
            continue
        for bip in bips:
            try:
                p = obj.get_Parameter(bip)
                if p and p.HasValue and p.StorageType == DB.StorageType.Double:
                    val = p.AsDouble()
                    if val > 1e-6:
                        return val
            except Exception:
                continue
    return None


def _extract_numbered_panel_widths(elem):
    """Extract ordered panel widths from params like 幅1, 幅2, 幅3, 幅4 or Panel Width 1..N."""
    patterns = (
        re.compile(u'^幅\\s*([0-9]+)$'),
        re.compile(u'^パネル幅\\s*([0-9]+)$'),
        re.compile(u'^Panel\\s*Width\\s*([0-9]+)$', re.IGNORECASE),
        re.compile(u'^W([0-9]+)$'),
    )
    found = {}
    for obj in (getattr(elem, 'Symbol', None), elem):
        if obj is None:
            continue
        try:
            for p in obj.Parameters:
                if not p.HasValue or p.StorageType != DB.StorageType.Double:
                    continue
                pname = _safe_text(p.Definition.Name).strip()
                for pat in patterns:
                    m = pat.match(pname)
                    if m:
                        idx = int(m.group(1))
                        val = p.AsDouble()
                        if val > mm_to_feet(50.0):
                            found[idx] = val
                        break
        except Exception:
            continue
    if len(found) < 2:
        return []
    return [found[k] for k in sorted(found.keys())]


def _get_family_type_names(fi):
    fam = u''
    typ = u''
    try:
        sym = fi.Symbol
        if sym is not None:
            typ = _safe_text(get_element_name(sym))
            if sym.Family is not None:
                fam = _safe_text(sym.Family.Name)
    except Exception:
        pass
    return fam, typ


def _ref_stable_tail(doc, ref):
    """Extract stable family-internal tail like '317:SURFACE' from StableRepresentation."""
    try:
        s = ref.ConvertToStableRepresentation(doc)
        parts = s.split(':')
        if len(parts) >= 2:
            return '{}:{}'.format(parts[-2], parts[-1])
        return s
    except Exception:
        return None


def _is_sliding_door_family(fam_name, type_name, sliding_overlap):
    """Determine if a Door FamilyInstance is a sliding door needing clear-opening dim."""
    if sliding_overlap is not None and sliding_overlap > mm_to_feet(5.0):
        return True
    combined = (fam_name + u' ' + type_name).lower()
    # Automatic doors with sidelights are handled as multi-panel unless they have 引残し
    if u'自動ドア' in combined and (sliding_overlap is None or sliding_overlap <= mm_to_feet(5.0)):
        return False
    keywords = (
        u'引込', u'片引', u'引分', u'引戸', u'引き戸', u'ハンガー',
        u'sliding', u'pocket', u'slider',
    )
    for kw in keywords:
        if kw in combined:
            return True
    return False


def _is_parting_sliding_door(fam_name, type_name):
    combined = (fam_name + u' ' + type_name).lower()
    for kw in (u'引分', u'引き分け', u'両引', u'bi-part', u'bipart', u'double sliding', u'2枚引'):
        if kw in combined:
            return True
    return False


class FamilyOpeningRefResolver(object):
    """Probe and cache exact Reference planes for Doors & Windows (standard, sliding, multi-panel)."""

    def __init__(self, doc, view, grids, z_elev):
        self.doc = doc
        self.view = view
        self.grids = grids
        self.z_elev = z_elev
        # Cache keyed by (symbol_id, dims_sig) -> dict of resolved local specs
        self._cache = {}

    def _find_probe_anchor(self, u_vec, t_loc):
        """Find a perpendicular Grid reference far enough from t_loc for exact 1D probing."""
        best_g = None
        best_dist = -1.0
        for g in self.grids:
            if abs(g['u_vec'].DotProduct(u_vec)) > 0.05:
                continue
            t_g = proj_u(g['p0'], u_vec)
            d = abs(t_g - t_loc)
            if d >= mm_to_feet(500.0):
                if best_g is None or d < best_dist:
                    best_dist = d
                    best_g = (t_g, g['ref'])
        return best_g

    def _collect_candidate_refs(self, fi):
        """Return list of (kind_name, tail_key, DB.Reference) for a FamilyInstance."""
        cands = []
        seen_tails = set()
        for rt_name, rt_enum in (
            ('Left', DB.FamilyInstanceReferenceType.Left),
            ('Right', DB.FamilyInstanceReferenceType.Right),
            ('StrongReference', DB.FamilyInstanceReferenceType.StrongReference),
            ('WeakReference', DB.FamilyInstanceReferenceType.WeakReference),
        ):
            try:
                refs = fi.GetReferences(rt_enum)
            except Exception:
                continue
            if not refs:
                continue
            for r in refs:
                tail = _ref_stable_tail(self.doc, r)
                if tail is None or tail in seen_tails:
                    continue
                seen_tails.add(tail)
                cands.append((rt_name, tail, r))
        return cands

    def _probe_refs_world_t(self, fi, u_vec, v_vec, t_loc, v_host, cands):
        """Measure exact world u-coordinate of every vertical candidate ref via one SubTransaction."""
        anchor = self._find_probe_anchor(u_vec, t_loc)
        fallback_center_ref = None
        if anchor is None:
            try:
                crefs = fi.GetReferences(DB.FamilyInstanceReferenceType.CenterLeftRight)
                if crefs and len(crefs) > 0:
                    fallback_center_ref = crefs[0]
                    anchor = (t_loc, fallback_center_ref)
            except Exception:
                anchor = None

        if anchor is None:
            return []

        t_anchor, ref_anchor = anchor
        probe_v = v_host + mm_to_feet(500.0)
        p_a = uv_to_xyz(t_loc - mm_to_feet(3000.0), probe_v, u_vec, v_vec, self.z_elev)
        p_b = uv_to_xyz(t_loc + mm_to_feet(3000.0), probe_v, u_vec, v_vec, self.z_elev)
        probe_line = DB.Line.CreateBound(p_a, p_b)
        verify_tol = mm_to_feet(3.0)

        measured = []
        created_probes = []
        st = DB.SubTransaction(self.doc)
        try:
            st.Start()
            for rt_name, tail, ref in cands:
                try:
                    ra = DB.ReferenceArray()
                    ra.Append(ref_anchor)
                    ra.Append(ref)
                    dim = self.doc.Create.NewDimension(self.view, probe_line, ra)
                    if dim is not None:
                        created_probes.append((rt_name, tail, ref, dim))
                except Exception:
                    continue

            if created_probes:
                self.doc.Regenerate()

            for rt_name, tail, ref, dim in created_probes:
                try:
                    val = dim.Value
                    if val is None or val < mm_to_feet(1.0):
                        continue
                    origin_pt = dim.Origin
                    if origin_pt is None:
                        continue
                    t_mid = proj_u(origin_pt, u_vec)
                    t_world = 2.0 * t_mid - t_anchor
                    if abs(abs(t_world - t_anchor) - val) > verify_tol:
                        continue
                    measured.append({
                        't': t_world,
                        'kind': rt_name,
                        'tail': tail,
                        'ref': ref,
                    })
                except Exception:
                    continue
        finally:
            try:
                if st.HasStarted() and not st.HasEnded():
                    st.RollBack()
            except Exception:
                pass

        # Deduplicate coincident planes, preferring Left / Right > Strong > Weak
        prio = {'Left': 0, 'Right': 0, 'StrongReference': 1, 'WeakReference': 2}
        measured.sort(key=lambda x: (x['t'], prio.get(x['kind'], 9)))
        dedup = []
        dup_tol = mm_to_feet(1.5)
        for item in measured:
            if dedup and abs(item['t'] - dedup[-1]['t']) <= dup_tol:
                if prio.get(item['kind'], 9) < prio.get(dedup[-1]['kind'], 9):
                    dedup[-1] = item
                continue
            dedup.append(item)
        return dedup

    def _match_gap_sequence(self, items, gaps, t_loc, tol_ft, require_lr=False):
        """Find subset of probed items whose consecutive gaps match `gaps` (or reversed `gaps`)."""
        if not items or not gaps:
            return None

        total_span = sum(gaps)
        seqs_to_try = [list(gaps)]
        rev_gaps = list(reversed(gaps))
        if rev_gaps != seqs_to_try[0]:
            seqs_to_try.append(rev_gaps)

        best_chain = None
        best_score = None

        n = len(items)
        for gseq in seqs_to_try:
            k = len(gseq)
            cum_offsets = [0.0]
            acc = 0.0
            for g in gseq:
                acc += g
                cum_offsets.append(acc)

            for i in range(n):
                t0 = items[i]['t']
                # Quick check: chain must plausibly straddle t_loc
                mid_est = t0 + 0.5 * total_span
                if abs(mid_est - t_loc) > max(total_span * 0.75, mm_to_feet(600.0)):
                    continue

                matched = [items[i]]
                err_sum = 0.0
                ok = True
                for step_idx in range(1, k + 1):
                    target_t = t0 + cum_offsets[step_idx]
                    best_cand = None
                    best_err = tol_ft + 1.0
                    for j in range(i + 1, n):
                        err = abs(items[j]['t'] - target_t)
                        if err <= tol_ft and err < best_err:
                            best_err = err
                            best_cand = items[j]
                    if best_cand is None:
                        ok = False
                        break
                    matched.append(best_cand)
                    err_sum += best_err

                if not ok:
                    continue

                ends_lr = (
                    (matched[0]['kind'] in ('Left', 'Right')) and
                    (matched[-1]['kind'] in ('Left', 'Right'))
                )
                if require_lr and not ends_lr:
                    continue

                # Score: prefer Left/Right ends, minimal centering error, minimal gap error
                lr_bonus = 0 if ends_lr else (1 if (matched[0]['kind'] in ('Left', 'Right') or matched[-1]['kind'] in ('Left', 'Right')) else 2)
                center_dist = abs(0.5 * (matched[0]['t'] + matched[-1]['t']) - t_loc)
                score = (lr_bonus, round(feet_to_mm(err_sum), 1), center_dist)
                if best_score is None or score < best_score:
                    best_score = score
                    best_chain = matched

        return best_chain

    def _find_mullion_pairs_between(self, items, t_lo, t_hi, mullion_w, tol_ft):
        """Fallback: find disjoint interior ref pairs separated by mullion_w between t_lo and t_hi."""
        interior = [it for it in items if t_lo + mm_to_feet(30.0) < it['t'] < t_hi - mm_to_feet(30.0)]
        if len(interior) < 2:
            return []
        picked = []
        last_t = t_lo
        idx = 0
        while idx < len(interior):
            a = interior[idx]
            if a['t'] < last_t + mm_to_feet(30.0):
                idx += 1
                continue
            found_b = None
            for j in range(idx + 1, len(interior)):
                diff = interior[j]['t'] - a['t']
                if abs(diff - mullion_w) <= tol_ft:
                    found_b = interior[j]
                    break
                if diff > mullion_w + tol_ft:
                    break
            if found_b is not None:
                picked.append(a)
                picked.append(found_b)
                last_t = found_b['t']
            idx += 1
        return picked

    def _read_opening_params(self, fi):
        width_bips = [
            getattr(DB.BuiltInParameter, name, None)
            for name in ('DOOR_WIDTH', 'FAMILY_WIDTH_PARAM', 'GENERIC_WIDTH')
        ]
        width_bips = [b for b in width_bips if b is not None]
        width = _get_double_param_by_bips(fi, width_bips)
        if width is None:
            width = _get_double_param_by_names(fi, (u'Width', u'幅', u'開口幅'))

        rough_bips = [
            getattr(DB.BuiltInParameter, name, None)
            for name in ('FAMILY_ROUGH_WIDTH_PARAM', 'DOOR_ROUGH_WIDTH')
        ]
        rough_bips = [b for b in rough_bips if b is not None]
        rough_width = _get_double_param_by_bips(fi, rough_bips)
        if rough_width is None:
            rough_width = _get_double_param_by_names(fi, (u'Rough Width', u'躯体開口幅'))

        sliding_overlap = _get_double_param_by_names(
            fi, (u'引残し', u'引き残し', u'Pocket Overlap', u'Sliding Overlap')
        )
        mullion_w = _get_double_param_by_names(
            fi, (u'方立見付', u'マリオン幅', u'方立幅', u'Mullion Width')
        )
        sidelight_w = _get_double_param_by_names(
            fi, (u'袖幅', u'袖FIX幅', u'Sidelight Width')
        )
        frame_w = _get_double_param_by_names(
            fi, (u'枠見付', u'枠見付外', u'Frame Width')
        )
        numbered_widths = _extract_numbered_panel_widths(fi)

        return {
            'width': width,
            'rough_width': rough_width,
            'sliding_overlap': sliding_overlap,
            'mullion_w': mullion_w,
            'sidelight_w': sidelight_w,
            'frame_w': frame_w,
            'numbered_widths': numbered_widths,
        }

    def resolve(self, fi, u_vec, v_vec, t_loc, v_host, is_door, enable_sliding_clear, enable_multipanel):
        """Return dict {'layer1': [(t, ref), (t, ref)], 'layer2': [(t, ref), ...] or None, 'kind': str}."""
        fam_name, type_name = _get_family_type_names(fi)
        params = self._read_opening_params(fi)
        sym = getattr(fi, 'Symbol', None)
        sym_id = get_id_val(sym.Id) if sym is not None else get_id_val(fi.Id)

        hand = normalize_xy(fi.HandOrientation) if hasattr(fi, 'HandOrientation') else None
        hand_sign = 1.0 if (hand is None or hand.DotProduct(u_vec) >= 0.0) else -1.0

        # Signature including key dimensions so instance-parametric families never collide in cache
        dims_sig = (
            sym_id,
            round(feet_to_mm(params['width']), 1) if params['width'] else 0.0,
            round(feet_to_mm(params['rough_width']), 1) if params['rough_width'] else 0.0,
            round(feet_to_mm(params['sliding_overlap']), 1) if params['sliding_overlap'] else 0.0,
            round(feet_to_mm(params['mullion_w']), 1) if params['mullion_w'] else 0.0,
            round(feet_to_mm(params['sidelight_w']), 1) if params['sidelight_w'] else 0.0,
            tuple(round(feet_to_mm(x), 1) for x in params['numbered_widths']),
            bool(enable_sliding_clear),
            bool(enable_multipanel),
        )

        cands = self._collect_candidate_refs(fi)
        cand_by_tail = dict((tail, ref) for _, tail, ref in cands)

        # Fast path from Symbol cache
        if dims_sig in self._cache:
            cached = self._cache[dims_sig]
            l1 = []
            ok = True
            for tail, loc_off in cached['layer1_specs']:
                ref = cand_by_tail.get(tail)
                if ref is None:
                    ok = False
                    break
                l1.append((t_loc + hand_sign * loc_off, ref))
            if ok and len(l1) == 2:
                l1.sort(key=lambda x: x[0])
                l2 = None
                if cached['layer2_specs']:
                    l2_tmp = []
                    for tail, loc_off in cached['layer2_specs']:
                        ref = cand_by_tail.get(tail)
                        if ref is not None:
                            l2_tmp.append((t_loc + hand_sign * loc_off, ref))
                    if len(l2_tmp) >= 3:
                        l2_tmp.sort(key=lambda x: x[0])
                        l2 = l2_tmp
                clear_iv = None
                if cached.get('sliding_clear_specs') is not None and l2 is not None:
                    ca, cb = cached['sliding_clear_specs']
                    ta = t_loc + hand_sign * ca
                    tb = t_loc + hand_sign * cb
                    clear_iv = (min(ta, tb), max(ta, tb))
                return {
                    'layer1': l1,
                    'layer2': l2,
                    'kind': cached['kind'],
                    'sliding_clear_interval': clear_iv,
                }

        # Full probe for this Symbol
        measured = self._probe_refs_world_t(fi, u_vec, v_vec, t_loc, v_host, cands)
        if not measured:
            return None

        tol_ft = mm_to_feet(5.0)
        width = params['width']
        rough_width = params['rough_width']
        sliding_overlap = params['sliding_overlap']
        mullion_w = params['mullion_w']
        sidelight_w = params['sidelight_w']
        numbered_widths = params['numbered_widths']

        lr_items = [it for it in measured if it['kind'] in ('Left', 'Right')]
        lr_items.sort(key=lambda x: x['t'])

        l1_items = None
        l2_items = None
        kind = 'standard'

        # 1. Multi-panel Window / Door with numbered widths (幅1..幅N + 方立見付)
        if enable_multipanel and len(numbered_widths) >= 2 and mullion_w is not None and mullion_w > mm_to_feet(5.0):
            gap_seq = []
            for idx_w, wv in enumerate(numbered_widths):
                if idx_w > 0:
                    gap_seq.append(mullion_w)
                gap_seq.append(wv)
            matched = self._match_gap_sequence(measured, gap_seq, t_loc, tol_ft)
            if matched is not None:
                l1_items = [matched[0], matched[-1]]
                l2_items = matched
                kind = 'multipanel'

        # 2. Multi-panel Door with Sidelight & Mullion (Width + 方立見付 + 袖幅)
        if l1_items is None and enable_multipanel and mullion_w is not None and mullion_w > mm_to_feet(5.0):
            if sidelight_w is not None and sidelight_w > mm_to_feet(50.0) and width is not None:
                # Try symmetric 2-sidelight first (e.g. 自動ドア: 925 | 50 | 2000 | 50 | 925)
                sym_seq = [sidelight_w, mullion_w, width, mullion_w, sidelight_w]
                matched = self._match_gap_sequence(measured, sym_seq, t_loc, tol_ft)
                if matched is None:
                    # Try asymmetric 1-sidelight (e.g. 玄関ドア: 1000 | 50 | 900)
                    asym_seq = [width, mullion_w, sidelight_w]
                    matched = self._match_gap_sequence(measured, asym_seq, t_loc, tol_ft)
                if matched is not None:
                    l1_items = [matched[0], matched[-1]]
                    l2_items = matched
                    kind = 'multipanel'

        # 3. Sliding Door (clear opening + 引残し)
        is_sliding = is_door and _is_sliding_door_family(fam_name, type_name, sliding_overlap)
        if l1_items is None and is_sliding and width is not None:
            is_parting = _is_parting_sliding_door(fam_name, type_name)
            if sliding_overlap is not None and sliding_overlap > mm_to_feet(5.0):
                matched = None
                if is_parting or len(lr_items) < 2:
                    matched = self._match_gap_sequence(
                        measured, [sliding_overlap, width, sliding_overlap], t_loc, tol_ft
                    )
                if matched is None:
                    matched = self._match_gap_sequence(
                        measured, [sliding_overlap, width], t_loc, tol_ft, require_lr=(len(lr_items) == 2)
                    )
                if matched is None:
                    matched = self._match_gap_sequence(
                        measured, [sliding_overlap, width], t_loc, tol_ft, require_lr=False
                    )
                if matched is not None:
                    l1_items = [matched[0], matched[-1]]
                    if enable_sliding_clear:
                        l2_items = matched
                    kind = 'sliding'
            elif len(lr_items) == 2:
                lr_span = lr_items[1]['t'] - lr_items[0]['t']
                if lr_span > width + mm_to_feet(20.0):
                    ov_est = lr_span - width
                    matched = self._match_gap_sequence(
                        measured, [ov_est, width], t_loc, tol_ft, require_lr=True
                    )
                    if matched is not None:
                        l1_items = [matched[0], matched[-1]]
                        if enable_sliding_clear:
                            l2_items = matched
                        kind = 'sliding'

        # 4. Generic mullion fallback when 方立見付 > 0 and Left/Right exist
        if l1_items is None and len(lr_items) == 2:
            l1_items = [lr_items[0], lr_items[1]]
            if enable_multipanel and mullion_w is not None and mullion_w > mm_to_feet(5.0):
                m_pairs = self._find_mullion_pairs_between(
                    measured, lr_items[0]['t'], lr_items[1]['t'], mullion_w, tol_ft
                )
                if m_pairs:
                    l2_items = [lr_items[0]] + m_pairs + [lr_items[1]]
                    kind = 'multipanel'

        # 5. Fallback when Left or Right is missing (pick outermost pair closest to expected width)
        if l1_items is None and len(measured) >= 2:
            target_w = width or rough_width
            if target_w is not None:
                matched = self._match_gap_sequence(measured, [target_w], t_loc, mm_to_feet(30.0))
                if matched is not None:
                    l1_items = [matched[0], matched[-1]]
            if l1_items is None:
                l1_items = [measured[0], measured[-1]]

        if l1_items is None or len(l1_items) < 2:
            return None

        l1_items.sort(key=lambda x: x['t'])
        if l2_items is not None:
            l2_items.sort(key=lambda x: x['t'])

        # Identify the exact clear-opening segment interval for sliding doors (for "有効" prefix)
        sliding_clear_interval = None
        if kind == 'sliding' and l2_items is not None and len(l2_items) >= 3:
            if len(l2_items) == 4:
                # Double parting sliding door: [overlap, clear_width, overlap] -> middle segment
                sliding_clear_interval = (l2_items[1]['t'], l2_items[2]['t'])
            elif len(l2_items) == 3:
                # Single sliding door: [overlap, clear_width] or [clear_width, overlap]
                seg0_len = l2_items[1]['t'] - l2_items[0]['t']
                seg1_len = l2_items[2]['t'] - l2_items[1]['t']
                if width is not None:
                    if abs(seg0_len - width) <= abs(seg1_len - width):
                        sliding_clear_interval = (l2_items[0]['t'], l2_items[1]['t'])
                    else:
                        sliding_clear_interval = (l2_items[1]['t'], l2_items[2]['t'])
                else:
                    if seg0_len >= seg1_len:
                        sliding_clear_interval = (l2_items[0]['t'], l2_items[1]['t'])
                    else:
                        sliding_clear_interval = (l2_items[1]['t'], l2_items[2]['t'])

        # Store relative local offsets in cache
        self._cache[dims_sig] = {
            'layer1_specs': [
                (it['tail'], (it['t'] - t_loc) * hand_sign) for it in l1_items
            ],
            'layer2_specs': (
                [(it['tail'], (it['t'] - t_loc) * hand_sign) for it in l2_items]
                if l2_items else None
            ),
            'sliding_clear_specs': (
                (
                    (sliding_clear_interval[0] - t_loc) * hand_sign,
                    (sliding_clear_interval[1] - t_loc) * hand_sign,
                )
                if sliding_clear_interval is not None else None
            ),
            'kind': kind,
        }

        return {
            'layer1': [(it['t'], it['ref']) for it in l1_items],
            'layer2': [(it['t'], it['ref']) for it in l2_items] if l2_items else None,
            'kind': kind,
            'sliding_clear_interval': sliding_clear_interval,
        }


# ---------------------------------------------------------------------------
# Curtain Wall & Mullion Opening Extractor
# ---------------------------------------------------------------------------

def _extract_element_vertical_faces_along_u(elem, u_vec, view):
    """Extract vertical PlanarFaces of a Mullion/Panel whose normal is parallel to u_vec."""
    faces = []

    def _collect_from_geom(geom_elem, xform=None):
        if geom_elem is None:
            return
        for obj in geom_elem:
            if isinstance(obj, DB.Solid) and obj.Faces.Size > 0 and obj.Volume > 1e-9:
                for face in obj.Faces:
                    if isinstance(face, DB.PlanarFace) and face.Reference is not None:
                        norm = xform.OfVector(face.FaceNormal) if xform is not None else face.FaceNormal
                        if abs(norm.Z) < VERTICAL_Z_TOL and abs(norm.DotProduct(u_vec)) > PARALLEL_TOL:
                            orig = xform.OfPoint(face.Origin) if xform is not None else face.Origin
                            faces.append((proj_u(orig, u_vec), face.Reference))
            elif isinstance(obj, DB.GeometryInstance):
                before_cnt = len(faces)
                try:
                    sub_xf = obj.Transform
                    if xform is not None:
                        sub_xf = xform.Multiply(sub_xf)
                    sym_g = obj.GetSymbolGeometry()
                    _collect_from_geom(sym_g, sub_xf)
                except Exception:
                    pass
                if len(faces) == before_cnt:
                    try:
                        inst_g = obj.GetInstanceGeometry()
                        _collect_from_geom(inst_g, xform)
                    except Exception:
                        pass

    for use_view in (True, False):
        try:
            opt = DB.Options()
            opt.ComputeReferences = True
            opt.IncludeNonVisibleObjects = False
            if use_view and view is not None:
                opt.View = view
            else:
                opt.DetailLevel = DB.ViewDetailLevel.Fine
            _collect_from_geom(elem.get_Geometry(opt), None)
        except Exception:
            pass
        if faces:
            break

    return faces


def extract_curtain_wall_opening(doc, view, cw_data, enable_multipanel):
    """Extract Layer 1 (total clear W) & Layer 2 (panels + mullions) for a Curtain Wall."""
    wall = cw_data['wall']
    cg = wall.CurtainGrid
    if cg is None:
        return None

    u_vec = cw_data['u_vec']
    v_vec = cw_data['v_vec']
    cw_u_min = cw_data['u_min']
    cw_u_max = cw_data['u_max']
    cut_z = _get_view_cut_z(view)

    # Collect view-visible mullion ids for safety
    vis_mullion_ids = set(
        get_id_val(e.Id)
        for e in (
            DB.FilteredElementCollector(doc, view.Id)
            .OfCategory(DB.BuiltInCategory.OST_CurtainWallMullions)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    )

    mullion_ids = []
    try:
        mullion_ids = list(cg.GetMullionIds())
    except Exception:
        mullion_ids = []

    vertical_mullions = []
    for mid in mullion_ids:
        if vis_mullion_ids and get_id_val(mid) not in vis_mullion_ids:
            continue
        m = doc.GetElement(mid)
        if m is None:
            continue

        # Identify vertical mullions (not horizontal transoms)
        is_vertical = False
        try:
            lc = getattr(m, 'LocationCurve', None)
            if isinstance(lc, DB.Line) and abs(lc.Direction.Z) > 0.9:
                is_vertical = True
        except Exception:
            pass
        if not is_vertical:
            try:
                loc = m.Location
                if isinstance(loc, DB.LocationCurve) and isinstance(loc.Curve, DB.Line):
                    if abs(loc.Curve.Direction.Z) > 0.9:
                        is_vertical = True
            except Exception:
                pass

        bb = None
        try:
            bb = m.get_BoundingBox(view) or m.get_BoundingBox(None)
        except Exception:
            bb = None

        if bb is not None:
            u0, u1, _, _ = bbox_uv_bounds((bb.Min.X, bb.Min.Y, bb.Max.X, bb.Max.Y), u_vec, v_vec)
            u_span = u1 - u0
            z_span = bb.Max.Z - bb.Min.Z
            if not is_vertical:
                # Vertical mullions are narrow along u (<= 300mm) and tall along Z (>= 250mm)
                if u_span <= mm_to_feet(300.0) and z_span >= mm_to_feet(250.0):
                    is_vertical = True
            else:
                if u_span > mm_to_feet(350.0):
                    is_vertical = False
            # Ensure vertical mullion intersects plan cut-plane band
            if is_vertical and cut_z is not None:
                if bb.Max.Z < cut_z - mm_to_feet(300.0) or bb.Min.Z > cut_z + mm_to_feet(300.0):
                    is_vertical = False

        if not is_vertical:
            continue

        faces = _extract_element_vertical_faces_along_u(m, u_vec, view)
        if len(faces) < 2:
            continue
        faces.sort(key=lambda x: x[0])
        u_lo, ref_lo = faces[0]
        u_hi, ref_hi = faces[-1]
        if (u_hi - u_lo) < mm_to_feet(5.0) or (u_hi - u_lo) > mm_to_feet(350.0):
            continue
        vertical_mullions.append({
            'id_val': get_id_val(mid),
            'u_lo': u_lo,
            'ref_lo': ref_lo,
            'u_hi': u_hi,
            'ref_hi': ref_hi,
            'u_mid': 0.5 * (u_lo + u_hi),
            'width': u_hi - u_lo,
        })

    # Merge stacked vertical mullions on the same vertical grid line (e.g. split by a transom)
    vertical_mullions.sort(key=lambda x: x['u_mid'])
    merged_mullions = []
    same_col_tol = mm_to_feet(10.0)
    for vm in vertical_mullions:
        if merged_mullions and abs(vm['u_mid'] - merged_mullions[-1]['u_mid']) <= same_col_tol:
            continue
        merged_mullions.append(vm)

    if len(merged_mullions) >= 2:
        border_tol = mm_to_feet(120.0)
        first_m = merged_mullions[0]
        last_m = merged_mullions[-1]

        # Border mullions sit at CW ends -> use their INNER faces (matches PDF W2950 & 600|50|...|400)
        if abs(first_m['u_lo'] - cw_u_min) <= border_tol:
            start_ref = (first_m['u_hi'], first_m['ref_hi'])
            inner_start_idx = 1
        else:
            start_ref = (first_m['u_lo'], first_m['ref_lo'])
            inner_start_idx = 0

        if abs(last_m['u_hi'] - cw_u_max) <= border_tol:
            end_ref = (last_m['u_lo'], last_m['ref_lo'])
            inner_end_idx = len(merged_mullions) - 1
        else:
            end_ref = (last_m['u_hi'], last_m['ref_hi'])
            inner_end_idx = len(merged_mullions)

        if end_ref[0] - start_ref[0] < mm_to_feet(100.0):
            return None

        layer1 = [start_ref, end_ref]
        layer2 = None
        if enable_multipanel and inner_end_idx > inner_start_idx:
            l2 = [start_ref]
            for vm in merged_mullions[inner_start_idx:inner_end_idx]:
                l2.append((vm['u_lo'], vm['ref_lo']))
                l2.append((vm['u_hi'], vm['ref_hi']))
            l2.append(end_ref)
            if len(l2) >= 4:
                layer2 = l2

        return {
            'id_val': cw_data['id_val'],
            'element': wall,
            'category': 'CurtainWall',
            'kind': 'curtain_wall',
            'host_wall': cw_data,
            'orient_key': cw_data['orient_key'],
            'u_vec': u_vec,
            'v_vec': v_vec,
            'v_coord': cw_data['v_wall_center'],
            'wall_width': cw_data['width'],
            'is_exterior': (cw_data['role'] == 'EXTERIOR_MAIN'),
            'ext_out_sign': cw_data['ext_out_sign'],
            'facing_v_sign': 0,
            'layer1': layer1,
            'layer2': layer2,
            't_lo': layer1[0][0],
            't_hi': layer1[-1][0],
        }

    # Fallback: Curtain Wall without vertical mullions -> try Curtain Panels faces
    panel_faces = []
    try:
        for pid in cg.GetPanelIds():
            pe = doc.GetElement(pid)
            if pe is None:
                continue
            pfaces = _extract_element_vertical_faces_along_u(pe, u_vec, view)
            panel_faces.extend(pfaces)
    except Exception:
        pass

    if len(panel_faces) >= 2:
        panel_faces.sort(key=lambda x: x[0])
        if panel_faces[-1][0] - panel_faces[0][0] >= mm_to_feet(100.0):
            layer1 = [panel_faces[0], panel_faces[-1]]
            return {
                'id_val': cw_data['id_val'],
                'element': wall,
                'category': 'CurtainWall',
                'kind': 'curtain_wall',
                'host_wall': cw_data,
                'orient_key': cw_data['orient_key'],
                'u_vec': u_vec,
                'v_vec': v_vec,
                'v_coord': cw_data['v_wall_center'],
                'wall_width': cw_data['width'],
                'is_exterior': (cw_data['role'] == 'EXTERIOR_MAIN'),
                'ext_out_sign': cw_data['ext_out_sign'],
                'facing_v_sign': 0,
                'layer1': layer1,
                'layer2': None,
                't_lo': layer1[0][0],
                't_hi': layer1[-1][0],
            }

    return None


# ---------------------------------------------------------------------------
# Main View Context & Opening Collector
# ---------------------------------------------------------------------------

def collect_door_window_context(doc, view, z_elev, cfg):
    """Collect Grids, Rooms, Columns, Walls, Curtain Walls, and all resolved Openings in view."""
    grids = collect_straight_grids(doc, view)
    rooms = collect_rooms_for_view(doc, view)
    columns = collect_columns_in_view(doc, view)
    basic_walls, curtain_walls = collect_walls_and_curtains(doc, view, grids)
    building_bbox = classify_walls_and_curtains(basic_walls, curtain_walls, rooms, columns)

    wall_by_id = dict((w['id_val'], w) for w in basic_walls)
    cw_ids = set(cw['id_val'] for cw in curtain_walls)

    opening_resolver = FamilyOpeningRefResolver(doc, view, grids, z_elev)

    openings = []
    skipped = []

    inc_doors = cfg.get('include_doors', True)
    inc_windows = cfg.get('include_windows', True)
    inc_curtain = cfg.get('include_curtain', True)
    en_sliding = cfg.get('dim_sliding_clear', True)
    en_multi = cfg.get('dim_multipanel', True)

    cat_jobs = []
    if inc_doors:
        cat_jobs.append((DB.BuiltInCategory.OST_Doors, 'Door', True))
    if inc_windows:
        cat_jobs.append((DB.BuiltInCategory.OST_Windows, 'Window', False))

    for bic, cat_label, is_door in cat_jobs:
        elems = (
            DB.FilteredElementCollector(doc, view.Id)
            .OfCategory(bic)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        for el in elems:
            if not isinstance(el, DB.FamilyInstance):
                continue

            # Skip Curtain Wall Panels modeled in Door/Window category (handled by Curtain Wall)
            host = getattr(el, 'Host', None)
            if host is not None:
                hid = get_id_val(host.Id)
                if hid in cw_ids:
                    continue
                if isinstance(host, DB.Wall):
                    try:
                        if host.WallType.Kind == DB.WallKind.Curtain or host.CurtainGrid is not None:
                            continue
                    except Exception:
                        pass

            # Skip nested sub-components (their super-component handles the assembly)
            try:
                if el.SuperComponent is not None:
                    continue
            except Exception:
                pass

            loc = el.Location
            if not isinstance(loc, DB.LocationPoint):
                continue
            loc_pt = loc.Point

            host_w = wall_by_id.get(get_id_val(host.Id)) if host is not None else None
            if host_w is not None:
                orient_key = host_w['orient_key']
                u_vec = host_w['u_vec']
                v_vec = host_w['v_vec']
                v_coord = host_w['v_core_center']
                wall_w = host_w['width']
                is_ext = (host_w['role'] == 'EXTERIOR_MAIN')
                ext_out_sign = host_w['ext_out_sign']
            else:
                hand = normalize_xy(getattr(el, 'HandOrientation', None) or DB.XYZ(1.0, 0.0, 0.0))
                if hand is None:
                    continue
                orient_key, u_vec, v_vec = get_orientation_frame(hand)
                v_coord = proj_v(loc_pt, v_vec)
                wall_w = mm_to_feet(120.0)
                is_ext = False
                ext_out_sign = 0

            t_loc = proj_u(loc_pt, u_vec)
            res = opening_resolver.resolve(
                el, u_vec, v_vec, t_loc, v_coord, is_door, en_sliding, en_multi
            )
            if res is None:
                fam, typ = _get_family_type_names(el)
                skipped.append((
                    get_id_val(el.Id),
                    u"{} '{} / {}': không tìm thấy mặt tham chiếu hợp lệ.".format(cat_label, fam, typ),
                ))
                continue

            facing_v_sign = 0
            try:
                facing = normalize_xy(el.FacingOrientation)
                if facing is not None:
                    dot_f = facing.DotProduct(v_vec)
                    if abs(dot_f) > 0.5:
                        facing_v_sign = 1 if dot_f > 0.0 else -1
            except Exception:
                pass

            l1 = res['layer1']
            l2 = res['layer2']
            openings.append({
                'id_val': get_id_val(el.Id),
                'element': el,
                'category': cat_label,
                'kind': res['kind'],
                'host_wall': host_w,
                'orient_key': orient_key,
                'u_vec': u_vec,
                'v_vec': v_vec,
                'v_coord': v_coord,
                'wall_width': wall_w,
                'is_exterior': is_ext,
                'ext_out_sign': ext_out_sign,
                'facing_v_sign': facing_v_sign,
                'layer1': l1,
                'layer2': l2,
                'sliding_clear_interval': res.get('sliding_clear_interval'),
                't_lo': l1[0][0],
                't_hi': l1[-1][0],
            })

    if inc_curtain:
        for cw in curtain_walls:
            cw_op = extract_curtain_wall_opening(doc, view, cw, en_multi)
            if cw_op is not None:
                openings.append(cw_op)
            else:
                skipped.append((
                    cw['id_val'],
                    u"Curtain Wall '{}': không trích xuất được mặt tham chiếu đố/cánh.".format(cw['type_name']),
                ))

    return {
        'grids': grids,
        'rooms': rooms,
        'columns': columns,
        'walls': basic_walls,
        'curtain_walls': curtain_walls,
        'building_bbox': building_bbox,
        'openings': openings,
        'skipped': skipped,
    }
