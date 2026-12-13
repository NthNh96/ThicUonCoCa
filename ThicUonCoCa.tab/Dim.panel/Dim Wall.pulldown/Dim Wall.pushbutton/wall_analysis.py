# -*- coding: utf-8 -*-
"""Geometry, Room, Grid, Column analysis & Reference resolver for Auto Dim Wall (Revit 2024)."""
from __future__ import division, print_function

import math
from pyrevit import DB

from revit_compat import (
    get_element_name,
    get_id_val,
    mm_to_feet,
)
from geom_utils import (
    get_wall_line_info,
    normalize_xy,
)


# ---------------------------------------------------------------------------
# Orientation & 2D projection helpers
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
    # Bucket to 2-degree increments to keep slightly angled walls grouped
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
    """Project 2D XY point onto unit vector u_vec."""
    return pt.X * u_vec.X + pt.Y * u_vec.Y


def proj_v(pt, v_vec):
    """Project 2D XY point onto unit vector v_vec."""
    return pt.X * v_vec.X + pt.Y * v_vec.Y


def uv_to_xyz(u_val, v_val, u_vec, v_vec, z_elev):
    """Reconstruct DB.XYZ from (u_val, v_val) in frame (u_vec, v_vec) at z_elev."""
    return DB.XYZ(
        u_val * u_vec.X + v_val * v_vec.X,
        u_val * u_vec.Y + v_val * v_vec.Y,
        z_elev,
    )


def _point_to_segment_dist_2d(px, py, ax, ay, bx, by):
    """Return 2D Euclidean distance from point (px, py) to segment (ax, ay)-(bx, by)."""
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
    """Return 2D distance from point to axis-aligned bbox (xmin, ymin, xmax, ymax)."""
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
    """Approximate 2D distance between segment and axis-aligned bbox via dense sampling."""
    xmin, ymin, xmax, ymax = bbox
    # Quick AABB reject check
    if max(ax, bx) < xmin - 10.0 and min(ax, bx) > xmax + 10.0:
        pass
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
    # Also check bbox corners against segment (in case segment passes near a corner)
    for cx, cy in ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)):
        d = _point_to_segment_dist_2d(cx, cy, ax, ay, bx, by)
        if d < best:
            best = d
    return best


def _interval_overlap(a0, a1, b0, b1):
    """Return overlap length of [a0, a1] and [b0, b1] (0.0 if disjoint)."""
    lo = max(min(a0, a1), min(b0, b1))
    hi = min(max(a0, a1), max(b0, b1))
    return max(0.0, hi - lo)


def _union_overlap_length(u0, u1, intervals):
    """Return total overlap length of [u0, u1] with the union of 1D intervals."""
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
    """Project 2D bbox (xmin, ymin, xmax, ymax) onto (u_vec, v_vec), returning (u0, u1, v0, v1)."""
    xmin, ymin, xmax, ymax = bbox
    u_vals = []
    v_vals = []
    for x, y in ((xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)):
        u_vals.append(x * u_vec.X + y * u_vec.Y)
        v_vals.append(x * v_vec.X + y * v_vec.Y)
    return (min(u_vals), max(u_vals), min(v_vals), max(v_vals))


# ---------------------------------------------------------------------------
# Collectors: Grids, Rooms, Columns
# ---------------------------------------------------------------------------

def collect_straight_grids(doc, view):
    """Collect all straight Grid elements visible in the active view."""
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
            'name': get_element_name(g),
            'orient_key': orient_key,
            'u_vec': u_vec,
            'v_vec': v_vec,
            'coord_v': coord_v,
            'u_min': min(u0, u1),
            'u_max': max(u0, u1),
            'ref': DB.Reference(g),
        })
    return grids


def _polygon_signed_area(pts):
    """Return signed 2D area of polygon [(x, y), ...]."""
    n = len(pts)
    if n < 3:
        return 0.0
    area = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return 0.5 * area


def _point_in_ring(x, y, ring):
    """Ray-casting point-in-polygon test for a single 2D ring."""
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) if abs(yj - yi) > 1e-12 else 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def collect_rooms_for_view(doc, view):
    """Collect valid Rooms visible in view, falling back to same GenLevel if hidden."""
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
        bound_wall_ids = set()
        xmin = float('inf')
        ymin = float('inf')
        xmax = float('-inf')
        ymax = float('-inf')

        for loop in loops:
            ring = []
            for seg in loop:
                try:
                    eid = seg.ElementId
                    if eid is not None and get_id_val(eid) > 0:
                        bound_wall_ids.add(get_id_val(eid))
                except Exception:
                    pass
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

        if not rings:
            continue

        rooms.append({
            'id_val': get_id_val(r.Id),
            'room': r,
            'area': r.Area,
            'rings': rings,
            'bbox': (xmin, ymin, xmax, ymax),
            'bound_wall_ids': bound_wall_ids,
        })
    return rooms


