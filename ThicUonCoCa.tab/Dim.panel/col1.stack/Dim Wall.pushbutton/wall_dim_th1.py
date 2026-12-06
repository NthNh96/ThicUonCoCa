# -*- coding: utf-8 -*-
"""TH1 Algorithm: Partition & Exterior Wall-to-Wall / Grid Dimensioning (Revit 2024)."""
from __future__ import division, print_function

from pyrevit import DB

from revit_compat import get_id_val, mm_to_feet
from dim_engine import create_linear_dimension
from wall_analysis import (
    collect_existing_linear_dims,
    proj_u,
    proj_v,
    uv_to_xyz,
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


def _ortho_key(orient_key):
    """Return perpendicular orientation key for H/V, or None for angled."""
    if orient_key == 'H':
        return 'V'
    if orient_key == 'V':
        return 'H'
    return None


def _are_perpendicular(track_a, track_b):
    """Check if two WallTracks are perpendicular in XY."""
    return abs(track_a['u_vec'].DotProduct(track_b['u_vec'])) < 0.05


def _dedup_chain_refs(refs, tol_ft):
    """Sort and deduplicate (t, Reference, is_grid, seg_key) tuples, preferring is_grid=True."""
    if not refs:
        return []
    sorted_refs = sorted(refs, key=lambda item: item[0])
    cleaned = []
    for item in sorted_refs:
        t_val, ref, is_grid = item[0], item[1], item[2]
        seg_key = item[3] if len(item) > 3 else None
        if ref is None:
            continue
        if cleaned and abs(t_val - cleaned[-1][0]) <= tol_ft:
            # Prefer Grid reference over Wall reference
            if is_grid and not cleaned[-1][2]:
                cleaned[-1] = (t_val, ref, True, seg_key)
            continue
        cleaned.append((t_val, ref, bool(is_grid), seg_key))
    return cleaned


def build_wall_tracks(th1_walls, resolver):
    """Group collinear walls into WallTracks, resolving Grid or Core/Wall Centerline refs."""
    collinear_tol = mm_to_feet(15.0)
    gap_tol = mm_to_feet(600.0)

    by_orient = {}
    for w in th1_walls:
        by_orient.setdefault(w['orient_key'], []).append(w)

    tracks = []
    track_idx = 0

    for orient_key, group in by_orient.items():
        # Sort by v_core_center so collinear walls cluster together
        group_sorted = sorted(group, key=lambda item: item['v_core_center'])
        clusters = []

        for w in group_sorted:
            placed = False
            w_grid_id = w['matched_grid']['id_val'] if w['matched_grid'] is not None else None
            for cl in clusters:
                rep = cl[0]
                rep_grid_id = rep['matched_grid']['id_val'] if rep['matched_grid'] is not None else None
                if w_grid_id is not None and rep_grid_id is not None and w_grid_id == rep_grid_id:
                    cl.append(w)
                    placed = True
                    break
                if abs(w['v_core_center'] - rep['v_core_center']) <= collinear_tol:
                    cl.append(w)
                    placed = True
                    break
            if not placed:
                clusters.append([w])

        for cl in clusters:
            # Pick Grid if any wall in cluster coincides with a Grid
            grid_obj = None
            for w in cl:
                if w['matched_grid'] is not None:
                    grid_obj = w['matched_grid']
                    break

            if grid_obj is not None:
                coord_v = grid_obj['coord_v']
                ref = grid_obj['ref']
                is_grid = True
            else:
                # Pick longest wall in cluster for centerline reference
                longest_w = max(cl, key=lambda item: item['length'])
                coord_v, ref, is_grid = resolver.get_ref(longest_w)
                if ref is None or coord_v is None:
                    continue

            u_vec = cl[0]['u_vec']
            v_vec = cl[0]['v_vec']
            raw_ivs = [(w['u_min'], w['u_max']) for w in cl]
            merged_ivs = _merge_intervals(raw_ivs, gap_tol)
            u_min = min(iv[0] for iv in merged_ivs)
            u_max = max(iv[1] for iv in merged_ivs)
            is_ext = any(w['role'] == 'EXTERIOR_MAIN' for w in cl)
            is_part = any(w['role'] == 'PARTITION_MAIN' for w in cl)
            max_width = max(w['width'] for w in cl)

            # Resolve exact per-interval Wall & Reference so collinear walls in separate rooms
            # always dimension their own Wall element instead of a distant collinear Wall
            iv_tol = mm_to_feet(5.0)
            interval_walls = []
            interval_refs = []
            for iv0, iv1 in merged_ivs:
                in_iv = [
                    w for w in cl
                    if w['u_max'] >= iv0 - iv_tol and w['u_min'] <= iv1 + iv_tol
                ]
                rep_w = max(in_iv, key=lambda item: item['length']) if in_iv else max(cl, key=lambda item: item['length'])
                interval_walls.append(rep_w)
                if is_grid:
                    interval_refs.append(ref)
                else:
                    _, iv_ref, _ = resolver.get_ref(rep_w)
                    interval_refs.append(iv_ref if iv_ref is not None else ref)

            track_idx += 1
            tracks.append({
                'id': track_idx,
                'orient_key': orient_key,
                'u_vec': u_vec,
                'v_vec': v_vec,
                'coord_v': coord_v,
                'ref': ref,
                'interval_refs': interval_refs,
                'interval_walls': interval_walls,
                'is_grid': is_grid,
                'grid': grid_obj,
                'walls': cl,
                'intervals': merged_ivs,
                'u_min': u_min,
                'u_max': u_max,
                'is_exterior': is_ext,
                'is_partition': is_part,
                'max_width': max_width,
            })

    return tracks


def _track_touches_interval(perp_track, host_u0, host_u1, host_v, tol_ft):
    """Check if perp_track (in host's perpendicular frame) intersects [host_u0, host_u1] at host_v."""
    # perp_track['coord_v'] is its position along host's u axis (if same handedness or opposite)
    # Use world XY midpoint projection to avoid sign ambiguity for arbitrary frames
    p_u_vec = perp_track['u_vec']
    p_v_vec = perp_track['v_vec']
    # Compute perp_track's coordinate along host_u and host_v? Instead check in perp_track's own frame:
    # A point on host_track at (u, host_v) in host frame:
    return False  # Replaced by direct frame conversion helper below


def _track_anchor_point(track):
    """Return a 2D point lying precisely on the track's Grid or core centerline."""
    grid_obj = track.get('grid')
    if grid_obj is not None:
        try:
            return grid_obj['grid'].Curve.GetEndPoint(0)
        except Exception:
            pass
    u_mid = 0.5 * (track['u_min'] + track['u_max'])
    return uv_to_xyz(u_mid, track['coord_v'], track['u_vec'], track['v_vec'], 0.0)


def _perp_coord_on_host(perp_track, host_u_vec):
    """Return coordinate of perp_track line along host_u_vec."""
    return proj_u(_track_anchor_point(perp_track), host_u_vec)


def _host_coord_on_perp(host_track, perp_u_vec):
    """Return coordinate of host_track line along perp_u_vec."""
    return proj_u(_track_anchor_point(host_track), perp_u_vec)


def _find_intersecting_perp_tracks(host_track, host_iv, all_tracks, tol_ft):
    """Return [(t_along_host, perp_track, iv_idx), ...] for perpendicular tracks touching host_iv."""
    u0, u1 = host_iv
    host_u_vec = host_track['u_vec']
    hits = []

    for pt in all_tracks:
        if pt['id'] == host_track['id']:
            continue
        if not _are_perpendicular(host_track, pt):
            continue

        # Coordinate of perp_track along host_u_vec
        t_val = _perp_coord_on_host(pt, host_u_vec)
        if t_val < u0 - tol_ft or t_val > u1 + tol_ft:
            continue

        # Coordinate of host_track along perp_track's u_vec
        h_on_p = _host_coord_on_perp(host_track, pt['u_vec'])
        matched_iv_idx = None
        for iv_idx, (p_iv0, p_iv1) in enumerate(pt['intervals']):
            if p_iv0 - tol_ft <= h_on_p <= p_iv1 + tol_ft:
                matched_iv_idx = iv_idx
                break

        if matched_iv_idx is not None:
            hits.append((t_val, pt, matched_iv_idx))

    hits.sort(key=lambda item: item[0])
    return hits


def _is_exposed_exterior_segment(w, all_tracks, building_bbox):
    """Check outward side (+1 or -1) for an EXTERIOR_MAIN wall; return outward_sign or 0 if interior."""
    if w['room_side'] != 0:
        return -w['room_side']

    # Fallback when rooms are absent: compare distance to building_bbox edges
    u_mid = 0.5 * (w['u_min'] + w['u_max'])
    vc = w['v_wall_center']
    u_vec = w['u_vec']
    v_vec = w['v_vec']
    # Count parallel tracks on +v and -v sides overlapping [u_min, u_max]
    pos_count = 0
    neg_count = 0
    for tr in all_tracks:
        if tr['orient_key'] != w['orient_key']:
            continue
        if abs(tr['coord_v'] - vc) <= mm_to_feet(100.0):
            continue
        ov = max(0.0, min(tr['u_max'], w['u_max']) - max(tr['u_min'], w['u_min']))
        if ov < mm_to_feet(200.0):
            continue
        if tr['coord_v'] > vc:
            pos_count += 1
        else:
            neg_count += 1

    if pos_count == 0 and neg_count > 0:
        return 1
    if neg_count == 0 and pos_count > 0:
        return -1

    # Tie-breaker using building bbox
    pt_pos = uv_to_xyz(u_mid, vc + 1.0, u_vec, v_vec, 0.0)
    pt_neg = uv_to_xyz(u_mid, vc - 1.0, u_vec, v_vec, 0.0)
    xmin, ymin, xmax, ymax = building_bbox
    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)
    d_pos = (pt_pos.X - cx) ** 2 + (pt_pos.Y - cy) ** 2
    d_neg = (pt_neg.X - cx) ** 2 + (pt_neg.Y - cy) ** 2
    return 1 if d_pos >= d_neg else -1


