# -*- coding: utf-8 -*-
"""TH2 Algorithm: Column-Wrap & Interior Boundary Wall to Grid Dimensioning (Revit 2024)."""
from __future__ import division, print_function

from pyrevit import DB

from revit_compat import get_id_val, mm_to_feet
from dim_engine import create_linear_dimension, deduplicate_t_refs
from wall_analysis import (
    _interval_overlap,
    _segment_to_bbox_dist_2d,
    bbox_uv_bounds,
    collect_existing_linear_dims,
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


def _get_wall_room_id(w):
    """Return the primary Room id on the room_side of wall w (or None)."""
    if w['room_side'] > 0:
        return w['room_pos']
    if w['room_side'] < 0:
        return w['room_neg']
    return w['room_pos'] if w['room_pos'] is not None else w['room_neg']


def _compute_column_wrap_u_bounds(col, col_wraps_for_col, cl_items, u_vec, v_vec):
    """Compute true outer [u_min, u_max] of the entire column-wrap assembly along u_vec."""
    u_mins = []
    u_maxs = []

    if col is not None and col.get('bbox') is not None:
        cu0, cu1, _, _ = bbox_uv_bounds(col['bbox'], u_vec, v_vec)
        u_mins.append(cu0)
        u_maxs.append(cu1)

    for cw in col_wraps_for_col:
        if cw.get('bbox') is not None:
            wu0, wu1, _, _ = bbox_uv_bounds(cw['bbox'], u_vec, v_vec)
            u_mins.append(wu0)
            u_maxs.append(wu1)
        else:
            p0_u = proj_u(cw['p0'], u_vec)
            p1_u = proj_u(cw['p1'], u_vec)
            half_w = cw['width'] * 0.5
            u_mins.append(min(p0_u, p1_u) - half_w)
            u_maxs.append(max(p0_u, p1_u) + half_w)

    for it in cl_items:
        w = it['wall']
        # Only use actual column-wrap walls for outer wrap extent; never let a long PARTITION_MAIN
        # wall on the opposite side of the column pull the dimension line across the entire room!
        if w.get('role') != 'TH2_COLUMN_WRAP':
            continue
        if w.get('bbox') is not None:
            wu0, wu1, _, _ = bbox_uv_bounds(w['bbox'], u_vec, v_vec)
            u_mins.append(wu0)
            u_maxs.append(wu1)
        else:
            u_mins.append(it['u_min'])
            u_maxs.append(it['u_max'])

    return min(u_mins), max(u_maxs)


def _clear_u_distance(anchor_u, dir_u, v_min, v_max, u_vec, v_vec, walls, exclude_wall_ids):
    """Find clear distance along dir_u*u_vec from anchor_u to nearest perpendicular wall overlapping [v_min, v_max]."""
    best_dist = mm_to_feet(12000.0)
    v_pad = mm_to_feet(25.0)
    ignore_tol = mm_to_feet(20.0)

    for w in walls:
        if w['id_val'] in exclude_wall_ids:
            continue
        # Only perpendicular walls block placement along u_vec
        if abs(w['u_vec'].DotProduct(u_vec)) > 0.15:
            continue
        if w.get('bbox') is not None:
            wu0, wu1, wv0, wv1 = bbox_uv_bounds(w['bbox'], u_vec, v_vec)
        else:
            p0_u = proj_u(w['p0'], u_vec)
            p1_u = proj_u(w['p1'], u_vec)
            half_w = w['width'] * 0.5
            wu0 = min(p0_u, p1_u) - half_w
            wu1 = max(p0_u, p1_u) + half_w
            p0_v = w['p0'].X * v_vec.X + w['p0'].Y * v_vec.Y
            p1_v = w['p1'].X * v_vec.X + w['p1'].Y * v_vec.Y
            wv0 = min(p0_v, p1_v)
            wv1 = max(p0_v, p1_v)

        # Must overlap dimension span along v
        if wv1 < v_min + v_pad or wv0 > v_max - v_pad:
            continue

        if dir_u > 0:
            edge = wu0
            dist = edge - anchor_u
        else:
            edge = wu1
            dist = anchor_u - edge

        if dist >= -ignore_tol:
            d_clamped = max(0.0, dist)
            if d_clamped < best_dist:
                best_dist = d_clamped

    return best_dist


def _choose_col_wrap_placement(
    u_wrap_min,
    u_wrap_max,
    v_min,
    v_max,
    v_probes,
    u_vec,
    v_vec,
    rooms,
    walls,
    exclude_wall_ids,
    building_bbox,
    wall_edge_gap_ft,
):
    """Choose open side (dir_u in {+1, -1}) and exact line_u offset from outer wrap wall edge."""
    clear_pos = _clear_u_distance(
        u_wrap_max, 1, v_min, v_max, u_vec, v_vec, walls, exclude_wall_ids
    )
    clear_neg = _clear_u_distance(
        u_wrap_min, -1, v_min, v_max, u_vec, v_vec, walls, exclude_wall_ids
    )

    probe_shift = min(max(wall_edge_gap_ft, mm_to_feet(180.0)), mm_to_feet(400.0))
    pos_room_hits = 0
    neg_room_hits = 0

    if rooms:
        for vp in v_probes:
            p_pos = uv_to_xyz(u_wrap_max + probe_shift, vp, u_vec, v_vec, 0.0)
            p_neg = uv_to_xyz(u_wrap_min - probe_shift, vp, u_vec, v_vec, 0.0)
            if find_room_at_xy(p_pos.X, p_pos.Y, rooms) is not None:
                pos_room_hits += 1
            if find_room_at_xy(p_neg.X, p_neg.Y, rooms) is not None:
                neg_room_hits += 1

    # Score each side: room presence + enough clearance for wall_edge_gap_ft + inward preference
    xmin, ymin, xmax, ymax = building_bbox
    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)
    v_mid = 0.5 * (v_min + v_max)
    pt_pos = uv_to_xyz(u_wrap_max + wall_edge_gap_ft, v_mid, u_vec, v_vec, 0.0)
    pt_neg = uv_to_xyz(u_wrap_min - wall_edge_gap_ft, v_mid, u_vec, v_vec, 0.0)
    d2_pos = (pt_pos.X - cx) ** 2 + (pt_pos.Y - cy) ** 2
    d2_neg = (pt_neg.X - cx) ** 2 + (pt_neg.Y - cy) ** 2

    min_good_clear = wall_edge_gap_ft + mm_to_feet(60.0)
    pos_fits = clear_pos >= min_good_clear
    neg_fits = clear_neg >= min_good_clear

    if pos_room_hits != neg_room_hits:
        # Prefer side inside Room if it has reasonable clearance
        if pos_room_hits > neg_room_hits and (pos_fits or not neg_fits):
            dir_u = 1
        elif neg_room_hits > pos_room_hits and (neg_fits or not pos_fits):
            dir_u = -1
        else:
            dir_u = 1 if clear_pos >= clear_neg else -1
    elif pos_fits != neg_fits:
        dir_u = 1 if pos_fits else -1
    elif abs(clear_pos - clear_neg) > mm_to_feet(300.0):
        dir_u = 1 if clear_pos > clear_neg else -1
    else:
        # Both sides open and comparable: prefer side closer to building center (inside building)
        dir_u = 1 if d2_pos <= d2_neg else -1

    chosen_clear = clear_pos if dir_u > 0 else clear_neg
    if chosen_clear >= wall_edge_gap_ft * 1.15:
        gap = wall_edge_gap_ft
    elif chosen_clear > mm_to_feet(50.0):
        gap = min(wall_edge_gap_ft, chosen_clear * 0.5)
    else:
        gap = wall_edge_gap_ft

    line_u = (u_wrap_max + gap) if dir_u > 0 else (u_wrap_min - gap)
    return dir_u, line_u


