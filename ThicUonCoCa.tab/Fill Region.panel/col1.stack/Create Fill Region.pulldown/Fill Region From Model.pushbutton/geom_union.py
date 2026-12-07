# -*- coding: utf-8 -*-
"""Pure 2D geometry, PickBox intersection, and Boolean Union engine.

No Revit API imports - works identically on IronPython 2.7 / 3.4 and CPython 3.
Coordinates are 2D floats (u, v) in feet on the active view plane.
"""
from __future__ import division, print_function

import math


_SNAP = 50000.0  # 1/50000 ft ~= 0.006 mm
_EPS_AREA = 1e-6
_EPS_COORD = 1e-7


# ---------------------------------------------------------------------------
# Basic 2D primitives
# ---------------------------------------------------------------------------

def _cross(ax, ay, bx, by):
    return ax * by - ay * bx


def poly_area(pts):
    """Signed area of a 2D polygon (>0 CCW, <0 CW)."""
    n = len(pts)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def poly_bbox(pts):
    """Return (xmin, ymin, xmax, ymax) for a non-empty point list."""
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def bbox_overlaps(a, b, tol=1e-5):
    return not (
        a[2] < b[0] - tol
        or b[2] < a[0] - tol
        or a[3] < b[1] - tol
        or b[3] < a[1] - tol
    )


def point_in_poly(pt, poly):
    """Even-odd ray casting test for a point inside a 2D polygon."""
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


def point_in_shape(pt, shape):
    """Test whether pt lies inside a shape = (outer_ccw, [hole_cw, ...])."""
    outer, holes = shape
    if not point_in_poly(pt, outer):
        return False
    for h in holes:
        if point_in_poly(pt, h):
            return False
    return True


def drop_collinear(pts, angle_tol=1e-6, dup_tol=1e-7):
    """Remove consecutive duplicate points and collinear intermediate vertices."""
    if len(pts) < 3:
        return list(pts)

    cleaned = []
    for p in pts:
        if (
            not cleaned
            or abs(cleaned[-1][0] - p[0]) > dup_tol
            or abs(cleaned[-1][1] - p[1]) > dup_tol
        ):
            cleaned.append((float(p[0]), float(p[1])))

    while (
        len(cleaned) > 1
        and abs(cleaned[0][0] - cleaned[-1][0]) <= dup_tol
        and abs(cleaned[0][1] - cleaned[-1][1]) <= dup_tol
    ):
        cleaned.pop()

    if len(cleaned) < 3:
        return cleaned

    changed = True
    while changed and len(cleaned) >= 3:
        changed = False
        out = []
        n = len(cleaned)
        for i in range(n):
            x0, y0 = cleaned[(i - 1) % n]
            x1, y1 = cleaned[i]
            x2, y2 = cleaned[(i + 1) % n]
            ux, uy = x1 - x0, y1 - y0
            vx, vy = x2 - x1, y2 - y1
            lu = math.hypot(ux, uy)
            lv = math.hypot(vx, vy)
            if lu <= dup_tol or lv <= dup_tol:
                changed = True
                continue
            sin_ang = abs(_cross(ux, uy, vx, vy)) / (lu * lv)
            dot = (ux * vx + uy * vy) / (lu * lv)
            if sin_ang <= angle_tol and dot > 0.0:
                changed = True
                continue
            # Also drop 180-degree spike back-and-forth
            if sin_ang <= angle_tol and dot < -0.999999:
                changed = True
                continue
            out.append((x1, y1))
        cleaned = out
    return cleaned


