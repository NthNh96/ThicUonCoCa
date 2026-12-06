# -*- coding: utf-8 -*-
"""Geometry, Grid, Detail/Model Line analysis & Reference extraction for Auto Dim Line (Revit 2024)."""
from __future__ import division, print_function

import math
from pyrevit import DB

from revit_compat import (
    get_element_name,
    get_id_val,
    mm_to_feet,
)
from geom_utils import normalize_xy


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


def _merge_intervals(intervals, gap_tol_ft):
    """Merge 1D intervals [a, b] separated by <= gap_tol_ft."""
    if not intervals:
        return []
    sorted_iv = sorted([(min(a, b), max(a, b)) for a, b in intervals], key=lambda x: x[0])
    merged = [list(sorted_iv[0])]
    for a, b in sorted_iv[1:]:
        if a <= merged[-1][1] + gap_tol_ft:
            if b > merged[-1][1]:
                merged[-1][1] = b
        else:
            merged.append([a, b])
    return [(x[0], x[1]) for x in merged]


# ---------------------------------------------------------------------------
# Collectors: Grids, Lines, Existing Dimensions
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


def _is_target_line_element(elem):
    """Return True if elem is a DetailLine or ModelLine belonging to OST_Lines (excluding Room/Area Separation)."""
    if not isinstance(elem, DB.CurveElement):
        return False
    try:
        if elem.Category is None:
            return False
        cat_id = get_id_val(elem.Category.Id)
        if cat_id != int(DB.BuiltInCategory.OST_Lines):
            return False
    except Exception:
        return False
    return isinstance(elem, (DB.DetailLine, DB.ModelLine))


def _get_line_style_name(elem):
    """Safely return LineStyle name for a DetailLine / ModelLine."""
    try:
        ls = elem.LineStyle
        if ls is not None:
            name = get_element_name(ls)
            if name:
                return name
    except Exception:
        pass
    return u"<Không rõ>"


def _get_curve_elem_reference(elem, view):
    """Obtain a valid DB.Reference for a DetailLine or ModelLine in Revit 2024."""
    try:
        gc = elem.GeometryCurve
        if gc is not None and gc.Reference is not None:
            return gc.Reference
    except Exception:
        pass

    try:
        opt = DB.Options()
        opt.ComputeReferences = True
        opt.IncludeNonVisibleObjects = False
        opt.View = view
        geom = elem.get_Geometry(opt)
        if geom is not None:
            for gobj in geom:
                if isinstance(gobj, DB.Line) and gobj.Reference is not None:
                    return gobj.Reference
    except Exception:
        pass

    try:
        opt2 = DB.Options()
        opt2.ComputeReferences = True
        geom2 = elem.get_Geometry(opt2)
        if geom2 is not None:
            for gobj in geom2:
                if isinstance(gobj, DB.Line) and gobj.Reference is not None:
                    return gobj.Reference
    except Exception:
        pass

    try:
        return DB.Reference(elem)
    except Exception:
        return None


def _match_line_to_grid(line_data, grids):
    """Match a line to a parallel Grid if it coincides within tolerance (15mm)."""
    if not grids:
        return None
    tol_v = mm_to_feet(15.0)
    span_tol_u = mm_to_feet(2000.0)
    orient_key = line_data['orient_key']
    lv = line_data['coord_v']
    lu0 = line_data['u_min']
    lu1 = line_data['u_max']

    best_grid = None
    best_dist = tol_v + 1.0
    for g in grids:
        if g['orient_key'] != orient_key:
            continue
        dist = abs(lv - g['coord_v'])
        if dist > tol_v:
            continue
        if lu1 < g['u_min'] - span_tol_u or lu0 > g['u_max'] + span_tol_u:
            continue
        if dist < best_dist:
            best_dist = dist
            best_grid = g
    return best_grid


def list_available_line_styles(doc, view, selected_ids=None):
    """Return sorted unique LineStyle names for straight Detail/Model Lines in active view."""
    elems = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfClass(DB.CurveElement)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    min_len_ft = mm_to_feet(50.0)
    styles = set()
    for el in elems:
        if not _is_target_line_element(el):
            continue
        if selected_ids is not None and get_id_val(el.Id) not in selected_ids:
            continue
        try:
            curve = el.GeometryCurve
        except Exception:
            continue
        if not isinstance(curve, DB.Line) or curve.Length < min_len_ft:
            continue
        styles.add(_get_line_style_name(el))
    return sorted(styles)