def _clear_span_on_side(host_track, iv, side_sign, all_tracks):
    """Return distance from host_track to nearest parallel track on side_sign overlapping iv."""
    u0, u1 = iv
    vc = host_track['coord_v']
    best_dist = mm_to_feet(15000.0)
    for tr in all_tracks:
        if tr['id'] == host_track['id'] or tr['orient_key'] != host_track['orient_key']:
            continue
        dv = (tr['coord_v'] - vc) * side_sign
        if dv <= mm_to_feet(150.0):
            continue
        # Must overlap along u
        ov = 0.0
        for a, b in tr['intervals']:
            ov = max(ov, min(u1, b) - max(u0, a))
        if ov >= mm_to_feet(100.0):
            if dv < best_dist:
                best_dist = dv
    return best_dist


def _make_chain(
    dim_orient_key,
    u_vec,
    v_vec,
    line_pos,
    refs,
    is_exterior,
    outward_sign=0,
    seg_keys=None,
    non_grid_seg_keys=None,
    track_ids=None,
):
    """Create a normalized dimension chain dictionary."""
    deduped = _dedup_chain_refs(refs, mm_to_feet(10.0))
    if len(deduped) < 2:
        return None
    elem_ids = set()
    derived_seg_keys = set()
    derived_ng_keys = set()
    for item in deduped:
        ref = item[1]
        is_grid = item[2]
        sk = item[3]
        if sk is not None:
            derived_seg_keys.add(sk)
            if not is_grid:
                derived_ng_keys.add(sk)
        try:
            eid = ref.ElementId
            if eid is not None:
                val = get_id_val(eid)
                if val > 0:
                    elem_ids.add(val)
        except Exception:
            pass
    final_seg_keys = derived_seg_keys if derived_seg_keys else (set(seg_keys) if seg_keys is not None else set())
    final_ng_keys = derived_ng_keys if derived_seg_keys else (set(non_grid_seg_keys) if non_grid_seg_keys is not None else set())
    return {
        'dim_orient_key': dim_orient_key,
        'u_vec': u_vec,
        'v_vec': v_vec,
        'line_pos': line_pos,
        'refs': deduped,
        't_min': deduped[0][0],
        't_max': deduped[-1][0],
        'is_exterior': is_exterior,
        'outward_sign': outward_sign,
        'seg_keys': final_seg_keys,
        'non_grid_seg_keys': final_ng_keys,
        'track_ids': set(track_ids) if track_ids is not None else set(),
        'elem_ids': elem_ids,
    }


