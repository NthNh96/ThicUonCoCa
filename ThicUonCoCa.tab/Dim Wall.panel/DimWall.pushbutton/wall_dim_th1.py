# -*- coding: utf-8 -*-
"""TH1 Algorithm: Partition & Exterior Wall-to-Wall / Grid Dimensioning (Revit 2024)."""
from __future__ import division, print_function

from pyrevit import DB

from revit_compat import get_id_val, mm_to_feet
from dim_engine import create_linear_dimension
from wall_analysis import (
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
    """Sort and deduplicate (t, Reference, is_grid) tuples, always preferring is_grid=True."""
    if not refs:
        return []
    sorted_refs = sorted(refs, key=lambda item: item[0])
    cleaned = []
    for t_val, ref, is_grid in sorted_refs:
        if ref is None:
            continue
        if cleaned and abs(t_val - cleaned[-1][0]) <= tol_ft:
            # Prefer Grid reference over Wall reference
            if is_grid and not cleaned[-1][2]:
                cleaned[-1] = (t_val, ref, True)
            continue
        cleaned.append((t_val, ref, bool(is_grid)))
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
                if ref is None:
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

            track_idx += 1
            tracks.append({
                'id': track_idx,
                'orient_key': orient_key,
                'u_vec': u_vec,
                'v_vec': v_vec,
                'coord_v': coord_v,
                'ref': ref,
                'is_grid': is_grid,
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


def _perp_coord_on_host(perp_track, host_u_vec):
    """Return coordinate of perp_track line along host_u_vec."""
    sample_w = perp_track['walls'][0]
    pt = sample_w['p0']
    if perp_track['is_grid']:
        # Use grid curve endpoint for exact grid coordinate
        pt = sample_w['matched_grid']['grid'].Curve.GetEndPoint(0)
    return proj_u(pt, host_u_vec)


def _host_coord_on_perp(host_track, perp_u_vec):
    """Return coordinate of host_track line along perp_u_vec."""
    sample_w = host_track['walls'][0]
    pt = sample_w['p0']
    if host_track['is_grid']:
        pt = sample_w['matched_grid']['grid'].Curve.GetEndPoint(0)
    return proj_u(pt, perp_u_vec)


def _find_intersecting_perp_tracks(host_track, host_iv, all_tracks, tol_ft):
    """Return [(t_along_host, perp_track), ...] for perpendicular tracks touching host_iv."""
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
        touches = False
        for p_iv0, p_iv1 in pt['intervals']:
            if p_iv0 - tol_ft <= h_on_p <= p_iv1 + tol_ft:
                touches = True
                break

        if touches:
            hits.append((t_val, pt))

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


def _make_chain(dim_orient_key, u_vec, v_vec, line_pos, refs, is_exterior, outward_sign=0):
    """Create a normalized dimension chain dictionary."""
    deduped = _dedup_chain_refs(refs, mm_to_feet(10.0))
    if len(deduped) < 2:
        return None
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
    }


def _track_covered_by_chains(track_id, chains):
    """Check if a track_id is already referenced in any generated chain."""
    for ch in chains:
        if track_id in ch.get('track_ids', ()):
            return True
    return False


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
                    )
                    if mc is not None:
                        merged_all.append(mc)
                    cur = nxt
                    cur_refs = list(nxt['refs'])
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
            )
            if mc is not None:
                merged_all.append(mc)

    return merged_all


def _resolve_chain_overlaps(chains, spacing_ft):
    """Separate parallel overlapping dimension chains by spacing_ft."""
    groups = {}
    for ch in chains:
        key = (ch['dim_orient_key'], ch['is_exterior'])
        groups.setdefault(key, []).append(ch)

    min_sep = spacing_ft * 0.85
    for key, grp in groups.items():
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


