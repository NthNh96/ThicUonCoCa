# -*- coding: utf-8 -*-
"""Boundary computation, room exclusion filtering, and 2D polygon geometry engine
for Auto Ceiling / Floor (Revit 2024 / pyRevit 7.0).
"""
from __future__ import division, print_function

import math
import re

from System.Collections.Generic import List
from Autodesk.Revit.DB import (
    Architecture,
    BuiltInCategory,
    BuiltInParameter,
    CurveLoop,
    ElementId,
    FilteredElementCollector,
    GeometryInstance,
    Line,
    LocationCurve,
    LocationPoint,
    Options,
    PlanarFace,
    Solid,
    SpatialElementBoundaryLocation,
    SpatialElementBoundaryOptions,
    UnitTypeId,
    UnitUtils,
    ViewDetailLevel,
    Wall,
    WallKind,
    XYZ,
)


# ---------------------------------------------------------------------------
# Constants & Modes
# ---------------------------------------------------------------------------

MODE_VISIBLE_WALLS = u"visible_walls"
MODE_ROOM_FINISH = u"room_finish"
MODE_ROOM_CORE = u"room_core"
MODE_ROOM_CENTER = u"room_center"

MODE_LABELS = [
    (MODE_VISIBLE_WALLS, u"Tường hiển thị trong View (+ Cột & Room Separator)"),
    (MODE_ROOM_FINISH, u"Biên Room chuẩn Revit - Mặt hoàn thiện (Finish)"),
    (MODE_ROOM_CENTER, u"Biên Room chuẩn Revit - Tim tường (Center)"),
]

DEFAULT_EXCLUDED_KEYWORDS = [u"EV", u"EPS", u"PS", u"AL", u"階段室"]

EXCLUDED_CEILING_TYPE_NAMES = set([u"300mm"])
EXCLUDED_FLOOR_TYPE_NAMES = set([u"s300"])

_SNAP = 1e5
_EPS_SIDE = 1e-4
_SQFT_TO_SQM = 0.09290304


# ---------------------------------------------------------------------------
# Revit 2024+ compatibility & unit helpers
# ---------------------------------------------------------------------------

def get_id_val(elem_id):
    if elem_id is None:
        return -1
    val = getattr(elem_id, "Value", None)
    if val is not None:
        return int(val)
    return int(elem_id.IntegerValue)


def mm_to_feet(mm_val):
    try:
        return UnitUtils.ConvertToInternalUnits(float(mm_val), UnitTypeId.Millimeters)
    except Exception:
        return float(mm_val) / 304.8


def feet_to_mm(ft_val):
    try:
        return UnitUtils.ConvertFromInternalUnits(float(ft_val), UnitTypeId.Millimeters)
    except Exception:
        return float(ft_val) * 304.8


def get_type_name(elem_type, fallback=u""):
    try:
        p = elem_type.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
        if p and p.AsString():
            return p.AsString()
    except Exception:
        pass
    try:
        if elem_type.Name:
            return elem_type.Name
    except Exception:
        pass
    return fallback


# ---------------------------------------------------------------------------
# Room helpers & exclusion filter (EV, EPS, PS, AL, 階段室)
# ---------------------------------------------------------------------------

try:
    _uchr = unichr
except NameError:
    _uchr = chr


def normalize_room_text(text):
    """Convert full-width ASCII to half-width and uppercase; keep Japanese chars intact."""
    if not text:
        return u""
    text = _to_unicode(text)

    chars = []
    for ch in text:
        code = ord(ch)
        # Full-width ASCII '!' (0xFF01) .. '~' (0xFF5E) -> ASCII 0x21..0x7E
        if 0xFF01 <= code <= 0xFF5E:
            chars.append(_uchr(code - 0xFEE0))
        elif code == 0x3000:  # Ideographic space
            chars.append(u" ")
        else:
            chars.append(ch)
    return u"".join(chars).upper()


def _to_unicode(val):
    if val is None:
        return u""
    try:
        if isinstance(val, unicode):
            return val
        return val.decode("utf-8", "ignore")
    except NameError:
        return str(val)


def parse_excluded_keywords(text):
    """Parse comma / semicolon / Japanese-comma separated keywords."""
    raw = _to_unicode(text)
    if not raw.strip():
        return []
    parts = re.split(u"[,;、，\\r\\n]+", raw)
    result = []
    seen = set()
    for p in parts:
        kw = p.strip()
        if not kw:
            continue
        k_norm = normalize_room_text(kw)
        if k_norm not in seen:
            seen.add(k_norm)
            result.append(kw)
    return result


def is_room_name_excluded(room_name, keywords):
    """Check if room_name matches any excluded keyword.

    - Pure ASCII alphanumeric keywords (e.g. EV, EPS, PS, AL) use non-ASCII-letter
      boundaries so 'HALL' is NOT falsely matched by 'AL', while 'AL', 'AL1',
      'AL室', 'EVホール', '1F_PS', 'DS/PS', 'EPS-A' ARE matched.
    - Non-ASCII keywords (e.g. 階段室) use substring matching.
    Returns (bool_excluded, matched_keyword_or_None).
    """
    if not room_name or not keywords:
        return False, None

    name_norm = normalize_room_text(room_name)
    for kw in keywords:
        kw_norm = normalize_room_text(kw).strip()
        if not kw_norm:
            continue
        is_ascii_token = all(ord(c) < 128 and (c.isalnum() or c in u"_-") for c in kw_norm)
        if is_ascii_token:
            pattern = u"(?<![A-Z])" + re.escape(kw_norm) + u"(?![A-Z])"
            if re.search(pattern, name_norm):
                return True, kw
        else:
            if kw_norm in name_norm:
                return True, kw
    return False, None


