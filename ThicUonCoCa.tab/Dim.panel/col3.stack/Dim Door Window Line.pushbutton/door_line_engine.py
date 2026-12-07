# -*- coding: utf-8 -*-
"""Combined Door/Window/CurtainWall + Detail/Model Line & Grid Dimensioning Engine (Revit 2024).

Anchors all Doors, Windows, Curtain Walls & Mullions strictly to Grids and Detail/Model Lines
(NEVER references Walls). Supports:
- Sliding door clear opening with '有効' prefix
- Multi-panel / mullion 2-layer dims with scale-aware spacing (3mm * view.Scale)
- Collinear chain merging & 'W' prefix on opening widths
- Grid priority when Line coincides with Grid
- Corridor sharing & anti-overlap (including avoidance of existing dimensions in view)
"""
from __future__ import division, print_function

from pyrevit import DB

from revit_compat import mm_to_feet
from dim_engine import create_linear_dimension

from door_analysis import (
    interval_overlap,
    proj_u,
    proj_v,
    uv_to_xyz,
)
from door_dim_engine import (
    _apply_segment_prefix,
    _build_track_stacks,
    _count_swing_conflicts,
    _group_openings_into_tracks,
)
from line_analysis import collect_existing_linear_dims
from line_dim_engine import (
    _get_track_interval_ref,
    build_line_and_grid_tracks,
)


# ---------------------------------------------------------------------------
# Exterior Detection Fallback via Line/Grid Envelope
# ---------------------------------------------------------------------------

def _enrich_openings_with_line_envelope(openings, line_tracks):
    """Ensure exterior openings are flagged even if Walls/Rooms are hidden, using Line/Grid envelope."""
    tol_v = mm_to_feet(180.0)
    for op in openings:
        if op['is_exterior'] and op['ext_out_sign'] != 0:
            continue
        okey = op['orient_key']
        vc = op['v_coord']
        t_lo = op['t_lo']
        t_hi = op['t_hi']
        for tr in line_tracks:
            if not tr['is_exterior'] or tr['orient_key'] != okey:
                continue
            if abs(tr['coord_v'] - vc) > tol_v:
                continue
            for eu0, eu1, out_sgn in tr.get('exterior_edges', ()):
                if interval_overlap(t_lo, t_hi, eu0, eu1) >= mm_to_feet(80.0):
                    op['is_exterior'] = True
                    op['ext_out_sign'] = out_sgn
                    break
            if op['is_exterior']:
                break


# ---------------------------------------------------------------------------
# Perpendicular Anchor Discovery: ONLY Grids & Detail/Model Lines (NO Walls!)
# ---------------------------------------------------------------------------