def run_th1_partition_dims(doc, view, ctx, resolver, offset_ft, spacing_ft, dim_type, z_elev):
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

    tol_inter = mm_to_feet(450.0)
    building_bbox = ctx['building_bbox']

    raw_chains = []
    covered_track_ids = set()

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
                refs = [(t_val, pt['ref'], pt['is_grid']) for t_val, pt in hits]
                line_pos = tr['coord_v'] + out_sign * (tr['max_width'] * 0.5 + offset_ft)
                ch = _make_chain(
                    tr['orient_key'],
                    tr['u_vec'],
                    tr['v_vec'],
                    line_pos,
                    refs,
                    True,
                    outward_sign=out_sign,
                )
                if ch is not None:
                    ch['track_ids'] = set([pt['id'] for _, pt in hits])
                    raw_chains.append(ch)
                    for _, pt in hits:
                        covered_track_ids.add(pt['id'])

    # 2A. Interior chains along PARTITION_MAIN host tracks
    for tr in tracks:
        if not tr['is_partition']:
            continue
        for iv in tr['intervals']:
            hits = _find_intersecting_perp_tracks(tr, iv, tracks, tol_inter)
            if len(hits) < 2:
                continue

            # Skip simple 2-wall span if both perpendicular walls are already covered
            # and neither is an interior-only partition needing localization
            has_uncovered = any(pt['id'] not in covered_track_ids for _, pt in hits)
            if not has_uncovered and len(hits) <= 2:
                continue

            span_pos = _clear_span_on_side(tr, iv, 1.0, tracks)
            span_neg = _clear_span_on_side(tr, iv, -1.0, tracks)
            side = 1.0 if span_pos >= span_neg else -1.0
            chosen_span = max(span_pos, span_neg)
            shift = min(offset_ft, chosen_span * 0.40) if chosen_span > mm_to_feet(300.0) else offset_ft * 0.5
            line_pos = tr['coord_v'] + side * shift

            refs = [(t_val, pt['ref'], pt['is_grid']) for t_val, pt in hits]
            ch = _make_chain(
                tr['orient_key'],
                tr['u_vec'],
                tr['v_vec'],
                line_pos,
                refs,
                False,
                outward_sign=0,
            )
            if ch is not None:
                ch['track_ids'] = set([pt['id'] for _, pt in hits])
                raw_chains.append(ch)
                for _, pt in hits:
                    covered_track_ids.add(pt['id'])

    # 2B. Fallback scan for any remaining uncovered PARTITION_MAIN tracks
    for tr in tracks:
        if not tr['is_partition']:
            continue
        if tr['id'] in covered_track_ids:
            continue

        # Find perpendicular tracks touching this uncovered track to serve as scan anchor
        for iv in tr['intervals']:
            hits = _find_intersecting_perp_tracks(tr, iv, tracks, tol_inter)
            if not hits:
                continue

            # Choose anchor perpendicular track with widest open room side
            best_anchor = None
            best_scan_pos = None
            best_span = -1.0

            for t_val, anchor_pt in hits:
                # Find anchor's interval containing tr
                h_on_a = _host_coord_on_perp(tr, anchor_pt['u_vec'])
                a_iv = anchor_pt['intervals'][0]
                for cand_iv in anchor_pt['intervals']:
                    if cand_iv[0] - tol_inter <= h_on_a <= cand_iv[1] + tol_inter:
                        a_iv = cand_iv
                        break

                sp_pos = _clear_span_on_side(anchor_pt, a_iv, 1.0, tracks)
                sp_neg = _clear_span_on_side(anchor_pt, a_iv, -1.0, tracks)
                # Prefer side overlapping tr's interval [iv[0], iv[1]]
                t_anchor_on_tr = _perp_coord_on_host(anchor_pt, tr['u_vec'])
                tr_mid = 0.5 * (iv[0] + iv[1])
                side_dir = 1.0 if tr_mid >= t_anchor_on_tr else -1.0
                # Note: anchor_pt's v_vec may be +- tr's u_vec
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

            # Collect all tracks parallel to tr along best_anchor's span containing tr
            scan_hits = _find_intersecting_perp_tracks(
                best_anchor,
                (best_anchor['u_min'], best_anchor['u_max']),
                tracks,
                tol_inter,
            )
            if len(scan_hits) < 2:
                continue

            refs = [(t_val, pt['ref'], pt['is_grid']) for t_val, pt in scan_hits]
            ch = _make_chain(
                best_anchor['orient_key'],
                best_anchor['u_vec'],
                best_anchor['v_vec'],
                best_scan_pos,
                refs,
                False,
                outward_sign=0,
            )
            if ch is not None:
                ch['track_ids'] = set([pt['id'] for _, pt in scan_hits])
                raw_chains.append(ch)
                for _, pt in scan_hits:
                    covered_track_ids.add(pt['id'])
            break

    # 3. Merge collinear chains into single continuous dimensions
    merged_chains = _merge_collinear_chains(raw_chains, mm_to_feet(300.0))

    # 4. Separate overlapping parallel chains by spacing_ft
    _resolve_chain_overlaps(merged_chains, spacing_ft)

    # 5. Create Revit Dimensions
    created_count = 0
    skipped_items = []
    for idx, ch in enumerate(merged_chains):
        t_refs = [(t_val, ref) for t_val, ref, _ in ch['refs']]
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
