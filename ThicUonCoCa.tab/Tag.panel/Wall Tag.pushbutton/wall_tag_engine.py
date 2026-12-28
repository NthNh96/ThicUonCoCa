# -*- coding: utf-8 -*-
"""Geometry, linked room boundary, wall face classification (Exterior/Interior),
and Wall Tag placement engine for Revit Link elements (Revit 2024 / pyRevit).
"""
from __future__ import division, print_function

import math

from Autodesk.Revit.DB import (
    BoundingBoxIntersectsFilter,
    BuiltInCategory,
    BuiltInParameter,
    ElementId,
    ElementTransformUtils,
    FailureProcessingResult,
    FailureSeverity,
    FamilySymbol,
    FilteredElementCollector,
    GeometryInstance,
    HostObjectUtils,
    IFailuresPreprocessor,
    IndependentTag,
    LeaderEndCondition,
    Level,
    Line,
    LocationCurve,
    LocationPoint,
    Options,
    Outline,
    PlanViewPlane,
    PlanViewRange,
    PlanarFace,
    Reference,
    RevitLinkInstance,
    ShellLayerType,
    Solid,
    SpatialElementBoundaryLocation,
    SpatialElementBoundaryOptions,
    TagOrientation,
    Transform,
    ViewDetailLevel,
    ViewPlan,
    ViewType,
    Wall,
    WallKind,
    XYZ,
)


MM_TO_FEET = 1.0 / 304.8
FEET_TO_MM = 304.8
_SNAP = 1e5
_EPS_SIDE = 1e-4

ORIENT_AUTO = u"auto"
ORIENT_HORIZONTAL = u"horizontal"


# ============================================================================
# BASIC HELPERS
# ============================================================================
def get_id_val(elem_id):
    if elem_id is None:
        return -1
    val = getattr(elem_id, "Value", None)
    if val is not None:
        return int(val)
    try:
        return int(elem_id.IntegerValue)
    except Exception:
        return -1


def is_invalid_id(elem_id):
    return elem_id is None or elem_id == ElementId.InvalidElementId or get_id_val(elem_id) == -1


def to_unicode(val):
    if val is None:
        return u""
    try:
        if isinstance(val, unicode):
            return val
        return val.decode("utf-8", "ignore")
    except NameError:
        return str(val)


def mm_to_feet(mm_val):
    return float(mm_val) * MM_TO_FEET


def feet_to_mm(ft_val):
    return float(ft_val) * FEET_TO_MM


def clamp(val, lo, hi):
    if lo > hi:
        return 0.5 * (lo + hi)
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


def _cross(ax, ay, bx, by):
    return ax * by - ay * bx


def _norm_xy(x, y):
    L = math.hypot(x, y)
    if L <= 1e-12:
        return (0.0, 0.0, 0.0)
    return (x / L, y / L, L)


class TagWarningSwallower(IFailuresPreprocessor):
    def PreprocessFailures(self, failures_accessor):
        try:
            for fmsg in failures_accessor.GetFailureMessages():
                if fmsg.GetSeverity() == FailureSeverity.Warning:
                    failures_accessor.DeleteWarning(fmsg)
        except Exception:
            pass
        return FailureProcessingResult.Continue