def _hit_metadata(hits):
    """Extract (seg_keys, non_grid_seg_keys, track_ids) from [(t_val, pt, iv_idx), ...]."""
    seg_keys = set()
    non_grid_seg_keys = set()
    track_ids = set()
    for _, pt, iv_idx in hits:
        sk = (pt['id'], iv_idx)
        seg_keys.add(sk)
        track_ids.add(pt['id'])
        if not pt['is_grid']:
            non_grid_seg_keys.add(sk)
    return seg_keys, non_grid_seg_keys, track_ids


def _merge_collinear_chains(chains, align_tol_ft):
    """Merge collinear dimension chains into single continuous dimension chains."""
    if not chains:
        return []

    groups = {}
    for ch in chains:
        key = (ch['dim_orient_key'], ch['is_exterior'])
        groups.setdefault(key, []).append(ch)

    merged_all = []
    touch_tol = mm_to_feet(150.0)

    for key, grp in groups.items():
        grp_sorted = sorted(grp, key=lambda c: c['line_pos'])
        # Cluster by line_pos proximity
        pos_clusters = []
        for ch in grp_sorted:
            placed = False
            for pcl in pos_clusters:
                # For exterior, also match outward_sign if both nonzero
                if ch['is_exterior'] and ch['outward_sign'] != 0 and pcl[0]['outward_sign'] != 0:
                    if ch['outward_sign'] != pcl[0]['outward_sign']:
                        continue
                if abs(ch['line_pos'] - pcl[0]['line_pos']) <= align_tol_ft:
                    pcl.append(ch)
                    placed = True
                    break
            if not placed:
                pos_clusters.append([ch])

        for pcl in pos_clusters:
            # Sort along measurement axis t
            pcl_t = sorted(pcl, key=lambda c: c['t_min'])
            cur = pcl_t[0]
            cur_refs = list(cur['refs'])
            cur_seg_keys = set(cur['seg_keys'])
            cur_ng_keys = set(cur['non_grid_seg_keys'])
            cur_track_ids = set(cur['track_ids'])
            cur_t_min = cur['t_min']
            cur_t_max = cur['t_max']
            best_len = cur['t_max'] - cur['t_min']
            best_line_pos = cur['line_pos']

            for nxt in pcl_t[1:]:
                can_merge = False
                if cur['is_exterior']:
                    can_merge = True
                elif nxt['t_min'] <= cur_t_max + touch_tol:
                    can_merge = True

                if can_merge:
                    cur_refs.extend(nxt['refs'])
                    cur_seg_keys.update(nxt['seg_keys'])
                    cur_ng_keys.update(nxt['non_grid_seg_keys'])
                    cur_track_ids.update(nxt['track_ids'])
                    cur_t_min = min(cur_t_min, nxt['t_min'])
                    cur_t_max = max(cur_t_max, nxt['t_max'])
                    nxt_len = nxt['t_max'] - nxt['t_min']
                    if nxt_len > best_len:
                        best_len = nxt_len
                        best_line_pos = nxt['line_pos']
                else:
                    mc = _make_chain(
                        cur['dim_orient_key'],
                        cur['u_vec'],
                        cur['v_vec'],
                        best_line_pos,
                        cur_refs,
                        cur['is_exterior'],
                        cur['outward_sign'],
                        seg_keys=cur_seg_keys,
                        non_grid_seg_keys=cur_ng_keys,
                        track_ids=cur_track_ids,
                    )
                    if mc is not None:
                        merged_all.append(mc)
                    cur = nxt
                    cur_refs = list(nxt['refs'])
                    cur_seg_keys = set(nxt['seg_keys'])
                    cur_ng_keys = set(nxt['non_grid_seg_keys'])
                    cur_track_ids = set(nxt['track_ids'])
                    cur_t_min = nxt['t_min']
                    cur_t_max = nxt['t_max']
                    best_len = nxt['t_max'] - nxt['t_min']
                    best_line_pos = nxt['line_pos']

            mc = _make_chain(
                cur['dim_orient_key'],
                cur['u_vec'],
                cur['v_vec'],
                best_line_pos,
                cur_refs,
                cur['is_exterior'],
                cur['outward_sign'],
                seg_keys=cur_seg_keys,
                non_grid_seg_keys=cur_ng_keys,
                track_ids=cur_track_ids,
            )
            if mc is not None:
                merged_all.append(mc)

    return merged_all


