# -*- coding: utf-8 -*-
"""Room-to-Wall & WallSide resolver for Auto Wall Sweep (Revit 2024 / pyRevit 7.0).

Reuses the proven visible-wall planar-graph boundary engine so non-Room-Bounding
interior lining walls (e.g. LCA finish walls) are matched accurately, and
determines the exact WallSide (Exterior vs Interior) facing into each Room.
"""
from __future__ import division, print_function

import math
import os
import sys

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_STACK_DIR = os.path.dirname(_THIS_DIR)
_CEIL_DIR = os.path.join(
    _STACK_DIR,
    "Ceiling & Floor.pulldown",
    "Creat Ceiling & Floor.pushbutton",
)
if os.path.isdir(_CEIL_DIR) and _CEIL_DIR not in sys.path:
    sys.path.insert(0, _CEIL_DIR)

from Autodesk.Revit.DB import (
    Arc,
    BuiltInCategory,
    ElementId,
    FilteredElementCollector,
    HostObjectUtils,
    Line,
    LocationCurve,
    ShellLayerType,
    SpatialElementBoundaryLocation,
    SpatialElementBoundaryOptions,
    Wall,
    WallKind,
    WallSide,
    XYZ,
)

from boundary_engine import (
    DEFAULT_EXCLUDED_KEYWORDS,
    MODE_ROOM_FINISH,
    MODE_VISIBLE_WALLS,
    ViewBoundaryContext,
    _point_to_segment_dist,
    collect_rooms_for_view,
    compute_room_regions,
    cycle_area,
    drop_collinear,
    feet_to_mm,
    get_active_level_id,
    get_id_val,
    get_room_label,
    get_type_name,
    mm_to_feet,
    normalize_room_text,
    parse_excluded_keywords,
    point_in_poly,
    point_in_region,
    poly_bbox,
    wall_footprint_polys,
)


SWEEP_MODE_LABELS = [
    (MODE_VISIBLE_WALLS, u"Tường hiển thị trong View (+ Cột & Room Separator)"),
    (MODE_ROOM_FINISH, u"Biên Room chuẩn Revit - Mặt hoàn thiện (Finish)"),
]


def _is_sweepable_wall(wall):
    """Return True if Wall can host a standalone WallSweep (Basic / Stacked, not Curtain)."""
    if wall is None or not isinstance(wall, Wall):
        return False
    try:
        wt = wall.WallType
        if wt is not None and wt.Kind == WallKind.Curtain:
            return False
    except Exception:
        pass
    loc = getattr(wall, "Location", None)
    if not isinstance(loc, LocationCurve) or loc.Curve is None:
        return False
    return True


def _wall_direction_and_ext_normal(wall, ref_xy):
    """Return (unit_dir_xy, unit_ext_normal_xy) of wall at ref_xy.

    In Revit, wall.Orientation points toward WallSide.Exterior for straight walls.
    For curved walls, compute tangent & exterior radial normal from location curve
    and Exterior side face.
    """
    loc = getattr(wall, "Location", None)
    curve = getattr(loc, "Curve", None) if loc is not None else None
    if curve is None:
        return None, None

    if isinstance(curve, Line):
        p0 = curve.GetEndPoint(0)
        p1 = curve.GetEndPoint(1)
        dx = p1.X - p0.X
        dy = p1.Y - p0.Y
        L = (dx * dx + dy * dy) ** 0.5
        if L <= 1e-6:
            return None, None
        u = (dx / L, dy / L)
        ori = wall.Orientation
        ox, oy = float(ori.X), float(ori.Y)
        ol = (ox * ox + oy * oy) ** 0.5
        if ol > 1e-6:
            n_ext = (ox / ol, oy / ol)
        else:
            n_ext = (-u[1], u[0])
        return u, n_ext

    try:
        z = float(curve.GetEndPoint(0).Z)
        proj = curve.Project(XYZ(ref_xy[0], ref_xy[1], z))
        if proj is None:
            return None, None
        deriv = curve.ComputeDerivatives(proj.Parameter, False)
        tx, ty = float(deriv.BasisX.X), float(deriv.BasisX.Y)
        tl = (tx * tx + ty * ty) ** 0.5
        if tl <= 1e-6:
            return None, None
        u = (tx / tl, ty / tl)

        n_ext = None
        try:
            ext_refs = HostObjectUtils.GetSideFaces(wall, ShellLayerType.Exterior)
            if ext_refs and ext_refs.Count > 0:
                face = wall.GetGeometryObjectFromReference(ext_refs[0])
                if face is not None:
                    fproj = face.Project(proj.XYZPoint)
                    if fproj is not None:
                        fn = face.ComputeNormal(fproj.UVPoint)
                        fl = (fn.X * fn.X + fn.Y * fn.Y) ** 0.5
                        if fl > 1e-6:
                            n_ext = (float(fn.X) / fl, float(fn.Y) / fl)
        except Exception:
            n_ext = None

        if n_ext is None:
            n_ext = (u[1], -u[0]) if not getattr(wall, "Flipped", False) else (-u[1], u[0])
        return u, n_ext
    except Exception:
        return None, None