def clean_short_edges(pts, min_len_ft=0.004):
    """Collapse polygon edges shorter than min_len_ft so Revit CurveLoop accepts them."""
    pts = drop_collinear(pts)
    if len(pts) < 3:
        return []

    changed = True
    while changed and len(pts) >= 3:
        changed = False
        n = len(pts)
        # Find shortest edge below threshold
        shortest_idx = -1
        shortest_len = min_len_ft
        for i in range(n):
            a = pts[i]
            b = pts[(i + 1) % n]
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            if L < shortest_len:
                shortest_len = L
                shortest_idx = i
        if shortest_idx < 0:
            break
        # Merge the two endpoints into their midpoint (or keep sharper vertex)
        i = shortest_idx
        j = (i + 1) % n
        mx = 0.5 * (pts[i][0] + pts[j][0])
        my = 0.5 * (pts[i][1] + pts[j][1])
        if j == 0:
            pts[i] = (mx, my)
            pts.pop(0)
        else:
            pts[i] = (mx, my)
            pts.pop(j)
        pts = drop_collinear(pts)
        changed = True

    if len(pts) < 3 or abs(poly_area(pts)) < _EPS_AREA:
        return []
    return pts


def normalize_shape(outer, holes=None, min_area=_EPS_AREA):
    """Normalize a polygon-with-holes to (outer_ccw, [hole_cw, ...]) or None."""
    outer = drop_collinear(outer)
    if len(outer) < 3:
        return None
    oa = poly_area(outer)
    if abs(oa) <= min_area:
        return None
    if oa < 0.0:
        outer = list(reversed(outer))

    clean_holes = []
    if holes:
        for h in holes:
            ch = drop_collinear(h)
            if len(ch) < 3:
                continue
            ha = poly_area(ch)
            if abs(ha) <= min_area:
                continue
            if ha > 0.0:
                ch = list(reversed(ch))
            clean_holes.append(ch)
    return (outer, clean_holes)


# ---------------------------------------------------------------------------
# Exact 2D Polygon vs PickBox (Crossing / Enclosing)
# ---------------------------------------------------------------------------

def _seg_intersects_seg(ax, ay, bx, by, cx, cy, dx, dy, eps=1e-9):
    """Return True if closed segment AB intersects closed segment CD."""
    if (
        max(ax, bx) < min(cx, dx) - eps
        or max(cx, dx) < min(ax, bx) - eps
        or max(ay, by) < min(cy, dy) - eps
        or max(cy, dy) < min(ay, by) - eps
    ):
        return False

    def orient(px, py, qx, qy, rx, ry):
        return (qx - px) * (ry - py) - (qy - py) * (rx - px)

    o1 = orient(ax, ay, bx, by, cx, cy)
    o2 = orient(ax, ay, bx, by, dx, dy)
    o3 = orient(cx, cy, dx, dy, ax, ay)
    o4 = orient(cx, cy, dx, dy, bx, by)

    if (o1 > eps and o2 < -eps or o1 < -eps and o2 > eps) and (
        o3 > eps and o4 < -eps or o3 < -eps and o4 > eps
    ):
        return True

    def on_seg(px, py, qx, qy, rx, ry):
        return (
            min(px, rx) - eps <= qx <= max(px, rx) + eps
            and min(py, ry) - eps <= qy <= max(py, ry) + eps
        )

    if abs(o1) <= eps and on_seg(ax, ay, cx, cy, bx, by):
        return True
    if abs(o2) <= eps and on_seg(ax, ay, dx, dy, bx, by):
        return True
    if abs(o3) <= eps and on_seg(cx, cy, ax, ay, dx, dy):
        return True
    if abs(o4) <= eps and on_seg(cx, cy, bx, by, dx, dy):
        return True
    return False