def collect_analyzed_lines(doc, view, grids, selected_ids=None, line_style_name=None):
    """Collect straight Detail/Model Lines visible in active view and match them to Grids."""
    elems = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfClass(DB.CurveElement)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    min_len_ft = mm_to_feet(50.0)
    lines = []

    for el in elems:
        if not _is_target_line_element(el):
            continue
        eid_val = get_id_val(el.Id)
        if selected_ids is not None and eid_val not in selected_ids:
            continue

        style_name = _get_line_style_name(el)
        if line_style_name is not None and style_name != line_style_name:
            continue

        try:
            curve = el.GeometryCurve
        except Exception:
            continue
        if not isinstance(curve, DB.Line):
            continue
        if curve.Length < min_len_ft:
            continue

        p0 = curve.GetEndPoint(0)
        p1 = curve.GetEndPoint(1)
        dir_vec = normalize_xy(p1 - p0)
        if dir_vec is None:
            continue

        orient_key, u_vec, v_vec = get_orientation_frame(dir_vec)
        u0 = proj_u(p0, u_vec)
        u1 = proj_u(p1, u_vec)
        u_min = min(u0, u1)
        u_max = max(u0, u1)
        coord_v = 0.5 * (proj_v(p0, v_vec) + proj_v(p1, v_vec))

        ref = _get_curve_elem_reference(el, view)
        l_data = {
            'id_val': eid_val,
            'elem': el,
            'style_name': style_name,
            'p0': p0,
            'p1': p1,
            'orient_key': orient_key,
            'u_vec': u_vec,
            'v_vec': v_vec,
            'u_min': u_min,
            'u_max': u_max,
            'length': u_max - u_min,
            'coord_v': coord_v,
            'ref': ref,
            'matched_grid': None,
        }
        l_data['matched_grid'] = _match_line_to_grid(l_data, grids)
        lines.append(l_data)

    return lines


def _compute_lines_bbox(lines):
    """Compute XY bounding box across all collected straight lines."""
    xmin = float('inf')
    ymin = float('inf')
    xmax = float('-inf')
    ymax = float('-inf')
    for ln in lines:
        for pt in (ln['p0'], ln['p1']):
            if pt.X < xmin:
                xmin = pt.X
            if pt.Y < ymin:
                ymin = pt.Y
            if pt.X > xmax:
                xmax = pt.X
            if pt.Y > ymax:
                ymax = pt.Y
    if xmin == float('inf'):
        return (0.0, 0.0, 0.0, 0.0)
    return (xmin, ymin, xmax, ymax)


def _segment_enters_rect(ax, ay, bx, by, x0, y0, x1, y1):
    """Return True if segment (ax,ay)-(bx,by) intersects interior of rect [x0,x1]x[y0,y1]."""
    # Quick AABB reject
    if max(ax, bx) < x0 or min(ax, bx) > x1 or max(ay, by) < y0 or min(ay, by) > y1:
        return False
    # Sample along segment (exact enough for axis-aligned & straight lines)
    for k in range(17):
        t = k / 16.0
        px = ax + (bx - ax) * t
        py = ay + (by - ay) * t
        if x0 <= px <= x1 and y0 <= py <= y1:
            return True
    return False


