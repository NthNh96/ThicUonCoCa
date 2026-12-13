# -*- coding: utf-8 -*-
"""Geometry & Revit creation engine for Auto Railing by Room (Revit 2024 / pyRevit 7.0).

Reuses the proven visible-wall finish boundary engine from Ceiling & Floor so
railing sketch paths lie strictly on the interior finish faces of walls enclosing
each Room, while skipping Room Separation Lines and trimming around Doors with a
configurable clearance (default 120 mm from door frame).
"""
from __future__ import division, print_function

import math
import os
import sys

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_MODEL_PANEL_DIR = os.path.dirname(_THIS_DIR)
_CEIL_DIR = os.path.join(
    _MODEL_PANEL_DIR,
    "col1.stack",
    "Ceiling & Floor.pulldown",
    "Creat Ceiling & Floor.pushbutton",
)
if os.path.isdir(_CEIL_DIR) and _CEIL_DIR not in sys.path:
    sys.path.insert(0, _CEIL_DIR)

try:
    from Autodesk.Revit.DB import (
        BuiltInCategory,
        BuiltInParameter,
        CurveLoop,
        ElementId,
        FailureProcessingResult,
        FailureSeverity,
        FamilyInstance,
        FilteredElementCollector,
        GeometryInstance,
        IFailuresPreprocessor,
        Line,
        LocationCurve,
        LocationPoint,
        Options,
        Solid,
        SolidCurveIntersectionMode,
        SolidCurveIntersectionOptions,
        SpatialElementBoundaryLocation,
        SpatialElementBoundaryOptions,
        StorageType,
        SubTransaction,
        Transaction,
        ViewDetailLevel,
        Wall,
        WallKind,
        XYZ,
    )
    from Autodesk.Revit.DB.Architecture import Railing, RailingType
    _HAS_REVIT = True
except Exception:
    _HAS_REVIT = False

if _HAS_REVIT:
    from boundary_engine import (
        DEFAULT_EXCLUDED_KEYWORDS,
        MODE_ROOM_FINISH,
        MODE_VISIBLE_WALLS,
        RoomRegion,
        ViewBoundaryContext,
        collect_rooms_for_view,
        drop_collinear,
        feet_to_mm,
        get_active_level_id,
        get_id_val,
        get_room_center_xy,
        get_room_label,
        get_room_native_loops,
        get_type_name,
        loops_almost_equal,
        mm_to_feet,
        normalize_room_text,
        parse_excluded_keywords,
        point_in_poly,
        point_in_region,
        xy_loops_to_revit_curveloops,
    )
else:
    DEFAULT_EXCLUDED_KEYWORDS = [u"EV", u"EPS", u"PS", u"AL", u"階段室"]
    MODE_VISIBLE_WALLS = u"visible_walls"
    MODE_ROOM_FINISH = u"room_finish"

    def mm_to_feet(mm_val):
        return float(mm_val) / 304.8

    def feet_to_mm(ft_val):
        return float(ft_val) * 304.8

    def point_in_poly(pt, poly):
        x, y = pt
        inside = False
        n = len(poly)
        if n < 3:
            return False
        j = n - 1
        for i in range(n):
            xi, yi = poly[i]
            xj, yj = poly[j]
            if (yi > y) != (yj > y):
                xc = (xj - xi) * (y - yi) / (yj - yi) + xi
                if x < xc:
                    inside = not inside
            j = i
        return inside

    def point_in_region(pt, outer, holes):
        if not point_in_poly(pt, outer):
            return False
        for h in holes:
            if point_in_poly(pt, h):
                return False
        return True


DEFAULT_DOOR_CLEARANCE_MM = 150.0
DEFAULT_MIN_CHAIN_MM = 50.0
DEFAULT_WINDOW_SILL_MAX_MM = 150.0

_DOOR_WIDTH_BIPS = (
    "DOOR_WIDTH",
    "FAMILY_ROUGH_WIDTH_PARAM",
    "FAMILY_WIDTH_PARAM",
    "WINDOW_WIDTH",
)

_DOOR_WIDTH_PARAM_NAMES = (
    u"枠外幅",
    u"開口幅",
    u"建具幅",
    u"有効開口幅",
    u"W寸法",
    u"幅",
    u"Rough Width",
    u"Width",
    u"W",
)

_SILL_BIPS = (
    "INSTANCE_SILL_HEIGHT_PARAM",
    "INSTANCE_ELEVATION_PARAM",
)


# ---------------------------------------------------------------------------
# Pure 2D Interval & Polygon-Segment Clipping Helpers (Testable without Revit)
# ---------------------------------------------------------------------------

def merge_intervals(intervals, tol=1e-6):
    """Merge overlapping or nearly touching 1D intervals [(a, b), ...]."""
    valid = []
    for a, b in intervals:
        if b > a + 1e-9:
            valid.append((float(a), float(b)))
    if not valid:
        return []
    valid.sort(key=lambda iv: (iv[0], iv[1]))
    merged = [valid[0]]
    for a, b in valid[1:]:
        if a <= merged[-1][1] + tol:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def subtract_intervals_from_list(base_intervals, cuts, min_piece=1e-4):
    """Subtract merged cut intervals from a list of base intervals."""
    base = merge_intervals(base_intervals)
    if not base:
        return []
    merged_cuts = merge_intervals(cuts)
    if not merged_cuts:
        return [(a, b) for a, b in base if (b - a) >= min_piece]

    result = []
    for ba, bb in base:
        cur = ba
        for ca, cb in merged_cuts:
            if cb <= cur:
                continue
            if ca >= bb:
                break
            if ca > cur:
                if (ca - cur) >= min_piece:
                    result.append((cur, ca))
            if cb > cur:
                cur = cb
            if cur >= bb:
                break
        if bb > cur and (bb - cur) >= min_piece:
            result.append((cur, bb))
    return result


def clip_segment_inside_polygon(a, b, poly):
    """Return list of parameter intervals (t0, t1) in [0, 1] where segment a->b
    lies inside (or along the boundary of) 2D polygon `poly`.
    """
    n = len(poly)
    if n < 3:
        return []
    ax, ay = a
    dx = b[0] - ax
    dy = b[1] - ay
    L = (dx * dx + dy * dy) ** 0.5
    if L <= 1e-9:
        return []

    ts = [0.0, 1.0]
    for i in range(n):
        cx, cy = poly[i]
        ex = poly[(i + 1) % n][0] - cx
        ey = poly[(i + 1) % n][1] - cy
        den = dx * ey - dy * ex
        wx = cx - ax
        wy = cy - ay
        if abs(den) > 1e-12:
            t = (wx * ey - wy * ex) / den
            u = (wx * dy - wy * dx) / den
            if -1e-7 <= t <= 1.0 + 1e-7 and -1e-7 <= u <= 1.0 + 1e-7:
                ts.append(min(1.0, max(0.0, t)))
        else:
            # Collinear edge endpoints
            if abs(wx * dy - wy * dx) <= 1e-7 * L:
                l2 = dx * dx + dy * dy
                for vx, vy in ((cx, cy), (cx + ex, cy + ey)):
                    tv = ((vx - ax) * dx + (vy - ay) * dy) / l2
                    if 0.0 <= tv <= 1.0:
                        ts.append(tv)

    ts = sorted(set(round(t, 9) for t in ts))
    inside_ivs = []
    for k in range(len(ts) - 1):
        t0 = ts[k]
        t1 = ts[k + 1]
        if t1 - t0 <= 1e-8:
            continue
        tm = 0.5 * (t0 + t1)
        mx = ax + tm * dx
        my = ay + tm * dy
        if point_in_poly((mx, my), poly):
            inside_ivs.append((t0 * L, t1 * L))
    return merge_intervals(inside_ivs, tol=1e-5)