def _merge_1d_intervals(intervals):
    """Merge overlapping 1D intervals [(a, b), ...]."""
    if not intervals:
        return []
    ivs = sorted([(min(a, b), max(a, b)) for a, b in intervals], key=lambda x: x[0])
    merged = [list(ivs[0])]
    for a, b in ivs[1:]:
        if a <= merged[-1][1]:
            if b > merged[-1][1]:
                merged[-1][1] = b
        else:
            merged.append([a, b])
    return [(x[0], x[1]) for x in merged]


def _subtract_intervals(base_a, base_b, blocked):
    """Subtract blocked intervals from [base_a, base_b] and return remaining free sub-intervals."""
    if base_b <= base_a:
        return []
    if not blocked:
        return [(base_a, base_b)]
    merged = _merge_1d_intervals(blocked)
    free = []
    cur = base_a
    for a, b in merged:
        if b <= cur:
            continue
        if a >= base_b:
            break
        if a > cur:
            free.append((cur, min(a, base_b)))
        cur = max(cur, b)
        if cur >= base_b:
            break
    if cur < base_b:
        free.append((cur, base_b))
    return free


def _has_column_between_u(u_a, u_b, v_min, v_max, u_vec, v_vec, columns):
    """Check if any column lies between u_a and u_b overlapping [v_min, v_max]."""
    lo = min(u_a, u_b)
    hi = max(u_a, u_b)
    v_pad = mm_to_feet(400.0)
    for col in columns:
        cu0, cu1, cv0, cv1 = bbox_uv_bounds(col['bbox'], u_vec, v_vec)
        if cv1 < v_min - v_pad or cv0 > v_max + v_pad:
            continue
        if cu1 >= lo and cu0 <= hi:
            return True
    return False