def analyze_grid_envelope(lines, grids):
    """Determine exterior boundary edges & active interior spans of H/V Grids from line occupancy.

    Returns dict:
        'building_bbox': (xmin, ymin, xmax, ymax),
        'exterior_grid_edges': {grid_id: [(u0, u1, out_sign), ...]},
        'active_grid_spans': {grid_id: [(u0, u1), ...]},
    """
    line_bbox = _compute_lines_bbox(lines)
    lx0, ly0, lx1, ly1 = line_bbox
    bbox_pad = mm_to_feet(350.0)

    # Filter H and V grids that actually intersect/border the lines bounding box
    v_grids = sorted(
        [
            g for g in grids
            if g['orient_key'] == 'V'
            and (lx0 - bbox_pad) <= g['coord_v'] <= (lx1 + bbox_pad)
        ],
        key=lambda g: g['coord_v'],
    )
    h_grids = sorted(
        [
            g for g in grids
            if g['orient_key'] == 'H'
            and (ly0 - bbox_pad) <= g['coord_v'] <= (ly1 + bbox_pad)
        ],
        key=lambda g: g['coord_v'],
    )

    exterior_grid_edges = {}
    active_grid_spans = {}

    if len(v_grids) < 2 or len(h_grids) < 2:
        # Fallback when grids don't form a full 2D grid mesh
        for g in grids:
            if g['orient_key'] == 'V':
                active_grid_spans[g['id_val']] = [(ly0, ly1)]
            elif g['orient_key'] == 'H':
                active_grid_spans[g['id_val']] = [(lx0, lx1)]
        return {
            'building_bbox': line_bbox,
            'exterior_grid_edges': exterior_grid_edges,
            'active_grid_spans': active_grid_spans,
        }

    # Expand building_bbox to include active outer grids
    bx0 = min(lx0, v_grids[0]['coord_v'])
    bx1 = max(lx1, v_grids[-1]['coord_v'])
    by0 = min(ly0, h_grids[0]['coord_v'])
    by1 = max(ly1, h_grids[-1]['coord_v'])
    building_bbox = (bx0, by0, bx1, by1)

    nx = len(v_grids) - 1
    ny = len(h_grids) - 1
    pad = mm_to_feet(50.0)

    occupied = [[False for _ in range(ny)] for _ in range(nx)]

    # Step 1: Mark cells that contain any line segment strictly inside them
    for i in range(nx):
        x0 = v_grids[i]['coord_v']
        x1 = v_grids[i + 1]['coord_v']
        ix0 = x0 + min(pad, 0.1 * (x1 - x0))
        ix1 = x1 - min(pad, 0.1 * (x1 - x0))
        for j in range(ny):
            y0 = h_grids[j]['coord_v']
            y1 = h_grids[j + 1]['coord_v']
            iy0 = y0 + min(pad, 0.1 * (y1 - y0))
            iy1 = y1 - min(pad, 0.1 * (y1 - y0))
            for ln in lines:
                if _segment_enters_rect(
                    ln['p0'].X, ln['p0'].Y, ln['p1'].X, ln['p1'].Y,
                    ix0, iy0, ix1, iy1,
                ):
                    occupied[i][j] = True
                    break

    # Step 2: Fill interior empty rooms (e.g. a large empty room bounded purely by 4 Grids)
    # A cell is an interior room if it is enclosed between occupied cells along its column AND
    # has an occupied neighbor on the same row (or enclosed along its row AND has occupied neighbor in column).
    changed = True
    while changed:
        changed = False
        for i in range(nx):
            for j in range(ny):
                if occupied[i][j]:
                    continue
                has_below = any(occupied[i][jj] for jj in range(0, j))
                has_above = any(occupied[i][jj] for jj in range(j + 1, ny))
                has_left = any(occupied[ii][j] for ii in range(0, i))
                has_right = any(occupied[ii][j] for ii in range(i + 1, nx))
                if (has_below and has_above and (has_left or has_right)) or (
                    has_left and has_right and (has_below or has_above)
                ):
                    occupied[i][j] = True
                    changed = True

    # Step 3: Extract exterior edges & active spans for each V-Grid and H-Grid
    merge_tol = mm_to_feet(10.0)

    # V-Grids (u is Y, v is X)
    for i, vg in enumerate(v_grids):
        ext_pos = []
        ext_neg = []
        act_ivs = []
        for j in range(ny):
            y0 = h_grids[j]['coord_v']
            y1 = h_grids[j + 1]['coord_v']
            left_occ = occupied[i - 1][j] if i > 0 else False
            right_occ = occupied[i][j] if i < nx else False
            if left_occ or right_occ:
                act_ivs.append((y0, y1))
            if right_occ and not left_occ:
                ext_neg.append((y0, y1))
            elif left_occ and not right_occ:
                ext_pos.append((y0, y1))

        if act_ivs:
            active_grid_spans[vg['id_val']] = _merge_intervals(act_ivs, merge_tol)
        edges = []
        for a, b in _merge_intervals(ext_neg, merge_tol):
            edges.append((a, b, -1))
        for a, b in _merge_intervals(ext_pos, merge_tol):
            edges.append((a, b, 1))
        if edges:
            exterior_grid_edges[vg['id_val']] = edges

    # H-Grids (u is X, v is Y)
    for j, hg in enumerate(h_grids):
        ext_pos = []
        ext_neg = []
        act_ivs = []
        for i in range(nx):
            x0 = v_grids[i]['coord_v']
            x1 = v_grids[i + 1]['coord_v']
            bot_occ = occupied[i][j - 1] if j > 0 else False
            top_occ = occupied[i][j] if j < ny else False
            if bot_occ or top_occ:
                act_ivs.append((x0, x1))
            if top_occ and not bot_occ:
                ext_neg.append((x0, x1))
            elif bot_occ and not top_occ:
                ext_pos.append((x0, x1))

        if act_ivs:
            active_grid_spans[hg['id_val']] = _merge_intervals(act_ivs, merge_tol)
        edges = []
        for a, b in _merge_intervals(ext_neg, merge_tol):
            edges.append((a, b, -1))
        for a, b in _merge_intervals(ext_pos, merge_tol):
            edges.append((a, b, 1))
        if edges:
            exterior_grid_edges[hg['id_val']] = edges

    return {
        'building_bbox': building_bbox,
        'exterior_grid_edges': exterior_grid_edges,
        'active_grid_spans': active_grid_spans,
    }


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
        try:
            for ref in d.References:
                eid = ref.ElementId
                if eid is not None:
                    val = get_id_val(eid)
                    if val > 0:
                        elem_ids.add(val)
        except Exception:
            pass

        if len(elem_ids) < 2:
            continue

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

        existing.append({
            'id_val': get_id_val(d.Id),
            'orient_key': orient_key,
            'u_vec': u_vec,
            'v_vec': v_vec,
            'line_pos': line_pos,
            't_min': min(t_points) if t_points else None,
            't_max': max(t_points) if t_points else None,
            'elem_ids': elem_ids,
        })
    return existing


def collect_line_view_context(doc, view, selected_ids=None, line_style_name=None):
    """Collect Grids, Lines, and Grid envelope occupancy for Auto Dim Line."""
    grids = collect_straight_grids(doc, view)
    lines = collect_analyzed_lines(
        doc, view, grids, selected_ids=selected_ids, line_style_name=line_style_name
    )
    envelope = analyze_grid_envelope(lines, grids)
    return {
        'grids': grids,
        'lines': lines,
        'building_bbox': envelope['building_bbox'],
        'exterior_grid_edges': envelope['exterior_grid_edges'],
        'active_grid_spans': envelope['active_grid_spans'],
    }