def compute_wall_backed_intervals(a, b, n_in, solid_polys, solid_bboxes, probe_mms=(5.0, 15.0)):
    """Return intervals along edge a->b (in feet, [0, L]) backed by at least one solid
    wall/column polygon. Probes at both 5 mm and 15 mm outward to reliably match thin
    lining walls (e.g. 9.5-12 mm boards) as well as standard walls, while excluding
    Room Separation Lines even when collinear with real walls.
    """
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    L = (dx * dx + dy * dy) ** 0.5
    if L <= 1e-7 or not solid_polys:
        return []

    pad = mm_to_feet(25.0)
    hits = []
    for probe_mm in probe_mms:
        probe = mm_to_feet(probe_mm)
        pa = (a[0] - n_in[0] * probe, a[1] - n_in[1] * probe)
        pb = (b[0] - n_in[0] * probe, b[1] - n_in[1] * probe)

        min_x = min(pa[0], pb[0]) - pad
        max_x = max(pa[0], pb[0]) + pad
        min_y = min(pa[1], pb[1]) - pad
        max_y = max(pa[1], pb[1]) + pad

        for idx, bb in enumerate(solid_bboxes):
            if max_x < bb[0] or min_x > bb[2] or max_y < bb[1] or min_y > bb[3]:
                continue
            ivs = clip_segment_inside_polygon(pa, pb, solid_polys[idx])
            if ivs:
                hits.extend(ivs)

    if not hits:
        return []

    # Bridge tiny butt-join tolerances between adjacent wall footprints (up to 4mm)
    merged = merge_intervals(hits, tol=mm_to_feet(4.0))
    # Snap ends within 5mm of 0 or L so clean wall corners stay connected
    snap_end = mm_to_feet(5.0)
    snapped = []
    for s0, s1 in merged:
        if s0 <= snap_end:
            s0 = 0.0
        if s1 >= L - snap_end:
            s1 = L
        if s1 > s0 + 1e-5:
            snapped.append((s0, s1))
    return merge_intervals(snapped, tol=mm_to_feet(4.0))


def _inward_normal_for_edge(a, b, outer_pts, holes):
    """Return (e_dir, n_in, L) for edge a->b where n_in points INTO the room."""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    L = (dx * dx + dy * dy) ** 0.5
    if L <= 1e-7:
        return None, None, 0.0
    e_dir = (dx / L, dy / L)
    n_left = (-dy / L, dx / L)
    n_right = (dy / L, -dx / L)
    mid = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))

    for eps_mm in (15.0, 50.0, 120.0):
        eps = mm_to_feet(eps_mm)
        p_l = (mid[0] + n_left[0] * eps, mid[1] + n_left[1] * eps)
        p_r = (mid[0] + n_right[0] * eps, mid[1] + n_right[1] * eps)
        in_l = point_in_region(p_l, outer_pts, holes)
        in_r = point_in_region(p_r, outer_pts, holes)
        if in_l and not in_r:
            return e_dir, n_left, L
        if in_r and not in_l:
            return e_dir, n_right, L

    return e_dir, n_left, L


