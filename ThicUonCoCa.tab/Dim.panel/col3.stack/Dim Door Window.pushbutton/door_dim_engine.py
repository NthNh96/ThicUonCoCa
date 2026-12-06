# -*- coding: utf-8 -*-
"""Collinear merging, Grid/Core-Centerline anchoring, 2-layer layout & anti-overlap engine for Dim Door/Window."""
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


# ---------------------------------------------------------------------------
# Reference deduplication & "W" prefix helper
# ---------------------------------------------------------------------------

def _dedup_labeled_refs(refs, tol_ft):
    """Sort & deduplicate (t, DB.Reference, priority) where lower priority wins (0=Opening, 1=Grid, 2=Wall)."""
    if not refs:
        return []
    sorted_refs = sorted(refs, key=lambda item: (item[0], item[2]))
    cleaned = []
    for t_val, ref, prio in sorted_refs:
        if ref is None:
            continue
        if cleaned and abs(t_val - cleaned[-1][0]) <= tol_ft:
            if prio < cleaned[-1][2]:
                cleaned[-1] = (t_val, ref, prio)
            continue
        cleaned.append((t_val, ref, prio))
    return cleaned


def _apply_segment_prefix(dim, u_vec, target_intervals, prefix_text):
    """Apply `prefix_text` (e.g. 'W' or '有効') to Dimension segments matching `target_intervals`."""
    if dim is None or not target_intervals or not prefix_text:
        return

    mid_tol = mm_to_feet(20.0)
    val_tol = mm_to_feet(12.0)

    def _matches_interval(seg_val, seg_orig):
        if seg_val is None or seg_orig is None:
            return False
        t_mid = proj_u(seg_orig, u_vec)
        for o_lo, o_hi in target_intervals:
            o_mid = 0.5 * (o_lo + o_hi)
            o_len = o_hi - o_lo
            if abs(t_mid - o_mid) <= mid_tol and abs(seg_val - o_len) <= val_tol:
                return True
        return False

    try:
        if dim.NumberOfSegments > 0:
            for seg in dim.Segments:
                try:
                    if _matches_interval(seg.Value, seg.Origin):
                        seg.Prefix = prefix_text
                except Exception:
                    continue
        else:
            if _matches_interval(dim.Value, dim.Origin):
                dim.Prefix = prefix_text
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Collinear Opening Track Clustering & Perpendicular Anchor Discovery
# ---------------------------------------------------------------------------

def _group_openings_into_tracks(openings):
    """Cluster collinear openings (same orient, exterior status, and v_coord within 60mm)."""
    collinear_tol = mm_to_feet(60.0)
    buckets = {}
    for op in openings:
        bkey = (op['orient_key'], bool(op['is_exterior']), op['ext_out_sign'] if op['is_exterior'] else 0)
        buckets.setdefault(bkey, []).append(op)

    tracks = []
    track_id = 0
    for bkey, grp in buckets.items():
        grp_sorted = sorted(grp, key=lambda o: o['v_coord'])
        clusters = []
        for op in grp_sorted:
            placed = False
            for cl in clusters:
                v_avg = sum(x['v_coord'] for x in cl) / float(len(cl))
                if abs(op['v_coord'] - v_avg) <= collinear_tol:
                    cl.append(op)
                    placed = True
                    break
            if not placed:
                clusters.append([op])

        for cl in clusters:
            cl.sort(key=lambda o: o['t_lo'])
            track_id += 1
            v_avg = sum(x['v_coord'] for x in cl) / float(len(cl))
            max_w = max(x['wall_width'] for x in cl)
            tracks.append({
                'id': track_id,
                'orient_key': bkey[0],
                'is_exterior': bkey[1],
                'ext_out_sign': bkey[2],
                'u_vec': cl[0]['u_vec'],
                'v_vec': cl[0]['v_vec'],
                'v_coord': v_avg,
                'max_wall_width': max_w,
                'openings': cl,
            })

    return tracks