# ============================================================================
# VIEW PLAN COORDINATE & RANGE CONTEXT
# ============================================================================
def _get_sorted_levels(doc):
    levels = (
        FilteredElementCollector(doc)
        .OfClass(Level)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    return sorted(levels, key=lambda lv: lv.Elevation)


def _resolve_plan_plane_z(doc, view_plan, view_range, plane, sorted_levels):
    try:
        lvl_id = view_range.GetLevelId(plane)
        offset = view_range.GetOffset(plane)
    except Exception:
        return None

    if lvl_id == PlanViewRange.Unlimited:
        return None

    gen_level = None
    try:
        gen_level = view_plan.GenLevel
    except Exception:
        gen_level = None

    if lvl_id == PlanViewRange.Current or is_invalid_id(lvl_id):
        return (gen_level.Elevation + offset) if gen_level is not None else None

    if lvl_id == PlanViewRange.LevelAbove:
        if gen_level is not None:
            for lv in sorted_levels:
                if lv.Elevation > gen_level.Elevation + 1e-4:
                    return lv.Elevation + offset
        return None

    if lvl_id == PlanViewRange.LevelBelow:
        if gen_level is not None:
            for lv in reversed(sorted_levels):
                if lv.Elevation < gen_level.Elevation - 1e-4:
                    return lv.Elevation + offset
        return None

    lvl = doc.GetElement(lvl_id)
    if isinstance(lvl, Level):
        return lvl.Elevation + offset
    if gen_level is not None:
        return gen_level.Elevation + offset
    return None


class ViewPlanContext(object):
    def __init__(self, doc, view):
        self.doc = doc
        self.view = view
        self.is_rcp = (view.ViewType == ViewType.CeilingPlan)
        self.scale = float(max(getattr(view, "Scale", 100) or 100, 1))

        r_vec = view.RightDirection
        u_vec = view.UpDirection
        self.R = XYZ(r_vec.X, r_vec.Y, 0.0).Normalize() if r_vec and math.hypot(r_vec.X, r_vec.Y) > 1e-6 else XYZ(1.0, 0.0, 0.0)
        self.U = XYZ(u_vec.X, u_vec.Y, 0.0).Normalize() if u_vec and math.hypot(u_vec.X, u_vec.Y) > 1e-6 else XYZ(0.0, 1.0, 0.0)

        sorted_levels = _get_sorted_levels(doc)
        gen_level = None
        try:
            gen_level = view.GenLevel
        except Exception:
            gen_level = None
        self.gen_z = float(gen_level.Elevation) if gen_level is not None else 0.0

        vr = None
        try:
            vr = view.GetViewRange()
        except Exception:
            vr = None

        cut_z = _resolve_plan_plane_z(doc, view, vr, PlanViewPlane.CutPlane, sorted_levels) if vr else None
        top_z = _resolve_plan_plane_z(doc, view, vr, PlanViewPlane.TopClipPlane, sorted_levels) if vr else None
        bot_z = _resolve_plan_plane_z(doc, view, vr, PlanViewPlane.BottomClipPlane, sorted_levels) if vr else None
        dep_z = _resolve_plan_plane_z(doc, view, vr, PlanViewPlane.ViewDepthPlane, sorted_levels) if vr else None

        if cut_z is None:
            cut_z = self.gen_z + (7.5 if self.is_rcp else 4.0)

        self.cut_z = float(cut_z)
        self.top_z = float(top_z) if top_z is not None else (self.cut_z + 10.0)
        low_vals = [v for v in (bot_z, dep_z) if v is not None]
        self.bot_z = float(min(low_vals)) if low_vals else self.gen_z

        # Active Z window for collecting walls in this plan view
        if self.is_rcp:
            self.z_min_filter = self.cut_z - 0.1
            self.z_max_filter = max(self.top_z, self.cut_z + 3.0) + 0.1
        else:
            self.z_min_filter = min(self.bot_z, self.gen_z) - 0.1
            self.z_max_filter = self.cut_z + 0.1

        self.crop_xy_bbox = self._compute_crop_xy_bbox()

    def _compute_crop_xy_bbox(self):
        try:
            if not self.view.CropBoxActive:
                return None
            cb = self.view.CropBox
            if cb is None or cb.Min is None or cb.Max is None:
                return None
            xs, ys = [], []
            for x in (cb.Min.X, cb.Max.X):
                for y in (cb.Min.Y, cb.Max.Y):
                    p = cb.Transform.OfPoint(XYZ(x, y, 0.0))
                    xs.append(p.X)
                    ys.append(p.Y)
            return (min(xs), min(ys), max(xs), max(ys))
        except Exception:
            return None

    def paper_mm_to_ft(self, mm_val):
        return (float(mm_val) * MM_TO_FEET) * self.scale

    def xy_to_uv(self, x, y):
        return (x * self.R.X + y * self.R.Y, x * self.U.X + y * self.U.Y)

    def vec_to_uv(self, vx, vy):
        return (vx * self.R.X + vy * self.R.Y, vx * self.U.X + vy * self.U.Y)

    def pt_to_uv(self, pt):
        return self.xy_to_uv(pt.X, pt.Y)

    def uv_to_xyz(self, u, v, z=None):
        zv = self.cut_z if z is None else z
        return XYZ(
            u * self.R.X + v * self.U.X,
            u * self.R.Y + v * self.U.Y,
            zv,
        )

    def wall_z_visible(self, z0, z1):
        """Return True if a wall spanning [z0, z1] is cut/visible in this Plan View."""
        if self.is_rcp:
            # Must extend up into or through the RCP range above cut_z
            return z1 >= self.cut_z + 0.05 and z0 <= self.top_z + 0.05
        # FloorPlan: wall base must be at/below cut_z and wall top must rise meaningfully above floor/bottom
        floor_min_top = max(self.bot_z, self.gen_z) + mm_to_feet(50.0)
        return z0 <= self.cut_z + 0.05 and z1 >= floor_min_top


# ============================================================================
# 2D POLYGON & PLANAR GRAPH ENGINE (VISIBLE ROOM INTERIOR DETECTION)
# ============================================================================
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


def bbox_overlap(a, b, pad=0.0):
    return not (
        a[2] + pad < b[0]
        or b[2] + pad < a[0]
        or a[3] + pad < b[1]
        or b[3] + pad < a[1]
    )


def cycle_area(pts):
    a = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        a += x1 * y2 - x2 * y1
    return 0.5 * a


def drop_collinear(pts, tol=1e-7):
    if len(pts) < 3:
        return list(pts)
    cleaned = []
    for p in pts:
        if not cleaned or abs(cleaned[-1][0] - p[0]) > 1e-7 or abs(cleaned[-1][1] - p[1]) > 1e-7:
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
            lu = math.hypot(ux, uy)
            lv = math.hypot(vx, vy)
            if lu <= 1e-7 or lv <= 1e-7:
                changed = True
                continue
            sin_ang = abs(_cross(ux, uy, vx, vy)) / (lu * lv)
            dot = (ux * vx + uy * vy) / (lu * lv)
            if sin_ang <= tol and dot > 0.0:
                changed = True
                continue
            out.append((x1, y1))
        cleaned = out
    return cleaned


def _split_segments_fast(segs):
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
    best_len = -1.0
    best_pair = (cyc[0], cyc[1])
    n = len(cyc)
    for i in range(n):
        a = cyc[i]
        b = cyc[(i + 1) % n]
        ax, ay = coords[a]
        bx, by = coords[b]
        L = math.hypot(bx - ax, by - ay)
        if L > best_len:
            best_len = L
            best_pair = (a, b)
    ax, ay = coords[best_pair[0]]
    bx, by = coords[best_pair[1]]
    dx = bx - ax
    dy = by - ay
    L = max(math.hypot(dx, dy), 1e-9)
    mx = 0.5 * (ax + bx)
    my = 0.5 * (ay + by)
    return (mx - dy / L * _EPS_SIDE, my + dx / L * _EPS_SIDE)


def ray_hit_distance_to_polys(origin, direction, polys, max_dist=100.0):
    """Distance from origin along unit direction to the closest edge of polys."""
    ox, oy = origin
    dx, dy = direction
    best = max_dist
    for poly in polys:
        n = len(poly)
        for i in range(n):
            ax, ay = poly[i]
            bx, by = poly[(i + 1) % n]
            ex = bx - ax
            ey = by - ay
            den = _cross(dx, dy, ex, ey)
            if abs(den) <= 1e-12:
                continue
            wx = ax - ox
            wy = ay - oy
            t = _cross(wx, wy, ex, ey) / den
            u = _cross(wx, wy, dx, dy) / den
            if t > 1e-4 and -1e-6 <= u <= 1.0 + 1e-6:
                if t < best:
                    best = t
    return best


# ============================================================================
# REVIT LINK EXTRACTION & FOOTPRINT GEOMETRY
# ============================================================================
def get_loaded_links_in_view(doc, view):
    """Return list of (link_inst, link_doc, transform, inv_transform) visible in active view."""
    links = []
    seen = set()
    for li in FilteredElementCollector(doc, view.Id).OfClass(RevitLinkInstance):
        lid = get_id_val(li.Id)
        if lid in seen:
            continue
        try:
            ldoc = li.GetLinkDocument()
        except Exception:
            ldoc = None
        if ldoc is None:
            continue
        try:
            tf = li.GetTotalTransform()
        except Exception:
            try:
                tf = li.GetTransform()
            except Exception:
                tf = Transform.Identity
        seen.add(lid)
        links.append((li, ldoc, tf, tf.Inverse))
    return links


def get_wall_sources_in_view(doc, view, include_host=True, include_links=True):
    """Return list of (link_inst_or_None, src_doc, transform, inv_transform) for Host and loaded Links."""
    sources = []
    if include_host:
        sources.append((None, doc, Transform.Identity, Transform.Identity))
    if include_links:
        sources.extend(get_loaded_links_in_view(doc, view))
    return sources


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


def _curveloop_to_xy_transformed(loop, tf):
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
            ph = tf.OfPoint(p) if (tf is not None and not tf.IsIdentity) else p
            q = (float(ph.X), float(ph.Y))
            if not pts or abs(pts[-1][0] - q[0]) > 1e-7 or abs(pts[-1][1] - q[1]) > 1e-7:
                pts.append(q)
    if len(pts) > 1 and abs(pts[0][0] - pts[-1][0]) <= 1e-7 and abs(pts[0][1] - pts[-1][1]) <= 1e-7:
        pts.pop()
    return pts


def _horizontal_face_polys(solids, tf, normal_sign=1):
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
                pts = _curveloop_to_xy_transformed(lp, tf)
                if len(pts) >= 3:
                    a = abs(cycle_area(pts))
                    if best is None or a > best[0]:
                        best = (a, pts)
            if best is not None and best[0] > 1e-6:
                polys.append(best[1])
    return polys


def _location_footprint_host(wall, tf, min_width_ft=0.0, extend_end_ft=0.0):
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
        raw_pts = [loc.Curve.GetEndPoint(0), loc.Curve.GetEndPoint(1)] if isinstance(loc.Curve, Line) else list(loc.Curve.Tessellate())
    except Exception:
        return polys
    pts = [tf.OfPoint(p) if (tf is not None and not tf.IsIdentity) else p for p in raw_pts]
    for i in range(len(pts) - 1):
        p = pts[i]
        q = pts[i + 1]
        dx = q.X - p.X
        dy = q.Y - p.Y
        L = math.hypot(dx, dy)
        if L <= 1e-7:
            continue
        ux, uy = dx / L, dy / L
        nx, ny = -uy * h, ux * h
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


def _straight_wall_solid_envelope_host(wall, solids, tf):
    loc = getattr(wall, "Location", None)
    if not isinstance(loc, LocationCurve) or not isinstance(loc.Curve, Line):
        return None
    p0 = tf.OfPoint(loc.Curve.GetEndPoint(0))
    p1 = tf.OfPoint(loc.Curve.GetEndPoint(1))
    dx = p1.X - p0.X
    dy = p1.Y - p0.Y
    L = math.hypot(dx, dy)
    if L <= 1e-6:
        return None
    ux, uy = dx / L, dy / L
    nx, ny = -uy, ux

    u_min, u_max = 1e18, -1e18
    v_min, v_max = 1e18, -1e18
    found = False
    for s in solids:
        for edge in s.Edges:
            try:
                c = edge.AsCurve()
                pts = [tf.OfPoint(c.GetEndPoint(0)), tf.OfPoint(c.GetEndPoint(1))]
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


def _top_polys_span_ratio_host(p0, tx, ty, L, top_polys):
    if L <= 1e-5:
        return 1.0
    intervals = []
    for poly in top_polys:
        us = [(pt[0] - p0[0]) * tx + (pt[1] - p0[1]) * ty for pt in poly]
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
    return sum(b - a for a, b in merged) / L


def _extract_wall_side_face_offset(wall, tf, p0_xy, ext_xy, shell_type):
    """Exact signed offset of wall's Exterior or Interior face along ext_xy from p0_xy."""
    try:
        refs = HostObjectUtils.GetSideFaces(wall, shell_type)
    except Exception:
        return None
    if not refs:
        return None
    ds = []
    for r in refs:
        try:
            f = wall.GetGeometryObjectFromReference(r)
            if isinstance(f, PlanarFace):
                org_h = tf.OfPoint(f.Origin)
                d = (org_h.X - p0_xy[0]) * ext_xy[0] + (org_h.Y - p0_xy[1]) * ext_xy[1]
                ds.append(d)
        except Exception:
            continue
    if not ds:
        return None
    return max(ds) if shell_type == ShellLayerType.Exterior else min(ds)


def _extract_insert_intervals_u(wall, ldoc, tf, p0_xy, tx, ty):
    """Return sorted [(u0, u1), ...] along wall for doors/windows/openings inserted in wall."""
    intervals = []
    try:
        ins_ids = wall.FindInserts(True, True, True, True)
    except Exception:
        ins_ids = None
    if not ins_ids:
        return intervals

    for iid in ins_ids:
        try:
            el = ldoc.GetElement(iid)
            if el is None:
                continue
            bb = el.get_BoundingBox(None)
            if bb is None or bb.Min is None or bb.Max is None:
                continue
            bt = bb.Transform if bb.Transform is not None else Transform.Identity
            us = []
            for x in (bb.Min.X, bb.Max.X):
                for y in (bb.Min.Y, bb.Max.Y):
                    ph = tf.OfPoint(bt.OfPoint(XYZ(x, y, 0.5 * (bb.Min.Z + bb.Max.Z))))
                    us.append((ph.X - p0_xy[0]) * tx + (ph.Y - p0_xy[1]) * ty)
            if us:
                a, b = min(us), max(us)
                if b > a + 0.05:
                    intervals.append((a, b))
        except Exception:
            continue
    if not intervals:
        return []
    intervals.sort()
    merged = [intervals[0]]
    for a, b in intervals[1:]:
        if a <= merged[-1][1] + 0.05:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


# ============================================================================
# LINKED WALL REPRESENTATION
# ============================================================================
class LinkedWallInfo(object):
    """Cached host-space geometry and Exterior/Interior classification for a Host or Linked Wall."""

    def __init__(self, link_inst, ldoc, tf, inv_tf, wall, geom_opt):
        self.link_inst = link_inst
        self.is_linked = (link_inst is not None)
        self.ldoc = ldoc
        self.tf = tf
        self.inv_tf = inv_tf
        self.wall = wall
        self.link_id_val = get_id_val(link_inst.Id) if self.is_linked else 0
        self.wall_id_val = get_id_val(wall.Id)
        self.key = (self.link_id_val, self.wall_id_val)

        self.is_curtain = False
        try:
            if wall.WallType is not None and wall.WallType.Kind == WallKind.Curtain:
                self.is_curtain = True
        except Exception:
            pass

        self.valid = False
        self.is_straight = False
        self.p0 = (0.0, 0.0)
        self.p1 = (0.0, 0.0)
        self.length = 0.0
        self.tx = 1.0
        self.ty = 0.0
        self.ex = 0.0
        self.ey = 1.0
        self.d_ext = 0.0
        self.d_int = 0.0
        self.d_mid = 0.0
        self.u_min = 0.0
        self.u_max = 0.0
        self.width = 0.0
        self.polys = []
        self.poly_bboxes = []
        self.bbox = None
        self.curve_pts_host = []
        self._insert_intervals_u = None

        self._build(geom_opt)

    def _build(self, geom_opt):
        loc = getattr(self.wall, "Location", None)
        if not isinstance(loc, LocationCurve) or loc.Curve is None:
            return
        curve = loc.Curve

        try:
            self.width = float(self.wall.Width)
        except Exception:
            self.width = mm_to_feet(100.0)
        if self.width <= 1e-5:
            self.width = mm_to_feet(100.0)

        # Build XY footprint polygons in host coordinates
        solids = []
        if self.is_curtain:
            raw_polys = _location_footprint_host(
                self.wall, self.tf, min_width_ft=mm_to_feet(60.0), extend_end_ft=mm_to_feet(15.0)
            )
        else:
            try:
                solids = _extract_solids(self.wall.get_Geometry(geom_opt))
            except Exception:
                solids = []

            raw_polys = []
            if solids:
                top_polys = _horizontal_face_polys(solids, self.tf, normal_sign=1)
                if not top_polys:
                    top_polys = _horizontal_face_polys(solids, self.tf, normal_sign=-1)
                if top_polys:
                    raw_polys = list(top_polys)
                else:
                    env = _straight_wall_solid_envelope_host(self.wall, solids, self.tf)
                    if env is not None:
                        raw_polys = [env]
            if not raw_polys:
                raw_polys = _location_footprint_host(self.wall, self.tf)

        if isinstance(curve, Line):
            self.is_straight = True
            hp0 = self.tf.OfPoint(curve.GetEndPoint(0))
            hp1 = self.tf.OfPoint(curve.GetEndPoint(1))
            self.p0 = (float(hp0.X), float(hp0.Y))
            self.p1 = (float(hp1.X), float(hp1.Y))
            tx, ty, L = _norm_xy(self.p1[0] - self.p0[0], self.p1[1] - self.p0[1])
            if L <= 1e-5:
                return
            self.tx, self.ty, self.length = tx, ty, L

            # Exterior normal in host XY from wall.Orientation (already reflects Flipped & Transform!)
            ori_h = self.tf.OfVector(self.wall.Orientation)
            ex, ey, eL = _norm_xy(ori_h.X, ori_h.Y)
            if eL <= 1e-6:
                ex, ey = -ty, tx
            self.ex, self.ey = ex, ey

            # Bridge doors/openings on straight walls just like boundary_engine.py
            if not self.is_curtain and solids and raw_polys:
                need_bridge = len(raw_polys) > 1 or _top_polys_span_ratio_host(self.p0, tx, ty, L, raw_polys) < 0.96
                if need_bridge:
                    try:
                        ins = self.wall.FindInserts(True, True, True, True)
                        if ins and ins.Count > 0:
                            env = _straight_wall_solid_envelope_host(self.wall, solids, self.tf)
                            if env is not None:
                                raw_polys.append(env)
                    except Exception:
                        pass

            # Clean footprint polygons
            for p in raw_polys:
                pc = drop_collinear(p)
                if len(pc) >= 3 and abs(cycle_area(pc)) > 1e-6:
                    self.polys.append(pc)
                    self.poly_bboxes.append(poly_bbox(pc))

            if not self.polys:
                return

            # Compute longitudinal span [u_min, u_max] and fallback face offsets from footprint
            us, ds = [], []
            for p in self.polys:
                for vx, vy in p:
                    rx = vx - self.p0[0]
                    ry = vy - self.p0[1]
                    us.append(rx * tx + ry * ty)
                    ds.append(rx * ex + ry * ey)

            self.u_min = min(us)
            self.u_max = max(us)
            foot_d_ext = max(ds)
            foot_d_int = min(ds)

            # Query Revit's exact Exterior & Interior side faces (immune to LocationLine offset!)
            face_d_ext = _extract_wall_side_face_offset(self.wall, self.tf, self.p0, (ex, ey), ShellLayerType.Exterior)
            face_d_int = _extract_wall_side_face_offset(self.wall, self.tf, self.p0, (ex, ey), ShellLayerType.Interior)

            if face_d_ext is not None and face_d_int is not None:
                if face_d_ext < face_d_int - 1e-4:
                    # Orientation vector was somehow opposite to Revit's own side faces -> align to side faces
                    self.ex, self.ey = -self.ex, -self.ey
                    self.d_ext = -face_d_ext
                    self.d_int = -face_d_int
                else:
                    self.d_ext = face_d_ext
                    self.d_int = face_d_int
            else:
                self.d_ext = foot_d_ext
                self.d_int = foot_d_int

            if self.d_ext < self.d_int:
                self.d_ext, self.d_int = self.d_int, self.d_ext
            if self.d_ext - self.d_int < 1e-5:
                self.d_ext = 0.5 * self.width
                self.d_int = -0.5 * self.width
            self.d_mid = 0.5 * (self.d_ext + self.d_int)
        else:
            # Curved wall
            self.is_straight = False
            try:
                tpts = list(curve.Tessellate())
                self.curve_pts_host = [(float(self.tf.OfPoint(p).X), float(self.tf.OfPoint(p).Y)) for p in tpts]
            except Exception:
                self.curve_pts_host = []

            for p in raw_polys:
                pc = drop_collinear(p)
                if len(pc) >= 3 and abs(cycle_area(pc)) > 1e-6:
                    self.polys.append(pc)
                    self.poly_bboxes.append(poly_bbox(pc))

            if not self.polys or len(self.curve_pts_host) < 2:
                return
            self.length = float(curve.Length)

        xs = [bb[0] for bb in self.poly_bboxes] + [bb[2] for bb in self.poly_bboxes]
        ys = [bb[1] for bb in self.poly_bboxes] + [bb[3] for bb in self.poly_bboxes]
        self.bbox = (min(xs), min(ys), max(xs), max(ys))
        self.valid = True

    def get_insert_intervals_u(self):
        if not self.is_straight:
            return []
        if self._insert_intervals_u is None:
            self._insert_intervals_u = _extract_insert_intervals_u(
                self.wall, self.ldoc, self.tf, self.p0, self.tx, self.ty
            )
        return self._insert_intervals_u

    def point_in_footprint(self, pt_xy):
        return _in_any_with_bbox(pt_xy, self.polys, self.poly_bboxes)

    def face_point_xy(self, u_val, is_exterior):
        d = self.d_ext if is_exterior else self.d_int
        return (
            self.p0[0] + self.tx * u_val + self.ex * d,
            self.p0[1] + self.ty * u_val + self.ey * d,
        )

    def side_normal_xy(self, is_exterior):
        return (self.ex, self.ey) if is_exterior else (-self.ex, -self.ey)

    def classify_point_side(self, pt_xy, cut_z=0.0):
        """Return (is_exterior, face_pt_xy, normal_xy, tangent_xy, dist_to_face, in_span)."""
        px, py = pt_xy
        if self.is_straight:
            rx = px - self.p0[0]
            ry = py - self.p0[1]
            u = rx * self.tx + ry * self.ty
            d = rx * self.ex + ry * self.ey
            is_ext = (d >= self.d_mid)
            u_clamped = clamp(u, self.u_min, self.u_max)
            in_span = (self.u_min - 1e-4 <= u <= self.u_max + 1e-4)

            face_d = self.d_ext if is_ext else self.d_int
            perp_out = (d - face_d) if is_ext else (face_d - d)
            perp_dist = max(0.0, perp_out)
            along_over = abs(u - u_clamped)
            dist = math.hypot(perp_dist, along_over)

            face_pt = self.face_point_xy(u_clamped, is_ext)
            n_xy = self.side_normal_xy(is_ext)
            return is_ext, face_pt, n_xy, (self.tx, self.ty), dist, in_span

        # Curved wall: project point onto LocationCurve in link space
        loc = self.wall.Location
        curve = loc.Curve
        pt_link = self.inv_tf.OfPoint(XYZ(px, py, cut_z))
        # Match Z to curve's plane
        c_z = curve.GetEndPoint(0).Z
        pt_link_z = XYZ(pt_link.X, pt_link.Y, c_z)
        proj = curve.Project(pt_link_z)
        if proj is None:
            return None
        cp_link = proj.XYZPoint
        cp_host = self.tf.OfPoint(cp_link)
        param = proj.Parameter

        # Tangent in host XY
        deriv = curve.ComputeDerivatives(param, False)
        tan_h = self.tf.OfVector(deriv.BasisX)
        tx, ty, _ = _norm_xy(tan_h.X, tan_h.Y)
        if tx == 0.0 and ty == 0.0:
            tx, ty = 1.0, 0.0

        # Determine exterior vs interior using HostObjectUtils side faces first
        is_ext = None
        ext_dist = None
        int_dist = None
        for shell_t in (ShellLayerType.Exterior, ShellLayerType.Interior):
            try:
                refs = HostObjectUtils.GetSideFaces(self.wall, shell_t)
                best_fd = None
                for r in refs:
                    f = self.wall.GetGeometryObjectFromReference(r)
                    pr = f.Project(pt_link_z)
                    if pr is not None:
                        if best_fd is None or pr.Distance < best_fd:
                            best_fd = pr.Distance
                if shell_t == ShellLayerType.Exterior:
                    ext_dist = best_fd
                else:
                    int_dist = best_fd
            except Exception:
                pass

        if ext_dist is not None and int_dist is not None:
            is_ext = (ext_dist <= int_dist)
            dist = ext_dist if is_ext else int_dist
        else:
            # Fallback: left of curve tangent is Exterior unless wall.Flipped
            # Compute in link space then transform
            t_link = deriv.BasisX
            tlx, tly, _ = _norm_xy(t_link.X, t_link.Y)
            ext_link = XYZ(-tly, tlx, 0.0)
            try:
                if self.wall.Flipped:
                    ext_link = ext_link.Negate()
            except Exception:
                pass
            ext_h = self.tf.OfVector(ext_link)
            ex, ey, _ = _norm_xy(ext_h.X, ext_h.Y)
            dot_s = (px - cp_host.X) * ex + (py - cp_host.Y) * ey
            is_ext = (dot_s >= 0.0)
            dist = max(0.0, math.hypot(px - cp_host.X, py - cp_host.Y) - 0.5 * self.width)

        # Outward normal from curve toward click point
        nx, ny, nL = _norm_xy(px - cp_host.X, py - cp_host.Y)
        if nL <= 1e-6:
            nx, ny = -ty, tx
        face_pt = (cp_host.X + nx * 0.5 * self.width, cp_host.Y + ny * 0.5 * self.width)
        return is_ext, face_pt, (nx, ny), (tx, ty), dist, True


# ============================================================================
# COLLECT VISIBLE LINKED WALLS / COLUMNS / SEPARATORS
# ============================================================================
def _make_link_outline(inv_tf, xy_bbox, z_min, z_max):
    if xy_bbox is None:
        return None
    x0, y0, x1, y1 = xy_bbox
    pts = []
    for x in (x0, x1):
        for y in (y0, y1):
            for z in (z_min, z_max):
                pts.append(inv_tf.OfPoint(XYZ(x, y, z)))
    return Outline(
        XYZ(min(p.X for p in pts) - 0.1, min(p.Y for p in pts) - 0.1, min(p.Z for p in pts) - 0.1),
        XYZ(max(p.X for p in pts) + 0.1, max(p.Y for p in pts) + 0.1, max(p.Z for p in pts) + 0.1),
    )


def _is_demolished_wall(wall):
    try:
        p = wall.get_Parameter(BuiltInParameter.PHASE_DEMOLISHED)
        if p is not None and not is_invalid_id(p.AsElementId()):
            return True
    except Exception:
        pass
    return False


def collect_visible_linked_walls(view_ctx, links, xy_bbox=None, skip_curtain=False):
    """Collect LinkedWallInfo list for all visible walls in Host and/or loaded Revit Links."""
    geom_opt = Options()
    geom_opt.DetailLevel = ViewDetailLevel.Fine
    geom_opt.ComputeReferences = False
    geom_opt.IncludeNonVisibleObjects = False

    results = []
    search_xy = xy_bbox if xy_bbox is not None else view_ctx.crop_xy_bbox
    for link_inst, ldoc, tf, inv_tf in links:
        is_host = (link_inst is None)
        if is_host:
            coll = FilteredElementCollector(ldoc, view_ctx.view.Id).OfClass(Wall).WhereElementIsNotElementType()
        else:
            coll = FilteredElementCollector(ldoc).OfClass(Wall).WhereElementIsNotElementType()
            if search_xy is not None:
                ol = _make_link_outline(inv_tf, search_xy, view_ctx.z_min_filter - 2.0, view_ctx.z_max_filter + 2.0)
                if ol is not None:
                    try:
                        coll = coll.WherePasses(BoundingBoxIntersectsFilter(ol))
                    except Exception:
                        pass

        for w in coll:
            try:
                # Skip parent StackedWall; keep its sub-wall members that actually intersect Cut Plane
                if getattr(w, "IsStackedWall", False):
                    continue
            except Exception:
                pass
            if is_host:
                try:
                    if w.IsHidden(view_ctx.view):
                        continue
                except Exception:
                    pass
            elif _is_demolished_wall(w):
                continue
            if skip_curtain:
                try:
                    if w.WallType is not None and w.WallType.Kind == WallKind.Curtain:
                        continue
                except Exception:
                    pass

            try:
                bb = w.get_BoundingBox(None)
            except Exception:
                bb = None
            if bb is None or bb.Min is None or bb.Max is None:
                continue

            # Check transformed Z range against active view range (filters out Underlay / other floors)
            zs = []
            xs, ys = [], []
            for x in (bb.Min.X, bb.Max.X):
                for y in (bb.Min.Y, bb.Max.Y):
                    for z in (bb.Min.Z, bb.Max.Z):
                        ph = tf.OfPoint(XYZ(x, y, z))
                        xs.append(ph.X)
                        ys.append(ph.Y)
                        zs.append(ph.Z)
            if not view_ctx.wall_z_visible(min(zs), max(zs)):
                continue
            if search_xy is not None:
                wbb = (min(xs), min(ys), max(xs), max(ys))
                if not bbox_overlap(wbb, search_xy, pad=0.2):
                    continue

            winfo = LinkedWallInfo(link_inst, ldoc, tf, inv_tf, w, geom_opt)
            if winfo.valid:
                results.append(winfo)

    return results


def _collect_linked_column_polys(view_ctx, links, xy_bbox):
    """Collect XY footprint polygons of visible columns in Host and Revit Links."""
    geom_opt = Options()
    geom_opt.DetailLevel = ViewDetailLevel.Fine
    geom_opt.ComputeReferences = False
    geom_opt.IncludeNonVisibleObjects = False

    polys = []
    for link_inst, ldoc, tf, inv_tf in links:
        is_host = (link_inst is None)
        ol = None if is_host else _make_link_outline(inv_tf, xy_bbox, view_ctx.z_min_filter - 2.0, view_ctx.z_max_filter + 2.0)
        for bic in (BuiltInCategory.OST_StructuralColumns, BuiltInCategory.OST_Columns):
            try:
                if is_host:
                    coll = FilteredElementCollector(ldoc, view_ctx.view.Id).OfCategory(bic).WhereElementIsNotElementType()
                else:
                    coll = FilteredElementCollector(ldoc).OfCategory(bic).WhereElementIsNotElementType()
                    if ol is not None:
                        coll = coll.WherePasses(BoundingBoxIntersectsFilter(ol))
            except Exception:
                continue
            for col in coll:
                try:
                    if is_host and col.IsHidden(view_ctx.view):
                        continue
                    bb = col.get_BoundingBox(None)
                    if bb is None:
                        continue
                    zs = [tf.OfPoint(XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z)).Z, tf.OfPoint(XYZ(bb.Max.X, bb.Max.Y, bb.Max.Z)).Z]
                    if not view_ctx.wall_z_visible(min(zs), max(zs)):
                        continue
                    if is_host and xy_bbox is not None:
                        cbb = (bb.Min.X, bb.Min.Y, bb.Max.X, bb.Max.Y)
                        if not bbox_overlap(cbb, xy_bbox, pad=0.2):
                            continue
                    solids = _extract_solids(col.get_Geometry(geom_opt))
                    cps = _horizontal_face_polys(solids, tf, normal_sign=1)
                    if not cps:
                        cps = _horizontal_face_polys(solids, tf, normal_sign=-1)
                    if not cps:
                        xs, ys = [], []
                        for x in (bb.Min.X, bb.Max.X):
                            for y in (bb.Min.Y, bb.Max.Y):
                                ph = tf.OfPoint(XYZ(x, y, 0.5 * (bb.Min.Z + bb.Max.Z)))
                                xs.append(ph.X)
                                ys.append(ph.Y)
                        if max(xs) - min(xs) > 1e-4 and max(ys) - min(ys) > 1e-4:
                            cps = [[(min(xs), min(ys)), (max(xs), min(ys)), (max(xs), max(ys)), (min(xs), max(ys))]]
                    for p in cps:
                        pc = drop_collinear(p)
                        if len(pc) >= 3 and abs(cycle_area(pc)) > 1e-6:
                            polys.append(pc)
                except Exception:
                    continue
    return polys