def _dist2d(p, q):
    return ((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2) ** 0.5


def _simplify_chain_points(pts, is_closed, min_seg_ft, col_tol=1e-5):
    """Remove duplicate consecutive vertices and redundant collinear vertices."""
    if len(pts) < 2:
        return []

    # 1. Drop tiny consecutive duplicates (preserve exact start & end for open chains)
    dedup = [pts[0]]
    for p in pts[1:]:
        if _dist2d(dedup[-1], p) >= min_seg_ft:
            dedup.append(p)
    if not is_closed:
        if len(dedup) >= 2 and _dist2d(dedup[-1], pts[-1]) > 1e-7:
            dedup[-1] = pts[-1]
        elif len(dedup) == 1 and _dist2d(pts[0], pts[-1]) >= min_seg_ft:
            dedup.append(pts[-1])
    else:
        if len(dedup) > 1 and _dist2d(dedup[0], dedup[-1]) < min_seg_ft:
            dedup.pop()

    if is_closed and len(dedup) < 3:
        return []
    if not is_closed and len(dedup) < 2:
        return []

    # 2. Drop redundant collinear interior points
    changed = True
    while changed:
        changed = False
        n = len(dedup)
        if (is_closed and n < 3) or (not is_closed and n < 3):
            break
        out = []
        for i in range(n):
            if not is_closed and (i == 0 or i == n - 1):
                out.append(dedup[i])
                continue
            p0 = dedup[(i - 1) % n]
            p1 = dedup[i]
            p2 = dedup[(i + 1) % n]
            ux, uy = p1[0] - p0[0], p1[1] - p0[1]
            vx, vy = p2[0] - p1[0], p2[1] - p1[1]
            lu = (ux * ux + uy * uy) ** 0.5
            lv = (vx * vx + vy * vy) ** 0.5
            if lu <= 1e-7 or lv <= 1e-7:
                changed = True
                continue
            sin_ang = abs(ux * vy - uy * vx) / (lu * lv)
            dot = (ux * vx + uy * vy) / (lu * lv)
            if sin_ang <= col_tol and dot > 0.0:
                changed = True
                continue
            out.append(p1)
        dedup = out

    return dedup


def chain_total_length(pts, is_closed):
    if len(pts) < 2:
        return 0.0
    total = 0.0
    n = len(pts)
    for i in range(n - 1):
        total += _dist2d(pts[i], pts[i + 1])
    if is_closed and n >= 3:
        total += _dist2d(pts[-1], pts[0])
    return total


def stitch_segments_into_chains(segments, join_tol_ft=None, min_seg_ft=None, min_chain_len_ft=None):
    """Connect ordered perimeter segments [(a, b), ...] into contiguous open or closed
    polylines, including wrap-around from the last segment back to the first.

    Returns list of dicts: {'points': [(x, y), ...], 'is_closed': bool, 'length_ft': float}.
    """
    if join_tol_ft is None:
        join_tol_ft = mm_to_feet(3.0)
    if min_seg_ft is None:
        min_seg_ft = mm_to_feet(3.0)
    if min_chain_len_ft is None:
        min_chain_len_ft = mm_to_feet(DEFAULT_MIN_CHAIN_MM)

    if not segments:
        return []

    raw_chains = []
    for a, b in segments:
        if _dist2d(a, b) < min_seg_ft:
            continue
        if raw_chains and _dist2d(raw_chains[-1][-1], a) <= join_tol_ft:
            raw_chains[-1].append(b)
        else:
            raw_chains.append([a, b])

    if not raw_chains:
        return []

    # Wrap-around merge: last chain end connects to first chain start
    if len(raw_chains) >= 2 and _dist2d(raw_chains[-1][-1], raw_chains[0][0]) <= join_tol_ft:
        merged = raw_chains[-1][:-1] + raw_chains[0]
        raw_chains[0] = merged
        raw_chains.pop()

    results = []
    for ch in raw_chains:
        is_closed = False
        if len(ch) >= 4 and _dist2d(ch[0], ch[-1]) <= join_tol_ft:
            is_closed = True
            ch = ch[:-1]
        pts = _simplify_chain_points(ch, is_closed, min_seg_ft=min_seg_ft)
        if not pts:
            continue
        length_ft = chain_total_length(pts, is_closed)
        if length_ft < min_chain_len_ft:
            continue
        results.append({
            "points": pts,
            "is_closed": is_closed,
            "length_ft": length_ft,
        })
    return results


def _point_to_closed_poly_dist(pt, poly):
    px, py = pt
    best = 1e18
    n = len(poly)
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        dx = bx - ax
        dy = by - ay
        l2 = dx * dx + dy * dy
        if l2 <= 1e-18:
            d = ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
        else:
            t = ((px - ax) * dx + (py - ay) * dy) / l2
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            d = ((px - (ax + t * dx)) ** 2 + (py - (ay + t * dy)) ** 2) ** 0.5
        if d < best:
            best = d
    return best


def cut_polygon_with_openings(poly, outer_pts, holes, opening_spans,
                              clearance_ft, solid_polys=None, solid_bboxes=None,
                              min_chain_len_ft=None, edge_allowed_flags=None):
    """Cut a single closed room boundary polygon (outer or hole) by:
      1. Keeping only wall/column-backed portions (skipping Room Separation Lines).
      2. Removing Door opening spans expanded by +/- clearance_ft (default 120 mm).
      3. Stitching remaining segments into contiguous Railing chains.

    Returns (chains_list, avoided_opening_id_set).
    """
    n = len(poly)
    if n < 3:
        return [], set()

    min_piece_ft = mm_to_feet(3.0)
    kept_segments = []
    avoided_ids = set()

    for i in range(n):
        if edge_allowed_flags is not None and not edge_allowed_flags[i]:
            continue
        a = poly[i]
        b = poly[(i + 1) % n]
        e_dir, n_in, L = _inward_normal_for_edge(a, b, outer_pts, holes)
        if e_dir is None or L < min_piece_ft:
            continue

        if solid_polys is not None and solid_bboxes is not None:
            wall_ivs = compute_wall_backed_intervals(a, b, n_in, solid_polys, solid_bboxes)
            if not wall_ivs:
                continue
        else:
            wall_ivs = [(0.0, L)]

        # Collect opening exclusion intervals along edge a -> b
        cut_ivs = []
        edge_nx = -e_dir[1]
        edge_ny = e_dir[0]

        for op in opening_spans:
            par_dot = abs(e_dir[0] * op["u_dir"][0] + e_dir[1] * op["u_dir"][1])
            if par_dot < 0.90:
                continue

            omx = 0.5 * (op["p0"][0] + op["p1"][0])
            omy = 0.5 * (op["p0"][1] + op["p1"][1])
            perp_dist = abs((omx - a[0]) * edge_nx + (omy - a[1]) * edge_ny)
            max_perp = max(op["wall_half_w"] + mm_to_feet(120.0), mm_to_feet(250.0))
            if perp_dist > max_perp:
                continue

            t0 = (op["p0"][0] - a[0]) * e_dir[0] + (op["p0"][1] - a[1]) * e_dir[1]
            t1 = (op["p1"][0] - a[0]) * e_dir[0] + (op["p1"][1] - a[1]) * e_dir[1]
            raw_lo = min(t0, t1)
            raw_hi = max(t0, t1)

            # Opening frame itself must actually belong to this room's boundary:
            # - For Doors/Windows: frame overlaps this edge by > 10 mm
            # - For Curtain Walls: overlaps this edge OR abuts its end (stepped wall-to-CW
            #   transition) while the CW itself borders this room polygon.
            overlap = min(L, raw_hi) - max(0.0, raw_lo)
            if op.get("is_curtain_wall"):
                abuts_end = (raw_lo <= L + mm_to_feet(35.0) and raw_hi >= -mm_to_feet(35.0))
                if overlap <= mm_to_feet(10.0) and not abuts_end:
                    continue
                if overlap <= mm_to_feet(10.0):
                    # Verify this Curtain Wall actually borders THIS room polygon
                    if _point_to_closed_poly_dist((omx, omy), poly) > max_perp:
                        continue
            else:
                if overlap <= mm_to_feet(10.0):
                    continue

            exp_lo = raw_lo - clearance_ft
            exp_hi = raw_hi + clearance_ft
            if exp_hi <= 1e-6 or exp_lo >= L - 1e-6:
                continue
            cut_ivs.append((max(0.0, exp_lo), min(L, exp_hi)))
            avoided_ids.add(op["id_val"])

        # Also drop tiny perpendicular reveal/step edges right on a Curtain Wall jamb
        if not cut_ivs and L <= mm_to_feet(300.0):
            edge_mid = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))
            for op in opening_spans:
                if not op.get("is_curtain_wall"):
                    continue
                ou = op["u_dir"]
                onx, ony = -ou[1], ou[0]
                op_len = op["width_ft"]
                t_m = (edge_mid[0] - op["p0"][0]) * ou[0] + (edge_mid[1] - op["p0"][1]) * ou[1]
                n_m = abs((edge_mid[0] - op["p0"][0]) * onx + (edge_mid[1] - op["p0"][1]) * ony)
                max_perp_cw = max(op["wall_half_w"] + mm_to_feet(120.0), mm_to_feet(250.0))
                if -clearance_ft <= t_m <= op_len + clearance_ft and n_m <= max_perp_cw:
                    # Check both endpoints stay within the CW clearance zone
                    t_a = (a[0] - op["p0"][0]) * ou[0] + (a[1] - op["p0"][1]) * ou[1]
                    t_b = (b[0] - op["p0"][0]) * ou[0] + (b[1] - op["p0"][1]) * ou[1]
                    if (-clearance_ft - mm_to_feet(10.0) <= min(t_a, t_b) and
                            max(t_a, t_b) <= op_len + clearance_ft + mm_to_feet(10.0)):
                        omx = 0.5 * (op["p0"][0] + op["p1"][0])
                        omy = 0.5 * (op["p0"][1] + op["p1"][1])
                        if _point_to_closed_poly_dist((omx, omy), poly) <= max_perp_cw:
                            cut_ivs.append((0.0, L))
                            avoided_ids.add(op["id_val"])
                            break

        remain = subtract_intervals_from_list(wall_ivs, cut_ivs, min_piece=min_piece_ft)
        for s0, s1 in remain:
            qa = (a[0] + e_dir[0] * s0, a[1] + e_dir[1] * s0)
            qb = (a[0] + e_dir[0] * s1, a[1] + e_dir[1] * s1)
            kept_segments.append((qa, qb))

    chains = stitch_segments_into_chains(
        kept_segments,
        join_tol_ft=mm_to_feet(3.0),
        min_seg_ft=mm_to_feet(3.0),
        min_chain_len_ft=min_chain_len_ft,
    )
    return chains, avoided_ids


# ---------------------------------------------------------------------------
# Revit Door / Opening Frame Extractor (Accurate for Swing & Sliding Doors)
# ---------------------------------------------------------------------------