def get_room_name(room):
    try:
        p = room.get_Parameter(BuiltInParameter.ROOM_NAME)
        if p and p.AsString():
            return _to_unicode(p.AsString())
    except Exception:
        pass
    return u""


def get_room_number(room):
    try:
        p = room.get_Parameter(BuiltInParameter.ROOM_NUMBER)
        if p and p.AsString():
            return _to_unicode(p.AsString())
    except Exception:
        pass
    return u""


def get_room_label(room):
    num = get_room_number(room)
    name = get_room_name(room)
    if num and name:
        return u"{} - {}".format(num, name)
    if name:
        return name
    if num:
        return u"Room {}".format(num)
    return u"Room ID {}".format(get_id_val(room.Id))


def is_usable_room(room):
    try:
        if room is None or room.Location is None:
            return False
        if room.LevelId is None or room.LevelId == ElementId.InvalidElementId:
            return False
        return float(room.Area) > 1e-6
    except Exception:
        return False


def extract_room_from_element(doc, elem):
    try:
        if elem is None or elem.Category is None:
            return None
        cat_val = get_id_val(elem.Category.Id)
        if cat_val == int(BuiltInCategory.OST_Rooms):
            return elem
        if cat_val == int(BuiltInCategory.OST_RoomTags):
            try:
                if isinstance(elem, Architecture.RoomTag) and elem.Room is not None:
                    return elem.Room
            except Exception:
                pass
            try:
                rm_id = getattr(elem, "TaggedRoomId", None)
                if rm_id and rm_id != ElementId.InvalidElementId:
                    return doc.GetElement(rm_id)
            except Exception:
                pass
    except Exception:
        return None
    return None


def get_active_level_id(doc, view):
    try:
        if view is not None and view.GenLevel is not None:
            return view.GenLevel.Id
    except Exception:
        pass
    return ElementId.InvalidElementId


def collect_rooms_for_view(doc, view, excluded_keywords, preselected_ids=None):
    """Collect usable rooms from preselection or all rooms on the active view's level.

    Works reliably even in CeilingPlan views (like 作業_1FL_天井) where the Rooms
    category is hidden in Visibility/Graphics.
    Returns (included_rooms, excluded_entries) where excluded_entries is [(room, kw)].
    """
    raw_rooms = []
    seen_ids = set()

    if preselected_ids:
        for eid in preselected_ids:
            elem = doc.GetElement(eid)
            rm = extract_room_from_element(doc, elem)
            if rm is not None and is_usable_room(rm):
                rid = get_id_val(rm.Id)
                if rid not in seen_ids:
                    seen_ids.add(rid)
                    raw_rooms.append(rm)

    if not raw_rooms:
        level_id = get_active_level_id(doc, view)
        collector = (
            FilteredElementCollector(doc)
            .OfCategory(BuiltInCategory.OST_Rooms)
            .WhereElementIsNotElementType()
        )
        for rm in collector:
            if not is_usable_room(rm):
                continue
            if level_id != ElementId.InvalidElementId and rm.LevelId != level_id:
                continue
            rid = get_id_val(rm.Id)
            if rid not in seen_ids:
                seen_ids.add(rid)
                raw_rooms.append(rm)

    raw_rooms.sort(key=lambda r: (get_room_number(r), get_room_name(r), get_id_val(r.Id)))

    included = []
    excluded = []
    for rm in raw_rooms:
        name = get_room_name(rm)
        is_ex, matched_kw = is_room_name_excluded(name, excluded_keywords)
        if is_ex:
            excluded.append((rm, matched_kw))
        else:
            included.append(rm)

    return included, excluded


def get_room_center_xy(room):
    try:
        loc = getattr(room, "Location", None)
        if isinstance(loc, LocationPoint) and loc.Point is not None:
            return (float(loc.Point.X), float(loc.Point.Y))
    except Exception:
        pass
    try:
        bb = room.get_BoundingBox(None)
        if bb is not None:
            return (0.5 * (bb.Min.X + bb.Max.X), 0.5 * (bb.Min.Y + bb.Max.Y))
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Pure 2D Geometry & Fast Planar Graph Engine
# ---------------------------------------------------------------------------

def _cross(ax, ay, bx, by):
    return ax * by - ay * bx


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


def _in_any_with_bbox(pt, polys, bboxes):
    x, y = pt
    for idx, bb in enumerate(bboxes):
        if x < bb[0] or x > bb[2] or y < bb[1] or y > bb[3]:
            continue
        if point_in_poly(pt, polys[idx]):
            return True
    return False


def poly_bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def cycle_area(pts):
    a = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        a += x1 * y2 - x2 * y1
    return 0.5 * a


def poly_centroid(pts):
    n = len(pts)
    if n == 0:
        return (0.0, 0.0)
    area2 = 0.0
    cx = 0.0
    cy = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        c = x1 * y2 - x2 * y1
        area2 += c
        cx += (x1 + x2) * c
        cy += (y1 + y2) * c
    if abs(area2) <= 1e-12:
        return (sum(p[0] for p in pts) / float(n), sum(p[1] for p in pts) / float(n))
    inv = 1.0 / (3.0 * area2)
    return (cx * inv, cy * inv)