def _is_chain_covered_by_existing(ch, existing_dims):
    """Check if a TH1 chain is already dimensioned by an existing linear Dimension in active view."""
    if not existing_dims:
        return False
    ch_eids = ch['elem_ids']
    if len(ch_eids) < 2:
        return False

    orient = ch['dim_orient_key']
    span_tol = mm_to_feet(30.0)
    pos_tol = mm_to_feet(450.0)

    for ex in existing_dims:
        if ex['orient_key'] != orient:
            continue
        # Exact or subset match on referenced ElementIds
        if ch_eids.issubset(ex['elem_ids']):
            return True
        # Also catch collinear wall replacements on the same span & nearby line
        if (
            ex['t_min'] is not None
            and ex['t_max'] is not None
            and ex['t_min'] <= ch['t_min'] + span_tol
            and ex['t_max'] >= ch['t_max'] - span_tol
            and abs(ex['line_pos'] - ch['line_pos']) <= pos_tol
            and len(ch_eids.intersection(ex['elem_ids'])) >= 2
        ):
            return True
    return False


def _trim_interior_chain_to_uncovered(ch, cov_seg_keys):
    """Trim an interior chain so it only spans uncovered wall segments + 1 anchor on each side.

    Prevents a long interior chain (like along Grid N) from repeating segments that are already
    dimensioned by an exterior facade chain (like along Grid K) just because one segment at one
    end is uncovered.
    """
    refs = ch['refs']
    if len(refs) < 2:
        return []

    # Group consecutive refs sharing the same seg_key (handles both center mode and 2-face mode)
    groups = []
    for item in refs:
        sk = item[3]
        if groups and sk is not None and groups[-1]['seg_key'] == sk:
            groups[-1]['items'].append(item)
        else:
            groups.append({
                'seg_key': sk,
                'is_grid': item[2],
                'items': [item],
            })

    uncov_g_indices = []
    for gi, g in enumerate(groups):
        if (not g['is_grid']) and (g['seg_key'] is not None) and (g['seg_key'] not in cov_seg_keys):
            uncov_g_indices.append(gi)

    if not uncov_g_indices:
        return []

    # Split into separate sub-chains if two uncovered groups are separated by >= 2 already-covered walls
    runs = []
    cur_run = [uncov_g_indices[0]]
    for gi in uncov_g_indices[1:]:
        if (gi - cur_run[-1]) >= 3:
            runs.append(cur_run)
            cur_run = [gi]
        else:
            cur_run.append(gi)
    runs.append(cur_run)

    sub_chains = []
    n_groups = len(groups)
    for run in runs:
        g_start = max(0, run[0] - 1)
        g_end = min(n_groups - 1, run[-1] + 1)
        sub_refs = []
        for gi in range(g_start, g_end + 1):
            sub_refs.extend(groups[gi]['items'])
        mc = _make_chain(
            ch['dim_orient_key'],
            ch['u_vec'],
            ch['v_vec'],
            ch['line_pos'],
            sub_refs,
            False,
            outward_sign=0,
        )
        if mc is not None and mc['non_grid_seg_keys']:
            sub_chains.append(mc)

    return sub_chains