def _collect_track_anchors(track, grids, walls, wall_resolver):
    """Collect perpendicular Grids and intersecting Wall Core Centerlines along `track`.

    Rule: If a Wall's Core Centerline coincides with a Grid (within 10mm), ONLY use the Grid.
    Returns (primary_anchors, fallback_anchors) as lists of {'t', 'ref', 'is_grid', 'prio'}.
    """
    u_vec = track['u_vec']
    v_vec = track['v_vec']
    v_coord = track['v_coord']

    grid_tol_v = mm_to_feet(2500.0)
    wall_touch_tol = mm_to_feet(400.0)
    coincide_tol = mm_to_feet(10.0)

    # 1. Perpendicular Grids crossing track
    grid_anchors = []
    for g in grids:
        if abs(g['u_vec'].DotProduct(u_vec)) > 0.05:
            continue
        t_g = proj_u(g['p0'], u_vec)
        inter_pt = uv_to_xyz(t_g, v_coord, u_vec, v_vec, 0.0)
        u_on_g = proj_u(inter_pt, g['u_vec'])
        if g['u_min'] - grid_tol_v <= u_on_g <= g['u_max'] + grid_tol_v:
            grid_anchors.append({
                't': t_g,
                'ref': g['ref'],
                'is_grid': True,
                'prio': 1,
            })

    # Deduplicate grids within 10mm
    grid_anchors.sort(key=lambda a: a['t'])
    cleaned_grids = []
    for ga in grid_anchors:
        if cleaned_grids and abs(ga['t'] - cleaned_grids[-1]['t']) <= coincide_tol:
            continue
        cleaned_grids.append(ga)

    def _coincides_with_grid(t_val):
        for ga in cleaned_grids:
            if abs(t_val - ga['t']) <= coincide_tol:
                return True
        return False

    # 2. Perpendicular Main Walls & fallback TH2 Walls touching track
    main_wall_anchors = []
    fallback_wall_anchors = []

    for w in walls:
        if abs(w['u_vec'].DotProduct(u_vec)) > 0.05:
            continue
        w_mid_pt = uv_to_xyz(
            0.5 * (w['u_min'] + w['u_max']),
            w['v_core_center'],
            w['u_vec'],
            w['v_vec'],
            0.0,
        )
        t_w = proj_u(w_mid_pt, u_vec)

        inter_pt = uv_to_xyz(t_w, v_coord, u_vec, v_vec, 0.0)
        u_on_w = proj_u(inter_pt, w['u_vec'])
        if u_on_w < w['u_min'] - wall_touch_tol or u_on_w > w['u_max'] + wall_touch_tol:
            continue

        # Strictly prefer Grid if Core Centerline coincides with any perpendicular Grid
        if w['matched_grid'] is not None or _coincides_with_grid(t_w):
            continue

        coord_v_ref, ref, is_grid = wall_resolver.get_ref(w)
        if ref is None or is_grid:
            continue

        anchor_entry = {
            't': t_w,
            'ref': ref,
            'is_grid': False,
            'prio': 2,
            'length': w['length'],
        }
        if w['role'] in ('EXTERIOR_MAIN', 'PARTITION_MAIN'):
            main_wall_anchors.append(anchor_entry)
        else:
            fallback_wall_anchors.append(anchor_entry)

    # Deduplicate collinear perpendicular walls at same t (keep longest wall's ref)
    def _dedup_wall_list(wlist):
        wlist.sort(key=lambda a: (a['t'], -a.get('length', 0.0)))
        out = []
        for wa in wlist:
            if out and abs(wa['t'] - out[-1]['t']) <= mm_to_feet(15.0):
                if wa.get('length', 0.0) > out[-1].get('length', 0.0):
                    out[-1] = wa
                continue
            out.append(wa)
        return out

    primary = list(cleaned_grids) + _dedup_wall_list(main_wall_anchors)
    primary.sort(key=lambda a: a['t'])

    fallback = _dedup_wall_list(fallback_wall_anchors)
    fallback.sort(key=lambda a: a['t'])

    return primary, fallback