def drop_collinear(pts, tol=1e-7):
    if len(pts) < 3:
        return list(pts)
    # First remove duplicate consecutive points
    cleaned = []
    for p in pts:
        if not cleaned or (abs(cleaned[-1][0] - p[0]) > 1e-7 or abs(cleaned[-1][1] - p[1]) > 1e-7):
            cleaned.append(p)
    if len(cleaned) > 1 and abs(cleaned[0][0] - cleaned[-1][0]) <= 1e-7 and abs(cleaned[0][1] - cleaned[-1][1]) <= 1e-7:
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
            lu = (ux * ux + uy * uy) ** 0.5
            lv = (vx * vx + vy * vy) ** 0.5
            if lu <= 1e-7 or lv <= 1e-7:
                changed = True
                continue
            # Check sin(angle) and forward direction
            sin_ang = abs(_cross(ux, uy, vx, vy)) / (lu * lv)
            dot = (ux * vx + uy * vy) / (lu * lv)
            if sin_ang <= tol and dot > 0.0:
                changed = True
                continue
            out.append((x1, y1))
        cleaned = out
    return cleaned


def _point_to_segment_dist(px, py, ax, ay, bx, by):
    dx = bx - ax
    dy = by - ay
    l2 = dx * dx + dy * dy
    if l2 <= 1e-18:
        return ((px - ax) ** 2 + (py - ay) ** 2) ** 0.5
    t = ((px - ax) * dx + (py - ay) * dy) / l2
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    return ((px - proj_x) ** 2 + (py - proj_y) ** 2) ** 0.5


def point_to_poly_edge_dist(pt, poly):
    px, py = pt
    best = 1e18
    n = len(poly)
    for i in range(n):
        a = poly[i]
        b = poly[(i + 1) % n]
        d = _point_to_segment_dist(px, py, a[0], a[1], b[0], b[1])
        if d < best:
            best = d
    return best


def poly_symmetric_max_dist_ft(poly_a, poly_b):
    """Symmetric Hausdorff-like distance between polygon boundaries (vertices + midpoints)."""
    if not poly_a or not poly_b:
        return 1e9
    max_d = 0.0
    for src, dst in ((poly_a, poly_b), (poly_b, poly_a)):
        n = len(src)
        for i in range(n):
            p0 = src[i]
            p1 = src[(i + 1) % n]
            d0 = point_to_poly_edge_dist(p0, dst)
            if d0 > max_d:
                max_d = d0
            mid = (0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]))
            dm = point_to_poly_edge_dist(mid, dst)
            if dm > max_d:
                max_d = dm
    return max_d


def loops_almost_equal(polys_a, polys_b, tol_mm=2.0):
    """Return True if two sets of 2D loops represent the same region within tol_mm."""
    clean_a = [drop_collinear(p) for p in polys_a if len(p) >= 3 and abs(cycle_area(p)) > 1e-6]
    clean_b = [drop_collinear(p) for p in polys_b if len(p) >= 3 and abs(cycle_area(p)) > 1e-6]
    if len(clean_a) != len(clean_b):
        return False
    if not clean_a:
        return True

    tol_ft = mm_to_feet(tol_mm)
    # Sort descending by area
    clean_a.sort(key=lambda p: -abs(cycle_area(p)))
    clean_b.sort(key=lambda p: -abs(cycle_area(p)))

    used_b = set()
    for pa in clean_a:
        area_a = abs(cycle_area(pa))
        matched = False
        for j, pb in enumerate(clean_b):
            if j in used_b:
                continue
            area_b = abs(cycle_area(pb))
            if abs(area_a - area_b) > max(0.05, 0.02 * max(area_a, area_b)):
                continue
            if poly_symmetric_max_dist_ft(pa, pb) <= tol_ft:
                used_b.add(j)
                matched = True
                break
        if not matched:
            return False
    return True


def _split_segments_fast(segs):
    """Split all segments at intersections using AABB pre-filtering."""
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
        meta.append((px, py, qx, qy, dx, dy, l2, l2 ** 0.5))

    eps_bb = 1e-5
    out = []
    for i in range(n):
        mi = meta[i]
        if mi is None:
            continue
        px, py, qx, qy, dx, dy, l2, L = mi
        ix0, iy0, ix1, iy1 = bboxes[i]
        ts = [0.0, 1.0]

        for j in range(n):
            if j == i:
                continue
            bbj = bboxes[j]
            if bbj is None:
                continue
            if ix1 < bbj[0] - eps_bb or bbj[2] < ix0 - eps_bb or iy1 < bbj[1] - eps_bb or bbj[3] < iy0 - eps_bb:
                continue
            rx, ry, sx, sy, ex, ey, _, E = meta[j]
            den = _cross(dx, dy, ex, ey)
            wx = rx - px
            wy = ry - py
            if abs(den) > 1e-12 * L * E:
                t = _cross(wx, wy, ex, ey) / den
                u = _cross(wx, wy, dx, dy) / den
                if -1e-7 <= t <= 1.0 + 1e-7 and -1e-7 <= u <= 1.0 + 1e-7:
                    if t < 0.0:
                        t = 0.0
                    elif t > 1.0:
                        t = 1.0
                    ts.append(t)
            elif abs(_cross(wx, wy, dx, dy)) <= 1e-7 * L:
                for vx, vy in ((rx, ry), (sx, sy)):
                    tv = ((vx - px) * dx + (vy - py) * dy) / l2
                    if 0.0 <= tv <= 1.0:
                        ts.append(tv)

        ts = sorted(set(round(t, 10) for t in ts))
        pts = [(px + t * dx, py + t * dy) for t in ts]
        for k in range(len(pts) - 1):
            out.append((pts[k], pts[k + 1]))
    return out