def _collect_linked_separator_segs(view_ctx, links, xy_bbox):
    """Collect Room Separation Line XY segments from Host and Revit Links near active view level."""
    segs = []
    ext_ft = mm_to_feet(15.0)
    z_tol = mm_to_feet(600.0)
    for link_inst, ldoc, tf, _ in links:
        is_host = (link_inst is None)
        try:
            coll = (
                FilteredElementCollector(ldoc)
                .OfCategory(BuiltInCategory.OST_RoomSeparationLines)
                .WhereElementIsNotElementType()
            )
        except Exception:
            continue
        for elem in coll:
            if is_host:
                try:
                    if elem.IsHidden(view_ctx.view):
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
                p0_h = tf.OfPoint(curve.GetEndPoint(0))
                if abs(p0_h.Z - view_ctx.gen_z) > z_tol and abs(p0_h.Z - view_ctx.cut_z) > z_tol:
                    continue
                if isinstance(curve, Line):
                    p1_h = tf.OfPoint(curve.GetEndPoint(1))
                    if xy_bbox is not None:
                        sbb = (min(p0_h.X, p1_h.X), min(p0_h.Y, p1_h.Y), max(p0_h.X, p1_h.X), max(p0_h.Y, p1_h.Y))
                        if not bbox_overlap(sbb, xy_bbox, pad=0.5):
                            continue
                    ux, uy, L = _norm_xy(p1_h.X - p0_h.X, p1_h.Y - p0_h.Y)
                    if L <= 1e-6:
                        continue
                    segs.append((
                        (p0_h.X - ux * ext_ft, p0_h.Y - uy * ext_ft),
                        (p1_h.X + ux * ext_ft, p1_h.Y + uy * ext_ft),
                    ))
                else:
                    pts = [tf.OfPoint(p) for p in curve.Tessellate()]
                    for i in range(len(pts) - 1):
                        segs.append(((pts[i].X, pts[i].Y), (pts[i + 1].X, pts[i + 1].Y)))
            except Exception:
                continue
    return segs