def _extract_solids_from_geom(geom_elem):
    solids = []
    if geom_elem is None:
        return solids
    for g in geom_elem:
        if isinstance(g, Solid):
            if g.Volume > 1e-9:
                solids.append(g)
        elif isinstance(g, GeometryInstance):
            try:
                ig = g.GetInstanceGeometry()
                if ig is not None:
                    solids.extend(_extract_solids_from_geom(ig))
            except Exception:
                pass
    return solids


def _intersect_solids_with_line(solids, p0, u_dir, length, offset_vec, z_val):
    """Return sorted intervals [(t0, t1), ...] along p0 + t*u_dir inside any solid."""
    if not solids or length <= 1e-6:
        return []
    sp = XYZ(p0.X + offset_vec.X, p0.Y + offset_vec.Y, z_val)
    ep = XYZ(sp.X + u_dir.X * length, sp.Y + u_dir.Y * length, z_val)
    try:
        line = Line.CreateBound(sp, ep)
    except Exception:
        return []

    sci_opt = SolidCurveIntersectionOptions()
    sci_opt.ResultType = SolidCurveIntersectionMode.CurveSegmentsInside

    hits = []
    for s in solids:
        try:
            res = s.IntersectWithCurve(line, sci_opt)
            if res is None or res.SegmentCount == 0:
                continue
            for idx in range(res.SegmentCount):
                seg = res.GetCurveSegment(idx)
                if seg is None:
                    continue
                q0 = seg.GetEndPoint(0)
                q1 = seg.GetEndPoint(1)
                t0 = (q0.X - sp.X) * u_dir.X + (q0.Y - sp.Y) * u_dir.Y
                t1 = (q1.X - sp.X) * u_dir.X + (q1.Y - sp.Y) * u_dir.Y
                lo = max(0.0, min(t0, t1))
                hi = min(length, max(t0, t1))
                if hi > lo + 1e-5:
                    hits.append((lo, hi))
        except Exception:
            continue
    return merge_intervals(hits, tol=mm_to_feet(2.0))


def _complement_intervals(hits, total_length):
    if total_length <= 1e-6:
        return []
    merged = merge_intervals(hits, tol=mm_to_feet(2.0))
    gaps = []
    cur = 0.0
    for a, b in merged:
        if a > cur + mm_to_feet(5.0):
            gaps.append((cur, a))
        if b > cur:
            cur = b
    if total_length > cur + mm_to_feet(5.0):
        gaps.append((cur, total_length))
    return gaps


def _get_opening_width_param_ft(doc, elem):
    """Read frame/opening width (feet) from Instance or Symbol parameters."""
    targets = [elem]
    try:
        sym = getattr(elem, "Symbol", None)
        if sym is None:
            tid = elem.GetTypeId()
            if tid and tid != ElementId.InvalidElementId:
                sym = doc.GetElement(tid)
        if sym is not None:
            targets.append(sym)
    except Exception:
        pass

    min_valid = mm_to_feet(50.0)
    for obj in targets:
        for bname in _DOOR_WIDTH_BIPS:
            bip = getattr(BuiltInParameter, bname, None)
            if bip is None:
                continue
            try:
                p = obj.get_Parameter(bip)
                if p and p.HasValue and p.StorageType == StorageType.Double:
                    val = float(p.AsDouble())
                    if val > min_valid:
                        return val
            except Exception:
                pass

    for obj in targets:
        for pname in _DOOR_WIDTH_PARAM_NAMES:
            try:
                p = obj.LookupParameter(pname)
                if p and p.HasValue and p.StorageType == StorageType.Double:
                    val = float(p.AsDouble())
                    if val > min_valid:
                        return val
            except Exception:
                pass
    return 0.0


_SILL_PARAM_NAMES = (
    u"Sill Height",
    u"下端高さ",
    u"窓台高さ",
    u"床からの高さ",
    u"FLからの高さ",
    u"取付高さ",
)


def _get_window_sill_mm(elem):
    """Return window sill height in mm (or None if unreadable)."""
    for bname in _SILL_BIPS:
        bip = getattr(BuiltInParameter, bname, None)
        if bip is None:
            continue
        try:
            p = elem.get_Parameter(bip)
            if p and p.HasValue and p.StorageType == StorageType.Double:
                return feet_to_mm(float(p.AsDouble()))
        except Exception:
            pass
    for pname in _SILL_PARAM_NAMES:
        try:
            p = elem.LookupParameter(pname)
            if p and p.HasValue and p.StorageType == StorageType.Double:
                return feet_to_mm(float(p.AsDouble()))
        except Exception:
            pass
    return None


def _project_elem_bbox_along_axis(elem, origin_xy, u_dir):
    try:
        bb = elem.get_BoundingBox(None)
        if bb is None:
            return None, None
        xs = (bb.Min.X, bb.Max.X)
        ys = (bb.Min.Y, bb.Max.Y)
        ts = []
        for x in xs:
            for y in ys:
                ts.append((x - origin_xy[0]) * u_dir[0] + (y - origin_xy[1]) * u_dir[1])
        return (min(ts), max(ts)), (float(bb.Min.Z), float(bb.Max.Z))
    except Exception:
        return None, None


class _WallVoidCache(object):
    """Caches wall solid void gaps so multi-door walls extract geometry only once."""

    def __init__(self):
        self._opt_fine = Options()
        self._opt_fine.DetailLevel = ViewDetailLevel.Fine
        self._opt_fine.ComputeReferences = False
        self._opt_fine.IncludeNonVisibleObjects = False
        self._wall_solids = {}
        self._wall_z_range = {}

    def get_solids_and_z(self, wall):
        wid = get_id_val(wall.Id)
        if wid in self._wall_solids:
            return self._wall_solids[wid], self._wall_z_range[wid]
        solids = []
        z_range = None
        try:
            solids = _extract_solids_from_geom(wall.get_Geometry(self._opt_fine))
        except Exception:
            solids = []
        try:
            bb = wall.get_BoundingBox(None)
            if bb is not None:
                z_range = (float(bb.Min.Z), float(bb.Max.Z))
        except Exception:
            z_range = None
        self._wall_solids[wid] = solids
        self._wall_z_range[wid] = z_range
        return solids, z_range

    def get_void_gaps(self, wall, p0, u_dir_xyz, n_dir_xyz, length, wall_w, slice_z):
        solids, z_range = self.get_solids_and_z(wall)
        if not solids:
            return []
        if z_range is not None:
            wz0, wz1 = z_range
            margin = mm_to_feet(50.0)
            if (wz1 - wz0) > mm_to_feet(120.0):
                if slice_z < wz0 + margin or slice_z > wz1 - margin:
                    slice_z = wz0 + min(mm_to_feet(1000.0), 0.5 * (wz1 - wz0))

        hits = _intersect_solids_with_line(solids, p0, u_dir_xyz, length, XYZ.Zero, slice_z)
        if wall_w > mm_to_feet(15.0):
            off = min(0.25 * wall_w, mm_to_feet(25.0))
            hits.extend(_intersect_solids_with_line(solids, p0, u_dir_xyz, length, n_dir_xyz.Multiply(off), slice_z))
            hits.extend(_intersect_solids_with_line(solids, p0, u_dir_xyz, length, n_dir_xyz.Multiply(-off), slice_z))
        if not hits:
            return []
        return _complement_intervals(hits, length)