def _build_and_prune_graph(pieces):
    """Build planar graph and iteratively prune degree-1 dangling spurs."""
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

    edges = set()
    for a, b in pieces:
        u = nid(a)
        v = nid(b)
        if u != v:
            edges.add((u, v) if u < v else (v, u))

    adj_sets = [set() for _ in coords]
    for u, v in edges:
        adj_sets[u].add(v)
        adj_sets[v].add(u)

    # Prune dangling degree-1 vertices (e.g. open-ended separator lines)
    queue = [v for v in range(len(coords)) if len(adj_sets[v]) == 1]
    while queue:
        v = queue.pop()
        if len(adj_sets[v]) != 1:
            continue
        nb = next(iter(adj_sets[v]))
        adj_sets[v].clear()
        adj_sets[nb].discard(v)
        if len(adj_sets[nb]) == 1:
            queue.append(nb)

    adj = []
    for v in range(len(coords)):
        cx, cy = coords[v]
        nbs = list(adj_sets[v])
        nbs.sort(key=lambda w: math.atan2(coords[w][1] - cy, coords[w][0] - cx))
        adj.append(nbs)
    return coords, adj


def _trace_cycles(coords, adj):
    visited = set()
    cycles = []
    for u in range(len(coords)):
        for v in adj[u]:
            if (u, v) in visited:
                continue
            cyc = []
            a, b = u, v
            while (a, b) not in visited:
                visited.add((a, b))
                cyc.append(a)
                nb = adj[b]
                if not nb:
                    cyc = []
                    break
                idx = nb.index(a)
                c = nb[(idx - 1) % len(nb)]
                a, b = b, c
            if len(cyc) >= 3:
                cycles.append(cyc)
    return cycles


def _cycle_left_sample_point(coords, cyc):
    """Pick a reliable point just to the left of the longest edge of cyc."""
    best_len = -1.0
    best_pair = (cyc[0], cyc[1])
    n = len(cyc)
    for i in range(n):
        a = cyc[i]
        b = cyc[(i + 1) % n]
        ax, ay = coords[a]
        bx, by = coords[b]
        L = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
        if L > best_len:
            best_len = L
            best_pair = (a, b)
    ax, ay = coords[best_pair[0]]
    bx, by = coords[best_pair[1]]
    dx = bx - ax
    dy = by - ay
    L = max((dx * dx + dy * dy) ** 0.5, 1e-9)
    mx = 0.5 * (ax + bx)
    my = 0.5 * (ay + by)
    return (mx - dy / L * _EPS_SIDE, my + dx / L * _EPS_SIDE)


# ---------------------------------------------------------------------------
# Revit Element Footprint Extraction (Walls, Columns, Room Separation Lines)
# ---------------------------------------------------------------------------

def curveloop_to_xy(loop):
    pts = []
    for c in loop:
        try:
            if isinstance(c, Line):
                seq = [c.GetEndPoint(0), c.GetEndPoint(1)]
            else:
                seq = list(c.Tessellate())
        except Exception:
            seq = [c.GetEndPoint(0), c.GetEndPoint(1)]
        for p in seq:
            q = (float(p.X), float(p.Y))
            if not pts or abs(pts[-1][0] - q[0]) > 1e-7 or abs(pts[-1][1] - q[1]) > 1e-7:
                pts.append(q)
    if len(pts) > 1 and abs(pts[0][0] - pts[-1][0]) <= 1e-7 and abs(pts[0][1] - pts[-1][1]) <= 1e-7:
        pts.pop()
    return pts


def _extract_solids(geom_elem):
    solids = []
    if geom_elem is None:
        return solids
    for g in geom_elem:
        if isinstance(g, Solid):
            if g.Volume > 1e-9:
                solids.append(g)
        elif isinstance(g, GeometryInstance):
            try:
                inst_geom = g.GetInstanceGeometry()
                if inst_geom is not None:
                    solids.extend(_extract_solids(inst_geom))
            except Exception:
                pass
    return solids


def _horizontal_face_polys(solids, normal_sign=1):
    polys = []
    for s in solids:
        for f in s.Faces:
            if not isinstance(f, PlanarFace):
                continue
            nz = f.FaceNormal.Z
            if (normal_sign > 0 and nz < 0.999) or (normal_sign < 0 and nz > -0.999):
                continue
            best = None
            for lp in f.GetEdgesAsCurveLoops():
                pts = curveloop_to_xy(lp)
                if len(pts) >= 3:
                    a = abs(cycle_area(pts))
                    if best is None or a > best[0]:
                        best = (a, pts)
            if best is not None and best[0] > 1e-6:
                polys.append(best[1])
    return polys