# ============================================================================
# ROOM INTERIOR BOUNDARY & INTERIOR WALL MATCHING (MODE 1)
# ============================================================================
def get_linked_room_center_xy(room, tf):
    try:
        loc = getattr(room, "Location", None)
        if isinstance(loc, LocationPoint) and loc.Point is not None:
            ph = tf.OfPoint(loc.Point)
            return (float(ph.X), float(ph.Y))
    except Exception:
        pass
    try:
        bb = room.get_BoundingBox(None)
        if bb is not None:
            mid = XYZ(0.5 * (bb.Min.X + bb.Max.X), 0.5 * (bb.Min.Y + bb.Max.Y), 0.5 * (bb.Min.Z + bb.Max.Z))
            ph = tf.OfPoint(mid)
            return (float(ph.X), float(ph.Y))
    except Exception:
        pass
    return None


def get_linked_room_xy_bbox(room, tf):
    try:
        bb = room.get_BoundingBox(None)
        if bb is None:
            return None
        xs, ys = [], []
        for x in (bb.Min.X, bb.Max.X):
            for y in (bb.Min.Y, bb.Max.Y):
                ph = tf.OfPoint(XYZ(x, y, 0.5 * (bb.Min.Z + bb.Max.Z)))
                xs.append(ph.X)
                ys.append(ph.Y)
        return (min(xs), min(ys), max(xs), max(ys))
    except Exception:
        return None