def _find_bracketing_anchors(op, primary_anchors, fallback_anchors):
    """Find nearest left anchor (<= t_lo) and nearest right anchor (>= t_hi) for an opening."""
    t_lo = op['t_lo']
    t_hi = op['t_hi']
    edge_tol = mm_to_feet(10.0)
    max_search = mm_to_feet(12000.0)

    def _pick_left(pool):
        best = None
        for a in pool:
            if a['t'] <= t_lo + edge_tol:
                if (t_lo - a['t']) <= max_search:
                    best = a
            else:
                break
        return best

    def _pick_right(pool):
        for a in pool:
            if a['t'] >= t_hi - edge_tol:
                if (a['t'] - t_hi) <= max_search:
                    return a
        return None

    left_a = _pick_left(primary_anchors)
    if left_a is None:
        left_a = _pick_left(fallback_anchors)

    right_a = _pick_right(primary_anchors)
    if right_a is None:
        right_a = _pick_right(fallback_anchors)

    return left_a, right_a


# ---------------------------------------------------------------------------
# Building & Merging Dimension Stacks per Track
# ---------------------------------------------------------------------------

def _build_track_stacks(track, primary_anchors, fallback_anchors, merge_collinear):
    """Build merged (or bay-grouped) Layer 1 + coupled Layer 2 dimension stacks for a track."""
    bays = []
    for op in track['openings']:
        left_a, right_a = _find_bracketing_anchors(op, primary_anchors, fallback_anchors)
        refs = []
        if left_a is not None:
            refs.append((left_a['t'], left_a['ref'], left_a['prio']))
        refs.append((op['layer1'][0][0], op['layer1'][0][1], 0))
        refs.append((op['layer1'][1][0], op['layer1'][1][1], 0))
        if right_a is not None:
            refs.append((right_a['t'], right_a['ref'], right_a['prio']))

        dedup = _dedup_labeled_refs(refs, mm_to_feet(8.0))
        if len(dedup) < 2:
            continue

        l2_entries = []
        if op['layer2'] is not None:
            l2_entries.append({
                'refs': op['layer2'],
                'clear_interval': op.get('sliding_clear_interval'),
            })

        bays.append({
            't_min': dedup[0][0],
            't_max': dedup[-1][0],
            'refs': dedup,
            'openings': [op],
            'open_intervals': [(op['t_lo'], op['t_hi'])],
            'layer2_list': l2_entries,
        })

    if not bays:
        return []

    bays.sort(key=lambda b: b['t_min'])
    # When merge_collinear=True: merge contiguous/nearby bays up to 2500mm gap (matches PDF)
    # When merge_collinear=False: still merge strictly overlapping bays (same room bay) to avoid overlap
    gap_limit = mm_to_feet(2500.0) if merge_collinear else mm_to_feet(10.0)

    merged = [bays[0]]
    for nxt in bays[1:]:
        cur = merged[-1]
        if nxt['t_min'] <= cur['t_max'] + gap_limit:
            # Include any primary anchors strictly between cur.t_max and nxt.t_min
            if nxt['t_min'] > cur['t_max'] + mm_to_feet(20.0):
                for a in primary_anchors:
                    if cur['t_max'] + mm_to_feet(15.0) < a['t'] < nxt['t_min'] - mm_to_feet(15.0):
                        cur['refs'].append((a['t'], a['ref'], a['prio']))
            cur['refs'].extend(nxt['refs'])
            cur['refs'] = _dedup_labeled_refs(cur['refs'], mm_to_feet(8.0))
            cur['t_min'] = cur['refs'][0][0]
            cur['t_max'] = cur['refs'][-1][0]
            cur['openings'].extend(nxt['openings'])
            cur['open_intervals'].extend(nxt['open_intervals'])
            cur['layer2_list'].extend(nxt['layer2_list'])
        else:
            merged.append(nxt)

    stacks = []
    for m in merged:
        if len(m['refs']) < 2:
            continue
        stacks.append({
            'track_id': track['id'],
            'orient_key': track['orient_key'],
            'u_vec': track['u_vec'],
            'v_vec': track['v_vec'],
            'v_coord': track['v_coord'],
            'wall_width': track['max_wall_width'],
            'is_exterior': track['is_exterior'],
            'ext_out_sign': track['ext_out_sign'],
            't_min': m['t_min'],
            't_max': m['t_max'],
            'refs': m['refs'],
            'openings': m['openings'],
            'open_intervals': m['open_intervals'],
            'layer2_list': m['layer2_list'],
            'has_layer2': len(m['layer2_list']) > 0,
            'side_sign': 1,
            'pos_L1': 0.0,
            'pos_L2': 0.0,
        })
    return stacks