def _split_lining_span_by_partitions(u_min, u_max, v_min, v_max, u_vec, v_vec, walls, exclude_wall_ids):
    """Split a continuous lining wall span [u_min, u_max] at perpendicular PARTITION_MAIN walls."""
    min_sub = mm_to_feet(250.0)
    v_touch_tol = mm_to_feet(250.0)
    cut_coords = []

    for w in walls:
        if w['id_val'] in exclude_wall_ids:
            continue
        if w['role'] != 'PARTITION_MAIN':
            continue
        # Must be perpendicular to lining wall
        if abs(w['u_vec'].DotProduct(u_vec)) > 0.15:
            continue
        if w.get('bbox') is not None:
            wu0, wu1, wv0, wv1 = bbox_uv_bounds(w['bbox'], u_vec, v_vec)
            u_cut = 0.5 * (wu0 + wu1)
        else:
            p0_u = proj_u(w['p0'], u_vec)
            p1_u = proj_u(w['p1'], u_vec)
            u_cut = 0.5 * (p0_u + p1_u)
            p0_v = w['p0'].X * v_vec.X + w['p0'].Y * v_vec.Y
            p1_v = w['p1'].X * v_vec.X + w['p1'].Y * v_vec.Y
            wv0 = min(p0_v, p1_v)
            wv1 = max(p0_v, p1_v)

        # Must reach or cross near the lining wall zone [v_min, v_max]
        if wv1 < v_min - v_touch_tol or wv0 > v_max + v_touch_tol:
            continue
        if u_min + min_sub < u_cut < u_max - min_sub:
            cut_coords.append(u_cut)

    if not cut_coords:
        return [(u_min, u_max)]

    cut_coords.sort()
    # Deduplicate close cuts
    dedup_cuts = [cut_coords[0]]
    for c in cut_coords[1:]:
        if c - dedup_cuts[-1] > mm_to_feet(150.0):
            dedup_cuts.append(c)

    pts = [u_min] + dedup_cuts + [u_max]
    spans = []
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        if (b - a) >= mm_to_feet(150.0):
            spans.append((a, b))
    return spans if spans else [(u_min, u_max)]


