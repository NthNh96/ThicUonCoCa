# -*- coding: utf-8 -*-
"""TH2 Algorithm: Column-Wrap & Interior Boundary Wall to Grid Dimensioning (Revit 2024)."""
from __future__ import division, print_function

from pyrevit import DB

from revit_compat import mm_to_feet
from dim_engine import create_linear_dimension, deduplicate_t_refs
from wall_analysis import (
    _segment_to_bbox_dist_2d,
    find_room_at_xy,
    get_th2_room_face_ref,
    proj_u,
    uv_to_xyz,
)


def _find_nearest_parallel_grid(w, grids, max_dist_v, max_gap_u):
    """Find nearest parallel Grid to wall w within max_dist_v and max_gap_u."""
    best_g = None
    best_dist = max_dist_v + 1.0
    orient_key = w['orient_key']
    vc = w['v_wall_center']
    wu0 = w['u_min']
    wu1 = w['u_max']

    for g in grids:
        if g['orient_key'] != orient_key:
            continue
        if wu1 < g['u_min'] - max_gap_u or wu0 > g['u_max'] + max_gap_u:
            continue
        dist = abs(vc - g['coord_v'])
        if dist <= max_dist_v and dist < best_dist:
            best_dist = dist
            best_g = g
    return best_g


def _choose_open_u_side(u_c_min, u_c_max, v_room_probe, u_vec, v_vec, rooms, walls, grid_coord_v):
    """Determine whether +1 (u_c_max + offset) or -1 (u_c_min - offset) opens into the Room."""
    probe_shift = mm_to_feet(250.0)
    pt_pos = uv_to_xyz(u_c_max + probe_shift, v_room_probe, u_vec, v_vec, 0.0)
    pt_neg = uv_to_xyz(u_c_min - probe_shift, v_room_probe, u_vec, v_vec, 0.0)

    if rooms:
        in_pos = find_room_at_xy(pt_pos.X, pt_pos.Y, rooms) is not None
        in_neg = find_room_at_xy(pt_neg.X, pt_neg.Y, rooms) is not None
        if in_pos and not in_neg:
            return 1
        if in_neg and not in_pos:
            return -1

    # Fallback: check which side has fewer blocking perpendicular/exterior walls nearby
    block_pos = 0
    block_neg = 0
    for w in walls:
        if abs(w['u_vec'].DotProduct(u_vec)) < 0.05:
            # Perpendicular wall
            wu = proj_u(w['p0'], u_vec)
            if u_c_max <= wu <= u_c_max + mm_to_feet(600.0):
                block_pos += 1
            if u_c_min - mm_to_feet(600.0) <= wu <= u_c_min:
                block_neg += 1
    if block_pos < block_neg:
        return 1
    if block_neg < block_pos:
        return -1
    return 1


def _clear_u_distance(anchor_u, dir_u, v_min, v_max, orient_key, walls):
    """Find distance along dir_u from anchor_u to nearest perpendicular wall overlapping [v_min, v_max]."""
    best_dist = mm_to_feet(10000.0)
    for w in walls:
        if w['orient_key'] == orient_key:
            continue
        if abs(w['u_vec'].DotProduct(DB.XYZ(1, 0, 0))) > 0.05 and orient_key == 'H':
            pass
        # Check in same frame using endpoints
    return best_dist


def _resolve_th2_overlaps(dim_specs, spacing_ft):
    """Shift parallel TH2 dimension lines by spacing_ft if they overlap along v."""
    groups = {}
    for sp in dim_specs:
        groups.setdefault(sp['orient_key'], []).append(sp)

    min_sep = spacing_ft * 0.85
    for key, grp in groups.items():
        grp.sort(key=lambda s: s['line_u'])
        for i in range(len(grp)):
            si = grp[i]
            for j in range(i + 1, len(grp)):
                sj = grp[j]
                if abs(sj['line_u'] - si['line_u']) >= min_sep:
                    continue
                ov = min(si['v_max'], sj['v_max']) - max(si['v_min'], sj['v_min'])
                if ov > mm_to_feet(20.0):
                    sj['line_u'] = si['line_u'] + (sj['dir_u'] * spacing_ft)