def _extract_opening_span(doc, elem, is_door, wall_cache, level_z):
    """Compute exact door/opening frame span dict {'id_val', 'p0', 'p1', 'u_dir', 'wall_half_w', 'is_door'}."""
    host = getattr(elem, "Host", None)
    host_wall = host if isinstance(host, Wall) else None

    is_curtain_host = False
    wall_w = mm_to_feet(150.0)
    if host_wall is not None:
        try:
            if host_wall.WallType is not None and host_wall.WallType.Kind == WallKind.Curtain:
                is_curtain_host = True
            w_val = float(host_wall.Width)
            if w_val > 1e-4:
                wall_w = w_val
        except Exception:
            pass
    wall_half_w = 0.5 * wall_w

    # Determine axis along host wall (preferred) or Door HandOrientation
    origin_xy = None
    u_dir = None
    wall_p0 = None
    wall_len = 0.0
    is_straight_basic_host = False

    if host_wall is not None:
        loc_w = getattr(host_wall, "Location", None)
        if isinstance(loc_w, LocationCurve) and isinstance(loc_w.Curve, Line):
            wp0 = loc_w.Curve.GetEndPoint(0)
            wp1 = loc_w.Curve.GetEndPoint(1)
            dx = wp1.X - wp0.X
            dy = wp1.Y - wp0.Y
            L = (dx * dx + dy * dy) ** 0.5
            if L > 1e-5:
                origin_xy = (float(wp0.X), float(wp0.Y))
                u_dir = (dx / L, dy / L)
                wall_p0 = wp0
                wall_len = L
                is_straight_basic_host = (not is_curtain_host)

    if u_dir is None:
        try:
            hand = getattr(elem, "HandOrientation", None)
            if hand is not None:
                hl = (hand.X * hand.X + hand.Y * hand.Y) ** 0.5
                if hl > 1e-6:
                    u_dir = (float(hand.X) / hl, float(hand.Y) / hl)
        except Exception:
            u_dir = None

    loc_pt = None
    try:
        loc = getattr(elem, "Location", None)
        if isinstance(loc, LocationPoint) and loc.Point is not None:
            loc_pt = (float(loc.Point.X), float(loc.Point.Y))
    except Exception:
        loc_pt = None

    if origin_xy is None:
        if loc_pt is not None:
            origin_xy = loc_pt
        else:
            try:
                bb = elem.get_BoundingBox(None)
                if bb is not None:
                    origin_xy = (0.5 * (bb.Min.X + bb.Max.X), 0.5 * (bb.Min.Y + bb.Max.Y))
            except Exception:
                return None

    if u_dir is None or origin_xy is None:
        return None

    bb_span, z_span = _project_elem_bbox_along_axis(elem, origin_xy, u_dir)
    if loc_pt is not None:
        t_center = (loc_pt[0] - origin_xy[0]) * u_dir[0] + (loc_pt[1] - origin_xy[1]) * u_dir[1]
    elif bb_span is not None:
        t_center = 0.5 * (bb_span[0] + bb_span[1])
    else:
        return None

    width_param = _get_opening_width_param_ft(doc, elem)
    d_min = None
    d_max = None

    # Signal 1: Exact wall void cutout on straight Basic/Stacked host wall
    if is_straight_basic_host and wall_p0 is not None and wall_len > 1e-4:
        if z_span is not None and (z_span[1] - z_span[0]) > mm_to_feet(150.0):
            slice_z = z_span[0] + min(mm_to_feet(1000.0), 0.5 * (z_span[1] - z_span[0]))
        else:
            slice_z = (level_z if level_z is not None else 0.0) + mm_to_feet(1000.0)

        u_xyz = XYZ(u_dir[0], u_dir[1], 0.0)
        n_xyz = XYZ(-u_dir[1], u_dir[0], 0.0)
        gaps = wall_cache.get_void_gaps(host_wall, wall_p0, u_xyz, n_xyz, wall_len, wall_w, slice_z)

        pad = mm_to_feet(60.0)
        match_lo = (bb_span[0] if bb_span is not None else (t_center - 0.5 * max(width_param, mm_to_feet(600.0)))) - pad
        match_hi = (bb_span[1] if bb_span is not None else (t_center + 0.5 * max(width_param, mm_to_feet(600.0)))) + pad

        matched_gaps = []
        for g0, g1 in gaps:
            if g1 < match_lo or g0 > match_hi:
                continue
            # Avoid matching tiny butt-join corner trims at wall start/end far from door
            touches_end = (g0 <= mm_to_feet(5.0)) or (g1 >= wall_len - mm_to_feet(5.0))
            if touches_end:
                if g0 <= mm_to_feet(5.0) and bb_span is not None and bb_span[0] > g1 + mm_to_feet(5.0):
                    continue
                if g1 >= wall_len - mm_to_feet(5.0) and bb_span is not None and bb_span[1] < g0 - mm_to_feet(5.0):
                    continue
                if (g1 - g0) < (wall_w + mm_to_feet(30.0)):
                    dist_to_gap = 0.0 if (g0 <= t_center <= g1) else min(abs(t_center - g0), abs(t_center - g1))
                    if dist_to_gap > mm_to_feet(250.0):
                        continue
            matched_gaps.append((g0, g1))

        if matched_gaps:
            # Prefer the gap closest to t_center if multiple non-adjacent gaps fall in wide swing bbox
            if len(matched_gaps) > 1:
                containing = [g for g in matched_gaps if g[0] - mm_to_feet(20.0) <= t_center <= g[1] + mm_to_feet(20.0)]
                if containing:
                    matched_gaps = containing
                else:
                    matched_gaps.sort(key=lambda g: abs(0.5 * (g[0] + g[1]) - t_center))
                    matched_gaps = [matched_gaps[0]]

            g_lo = min(g[0] for g in matched_gaps)
            g_hi = max(g[1] for g in matched_gaps)
            # If parameter width is slightly wider than wall cutout (e.g. surface frame/casing), expand symmetrically
            if width_param > (g_hi - g_lo) + mm_to_feet(2.0) and width_param < (g_hi - g_lo) + mm_to_feet(250.0):
                gc = 0.5 * (g_lo + g_hi)
                g_lo = gc - 0.5 * width_param
                g_hi = gc + 0.5 * width_param
            d_min, d_max = g_lo, g_hi

    # Signal 2: Curtain Wall Door Panel -> BBox along curtain wall axis is exact panel width
    if d_min is None and is_curtain_host and bb_span is not None:
        if (bb_span[1] - bb_span[0]) > mm_to_feet(100.0):
            if width_param > mm_to_feet(100.0) and (bb_span[1] - bb_span[0]) > width_param + mm_to_feet(400.0):
                d_min = t_center - 0.5 * width_param
                d_max = t_center + 0.5 * width_param
            else:
                d_min, d_max = bb_span[0], bb_span[1]

    # Signal 3: Width parameter around LocationPoint
    if d_min is None and width_param > mm_to_feet(50.0):
        d_min = t_center - 0.5 * width_param
        d_max = t_center + 0.5 * width_param

    # Signal 4: Last-resort BBox span
    if d_min is None and bb_span is not None and (bb_span[1] - bb_span[0]) > mm_to_feet(50.0):
        d_min, d_max = bb_span[0], bb_span[1]

    if d_min is None or d_max is None or (d_max - d_min) <= mm_to_feet(20.0):
        return None

    p0 = (origin_xy[0] + u_dir[0] * d_min, origin_xy[1] + u_dir[1] * d_min)
    p1 = (origin_xy[0] + u_dir[0] * d_max, origin_xy[1] + u_dir[1] * d_max)
    return {
        "id_val": get_id_val(elem.Id),
        "p0": p0,
        "p1": p1,
        "u_dir": u_dir,
        "wall_half_w": wall_half_w,
        "width_ft": d_max - d_min,
        "is_door": is_door,
    }