def shape_intersects_box(shape, box_uv, tol=1e-5):
    """Exact Crossing test: True if shape (outer, holes) overlaps box_uv=(u0,v0,u1,v1)."""
    outer, holes = shape
    u0, v0, u1, v1 = box_uv
    bb = poly_bbox(outer)
    if not bbox_overlaps(bb, box_uv, tol=tol):
        return False

    # 1. Any vertex of outer inside box?
    for x, y in outer:
        if u0 - tol <= x <= u1 + tol and v0 - tol <= y <= v1 + tol:
            return True

    # 2. Any corner (or center) of box inside shape (accounting for holes)?
    box_pts = [
        (u0, v0),
        (u1, v0),
        (u1, v1),
        (u0, v1),
        (0.5 * (u0 + u1), 0.5 * (v0 + v1)),
    ]
    for bp in box_pts:
        if point_in_shape(bp, shape):
            return True

    # 3. Any edge of outer intersects any of the 4 edges of box?
    box_edges = [
        (u0, v0, u1, v0),
        (u1, v0, u1, v1),
        (u1, v1, u0, v1),
        (u0, v1, u0, v0),
    ]
    n = len(outer)
    for i in range(n):
        ax, ay = outer[i]
        bx, by = outer[(i + 1) % n]
        for cx, cy, dx, dy in box_edges:
            if _seg_intersects_seg(ax, ay, bx, by, cx, cy, dx, dy):
                return True

    return False


def shapes_match_box(shapes, box_uv, enclosing=False, tol=1e-4):
    """Test whether an element's list of 2D shapes matches the PickBox."""
    if not shapes:
        return False
    if enclosing:
        u0, v0, u1, v1 = box_uv
        for outer, _ in shapes:
            for x, y in outer:
                if x < u0 - tol or x > u1 + tol or y < v0 - tol or y > v1 + tol:
                    return False
        return True
    else:
        for shp in shapes:
            if shape_intersects_box(shp, box_uv, tol=tol):
                return True
        return False


# ---------------------------------------------------------------------------
# Fast Connected-Component 2D Boolean Union
# ---------------------------------------------------------------------------

def _connected_components(bboxes, tol=1e-4):
    """Group indices 0..n-1 into connected components by overlapping AABBs."""
    n = len(bboxes)
    if n <= 1:
        return [list(range(n))] if n == 1 else []

    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra = find(a)
        rb = find(b)
        if ra != rb:
            parent[rb] = ra

    # Sweep-line along xmin for O(n log n + k) clustering
    order = sorted(range(n), key=lambda idx: bboxes[idx][0])
    for pos in range(n):
        i = order[pos]
        bi = bboxes[i]
        xi_max = bi[2] + tol
        for pos2 in range(pos + 1, n):
            j = order[pos2]
            bj = bboxes[j]
            if bj[0] > xi_max:
                break
            if not (bi[3] < bj[1] - tol or bj[3] < bi[1] - tol):
                union(i, j)

    groups = {}
    for i in range(n):
        r = find(i)
        if r not in groups:
            groups[r] = []
        groups[r].append(i)
    return list(groups.values())