def run_th2_boundary_dims(doc, view, ctx, resolver, offset_ft, spacing_ft, dim_type, z_elev):
    """Execute TH2 dimensioning (column wraps & interior lining walls from Grid) in active view."""
    grids = ctx['grids']
    if not grids:
        return 0, [(0, u"Không tìm thấy trục (Grid) nào trong View hiện hành để Dim tường biên.")]

    rooms = ctx['rooms']
    walls = ctx['walls']
    th2_walls = [
        w for w in walls
        if w['role'] in ('TH2_COLUMN_WRAP', 'TH2_LINING_WALL')
    ]
    if not th2_walls:
        return 0, [(0, u"Không tìm thấy tường bao cột hoặc tường biên phía trong tường ngoài trong View hiện hành.")]

    max_dist_v = mm_to_feet(2500.0)
    max_gap_u = mm_to_feet(2500.0)
    min_face_grid_gap = mm_to_feet(5.0)

    items = []
    # 1. Pair each TH2 wall with its nearest parallel Grid
    for w in th2_walls:
        g = _find_nearest_parallel_grid(w, grids, max_dist_v, max_gap_u)
        if g is None:
            continue
        v_face, face_ref = get_th2_room_face_ref(w)
        if face_ref is None or v_face is None:
            continue
        if abs(v_face - g['coord_v']) < min_face_grid_gap:
            continue
        items.append({
            'grid': g,
            'wall': w,
            'v_face': v_face,
            'face_ref': face_ref,
            'u_min': w['u_min'],
            'u_max': w['u_max'],
            'col_id': w['host_column']['id_val'] if w['host_column'] is not None else None,
            'col': w['host_column'],
            'room_side': w['room_side'],
            'is_col_wrap': (w['role'] == 'TH2_COLUMN_WRAP'),
        })

    if not items:
        return 0, [(0, u"Không có tường biên/bao cột nào nằm gần trục (Grid) hợp lệ để Dim.")]

    # 2. Check opposite side of same column for an adjacent PARTITION_MAIN wall (e.g. 327.5 | 300)
    col_touch_tol = mm_to_feet(150.0)
    part_grid_max = mm_to_feet(800.0)
    added_part_keys = set()

    for it in list(items):
        if not it['is_col_wrap'] or it['col'] is None:
            continue
        col = it['col']
        g = it['grid']
        col_side_sign = 1.0 if it['v_face'] >= g['coord_v'] else -1.0

        for pw in walls:
            if pw['role'] != 'PARTITION_MAIN' or pw['matched_grid'] is not None:
                continue
            if pw['orient_key'] != g['orient_key']:
                continue
            # Must be on opposite side of the Grid from the column wrap face
            if (pw['v_core_center'] - g['coord_v']) * col_side_sign >= -mm_to_feet(20.0):
                continue
            if abs(pw['v_core_center'] - g['coord_v']) > part_grid_max:
                continue
            dist_col = _segment_to_bbox_dist_2d(
                pw['p0'].X, pw['p0'].Y, pw['p1'].X, pw['p1'].Y, col['bbox']
            )
            if dist_col > col_touch_tol:
                continue

            pkey = (g['id_val'], col['id_val'], pw['id_val'])
            if pkey in added_part_keys:
                continue
            added_part_keys.add(pkey)

            v_part, part_ref, _ = resolver.get_ref(pw)
            if part_ref is None or v_part is None:
                continue
            items.append({
                'grid': g,
                'wall': pw,
                'v_face': v_part,
                'face_ref': part_ref,
                'u_min': it['u_min'],
                'u_max': it['u_max'],
                'col_id': col['id_val'],
                'col': col,
                'room_side': it['room_side'],
                'is_col_wrap': True,
            })

    # 3. Group items by (grid_id, orient_key) and cluster along u
    by_grid = {}
    for it in items:
        key = (it['grid']['id_val'], it['grid']['orient_key'])
        by_grid.setdefault(key, []).append(it)

    cluster_gap_u = mm_to_feet(350.0)
    dim_specs = []

    for key, grp in by_grid.items():
        grp.sort(key=lambda x: x['u_min'])
        clusters = []
        for it in grp:
            placed = False
            for cl in clusters:
                same_col = (
                    it['col_id'] is not None
                    and any(x['col_id'] == it['col_id'] for x in cl)
                )
                cl_umin = min(x['u_min'] for x in cl)
                cl_umax = max(x['u_max'] for x in cl)
                near_u = (it['u_min'] <= cl_umax + cluster_gap_u and it['u_max'] >= cl_umin - cluster_gap_u)
                if same_col or near_u:
                    cl.append(it)
                    placed = True
                    break
            if not placed:
                clusters.append([it])

        # Record column wrap v_face coords to avoid redundant lining dims on same span
        col_wrap_coords = []
        for cl in clusters:
            if any(x['is_col_wrap'] for x in cl):
                c_umin = min(x['u_min'] for x in cl)
                c_umax = max(x['u_max'] for x in cl)
                c_vs = [x['v_face'] for x in cl]
                col_wrap_coords.append((c_umin, c_umax, c_vs))

        for cl in clusters:
            g = cl[0]['grid']
            u_vec = g['u_vec']
            v_vec = g['v_vec']
            has_col_wrap = any(x['is_col_wrap'] for x in cl)

            # Skip standalone lining wall if its v_face is already covered by a nearby col wrap
            if not has_col_wrap:
                cl_u0 = min(x['u_min'] for x in cl)
                cl_u1 = max(x['u_max'] for x in cl)
                dup_with_col = False
                for cw_u0, cw_u1, cw_vs in col_wrap_coords:
                    if cl_u0 <= cw_u1 + mm_to_feet(500.0) and cl_u1 >= cw_u0 - mm_to_feet(500.0):
                        for x in cl:
                            if any(abs(x['v_face'] - cv) <= mm_to_feet(15.0) for cv in cw_vs):
                                dup_with_col = True
                                break
                    if dup_with_col:
                        break
                if dup_with_col:
                    continue

            t_refs = [(g['coord_v'], g['ref'])]
            for x in cl:
                t_refs.append((x['v_face'], x['face_ref']))

            cleaned_refs = deduplicate_t_refs(doc, t_refs, min_gap_mm=5.0)
            if len(cleaned_refs) < 2:
                continue

            v_min = cleaned_refs[0][0]
            v_max = cleaned_refs[-1][0]

            # Determine u placement inside open Room space
            if has_col_wrap:
                cols_in_cl = [x['col'] for x in cl if x['col'] is not None]
                if cols_in_cl:
                    c0 = cols_in_cl[0]
                    xmin, ymin, xmax, ymax = c0['bbox']
                    u_corners = [
                        proj_u(DB.XYZ(xmin, ymin, 0.0), u_vec),
                        proj_u(DB.XYZ(xmax, ymin, 0.0), u_vec),
                        proj_u(DB.XYZ(xmax, ymax, 0.0), u_vec),
                        proj_u(DB.XYZ(xmin, ymax, 0.0), u_vec),
                    ]
                    u_c_min = min(u_corners)
                    u_c_max = max(u_corners)
                else:
                    u_c_min = min(x['u_min'] for x in cl)
                    u_c_max = max(x['u_max'] for x in cl)

                # Probe room on the room_side of the primary column wrap
                primary = cl[0]
                v_probe = primary['v_face'] + (1.0 if primary['room_side'] >= 0 else -1.0) * mm_to_feet(250.0)
                dir_u = _choose_open_u_side(
                    u_c_min, u_c_max, v_probe, u_vec, v_vec, rooms, walls, g['coord_v']
                )
                line_u = (u_c_max + offset_ft) if dir_u > 0 else (u_c_min - offset_ft)
            else:
                u_c_min = min(x['u_min'] for x in cl)
                u_c_max = max(x['u_max'] for x in cl)
                dir_u = 1
                line_u = 0.5 * (u_c_min + u_c_max)

            dim_specs.append({
                'orient_key': g['orient_key'],
                'u_vec': u_vec,
                'v_vec': v_vec,
                'line_u': line_u,
                'dir_u': dir_u,
                'v_min': v_min,
                'v_max': v_max,
                'refs': cleaned_refs,
            })

    # 4. Resolve overlapping parallel TH2 dimensions
    _resolve_th2_overlaps(dim_specs, spacing_ft)

    # 5. Create Revit Dimensions
    created_count = 0
    skipped_items = []
    for idx, sp in enumerate(dim_specs):
        p_start = uv_to_xyz(sp['line_u'], sp['v_min'], sp['u_vec'], sp['v_vec'], z_elev)
        p_end = uv_to_xyz(sp['line_u'], sp['v_max'], sp['u_vec'], sp['v_vec'], z_elev)
        if p_start.DistanceTo(p_end) < mm_to_feet(5.0):
            continue
        dim_line = DB.Line.CreateBound(p_start, p_end)
        dim, err = create_linear_dimension(
            doc, view, dim_line, sp['refs'], dim_type=dim_type
        )
        if dim is not None:
            created_count += 1
        else:
            skipped_items.append((idx + 1, err))

    return created_count, skipped_items