def _location_footprint(wall, min_width_ft=0.0, extend_end_ft=0.0):
    polys = []
    loc = getattr(wall, "Location", None)
    if not isinstance(loc, LocationCurve) or loc.Curve is None:
        return polys
    try:
        w = float(wall.Width)
    except Exception:
        w = 0.0
    if w < min_width_ft:
        w = min_width_ft
    if w <= 1e-6:
        w = mm_to_feet(100.0)
    h = 0.5 * w
    try:
        pts = [loc.Curve.GetEndPoint(0), loc.Curve.GetEndPoint(1)] if isinstance(loc.Curve, Line) else list(loc.Curve.Tessellate())
    except Exception:
        return polys
    for i in range(len(pts) - 1):
        p = pts[i]
        q = pts[i + 1]
        dx = q.X - p.X
        dy = q.Y - p.Y
        L = (dx * dx + dy * dy) ** 0.5
        if L <= 1e-7:
            continue
        ux, uy = dx / L, dy / L
        nx = -uy * h
        ny = ux * h
        ex0 = extend_end_ft if i == 0 else 0.0
        ex1 = extend_end_ft if i == len(pts) - 2 else 0.0
        px = p.X - ux * ex0
        py = p.Y - uy * ex0
        qx = q.X + ux * ex1
        qy = q.Y + uy * ex1
        polys.append([
            (px + nx, py + ny),
            (qx + nx, qy + ny),
            (qx - nx, qy - ny),
            (px - nx, py - ny),
        ])
    return polys


def _straight_wall_solid_envelope(wall, solids):
    """Compute exact XY envelope of a straight wall from its solids so full-height
    openings/doors do not leave gaps while keeping exact LocationLine offset.
    """
    loc = getattr(wall, "Location", None)
    if not isinstance(loc, LocationCurve) or not isinstance(loc.Curve, Line):
        return None
    p0 = loc.Curve.GetEndPoint(0)
    p1 = loc.Curve.GetEndPoint(1)
    dx = p1.X - p0.X
    dy = p1.Y - p0.Y
    L = (dx * dx + dy * dy) ** 0.5
    if L <= 1e-6:
        return None
    ux, uy = dx / L, dy / L
    nx, ny = -uy, ux

    u_min = 1e18
    u_max = -1e18
    v_min = 1e18
    v_max = -1e18
    found = False
    for s in solids:
        for edge in s.Edges:
            try:
                pts = [edge.AsCurve().GetEndPoint(0), edge.AsCurve().GetEndPoint(1)]
            except Exception:
                continue
            for pt in pts:
                rx = pt.X - p0.X
                ry = pt.Y - p0.Y
                u = rx * ux + ry * uy
                v = rx * nx + ry * ny
                if u < u_min:
                    u_min = u
                if u > u_max:
                    u_max = u
                if v < v_min:
                    v_min = v
                if v > v_max:
                    v_max = v
                found = True
    if not found or (u_max - u_min) <= 1e-5 or (v_max - v_min) <= 1e-5:
        return None
    return [
        (p0.X + ux * u_min + nx * v_min, p0.Y + uy * u_min + ny * v_min),
        (p0.X + ux * u_max + nx * v_min, p0.Y + uy * u_max + ny * v_min),
        (p0.X + ux * u_max + nx * v_max, p0.Y + uy * u_max + ny * v_max),
        (p0.X + ux * u_min + nx * v_max, p0.Y + uy * u_min + ny * v_max),
    ]


def _top_polys_span_ratio(wall, top_polys):
    """Return ratio of covered span along straight wall LocationCurve by top_polys."""
    loc = getattr(wall, "Location", None)
    if not isinstance(loc, LocationCurve) or not isinstance(loc.Curve, Line):
        return 1.0
    p0 = loc.Curve.GetEndPoint(0)
    p1 = loc.Curve.GetEndPoint(1)
    dx = p1.X - p0.X
    dy = p1.Y - p0.Y
    L = (dx * dx + dy * dy) ** 0.5
    if L <= 1e-5:
        return 1.0
    ux, uy = dx / L, dy / L
    intervals = []
    for poly in top_polys:
        us = [(pt[0] - p0.X) * ux + (pt[1] - p0.Y) * uy for pt in poly]
        if us:
            a = max(0.0, min(us))
            b = min(L, max(us))
            if b > a:
                intervals.append((a, b))
    if not intervals:
        return 0.0
    intervals.sort()
    merged = [intervals[0]]
    for a, b in intervals[1:]:
        if a <= merged[-1][1] + 1e-4:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    covered = sum(b - a for a, b in merged)
    return covered / L