def _collect_track_line_and_grid_anchors(track, grids, line_tracks):
    """Collect perpendicular Line/Grid tracks touching `track` (strictly NO Wall references).

    Rules:
    - Primary anchors: perpendicular tracks from `build_line_and_grid_tracks` (actual Lines snapped to
      Grid when coincident, plus outer building envelope Grid edges) that touch `track['v_coord']`.
    - Fallback anchors: any remaining perpendicular Grids in the view (only used if an opening has
      no primary Line/Grid anchor on its left or right side).
    - If a Line coincides with a Grid (within 15mm), ONLY the Grid reference is used.
    """
    u_vec = track['u_vec']
    v_vec = track['v_vec']
    v_coord = track['v_coord']

    touch_tol = mm_to_feet(650.0)
    grid_tol_v = mm_to_feet(2500.0)
    coincide_tol = mm_to_feet(15.0)

    primary = []
    primary_grid_ts = []

    for pt in line_tracks:
        if abs(pt['u_vec'].DotProduct(u_vec)) > 0.05:
            continue

        # Exact anchor point on perpendicular Line/Grid track
        grid_obj = pt.get('grid')
        if grid_obj is not None:
            try:
                anchor_pt = grid_obj['grid'].Curve.GetEndPoint(0)
            except Exception:
                anchor_pt = uv_to_xyz(0.5 * (pt['u_min'] + pt['u_max']), pt['coord_v'], pt['u_vec'], pt['v_vec'], 0.0)
        else:
            anchor_pt = uv_to_xyz(0.5 * (pt['u_min'] + pt['u_max']), pt['coord_v'], pt['u_vec'], pt['v_vec'], 0.0)

        t_pt = proj_u(anchor_pt, u_vec)
        inter_pt = uv_to_xyz(t_pt, v_coord, u_vec, v_vec, 0.0)
        u_on_pt = proj_u(inter_pt, pt['u_vec'])

        matched_iv_idx = None
        for iv_idx, (iv0, iv1) in enumerate(pt['intervals']):
            if iv0 - touch_tol <= u_on_pt <= iv1 + touch_tol:
                matched_iv_idx = iv_idx
                break

        if matched_iv_idx is None:
            continue

        ref = _get_track_interval_ref(pt, matched_iv_idx)
        if ref is None:
            continue

        is_grid = bool(pt['is_grid'])
        if is_grid:
            primary_grid_ts.append(t_pt)

        primary.append({
            't': t_pt,
            'ref': ref,
            'is_grid': is_grid,
            'prio': 1 if is_grid else 2,
            'length': pt['u_max'] - pt['u_min'],
        })

    # Also check every perpendicular Grid for exact coincidence with any non-grid Line anchor
    all_perp_grids = []
    for g in grids:
        if abs(g['u_vec'].DotProduct(u_vec)) > 0.05:
            continue
        g_pt = g.get('p0')
        if g_pt is None:
            try:
                g_pt = g['grid'].Curve.GetEndPoint(0)
            except Exception:
                g_pt = uv_to_xyz(0.5 * (g['u_min'] + g['u_max']), g['coord_v'], g['u_vec'], g['v_vec'], 0.0)
        t_g = proj_u(g_pt, u_vec)
        inter_pt = uv_to_xyz(t_g, v_coord, u_vec, v_vec, 0.0)
        u_on_g = proj_u(inter_pt, g['u_vec'])
        if g['u_min'] - grid_tol_v <= u_on_g <= g['u_max'] + grid_tol_v:
            all_perp_grids.append({
                't': t_g,
                'ref': g['ref'],
                'is_grid': True,
                'prio': 1,
                'length': g['u_max'] - g['u_min'],
            })

    # Upgrade any non-grid Line anchor coinciding with a perpendicular Grid to that Grid ref
    upgraded_primary = []
    for a in primary:
        if not a['is_grid']:
            matched_g = None
            for ga in all_perp_grids:
                if abs(a['t'] - ga['t']) <= coincide_tol:
                    matched_g = ga
                    break
            if matched_g is not None:
                upgraded_primary.append(matched_g)
                continue
        upgraded_primary.append(a)

    # Deduplicate primary anchors (Grid prio=1 strictly beats Line prio=2; longer line wins ties)
    upgraded_primary.sort(key=lambda a: (a['t'], a['prio'], -a.get('length', 0.0)))
    cleaned_primary = []
    for a in upgraded_primary:
        if cleaned_primary and abs(a['t'] - cleaned_primary[-1]['t']) <= coincide_tol:
            if a['prio'] < cleaned_primary[-1]['prio']:
                cleaned_primary[-1] = a
            continue
        cleaned_primary.append(a)

    # Fallback pool: remaining perpendicular Grids (only used if an opening lacks a primary anchor on a side)
    all_perp_grids.sort(key=lambda a: a['t'])
    fallback = []
    for ga in all_perp_grids:
        if fallback and abs(ga['t'] - fallback[-1]['t']) <= coincide_tol:
            continue
        fallback.append(ga)

    return cleaned_primary, fallback


# ---------------------------------------------------------------------------
# Obstacle Geometry Representation (for Side Selection & Anti-Overlap only)
# ---------------------------------------------------------------------------

def _build_layout_obstacles(line_tracks, all_walls):
    """Build lightweight 2D segment obstacles from Line/Grid tracks + Walls (for geometry clearance only)."""
    obstacles = []
    for tr in line_tracks:
        for iv0, iv1 in tr['intervals']:
            p0 = uv_to_xyz(iv0, tr['coord_v'], tr['u_vec'], tr['v_vec'], 0.0)
            p1 = uv_to_xyz(iv1, tr['coord_v'], tr['u_vec'], tr['v_vec'], 0.0)
            obstacles.append({
                'orient_key': tr['orient_key'],
                'u_vec': tr['u_vec'],
                'v_vec': tr['v_vec'],
                'u_min': iv0,
                'u_max': iv1,
                'v_center': tr['coord_v'],
                'width': mm_to_feet(100.0),
                'p0': p0,
                'p1': p1,
            })

    for w in all_walls:
        obstacles.append({
            'orient_key': w['orient_key'],
            'u_vec': w['u_vec'],
            'v_vec': w['v_vec'],
            'u_min': w['u_min'],
            'u_max': w['u_max'],
            'v_center': w['v_wall_center'],
            'width': w['width'],
            'p0': w['p0'],
            'p1': w['p1'],
        })
    return obstacles