def get_linked_room_native_region(room, tf):
    """Fallback: extract (outer_pts, holes) from Revit's SpatialElementBoundaryLocation.Finish."""
    opt = SpatialElementBoundaryOptions()
    opt.SpatialElementBoundaryLocation = SpatialElementBoundaryLocation.Finish
    try:
        seg_loops = room.GetBoundarySegments(opt)
    except Exception:
        return None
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
            raw_seq = [c.GetEndPoint(0), c.GetEndPoint(1)] if isinstance(c, Line) else list(c.Tessellate())
            for p in raw_seq:
                ph = tf.OfPoint(p)
                q = (float(ph.X), float(ph.Y))
                if not pts or math.hypot(pts[-1][0] - q[0], pts[-1][1] - q[1]) > min_len:
                    pts.append(q)
        if len(pts) > 1 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= min_len:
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
    return outer_pts, holes


def _seg_seg_intersect_2d(a, b, c, d):
    o1 = _cross(b[0] - a[0], b[1] - a[1], c[0] - a[0], c[1] - a[1])
    o2 = _cross(b[0] - a[0], b[1] - a[1], d[0] - a[0], d[1] - a[1])
    o3 = _cross(d[0] - c[0], d[1] - c[1], a[0] - c[0], a[1] - c[1])
    o4 = _cross(d[0] - c[0], d[1] - c[1], b[0] - c[0], b[1] - c[1])
    if (o1 > 0.0) != (o2 > 0.0) and (o3 > 0.0) != (o4 > 0.0):
        return True
    return False


def rect_intersects_region_uv(rect_uv, outer_uv, holes_uv):
    """Return True if pick rectangle rect_uv intersects the actual 2D room polygon (outer_uv, holes_uv)."""
    ru0, rv0, ru1, rv1 = rect_uv
    obb = poly_bbox(outer_uv)
    if not bbox_overlap(rect_uv, obb, pad=1e-4):
        return False

    mid_pt = (0.5 * (ru0 + ru1), 0.5 * (rv0 + rv1))
    # Tiny box (single-point / tight double click) -> exact point-in-room check
    if (ru1 - ru0) < 0.05 and (rv1 - rv0) < 0.05:
        return point_in_region(mid_pt, outer_uv, holes_uv)

    # 1. Any corner or center of pick rectangle inside room region
    rect_corners = [(ru0, rv0), (ru1, rv0), (ru1, rv1), (ru0, rv1)]
    for pt in (mid_pt, rect_corners[0], rect_corners[1], rect_corners[2], rect_corners[3]):
        if point_in_region(pt, outer_uv, holes_uv):
            return True

    # 2. Any vertex of room outer polygon inside pick rectangle
    for u, v in outer_uv:
        if ru0 <= u <= ru1 and rv0 <= v <= rv1:
            return True

    # 3. Any edge of room outer polygon crosses any edge of pick rectangle
    rect_edges = [
        (rect_corners[0], rect_corners[1]),
        (rect_corners[1], rect_corners[2]),
        (rect_corners[2], rect_corners[3]),
        (rect_corners[3], rect_corners[0]),
    ]
    n = len(outer_uv)
    for i in range(n):
        p1 = outer_uv[i]
        p2 = outer_uv[(i + 1) % n]
        for r1, r2 in rect_edges:
            if _seg_seg_intersect_2d(p1, p2, r1, r2):
                return True

    return False


def _room_z_matches_view(room, src_doc, tf, view_ctx):
    """Return True if room belongs to the active ViewPlan level / cut elevation."""
    try:
        bb = room.get_BoundingBox(None)
    except Exception:
        bb = None

    if bb is not None and bb.Min is not None and bb.Max is not None:
        zs = [
            tf.OfPoint(XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z)).Z,
            tf.OfPoint(XYZ(bb.Max.X, bb.Max.Y, bb.Max.Z)).Z,
        ]
        z0, z1 = min(zs), max(zs)
        if (z1 - z0) >= 0.1:
            tol = mm_to_feet(150.0)
            return z0 <= view_ctx.cut_z + tol and z1 >= view_ctx.cut_z - tol

    # Fallback for rooms with zero/flat height: compare room Level elevation
    try:
        lvl_id = room.LevelId
        if not is_invalid_id(lvl_id):
            lvl = src_doc.GetElement(lvl_id)
            if lvl is not None:
                lvl_z = tf.OfPoint(XYZ(0.0, 0.0, float(lvl.Elevation))).Z
                return abs(lvl_z - view_ctx.gen_z) <= mm_to_feet(1000.0)
    except Exception:
        pass
    return False