def wall_footprint_polys(wall):
    """Return (polys, used_geom_bool) for a Wall (Basic, Stacked, or Curtain)."""
    try:
        if wall.WallType is not None and wall.WallType.Kind == WallKind.Curtain:
            return _location_footprint(wall, min_width_ft=mm_to_feet(60.0), extend_end_ft=mm_to_feet(15.0)), False
    except Exception:
        pass

    solids = []
    try:
        opt = Options()
        opt.DetailLevel = ViewDetailLevel.Fine
        opt.ComputeReferences = False
        opt.IncludeNonVisibleObjects = False
        solids = _extract_solids(wall.get_Geometry(opt))
    except Exception:
        solids = []

    if solids:
        top_polys = _horizontal_face_polys(solids, normal_sign=1)
        if not top_polys:
            top_polys = _horizontal_face_polys(solids, normal_sign=-1)

        # If a straight wall has inserts/openings/embedded curtain walls that split or
        # cut short its top face, bridge using its solid envelope so doors/openings don't leak.
        if top_polys:
            need_bridge = len(top_polys) > 1 or _top_polys_span_ratio(wall, top_polys) < 0.96
            if need_bridge:
                try:
                    inserts = wall.FindInserts(True, True, True, True)
                    if inserts and inserts.Count > 0:
                        env = _straight_wall_solid_envelope(wall, solids)
                        if env is not None:
                            top_polys.append(env)
                except Exception:
                    pass
            return top_polys, True

        env = _straight_wall_solid_envelope(wall, solids)
        if env is not None:
            return [env], True

    return _location_footprint(wall), False


def column_footprint_polys(col):
    """Return XY footprint polygons for a Structural or Architectural Column."""
    solids = []
    try:
        opt = Options()
        opt.DetailLevel = ViewDetailLevel.Fine
        opt.ComputeReferences = False
        opt.IncludeNonVisibleObjects = False
        solids = _extract_solids(col.get_Geometry(opt))
    except Exception:
        solids = []

    if solids:
        polys = _horizontal_face_polys(solids, normal_sign=1)
        if not polys:
            polys = _horizontal_face_polys(solids, normal_sign=-1)
        if polys:
            return polys

    try:
        bb = col.get_BoundingBox(None)
        if bb is not None and (bb.Max.X - bb.Min.X) > 1e-4 and (bb.Max.Y - bb.Min.Y) > 1e-4:
            return [[
                (bb.Min.X, bb.Min.Y),
                (bb.Max.X, bb.Min.Y),
                (bb.Max.X, bb.Max.Y),
                (bb.Min.X, bb.Max.Y),
            ]]
    except Exception:
        pass
    return []


def separator_segments(doc, view):
    """Collect Room Separation Line XY segments on the active view's Level.

    In CeilingPlan views (e.g. 作業_1FL_天井), Room Separation Lines lie at Z=0
    (below the RCP cut plane), so FilteredElementCollector(doc, view.Id) returns 0.
    We therefore collect separators on the active Level (within +/- 500mm of Level
    elevation) that are not explicitly hidden in the view.
    """
    segs = []
    ext_ft = mm_to_feet(15.0)
    level_id = get_active_level_id(doc, view)
    level = doc.GetElement(level_id) if level_id != ElementId.InvalidElementId else None
    level_z = float(level.Elevation) if level is not None else None
    z_tol = mm_to_feet(500.0)

    try:
        if level_z is not None:
            collector = (
                FilteredElementCollector(doc)
                .OfCategory(BuiltInCategory.OST_RoomSeparationLines)
                .WhereElementIsNotElementType()
            )
        else:
            collector = (
                FilteredElementCollector(doc, view.Id)
                .OfCategory(BuiltInCategory.OST_RoomSeparationLines)
                .WhereElementIsNotElementType()
            )
    except Exception:
        return segs

    for elem in collector:
        try:
            if elem.IsHidden(view):
                continue
        except Exception:
            pass
        curve = getattr(elem, "GeometryCurve", None)
        if curve is None:
            loc = getattr(elem, "Location", None)
            curve = getattr(loc, "Curve", None) if loc is not None else None
        if curve is None:
            continue
        try:
            if level_z is not None:
                cz = float(curve.GetEndPoint(0).Z)
                if abs(cz - level_z) > z_tol:
                    continue
            if isinstance(curve, Line):
                p0 = curve.GetEndPoint(0)
                p1 = curve.GetEndPoint(1)
                dx = p1.X - p0.X
                dy = p1.Y - p0.Y
                L = (dx * dx + dy * dy) ** 0.5
                if L <= 1e-6:
                    continue
                ux, uy = dx / L, dy / L
                a = (p0.X - ux * ext_ft, p0.Y - uy * ext_ft)
                b = (p1.X + ux * ext_ft, p1.Y + uy * ext_ft)
                segs.append((a, b))
            else:
                pts = list(curve.Tessellate())
                for i in range(len(pts) - 1):
                    segs.append(((pts[i].X, pts[i].Y), (pts[i + 1].X, pts[i + 1].Y)))
        except Exception:
            continue
    return segs


# ---------------------------------------------------------------------------
# Cached View Planar Graph Context
# ---------------------------------------------------------------------------