# ---------------------------------------------------------------------------
# Smart Side Selection, Corridor Sharing & Global Anti-Overlap Solver
# ---------------------------------------------------------------------------

def _clear_span_on_side(v_coord, t_min, t_max, side_sign, orient_key, u_vec, v_vec, all_walls):
    """Distance from v_coord along side_sign*v_vec to nearest parallel wall overlapping [t_min, t_max]."""
    best = mm_to_feet(8000.0)
    for w in all_walls:
        if w['orient_key'] != orient_key:
            continue
        dv = (w['v_wall_center'] - v_coord) * side_sign
        if dv <= mm_to_feet(120.0):
            continue
        ov = interval_overlap(t_min, t_max, w['u_min'], w['u_max'])
        if ov >= mm_to_feet(100.0):
            clear_d = max(0.0, dv - w['width'] * 0.5)
            if clear_d < best:
                best = clear_d
    return best


def _count_perp_crossings_on_side(v_coord, wall_width, t_min, t_max, side_sign, u_vec, v_vec, all_walls):
    """Count perpendicular walls protruding strictly into side_sign within (t_min, t_max)."""
    count = 0
    pad_t = mm_to_feet(80.0)
    protrude_min = wall_width * 0.5 + mm_to_feet(180.0)
    for w in all_walls:
        if abs(w['u_vec'].DotProduct(u_vec)) > 0.05:
            continue
        w_mid = uv_to_xyz(0.5 * (w['u_min'] + w['u_max']), w['v_wall_center'], w['u_vec'], w['v_vec'], 0.0)
        t_w = proj_u(w_mid, u_vec)
        if t_w <= t_min + pad_t or t_w >= t_max - pad_t:
            continue
        # Check how far w extends into side_sign relative to v_coord
        v_p0 = proj_v(w['p0'], v_vec)
        v_p1 = proj_v(w['p1'], v_vec)
        max_ext = max((v_p0 - v_coord) * side_sign, (v_p1 - v_coord) * side_sign)
        min_ext = min((v_p0 - v_coord) * side_sign, (v_p1 - v_coord) * side_sign)
        if max_ext >= protrude_min and min_ext <= protrude_min + mm_to_feet(1200.0):
            count += 1
    return count


def _count_swing_conflicts(openings, side_sign):
    cnt = 0
    for op in openings:
        if op['kind'] == 'sliding':
            continue
        if op.get('facing_v_sign', 0) == side_sign:
            cnt += 1
    return cnt


def _choose_side_for_stack(st, all_walls, offset_ft, spacing_ft):
    """Pick optimal side_sign (+1 or -1) for a stack."""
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

    sp_pos = _clear_span_on_side(v_coord, t_min, t_max, 1, orient_key, u_vec, v_vec, all_walls)
    sp_neg = _clear_span_on_side(v_coord, t_min, t_max, -1, orient_key, u_vec, v_vec, all_walls)

    cr_pos = _count_perp_crossings_on_side(v_coord, wall_w, t_min, t_max, 1, u_vec, v_vec, all_walls)
    cr_neg = _count_perp_crossings_on_side(v_coord, wall_w, t_min, t_max, -1, u_vec, v_vec, all_walls)

    sw_pos = _count_swing_conflicts(st['openings'], 1)
    sw_neg = _count_swing_conflicts(st['openings'], -1)

    min_usable = max(needed * 0.65, mm_to_feet(650.0))

    # 1. Strongly prefer a side with ZERO protruding perpendicular partitions (e.g. corridor side!)
    if cr_pos == 0 and cr_neg > 0 and sp_pos >= min_usable:
        return 1
    if cr_neg == 0 and cr_pos > 0 and sp_neg >= min_usable:
        return -1

    # 2. Prefer side that cleanly fits needed depth
    fit_pos = (sp_pos >= needed + mm_to_feet(120.0))
    fit_neg = (sp_neg >= needed + mm_to_feet(120.0))
    if fit_pos != fit_neg:
        return 1 if fit_pos else -1

    # 3. Prefer fewer perpendicular wall crossings
    if cr_pos != cr_neg and min(sp_pos, sp_neg) >= min_usable:
        return 1 if cr_pos < cr_neg else -1

    # 4. Prefer side avoiding door swing arcs when both sides are reasonably open
    if sw_pos != sw_neg and min(sp_pos, sp_neg) >= needed:
        return 1 if sw_pos < sw_neg else -1

    # 5. Otherwise pick wider room/space
    return 1 if sp_pos >= sp_neg else -1