def _inward_normal_on_edge(a, b, outer_pts, holes):
    """Compute unit normal pointing INTO the room region on edge a -> b."""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    L = (dx * dx + dy * dy) ** 0.5
    if L <= 1e-6:
        return None, None, 0.0
    e_dir = (dx / L, dy / L)
    n_left = (-dy / L, dx / L)
    n_right = (dy / L, -dx / L)
    mid = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))

    for eps_mm in (15.0, 50.0, 120.0):
        eps = mm_to_feet(eps_mm)
        p_left = (mid[0] + n_left[0] * eps, mid[1] + n_left[1] * eps)
        p_right = (mid[0] + n_right[0] * eps, mid[1] + n_right[1] * eps)
        in_l = point_in_region(p_left, outer_pts, holes)
        in_r = point_in_region(p_right, outer_pts, holes)
        if in_l and not in_r:
            return e_dir, n_left, L
        if in_r and not in_l:
            return e_dir, n_right, L

    return e_dir, n_left, L


class VisibleWallIndex(object):
    """Pre-indexed cache of sweepable visible Walls in the active view."""

    def __init__(self, doc, view):
        self.entries = []
        self._build(doc, view)

    def _build(self, doc, view):
        for w in FilteredElementCollector(doc, view.Id).OfClass(Wall):
            try:
                if w.IsHidden(view):
                    continue
            except Exception:
                pass
            if not _is_sweepable_wall(w):
                continue
            polys, _ = wall_footprint_polys(w)
            clean_polys = []
            bboxes = []
            for p in polys:
                pc = drop_collinear(p)
                if len(pc) >= 3 and abs(cycle_area(pc)) > 1e-6:
                    clean_polys.append(pc)
                    bboxes.append(poly_bbox(pc))
            if not clean_polys:
                continue
            xs = [bb[0] for bb in bboxes] + [bb[2] for bb in bboxes]
            ys = [bb[1] for bb in bboxes] + [bb[3] for bb in bboxes]
            overall_bb = (min(xs), min(ys), max(xs), max(ys))
            tname = u""
            try:
                if w.WallType is not None:
                    tname = get_type_name(w.WallType, u"")
            except Exception:
                pass
            self.entries.append({
                "wall": w,
                "id_val": get_id_val(w.Id),
                "type_name": tname,
                "polys": clean_polys,
                "bboxes": bboxes,
                "bb": overall_bb,
            })

    def match_edge(self, a, b, e_dir, n_in):
        """Find the sweepable Wall & WallSide hosting room perimeter edge a -> b.

        Returns (wall, WallSide) or (None, None).
        Rejects wall end-caps (perpendicular to wall LocationCurve) and non-touching walls.
        """
        mid = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))
        out_eps = mm_to_feet(12.0)
        out_pt = (mid[0] - n_in[0] * out_eps, mid[1] - n_in[1] * out_eps)
        dist_tol = mm_to_feet(20.0)
        bb_pad = mm_to_feet(40.0)

        best = None
        for entry in self.entries:
            bb = entry["bb"]
            if (mid[0] < bb[0] - bb_pad or mid[0] > bb[2] + bb_pad or
                    mid[1] < bb[1] - bb_pad or mid[1] > bb[3] + bb_pad):
                continue

            wall = entry["wall"]
            w_dir, n_ext = _wall_direction_and_ext_normal(wall, mid)
            if w_dir is None or n_ext is None:
                continue
            par_dot = abs(e_dir[0] * w_dir[0] + e_dir[1] * w_dir[1])
            if par_dot < 0.90:
                continue
            face_dot = n_in[0] * n_ext[0] + n_in[1] * n_ext[1]
            if abs(face_dot) < 0.85:
                continue

            min_edge_d = 1e9
            inside_wall = False
            for idx, poly in enumerate(entry["polys"]):
                pbb = entry["bboxes"][idx]
                if (mid[0] < pbb[0] - bb_pad or mid[0] > pbb[2] + bb_pad or
                        mid[1] < pbb[1] - bb_pad or mid[1] > pbb[3] + bb_pad):
                    continue
                if point_in_poly(out_pt, poly):
                    inside_wall = True
                n = len(poly)
                for i in range(n):
                    p0 = poly[i]
                    p1 = poly[(i + 1) % n]
                    d = _point_to_segment_dist(mid[0], mid[1], p0[0], p0[1], p1[0], p1[1])
                    if d < min_edge_d:
                        min_edge_d = d

            if min_edge_d > dist_tol:
                continue

            score = (0 if inside_wall else 1, min_edge_d)
            if best is None or score < best[0]:
                side = WallSide.Exterior if face_dot >= 0.0 else WallSide.Interior
                best = (score, wall, side)

        if best is None:
            return None, None
        return best[1], best[2]