def collect_rooms_in_pick_rect(doc, view_ctx, sources, rect_uv, resolve_roomtag_fn):
    """Collect all Rooms & RoomTags (from both Host and Revit Links) intersecting rect_uv."""
    ru0, rv0, ru1, rv1 = rect_uv
    rooms = []
    seen = set()

    def _add(li, rm):
        lid = get_id_val(li.Id) if li is not None else 0
        key = (lid, get_id_val(rm.Id))
        if key not in seen:
            seen.add(key)
            rooms.append((li, rm))

    # 1. RoomTags visible in active view (resolve both Host Rooms & Linked Rooms)
    try:
        rtags = (
            FilteredElementCollector(doc, view_ctx.view.Id)
            .OfCategory(BuiltInCategory.OST_RoomTags)
            .WhereElementIsNotElementType()
        )
        for rt in rtags:
            hit = False
            try:
                bb = rt.get_BoundingBox(view_ctx.view)
                if bb is not None and bb.Min is not None and bb.Max is not None:
                    p0 = view_ctx.pt_to_uv(bb.Min)
                    p1 = view_ctx.pt_to_uv(bb.Max)
                    tbb = (min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1]))
                    if bbox_overlap(rect_uv, tbb, pad=1e-4):
                        hit = True
            except Exception:
                pass
            if not hit:
                try:
                    hp = rt.TagHeadPosition
                    if hp is not None:
                        hu, hv = view_ctx.pt_to_uv(hp)
                        if ru0 <= hu <= ru1 and rv0 <= hv <= rv1:
                            hit = True
                except Exception:
                    pass
            if hit:
                res = resolve_roomtag_fn(doc, rt)
                if res is not None:
                    _add(res[0], res[1])
    except Exception:
        pass

    # 2. Rooms directly in Host and every loaded Revit Link on the active view's level
    view_phase_val = None
    try:
        vp = view_ctx.view.get_Parameter(BuiltInParameter.VIEW_PHASE)
        if vp is not None and not is_invalid_id(vp.AsElementId()):
            view_phase_val = get_id_val(vp.AsElementId())
    except Exception:
        pass

    for link_inst, src_doc, tf, inv_tf in sources:
        is_host = (link_inst is None)
        try:
            coll = (
                FilteredElementCollector(src_doc)
                .OfCategory(BuiltInCategory.OST_Rooms)
                .WhereElementIsNotElementType()
            )
        except Exception:
            continue

        for rm in coll:
            try:
                if rm.Location is None or float(rm.Area) <= 1e-6:
                    continue
            except Exception:
                continue

            if is_host and view_phase_val is not None:
                try:
                    rp = rm.get_Parameter(BuiltInParameter.ROOM_PHASE)
                    if rp is not None and not is_invalid_id(rp.AsElementId()):
                        if get_id_val(rp.AsElementId()) != view_phase_val:
                            continue
                except Exception:
                    pass

            if not _room_z_matches_view(rm, src_doc, tf, view_ctx):
                continue

            # Fast UV bounding box reject
            try:
                bb = rm.get_BoundingBox(None)
                if bb is not None and bb.Min is not None and bb.Max is not None:
                    us, vs = [], []
                    mid_z = 0.5 * (bb.Min.Z + bb.Max.Z)
                    for x in (bb.Min.X, bb.Max.X):
                        for y in (bb.Min.Y, bb.Max.Y):
                            ph = tf.OfPoint(XYZ(x, y, mid_z))
                            u, v = view_ctx.xy_to_uv(ph.X, ph.Y)
                            us.append(u)
                            vs.append(v)
                    rbb_uv = (min(us), min(vs), max(us), max(vs))
                    if not bbox_overlap(rect_uv, rbb_uv, pad=1e-4):
                        continue
            except Exception:
                pass

            # Exact 2D polygon intersection check (accurate for L-shaped / concave rooms)
            native = get_linked_room_native_region(rm, tf)
            if native is not None:
                outer_xy, holes_xy = native
                outer_uv = [view_ctx.xy_to_uv(p[0], p[1]) for p in outer_xy]
                holes_uv = [[view_ctx.xy_to_uv(p[0], p[1]) for p in h] for h in holes_xy]
                if rect_intersects_region_uv(rect_uv, outer_uv, holes_uv):
                    _add(link_inst, rm)
            else:
                # Fallback: check center point or IsPointInRoom
                cxy = get_linked_room_center_xy(rm, tf)
                if cxy is not None:
                    cu, cv = view_ctx.xy_to_uv(cxy[0], cxy[1])
                    if ru0 <= cu <= ru1 and rv0 <= cv <= rv1:
                        _add(link_inst, rm)
                        continue
                try:
                    mid_xyz = view_ctx.uv_to_xyz(0.5 * (ru0 + ru1), 0.5 * (rv0 + rv1), view_ctx.cut_z)
                    if rm.IsPointInRoom(inv_tf.OfPoint(mid_xyz)):
                        _add(link_inst, rm)
                except Exception:
                    pass

    return rooms


class LinkRoomBoundarySolver(object):
    """2D planar graph boundary solver for Linked Rooms (same approach as Ceiling & Floor tool)."""

    def __init__(self, view_ctx, links, xy_bbox, skip_curtain=False):
        self.view_ctx = view_ctx
        self.wall_infos = collect_visible_linked_walls(view_ctx, links, xy_bbox=xy_bbox, skip_curtain=skip_curtain)
        self.col_polys = _collect_linked_column_polys(view_ctx, links, xy_bbox)
        self.sep_segs = _collect_linked_separator_segs(view_ctx, links, xy_bbox)

        self.solid_polys = []
        self.solid_bboxes = []
        self.free_pos_cycles = []
        self.free_neg_cycles = []

        self._build_graph()

    def _build_graph(self):
        segs = []
        for wi in self.wall_infos:
            for p, bb in zip(wi.polys, wi.poly_bboxes):
                self.solid_polys.append(p)
                self.solid_bboxes.append(bb)

        for cp in self.col_polys:
            self.solid_polys.append(cp)
            self.solid_bboxes.append(poly_bbox(cp))

        for p in self.solid_polys:
            n = len(p)
            for i in range(n):
                segs.append((p[i], p[(i + 1) % n]))

        segs.extend(self.sep_segs)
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

    def find_region_for_room(self, room, tf):
        """Return (outer_pts, holes) for room using visible linked walls, with native Finish fallback."""
        center_xy = get_linked_room_center_xy(room, tf)
        candidate_pts = []
        if center_xy is not None:
            candidate_pts.append(center_xy)

        native = None
        for pt in candidate_pts:
            res = self._find_region_for_point(pt)
            if res is not None:
                return res

        # Try interior sample points from Revit native finish boundary if Room's LocationPoint was dragged
        native = get_linked_room_native_region(room, tf)
        if native is not None:
            n_outer, n_holes = native
            # Sample midpoint shifted slightly inward from longest edge of native boundary
            best_edge = None
            best_L = -1.0
            for i in range(len(n_outer)):
                a = n_outer[i]
                b = n_outer[(i + 1) % len(n_outer)]
                L = math.hypot(b[0] - a[0], b[1] - a[1])
                if L > best_L:
                    best_L = L
                    best_edge = (a, b)
            if best_edge is not None and best_L > 1e-4:
                a, b = best_edge
                ux, uy, _ = _norm_xy(b[0] - a[0], b[1] - a[1])
                mx, my = 0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1])
                for step in (0.15, 0.5, 1.0):
                    sp = (mx - uy * step, my + ux * step)
                    if point_in_region(sp, n_outer, n_holes):
                        res = self._find_region_for_point(sp)
                        if res is not None:
                            return res
            return native

        return None

    def _find_region_for_point(self, pt_xy):
        if pt_xy is None:
            return None
        if _in_any_with_bbox(pt_xy, self.solid_polys, self.solid_bboxes):
            return None

        cx, cy = pt_xy
        chosen_outer = None
        outer_area = 0.0
        outer_bb = None
        for area, bb, pts in self.free_pos_cycles:
            if cx < bb[0] or cx > bb[2] or cy < bb[1] or cy > bb[3]:
                continue
            if point_in_poly(pt_xy, pts):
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

    def _match_edge_to_wall(self, a, b):
        """Match a room boundary edge (a -> b, room interior on LEFT) to its owning LinkedWallInfo.

        Returns (wall_info, is_exterior, u_start, u_end) or None.
        """
        ux, uy, L = _norm_xy(b[0] - a[0], b[1] - a[1])
        if L <= 1e-4:
            return None
        inx, iny = -uy, ux  # inward normal into the room
        mx = 0.5 * (a[0] + b[0])
        my = 0.5 * (a[1] + b[1])
        probe_wall = (mx - inx * 0.025, my - iny * 0.025)  # ~7.5mm into the wall
        probe_room = (mx + inx * 0.08, my + iny * 0.08)    # ~24mm into the room

        ebb = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        face_tol = mm_to_feet(25.0)
        best = None
        best_score = 1e9

        for wi in self.wall_infos:
            if not bbox_overlap(ebb, wi.bbox, pad=face_tol):
                continue

            if wi.is_straight:
                # Edge must be parallel to the wall (excludes wall end-caps!)
                if abs(ux * wi.tx + uy * wi.ty) < 0.88:
                    continue

                ua = (a[0] - wi.p0[0]) * wi.tx + (a[1] - wi.p0[1]) * wi.ty
                ub = (b[0] - wi.p0[0]) * wi.tx + (b[1] - wi.p0[1]) * wi.ty
                u0, u1 = (ua, ub) if ua <= ub else (ub, ua)
                ov0 = max(u0, wi.u_min - face_tol)
                ov1 = min(u1, wi.u_max + face_tol)
                if ov1 - ov0 < min(0.5 * L, mm_to_feet(30.0)):
                    continue

                # Determine which side of the wall faces into the room
                dot_ext = inx * wi.ex + iny * wi.ey
                if abs(dot_ext) < 0.70:
                    continue
                is_ext = (dot_ext > 0.0)
                target_d = wi.d_ext if is_ext else wi.d_int
                d_edge = (mx - wi.p0[0]) * wi.ex + (my - wi.p0[1]) * wi.ey
                err_d = abs(d_edge - target_d)

                in_foot = wi.point_in_footprint(probe_wall)
                if err_d > face_tol and not in_foot:
                    continue
                # If wall footprint contains probe_wall, still require edge to be near the face
                if err_d > mm_to_feet(60.0):
                    continue

                score = err_d - (0.02 if in_foot else 0.0)
                if score < best_score:
                    best_score = score
                    best = (wi, is_ext, max(u0, wi.u_min), min(u1, wi.u_max))
            else:
                # Curved wall match
                if not wi.point_in_footprint(probe_wall):
                    continue
                cls = wi.classify_point_side(probe_room, self.view_ctx.cut_z)
                if cls is None:
                    continue
                is_ext, _, _, _, dist_f, _ = cls
                if dist_f <= mm_to_feet(80.0):
                    score = dist_f
                    if score < best_score:
                        best_score = score
                        best = (wi, is_ext, 0.0, L)

        return best

    def extract_room_wall_targets(self, room, tf, min_length_ft):
        """Find all interior-facing wall targets for a single Linked Room.

        Returns (targets_list, region_polys_or_None) where each target is a dict:
          {
            "wall_info": LinkedWallInfo,
            "is_exterior": bool,
            "face_pt": (x, y),
            "inward_n": (nx, ny),
            "tangent": (tx, ty),
            "span_a": (x, y),
            "span_b": (x, y),
            "exposed_len": float,
            "region_polys": [outer_pts, hole1, ...],
          }
        """
        region = self.find_region_for_room(room, tf)
        if region is None:
            return [], None

        outer_pts, holes = region
        region_polys = [outer_pts] + list(holes)

        # Group matched edges by (wall_key, is_exterior)
        grouped_straight = {}  # (wall_key, is_ext) -> {"wi": wi, "intervals": [(u0, u1), ...]}
        grouped_curved = {}    # (wall_key, is_ext) -> {"wi": wi, "edges": [(a, b, L), ...]}

        for poly in region_polys:
            n = len(poly)
            for i in range(n):
                a = poly[i]
                b = poly[(i + 1) % n]
                L = math.hypot(b[0] - a[0], b[1] - a[1])
                if L < mm_to_feet(15.0):
                    continue
                matched = self._match_edge_to_wall(a, b)
                if matched is None:
                    continue
                wi, is_ext, u0, u1 = matched
                gkey = (wi.key, is_ext)
                if wi.is_straight:
                    entry = grouped_straight.get(gkey)
                    if entry is None:
                        entry = {"wi": wi, "intervals": []}
                        grouped_straight[gkey] = entry
                    if u1 > u0 + 1e-4:
                        entry["intervals"].append((u0, u1))
                else:
                    entry = grouped_curved.get(gkey)
                    if entry is None:
                        entry = {"wi": wi, "edges": []}
                        grouped_curved[gkey] = entry
                    entry["edges"].append((a, b, L))

        targets = []

        # Process straight walls: merge touching collinear spans and pick best placement point
        for (_, is_ext), entry in grouped_straight.items():
            wi = entry["wi"]
            ivs = sorted(entry["intervals"])
            if not ivs:
                continue
            merged = [ivs[0]]
            for a_u, b_u in ivs[1:]:
                if a_u <= merged[-1][1] + mm_to_feet(30.0):
                    merged[-1] = (merged[-1][0], max(merged[-1][1], b_u))
                else:
                    merged.append((a_u, b_u))

            total_len = sum(b_u - a_u for a_u, b_u in merged)
            if total_len < min_length_ft:
                continue

            # Pick the longest merged exposed segment inside this room
            best_span = max(merged, key=lambda ab: ab[1] - ab[0])
            s0, s1 = best_span

            # Prefer solid (non-door/window) sub-span if one is long enough
            inserts = wi.get_insert_intervals_u()
            solid_subs = [(s0, s1)]
            if inserts:
                cur_subs = [(s0, s1)]
                for ia, ib in inserts:
                    nxt = []
                    for ca, cb in cur_subs:
                        if ib <= ca or ia >= cb:
                            nxt.append((ca, cb))
                        else:
                            if ia > ca + 0.05:
                                nxt.append((ca, ia))
                            if ib < cb - 0.05:
                                nxt.append((ib, cb))
                    cur_subs = nxt
                solid_subs = [ab for ab in cur_subs if (ab[1] - ab[0]) >= max(min_length_ft * 0.6, mm_to_feet(350.0))]

            place_span = max(solid_subs, key=lambda ab: ab[1] - ab[0]) if solid_subs else (s0, s1)
            u_mid = 0.5 * (place_span[0] + place_span[1])
            face_pt = wi.face_point_xy(u_mid, is_ext)
            inward_n = wi.side_normal_xy(is_ext)
            span_a = wi.face_point_xy(place_span[0], is_ext)
            span_b = wi.face_point_xy(place_span[1], is_ext)

            targets.append({
                "wall_info": wi,
                "is_exterior": is_ext,
                "face_pt": face_pt,
                "inward_n": inward_n,
                "tangent": (wi.tx, wi.ty),
                "span_a": span_a,
                "span_b": span_b,
                "exposed_len": total_len,
                "region_polys": region_polys,
            })

        # Process curved walls
        for (_, is_ext), entry in grouped_curved.items():
            wi = entry["wi"]
            edges = entry["edges"]
            total_len = sum(e[2] for e in edges)
            if total_len < min_length_ft:
                continue
            mid_edge = edges[len(edges) // 2]
            a, b, _ = mid_edge
            ux, uy, _ = _norm_xy(b[0] - a[0], b[1] - a[1])
            inward_n = (-uy, ux)
            face_pt = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))
            targets.append({
                "wall_info": wi,
                "is_exterior": is_ext,
                "face_pt": face_pt,
                "inward_n": inward_n,
                "tangent": (ux, uy),
                "span_a": a,
                "span_b": b,
                "exposed_len": total_len,
                "region_polys": region_polys,
            })

        return targets, region_polys