def _has_wall_strictly_between(v_a, v_b, t0, t1, orient_key, all_walls):
    lo = min(v_a, v_b) + mm_to_feet(120.0)
    hi = max(v_a, v_b) - mm_to_feet(120.0)
    if hi <= lo:
        return False
    for w in all_walls:
        if w['orient_key'] != orient_key:
            continue
        if lo < w['v_wall_center'] < hi:
            if interval_overlap(t0, t1, w['u_min'], w['u_max']) >= mm_to_feet(150.0):
                return True
    return False


def _assign_positions_and_resolve_overlaps(stacks, all_walls, offset_ft, spacing_ft):
    """Assign Layer 1 & Layer 2 line positions, align tracks, share corridors, and resolve overlaps."""
    if not stacks:
        return

    # 1. Choose side_sign for every stack
    for st in stacks:
        st['side_sign'] = _choose_side_for_stack(st, all_walls, offset_ft, spacing_ft)

    # 2. Check per-track whether ANY stack on that track (with same side_sign) has Layer 2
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
            # Clamp interior initial offset if room is narrow
            clear_sp = _clear_span_on_side(
                st['v_coord'], st['t_min'], st['t_max'], s,
                st['orient_key'], st['u_vec'], st['v_vec'], all_walls,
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

    # 4. Opposing corridor sharing: ensure two opposing stacks in the same corridor never cross midpoint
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
            # Check they face EACH OTHER across the space between their walls
            dv = sj['v_coord'] - si['v_coord']
            if dv * si['side_sign'] <= mm_to_feet(300.0):
                continue
            ov_t0 = max(si['t_min'], sj['t_min'])
            ov_t1 = min(si['t_max'], sj['t_max'])
            if ov_t1 - ov_t0 <= mm_to_feet(100.0):
                continue
            if _has_wall_strictly_between(si['v_coord'], sj['v_coord'], ov_t0, ov_t1, si['orient_key'], all_walls):
                continue

            v_mid = 0.5 * (si['v_coord'] + sj['v_coord'])
            half_gap = 0.5 * min_corridor_gap

            for st_item in (si, sj):
                s = st_item['side_sign']
                has_l2_t = track_has_l2.get((st_item['track_id'], s), st_item['has_layer2'])
                limit_L1 = v_mid - s * half_gap
                # Exceeded midpoint share?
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

    # 5. Global anti-overlap solver for parallel overlapping stacks (keeps Layer 1 & Layer 2 rigidly coupled)
    min_sep = spacing_ft * 0.85
    by_orient = {}
    for st in stacks:
        by_orient.setdefault(st['orient_key'], []).append(st)

    for orient_key, grp in by_orient.items():
        # Exterior stacks anchored first, then interior stacks sorted by v_coord
        grp.sort(key=lambda s: (0 if s['is_exterior'] else 1, s['v_coord']))
        for _pass in range(3):
            moved_any = False
            for i in range(len(grp)):
                si = grp[i]
                bi_lo = min(si['pos_L1'], si['pos_L2'])
                bi_hi = max(si['pos_L1'], si['pos_L2'])
                for j in range(i + 1, len(grp)):
                    sj = grp[j]
                    # Skip stacks on the same track & same side that don't overlap in t
                    ov = interval_overlap(si['t_min'], si['t_max'], sj['t_min'], sj['t_max'])
                    if ov <= mm_to_feet(50.0):
                        continue
                    bj_lo = min(sj['pos_L1'], sj['pos_L2'])
                    bj_hi = max(sj['pos_L1'], sj['pos_L2'])

                    # Check gap between vertical intervals [bi_lo, bi_hi] and [bj_lo, bj_hi]
                    if bj_lo >= bi_hi + min_sep or bi_lo >= bj_hi + min_sep:
                        continue

                    # Overlap detected -> push sj away from si cleanly
                    shift_dir = float(sj['side_sign'])
                    if shift_dir > 0.0:
                        target_lo = bi_hi + spacing_ft
                        delta = target_lo - bj_lo
                    else:
                        target_hi = bi_lo - spacing_ft
                        delta = target_hi - bj_hi
                    if abs(delta) > mm_to_feet(1.0):
                        sj['pos_L1'] += delta
                        sj['pos_L2'] += delta
                        moved_any = True
            if not moved_any:
                break

    # 6. Wall-collision nudge: prevent any dim line from sitting directly on top of a parallel wall
    wall_clear = mm_to_feet(80.0)
    for st in stacks:
        s = float(st['side_sign'])
        lines_v = [st['pos_L1'], st['pos_L2']] if st['has_layer2'] else [st['pos_L1']]
        for w in all_walls:
            if w['orient_key'] != st['orient_key']:
                continue
            if abs(w['v_wall_center'] - st['v_coord']) <= mm_to_feet(80.0):
                continue
            if interval_overlap(st['t_min'], st['t_max'], w['u_min'], w['u_max']) <= mm_to_feet(150.0):
                continue
            w_lo = w['v_wall_center'] - w['width'] * 0.5 - wall_clear
            w_hi = w['v_wall_center'] + w['width'] * 0.5 + wall_clear
            hit = any(w_lo <= lv <= w_hi for lv in lines_v)
            if hit:
                # Nudge back slightly toward host wall if room permits, else past the wall
                if s > 0.0:
                    delta = (w_lo - max(lines_v)) if (w_lo - st['v_coord'] > st['wall_width'] * 0.5 + mm_to_feet(200.0)) else (w_hi - min(lines_v))
                else:
                    delta = (w_hi - min(lines_v)) if (st['v_coord'] - w_hi > st['wall_width'] * 0.5 + mm_to_feet(200.0)) else (w_lo - max(lines_v))
                st['pos_L1'] += delta
                st['pos_L2'] += delta
                lines_v = [st['pos_L1'], st['pos_L2']] if st['has_layer2'] else [st['pos_L1']]


# ---------------------------------------------------------------------------
# Main Runner
# ---------------------------------------------------------------------------

def run_door_window_dims(doc, view, ctx, wall_resolver, cfg, z_elev):
    """Build and create all Door / Window / Curtain Wall / Mullion Dimensions inside active Transaction."""
    openings = ctx['openings']
    skipped = list(ctx.get('skipped', []))
    if not openings:
        return 0, skipped

    grids = ctx['grids']
    basic_walls = ctx['walls']
    curtain_walls = ctx['curtain_walls']
    all_walls = basic_walls + curtain_walls

    offset_ft = mm_to_feet(cfg['offset_mm'])
    spacing_ft = mm_to_feet(cfg['spacing_mm'])
    dim_type = cfg.get('dim_type', None)
    merge_collinear = cfg.get('merge_collinear', True)
    add_w_prefix = cfg.get('add_w_prefix', True)

    tracks = _group_openings_into_tracks(openings)
    all_stacks = []
    for tr in tracks:
        primary_a, fallback_a = _collect_track_anchors(tr, grids, basic_walls, wall_resolver)
        tr_stacks = _build_track_stacks(tr, primary_a, fallback_a, merge_collinear)
        all_stacks.extend(tr_stacks)

    if not all_stacks:
        return 0, skipped

    _assign_positions_and_resolve_overlaps(all_stacks, all_walls, offset_ft, spacing_ft)

    created_count = 0
    prefix_jobs = []
    for idx, st in enumerate(all_stacks):
        u_vec = st['u_vec']
        v_vec = st['v_vec']

        # 1. Create Layer 1 (Total W + Grid / Wall Core Centerline anchors)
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

        # 2. Create Layer 2 (Sliding clear openings & Multi-panel / Mullion breakdowns)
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

    # Regenerate once so every newly created DimensionSegment has exact Origin & Value before setting prefixes
    if prefix_jobs:
        try:
            doc.Regenerate()
        except Exception:
            pass
        for dim, u_vec, intervals, pfx in prefix_jobs:
            _apply_segment_prefix(dim, u_vec, intervals, pfx)

    return created_count, skipped