def find_room_at_xy(x, y, rooms):
    """Return room id_val containing point (x, y), or None if outside all rooms."""
    for rm in rooms:
        xmin, ymin, xmax, ymax = rm['bbox']
        if x < xmin or x > xmax or y < ymin or y > ymax:
            continue
        # XOR across outer boundary and inner hole rings
        inside = False
        for ring in rm['rings']:
            if _point_in_ring(x, y, ring):
                inside = not inside
        if inside:
            return rm['id_val']
    return None


def _get_view_cut_z(view):
    """Return approximate plan cut Z elevation for filtering linked columns."""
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


def collect_columns_in_view(doc, view):
    """Collect Structural Columns and Architectural Columns visible in active view (incl. links)."""
    columns = []
    for bic in (
        DB.BuiltInCategory.OST_StructuralColumns,
        DB.BuiltInCategory.OST_Columns,
    ):
        elems = (
            DB.FilteredElementCollector(doc, view.Id)
            .OfCategory(bic)
            .WhereElementIsNotElementType()
            .ToElements()
        )
        for col in elems:
            bb = None
            try:
                bb = col.get_BoundingBox(view)
            except Exception:
                bb = None
            if bb is None:
                try:
                    bb = col.get_BoundingBox(None)
                except Exception:
                    bb = None
            if bb is None:
                continue
            xmin = min(bb.Min.X, bb.Max.X)
            ymin = min(bb.Min.Y, bb.Max.Y)
            xmax = max(bb.Min.X, bb.Max.X)
            ymax = max(bb.Min.Y, bb.Max.Y)
            if (xmax - xmin) < 1e-4 or (ymax - ymin) < 1e-4:
                continue
            columns.append({
                'id_val': get_id_val(col.Id),
                'column': col,
                'bbox': (xmin, ymin, xmax, ymax),
                'cx': 0.5 * (xmin + xmax),
                'cy': 0.5 * (ymin + ymax),
                'dx': xmax - xmin,
                'dy': ymax - ymin,
            })

    # Also check visible RevitLinkInstances for structural/architectural columns cutting this plan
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

        for bic in (
            DB.BuiltInCategory.OST_StructuralColumns,
            DB.BuiltInCategory.OST_Columns,
        ):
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
                xs = []
                ys = []
                zs = []
                for ix in (bb.Min.X, bb.Max.X):
                    for iy in (bb.Min.Y, bb.Max.Y):
                        for iz in (bb.Min.Z, bb.Max.Z):
                            pt = tf.OfPoint(DB.XYZ(ix, iy, iz))
                            xs.append(pt.X)
                            ys.append(pt.Y)
                            zs.append(pt.Z)
                zmin, zmax = min(zs), max(zs)
                if cut_z is not None:
                    if cut_z < zmin - mm_to_feet(300.0) or cut_z > zmax + mm_to_feet(300.0):
                        continue
                xmin, xmax = min(xs), max(xs)
                ymin, ymax = min(ys), max(ys)
                if (xmax - xmin) < 1e-4 or (ymax - ymin) < 1e-4:
                    continue
                columns.append({
                    'id_val': 'link_{}_{}'.format(link_id, get_id_val(col.Id)),
                    'column': col,
                    'bbox': (xmin, ymin, xmax, ymax),
                    'cx': 0.5 * (xmin + xmax),
                    'cy': 0.5 * (ymin + ymax),
                    'dx': xmax - xmin,
                    'dy': ymax - ymin,
                })

    return columns


# ---------------------------------------------------------------------------
# Wall geometry, core centerline, side faces & Grid matching
# ---------------------------------------------------------------------------

def _extract_wall_side_faces_v(wall, v_vec):
    """Return (v_ext, ext_ref, v_int, int_ref) using HostObjectUtils.GetSideFaces."""
    v_ext = None
    ext_ref = None
    v_int = None
    int_ref = None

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
                    v_ext = v_val
                    ext_ref = ref
                else:
                    v_int = v_val
                    int_ref = ref
        except Exception:
            continue

    return v_ext, ext_ref, v_int, int_ref


def _compute_core_center_v(wall, v_ext, v_int, v_wall_center):
    """Compute v coordinate of wall Core Centerline using CompoundStructure."""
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