def _split_segments(segs):
    """Split all 2D segments at all pairwise intersections and collinear overlaps."""
    n = len(segs)
    if n == 0:
        return []

    bboxes = []
    meta = []
    for (px, py), (qx, qy) in segs:
        dx = qx - px
        dy = qy - py
        l2 = dx * dx + dy * dy
        if l2 <= 1e-16:
            bboxes.append(None)
            meta.append(None)
            continue
        bboxes.append((min(px, qx), min(py, qy), max(px, qx), max(py, qy)))
        meta.append((px, py, qx, qy, dx, dy, l2, math.sqrt(l2)))

    # Spatial grid acceleration when segment count is large
    eps_bb = 1e-5
    candidate_pairs = None
    if n > 120:
        # Compute average segment extent to choose cell size
        sum_w = 0.0
        valid_cnt = 0
        for bb in bboxes:
            if bb is not None:
                sum_w += max(bb[2] - bb[0], bb[3] - bb[1])
                valid_cnt += 1
        cell = max(sum_w / max(valid_cnt, 1), 0.5)
        grid = {}
        for i, bb in enumerate(bboxes):
            if bb is None:
                continue
            gx0 = int(math.floor((bb[0] - eps_bb) / cell))
            gx1 = int(math.floor((bb[2] + eps_bb) / cell))
            gy0 = int(math.floor((bb[1] - eps_bb) / cell))
            gy1 = int(math.floor((bb[3] + eps_bb) / cell))
            # Cap cell span for giant segments to avoid memory explosion
            if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) > 400:
                grid.setdefault(("__HUGE__", 0), []).append(i)
            else:
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        grid.setdefault((gx, gy), []).append(i)

        huge = grid.pop(("__HUGE__", 0), [])
        neighbors = [set() for _ in range(n)]
        for bucket in grid.values():
            blen = len(bucket)
            if blen < 2:
                continue
            for a in range(blen):
                ia = bucket[a]
                for b in range(a + 1, blen):
                    ib = bucket[b]
                    neighbors[ia].add(ib)
                    neighbors[ib].add(ia)
        for h in huge:
            for k in range(n):
                if k != h and bboxes[k] is not None:
                    neighbors[h].add(k)
                    neighbors[k].add(h)
        candidate_pairs = neighbors

    out = []
    for i in range(n):
        mi = meta[i]
        if mi is None:
            continue
        px, py, qx, qy, dx, dy, l2, L = mi
        ix0, iy0, ix1, iy1 = bboxes[i]
        ts = [0.0, 1.0]

        iter_j = candidate_pairs[i] if candidate_pairs is not None else range(n)
        for j in iter_j:
            if j == i:
                continue
            bbj = bboxes[j]
            if bbj is None:
                continue
            if (
                ix1 < bbj[0] - eps_bb
                or bbj[2] < ix0 - eps_bb
                or iy1 < bbj[1] - eps_bb
                or bbj[3] < iy0 - eps_bb
            ):
                continue
            rx, ry, sx, sy, ex, ey, _, E = meta[j]
            den = _cross(dx, dy, ex, ey)
            wx = rx - px
            wy = ry - py
            if abs(den) > 1e-11 * L * E:
                t = _cross(wx, wy, ex, ey) / den
                u = _cross(wx, wy, dx, dy) / den
                if -1e-7 <= t <= 1.0 + 1e-7 and -1e-7 <= u <= 1.0 + 1e-7:
                    if t < 0.0:
                        t = 0.0
                    elif t > 1.0:
                        t = 1.0
                    ts.append(t)
            elif abs(_cross(wx, wy, dx, dy)) <= 1e-6 * L:
                for vx, vy in ((rx, ry), (sx, sy)):
                    tv = ((vx - px) * dx + (vy - py) * dy) / l2
                    if -1e-7 <= tv <= 1.0 + 1e-7:
                        if tv < 0.0:
                            tv = 0.0
                        elif tv > 1.0:
                            tv = 1.0
                        ts.append(tv)

        ts = sorted(set(round(t, 9) for t in ts))
        pts = [(px + t * dx, py + t * dy) for t in ts]
        for k in range(len(pts) - 1):
            a = pts[k]
            b = pts[k + 1]
            if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-7:
                out.append((a, b))
    return out


def _point_in_any_shape(pt, shapes, bboxes):
    x, y = pt
    for idx, bb in enumerate(bboxes):
        if x < bb[0] - 1e-9 or x > bb[2] + 1e-9 or y < bb[1] - 1e-9 or y > bb[3] + 1e-9:
            continue
        if point_in_shape(pt, shapes[idx]):
            return True
    return False