class RoomSweepTarget(object):
    """Target room region + all enclosing (Wall, WallSide) pairs for native Wall Sweep."""

    def __init__(self, region, wall_targets):
        self.region = region
        self.wall_targets = wall_targets

    @property
    def label(self):
        return self.region.label

    @property
    def level_id(self):
        return self.region.level_id

    @property
    def room_unique_ids(self):
        return self.region.room_unique_ids

    @property
    def wall_side_keys(self):
        return set((t["wall_id_val"], int(t["side"])) for t in self.wall_targets)


def _resolve_wall_targets_visible_mode(region, wall_index):
    min_edge_ft = mm_to_feet(40.0)
    by_key = {}

    for poly in region.all_polys:
        n = len(poly)
        for i in range(n):
            a = poly[i]
            b = poly[(i + 1) % n]
            e_dir, n_in, L = _inward_normal_on_edge(a, b, region.outer_pts, region.holes)
            if e_dir is None or L < min_edge_ft:
                continue
            wall, side = wall_index.match_edge(a, b, e_dir, n_in)
            if wall is None:
                continue
            wid = get_id_val(wall.Id)
            key = (wid, int(side))
            len_mm = feet_to_mm(L)
            if key not in by_key:
                by_key[key] = {
                    "wall": wall,
                    "wall_id_val": wid,
                    "side": side,
                    "edge_len_mm": len_mm,
                }
            else:
                by_key[key]["edge_len_mm"] += len_mm

    targets = list(by_key.values())
    targets.sort(key=lambda t: (t["wall_id_val"], int(t["side"])))
    return targets


def _resolve_wall_targets_room_finish(doc, region):
    min_edge_ft = mm_to_feet(40.0)
    opt = SpatialElementBoundaryOptions()
    opt.SpatialElementBoundaryLocation = SpatialElementBoundaryLocation.Finish
    by_key = {}

    for room in region.rooms:
        seg_loops = room.GetBoundarySegments(opt)
        if not seg_loops:
            continue
        for seg_list in seg_loops:
            for seg in seg_list:
                eid = seg.ElementId
                if eid is None or eid == ElementId.InvalidElementId:
                    continue
                elem = doc.GetElement(eid)
                if not _is_sweepable_wall(elem):
                    continue
                c = seg.GetCurve()
                if c is None or c.Length < min_edge_ft:
                    continue
                p0 = c.GetEndPoint(0)
                p1 = c.GetEndPoint(1)
                a = (float(p0.X), float(p0.Y))
                b = (float(p1.X), float(p1.Y))
                e_dir, n_in, L = _inward_normal_on_edge(a, b, region.outer_pts, region.holes)
                if e_dir is None:
                    continue
                mid = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))
                w_dir, n_ext = _wall_direction_and_ext_normal(elem, mid)
                if w_dir is None or n_ext is None:
                    continue
                par_dot = abs(e_dir[0] * w_dir[0] + e_dir[1] * w_dir[1])
                if par_dot < 0.85:
                    continue
                face_dot = n_in[0] * n_ext[0] + n_in[1] * n_ext[1]
                if abs(face_dot) < 0.75:
                    continue
                side = WallSide.Exterior if face_dot >= 0.0 else WallSide.Interior
                wid = get_id_val(elem.Id)
                key = (wid, int(side))
                len_mm = feet_to_mm(c.Length)
                if key not in by_key:
                    by_key[key] = {
                        "wall": elem,
                        "wall_id_val": wid,
                        "side": side,
                        "edge_len_mm": len_mm,
                    }
                else:
                    by_key[key]["edge_len_mm"] += len_mm

    targets = list(by_key.values())
    targets.sort(key=lambda t: (t["wall_id_val"], int(t["side"])))
    return targets


def compute_room_sweep_targets(doc, view, rooms, mode=MODE_VISIBLE_WALLS,
                               include_columns=True, include_separators=True):
    """Compute RoomSweepTarget list for all input rooms.

    Returns (targets, failed_list).
    """
    regions, failed = compute_room_regions(
        doc,
        view,
        rooms,
        mode=mode,
        include_columns=include_columns,
        include_separators=include_separators,
        fallback_to_room_boundary=True,
    )

    wall_index = VisibleWallIndex(doc, view) if mode == MODE_VISIBLE_WALLS else None
    targets = []
    for reg in regions:
        if mode == MODE_VISIBLE_WALLS and wall_index is not None and reg.source_note == u"visible_walls":
            wt = _resolve_wall_targets_visible_mode(reg, wall_index)
        else:
            wt = _resolve_wall_targets_room_finish(doc, reg)
        if not wt:
            failed.append((reg.primary_room, u"Không tìm thấy tường hợp lệ bao quanh Room"))
            continue
        targets.append(RoomSweepTarget(reg, wt))

    return targets, failed