def _project_mullion_along_axis(mullion, origin_xy, u_dir, n_dir, is_ortho, opt_fine):
    """Return ((t_min, t_max), (n_min, n_max)) of a Curtain Wall Mullion along (u_dir, n_dir)."""
    if is_ortho:
        try:
            bb = mullion.get_BoundingBox(None)
            if bb is not None:
                ts = []
                ns = []
                for x in (bb.Min.X, bb.Max.X):
                    for y in (bb.Min.Y, bb.Max.Y):
                        rx = x - origin_xy[0]
                        ry = y - origin_xy[1]
                        ts.append(rx * u_dir[0] + ry * u_dir[1])
                        ns.append(rx * n_dir[0] + ry * n_dir[1])
                return (min(ts), max(ts)), (min(ns), max(ns))
        except Exception:
            pass

    # For angled curtain walls, project actual Solid vertices to avoid rotated AABB inflation
    try:
        solids = _extract_solids_from_geom(mullion.get_Geometry(opt_fine))
        ts = []
        ns = []
        for s in solids:
            for edge in s.Edges:
                try:
                    c = edge.AsCurve()
                    for pt in (c.GetEndPoint(0), c.GetEndPoint(1)):
                        rx = pt.X - origin_xy[0]
                        ry = pt.Y - origin_xy[1]
                        ts.append(rx * u_dir[0] + ry * u_dir[1])
                        ns.append(rx * n_dir[0] + ry * n_dir[1])
                except Exception:
                    continue
        if ts:
            return (min(ts), max(ts)), (min(ns), max(ns))
    except Exception:
        pass

    try:
        bb = mullion.get_BoundingBox(None)
        if bb is not None:
            ts = []
            ns = []
            for x in (bb.Min.X, bb.Max.X):
                for y in (bb.Min.Y, bb.Max.Y):
                    rx = x - origin_xy[0]
                    ry = y - origin_xy[1]
                    ts.append(rx * u_dir[0] + ry * u_dir[1])
                    ns.append(rx * n_dir[0] + ry * n_dir[1])
            return (min(ts), max(ts)), (min(ns), max(ns))
    except Exception:
        pass
    return None, None


def _extract_curtain_wall_span(doc, cw, level_z, opt_fine):
    """Extract exact span of a Curtain Wall from outer face of its first Mullion to
    outer face of its last Mullion, so Railing stops clearance_mm away from the
    outermost Mullions just like Door frames.
    """
    loc = getattr(cw, "Location", None)
    if not isinstance(loc, LocationCurve) or not isinstance(loc.Curve, Line):
        return None
    wp0 = loc.Curve.GetEndPoint(0)
    wp1 = loc.Curve.GetEndPoint(1)
    dx = wp1.X - wp0.X
    dy = wp1.Y - wp0.Y
    L_cw = (dx * dx + dy * dy) ** 0.5
    if L_cw <= mm_to_feet(50.0):
        return None

    # Ignore high clerestory curtain walls well above railing height
    if level_z is not None:
        try:
            bb = cw.get_BoundingBox(None)
            if bb is not None and (bb.Min.Z - level_z) > mm_to_feet(1200.0):
                return None
        except Exception:
            pass

    origin_xy = (float(wp0.X), float(wp0.Y))
    u_dir = (dx / L_cw, dy / L_cw)
    n_dir = (-u_dir[1], u_dir[0])
    is_ortho = (abs(u_dir[0]) > 0.999 or abs(u_dir[1]) > 0.999)

    t_vals = []
    n_vals = []
    try:
        cgrid = cw.CurtainGrid
        if cgrid is not None:
            m_ids = cgrid.GetMullionIds()
            if m_ids:
                for mid in m_ids:
                    m = doc.GetElement(mid)
                    if m is None:
                        continue
                    t_sp, n_sp = _project_mullion_along_axis(m, origin_xy, u_dir, n_dir, is_ortho, opt_fine)
                    if t_sp is not None:
                        t_vals.append(t_sp[0])
                        t_vals.append(t_sp[1])
                    if n_sp is not None:
                        n_vals.append(n_sp[0])
                        n_vals.append(n_sp[1])
    except Exception:
        pass

    if t_vals:
        d_min = min(0.0, min(t_vals))
        d_max = max(L_cw, max(t_vals))
    else:
        d_min = 0.0
        d_max = L_cw

    if (d_max - d_min) <= mm_to_feet(50.0):
        return None

    cw_w = 0.0
    try:
        cw_w = float(cw.Width)
    except Exception:
        cw_w = 0.0
    if n_vals:
        cw_w = max(cw_w, max(n_vals) - min(n_vals))
    # Pad half-width enough to reach finish faces of adjacent thicker basic walls
    wall_half_w = max(0.5 * cw_w, mm_to_feet(180.0))

    p0 = (origin_xy[0] + u_dir[0] * d_min, origin_xy[1] + u_dir[1] * d_min)
    p1 = (origin_xy[0] + u_dir[0] * d_max, origin_xy[1] + u_dir[1] * d_max)
    return {
        "id_val": get_id_val(cw.Id),
        "p0": p0,
        "p1": p1,
        "u_dir": u_dir,
        "wall_half_w": wall_half_w,
        "width_ft": d_max - d_min,
        "is_door": False,
        "is_curtain_wall": True,
    }