# ============================================================================
# NEAREST LINKED WALL FINDER (MODE 2 - CLICK WALL SIDE)
# ============================================================================
def find_nearest_linked_wall_for_click(click_xy, wall_infos, cut_z, max_dist_ft):
    """Find the closest LinkedWallInfo and side (Exterior/Interior) for a clicked point.

    Prioritizes walls where the click projects perpendicularly onto the wall's span.
    Returns dict matching target format, or None if no linked wall is within max_dist_ft.
    """
    cx, cy = click_xy
    best = None
    best_key = (2, 1e9)

    for wi in wall_infos:
        if wi.bbox is None:
            continue
        if (
            cx < wi.bbox[0] - max_dist_ft
            or cx > wi.bbox[2] + max_dist_ft
            or cy < wi.bbox[1] - max_dist_ft
            or cy > wi.bbox[3] + max_dist_ft
        ):
            continue

        cls = wi.classify_point_side(click_xy, cut_z)
        if cls is None:
            continue
        is_ext, face_pt, n_xy, t_xy, dist, in_span = cls
        if dist > max_dist_ft:
            continue

        # Strongly prefer a wall whose span directly faces the click point
        rank = 0 if in_span else 1
        sort_key = (rank, dist)
        if sort_key < best_key:
            best_key = sort_key
            best = {
                "wall_info": wi,
                "is_exterior": is_ext,
                "face_pt": face_pt,
                "inward_n": n_xy,
                "tangent": t_xy,
                "span_a": face_pt,
                "span_b": face_pt,
                "exposed_len": wi.length,
                "region_polys": None,
            }

    return best


# ============================================================================
# EXISTING WALL TAG DETECTION & DUPLICATE CHECK
# ============================================================================
def collect_existing_linked_wall_tags(doc, view_ctx, wall_info_map):
    """Collect existing Wall Tags in active view referencing linked walls.

    Returns (tagged_side_items, existing_uv_rects) where:
      - tagged_side_items: dict[(link_id, wall_id, is_ext)] -> [(head_x, head_y), ...]
      - existing_uv_rects: list of (u0, v0, u1, v1)
    """
    tagged_sides = {}
    existing_rects = []
    wall_tag_cat_id = int(BuiltInCategory.OST_WallTags)

    for tag in FilteredElementCollector(doc, view_ctx.view.Id).OfClass(IndependentTag):
        if tag.Category is None or get_id_val(tag.Category.Id) != wall_tag_cat_id:
            continue
        try:
            bb = tag.get_BoundingBox(view_ctx.view)
            if bb is not None:
                p0 = view_ctx.pt_to_uv(bb.Min)
                p1 = view_ctx.pt_to_uv(bb.Max)
                existing_rects.append((min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])))
        except Exception:
            pass

        try:
            refs = list(tag.GetTaggedReferences())
        except Exception:
            refs = []
        if not refs:
            continue

        try:
            hp = tag.TagHeadPosition
        except Exception:
            hp = None
        if hp is None:
            continue

        for rf in refs:
            if not is_invalid_id(rf.LinkedElementId):
                wkey = (get_id_val(rf.ElementId), get_id_val(rf.LinkedElementId))
            elif not is_invalid_id(rf.ElementId):
                wkey = (0, get_id_val(rf.ElementId))
            else:
                continue
            wi = wall_info_map.get(wkey)
            if wi is not None:
                cls = wi.classify_point_side((hp.X, hp.Y), view_ctx.cut_z)
                if cls is not None:
                    is_ext = cls[0]
                    tagged_sides.setdefault((wkey[0], wkey[1], is_ext), []).append((hp.X, hp.Y))
            else:
                # Wall outside current cache: record both sides conservatively
                tagged_sides.setdefault((wkey[0], wkey[1], True), []).append((hp.X, hp.Y))
                tagged_sides.setdefault((wkey[0], wkey[1], False), []).append((hp.X, hp.Y))

    return tagged_sides, existing_rects