def _clear_span_on_side(v_coord, t_min, t_max, side_sign, orient_key, obstacles):
    best = mm_to_feet(8000.0)
    for ob in obstacles:
        if ob['orient_key'] != orient_key:
            continue
        dv = (ob['v_center'] - v_coord) * side_sign
        if dv <= mm_to_feet(120.0):
            continue
        ov = interval_overlap(t_min, t_max, ob['u_min'], ob['u_max'])
        if ov >= mm_to_feet(100.0):
            clear_d = max(0.0, dv - ob['width'] * 0.5)
            if clear_d < best:
                best = clear_d
    return best


def _count_perp_crossings_on_side(v_coord, wall_width, t_min, t_max, side_sign, u_vec, v_vec, obstacles):
    count = 0
    pad_t = mm_to_feet(80.0)
    protrude_min = wall_width * 0.5 + mm_to_feet(180.0)
    seen_ts = []
    for ob in obstacles:
        if abs(ob['u_vec'].DotProduct(u_vec)) > 0.05:
            continue
        ob_mid = uv_to_xyz(0.5 * (ob['u_min'] + ob['u_max']), ob['v_center'], ob['u_vec'], ob['v_vec'], 0.0)
        t_ob = proj_u(ob_mid, u_vec)
        if t_ob <= t_min + pad_t or t_ob >= t_max - pad_t:
            continue
        v_p0 = proj_v(ob['p0'], v_vec)
        v_p1 = proj_v(ob['p1'], v_vec)
        max_ext = max((v_p0 - v_coord) * side_sign, (v_p1 - v_coord) * side_sign)
        min_ext = min((v_p0 - v_coord) * side_sign, (v_p1 - v_coord) * side_sign)
        if max_ext >= protrude_min and min_ext <= protrude_min + mm_to_feet(1200.0):
            if not any(abs(t_ob - prev) <= mm_to_feet(40.0) for prev in seen_ts):
                seen_ts.append(t_ob)
                count += 1
    return count


def _choose_side_for_stack(st, obstacles, offset_ft, spacing_ft):
    if st['is_exterior'] and st['ext_out_sign'] != 0:
        return st['ext_out_sign']

    v_coord = st['v_coord']
    t_min = st['t_min']
    t_max = st['t_max']
    orient_key = st['orient_key']
    u_vec = st['u_vec']
    v_vec = st['v_vec']
    wall_w = st['wall_width']

    needed = wall_w * 0.5 + offset_ft + (spacing_ft if st['has_layer2'] else 0.0)

    sp_pos = _clear_span_on_side(v_coord, t_min, t_max, 1, orient_key, obstacles)
    sp_neg = _clear_span_on_side(v_coord, t_min, t_max, -1, orient_key, obstacles)

    cr_pos = _count_perp_crossings_on_side(v_coord, wall_w, t_min, t_max, 1, u_vec, v_vec, obstacles)
    cr_neg = _count_perp_crossings_on_side(v_coord, wall_w, t_min, t_max, -1, u_vec, v_vec, obstacles)

    sw_pos = _count_swing_conflicts(st['openings'], 1)
    sw_neg = _count_swing_conflicts(st['openings'], -1)

    min_usable = max(needed * 0.65, mm_to_feet(650.0))

    if cr_pos == 0 and cr_neg > 0 and sp_pos >= min_usable:
        return 1
    if cr_neg == 0 and cr_pos > 0 and sp_neg >= min_usable:
        return -1

    fit_pos = (sp_pos >= needed + mm_to_feet(120.0))
    fit_neg = (sp_neg >= needed + mm_to_feet(120.0))
    if fit_pos != fit_neg:
        return 1 if fit_pos else -1

    if cr_pos != cr_neg and min(sp_pos, sp_neg) >= min_usable:
        return 1 if cr_pos < cr_neg else -1

    if sw_pos != sw_neg and min(sp_pos, sp_neg) >= needed:
        return 1 if sw_pos < sw_neg else -1

    return 1 if sp_pos >= sp_neg else -1