def _choose_lining_line_u(
    u_min,
    u_max,
    v_min,
    v_max,
    u_vec,
    v_vec,
    walls,
    col_specs,
    col_wrap_u_boxes,
    exclude_wall_ids,
    wall_edge_gap_ft,
    spacing_ft,
):
    """Choose clean line_u on a TH2_LINING_WALL sub-span.

    Rule matching sample 作業1FL:
    - If a parallel column-wrap dim sits near an end of this sub-span, place exactly
      spacing_ft (e.g. 300mm @ 1:100) inward from that column-wrap dim line.
    - Otherwise place cleanly at the midpoint of the widest unobstructed segment.
    """
    span = u_max - u_min
    if span <= mm_to_feet(20.0):
        return 0.5 * (u_min + u_max)

    v_pad = mm_to_feet(20.0)

    # Collect physical obstacles (perpendicular walls & column wrap assemblies overlapping [v_min, v_max])
    phys_obs = []
    for w in walls:
        if w['id_val'] in exclude_wall_ids:
            continue
        if abs(w['u_vec'].DotProduct(u_vec)) > 0.15:
            continue
        if w.get('bbox') is not None:
            wu0, wu1, wv0, wv1 = bbox_uv_bounds(w['bbox'], u_vec, v_vec)
        else:
            p0_u = proj_u(w['p0'], u_vec)
            p1_u = proj_u(w['p1'], u_vec)
            half_w = w['width'] * 0.5
            wu0 = min(p0_u, p1_u) - half_w
            wu1 = max(p0_u, p1_u) + half_w
            p0_v = w['p0'].X * v_vec.X + w['p0'].Y * v_vec.Y
            p1_v = w['p1'].X * v_vec.X + w['p1'].Y * v_vec.Y
            wv0 = min(p0_v, p1_v)
            wv1 = max(p0_v, p1_v)
        if wv1 < v_min - v_pad or wv0 > v_max + v_pad:
            continue
        if wu1 >= u_min - wall_edge_gap_ft and wu0 <= u_max + wall_edge_gap_ft:
            phys_obs.append((wu0, wu1))

    for cw_u0, cw_u1, cw_v0, cw_v1 in col_wrap_u_boxes:
        if cw_v1 < v_min - v_pad or cw_v0 > v_max + v_pad:
            continue
        if cw_u1 >= u_min - wall_edge_gap_ft and cw_u0 <= u_max + wall_edge_gap_ft:
            phys_obs.append((cw_u0, cw_u1))

    # Collect nearby parallel column-wrap dimension lines overlapping [v_min, v_max]
    nearby_col_dims = []
    for csp in col_specs:
        if _interval_overlap(v_min, v_max, csp['v_min'], csp['v_max']) <= mm_to_feet(10.0):
            continue
        du = csp['line_u']
        if u_min - mm_to_feet(80.0) <= du <= u_max + mm_to_feet(80.0):
            nearby_col_dims.append(du)

    # Rule 1: If a column-wrap dim sits inside/at an end of this lining sub-span,
    # place exactly spacing_ft inward from it (matching 962.5 -> 1262.5, 14037.5 -> 13737.5, etc.)
    if nearby_col_dims:
        margin_inside = mm_to_feet(80.0)
        obs_pad = mm_to_feet(50.0)
        best_cand = None
        best_score = float('inf')

        for du in nearby_col_dims:
            dist_lo = abs(du - u_min)
            dist_hi = abs(du - u_max)
            # Step inward toward the body of the lining wall
            cand = (du + spacing_ft) if dist_lo <= dist_hi else (du - spacing_ft)
            if not (u_min + margin_inside <= cand <= u_max - margin_inside):
                continue
            # Ensure cand does not hit a physical obstacle or another column dim
            hits_obs = any((a - obs_pad) <= cand <= (b + obs_pad) for a, b in phys_obs)
            hits_other_dim = any(
                abs(cand - other_du) < spacing_ft * 0.85
                for other_du in nearby_col_dims
                if abs(other_du - du) > 1e-4
            )
            if hits_obs or hits_other_dim:
                continue
            edge_dist = min(dist_lo, dist_hi)
            if edge_dist < best_score:
                best_score = edge_dist
                best_cand = cand

        if best_cand is not None:
            return best_cand

    # Rule 2: No adjacent column-wrap dim at ends -> place at midpoint of widest clean interval
    edge_pad = min(wall_edge_gap_ft, span * 0.35)
    for gap_scale, sep_scale in ((1.0, 1.0), (0.6, 0.85), (0.25, 0.5), (0.0, 0.0)):
        cur_gap = wall_edge_gap_ft * gap_scale
        cur_sep = spacing_ft * sep_scale
        blocked = []
        for a, b in phys_obs:
            blocked.append((a - cur_gap, b + cur_gap))
        if cur_sep > 0.0:
            for du in nearby_col_dims:
                blocked.append((du - cur_sep, du + cur_sep))

        a_base = u_min + edge_pad * gap_scale
        b_base = u_max - edge_pad * gap_scale
        if b_base <= a_base:
            a_base, b_base = u_min, u_max

        free = _subtract_intervals(a_base, b_base, blocked)
        if not free:
            continue

        widest = max(free, key=lambda iv: iv[1] - iv[0])
        return 0.5 * (widest[0] + widest[1])

    return 0.5 * (u_min + u_max)


