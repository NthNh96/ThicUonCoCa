# -*- coding: utf-8 -*-
"""Auto Dim Line algorithm: Grid-aware continuous dimensioning with zero duplicate dims (Revit 2024)."""
from __future__ import division, print_function

from pyrevit import DB

from revit_compat import get_id_val, mm_to_feet
from dim_engine import create_linear_dimension
from line_analysis import (
    _merge_intervals,
    collect_existing_linear_dims,
    proj_u,
    uv_to_xyz,
)


def _ortho_key(orient_key):
    """Return perpendicular orientation key for H/V, or None for angled."""
    if orient_key == 'H':
        return 'V'
    if orient_key == 'V':
        return 'H'
    return None


def _are_perpendicular(track_a, track_b):
    """Check if two LineTracks are perpendicular in XY."""
    return abs(track_a['u_vec'].DotProduct(track_b['u_vec'])) < 0.05


def _dedup_chain_refs(refs, tol_ft):
    """Sort and deduplicate (t, Reference, is_grid, seg_key) tuples, always preferring is_grid=True."""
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
            if is_grid and not cleaned[-1][2]:
                cleaned[-1] = (t_val, ref, True, seg_key)
            continue
        cleaned.append((t_val, ref, bool(is_grid), seg_key))
    return cleaned


def _track_anchor_point(track):
    """Return a 2D point lying precisely on the track's Grid or Line."""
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


def _get_track_interval_ref(pt, iv_idx):
    """Return the exact DB.Reference for the Line/Grid segment belonging to interval iv_idx."""
    iv_refs = pt.get('interval_refs')
    if iv_refs and 0 <= iv_idx < len(iv_refs) and iv_refs[iv_idx] is not None:
        return iv_refs[iv_idx]
    return pt['ref']