def _trace_directed_cycles(coords, directed_edges):
    """Trace simple closed cycles from directed boundary half-edges.

    Each directed edge (u -> v) has union interior on its LEFT.
    At any pinch vertex (out-degree >= 2), turning tightest-LEFT keeps
    interior on the left and decomposes figure-8s into clean simple loops.
    """
    out_adj = {}
    for u, v in directed_edges:
        out_adj.setdefault(u, []).append(v)

    visited = set()
    cycles = []

    for start_u, start_v in directed_edges:
        if (start_u, start_v) in visited:
            continue
        cyc = []
        u, v = start_u, start_v
        guard = 0
        max_steps = len(directed_edges) + 5
        closed = False
        while guard < max_steps:
            guard += 1
            if (u, v) in visited:
                if u == start_u and v == start_v:
                    closed = True
                break
            visited.add((u, v))
            cyc.append(u)

            cands = [w for w in out_adj.get(v, []) if (v, w) not in visited]
            if not cands:
                # Check if we just closed back to start
                if v == start_u and (v, start_v) in visited:
                    closed = True
                break
            if len(cands) == 1:
                nxt = cands[0]
            else:
                # Pick outgoing edge with tightest LEFT turn from incoming (u -> v)
                vx, vy = coords[v]
                ux, uy = coords[u]
                in_back_ang = math.atan2(uy - vy, ux - vx)
                best_w = cands[0]
                best_turn = 1e9
                for w in cands:
                    wx, wy = coords[w]
                    out_ang = math.atan2(wy - vy, wx - vx)
                    # Clockwise sweep from backward direction == tightest LEFT turn!
                    cw_diff = (in_back_ang - out_ang) % (2.0 * math.pi)
                    if cw_diff <= 1e-12:
                        cw_diff = 2.0 * math.pi
                    if cw_diff < best_turn:
                        best_turn = cw_diff
                        best_w = w
                nxt = best_w

            u, v = v, nxt
            if u == start_u and v == start_v:
                closed = True
                break

        if closed and len(cyc) >= 3:
            cycles.append([coords[idx] for idx in cyc])
    return cycles


def _union_cluster(shapes, bboxes):
    """Exact 2D Boolean Union for a connected cluster of shapes.

    Returns list of simple polygons: outer loops are CCW (+area), holes are CW (-area).
    """
    if len(shapes) == 1:
        outer, holes = shapes[0]
        res = [list(outer)]
        for h in holes:
            res.append(list(h))
        return res

    # 1. Gather all boundary segments
    segs = []
    for outer, holes in shapes:
        n = len(outer)
        for i in range(n):
            segs.append((outer[i], outer[(i + 1) % n]))
        for h in holes:
            m = len(h)
            for i in range(m):
                segs.append((h[i], h[(i + 1) % m]))

    # 2. Split at all intersections & snap vertices
    pieces = _split_segments(segs)
    if not pieces:
        return []

    node_of = {}
    coords = []

    def nid(pt):
        k = (int(round(pt[0] * _SNAP)), int(round(pt[1] * _SNAP)))
        v = node_of.get(k)
        if v is None:
            v = len(coords)
            node_of[k] = v
            coords.append(pt)
        return v

    unique_edges = set()
    for a, b in pieces:
        u = nid(a)
        v = nid(b)
        if u != v:
            unique_edges.add((u, v) if u < v else (v, u))

    # 3. Classify each atomic undirected edge by testing left/right offset midpoints
    directed = []
    for u, v in unique_edges:
        ax, ay = coords[u]
        bx, by = coords[v]
        dx = bx - ax
        dy = by - ay
        L = math.hypot(dx, dy)
        if L <= 1e-7:
            continue
        mx = 0.5 * (ax + bx)
        my = 0.5 * (ay + by)
        nx = -dy / L
        ny = dx / L

        # Adaptive probe distance: small enough not to jump thin features, large enough to beat fp noise
        eps = min(8e-5, 0.2 * L)
        eps = max(eps, 1e-6)
        p_left = (mx + nx * eps, my + ny * eps)
        p_right = (mx - nx * eps, my - ny * eps)

        in_l = _point_in_any_shape(p_left, shapes, bboxes)
        in_r = _point_in_any_shape(p_right, shapes, bboxes)

        if in_l and not in_r:
            directed.append((u, v))
        elif in_r and not in_l:
            directed.append((v, u))

    if not directed:
        return []

    # 4. Trace boundary half-edges into clean closed cycles
    return _trace_directed_cycles(coords, directed)