def collect_opening_spans_for_view(doc, view, include_low_windows=False,
                                   window_sill_max_mm=DEFAULT_WINDOW_SILL_MAX_MM):
    """Collect all Door (and optionally floor-level Window) frame spans on active view/level."""
    level_id = get_active_level_id(doc, view)
    level = doc.GetElement(level_id) if level_id != ElementId.InvalidElementId else None
    level_z = float(level.Elevation) if level is not None else None
    z_band_lo = (level_z - mm_to_feet(300.0)) if level_z is not None else None
    z_band_hi = (level_z + mm_to_feet(2600.0)) if level_z is not None else None

    def _collect_cat(bic):
        elems = []
        seen = set()
        try:
            for e in FilteredElementCollector(doc, view.Id).OfCategory(bic).WhereElementIsNotElementType():
                if not isinstance(e, FamilyInstance):
                    continue
                eid = get_id_val(e.Id)
                if eid not in seen:
                    seen.add(eid)
                    elems.append(e)
        except Exception:
            pass

        # Fallback for CeilingPlan views where Doors category may be hidden in view
        if not elems and level_id != ElementId.InvalidElementId:
            try:
                for e in FilteredElementCollector(doc).OfCategory(bic).WhereElementIsNotElementType():
                    if not isinstance(e, FamilyInstance):
                        continue
                    try:
                        if e.IsHidden(view):
                            continue
                    except Exception:
                        pass
                    match_lvl = False
                    if getattr(e, "LevelId", None) == level_id:
                        match_lvl = True
                    elif z_band_lo is not None:
                        bb = e.get_BoundingBox(None)
                        if bb is not None and bb.Max.Z >= z_band_lo and bb.Min.Z <= z_band_hi:
                            match_lvl = True
                    if not match_lvl:
                        continue
                    eid = get_id_val(e.Id)
                    if eid not in seen:
                        seen.add(eid)
                        elems.append(e)
            except Exception:
                pass
        return elems

    wall_cache = _WallVoidCache()
    spans = []

    for door in _collect_cat(BuiltInCategory.OST_Doors):
        sp = _extract_opening_span(doc, door, True, wall_cache, level_z)
        if sp is not None:
            spans.append(sp)

    if include_low_windows:
        for win in _collect_cat(BuiltInCategory.OST_Windows):
            sill_mm = _get_window_sill_mm(win)
            if sill_mm is not None and sill_mm > float(window_sill_max_mm):
                continue
            if sill_mm is None and level_z is not None:
                try:
                    bb = win.get_BoundingBox(None)
                    if bb is not None and feet_to_mm(bb.Min.Z - level_z) > float(window_sill_max_mm):
                        continue
                except Exception:
                    continue
            sp = _extract_opening_span(doc, win, False, wall_cache, level_z)
            if sp is not None:
                spans.append(sp)

    # Also collect Curtain Walls (standalone or embedded) so Railing stops clearance_mm
    # away from the outermost Mullions just like Door frames.
    cw_seen = set()
    opt_cw = Options()
    opt_cw.DetailLevel = ViewDetailLevel.Fine
    opt_cw.ComputeReferences = False
    opt_cw.IncludeNonVisibleObjects = False
    try:
        for w in FilteredElementCollector(doc, view.Id).OfClass(Wall):
            try:
                if w.IsHidden(view):
                    continue
                if w.WallType is None or w.WallType.Kind != WallKind.Curtain:
                    continue
            except Exception:
                continue
            wid = get_id_val(w.Id)
            if wid in cw_seen:
                continue
            cw_seen.add(wid)
            sp = _extract_curtain_wall_span(doc, w, level_z, opt_cw)
            if sp is not None:
                spans.append(sp)
    except Exception:
        pass

    return spans


# ---------------------------------------------------------------------------
# Room Railing Target Computation
# ---------------------------------------------------------------------------

class RoomRailingTarget(object):
    """Computed Railing path chains for a single Room (or merged RoomRegion)."""

    def __init__(self, region, chains, avoided_door_ids):
        self.region = region
        self.chains = chains  # list of {'points', 'is_closed', 'length_ft', 'curve_loop'}
        self.avoided_door_ids = set(avoided_door_ids)

    @property
    def label(self):
        return self.region.label

    @property
    def level_id(self):
        return self.region.level_id

    @property
    def z_elev(self):
        return self.region.z_elev

    @property
    def total_length_m(self):
        total_ft = sum(c["length_ft"] for c in self.chains)
        return total_ft * 0.3048


def chain_to_revit_curveloop(pts, is_closed, z_elev):
    """Convert a cleaned 2D chain into a Revit CurveLoop (open or closed)."""
    n = len(pts)
    if (is_closed and n < 3) or (not is_closed and n < 2):
        return None
    loop = CurveLoop()
    seg_count = n if is_closed else (n - 1)
    for i in range(seg_count):
        a = pts[i]
        b = pts[(i + 1) % n]
        p0 = XYZ(a[0], a[1], z_elev)
        p1 = XYZ(b[0], b[1], z_elev)
        if p0.DistanceTo(p1) <= mm_to_feet(2.0):
            return None
        try:
            loop.Append(Line.CreateBound(p0, p1))
        except Exception:
            return None
    if loop.NumberOfCurves() == 0:
        return None
    return loop


_chain_to_revit_curveloop = chain_to_revit_curveloop


def _native_room_edge_allowed_flags(doc, region, poly):
    """Fallback filter when visible_walls was unavailable: mark edges belonging to
    Room Separation Lines as False so railing is not drawn across open air.
    """
    sep_cat = int(BuiltInCategory.OST_RoomSeparationLines)
    sep_segs = []
    opt = SpatialElementBoundaryOptions()
    opt.SpatialElementBoundaryLocation = SpatialElementBoundaryLocation.Finish
    for rm in region.rooms:
        try:
            seg_loops = rm.GetBoundarySegments(opt)
            if not seg_loops:
                continue
            for sl in seg_loops:
                for seg in sl:
                    eid = seg.ElementId
                    if eid is None or eid == ElementId.InvalidElementId:
                        continue
                    el = doc.GetElement(eid)
                    if el is not None and el.Category is not None and get_id_val(el.Category.Id) == sep_cat:
                        c = seg.GetCurve()
                        if c is not None:
                            p0 = c.GetEndPoint(0)
                            p1 = c.GetEndPoint(1)
                            sep_segs.append(((float(p0.X), float(p0.Y)), (float(p1.X), float(p1.Y))))
        except Exception:
            continue

    if not sep_segs:
        return None

    flags = []
    tol = mm_to_feet(15.0)
    n = len(poly)
    for i in range(n):
        a = poly[i]
        b = poly[(i + 1) % n]
        mx = 0.5 * (a[0] + b[0])
        my = 0.5 * (a[1] + b[1])
        is_sep = False
        for sa, sb in sep_segs:
            sdx = sb[0] - sa[0]
            sdy = sb[1] - sa[1]
            sl2 = sdx * sdx + sdy * sdy
            if sl2 <= 1e-12:
                continue
            t = ((mx - sa[0]) * sdx + (my - sa[1]) * sdy) / sl2
            if -0.02 <= t <= 1.02:
                px = sa[0] + max(0.0, min(1.0, t)) * sdx
                py = sa[1] + max(0.0, min(1.0, t)) * sdy
                if ((mx - px) ** 2 + (my - py) ** 2) ** 0.5 <= tol:
                    is_sep = True
                    break
        flags.append(not is_sep)
    return flags