def build_line_and_grid_tracks(lines, grids, exterior_grid_edges, active_grid_spans, building_bbox):
    """Build tracks from actual Lines (snapping coincident Lines to Grid) + ONLY outer envelope Grid edges.

    Rule:
    - Any Line coinciding with a Grid uses ONLY the Grid reference (never the Line).
    - Outer building envelope Grid edges (e.g. Grid 1, A, K, L, recessed Grid C [15000..19000])
      are always included as boundary tracks even if no Line is drawn on them.
    - Interior Grid segments WITHOUT a Line drawn on them (e.g. Grid C through WC, Grid D on left)
      are NEVER added as tracks, so a Grid passing between two Lines will NOT split their dim.
    """
    collinear_tol = mm_to_feet(15.0)
    gap_tol = mm_to_feet(600.0)

    by_orient = {}
    for ln in lines:
        by_orient.setdefault(ln['orient_key'], []).append(ln)

    tracks = []
    track_idx = 0
    used_grid_ids = set()

    # 1. Build tracks from actual Lines (coincident lines snap to their Grid ref)
    for orient_key, group in by_orient.items():
        group_sorted = sorted(group, key=lambda item: item['coord_v'])
        clusters = []

        for ln in group_sorted:
            placed = False
            l_gid = ln['matched_grid']['id_val'] if ln['matched_grid'] is not None else None
            for cl in clusters:
                rep = cl[0]
                r_gid = rep['matched_grid']['id_val'] if rep['matched_grid'] is not None else None
                if l_gid is not None and r_gid is not None and l_gid == r_gid:
                    cl.append(ln)
                    placed = True
                    break
                if abs(ln['coord_v'] - rep['coord_v']) <= collinear_tol:
                    cl.append(ln)
                    placed = True
                    break
            if not placed:
                clusters.append([ln])

        for cl in clusters:
            grid_obj = None
            for ln in cl:
                if ln['matched_grid'] is not None:
                    grid_obj = ln['matched_grid']
                    break

            raw_ivs = [(ln['u_min'], ln['u_max']) for ln in cl]
            ext_edges = []

            if grid_obj is not None:
                gid = grid_obj['id_val']
                used_grid_ids.add(gid)
                coord_v = grid_obj['coord_v']
                ref = grid_obj['ref']
                is_grid = True
                # Include ONLY exterior envelope edges (NOT empty interior spans!)
                ext_edges = list(exterior_grid_edges.get(gid, []))
                for eu0, eu1, _ in ext_edges:
                    raw_ivs.append((eu0, eu1))
            else:
                longest_ln = max(cl, key=lambda item: item['length'])
                coord_v = longest_ln['coord_v']
                ref = longest_ln['ref']
                is_grid = False
                if ref is None:
                    continue

            merged_ivs = _merge_intervals(raw_ivs, gap_tol)
            if not merged_ivs:
                continue

            # Resolve exact per-interval Reference so collinear lines in separate rooms
            # always dimension their own Line element instead of a distant collinear Line!
            interval_refs = []
            if is_grid:
                interval_refs = [ref for _ in merged_ivs]
            else:
                iv_tol = mm_to_feet(5.0)
                for iv0, iv1 in merged_ivs:
                    in_iv = [
                        ln for ln in cl
                        if ln['ref'] is not None
                        and ln['u_max'] >= iv0 - iv_tol
                        and ln['u_min'] <= iv1 + iv_tol
                    ]
                    if in_iv:
                        rep_ln = max(in_iv, key=lambda item: item['length'])
                        interval_refs.append(rep_ln['ref'])
                    else:
                        interval_refs.append(ref)

            track_idx += 1
            tracks.append({
                'id': track_idx,
                'orient_key': orient_key,
                'u_vec': cl[0]['u_vec'],
                'v_vec': cl[0]['v_vec'],
                'coord_v': coord_v,
                'ref': ref,
                'interval_refs': interval_refs,
                'is_grid': is_grid,
                'grid': grid_obj,
                'lines': cl,
                'intervals': merged_ivs,
                'u_min': min(iv[0] for iv in merged_ivs),
                'u_max': max(iv[1] for iv in merged_ivs),
                'exterior_edges': ext_edges,
                'is_exterior': len(ext_edges) > 0,
            })

    # 2. Add outer envelope Grid edges that had NO Line drawn directly on them
    #    (never add purely interior Grids that have no Line drawn on them!)
    for g in grids:
        gid = g['id_val']
        if gid in used_grid_ids:
            continue
        ext_edges = list(exterior_grid_edges.get(gid, []))
        if not ext_edges:
            continue
        merged_ivs = _merge_intervals([(eu0, eu1) for eu0, eu1, _ in ext_edges], gap_tol)
        if not merged_ivs:
            continue
        track_idx += 1
        tracks.append({
            'id': track_idx,
            'orient_key': g['orient_key'],
            'u_vec': g['u_vec'],
            'v_vec': g['v_vec'],
            'coord_v': g['coord_v'],
            'ref': g['ref'],
            'interval_refs': [g['ref'] for _ in merged_ivs],
            'is_grid': True,
            'grid': g,
            'lines': [],
            'intervals': merged_ivs,
            'u_min': min(iv[0] for iv in merged_ivs),
            'u_max': max(iv[1] for iv in merged_ivs),
            'exterior_edges': ext_edges,
            'is_exterior': True,
        })

    # 3. Fallback when no Grid exterior edges exist (e.g. view with Lines only, no Grids)
    if not any(tr['is_exterior'] for tr in tracks) and tracks:
        by_or = {}
        for tr in tracks:
            by_or.setdefault(tr['orient_key'], []).append(tr)
        for okey, grp in by_or.items():
            if len(grp) < 2:
                continue
            grp_sorted = sorted(grp, key=lambda t: t['coord_v'])
            lo_tr = grp_sorted[0]
            hi_tr = grp_sorted[-1]
            lo_tr['exterior_edges'] = [(iv[0], iv[1], -1) for iv in lo_tr['intervals']]
            lo_tr['is_exterior'] = True
            hi_tr['exterior_edges'] = [(iv[0], iv[1], 1) for iv in hi_tr['intervals']]
            hi_tr['is_exterior'] = True

    return tracks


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

        t_val = _perp_coord_on_host(pt, host_u_vec)
        if t_val < u0 - tol_ft or t_val > u1 + tol_ft:
            continue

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
        ov = 0.0
        for a, b in tr['intervals']:
            ov = max(ov, min(u1, b) - max(u0, a))
        if ov >= mm_to_feet(100.0):
            if dv < best_dist:
                best_dist = dv
    return best_dist