def _dedup_redundant_chains(chains, existing_dims):
    """Eliminate duplicate, subset, pure-grid, and already-covered chains via prioritized set cover."""
    if not chains:
        return [], {}

    # Priority: exterior chains first, then longest / most-complete interior chains
    ordered = sorted(
        chains,
        key=lambda c: (
            1 if c['is_exterior'] else 0,
            len(c['seg_keys']),
            len(c['non_grid_seg_keys']),
            c['t_max'] - c['t_min'],
        ),
        reverse=True,
    )

    kept = []
    kept_by_orient = {}
    covered_seg_by_orient = {}

    for ch in ordered:
        orient = ch['dim_orient_key']
        seg_keys = ch['seg_keys']
        ng_keys = ch['non_grid_seg_keys']

        # Skip pure grid-to-grid chains (no partition wall localized at all)
        if not ng_keys:
            continue

        # Skip if already dimensioned in the active view
        if _is_chain_covered_by_existing(ch, existing_dims):
            covered_seg_by_orient.setdefault(orient, set()).update(seg_keys)
            continue

        prev_list = kept_by_orient.setdefault(orient, [])
        cov = covered_seg_by_orient.setdefault(orient, set())

        if ch['is_exterior']:
            # Skip if exact subset/duplicate of an already-kept exterior chain
            if any(seg_keys and seg_keys.issubset(k['seg_keys']) for k in prev_list):
                continue
            kept.append(ch)
            prev_list.append(ch)
            cov.update(seg_keys)
            continue

        # For interior chains: trim away leading/trailing already-covered segments so we NEVER
        # repeat spans already dimensioned by exterior chains or longer interior chains!
        trimmed_list = _trim_interior_chain_to_uncovered(ch, cov)
        for tch in trimmed_list:
            t_sk = tch['seg_keys']
            t_ng = tch['non_grid_seg_keys']
            if not t_ng or not (t_ng - cov):
                continue
            if _is_chain_covered_by_existing(tch, existing_dims):
                cov.update(t_sk)
                continue
            if any(t_sk and t_sk.issubset(k['seg_keys']) for k in prev_list):
                continue
            kept.append(tch)
            prev_list.append(tch)
            cov.update(t_sk)

    return kept, covered_seg_by_orient