def compute_room_railing_targets(doc, view, rooms, door_clearance_mm=DEFAULT_DOOR_CLEARANCE_MM,
                                 include_low_windows=False,
                                 window_sill_max_mm=DEFAULT_WINDOW_SILL_MAX_MM,
                                 include_columns=True, include_separators=True,
                                 min_chain_mm=DEFAULT_MIN_CHAIN_MM):
    """Compute RoomRailingTarget list for all input rooms.

    Uses the exact interior-finish visible-wall boundary engine (matching Ceiling/Floor),
    excludes Room Separation Lines, cuts Door spans +/- door_clearance_mm, and builds
    contiguous Revit CurveLoops ready for Railing.Create().
    """
    ctx = ViewBoundaryContext(
        doc,
        view,
        include_columns=include_columns,
        include_separators=include_separators,
    )

    # Build deduplicated RoomRegions using the single cached ViewBoundaryContext
    regions = []
    failed = []
    for rm in rooms:
        level_id = rm.LevelId
        if level_id is None or level_id == ElementId.InvalidElementId:
            level_id = get_active_level_id(doc, view)
        if level_id == ElementId.InvalidElementId:
            failed.append((rm, u"Thiếu Level"))
            continue

        level = doc.GetElement(level_id)
        z = float(level.Elevation) if level is not None else 0.0

        outer_pts = None
        holes = []
        loops = None
        src_note = MODE_VISIBLE_WALLS

        center_xy = get_room_center_xy(rm)
        res = ctx.find_region_for_point(center_xy)
        if res is not None:
            outer_pts, holes = res
            loops = xy_loops_to_revit_curveloops(outer_pts, holes, z)
            src_note = u"visible_walls"
        if loops is None:
            native = get_room_native_loops(rm, MODE_ROOM_FINISH, z)
            if native is not None:
                outer_pts, holes, loops = native
                src_note = u"fallback_room_finish"

        if loops is None or outer_pts is None:
            failed.append((rm, u"Không tìm được biên hoàn thiện khép kín hợp lệ"))
            continue

        merged_into = None
        for existing in regions:
            if existing.level_id == level_id and loops_almost_equal(existing.all_polys, [outer_pts] + holes, tol_mm=5.0):
                merged_into = existing
                break
        if merged_into is not None:
            merged_into.rooms.append(rm)
        else:
            regions.append(RoomRegion(rm, outer_pts, holes, loops, level_id, z, src_note))

    opening_spans = collect_opening_spans_for_view(
        doc,
        view,
        include_low_windows=include_low_windows,
        window_sill_max_mm=window_sill_max_mm,
    )

    clearance_ft = mm_to_feet(max(0.0, float(door_clearance_mm)))
    min_chain_ft = mm_to_feet(max(5.0, float(min_chain_mm)))

    targets = []
    for reg in regions:
        all_chains = []
        all_avoided = set()

        use_solids = (reg.source_note == u"visible_walls" and len(ctx.solid_polys) > 0)
        solid_polys = ctx.solid_polys if use_solids else None
        solid_bboxes = ctx.solid_bboxes if use_solids else None

        for poly in reg.all_polys:
            flags = None if use_solids else _native_room_edge_allowed_flags(doc, reg, poly)
            chains, avoided = cut_polygon_with_openings(
                poly=poly,
                outer_pts=reg.outer_pts,
                holes=reg.holes,
                opening_spans=opening_spans,
                clearance_ft=clearance_ft,
                solid_polys=solid_polys,
                solid_bboxes=solid_bboxes,
                min_chain_len_ft=min_chain_ft,
                edge_allowed_flags=flags,
            )
            all_avoided.update(avoided)
            for ch in chains:
                cl = _chain_to_revit_curveloop(ch["points"], ch["is_closed"], reg.z_elev)
                if cl is not None:
                    ch["curve_loop"] = cl
                    all_chains.append(ch)

        if not all_chains:
            failed.append((reg.primary_room, u"Không có đoạn tường hợp lệ để vẽ Railing sau khi chừa cửa đi"))
            continue

        targets.append(RoomRailingTarget(reg, all_chains, all_avoided))

    return targets, failed


# ---------------------------------------------------------------------------
# Railing Type Collector & Creation Executor
# ---------------------------------------------------------------------------

def get_railing_types(doc):
    """Return sorted dict {type_name: RailingType} for all RailingTypes in doc."""
    result = {}
    for idx, rt in enumerate(FilteredElementCollector(doc).OfClass(RailingType)):
        name = get_type_name(rt, u"RailingType_{}".format(idx))
        if not name:
            name = u"RailingType_{}".format(idx)
        key = name
        suffix = 2
        while key in result:
            key = u"{} ({})".format(name, suffix)
            suffix += 1
        result[key] = rt
    return dict(sorted(result.items(), key=lambda x: x[0].lower()))


def find_default_railing_type_name(names, preferred_name):
    if not names:
        return None
    if not preferred_name:
        return names[0]
    pref_norm = normalize_room_text(preferred_name).strip()
    for n in names:
        if normalize_room_text(n).strip() == pref_norm:
            return n
    for n in names:
        if pref_norm in normalize_room_text(n):
            return n
    return names[0]


if _HAS_REVIT:
    class RailingFailuresPreprocessor(IFailuresPreprocessor):
        def PreprocessFailures(self, failuresAccessor):
            try:
                for msg in failuresAccessor.GetFailureMessages():
                    if msg.GetSeverity() == FailureSeverity.Warning:
                        failuresAccessor.DeleteWarning(msg)
            except Exception:
                pass
            return FailureProcessingResult.Continue


def _set_railing_base_offset(railing, offset_ft):
    for pname in ("STAIRS_RAILING_HEIGHT_OFFSET", "RAILING_SYSTEM_BASE_OFFSET_PARAM"):
        bip = getattr(BuiltInParameter, pname, None)
        if bip is None:
            continue
        try:
            p = railing.get_Parameter(bip)
            if p is not None and not p.IsReadOnly:
                if p.HasValue and abs(float(p.AsDouble()) - float(offset_ft)) <= 1e-6:
                    return
                p.Set(float(offset_ft))
                return
        except Exception:
            pass


def execute_railing_tasks(doc, tasks, flip_railing=False):
    """Create Revit Railings for all selected RoomRailingTarget tasks in one Transaction.

    Each task dict:
      - 'target': RoomRailingTarget
      - 'type_id': ElementId (RailingType)
      - 'offset_mm': float
    Returns summary dict: {'rooms_done', 'railings_created', 'doors_avoided', 'created_ids', 'errors'}.
    """
    summary = {
        "rooms_done": 0,
        "railings_created": 0,
        "doors_avoided": 0,
        "created_ids": [],
        "errors": [],
    }
    if not tasks:
        return summary

    t = Transaction(doc, u"Tự động vẽ Railing theo Room")
    t.Start()
    try:
        opts = t.GetFailureHandlingOptions()
        opts.SetFailuresPreprocessor(RailingFailuresPreprocessor())
        opts.SetClearAfterRollback(True)
        t.SetFailureHandlingOptions(opts)

        for task in tasks:
            target = task["target"]
            type_id = task["type_id"]
            offset_ft = mm_to_feet(task.get("offset_mm", 0.0))
            room_ok = 0

            for c_idx, ch in enumerate(target.chains):
                st = SubTransaction(doc)
                st.Start()
                try:
                    railing = Railing.Create(doc, ch["curve_loop"], type_id, target.level_id)
                    if railing is None:
                        raise Exception(u"Railing.Create trả về None")
                    _set_railing_base_offset(railing, offset_ft)
                    if flip_railing:
                        try:
                            railing.Flip()
                        except Exception:
                            pass
                    st.Commit()
                    room_ok += 1
                    summary["railings_created"] += 1
                    summary["created_ids"].append(railing.Id)
                except Exception as ex:
                    try:
                        if st.HasStarted():
                            st.RollBack()
                    except Exception:
                        pass
                    summary["errors"].append(
                        u"Room '{}' - đoạn #{}: {}".format(target.label, c_idx + 1, ex)
                    )

            if room_ok > 0:
                summary["rooms_done"] += 1
                summary["doors_avoided"] += len(target.avoided_door_ids)

        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()
        raise

    return summary