class ViewBoundaryContext(object):
    """Pre-computes the planar face decomposition of visible obstacles in a view ONCE."""

    def __init__(self, doc, view, include_columns=True, include_separators=True):
        self.doc = doc
        self.view = view
        self.include_columns = include_columns
        self.include_separators = include_separators

        self.wall_count = 0
        self.wall_total = 0
        self.column_count = 0
        self.separator_count = 0

        self.solid_polys = []
        self.solid_bboxes = []
        self.free_pos_cycles = []  # (abs_area, bbox, pts)
        self.free_neg_cycles = []  # (abs_area, bbox, pts)

        self._build()

    def _build(self):
        segs = []

        # 1. Visible Walls
        for w in FilteredElementCollector(self.doc, self.view.Id).OfClass(Wall):
            self.wall_total += 1
            try:
                if w.IsHidden(self.view):
                    continue
            except Exception:
                pass
            self.wall_count += 1
            ps, _ = wall_footprint_polys(w)
            for p in ps:
                p_clean = drop_collinear(p)
                if len(p_clean) >= 3 and abs(cycle_area(p_clean)) > 1e-6:
                    self.solid_polys.append(p_clean)
                    self.solid_bboxes.append(poly_bbox(p_clean))

        # 2. Visible Columns
        if self.include_columns:
            for bic in (BuiltInCategory.OST_StructuralColumns, BuiltInCategory.OST_Columns):
                try:
                    cols = (
                        FilteredElementCollector(self.doc, self.view.Id)
                        .OfCategory(bic)
                        .WhereElementIsNotElementType()
                    )
                except Exception:
                    continue
                for col in cols:
                    try:
                        if col.IsHidden(self.view):
                            continue
                    except Exception:
                        pass
                    ps = column_footprint_polys(col)
                    if ps:
                        self.column_count += 1
                    for p in ps:
                        p_clean = drop_collinear(p)
                        if len(p_clean) >= 3 and abs(cycle_area(p_clean)) > 1e-6:
                            self.solid_polys.append(p_clean)
                            self.solid_bboxes.append(poly_bbox(p_clean))

        for p in self.solid_polys:
            n = len(p)
            for i in range(n):
                segs.append((p[i], p[(i + 1) % n]))

        # 3. Visible Room Separation Lines
        if self.include_separators:
            sep_segs = separator_segments(self.doc, self.view)
            self.separator_count = len(sep_segs)
            segs.extend(sep_segs)

        if not segs:
            return

        pieces = _split_segments_fast(segs)
        coords, adj = _build_and_prune_graph(pieces)
        cycles = _trace_cycles(coords, adj)

        for cyc in cycles:
            pts = [coords[i] for i in cyc]
            area = cycle_area(pts)
            if abs(area) < 1e-6:
                continue
            sample_pt = _cycle_left_sample_point(coords, cyc)
            if _in_any_with_bbox(sample_pt, self.solid_polys, self.solid_bboxes):
                continue
            pts_clean = drop_collinear(pts)
            if len(pts_clean) < 3:
                continue
            bb = poly_bbox(pts_clean)
            if area > 0.0:
                self.free_pos_cycles.append((abs(area), bb, pts_clean))
            else:
                self.free_neg_cycles.append((abs(area), bb, pts_clean))

        self.free_pos_cycles.sort(key=lambda item: item[0])

    def find_region_for_point(self, center_xy):
        """Return (outer_pts, [hole_pts, ...]) containing center_xy, or None."""
        if center_xy is None:
            return None
        if _in_any_with_bbox(center_xy, self.solid_polys, self.solid_bboxes):
            return None

        cx, cy = center_xy
        chosen_outer = None
        outer_area = 0.0
        outer_bb = None
        for area, bb, pts in self.free_pos_cycles:
            if cx < bb[0] or cx > bb[2] or cy < bb[1] or cy > bb[3]:
                continue
            if point_in_poly(center_xy, pts):
                chosen_outer = pts
                outer_area = area
                outer_bb = bb
                break

        if chosen_outer is None:
            return None

        holes = []
        for area, bb, pts in self.free_neg_cycles:
            if area >= outer_area:
                continue
            if bb[2] < outer_bb[0] or bb[0] > outer_bb[2] or bb[3] < outer_bb[1] or bb[1] > outer_bb[3]:
                continue
            if point_in_poly(pts[0], chosen_outer):
                holes.append(pts)

        return chosen_outer, holes


# ---------------------------------------------------------------------------
# Room Native Boundary Extraction (Finish / CoreBoundary / Center)
# ---------------------------------------------------------------------------

def _boundary_location_for_mode(mode):
    if mode == MODE_ROOM_CORE:
        return SpatialElementBoundaryLocation.CoreBoundary
    if mode == MODE_ROOM_CENTER:
        return SpatialElementBoundaryLocation.Center
    return SpatialElementBoundaryLocation.Finish


def get_room_native_loops(room, mode, z):
    """Extract (outer_pts, hole_pts_list, curveloops_list) using Revit SpatialElementBoundaryOptions."""
    opt = SpatialElementBoundaryOptions()
    opt.SpatialElementBoundaryLocation = _boundary_location_for_mode(mode)
    seg_loops = room.GetBoundarySegments(opt)
    if not seg_loops or seg_loops.Count == 0:
        return None

    min_len = mm_to_feet(2.0)
    poly_items = []
    for seg_list in seg_loops:
        pts = []
        for seg in seg_list:
            c = seg.GetCurve()
            if c is None or c.Length <= 1e-6:
                continue
            if isinstance(c, Line):
                seq = [c.GetEndPoint(0), c.GetEndPoint(1)]
            else:
                seq = list(c.Tessellate())
            for p in seq:
                q = (float(p.X), float(p.Y))
                if not pts or ((pts[-1][0] - q[0]) ** 2 + (pts[-1][1] - q[1]) ** 2) ** 0.5 > min_len:
                    pts.append(q)
        if len(pts) > 1 and ((pts[0][0] - pts[-1][0]) ** 2 + (pts[0][1] - pts[-1][1]) ** 2) ** 0.5 <= min_len:
            pts.pop()
        pts = drop_collinear(pts)
        if len(pts) >= 3:
            a = abs(cycle_area(pts))
            if a > 1e-5:
                poly_items.append((a, pts))

    if not poly_items:
        return None

    poly_items.sort(key=lambda x: -x[0])
    outer_pts = poly_items[0][1]
    if cycle_area(outer_pts) < 0:
        outer_pts = list(reversed(outer_pts))

    holes = []
    for _, hpts in poly_items[1:]:
        if cycle_area(hpts) > 0:
            hpts = list(reversed(hpts))
        holes.append(hpts)

    loops = xy_loops_to_revit_curveloops(outer_pts, holes, z)
    if loops is None:
        return None
    return outer_pts, holes, loops