def _resolve_chain_overlaps(chains, spacing_ft):
    """Separate parallel overlapping dimension chains cleanly by spacing_ft."""
    groups = {}
    for ch in chains:
        key = (ch['dim_orient_key'], ch['is_exterior'])
        groups.setdefault(key, []).append(ch)

    min_sep = spacing_ft * 0.95
    for key, grp in groups.items():
        for _ in range(10):
            changed = False
            grp.sort(key=lambda c: c['line_pos'])
            for i in range(len(grp)):
                ci = grp[i]
                for j in range(i + 1, len(grp)):
                    cj = grp[j]
                    if abs(cj['line_pos'] - ci['line_pos']) >= min_sep:
                        continue
                    ov = min(ci['t_max'], cj['t_max']) - max(ci['t_min'], cj['t_min'])
                    if ov > mm_to_feet(50.0):
                        if cj['is_exterior'] and cj['outward_sign'] < 0:
                            cj['line_pos'] = ci['line_pos'] - spacing_ft
                        else:
                            cj['line_pos'] = ci['line_pos'] + spacing_ft
                        changed = True
            if not changed:
                break


def _extract_hit_refs(hits, host_u_vec, ref_mode):
    """Build (t_val, DB.Reference, is_grid, seg_key) list for hits according to ref_mode ('center' or 'face')."""
    if ref_mode != 'face':
        refs = []
        for t_val, pt, iv_idx in hits:
            iv_refs = pt.get('interval_refs')
            r = iv_refs[iv_idx] if (iv_refs and 0 <= iv_idx < len(iv_refs) and iv_refs[iv_idx] is not None) else pt['ref']
            refs.append((t_val, r, pt['is_grid'], (pt['id'], iv_idx)))
        return refs

    refs = []
    for t_val, pt, iv_idx in hits:
        sk = (pt['id'], iv_idx)
        iv_walls = pt.get('interval_walls')
        if iv_walls and 0 <= iv_idx < len(iv_walls):
            rep_w = iv_walls[iv_idx]
        else:
            rep_w = max(pt['walls'], key=lambda item: item['length'])
        u_mid = 0.5 * (pt['u_min'] + pt['u_max'])
        added = False
        for v_key, ref_key in (('v_ext', 'ext_ref'), ('v_int', 'int_ref')):
            vf = rep_w.get(v_key)
            rf = rep_w.get(ref_key)
            if vf is not None and rf is not None:
                p_face = uv_to_xyz(u_mid, vf, pt['u_vec'], pt['v_vec'], 0.0)
                t_face = proj_u(p_face, host_u_vec)
                refs.append((t_face, rf, pt['is_grid'], sk))
                added = True
        if not added:
            iv_refs = pt.get('interval_refs')
            r = iv_refs[iv_idx] if (iv_refs and 0 <= iv_idx < len(iv_refs) and iv_refs[iv_idx] is not None) else pt['ref']
            refs.append((t_val, r, pt['is_grid'], sk))
    return refs