def is_target_already_tagged(target, tagged_sides):
    wi = target["wall_info"]
    skey = (wi.link_id_val, wi.wall_id_val, target["is_exterior"])
    pts = tagged_sides.get(skey)
    if not pts:
        return False

    region_polys = target.get("region_polys")
    if region_polys:
        outer = region_polys[0]
        holes = region_polys[1:]
        for p in pts:
            if point_in_region(p, outer, holes):
                return True
        # Also check close proximity to face_pt (in case tag was nudged slightly over wall line)
        fx, fy = target["face_pt"]
        for p in pts:
            if math.hypot(p[0] - fx, p[1] - fy) <= max(0.5 * target["exposed_len"], mm_to_feet(600.0)):
                return True
        return False

    return True


# ============================================================================
# TAG CREATION, MEASUREMENT & NON-OVERLAPPING PLACEMENT
# ============================================================================
def compute_tag_orientation(tangent_xy, view_ctx, orientation_mode):
    if orientation_mode == ORIENT_HORIZONTAL:
        return TagOrientation.Horizontal
    tu, tv = view_ctx.vec_to_uv(tangent_xy[0], tangent_xy[1])
    if abs(tu) >= abs(tv):
        return TagOrientation.Horizontal
    return TagOrientation.Vertical


def _measure_tag_extents_uv(tag, view_ctx):
    """Measure (left, right, bot, top) of tag bounding box around TagHeadPosition in view UV."""
    fallback_w = view_ctx.paper_mm_to_ft(4.0)
    fallback_h = view_ctx.paper_mm_to_ft(1.6)
    fallback = (fallback_w, fallback_w, fallback_h, fallback_h)
    try:
        bb = tag.get_BoundingBox(view_ctx.view)
        if bb is None:
            return fallback
        hu, hv = view_ctx.pt_to_uv(tag.TagHeadPosition)
        us, vs = [], []
        for x in (bb.Min.X, bb.Max.X):
            for y in (bb.Min.Y, bb.Max.Y):
                u, v = view_ctx.xy_to_uv(x, y)
                us.append(u)
                vs.append(v)
        u0, u1 = min(us), max(us)
        v0, v1 = min(vs), max(vs)
        if (u1 - u0) <= 1e-4 or (v1 - v0) <= 1e-4:
            return fallback
        left = max(hu - u0, view_ctx.paper_mm_to_ft(0.6))
        right = max(u1 - hu, view_ctx.paper_mm_to_ft(0.6))
        bot = max(hv - v0, view_ctx.paper_mm_to_ft(0.6))
        top = max(v1 - hv, view_ctx.paper_mm_to_ft(0.6))
        return (left, right, bot, top)
    except Exception:
        return fallback


def _extent_toward_wall(extents_uv, normal_xy, view_ctx):
    """Half-extent of tag bbox facing back toward the wall (-normal_xy)."""
    left, right, bot, top = extents_uv
    nr, nu = view_ctx.vec_to_uv(normal_xy[0], normal_xy[1])
    return (
        max(0.0, -nr) * right
        + max(0.0, nr) * left
        + max(0.0, -nu) * top
        + max(0.0, nu) * bot
    )


def _rect_overlaps_any(rc, rects, pad=0.0):
    for r in rects:
        if not (
            rc[2] + pad <= r[0]
            or r[2] + pad <= rc[0]
            or rc[3] + pad <= r[1]
            or r[3] + pad <= rc[1]
        ):
            return True
    return False


def _move_tag_to_xy(doc, tag, target_xy, cut_z):
    desired = XYZ(target_xy[0], target_xy[1], cut_z)
    try:
        tag.TagHeadPosition = desired
        return
    except Exception:
        pass
    try:
        cur = tag.TagHeadPosition
        delta = XYZ(desired.X - cur.X, desired.Y - cur.Y, 0.0)
        if delta.GetLength() > 1e-5:
            ElementTransformUtils.MoveElement(doc, tag.Id, delta)
    except Exception:
        pass


def place_wall_tags_batch(
    doc,
    view_ctx,
    targets,
    ext_tag_type_id,
    int_tag_type_id,
    orientation_mode=ORIENT_AUTO,
    gap_paper_mm=1.2,
    has_leader=False,
    placed_uv_rects=None,
):
    """Create and position Wall Tags for a list of targets inside an active Transaction.

    Uses a 2-phase workflow:
      1. Activate tag symbols & create all tags at provisional positions.
      2. doc.Regenerate() once, measure real tag bounding boxes, compute exact
         wall-face offset + room-depth clamp + anti-overlap nudging, and move tags.
    Returns (created_tags, failed_count).
    """
    if not targets:
        return [], 0

    for tid in (ext_tag_type_id, int_tag_type_id):
        sym = doc.GetElement(tid)
        if isinstance(sym, FamilySymbol) and not sym.IsActive:
            sym.Activate()

    gap_ft = view_ctx.paper_mm_to_ft(gap_paper_mm)
    init_off = view_ctx.paper_mm_to_ft(max(gap_paper_mm + 1.8, 2.5))
    if placed_uv_rects is None:
        placed_uv_rects = []

    pending = []
    failed = 0

    # Phase 1: create tags
    for tgt in targets:
        wi = tgt["wall_info"]
        is_ext = tgt["is_exterior"]
        tag_type_id = ext_tag_type_id if is_ext else int_tag_type_id
        ori = compute_tag_orientation(tgt["tangent"], view_ctx, orientation_mode)
        fx, fy = tgt["face_pt"]
        nx, ny = tgt["inward_n"]
        init_pt = XYZ(fx + nx * init_off, fy + ny * init_off, view_ctx.cut_z)

        try:
            if wi.is_linked:
                link_ref = Reference(wi.wall).CreateLinkReference(wi.link_inst)
            else:
                link_ref = Reference(wi.wall)
            tag = IndependentTag.Create(
                doc,
                tag_type_id,
                view_ctx.view.Id,
                link_ref,
                bool(has_leader),
                ori,
                init_pt,
            )
            if tag is not None and tag.IsValidObject:
                pending.append((tag, link_ref, tgt))
            else:
                failed += 1
        except Exception:
            failed += 1

    if not pending:
        return [], failed

    doc.Regenerate()

    # Phase 2: measure actual tag size & refine exact placement
    pad_uv = view_ctx.paper_mm_to_ft(0.5)
    created_tags = []

    for tag, link_ref, tgt in pending:
        extents = _measure_tag_extents_uv(tag, view_ctx)
        left, right, bot, top = extents
        nx, ny = tgt["inward_n"]
        half_toward_wall = _extent_toward_wall(extents, (nx, ny), view_ctx)
        desired_off = half_toward_wall + gap_ft

        sa = tgt["span_a"]
        sb = tgt["span_b"]
        region_polys = tgt.get("region_polys")
        span_len = math.hypot(sb[0] - sa[0], sb[1] - sa[1])

        # Candidate fractions along the wall span (center first, then shifted to avoid collisions)
        if span_len > mm_to_feet(200.0):
            fracs = (0.5, 0.35, 0.65, 0.25, 0.75, 0.18, 0.82)
        else:
            fracs = (0.5,)

        chosen_xy = None
        chosen_face_xy = tgt["face_pt"]
        chosen_rc = None

        for frac in fracs:
            fpx = sa[0] + (sb[0] - sa[0]) * frac
            fpy = sa[1] + (sb[1] - sa[1]) * frac

            off = desired_off
            if region_polys:
                # Keep tag cleanly inside room even in narrow corridors/toilets
                probe_start = (fpx + nx * 0.02, fpy + ny * 0.02)
                room_depth = ray_hit_distance_to_polys(probe_start, (nx, ny), region_polys, max_dist=50.0)
                if room_depth < 49.0 and room_depth > 0.05:
                    max_safe = max(0.32 * room_depth, min(0.45 * room_depth, room_depth - 0.5 * half_toward_wall))
                    if off > max_safe:
                        off = max_safe

            cand_xy = (fpx + nx * off, fpy + ny * off)
            cu, cv = view_ctx.xy_to_uv(cand_xy[0], cand_xy[1])
            cand_rc = (cu - left, cv - bot, cu + right, cv + top)

            if chosen_xy is None:
                chosen_xy = cand_xy
                chosen_face_xy = (fpx, fpy)
                chosen_rc = cand_rc

            if not _rect_overlaps_any(cand_rc, placed_uv_rects, pad=pad_uv):
                chosen_xy = cand_xy
                chosen_face_xy = (fpx, fpy)
                chosen_rc = cand_rc
                break

        _move_tag_to_xy(doc, tag, chosen_xy, view_ctx.cut_z)

        if has_leader:
            try:
                tag.LeaderEndCondition = LeaderEndCondition.Free
                trefs = list(tag.GetTaggedReferences())
                ref_use = trefs[0] if trefs else link_ref
                tag.SetLeaderEnd(ref_use, XYZ(chosen_face_xy[0], chosen_face_xy[1], view_ctx.cut_z))
            except Exception:
                pass

        if chosen_rc is not None:
            placed_uv_rects.append(chosen_rc)
        created_tags.append(tag)

    return created_tags, failed