def _has_obstacle_strictly_between(v_a, v_b, t0, t1, orient_key, obstacles):
    lo = min(v_a, v_b) + mm_to_feet(120.0)
    hi = max(v_a, v_b) - mm_to_feet(120.0)
    if hi <= lo:
        return False
    for ob in obstacles:
        if ob['orient_key'] != orient_key:
            continue
        if lo < ob['v_center'] < hi:
            if interval_overlap(t0, t1, ob['u_min'], ob['u_max']) >= mm_to_feet(150.0):
                return True
    return False


def _assign_positions_and_resolve_overlaps(stacks, obstacles, existing_dims, offset_ft, spacing_ft):
    """Assign Layer 1 & Layer 2 line positions, share corridors, and avoid both new & existing dims."""
    if not stacks:
        return

    # 1. Choose side_sign for every stack
    for st in stacks:
        st['side_sign'] = _choose_side_for_stack(st, obstacles, offset_ft, spacing_ft)

    # 2. Align per-track Layer 1 baseline when ANY stack on that track has Layer 2
    track_has_l2 = {}
    for st in stacks:
        key = (st['track_id'], st['side_sign'])
        if st['has_layer2']:
            track_has_l2[key] = True

    # 3. Initial Layer 2 (closer) and Layer 1 (outer) placement
    for st in stacks:
        s = st['side_sign']
        half_w = st['wall_width'] * 0.5
        has_l2_track = track_has_l2.get((st['track_id'], s), False)

        if st['is_exterior']:
            eff_offset = offset_ft
        else:
            clear_sp = _clear_span_on_side(
                st['v_coord'], st['t_min'], st['t_max'], s, st['orient_key'], obstacles
            )
            needed_extra = spacing_ft if has_l2_track else 0.0
            max_fit_off = max(mm_to_feet(180.0), clear_sp - half_w - needed_extra - mm_to_feet(150.0))
            eff_offset = min(offset_ft, max_fit_off)

        if has_l2_track:
            st['pos_L2'] = st['v_coord'] + s * (half_w + eff_offset)
            st['pos_L1'] = st['pos_L2'] + s * spacing_ft
        else:
            st['pos_L1'] = st['v_coord'] + s * (half_w + eff_offset)
            st['pos_L2'] = st['pos_L1']

    # 4. Opposing corridor sharing
    min_corridor_gap = max(spacing_ft, mm_to_feet(250.0))
    n = len(stacks)
    for i in range(n):
        si = stacks[i]
        if si['is_exterior']:
            continue
        for j in range(i + 1, n):
            sj = stacks[j]
            if sj['is_exterior'] or sj['orient_key'] != si['orient_key']:
                continue
            if si['side_sign'] != -sj['side_sign']:
                continue
            dv = sj['v_coord'] - si['v_coord']
            if dv * si['side_sign'] <= mm_to_feet(300.0):
                continue
            ov_t0 = max(si['t_min'], sj['t_min'])
            ov_t1 = min(si['t_max'], sj['t_max'])
            if ov_t1 - ov_t0 <= mm_to_feet(100.0):
                continue
            if _has_obstacle_strictly_between(si['v_coord'], sj['v_coord'], ov_t0, ov_t1, si['orient_key'], obstacles):
                continue

            v_mid = 0.5 * (si['v_coord'] + sj['v_coord'])
            half_gap = 0.5 * min_corridor_gap

            for st_item in (si, sj):
                s = st_item['side_sign']
                has_l2_t = track_has_l2.get((st_item['track_id'], s), st_item['has_layer2'])
                limit_L1 = v_mid - s * half_gap
                if (st_item['pos_L1'] - limit_L1) * s > 0.0:
                    min_inner = st_item['v_coord'] + s * (st_item['wall_width'] * 0.5 + mm_to_feet(120.0))
                    if has_l2_t:
                        cand_L1 = limit_L1
                        cand_L2 = cand_L1 - s * spacing_ft
                        if (cand_L2 - min_inner) * s < 0.0:
                            cand_L2 = min_inner
                            cand_L1 = cand_L2 + s * spacing_ft
                        st_item['pos_L1'] = cand_L1
                        st_item['pos_L2'] = cand_L2
                    else:
                        cand_L1 = limit_L1
                        if (cand_L1 - min_inner) * s < 0.0:
                            cand_L1 = min_inner
                        st_item['pos_L1'] = cand_L1
                        st_item['pos_L2'] = cand_L1

    # 5. Avoid existing linear dimensions already in view (e.g. from Dim Line!)
    min_sep = spacing_ft * 0.85
    if existing_dims:
        for st in stacks:
            s = float(st['side_sign'])
            okey = st['orient_key']
            for _pass in range(3):
                bumped = False
                b_lo = min(st['pos_L1'], st['pos_L2'])
                b_hi = max(st['pos_L1'], st['pos_L2'])
                for ex in existing_dims:
                    if ex['orient_key'] != okey:
                        continue
                    if ex['t_min'] is None or ex['t_max'] is None:
                        continue
                    if interval_overlap(st['t_min'], st['t_max'], ex['t_min'], ex['t_max']) <= mm_to_feet(50.0):
                        continue
                    ep = ex['line_pos']
                    if b_lo - min_sep < ep < b_hi + min_sep:
                        if s > 0.0:
                            delta = (ep + spacing_ft) - b_lo
                        else:
                            delta = (ep - spacing_ft) - b_hi
                        if abs(delta) > mm_to_feet(1.0) and abs(delta) <= spacing_ft * 3.0:
                            st['pos_L1'] += delta
                            st['pos_L2'] += delta
                            bumped = True
                            break
                if not bumped:
                    break

    # 6. Global anti-overlap solver between newly created stacks
    by_orient = {}
    for st in stacks:
        by_orient.setdefault(st['orient_key'], []).append(st)

    for orient_key, grp in by_orient.items():
        grp.sort(key=lambda s: (0 if s['is_exterior'] else 1, s['v_coord']))
        for _pass in range(3):
            moved_any = False
            for i in range(len(grp)):
                si = grp[i]
                bi_lo = min(si['pos_L1'], si['pos_L2'])
                bi_hi = max(si['pos_L1'], si['pos_L2'])
                for j in range(i + 1, len(grp)):
                    sj = grp[j]
                    if interval_overlap(si['t_min'], si['t_max'], sj['t_min'], sj['t_max']) <= mm_to_feet(50.0):
                        continue
                    bj_lo = min(sj['pos_L1'], sj['pos_L2'])
                    bj_hi = max(sj['pos_L1'], sj['pos_L2'])
                    if bj_lo >= bi_hi + min_sep or bi_lo >= bj_hi + min_sep:
                        continue
                    shift_dir = float(sj['side_sign'])
                    if shift_dir > 0.0:
                        delta = (bi_hi + spacing_ft) - bj_lo
                    else:
                        delta = (bi_lo - spacing_ft) - bj_hi
                    if abs(delta) > mm_to_feet(1.0):
                        sj['pos_L1'] += delta
                        sj['pos_L2'] += delta
                        moved_any = True
            if not moved_any:
                break

    # 7. Obstacle-collision nudge (keep dim lines off parallel walls/lines)
    ob_clear = mm_to_feet(75.0)
    for st in stacks:
        s = float(st['side_sign'])
        lines_v = [st['pos_L1'], st['pos_L2']] if st['has_layer2'] else [st['pos_L1']]
        for ob in obstacles:
            if ob['orient_key'] != st['orient_key']:
                continue
            if abs(ob['v_center'] - st['v_coord']) <= mm_to_feet(80.0):
                continue
            if interval_overlap(st['t_min'], st['t_max'], ob['u_min'], ob['u_max']) <= mm_to_feet(150.0):
                continue
            o_lo = ob['v_center'] - ob['width'] * 0.5 - ob_clear
            o_hi = ob['v_center'] + ob['width'] * 0.5 + ob_clear
            if any(o_lo <= lv <= o_hi for lv in lines_v):
                if s > 0.0:
                    delta = (o_lo - max(lines_v)) if (o_lo - st['v_coord'] > st['wall_width'] * 0.5 + mm_to_feet(200.0)) else (o_hi - min(lines_v))
                else:
                    delta = (o_hi - min(lines_v)) if (st['v_coord'] - o_hi > st['wall_width'] * 0.5 + mm_to_feet(200.0)) else (o_lo - max(lines_v))
                st['pos_L1'] += delta
                st['pos_L2'] += delta
                lines_v = [st['pos_L1'], st['pos_L2']] if st['has_layer2'] else [st['pos_L1']]