def _match_wall_to_grid(wall_data, grids):
    """Match wall to a parallel Grid if Location Line is CoreCenterline and coincides with Grid."""
    if not wall_data['is_core_centerline_loc']:
        return None

    tol_v = mm_to_feet(10.0)
    span_tol_u = mm_to_feet(2000.0)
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
    """Safely obtain WallType name (Unicode) in Revit 2024."""
    names = []
    try:
        wt = wall.WallType
        if wt is not None:
            try:
                p = wt.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
                if p and p.HasValue:
                    s = p.AsString()
                    if s:
                        names.append(s)
            except Exception:
                pass
            try:
                s = get_element_name(wt)
                if s:
                    names.append(s)
            except Exception:
                pass
    except Exception:
        pass
    try:
        s = get_element_name(wall)
        if s:
            names.append(s)
    except Exception:
        pass
    for s in names:
        if s:
            return s
    return u''


def collect_analyzed_walls(doc, view, grids):
    """Collect straight solid walls in active view with orientation, core center & grid match."""
    raw_walls = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfCategory(DB.BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    min_len_ft = mm_to_feet(50.0)
    walls = []

    for wall in raw_walls:
        info = get_wall_line_info(wall)
        if info is None or info['is_curtain']:
            continue
        if info['length'] < min_len_ft:
            continue

        p0 = info['p0']
        p1 = info['p1']
        dir_vec = info['dir_vec']
        orient_key, u_vec, v_vec = get_orientation_frame(dir_vec)

        u0 = proj_u(p0, u_vec)
        u1 = proj_u(p1, u_vec)
        u_min = min(u0, u1)
        u_max = max(u0, u1)

        loc_line_int = -1
        try:
            p_loc = wall.get_Parameter(DB.BuiltInParameter.WALL_KEY_REF_PARAM)
            if p_loc and p_loc.HasValue:
                loc_line_int = p_loc.AsInteger()
        except Exception:
            loc_line_int = -1

        is_core_loc = (loc_line_int == int(DB.WallLocationLine.CoreCenterline))

        is_room_bounding = True
        try:
            p_rb = wall.get_Parameter(DB.BuiltInParameter.WALL_ATTR_ROOM_BOUNDING)
            if p_rb and p_rb.HasValue:
                is_room_bounding = bool(p_rb.AsInteger())
        except Exception:
            is_room_bounding = True

        wall_function = DB.WallFunction.Interior
        is_basic_wall = True
        try:
            if wall.WallType is not None:
                wall_function = wall.WallType.Function
                try:
                    is_basic_wall = (wall.WallType.Kind == DB.WallKind.Basic)
                except Exception:
                    is_basic_wall = True
        except Exception:
            pass

        type_name = _get_wall_type_name(wall)
        is_gaiheki = bool(is_basic_wall and (u'外壁' in type_name))

        v_ext, ext_ref, v_int, int_ref = _extract_wall_side_faces_v(wall, v_vec)
        if v_ext is not None and v_int is not None:
            v_wall_center = 0.5 * (v_ext + v_int)
        else:
            v_wall_center = 0.5 * (proj_v(p0, v_vec) + proj_v(p1, v_vec))

        v_core_center = _compute_core_center_v(wall, v_ext, v_int, v_wall_center)

        wall_bbox = None
        try:
            bb = wall.get_BoundingBox(view)
            if bb is None:
                bb = wall.get_BoundingBox(None)
            if bb is not None:
                wall_bbox = (
                    min(bb.Min.X, bb.Max.X),
                    min(bb.Min.Y, bb.Max.Y),
                    max(bb.Min.X, bb.Max.X),
                    max(bb.Min.Y, bb.Max.Y),
                )
        except Exception:
            wall_bbox = None
        if wall_bbox is None:
            half_w = info['width'] * 0.5
            pts_c = [
                uv_to_xyz(u_min, v_wall_center - half_w, u_vec, v_vec, 0.0),
                uv_to_xyz(u_min, v_wall_center + half_w, u_vec, v_vec, 0.0),
                uv_to_xyz(u_max, v_wall_center - half_w, u_vec, v_vec, 0.0),
                uv_to_xyz(u_max, v_wall_center + half_w, u_vec, v_vec, 0.0),
            ]
            wall_bbox = (
                min(pt.X for pt in pts_c),
                min(pt.Y for pt in pts_c),
                max(pt.X for pt in pts_c),
                max(pt.Y for pt in pts_c),
            )

        w_data = {
            'id_val': get_id_val(wall.Id),
            'wall': wall,
            'info': info,
            'p0': p0,
            'p1': p1,
            'bbox': wall_bbox,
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
            'is_core_centerline_loc': is_core_loc,
            'is_room_bounding': is_room_bounding,
            'wall_function': wall_function,
            'type_name': type_name,
            'is_gaiheki': is_gaiheki,
            'ext_out_sign': 0,
            'matched_grid': None,
            'room_pos': None,
            'room_neg': None,
            'room_side': 0,
            'has_both_rooms': False,
            'role': 'PARTITION_MAIN',
            'host_column': None,
            'host_exterior': None,
        }
        w_data['matched_grid'] = _match_wall_to_grid(w_data, grids)
        walls.append(w_data)

    return walls


def collect_curtain_wall_shells(doc, view):
    """Collect straight Curtain Walls visible in active view as outer shell references."""
    raw_walls = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfCategory(DB.BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    min_len_ft = mm_to_feet(100.0)
    shells = []
    for wall in raw_walls:
        info = get_wall_line_info(wall)
        if info is None or not info['is_curtain']:
            continue
        if info['length'] < min_len_ft:
            continue
        p0 = info['p0']
        p1 = info['p1']
        orient_key, u_vec, v_vec = get_orientation_frame(info['dir_vec'])
        u0 = proj_u(p0, u_vec)
        u1 = proj_u(p1, u_vec)
        v_center = 0.5 * (proj_v(p0, v_vec) + proj_v(p1, v_vec))
        shells.append({
            'id_val': get_id_val(wall.Id),
            'wall': wall,
            'p0': p0,
            'p1': p1,
            'orient_key': orient_key,
            'u_vec': u_vec,
            'v_vec': v_vec,
            'u_min': min(u0, u1),
            'u_max': max(u0, u1),
            'length': abs(u1 - u0),
            'width': info['width'],
            'v_wall_center': v_center,
            'is_curtain': True,
        })
    return shells


# ---------------------------------------------------------------------------
# Wall role classification (TH1 vs TH2)
# ---------------------------------------------------------------------------

def _compute_building_bbox(walls, rooms):
    """Compute overall XY bounding box across all walls and rooms."""
    xmin = float('inf')
    ymin = float('inf')
    xmax = float('-inf')
    ymax = float('-inf')
    for w in walls:
        for pt in (w['p0'], w['p1']):
            if pt.X < xmin:
                xmin = pt.X
            if pt.Y < ymin:
                ymin = pt.Y
            if pt.X > xmax:
                xmax = pt.X
            if pt.Y > ymax:
                ymax = pt.Y
    for rm in rooms:
        rx0, ry0, rx1, ry1 = rm['bbox']
        if rx0 < xmin:
            xmin = rx0
        if ry0 < ymin:
            ymin = ry0
        if rx1 > xmax:
            xmax = rx1
        if ry1 > ymax:
            ymax = ry1
    if xmin == float('inf'):
        return (0.0, 0.0, 0.0, 0.0)
    return (xmin, ymin, xmax, ymax)


def _probe_wall_rooms(w, rooms):
    """Sample points on +v and -v sides of wall to determine adjacent rooms."""
    if not rooms:
        return (None, None, 0, False)

    u_vec = w['u_vec']
    v_vec = w['v_vec']
    u0 = w['u_min']
    u1 = w['u_max']
    vc = w['v_wall_center']
    probe_dist = w['width'] * 0.5 + mm_to_feet(180.0)

    pos_votes = {}
    neg_votes = {}

    for frac in (0.25, 0.50, 0.75):
        u_s = u0 + (u1 - u0) * frac
        for sign, votes in ((1.0, pos_votes), (-1.0, neg_votes)):
            v_s = vc + sign * probe_dist
            pt = uv_to_xyz(u_s, v_s, u_vec, v_vec, 0.0)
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
    """Check if shooting a ray from wall midpoint along sign * v_vec hits any Room."""
    if not rooms:
        return False
    u_mid = 0.5 * (w['u_min'] + w['u_max'])
    vc = w['v_wall_center']
    u_vec = w['u_vec']
    v_vec = w['v_vec']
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
    """Return +1 or -1 pointing away from building_bbox center along w['v_vec']."""
    xmin, ymin, xmax, ymax = building_bbox
    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)
    u_mid = 0.5 * (w['u_min'] + w['u_max'])
    vc = w['v_wall_center']
    pt_pos = uv_to_xyz(u_mid, vc + 1.0, w['u_vec'], w['v_vec'], 0.0)
    pt_neg = uv_to_xyz(u_mid, vc - 1.0, w['u_vec'], w['v_vec'], 0.0)
    d_pos = (pt_pos.X - cx) ** 2 + (pt_pos.Y - cy) ** 2
    d_neg = (pt_neg.X - cx) ** 2 + (pt_neg.Y - cy) ** 2
    return 1 if d_pos >= d_neg else -1


def _has_different_room_between(w, other, rooms):
    """Return True only if a DIFFERENT Room (not w's own room) lies between parallel walls w and other.

    Important: Lining walls often have Room Bounding disabled, so the Room spills through the lining
    wall into the cavity against 外壁. That cavity shares the SAME room id as w's interior side and
    must NOT disqualify w from being a lining wall.
    """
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


def _determine_exterior_out_sign(ew, rooms, building_bbox, has_rooms):
    """Determine outward (+1 or -1 along ew['v_vec']) pointing outside building for an exterior wall."""
    if has_rooms:
        if ew['room_side'] != 0:
            return -ew['room_side']
        pos_hits = _ray_hits_room(ew, 1, rooms, building_bbox)
        neg_hits = _ray_hits_room(ew, -1, rooms, building_bbox)
        if pos_hits != neg_hits:
            return -1 if pos_hits else 1
    return _outward_sign_from_bbox(ew, building_bbox)


def classify_walls(walls, rooms, columns, curtain_shells=None):
    """Classify walls into EXTERIOR_MAIN (incl. 外壁), TH2_COLUMN_WRAP, TH2_LINING_WALL, PARTITION_MAIN."""
    if curtain_shells is None:
        curtain_shells = []
    building_bbox = _compute_building_bbox(walls, rooms)
    has_rooms = len(rooms) > 0

    # 1. Probe room adjacency for every wall
    for w in walls:
        r_pos, r_neg, r_side, has_both = _probe_wall_rooms(w, rooms)
        w['room_pos'] = r_pos
        w['room_neg'] = r_neg
        w['room_side'] = r_side
        w['has_both_rooms'] = has_both

    # 2. Explicitly mark all Basic Walls whose Type Name contains 外壁 as EXTERIOR_MAIN
    gaiheki_walls = []
    exterior_walls = []
    for w in walls:
        if w['is_gaiheki']:
            w['role'] = 'EXTERIOR_MAIN'
            w['ext_out_sign'] = _determine_exterior_out_sign(w, rooms, building_bbox, has_rooms)
            gaiheki_walls.append(w)
            exterior_walls.append(w)

    # Also precompute outward sign for Curtain Wall shells
    for cw in curtain_shells:
        cw_out = 0
        if has_rooms:
            pos_hits = _ray_hits_room(cw, 1, rooms, building_bbox)
            neg_hits = _ray_hits_room(cw, -1, rooms, building_bbox)
            if pos_hits != neg_hits:
                cw_out = -1 if pos_hits else 1
        if cw_out == 0:
            cw_out = _outward_sign_from_bbox(cw, building_bbox)
        cw['ext_out_sign'] = cw_out

    # 3. Identify TH2_COLUMN_WRAP (exclude 外壁 walls and grid-aligned main walls)
    col_tol = mm_to_feet(450.0)
    wrap_ext_u = mm_to_feet(700.0)
    max_wrap_len = mm_to_feet(2000.0)

    for w in walls:
        if w['is_gaiheki']:
            continue
        if w['matched_grid'] is not None:
            continue
        if w['has_both_rooms']:
            continue
        if not columns:
            continue

        p0 = w['p0']
        p1 = w['p1']
        best_col = None
        best_col_dist = col_tol + 1.0
        best_out_from_col = 0

        same_room_both_sides = (w['room_pos'] is not None and w['room_pos'] == w['room_neg'])

        for col in columns:
            dist = _segment_to_bbox_dist_2d(p0.X, p0.Y, p1.X, p1.Y, col['bbox'])
            if dist > col_tol:
                continue

            col_u0, col_u1, col_v0, col_v1 = bbox_uv_bounds(
                col['bbox'], w['u_vec'], w['v_vec']
            )
            col_u_span = max(col_u1 - col_u0, mm_to_feet(100.0))
            col_v_span = max(col_v1 - col_v0, mm_to_feet(100.0))
            col_v = 0.5 * (col_v0 + col_v1)

            # Wall must lie outside the column core (exclude partitions piercing column center)
            if abs(w['v_wall_center'] - col_v) < 0.35 * col_v_span:
                continue

            # Wall must stay localized around this column along u
            if w['length'] > max(col_u_span + mm_to_feet(1200.0), max_wrap_len):
                continue
            if w['u_min'] < col_u0 - wrap_ext_u or w['u_max'] > col_u1 + wrap_ext_u:
                continue

            # Wall must meaningfully span alongside the column face (distinguishes from lining wall)
            ov_col = _interval_overlap(
                w['u_min'], w['u_max'],
                col_u0 - mm_to_feet(50.0), col_u1 + mm_to_feet(50.0),
            )
            if ov_col < 0.45 * min(col_u_span, w['length']):
                continue

            out_from_col = 1 if w['v_wall_center'] >= col_v else -1

            if has_rooms:
                if w['room_side'] != 0:
                    if w['room_side'] != out_from_col:
                        continue
                elif same_room_both_sides:
                    # Non-room-bounding wrap wall completely inside a Room: valid!
                    pass
                else:
                    if w['wall_function'] == DB.WallFunction.Exterior:
                        continue
                    in_bbox_sign = -_outward_sign_from_bbox(w, building_bbox)
                    if (
                        not _ray_hits_room(w, out_from_col, rooms, building_bbox)
                        and out_from_col != in_bbox_sign
                    ):
                        continue
            else:
                if w['wall_function'] == DB.WallFunction.Exterior:
                    continue

            if dist < best_col_dist:
                best_col_dist = dist
                best_col = col
                best_out_from_col = out_from_col

        if best_col is not None:
            w['role'] = 'TH2_COLUMN_WRAP'
            w['host_column'] = best_col
            w['room_side'] = best_out_from_col

    # 4. Identify additional EXTERIOR_MAIN (for outer walls not named 外壁),
    #    ensuring walls parallel & inside 外壁 / curtain walls / outer walls are NOT swallowed!
    shell_candidates = [w for w in walls if w['role'] != 'TH2_COLUMN_WRAP'] + list(curtain_shells)
    lining_max_dist = mm_to_feet(650.0)
    lining_min_dist = mm_to_feet(10.0)

    for w in walls:
        if w['role'] in ('EXTERIOR_MAIN', 'TH2_COLUMN_WRAP'):
            continue

        # First check if w sits right inside an explicit 外壁 or Curtain Wall -> reserve for TH2_LINING_WALL
        near_explicit_outer = False
        if w['matched_grid'] is None and not w['has_both_rooms']:
            for ew in (gaiheki_walls + list(curtain_shells)):
                if ew['orient_key'] != w['orient_key']:
                    continue
                dv = ew['v_wall_center'] - w['v_wall_center']
                dist = abs(dv)
                if dist <= lining_min_dist or dist > lining_max_dist:
                    continue
                in_dir = -1 if dv > 0.0 else 1
                if ew.get('ext_out_sign', 0) != 0 and in_dir != -ew['ext_out_sign']:
                    continue
                ov = _interval_overlap(w['u_min'], w['u_max'], ew['u_min'], ew['u_max'])
                if ov > mm_to_feet(20.0):
                    # Long lining walls can span across multiple rooms along 外壁,
                    # so only check room separation for distant non-外壁 shells.
                    if ew.get('is_gaiheki', False) or not _has_different_room_between(w, ew, rooms):
                        near_explicit_outer = True
                        break
        if near_explicit_outer:
            continue

        is_ext_cand = False
        out_sign = 0

        if w['wall_function'] == DB.WallFunction.Exterior:
            is_ext_cand = True
            out_sign = _determine_exterior_out_sign(w, rooms, building_bbox, has_rooms)
        elif has_rooms and not w['has_both_rooms']:
            if w['room_side'] != 0:
                cand_out = -w['room_side']
                if not _ray_hits_room(w, cand_out, rooms, building_bbox):
                    is_ext_cand = True
                    out_sign = cand_out
            else:
                pos_hits = _ray_hits_room(w, 1, rooms, building_bbox)
                neg_hits = _ray_hits_room(w, -1, rooms, building_bbox)
                if pos_hits != neg_hits:
                    is_ext_cand = True
                    out_sign = -1 if pos_hits else 1

        if not is_ext_cand:
            continue

        is_shielded_by_outer = False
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
                ov = _interval_overlap(w['u_min'], w['u_max'], other['u_min'], other['u_max'])
                if ov <= mm_to_feet(20.0):
                    continue
                if _has_different_room_between(w, other, rooms):
                    continue
                outer_ivs.append((other['u_min'], other['u_max']))

            if outer_ivs and w['length'] > 1e-6:
                outer_ov = _union_overlap_length(w['u_min'], w['u_max'], outer_ivs)
                if (outer_ov / w['length']) >= 0.25 or outer_ov >= mm_to_feet(150.0):
                    is_shielded_by_outer = True

        if not is_shielded_by_outer:
            w['role'] = 'EXTERIOR_MAIN'
            w['ext_out_sign'] = out_sign
            exterior_walls.append(w)

    # 5. Identify ALL TH2_LINING_WALL: parallel walls located inside the building close to 外壁
    #    (with fallback to other EXTERIOR_MAIN and Curtain Wall shells)
    outer_shells = exterior_walls + list(curtain_shells)

    for w in walls:
        if w['role'] in ('EXTERIOR_MAIN', 'TH2_COLUMN_WRAP'):
            continue
        if w['matched_grid'] is not None:
            continue
        if w['has_both_rooms']:
            continue

        # Check matching against 外壁 first (highest priority), then general outer shells
        matched_shell = None
        matched_in_dir = 0

        shell_tiers = [gaiheki_walls, outer_shells] if gaiheki_walls else [outer_shells]
        for tier_shells in shell_tiers:
            by_side = {1: [], -1: []}
            for ew in tier_shells:
                if ew['orient_key'] != w['orient_key']:
                    continue
                dv = ew['v_wall_center'] - w['v_wall_center']
                dist = abs(dv)
                if dist <= lining_min_dist or dist > lining_max_dist:
                    continue
                in_dir = -1 if dv > 0.0 else 1

                # Verify w sits on the INSIDE of the building relative to ew (not outside)
                ew_out = ew.get('ext_out_sign', 0)
                if ew_out != 0 and in_dir != -ew_out:
                    continue

                ov = _interval_overlap(w['u_min'], w['u_max'], ew['u_min'], ew['u_max'])
                if ov <= mm_to_feet(20.0):
                    continue
                # For explicit 外壁 walls, a lining wall may span continuously across adjacent rooms,
                # so do NOT discard it via _has_different_room_between.
                if (not ew.get('is_gaiheki', False)) and _has_different_room_between(w, ew, rooms):
                    continue
                by_side[in_dir].append((dist, ew))

            best_in_dir = 0
            best_ov = 0.0
            best_ew = None
            for in_dir in (1, -1):
                cands = by_side[in_dir]
                if not cands:
                    continue
                ov_len = _union_overlap_length(
                    w['u_min'], w['u_max'],
                    [(ew['u_min'], ew['u_max']) for _, ew in cands],
                )
                if ov_len > best_ov:
                    best_ov = ov_len
                    best_in_dir = in_dir
                    best_ew = min(cands, key=lambda item: item[0])[1]

            if best_ew is not None and w['length'] > 1e-6:
                if (best_ov / w['length']) >= 0.25 or best_ov >= mm_to_feet(150.0):
                    matched_shell = best_ew
                    matched_in_dir = best_in_dir
                    break

        if matched_shell is not None:
            w['role'] = 'TH2_LINING_WALL'
            w['host_exterior'] = matched_shell
            # Always point room_side inward away from 外壁 so face dim picks the interior finish face
            w['room_side'] = matched_in_dir
            continue

        # 6. Otherwise PARTITION_MAIN
        w['role'] = 'PARTITION_MAIN'

    return building_bbox


def get_th2_room_face_ref(wall_data):
    """Return (v_face, Reference) of the finish face facing into the Room for TH2."""
    v_ext = wall_data['v_ext']
    ext_ref = wall_data['ext_ref']
    v_int = wall_data['v_int']
    int_ref = wall_data['int_ref']
    room_side = wall_data['room_side']

    candidates = []
    if v_ext is not None and ext_ref is not None:
        candidates.append((v_ext, ext_ref))
    if v_int is not None and int_ref is not None:
        candidates.append((v_int, int_ref))

    if not candidates:
        return (None, None)
    if len(candidates) == 1:
        return candidates[0]

    if room_side >= 0:
        return max(candidates, key=lambda item: item[0])
    return min(candidates, key=lambda item: item[0])


# ---------------------------------------------------------------------------
# Self-calibrating Wall Centerline Reference Resolver (Revit 2024 safe)
# ---------------------------------------------------------------------------

class WallCenterlineRefResolver(object):
    """Obtain valid DB.Reference for wall Core/Wall Centerline in Revit 2024."""

    STRATEGIES = ('core_9999', 'center_9999', 'wall_elem', 'nonvis_line')

    def __init__(self, doc, view):
        self.doc = doc
        self.view = view
        self.preferred_strategy = None

    def _try_strategy(self, wall_data, strategy):
        wall = wall_data['wall']
        uid = wall.UniqueId

        if strategy == 'core_9999':
            try:
                return DB.Reference.ParseFromStableRepresentation(
                    self.doc, '{}:-9999:4'.format(uid)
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
        """Test strategies via SubTransaction + RollBack to pick exact Core/Centerline ref."""
        sample_wall = None
        anchor_ref = None
        anchor_v = None
        min_gap = mm_to_feet(300.0)

        for w in walls:
            if w['matched_grid'] is not None:
                continue
            for g in grids:
                if g['orient_key'] == w['orient_key']:
                    if abs(w['v_core_center'] - g['coord_v']) >= min_gap:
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
            self.preferred_strategy = 'core_9999'
            return

        expected_core = abs(sample_wall['v_core_center'] - anchor_v)
        expected_wall = abs(sample_wall['v_wall_center'] - anchor_v)
        tol = mm_to_feet(2.0)

        u_mid = 0.5 * (sample_wall['u_min'] + sample_wall['u_max'])
        u_vec = sample_wall['u_vec']
        v_vec = sample_wall['v_vec']
        p_a = uv_to_xyz(u_mid, anchor_v, u_vec, v_vec, z_elev)
        p_b = uv_to_xyz(u_mid, sample_wall['v_core_center'], u_vec, v_vec, z_elev)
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

        self.preferred_strategy = fallback_strategy if fallback_strategy is not None else 'core_9999'

    def get_ref(self, wall_data):
        """Return (coord_v, DB.Reference, is_grid) for a wall."""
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

        # Ultimate fallback to side face closest to core center
        if wall_data['ext_ref'] is not None and wall_data['int_ref'] is not None:
            if abs(wall_data['v_ext'] - wall_data['v_core_center']) <= abs(wall_data['v_int'] - wall_data['v_core_center']):
                return (wall_data['v_ext'], wall_data['ext_ref'], False)
            return (wall_data['v_int'], wall_data['int_ref'], False)
        if wall_data['ext_ref'] is not None:
            return (wall_data['v_ext'], wall_data['ext_ref'], False)
        if wall_data['int_ref'] is not None:
            return (wall_data['v_int'], wall_data['int_ref'], False)
        return (None, None, False)


# ---------------------------------------------------------------------------
# Main context builder
# ---------------------------------------------------------------------------

def collect_existing_linear_dims(doc, view):
    """Collect all linear DB.Dimension currently visible in active view for deduplication."""
    raw_dims = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfClass(DB.Dimension)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    existing = []
    for d in raw_dims:
        try:
            curve = d.Curve
        except Exception:
            continue
        if not isinstance(curve, DB.Line):
            continue
        ldir = normalize_xy(curve.Direction)
        if ldir is None:
            continue
        orient_key, u_vec, v_vec = get_orientation_frame(ldir)
        line_pos = proj_v(curve.Origin, v_vec)

        elem_ids = set()
        stable_reps = set()
        try:
            for ref in d.References:
                eid = ref.ElementId
                if eid is not None:
                    val = get_id_val(eid)
                    if val > 0:
                        elem_ids.add(val)
                try:
                    srep = ref.ConvertToStableRepresentation(doc)
                    if srep:
                        stable_reps.add(srep)
                except Exception:
                    pass
        except Exception:
            pass

        if len(elem_ids) < 2 and len(stable_reps) < 2:
            continue

        # Estimate span along u from segment origins & values
        t_points = []
        try:
            if d.NumberOfSegments > 0:
                for seg in d.Segments:
                    if seg.Origin is not None and seg.Value is not None:
                        tm = proj_u(seg.Origin, u_vec)
                        hv = 0.5 * seg.Value
                        t_points.append(tm - hv)
                        t_points.append(tm + hv)
            else:
                if d.Origin is not None and d.Value is not None:
                    tm = proj_u(d.Origin, u_vec)
                    hv = 0.5 * d.Value
                    t_points.append(tm - hv)
                    t_points.append(tm + hv)
        except Exception:
            pass

        t_min = min(t_points) if t_points else None
        t_max = max(t_points) if t_points else None

        existing.append({
            'id_val': get_id_val(d.Id),
            'orient_key': orient_key,
            'u_vec': u_vec,
            'v_vec': v_vec,
            'line_pos': line_pos,
            't_min': t_min,
            't_max': t_max,
            'elem_ids': elem_ids,
            'stable_reps': stable_reps,
        })
    return existing


def collect_view_context(doc, view):
    """Collect and classify all Grids, Rooms, Columns, and straight Walls in active view."""
    grids = collect_straight_grids(doc, view)
    rooms = collect_rooms_for_view(doc, view)
    columns = collect_columns_in_view(doc, view)
    walls = collect_analyzed_walls(doc, view, grids)
    curtain_shells = collect_curtain_wall_shells(doc, view)
    building_bbox = classify_walls(walls, rooms, columns, curtain_shells=curtain_shells)
    return {
        'grids': grids,
        'rooms': rooms,
        'columns': columns,
        'walls': walls,
        'curtain_shells': curtain_shells,
        'building_bbox': building_bbox,
    }