def xy_to_curveloop(pts, z, min_len_ft=None):
    if min_len_ft is None:
        min_len_ft = mm_to_feet(2.0)
    pts = drop_collinear(pts)
    # Collapse edges shorter than Revit short-curve tolerance
    filtered = []
    for p in pts:
        if not filtered:
            filtered.append(p)
        else:
            d = ((p[0] - filtered[-1][0]) ** 2 + (p[1] - filtered[-1][1]) ** 2) ** 0.5
            if d >= min_len_ft:
                filtered.append(p)
    if len(filtered) >= 2:
        d_close = ((filtered[0][0] - filtered[-1][0]) ** 2 + (filtered[0][1] - filtered[-1][1]) ** 2) ** 0.5
        if d_close < min_len_ft:
            filtered.pop()
    if len(filtered) < 3:
        return None

    loop = CurveLoop()
    n = len(filtered)
    for i in range(n):
        a = filtered[i]
        b = filtered[(i + 1) % n]
        try:
            loop.Append(Line.CreateBound(XYZ(a[0], a[1], z), XYZ(b[0], b[1], z)))
        except Exception:
            return None
    if loop.NumberOfCurves() < 3 or loop.IsOpen():
        return None
    return loop


def xy_loops_to_revit_curveloops(outer_pts, hole_pts_list, z):
    outer_lp = xy_to_curveloop(outer_pts, z)
    if outer_lp is None:
        return None
    loops = List[CurveLoop]()
    loops.Add(outer_lp)
    for h in hole_pts_list:
        hl = xy_to_curveloop(h, z)
        if hl is not None:
            loops.Add(hl)
    return loops


# ---------------------------------------------------------------------------
# Unified Region Builder (with Deduplication for Merged Hidden-Wall Rooms)
# ---------------------------------------------------------------------------

class RoomRegion(object):
    """A single target Ceiling/Floor region (1 Room or multiple merged Rooms)."""

    def __init__(self, room, outer_pts, holes, curve_loops, level_id, z_elev, source_note):
        self.rooms = [room]
        self.outer_pts = outer_pts
        self.holes = holes
        self.curve_loops = curve_loops
        self.level_id = level_id
        self.z_elev = z_elev
        self.source_note = source_note
        self.area_sqft = abs(cycle_area(outer_pts)) - sum(abs(cycle_area(h)) for h in holes)
        self.area_m2 = self.area_sqft * _SQFT_TO_SQM
        self.centroid = poly_centroid(outer_pts)

    @property
    def primary_room(self):
        return self.rooms[0]

    @property
    def room_unique_ids(self):
        return sorted([_to_unicode(r.UniqueId) for r in self.rooms])

    @property
    def label(self):
        labels = [get_room_label(r) for r in self.rooms]
        return u" + ".join(labels)

    @property
    def all_polys(self):
        return [self.outer_pts] + list(self.holes)


def compute_room_regions(doc, view, rooms, mode=MODE_VISIBLE_WALLS,
                         include_columns=True, include_separators=True,
                         fallback_to_room_boundary=True):
    """Compute deduplicated target RoomRegion list for all input rooms.

    Returns (regions, failed_list) where failed_list is [(room, reason)].
    """
    ctx = None
    if mode == MODE_VISIBLE_WALLS:
        ctx = ViewBoundaryContext(
            doc, view,
            include_columns=include_columns,
            include_separators=include_separators,
        )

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
        src_note = mode

        if mode == MODE_VISIBLE_WALLS and ctx is not None:
            center_xy = get_room_center_xy(rm)
            res = ctx.find_region_for_point(center_xy)
            if res is not None:
                outer_pts, holes = res
                loops = xy_loops_to_revit_curveloops(outer_pts, holes, z)
                src_note = u"visible_walls"
            if loops is None and fallback_to_room_boundary:
                native = get_room_native_loops(rm, MODE_ROOM_FINISH, z)
                if native is not None:
                    outer_pts, holes, loops = native
                    src_note = u"fallback_room_finish"
        else:
            native = get_room_native_loops(rm, mode, z)
            if native is not None:
                outer_pts, holes, loops = native
                src_note = mode

        if loops is None or outer_pts is None:
            failed.append((rm, u"Không tìm được biên khép kín hợp lệ"))
            continue

        # Deduplicate merged regions (e.g. 2 rooms separated by a hidden wall)
        merged_into = None
        for existing in regions:
            if existing.level_id == level_id and loops_almost_equal(existing.all_polys, [outer_pts] + holes, tol_mm=5.0):
                merged_into = existing
                break

        if merged_into is not None:
            merged_into.rooms.append(rm)
        else:
            regions.append(RoomRegion(rm, outer_pts, holes, loops, level_id, z, src_note))

    return regions, failed