def _resolve_th2_overlaps(dim_specs, spacing_ft):
    """Separate parallel overlapping TH2 dimension lines cleanly by spacing_ft."""
    groups = {}
    for sp in dim_specs:
        groups.setdefault(sp['orient_key'], []).append(sp)

    min_sep = spacing_ft * 0.95
    for key, grp in groups.items():
        for _ in range(10):
            changed = False
            # Keep column-wrap dims anchored first, then shift lining dims if needed
            grp.sort(key=lambda s: (0 if s['is_col_wrap'] else 1, s['line_u']))
            for i in range(len(grp)):
                si = grp[i]
                for j in range(i + 1, len(grp)):
                    sj = grp[j]
                    if abs(sj['line_u'] - si['line_u']) >= min_sep:
                        continue
                    ov = min(si['v_max'], sj['v_max']) - max(si['v_min'], sj['v_min'])
                    if ov <= mm_to_feet(15.0):
                        continue

                    if si['is_col_wrap'] and not sj['is_col_wrap']:
                        # Shift lining dim inside its wall span away from the column-wrap dim
                        lu0 = sj['u_span_min']
                        lu1 = sj['u_span_max']
                        cand_pos = si['line_u'] + spacing_ft
                        cand_neg = si['line_u'] - spacing_ft
                        in_pos = (lu0 <= cand_pos <= lu1)
                        in_neg = (lu0 <= cand_neg <= lu1)
                        if in_pos and not in_neg:
                            sj['line_u'] = cand_pos
                        elif in_neg and not in_pos:
                            sj['line_u'] = cand_neg
                        elif in_pos and in_neg:
                            mid = 0.5 * (lu0 + lu1)
                            sj['line_u'] = cand_pos if abs(cand_pos - mid) <= abs(cand_neg - mid) else cand_neg
                        else:
                            sj['line_u'] = cand_pos if sj['line_u'] >= si['line_u'] else cand_neg
                    else:
                        shift_dir = 1.0 if sj['line_u'] >= si['line_u'] else -1.0
                        if abs(sj['line_u'] - si['line_u']) < 1e-4:
                            shift_dir = float(sj['dir_u'])
                        sj['line_u'] = si['line_u'] + shift_dir * spacing_ft
                    changed = True
            if not changed:
                break


def _spec_elem_ids(refs):
    """Extract set of positive ElementId integers from [(v, DB.Reference), ...]."""
    eids = set()
    for _, ref in refs:
        try:
            eid = ref.ElementId
            if eid is not None:
                val = get_id_val(eid)
                if val > 0:
                    eids.add(val)
        except Exception:
            pass
    return eids


def _is_th2_spec_covered_by_existing(sp, existing_dims):
    """Check if a TH2 dimension spec is already dimensioned in the active view."""
    if not existing_dims:
        return False
    sp_eids = _spec_elem_ids(sp['refs'])
    if len(sp_eids) < 2:
        return False

    span_pad = mm_to_feet(150.0)
    near_u_tol = mm_to_feet(600.0)

    for ex in existing_dims:
        # Existing dimension line direction (ex['u_vec']) must be parallel to TH2 dim line (sp['v_vec'])
        if abs(ex['u_vec'].DotProduct(sp['v_vec'])) < 0.98:
            continue
        if not sp_eids.issubset(ex['elem_ids']):
            continue

        # For column wraps, one dim per (Grid, column-wrap walls) is unique
        if sp['is_col_wrap']:
            return True

        # For continuous lining walls split across multiple rooms, match within this room sub-span
        dot_uv = ex['v_vec'].DotProduct(sp['u_vec'])
        ex_line_u = ex['line_pos'] if dot_uv >= 0.0 else -ex['line_pos']
        if (
            (sp['u_span_min'] - span_pad) <= ex_line_u <= (sp['u_span_max'] + span_pad)
            or abs(ex_line_u - sp['line_u']) <= near_u_tol
        ):
            return True

    return False