def run_th1_partition_dims(doc, view, ctx, resolver, offset_ft, spacing_ft, dim_type, z_elev, ref_mode='center'):
    """Execute TH1 dimensioning on active view inside an active Transaction."""
    th1_walls = [
        w for w in ctx['walls']
        if w['role'] in ('EXTERIOR_MAIN', 'PARTITION_MAIN')
    ]
    if not th1_walls:
        return 0, [(0, u"Không tìm thấy tường ngăn phòng hoặc tường bao phù hợp trong View hiện hành.")]

    tracks = build_wall_tracks(th1_walls, resolver)
    if not tracks:
        return 0, [(0, u"Không trích xuất được đường trục/tim tường hợp lệ.")]

    existing_dims = collect_existing_linear_dims(doc, view)
    tol_inter = mm_to_feet(680.0)
    building_bbox = ctx['building_bbox']

    raw_chains = []

    # 1. Exterior facade chains on all faces that have exterior walls
    for tr in tracks:
        if not tr['is_exterior']:
            continue
        ext_walls_in_tr = [w for w in tr['walls'] if w['role'] == 'EXTERIOR_MAIN']
        if not ext_walls_in_tr:
            continue

        # Group exterior walls by outward sign (+1 or -1)
        by_sign = {}
        for w in ext_walls_in_tr:
            sgn = _is_exposed_exterior_segment(w, tracks, building_bbox)
            if sgn != 0:
                by_sign.setdefault(sgn, []).append(w)

        for out_sign, wlist in by_sign.items():
            ivs = _merge_intervals([(w['u_min'], w['u_max']) for w in wlist], mm_to_feet(600.0))
            for iv in ivs:
                hits = _find_intersecting_perp_tracks(tr, iv, tracks, tol_inter)
                if len(hits) < 2:
                    continue
                seg_keys, ng_keys, tids = _hit_metadata(hits)
                refs = _extract_hit_refs(hits, tr['u_vec'], ref_mode)
                line_pos = tr['coord_v'] + out_sign * (tr['max_width'] * 0.5 + offset_ft)
                ch = _make_chain(
                    tr['orient_key'],
                    tr['u_vec'],
                    tr['v_vec'],
                    line_pos,
                    refs,
                    True,
                    outward_sign=out_sign,
                    seg_keys=seg_keys,
                    non_grid_seg_keys=ng_keys,
                    track_ids=tids,
                )
                if ch is not None:
                    raw_chains.append(ch)

    # 2A. Interior candidate chains along all PARTITION_MAIN host tracks
    #     (collect all candidates first; prioritized deduplication keeps the longest complete chains)
    for tr in tracks:
        if not tr['is_partition']:
            continue
        for iv in tr['intervals']:
            hits = _find_intersecting_perp_tracks(tr, iv, tracks, tol_inter)
            if len(hits) < 2:
                continue
            seg_keys, ng_keys, tids = _hit_metadata(hits)
            if not ng_keys:
                continue

            span_pos = _clear_span_on_side(tr, iv, 1.0, tracks)
            span_neg = _clear_span_on_side(tr, iv, -1.0, tracks)
            side = 1.0 if span_pos >= span_neg else -1.0
            chosen_span = max(span_pos, span_neg)
            shift = min(offset_ft, chosen_span * 0.40) if chosen_span > mm_to_feet(300.0) else offset_ft * 0.5
            line_pos = tr['coord_v'] + side * shift

            refs = _extract_hit_refs(hits, tr['u_vec'], ref_mode)
            ch = _make_chain(
                tr['orient_key'],
                tr['u_vec'],
                tr['v_vec'],
                line_pos,
                refs,
                False,
                outward_sign=0,
                seg_keys=seg_keys,
                non_grid_seg_keys=ng_keys,
                track_ids=tids,
            )
            if ch is not None:
                raw_chains.append(ch)

    # 3A. Merge collinear chains & remove duplicates / subsets / already-dimensioned chains
    merged_chains = _merge_collinear_chains(raw_chains, mm_to_feet(300.0))
    kept_chains, covered_seg_by_orient = _dedup_redundant_chains(merged_chains, existing_dims)

    # 2B. Fallback scan ONLY for remaining uncovered non-grid PARTITION_MAIN track intervals
    fallback_chains = []
    for tr in tracks:
        if not tr['is_partition'] or tr['is_grid']:
            continue
        dim_orient = _ortho_key(tr['orient_key'])
        cov_set = covered_seg_by_orient.get(dim_orient, set()) if dim_orient is not None else set()

        for iv_idx, iv in enumerate(tr['intervals']):
            sk = (tr['id'], iv_idx)
            if sk in cov_set:
                continue

            hits = _find_intersecting_perp_tracks(tr, iv, tracks, tol_inter)
            if not hits:
                continue

            best_anchor = None
            best_scan_pos = None
            best_span = -1.0

            for t_val, anchor_pt, a_iv_idx in hits:
                a_iv = anchor_pt['intervals'][a_iv_idx]
                sp_pos = _clear_span_on_side(anchor_pt, a_iv, 1.0, tracks)
                sp_neg = _clear_span_on_side(anchor_pt, a_iv, -1.0, tracks)
                t_anchor_on_tr = _perp_coord_on_host(anchor_pt, tr['u_vec'])
                tr_mid = 0.5 * (iv[0] + iv[1])
                side_dir = 1.0 if tr_mid >= t_anchor_on_tr else -1.0
                dot_s = anchor_pt['v_vec'].DotProduct(tr['u_vec']) * side_dir
                a_side = 1.0 if dot_s >= 0.0 else -1.0
                cand_span = sp_pos if a_side > 0 else sp_neg

                if cand_span > best_span:
                    best_span = cand_span
                    best_anchor = anchor_pt
                    shift = min(offset_ft, cand_span * 0.35) if cand_span > mm_to_feet(300.0) else offset_ft * 0.5
                    best_scan_pos = anchor_pt['coord_v'] + a_side * shift

            if best_anchor is None:
                continue

            scan_hits = _find_intersecting_perp_tracks(
                best_anchor,
                (best_anchor['u_min'], best_anchor['u_max']),
                tracks,
                tol_inter,
            )
            if len(scan_hits) < 2:
                continue

            seg_keys, ng_keys, tids = _hit_metadata(scan_hits)
            refs = _extract_hit_refs(scan_hits, best_anchor['u_vec'], ref_mode)
            ch = _make_chain(
                best_anchor['orient_key'],
                best_anchor['u_vec'],
                best_anchor['v_vec'],
                best_scan_pos,
                refs,
                False,
                outward_sign=0,
                seg_keys=seg_keys,
                non_grid_seg_keys=ng_keys,
                track_ids=tids,
            )
            if ch is not None:
                fallback_chains.append(ch)

    if fallback_chains:
        final_chains, _ = _dedup_redundant_chains(
            kept_chains + _merge_collinear_chains(fallback_chains, mm_to_feet(300.0)),
            existing_dims,
        )
    else:
        final_chains = kept_chains

    # 4. Separate overlapping parallel chains by spacing_ft
    _resolve_chain_overlaps(final_chains, spacing_ft)

    # 5. Create Revit Dimensions
    created_count = 0
    skipped_items = []
    for idx, ch in enumerate(final_chains):
        t_refs = [(item[0], item[1]) for item in ch['refs']]
        p_start = uv_to_xyz(ch['t_min'], ch['line_pos'], ch['u_vec'], ch['v_vec'], z_elev)
        p_end = uv_to_xyz(ch['t_max'], ch['line_pos'], ch['u_vec'], ch['v_vec'], z_elev)
        if p_start.DistanceTo(p_end) < mm_to_feet(20.0):
            continue
        dim_line = DB.Line.CreateBound(p_start, p_end)
        dim, err = create_linear_dimension(doc, view, dim_line, t_refs, dim_type=dim_type)
        if dim is not None:
            created_count += 1
        else:
            skipped_items.append((idx + 1, err))

    return created_count, skipped_items