def _exterior_out_sign_on_interval(tr, iv):
    """Return outward sign (+1 or -1) if iv overlaps an exterior edge of tr, else 0."""
    u0, u1 = iv
    for eu0, eu1, out_sgn in tr.get('exterior_edges', ()):
        if min(u1, eu1) - max(u0, eu0) > mm_to_feet(100.0):
            return out_sgn
    return 0


def _make_chain(dim_orient_key, u_vec, v_vec, line_pos, refs, is_exterior, outward_sign=0):
    """Create a normalized dimension chain dictionary."""
    deduped = _dedup_chain_refs(refs, mm_to_feet(10.0))
    if len(deduped) < 2:
        return None

    elem_ids = set()
    seg_keys = set()
    ng_keys = set()
    for item in deduped:
        ref = item[1]
        is_grid = item[2]
        sk = item[3]
        if sk is not None:
            seg_keys.add(sk)
            if not is_grid:
                ng_keys.add(sk)
        try:
            eid = ref.ElementId
            if eid is not None:
                val = get_id_val(eid)
                if val > 0:
                    elem_ids.add(val)
        except Exception:
            pass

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
        'seg_keys': seg_keys,
        'non_grid_seg_keys': ng_keys,
        'elem_ids': elem_ids,
    }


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
        pos_clusters = []
        for ch in grp_sorted:
            placed = False
            for pcl in pos_clusters:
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
            pcl_t = sorted(pcl, key=lambda c: c['t_min'])
            cur = pcl_t[0]
            cur_refs = list(cur['refs'])
            cur_t_max = cur['t_max']
            best_len = cur['t_max'] - cur['t_min']
            best_line_pos = cur['line_pos']

            for nxt in pcl_t[1:]:
                can_merge = cur['is_exterior'] or (nxt['t_min'] <= cur_t_max + touch_tol)
                if can_merge:
                    cur_refs.extend(nxt['refs'])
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
                    )
                    if mc is not None:
                        merged_all.append(mc)
                    cur = nxt
                    cur_refs = list(nxt['refs'])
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
            )
            if mc is not None:
                merged_all.append(mc)

    return merged_all


def _is_chain_covered_by_existing(ch, existing_dims):
    """Check if a chain is already dimensioned by an existing linear Dimension in active view."""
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
        if ch_eids.issubset(ex['elem_ids']):
            return True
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
    """Trim an interior chain so it only spans uncovered line segments + 1 anchor on each side."""
    refs = ch['refs']
    if len(refs) < 2:
        return []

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

    # Split if two uncovered lines are separated by >= 2 already-covered lines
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

        # Skip pure grid-to-grid chains (no non-grid Line localized)
        if not ng_keys:
            continue

        if _is_chain_covered_by_existing(ch, existing_dims):
            covered_seg_by_orient.setdefault(orient, set()).update(seg_keys)
            continue

        prev_list = kept_by_orient.setdefault(orient, [])
        cov = covered_seg_by_orient.setdefault(orient, set())

        if ch['is_exterior']:
            if any(seg_keys and seg_keys.issubset(k['seg_keys']) for k in prev_list):
                continue
            kept.append(ch)
            prev_list.append(ch)
            cov.update(seg_keys)
            continue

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