def _get_th2_wall_ref(w, resolver, ref_mode):
    """Return (v_coord, DB.Reference) for a TH2 wall according to ref_mode ('face' or 'center')."""
    if ref_mode == 'center':
        v_c, ref_c, _ = resolver.get_ref(w)
        if ref_c is not None and v_c is not None:
            return (v_c, ref_c)
    return get_th2_room_face_ref(w)


def run_th2_boundary_dims(doc, view, ctx, resolver, wall_edge_gap_ft, spacing_ft, dim_type, z_elev, ref_mode='face'):
    """Execute TH2 dimensioning (column wraps & interior lining walls from Grid) in active view."""
    grids = ctx['grids']
    if not grids:
        return 0, [(0, u"Không tìm thấy trục (Grid) nào trong View hiện hành để Dim tường biên.")]

    rooms = ctx['rooms']
    walls = ctx['walls']
    columns = ctx['columns']
    building_bbox = ctx['building_bbox']

    col_wrap_walls = [w for w in walls if w['role'] == 'TH2_COLUMN_WRAP']
    lining_walls = [w for w in walls if w['role'] == 'TH2_LINING_WALL']

    if not col_wrap_walls and not lining_walls:
        return 0, [(0, u"Không tìm thấy tường bao cột hoặc tường biên phía trong tường ngoài trong View hiện hành.")]

    max_dist_v = mm_to_feet(2500.0)
    max_gap_u = mm_to_feet(3000.0)
    min_face_grid_gap = mm_to_feet(5.0)

    # Index all column-wrap walls by host column id (including perpendicular wraps on same column)
    wraps_by_col_id = {}
    for w in col_wrap_walls:
        if w['host_column'] is not None:
            wraps_by_col_id.setdefault(w['host_column']['id_val'], []).append(w)

    # -----------------------------------------------------------------------
    # Group A: Column-Wrap Walls (grouped strictly by (grid_id, orient_key, col_id))
    # -----------------------------------------------------------------------
    col_items_by_key = {}
    for w in col_wrap_walls:
        g = _find_nearest_parallel_grid(w, grids, max_dist_v, max_gap_u)
        if g is None:
            continue
        v_face, face_ref = _get_th2_wall_ref(w, resolver, ref_mode)
        if face_ref is None or v_face is None:
            continue
        if abs(v_face - g['coord_v']) < min_face_grid_gap:
            continue
        col = w['host_column']
        col_id = col['id_val'] if col is not None else ('wall_{}'.format(w['id_val']))
        key = (g['id_val'], g['orient_key'], col_id)
        col_items_by_key.setdefault(key, []).append({
            'grid': g,
            'wall': w,
            'v_face': v_face,
            'face_ref': face_ref,
            'u_min': w['u_min'],
            'u_max': w['u_max'],
            'col_id': col_id,
            'col': col,
            'room_side': w['room_side'],
        })

    # Optional: check opposite side of same column for adjacent PARTITION_MAIN not on Grid
    col_touch_tol = mm_to_feet(150.0)
    part_grid_max = mm_to_feet(800.0)
    for key, cl in list(col_items_by_key.items()):
        col = cl[0]['col']
        if col is None:
            continue
        g = cl[0]['grid']
        # Only add partition on opposite side if column does not already have wraps on both sides of Grid
        sides_present = set(1 if x['v_face'] >= g['coord_v'] else -1 for x in cl)
        if len(sides_present) >= 2:
            continue
        existing_side = next(iter(sides_present))

        for pw in walls:
            if pw['role'] != 'PARTITION_MAIN' or pw['matched_grid'] is not None:
                continue
            if pw['orient_key'] != g['orient_key']:
                continue
            if (pw['v_core_center'] - g['coord_v']) * existing_side >= -mm_to_feet(20.0):
                continue
            if abs(pw['v_core_center'] - g['coord_v']) > part_grid_max:
                continue
            dist_col = _segment_to_bbox_dist_2d(
                pw['p0'].X, pw['p0'].Y, pw['p1'].X, pw['p1'].Y, col['bbox']
            )
            if dist_col > col_touch_tol:
                continue
            v_part, part_ref, _ = resolver.get_ref(pw)
            if part_ref is None or v_part is None:
                continue
            cl.append({
                'grid': g,
                'wall': pw,
                'v_face': v_part,
                'face_ref': part_ref,
                'u_min': cl[0]['u_min'],
                'u_max': cl[0]['u_max'],
                'col_id': cl[0]['col_id'],
                'col': col,
                'room_side': cl[0]['room_side'],
            })
            break

    col_dim_specs = []
    col_wrap_boxes_by_orient = {}

    for key, cl in col_items_by_key.items():
        g = cl[0]['grid']
        u_vec = g['u_vec']
        v_vec = g['v_vec']
        col = cl[0]['col']
        col_id = cl[0]['col_id']

        t_refs = [(g['coord_v'], g['ref'])]
        for x in cl:
            t_refs.append((x['v_face'], x['face_ref']))

        cleaned_refs = deduplicate_t_refs(doc, t_refs, min_gap_mm=5.0)
        if len(cleaned_refs) < 2:
            continue

        v_min = cleaned_refs[0][0]
        v_max = cleaned_refs[-1][0]

        all_wraps_this_col = wraps_by_col_id.get(col_id, [x['wall'] for x in cl])
        u_wrap_min, u_wrap_max = _compute_column_wrap_u_bounds(
            col, all_wraps_this_col, cl, u_vec, v_vec
        )

        # Record full UV extent of this column-wrap assembly to keep lining dims clear of it
        v_box_mins = [v_min]
        v_box_maxs = [v_max]
        for cw in all_wraps_this_col:
            if cw.get('bbox') is not None:
                _, _, wv0, wv1 = bbox_uv_bounds(cw['bbox'], u_vec, v_vec)
                v_box_mins.append(wv0)
                v_box_maxs.append(wv1)
        col_wrap_boxes_by_orient.setdefault(g['orient_key'], []).append(
            (u_wrap_min, u_wrap_max, min(v_box_mins), max(v_box_maxs))
        )

        exclude_ids = set(cw['id_val'] for cw in all_wraps_this_col)
        for x in cl:
            exclude_ids.add(x['wall']['id_val'])

        v_probes = [0.5 * (v_min + v_max)]
        for x in cl:
            sgn = 1.0 if x['room_side'] >= 0 else -1.0
            v_probes.append(x['v_face'] + sgn * mm_to_feet(180.0))

        dir_u, line_u = _choose_col_wrap_placement(
            u_wrap_min,
            u_wrap_max,
            v_min,
            v_max,
            v_probes,
            u_vec,
            v_vec,
            rooms,
            walls,
            exclude_ids,
            building_bbox,
            wall_edge_gap_ft,
        )

        col_dim_specs.append({
            'orient_key': g['orient_key'],
            'u_vec': u_vec,
            'v_vec': v_vec,
            'line_u': line_u,
            'dir_u': dir_u,
            'v_min': v_min,
            'v_max': v_max,
            'u_span_min': u_wrap_min,
            'u_span_max': u_wrap_max,
            'is_col_wrap': True,
            'refs': cleaned_refs,
        })

    # -----------------------------------------------------------------------
    # Group B: Interior Boundary / Lining Walls (never merged with column wraps)
    # -----------------------------------------------------------------------
    lining_by_grid = {}
    for w in lining_walls:
        g = _find_nearest_parallel_grid(w, grids, max_dist_v, max_gap_u)
        if g is None:
            continue
        v_face, face_ref = _get_th2_wall_ref(w, resolver, ref_mode)
        if face_ref is None or v_face is None:
            continue
        if abs(v_face - g['coord_v']) < min_face_grid_gap:
            continue
        key = (g['id_val'], g['orient_key'])
        lining_by_grid.setdefault(key, []).append({
            'grid': g,
            'wall': w,
            'v_face': v_face,
            'face_ref': face_ref,
            'u_min': w['u_min'],
            'u_max': w['u_max'],
            'room_id': _get_wall_room_id(w),
        })

    lining_dim_specs = []
    same_v_tol = mm_to_feet(15.0)
    contiguous_gap = mm_to_feet(200.0)

    for key, grp in lining_by_grid.items():
        grp.sort(key=lambda x: x['u_min'])
        clusters = []
        for it in grp:
            placed = False
            g = it['grid']
            for cl in clusters:
                rep = cl[-1]
                if abs(it['v_face'] - rep['v_face']) > same_v_tol:
                    continue
                if it['room_id'] != rep['room_id']:
                    continue
                cl_umax = max(x['u_max'] for x in cl)
                if it['u_min'] > cl_umax + contiguous_gap:
                    continue
                v_lo = min(g['coord_v'], it['v_face'])
                v_hi = max(g['coord_v'], it['v_face'])
                if _has_column_between_u(cl_umax, it['u_min'], v_lo, v_hi, g['u_vec'], g['v_vec'], columns):
                    continue
                cl.append(it)
                placed = True
                break
            if not placed:
                clusters.append([it])

        for cl in clusters:
            g = cl[0]['grid']
            u_vec = g['u_vec']
            v_vec = g['v_vec']
            # Pick longest wall segment in cluster for cleanest reference
            rep = max(cl, key=lambda x: x['u_max'] - x['u_min'])
            t_refs = [
                (g['coord_v'], g['ref']),
                (rep['v_face'], rep['face_ref']),
            ]
            cleaned_refs = deduplicate_t_refs(doc, t_refs, min_gap_mm=5.0)
            if len(cleaned_refs) < 2:
                continue

            v_min = cleaned_refs[0][0]
            v_max = cleaned_refs[-1][0]
            u_min = min(x['u_min'] for x in cl)
            u_max = max(x['u_max'] for x in cl)

            exclude_ids = set(x['wall']['id_val'] for x in cl)
            same_orient_col_specs = [
                sp for sp in col_dim_specs if sp['orient_key'] == g['orient_key']
            ]
            same_orient_cw_boxes = col_wrap_boxes_by_orient.get(g['orient_key'], [])

            sub_spans = _split_lining_span_by_partitions(
                u_min, u_max, v_min, v_max, u_vec, v_vec, walls, exclude_ids
            )

            for sub_u0, sub_u1 in sub_spans:
                line_u = _choose_lining_line_u(
                    sub_u0,
                    sub_u1,
                    v_min,
                    v_max,
                    u_vec,
                    v_vec,
                    walls,
                    same_orient_col_specs,
                    same_orient_cw_boxes,
                    exclude_ids,
                    wall_edge_gap_ft,
                    spacing_ft,
                )

                lining_dim_specs.append({
                    'orient_key': g['orient_key'],
                    'u_vec': u_vec,
                    'v_vec': v_vec,
                    'line_u': line_u,
                    'dir_u': 1,
                    'v_min': v_min,
                    'v_max': v_max,
                    'u_span_min': sub_u0,
                    'u_span_max': sub_u1,
                    'is_col_wrap': False,
                    'refs': cleaned_refs,
                })

    dim_specs = col_dim_specs + lining_dim_specs
    if not dim_specs:
        return 0, [(0, u"Không có tường biên/bao cột nào nằm gần trục (Grid) hợp lệ để Dim.")]

    # Resolve any remaining overlapping parallel TH2 dimensions
    _resolve_th2_overlaps(dim_specs, spacing_ft)

    # Filter out any TH2 dimensions that already exist in active view
    existing_dims = collect_existing_linear_dims(doc, view)
    dim_specs = [
        sp for sp in dim_specs
        if not _is_th2_spec_covered_by_existing(sp, existing_dims)
    ]

    # Create Revit Dimensions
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