# ---------------------------------------------------------------------------
# Main Runner
# ---------------------------------------------------------------------------

def run_door_window_line_dims(doc, view, door_ctx, line_ctx, cfg, z_elev):
    """Create Door/Window/CurtainWall Dimensions anchored strictly to Detail/Model Lines & Grids."""
    openings = door_ctx['openings']
    skipped = list(door_ctx.get('skipped', []))
    if not openings:
        return 0, skipped

    grids = line_ctx['grids']
    lines = line_ctx['lines']
    line_tracks = build_line_and_grid_tracks(
        lines,
        grids,
        line_ctx['exterior_grid_edges'],
        line_ctx['active_grid_spans'],
        line_ctx['building_bbox'],
    )

    _enrich_openings_with_line_envelope(openings, line_tracks)

    all_walls = door_ctx.get('walls', []) + door_ctx.get('curtain_walls', [])
    obstacles = _build_layout_obstacles(line_tracks, all_walls)
    existing_dims = collect_existing_linear_dims(doc, view)

    offset_ft = mm_to_feet(cfg['offset_mm'])
    spacing_ft = mm_to_feet(cfg['spacing_mm'])
    dim_type = cfg.get('dim_type', None)
    merge_collinear = cfg.get('merge_collinear', True)
    add_w_prefix = cfg.get('add_w_prefix', True)

    tracks = _group_openings_into_tracks(openings)
    all_stacks = []
    for tr in tracks:
        primary_a, fallback_a = _collect_track_line_and_grid_anchors(tr, grids, line_tracks)
        tr_stacks = _build_track_stacks(tr, primary_a, fallback_a, merge_collinear)
        all_stacks.extend(tr_stacks)

    if not all_stacks:
        return 0, skipped

    _assign_positions_and_resolve_overlaps(all_stacks, obstacles, existing_dims, offset_ft, spacing_ft)

    created_count = 0
    prefix_jobs = []
    for idx, st in enumerate(all_stacks):
        u_vec = st['u_vec']
        v_vec = st['v_vec']

        # 1. Layer 1: Total W + Grid / Line anchors (zero Wall references)
        t_refs_l1 = [(t_val, ref) for t_val, ref, _ in st['refs']]
        p0 = uv_to_xyz(st['t_min'], st['pos_L1'], u_vec, v_vec, z_elev)
        p1 = uv_to_xyz(st['t_max'], st['pos_L1'], u_vec, v_vec, z_elev)
        if p0.DistanceTo(p1) >= mm_to_feet(15.0):
            dim_line = DB.Line.CreateBound(p0, p1)
            dim, err = create_linear_dimension(doc, view, dim_line, t_refs_l1, dim_type=dim_type)
            if dim is not None:
                created_count += 1
                if add_w_prefix and st['open_intervals']:
                    prefix_jobs.append((dim, u_vec, st['open_intervals'], u"W"))
            else:
                skipped.append((u"Lớp 1 #{}".format(idx + 1), err))

        # 2. Layer 2: Sliding clear openings ("有効") & Multi-panel / Mullion breakdowns
        for sub_idx, l2_entry in enumerate(st['layer2_list']):
            l2_refs = l2_entry['refs'] if isinstance(l2_entry, dict) else l2_entry
            clear_iv = l2_entry.get('clear_interval') if isinstance(l2_entry, dict) else None
            if not l2_refs or len(l2_refs) < 3:
                continue
            l2_sorted = sorted(l2_refs, key=lambda x: x[0])
            q0 = uv_to_xyz(l2_sorted[0][0], st['pos_L2'], u_vec, v_vec, z_elev)
            q1 = uv_to_xyz(l2_sorted[-1][0], st['pos_L2'], u_vec, v_vec, z_elev)
            if q0.DistanceTo(q1) < mm_to_feet(15.0):
                continue
            l2_line = DB.Line.CreateBound(q0, q1)
            dim2, err2 = create_linear_dimension(doc, view, l2_line, l2_sorted, dim_type=dim_type)
            if dim2 is not None:
                created_count += 1
                if clear_iv is not None:
                    prefix_jobs.append((dim2, u_vec, [clear_iv], u"有効"))
            else:
                skipped.append((u"Lớp 2 #{}.{}".format(idx + 1, sub_idx + 1), err2))

    # Regenerate once so every DimensionSegment has exact Origin & Value before applying 'W' / '有効'
    if prefix_jobs:
        try:
            doc.Regenerate()
        except Exception:
            pass
        for dim, u_vec, intervals, pfx in prefix_jobs:
            _apply_segment_prefix(dim, u_vec, intervals, pfx)

    return created_count, skipped