def _separate_pinch_vertices(polys, inset_ft=0.005):
    """If two distinct loops share a corner vertex (pinch point), gently pull
    the second loop's corner inward so Revit FilledRegion accepts both loops."""
    if len(polys) < 2:
        return polys

    snap_pinch = 1000.0  # ~0.3 mm

    def vkey(pt):
        return (int(round(pt[0] * snap_pinch)), int(round(pt[1] * snap_pinch)))

    key_owners = {}
    for li, poly in enumerate(polys):
        for vi, pt in enumerate(poly):
            k = vkey(pt)
            key_owners.setdefault(k, []).append((li, vi))

    shared_keys = [k for k, owners in key_owners.items() if len(set(o[0] for o in owners)) > 1]
    if not shared_keys:
        return polys

    result = [list(p) for p in polys]
    for k in shared_keys:
        owners = key_owners[k]
        # Keep the first loop untouched; pull subsequent loops' shared corner slightly inward
        first_li = owners[0][0]
        for li, vi in owners:
            if li == first_li:
                continue
            poly = result[li]
            n = len(poly)
            if n < 3:
                continue
            p_prev = poly[(vi - 1) % n]
            p_cur = poly[vi]
            p_next = poly[(vi + 1) % n]
            ux, uy = p_prev[0] - p_cur[0], p_prev[1] - p_cur[1]
            vx, vy = p_next[0] - p_cur[0], p_next[1] - p_cur[1]
            lu = math.hypot(ux, uy)
            lv = math.hypot(vx, vy)
            if lu <= 1e-6 or lv <= 1e-6:
                continue
            ux, uy = ux / lu, uy / lu
            vx, vy = vx / lv, vy / lv
            bx, by = ux + vx, uy + vy
            lb = math.hypot(bx, by)
            if lb <= 1e-6:
                continue
            bx, by = bx / lb, by / lb
            # Check orientation: shift toward the interior of poly (left side of CCW, right side of CW)
            cand_plus = (p_cur[0] + bx * inset_ft, p_cur[1] + by * inset_ft)
            cand_minus = (p_cur[0] - bx * inset_ft, p_cur[1] - by * inset_ft)
            is_outer = poly_area(poly) > 0.0
            if is_outer:
                poly[vi] = cand_plus if point_in_poly(cand_plus, poly) else cand_minus
            else:
                poly[vi] = cand_plus if not point_in_poly(cand_plus, poly) else cand_minus
    return result


def union_shapes_2d(raw_shapes, min_edge_ft=0.004, min_area_sqft=1e-4):
    """Compute exact 2D Boolean Union of raw_shapes = [(outer, holes), ...].

    Returns a list of clean 2D polygons (outer loops CCW, hole loops CW) ready
    for conversion to Revit CurveLoops inside a single FilledRegion.
    """
    shapes = []
    bboxes = []
    for item in raw_shapes:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], list):
            outer, holes = item
        else:
            outer, holes = item, []
        norm = normalize_shape(outer, holes, min_area=min_area_sqft * 0.1)
        if norm is not None:
            shapes.append(norm)
            bboxes.append(poly_bbox(norm[0]))

    if not shapes:
        return []

    comps = _connected_components(bboxes, tol=1e-3)
    merged_loops = []
    for comp in comps:
        comp_shapes = [shapes[i] for i in comp]
        comp_bboxes = [bboxes[i] for i in comp]
        loops = _union_cluster(comp_shapes, comp_bboxes)
        merged_loops.extend(loops)

    # Clean collinear vertices, short edges, and micro slivers
    clean_loops = []
    for lp in merged_loops:
        cl = clean_short_edges(lp, min_len_ft=min_edge_ft)
        if len(cl) >= 3 and abs(poly_area(cl)) >= min_area_sqft:
            clean_loops.append(cl)

    clean_loops = _separate_pinch_vertices(clean_loops, inset_ft=max(min_edge_ft * 1.25, 0.005))

    # Re-clean in case pinch separation created a tiny segment
    final_loops = []
    for lp in clean_loops:
        cl = clean_short_edges(lp, min_len_ft=min_edge_ft)
        if len(cl) >= 3 and abs(poly_area(cl)) >= min_area_sqft:
            final_loops.append(cl)

    # Sort largest absolute area first (outer boundaries before holes)
    final_loops.sort(key=lambda p: -abs(poly_area(p)))
    return final_loops