def run_auto_dim_lines(doc, view, ctx, offset_ft, spacing_ft, dim_type, z_elev):
    """Execute Auto Dim Line on active view inside an active Transaction."""
    lines = ctx['lines']
    grids = ctx['grids']
    if not lines:
        return 0, [(0, u"Không tìm thấy đường Line thẳng hợp lệ nào trong View hiện hành.")]

    tracks = build_line_and_grid_tracks(
        lines,
        grids,
        ctx['exterior_grid_edges'],
        ctx['active_grid_spans'],
        ctx['building_bbox'],
    )
    if not tracks:
        return 0, [(0, u"Không trích xuất được đường trục/Line hợp lệ để tạo Dimension.")]

    existing_dims = collect_existing_linear_dims(doc, view)
    tol_inter = mm_to_feet(650.0)
    raw_chains = []

    # 1. Exterior boundary chains along exposed outer Grid / Line edges
    for tr in tracks:
        if not tr['is_exterior']:
            continue
        for u0, u1, out_sign in tr['exterior_edges']:
            hits = _find_intersecting_perp_tracks(tr, (u0, u1), tracks, tol_inter)
            if len(hits) < 2:
                continue
            refs = [
                (t_val, _get_track_interval_ref(pt, iv_idx), pt['is_grid'], (pt['id'], iv_idx))
                for t_val, pt, iv_idx in hits
            ]
            line_pos = tr['coord_v'] + out_sign * offset_ft
            ch = _make_chain(
                tr['orient_key'],
                tr['u_vec'],
                tr['v_vec'],
                line_pos,
                refs,
                True,
                outward_sign=out_sign,
            )
            if ch is not None and ch['non_grid_seg_keys']:
                raw_chains.append(ch)

    # 2A. Interior candidate chains along all tracks (Lines & interior Grids)
    for tr in tracks:
        for iv in tr['intervals']:
            hits = _find_intersecting_perp_tracks(tr, iv, tracks, tol_inter)
            if len(hits) < 2:
                continue
            refs = [
                (t_val, _get_track_interval_ref(pt, iv_idx), pt['is_grid'], (pt['id'], iv_idx))
                for t_val, pt, iv_idx in hits
            ]

            span_pos = _clear_span_on_side(tr, iv, 1.0, tracks)
            span_neg = _clear_span_on_side(tr, iv, -1.0, tracks)

            # Avoid placing an interior chain outside an exterior boundary edge
            ext_out = _exterior_out_sign_on_interval(tr, iv)
            if ext_out == 1:
                side = -1.0
                chosen_span = span_neg
            elif ext_out == -1:
                side = 1.0
                chosen_span = span_pos
            else:
                side = 1.0 if span_pos >= span_neg else -1.0
                chosen_span = max(span_pos, span_neg)

            shift = min(offset_ft, chosen_span * 0.40) if chosen_span > mm_to_feet(300.0) else offset_ft * 0.5
            line_pos = tr['coord_v'] + side * shift

            ch = _make_chain(
                tr['orient_key'],
                tr['u_vec'],
                tr['v_vec'],
                line_pos,
                refs,
                False,
                outward_sign=0,
            )
            if ch is not None and ch['non_grid_seg_keys']:
                raw_chains.append(ch)

    # 3A. Merge collinear chains & remove duplicates / subsets / already-dimensioned spans
    merged_chains = _merge_collinear_chains(raw_chains, mm_to_feet(300.0))
    kept_chains, covered_seg_by_orient = _dedup_redundant_chains(merged_chains, existing_dims)

    # 2B. Fallback scan for any remaining uncovered non-grid Line intervals
    fallback_chains = []
    for tr in tracks:
        if tr['is_grid']:
            continue
        dim_orient = _ortho_key(tr['orient_key'])
        cov_set = covered_seg_by_orient.get(dim_orient, set()) if dim_orient is not None else set()

        for iv_idx, iv in enumerate(tr['intervals']):
            if (tr['id'], iv_idx) in cov_set:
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

            refs = [
                (t_val, _get_track_interval_ref(pt, i_idx), pt['is_grid'], (pt['id'], i_idx))
                for t_val, pt, i_idx in scan_hits
            ]
            ch = _make_chain(
                best_anchor['orient_key'],
                best_anchor['u_vec'],
                best_anchor['v_vec'],
                best_scan_pos,
                refs,
                False,
                outward_sign=0,
            )
            if ch is not None and ch['non_grid_seg_keys']:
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
