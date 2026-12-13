# -*- coding: utf-8 -*-
"""In-place Railing Path Synchronizer & ExtensibleStorage Room Linker (Revit 2024).

Updates existing Railings IN-PLACE when a Room's walls change or a Door/Window
moves, preserving ElementId, Dimensions, and Tags:
  1. Tries SketchEditScope with direct ModelCurve.SetGeometryCurve() when supported
     (preserving individual sketch line IDs and endpoint references for Dimensions).
  2. Falls back cleanly to native Railing.SetPath(CurveLoop) with aligned chain
     direction so Railing / TopRail / HandRail ElementIds and Tags/Dims stay intact.
"""
from __future__ import division, print_function

from System import Guid, String
from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    Curve,
    CylindricalFace,
    Dimension,
    DimensionType,
    Edge,
    ElementClassFilter,
    ElementId,
    FailureProcessingResult,
    FailureSeverity,
    FilteredElementCollector,
    GeometryInstance,
    Grid,
    IFailuresPreprocessor,
    Line,
    ModelCurve,
    Options,
    PlanarFace,
    ReferenceArray,
    ReferencePlane,
    Sketch,
    SketchEditScope,
    Solid,
    SubTransaction,
    Transaction,
    TransactionGroup,
    ViewDetailLevel,
    XYZ,
)
from Autodesk.Revit.DB.Architecture import Railing
from Autodesk.Revit.DB.ExtensibleStorage import (
    AccessLevel,
    Entity,
    Schema,
    SchemaBuilder,
)

from boundary_engine import (
    _point_to_segment_dist,
    cycle_area,
    point_in_region,
    poly_bbox,
)
from railing_engine import (
    RailingFailuresPreprocessor,
    _dist2d,
    _set_railing_base_offset,
    _simplify_chain_points,
    chain_to_revit_curveloop,
    chain_total_length,
    feet_to_mm,
    get_id_val,
    get_type_name,
    mm_to_feet,
)


# ---------------------------------------------------------------------------
# ExtensibleStorage Schema for Room <-> Railing linking
# ---------------------------------------------------------------------------

_SCHEMA_GUID = Guid("D4F8A21C-7B39-4E52-A16D-9C3B5E82F704")
_SCHEMA_NAME = "ThicUonCoCa_AutoRailingLink"
_FIELD_ROOM_UIDS = "RoomUniqueIds"
_FIELD_ROOM_LABELS = "RoomLabels"


def _get_or_create_schema():
    schema = Schema.Lookup(_SCHEMA_GUID)
    if schema is not None:
        return schema
    sb = SchemaBuilder(_SCHEMA_GUID)
    sb.SetReadAccessLevel(AccessLevel.Public)
    sb.SetWriteAccessLevel(AccessLevel.Public)
    sb.SetSchemaName(_SCHEMA_NAME)
    sb.AddSimpleField(_FIELD_ROOM_UIDS, String)
    sb.AddSimpleField(_FIELD_ROOM_LABELS, String)
    return sb.Finish()


def read_railing_link(railing):
    """Return {'room_uids': [...], 'labels': ...} or None."""
    try:
        schema = Schema.Lookup(_SCHEMA_GUID)
        if schema is None:
            return None
        entity = railing.GetEntity(schema)
        if not entity.IsValid():
            return None
        raw_uids = entity.Get[String](_FIELD_ROOM_UIDS)
        raw_labels = entity.Get[String](_FIELD_ROOM_LABELS)
        uids = [u.strip() for u in (raw_uids or u"").split(u",") if u.strip()]
        if not uids:
            return None
        return {
            "room_uids": uids,
            "labels": raw_labels or u"",
        }
    except Exception:
        return None


def write_railing_link(railing, region):
    """Persist Room UniqueId(s) onto a Railing via ExtensibleStorage."""
    try:
        schema = _get_or_create_schema()
        entity = Entity(schema)
        entity.Set[String](_FIELD_ROOM_UIDS, String(u",".join(region.room_unique_ids)))
        entity.Set[String](_FIELD_ROOM_LABELS, String(region.label))
        railing.SetEntity(entity)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Existing Railing Inspection & 2D Polyline Comparison
# ---------------------------------------------------------------------------

def get_railing_base_offset_ft(railing):
    for pname in ("STAIRS_RAILING_HEIGHT_OFFSET", "RAILING_SYSTEM_BASE_OFFSET_PARAM"):
        bip = getattr(BuiltInParameter, pname, None)
        if bip is None:
            continue
        try:
            p = railing.get_Parameter(bip)
            if p is not None and p.HasValue:
                return float(p.AsDouble())
        except Exception:
            pass
    return 0.0


def get_railing_type_name(doc, railing):
    try:
        t = doc.GetElement(railing.GetTypeId())
        if t is not None:
            return get_type_name(t, u"")
    except Exception:
        pass
    return u""


def _is_freestanding_railing(railing):
    """Return True if railing is NOT hosted on a Stair, Ramp, or Floor."""
    try:
        if getattr(railing, "HasHost", False):
            return False
    except Exception:
        pass
    try:
        hid = getattr(railing, "HostId", None)
        if hid is not None and hid != ElementId.InvalidElementId:
            return False
    except Exception:
        pass
    return True


def _curve_to_xy_seq(c):
    try:
        if isinstance(c, Line):
            seq = [c.GetEndPoint(0), c.GetEndPoint(1)]
        else:
            seq = list(c.Tessellate())
    except Exception:
        try:
            seq = [c.GetEndPoint(0), c.GetEndPoint(1)]
        except Exception:
            return []
    out = []
    min_step = mm_to_feet(1.0)
    for p in seq:
        q = (float(p.X), float(p.Y))
        if not out or _dist2d(out[-1], q) > min_step:
            out.append(q)
    return out


def extract_railing_path_2d(railing):
    """Extract (pts_xy, is_closed) from an existing Revit Railing via GetPath().

    Note: Revit Railing.GetPath() returns IList<Curve> (not CurveLoop), and individual
    curves may not be strictly ordered/oriented head-to-tail for hand-sketched railings.
    """
    try:
        raw_curves = railing.GetPath()
    except Exception:
        return None, False
    if raw_curves is None:
        return None, False

    has_is_open = hasattr(raw_curves, "IsOpen")
    curve_seqs = []
    for c in raw_curves:
        seq = _curve_to_xy_seq(c)
        if len(seq) >= 2:
            curve_seqs.append(seq)
    if not curve_seqs:
        return None, False

    # Stitch curves head-to-tail in case GetPath() returns unordered/flipped segments
    join_tol = mm_to_feet(5.0)
    pts = list(curve_seqs[0])
    remaining = curve_seqs[1:]
    while remaining:
        matched_idx = None
        prepend = False
        reverse_seg = False
        best_d = join_tol

        head = pts[0]
        tail = pts[-1]
        for idx, seq in enumerate(remaining):
            d_t0 = _dist2d(tail, seq[0])
            if d_t0 <= best_d:
                best_d = d_t0
                matched_idx = idx
                prepend = False
                reverse_seg = False
            d_t1 = _dist2d(tail, seq[-1])
            if d_t1 <= best_d:
                best_d = d_t1
                matched_idx = idx
                prepend = False
                reverse_seg = True
            d_h1 = _dist2d(head, seq[-1])
            if d_h1 <= best_d:
                best_d = d_h1
                matched_idx = idx
                prepend = True
                reverse_seg = False
            d_h0 = _dist2d(head, seq[0])
            if d_h0 <= best_d:
                best_d = d_h0
                matched_idx = idx
                prepend = True
                reverse_seg = True

        if matched_idx is None:
            # Fallback: append next curve in given order
            seq = remaining.pop(0)
            pts.extend(seq)
            continue

        seq = remaining.pop(matched_idx)
        if reverse_seg:
            seq = list(reversed(seq))
        if prepend:
            pts = seq[:-1] + pts
        else:
            pts.extend(seq[1:])

    if has_is_open:
        is_closed = not raw_curves.IsOpen()
    else:
        is_closed = (len(pts) >= 4 and _dist2d(pts[0], pts[-1]) <= mm_to_feet(3.0))

    if is_closed and len(pts) > 1 and _dist2d(pts[0], pts[-1]) <= mm_to_feet(3.0):
        pts.pop()

    pts = _simplify_chain_points(pts, is_closed, min_seg_ft=mm_to_feet(2.0))
    if (is_closed and len(pts) < 3) or (not is_closed and len(pts) < 2):
        return None, False
    return pts, is_closed


def collect_existing_railings(doc, level_ids):
    """Collect freestanding Railings on target levels with their 2D path & link info."""
    level_val_set = set(get_id_val(lid) for lid in level_ids)
    items = []
    for r in FilteredElementCollector(doc).OfClass(Railing).WhereElementIsNotElementType():
        if not _is_freestanding_railing(r):
            continue
        try:
            lid = r.LevelId
            if lid is None or lid == ElementId.InvalidElementId:
                p_lvl = r.get_Parameter(BuiltInParameter.STAIRS_RAILING_BASE_LEVEL_PARAM)
                if p_lvl and p_lvl.HasValue:
                    lid = p_lvl.AsElementId()
            if lid is None or get_id_val(lid) not in level_val_set:
                continue
        except Exception:
            continue

        pts, is_closed = extract_railing_path_2d(r)
        if pts is None:
            continue

        items.append({
            "elem": r,
            "id_val": get_id_val(r.Id),
            "level_val": get_id_val(lid),
            "type_id": r.GetTypeId(),
            "type_name": get_railing_type_name(doc, r),
            "offset_mm": round(feet_to_mm(get_railing_base_offset_ft(r)), 1),
            "pts": pts,
            "is_closed": is_closed,
            "length_ft": chain_total_length(pts, is_closed),
            "bbox": poly_bbox(pts),
            "link": read_railing_link(r),
        })
    return items


def _sample_polyline_points(pts, is_closed, step_mm=250.0):
    """Return dense sample points along a polyline (always includes vertices & midpoints)."""
    step_ft = mm_to_feet(step_mm)
    out = []
    n = len(pts)
    seg_cnt = n if is_closed else (n - 1)
    for i in range(seg_cnt):
        a = pts[i]
        b = pts[(i + 1) % n]
        out.append(a)
        L = _dist2d(a, b)
        n_sub = max(2, int(L / step_ft) + 1)
        for k in range(1, n_sub):
            t = float(k) / float(n_sub)
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    if not is_closed and n > 0:
        out.append(pts[-1])
    return out


def _point_to_polyline_dist(pt, pts, is_closed):
    px, py = pt
    best = 1e18
    n = len(pts)
    seg_cnt = n if is_closed else (n - 1)
    for i in range(seg_cnt):
        a = pts[i]
        b = pts[(i + 1) % n]
        d = _point_to_segment_dist(px, py, a[0], a[1], b[0], b[1])
        if d < best:
            best = d
    return best


def _chain_hausdorff_ft(pts_a, closed_a, pts_b, closed_b):
    """Symmetric max distance between two 2D polylines."""
    max_d = 0.0
    for src_pts, src_c, dst_pts, dst_c in (
        (pts_a, closed_a, pts_b, closed_b),
        (pts_b, closed_b, pts_a, closed_a),
    ):
        n = len(src_pts)
        seg_cnt = n if src_c else (n - 1)
        for i in range(seg_cnt):
            a = src_pts[i]
            b = src_pts[(i + 1) % n]
            d0 = _point_to_polyline_dist(a, dst_pts, dst_c)
            if d0 > max_d:
                max_d = d0
            mid = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))
            dm = _point_to_polyline_dist(mid, dst_pts, dst_c)
            if dm > max_d:
                max_d = dm
        if not src_c and n > 0:
            de = _point_to_polyline_dist(src_pts[-1], dst_pts, dst_c)
            if de > max_d:
                max_d = de
    return max_d


def chains_almost_equal(pts_a, closed_a, pts_b, closed_b, tol_mm=2.0):
    """Return True if two 2D chains match in shape, openness, and endpoints within tol_mm."""
    if bool(closed_a) != bool(closed_b):
        return False
    tol_ft = mm_to_feet(tol_mm)
    len_a = chain_total_length(pts_a, closed_a)
    len_b = chain_total_length(pts_b, closed_b)
    if abs(len_a - len_b) > max(tol_ft * 2.0, mm_to_feet(3.0)):
        return False
    if not closed_a:
        # Endpoints must match (in either direction)
        d_fwd = max(_dist2d(pts_a[0], pts_b[0]), _dist2d(pts_a[-1], pts_b[-1]))
        d_rev = max(_dist2d(pts_a[0], pts_b[-1]), _dist2d(pts_a[-1], pts_b[0]))
        if min(d_fwd, d_rev) > tol_ft:
            return False
    return _chain_hausdorff_ft(pts_a, closed_a, pts_b, closed_b) <= tol_ft


def align_chain_to_existing(new_pts, new_closed, old_pts, old_closed):
    """Orient new_pts (and rotate start vertex if closed) to match old_pts direction.

    Keeping start->end direction identical preserves start/end face references for Dimensions.
    """
    pts = list(new_pts)
    if not pts or not old_pts:
        return pts

    if new_closed and old_closed and len(pts) >= 3 and len(old_pts) >= 3:
        if cycle_area(pts) * cycle_area(old_pts) < 0.0:
            pts.reverse()
        best_idx = 0
        best_d = 1e18
        for i, p in enumerate(pts):
            d = _dist2d(p, old_pts[0])
            if d < best_d:
                best_d = d
                best_idx = i
        if best_idx > 0:
            pts = pts[best_idx:] + pts[:best_idx]
        return pts

    if (not new_closed) and (not old_closed) and len(pts) >= 2 and len(old_pts) >= 2:
        d_fwd = _dist2d(pts[0], old_pts[0]) + _dist2d(pts[-1], old_pts[-1])
        d_rev = _dist2d(pts[0], old_pts[-1]) + _dist2d(pts[-1], old_pts[0])
        if d_rev + mm_to_feet(5.0) < d_fwd:
            pts.reverse()
    return pts


def _chain_overlap_score(pts_a, closed_a, pts_b, closed_b, near_mm=300.0):
    """Compute similarity score in [0, 1] + inverse Hausdorff tie-breaker for matching
    an existing railing to a newly computed target chain (even after wall/door shift).
    """
    near_ft = mm_to_feet(near_mm)
    samp_a = _sample_polyline_points(pts_a, closed_a, step_mm=200.0)
    samp_b = _sample_polyline_points(pts_b, closed_b, step_mm=200.0)
    if not samp_a or not samp_b:
        return 0.0

    hit_a = sum(1 for p in samp_a if _point_to_polyline_dist(p, pts_b, closed_b) <= near_ft)
    hit_b = sum(1 for p in samp_b if _point_to_polyline_dist(p, pts_a, closed_a) <= near_ft)
    ratio = 0.5 * (hit_a / float(len(samp_a)) + hit_b / float(len(samp_b)))
    hd = _chain_hausdorff_ft(pts_a, closed_a, pts_b, closed_b)
    # Small tie-breaker preferring smaller Hausdorff distance
    bonus = 1.0 / (1.0 + hd)
    return ratio * 10.0 + bonus


def _railing_fits_room_boundary(item, region, dist_tol_mm=200.0):
    """Return match ratio in [0, 1] indicating how well an unlinked existing railing
    lies along the finish perimeter of `region`.
    """
    reg_bb = poly_bbox(region.outer_pts)
    rbb = item["bbox"]
    pad = mm_to_feet(dist_tol_mm + 50.0)
    if (rbb[2] < reg_bb[0] - pad or rbb[0] > reg_bb[2] + pad or
            rbb[3] < reg_bb[1] - pad or rbb[1] > reg_bb[3] + pad):
        return 0.0

    tol_ft = mm_to_feet(dist_tol_mm)
    samples = _sample_polyline_points(item["pts"], item["is_closed"], step_mm=250.0)
    if not samples:
        return 0.0

    hits = 0
    for pt in samples:
        # Must be close to one of the room's boundary loops
        best_d = 1e18
        for poly in region.all_polys:
            d = _point_to_polyline_dist(pt, poly, True)
            if d < best_d:
                best_d = d
        if best_d <= tol_ft:
            hits += 1
        elif point_in_region(pt, region.outer_pts, region.holes) and best_d <= mm_to_feet(400.0):
            hits += 0.5
    return hits / float(len(samples))


# ---------------------------------------------------------------------------
# Room-to-Existing-Railing Matching & Status Inspection
# ---------------------------------------------------------------------------

def inspect_railing_targets(doc, targets, bulk_type_name=None, bulk_offset_mm=0.0):
    """Match each RoomRailingTarget's chains against existing freestanding Railings on
    the same Level (ExtensibleStorage link first, geometric perimeter match second).

    Returns dict: target_idx -> {
        'state': u'Tạo mới' | u'Cần cập nhật' | u'Đã khớp',
        'actionable': bool,
        'chain_plans': [
            {
                'chain_idx': int,
                'chain': dict,
                'aligned_pts': [...],
                'aligned_loop': CurveLoop,
                'existing_item': dict or None,
                'action': 'create' | 'update_path' | 'unchanged',
            }, ...
        ],
        'orphan_items': [item_dict, ...],
        'matched_count': int,
        'update_count': int,
        'create_count': int,
        'suggested_type_name': unicode or None,
        'suggested_offset_mm': float,
    }
    """
    if not targets:
        return {}

    level_ids = set(t.level_id for t in targets)
    all_existing = collect_existing_railings(doc, level_ids)

    by_target = dict((idx, []) for idx in range(len(targets)))
    claimed_ids = set()

    # Pass 1: ExtensibleStorage RoomUniqueIds match
    for idx, target in enumerate(targets):
        reg_uids = set(target.region.room_unique_ids)
        lvl_val = get_id_val(target.level_id)
        for item in all_existing:
            if item["id_val"] in claimed_ids:
                continue
            if item["level_val"] != lvl_val:
                continue
            link = item["link"]
            if link is None:
                continue
            if reg_uids.intersection(set(link["room_uids"])):
                by_target[idx].append(item)
                claimed_ids.add(item["id_val"])

    # Pass 2: Geometric perimeter match for unlinked pre-drawn railings
    for item in all_existing:
        if item["id_val"] in claimed_ids:
            continue
        # Do not steal a railing explicitly linked to another existing room
        if item["link"] is not None:
            continue
        best_idx = None
        best_ratio = 0.0
        for idx, target in enumerate(targets):
            if get_id_val(target.level_id) != item["level_val"]:
                continue
            ratio = _railing_fits_room_boundary(item, target.region, dist_tol_mm=200.0)
            if ratio >= 0.70 and ratio > best_ratio:
                best_ratio = ratio
                best_idx = idx
        if best_idx is not None:
            by_target[best_idx].append(item)
            claimed_ids.add(item["id_val"])

    # Pass 3: Pair new chains 1-to-1 with existing railings per Room
    status_map = {}
    for idx, target in enumerate(targets):
        existing_list = by_target[idx]
        chains = target.chains

        # Compute all pair scores (chain_i, existing_j)
        pair_scores = []
        for ci, ch in enumerate(chains):
            for ei, item in enumerate(existing_list):
                sc = _chain_overlap_score(ch["points"], ch["is_closed"], item["pts"], item["is_closed"])
                pair_scores.append((sc, ci, ei))
        pair_scores.sort(key=lambda x: -x[0])

        matched_c = {}
        used_e = set()
        for sc, ci, ei in pair_scores:
            if ci in matched_c or ei in used_e:
                continue
            # Accept pair if linked to this room (always reuse existing railing IDs)
            # or geometrically overlapping with room walls
            item = existing_list[ei]
            if item["link"] is not None or sc >= 2.5:
                matched_c[ci] = item
                used_e.add(ei)

        chain_plans = []
        create_cnt = 0
        update_cnt = 0
        unchanged_cnt = 0

        for ci, ch in enumerate(chains):
            item = matched_c.get(ci)
            if item is None:
                chain_plans.append({
                    "chain_idx": ci,
                    "chain": ch,
                    "aligned_pts": list(ch["points"]),
                    "aligned_loop": ch["curve_loop"],
                    "existing_item": None,
                    "action": u"create",
                })
                create_cnt += 1
            else:
                aligned_pts = align_chain_to_existing(
                    ch["points"], ch["is_closed"], item["pts"], item["is_closed"]
                )
                aligned_loop = chain_to_revit_curveloop(aligned_pts, ch["is_closed"], target.z_elev)
                if aligned_loop is None:
                    aligned_pts = list(ch["points"])
                    aligned_loop = ch["curve_loop"]
                same_geom = chains_almost_equal(
                    aligned_pts, ch["is_closed"], item["pts"], item["is_closed"], tol_mm=2.0
                )
                act = u"unchanged" if same_geom else u"update_path"
                if same_geom:
                    unchanged_cnt += 1
                else:
                    update_cnt += 1
                chain_plans.append({
                    "chain_idx": ci,
                    "chain": ch,
                    "aligned_pts": aligned_pts,
                    "aligned_loop": aligned_loop,
                    "existing_item": item,
                    "action": act,
                })

        # Unmatched existing railings belonging to this room become orphans
        # (only auto-delete orphans that were created/linked by this tool)
        orphan_items = [
            existing_list[ei]
            for ei in range(len(existing_list))
            if ei not in used_e and existing_list[ei]["link"] is not None
        ]

        # Suggest existing type / offset when room already has railings
        sug_type = bulk_type_name
        sug_offset = float(bulk_offset_mm)
        if existing_list:
            first_ex = existing_list[0]
            if first_ex.get("type_name"):
                sug_type = first_ex["type_name"]
            sug_offset = float(first_ex.get("offset_mm", 0.0))

        # Determine Room display status
        if not existing_list:
            state = u"Tạo mới"
            actionable = True
        elif create_cnt > 0 or update_cnt > 0 or len(orphan_items) > 0:
            state = u"Cần cập nhật"
            actionable = True
        else:
            state = u"Đã khớp"
            actionable = False

        status_map[idx] = {
            "state": state,
            "actionable": actionable,
            "chain_plans": chain_plans,
            "orphan_items": orphan_items,
            "matched_count": unchanged_cnt + update_cnt,
            "unchanged_count": unchanged_cnt,
            "update_count": update_cnt,
            "create_count": create_cnt,
            "suggested_type_name": sug_type,
            "suggested_offset_mm": sug_offset,
        }

    return status_map


# ---------------------------------------------------------------------------
# In-Place Railing Path Updater (Preserves ElementId, Dimensions & Tags)
# ---------------------------------------------------------------------------

def _project_pt_to_plane(pt, plane):
    n = plane.Normal
    o = plane.Origin
    if abs(n.Z) > 1e-6:
        z = o.Z - (n.X * (pt.X - o.X) + n.Y * (pt.Y - o.Y)) / n.Z
        return XYZ(pt.X, pt.Y, z)
    diff = pt - o
    return pt - n.Multiply(diff.DotProduct(n))


def _project_line_to_plane(curve, plane):
    p0 = _project_pt_to_plane(curve.GetEndPoint(0), plane)
    p1 = _project_pt_to_plane(curve.GetEndPoint(1), plane)
    return Line.CreateBound(p0, p1)


def _find_railing_sketch_id(doc, railing):
    sid = getattr(railing, "SketchId", None)
    if sid is not None and sid != ElementId.InvalidElementId:
        return sid
    try:
        dep = railing.GetDependentElements(ElementClassFilter(Sketch))
        if dep and dep.Count > 0:
            return dep[0]
    except Exception:
        pass
    return ElementId.InvalidElementId


def _order_sketch_model_curves(model_curves, ref_pts):
    """Order existing sketch ModelCurves so they follow ref_pts from start to end."""
    if len(model_curves) <= 1 or not ref_pts:
        return list(model_curves)

    # Extract 2D endpoints
    items = []
    for mc in model_curves:
        c = mc.GeometryCurve
        if c is None:
            continue
        p0 = c.GetEndPoint(0)
        p1 = c.GetEndPoint(1)
        items.append((mc, (float(p0.X), float(p0.Y)), (float(p1.X), float(p1.Y))))
    if len(items) != len(model_curves):
        return list(model_curves)

    # Start from curve having endpoint closest to ref_pts[0]
    best_i = 0
    best_d = 1e18
    best_rev = False
    for idx, (_, a, b) in enumerate(items):
        da = _dist2d(a, ref_pts[0])
        db = _dist2d(b, ref_pts[0])
        if da < best_d:
            best_d = da
            best_i = idx
            best_rev = False
        if db < best_d:
            best_d = db
            best_i = idx
            best_rev = True

    used = set([best_i])
    mc0, a0, b0 = items[best_i]
    ordered = [mc0]
    cur_end = a0 if best_rev else b0

    while len(ordered) < len(items):
        nxt_i = None
        nxt_d = 1e18
        nxt_end = None
        for idx, (_, a, b) in enumerate(items):
            if idx in used:
                continue
            da = _dist2d(a, cur_end)
            db = _dist2d(b, cur_end)
            if da < nxt_d:
                nxt_d = da
                nxt_i = idx
                nxt_end = b
            if db < nxt_d:
                nxt_d = db
                nxt_i = idx
                nxt_end = a
        if nxt_i is None:
            break
        used.add(nxt_i)
        ordered.append(items[nxt_i][0])
        cur_end = nxt_end

    return ordered


def _try_update_via_sketch_scope(doc, railing, new_curve_loop, old_pts):
    """Attempt in-place SketchEditScope edit (preserving individual ModelCurve IDs when
    segment count matches). MUST be called outside any active Transaction.
    Returns True on success, False if unsupported or failed (caller should fallback to SetPath).
    """
    sketch_id = _find_railing_sketch_id(doc, railing)
    if sketch_id is None or sketch_id == ElementId.InvalidElementId:
        return False

    try:
        if not SketchEditScope.IsSketchEditingSupported(sketch_id):
            return False
    except Exception:
        return False

    sketch = doc.GetElement(sketch_id)
    if sketch is None or sketch.SketchPlane is None:
        return False

    sketch_plane = sketch.SketchPlane
    plane = sketch_plane.GetPlane()
    new_curves = [_project_line_to_plane(c, plane) for c in new_curve_loop]
    if not new_curves:
        return False

    scope = SketchEditScope(doc, u"Cập nhật Sketch Railing giữ nguyên Dim & Tag")
    try:
        scope.Start(sketch_id)
    except Exception:
        return False

    try:
        t = Transaction(doc, u"Chỉnh sửa đường Path Railing")
        t.Start()
        try:
            opts = t.GetFailureHandlingOptions()
            opts.SetFailuresPreprocessor(RailingFailuresPreprocessor())
            opts.SetClearAfterRollback(True)
            t.SetFailureHandlingOptions(opts)

            old_mcs = []
            for eid in sketch.GetAllElements():
                e = doc.GetElement(eid)
                if not isinstance(e, ModelCurve):
                    continue
                if e.Category is None:
                    continue
                if get_id_val(e.Category.Id) != int(BuiltInCategory.OST_SketchLines):
                    continue
                old_mcs.append(e)

            in_place_ok = False
            # Best case: same number of segments -> modify each ModelCurve in-place
            # so every SketchLine keeps its exact ElementId & Dimension reference!
            if len(old_mcs) == len(new_curves):
                ordered_mcs = _order_sketch_model_curves(old_mcs, old_pts)
                st = SubTransaction(doc)
                st.Start()
                try:
                    tol_same = mm_to_feet(0.2)
                    for mc, nc in zip(ordered_mcs, new_curves):
                        oc = mc.GeometryCurve
                        if oc is not None:
                            op0 = oc.GetEndPoint(0)
                            op1 = oc.GetEndPoint(1)
                            np0 = nc.GetEndPoint(0)
                            np1 = nc.GetEndPoint(1)
                            d_fwd = max(op0.DistanceTo(np0), op1.DistanceTo(np1))
                            d_rev = max(op0.DistanceTo(np1), op1.DistanceTo(np0))
                            if min(d_fwd, d_rev) <= tol_same:
                                continue
                        mc.SetGeometryCurve(nc, True)
                    st.Commit()
                    in_place_ok = True
                except Exception:
                    try:
                        if st.HasStarted():
                            st.RollBack()
                    except Exception:
                        pass
                    in_place_ok = False

            if not in_place_ok:
                old_ids = List[ElementId]()
                for mc in old_mcs:
                    old_ids.Add(mc.Id)
                if old_ids.Count > 0:
                    doc.Delete(old_ids)
                for nc in new_curves:
                    doc.Create.NewModelCurve(nc, sketch_plane)

            t.Commit()
        except Exception:
            if t.HasStarted():
                t.RollBack()
            raise

        scope.Commit(RailingFailuresPreprocessor())
        return True
    except Exception:
        try:
            if scope.IsActive:
                scope.Cancel()
        except Exception:
            pass
        return False


# ---------------------------------------------------------------------------
# Dimension Preservation (Snapshot before SetPath -> Auto-Restore after)
# ---------------------------------------------------------------------------

def _get_railing_member_map(doc, railing):
    """Return dict {elem_id_val: (elem, role)} for Railing + TopRail + HandRails + dependents."""
    members = {}
    if railing is None:
        return members
    members[get_id_val(railing.Id)] = (railing, u"railing")

    try:
        tr_id = getattr(railing, "TopRail", None)
        if tr_id is not None and tr_id != ElementId.InvalidElementId:
            tr = doc.GetElement(tr_id)
            if tr is not None:
                members[get_id_val(tr_id)] = (tr, u"top_rail")
    except Exception:
        pass

    try:
        hr_ids = railing.GetHandRails()
        if hr_ids:
            for hid in hr_ids:
                hr = doc.GetElement(hid)
                if hr is not None:
                    members[get_id_val(hid)] = (hr, u"hand_rail")
    except Exception:
        pass

    try:
        dep_ids = railing.GetDependentElements(None)
        if dep_ids:
            for did in dep_ids:
                dval = get_id_val(did)
                if dval in members:
                    continue
                el = doc.GetElement(did)
                if el is None or isinstance(el, Dimension) or isinstance(el, Sketch):
                    continue
                members[dval] = (el, u"dependent")
    except Exception:
        pass

    return members


def _ref_proj_t_from_geom(doc, ref, origin, d_dir):
    """Try to extract exact projection coordinate t = (pt - origin) . d_dir from ref geometry."""
    try:
        elem = doc.GetElement(ref.ElementId)
        if elem is None:
            return None, None
        gobj = elem.GetGeometryObjectFromReference(ref)
        if gobj is None:
            if isinstance(elem, ReferencePlane):
                pt = elem.BubbleEnd
                return (pt - origin).DotProduct(d_dir), (float(pt.X), float(pt.Y))
            if isinstance(elem, Grid) and elem.Curve is not None:
                pt = elem.Curve.Evaluate(0.5, True)
                return (pt - origin).DotProduct(d_dir), (float(pt.X), float(pt.Y))
            return None, None

        if isinstance(gobj, PlanarFace):
            pt = gobj.Origin
            return (pt - origin).DotProduct(d_dir), (float(pt.X), float(pt.Y))
        if isinstance(gobj, CylindricalFace):
            pt = gobj.Origin
            return (pt - origin).DotProduct(d_dir), (float(pt.X), float(pt.Y))
        if isinstance(gobj, Edge):
            c = gobj.AsCurve()
            if c is not None:
                pt = c.Evaluate(0.5, True)
                return (pt - origin).DotProduct(d_dir), (float(pt.X), float(pt.Y))
        if isinstance(gobj, Curve):
            pt = gobj.Evaluate(0.5, True)
            return (pt - origin).DotProduct(d_dir), (float(pt.X), float(pt.Y))
    except Exception:
        pass
    return None, None


def _compute_dim_witness_ts(dim, origin, d_dir):
    """Compute witness line coordinates along d_dir from dim.Origin/Value or dim.Segments."""
    ts = []
    try:
        n_seg = dim.NumberOfSegments
        if n_seg == 0:
            val = dim.Value
            org = dim.Origin
            if val is not None and org is not None:
                tm = (org - origin).DotProduct(d_dir)
                ts = [tm - 0.5 * float(val), tm + 0.5 * float(val)]
        else:
            raw = []
            for seg in dim.Segments:
                val = seg.Value
                org = seg.Origin
                if val is None or org is None:
                    continue
                tm = (org - origin).DotProduct(d_dir)
                raw.append((tm - 0.5 * float(val), tm + 0.5 * float(val)))
            if raw:
                raw.sort(key=lambda pair: pair[0])
                ts = [raw[0][0]]
                for a, b in raw:
                    if abs(a - ts[-1]) > mm_to_feet(1.0):
                        ts.append(a)
                    ts.append(b)
    except Exception:
        ts = []
    return ts


def _map_old_railing_ref_to_new_target(old_t, origin, d_dir, old_pts, old_closed, new_pts, new_closed):
    """Given a witness coordinate old_t along d_dir on the OLD railing path, compute the
    expected (target_t, target_xy) on the NEW railing path after wall/door movement.
    """
    # Vertical dimension (section/elevation measuring railing height) -> Z unchanged
    if abs(d_dir.Z) > 0.5:
        px = origin.X + d_dir.X * old_t
        py = origin.Y + d_dir.Y * old_t
        return old_t, (px, py)

    dl = (d_dir.X * d_dir.X + d_dir.Y * d_dir.Y) ** 0.5
    if dl <= 1e-7:
        return old_t, (origin.X, origin.Y)
    dx2, dy2 = d_dir.X / dl, d_dir.Y / dl
    wx2, wy2 = -dy2, dx2  # witness-line direction (perpendicular to dim direction)

    p_on_dim = (origin.X + dx2 * old_t, origin.Y + dy2 * old_t)
    w_dim = (p_on_dim[0] - origin.X) * wx2 + (p_on_dim[1] - origin.Y) * wy2

    def _seg_list(pts, is_closed):
        out = []
        n = len(pts)
        cnt = n if is_closed else (n - 1)
        for i in range(cnt):
            a = pts[i]
            b = pts[(i + 1) % n]
            sx, sy = b[0] - a[0], b[1] - a[1]
            L = (sx * sx + sy * sy) ** 0.5
            if L <= 1e-6:
                continue
            ux, uy = sx / L, sy / L
            out.append((i, a, b, (ux, uy), L))
        return out

    old_segs = _seg_list(old_pts, old_closed)
    new_segs = _seg_list(new_pts, new_closed)

    # Candidate A: Parallel-to-witness segment (face running along railing edge, e.g. Dim 976)
    best_seg = None
    for idx, a, b, (ux, uy), L in old_segs:
        if abs(ux * dx2 + uy * dy2) > 0.15:
            continue
        seg_t = ((0.5 * (a[0] + b[0]) - origin.X) * dx2 + (0.5 * (a[1] + b[1]) - origin.Y) * dy2)
        dt = abs(old_t - seg_t)
        if dt > mm_to_feet(120.0):
            continue
        wa = (a[0] - origin.X) * wx2 + (a[1] - origin.Y) * wy2
        wb = (b[0] - origin.X) * wx2 + (b[1] - origin.Y) * wy2
        w_lo, w_hi = min(wa, wb), max(wa, wb)
        w_dist = 0.0 if (w_lo <= w_dim <= w_hi) else min(abs(w_dim - w_lo), abs(w_dim - w_hi))
        score = (dt, w_dist)
        if best_seg is None or score < best_seg[0]:
            best_seg = (score, idx, a, b, seg_t, old_t - seg_t)

    # Candidate B: Endpoint / Corner vertex of railing (e.g. 150 mm Dim to door jamb)
    best_vtx = None
    n_old = len(old_pts)
    for vi, vp in enumerate(old_pts):
        vt = (vp[0] - origin.X) * dx2 + (vp[1] - origin.Y) * dy2
        dt = abs(old_t - vt)
        if dt > mm_to_feet(120.0):
            continue
        vw = (vp[0] - origin.X) * wx2 + (vp[1] - origin.Y) * wy2
        w_dist = abs(w_dim - vw)
        is_end = (not old_closed) and (vi == 0 or vi == n_old - 1)
        score = (0 if is_end else 1, dt, w_dist)
        if best_vtx is None or score < best_vtx[0]:
            best_vtx = (score, vi, is_end, vp, vt, old_t - vt)

    # Prefer segment match when face runs cleanly along a segment near the dim line;
    # prefer endpoint match when an open railing endpoint sits right at old_t.
    use_vtx = False
    if best_vtx is not None and best_seg is None:
        use_vtx = True
    elif best_vtx is not None and best_seg is not None:
        # If vertex is an open endpoint and closer (or within 20mm) in t and w_dist
        if best_vtx[2] and best_vtx[0][1] <= best_seg[0][0] + mm_to_feet(10.0) and best_vtx[0][2] < best_seg[0][1] + mm_to_feet(50.0):
            use_vtx = True

    if not use_vtx and best_seg is not None:
        _, old_idx, oa, ob, old_seg_t, off_t = best_seg
        omid = (0.5 * (oa[0] + ob[0]), 0.5 * (oa[1] + ob[1]))
        matched_new = None
        if len(new_segs) == len(old_segs):
            cand = new_segs[old_idx]
            if abs(cand[3][0] * dx2 + cand[3][1] * dy2) <= 0.15:
                matched_new = cand
        if matched_new is None:
            best_ns = None
            for cand in new_segs:
                if abs(cand[3][0] * dx2 + cand[3][1] * dy2) > 0.15:
                    continue
                na, nb = cand[1], cand[2]
                nmid = (0.5 * (na[0] + nb[0]), 0.5 * (na[1] + nb[1]))
                d_mid = _dist2d(omid, nmid)
                if best_ns is None or d_mid < best_ns[0]:
                    best_ns = (d_mid, cand)
            if best_ns is not None:
                matched_new = best_ns[1]

        if matched_new is not None:
            na, nb = matched_new[1], matched_new[2]
            new_seg_t = ((0.5 * (na[0] + nb[0]) - origin.X) * dx2 + (0.5 * (na[1] + nb[1]) - origin.Y) * dy2)
            # Closest point on new segment to p_on_dim
            sdx, sdy = nb[0] - na[0], nb[1] - na[1]
            sl2 = sdx * sdx + sdy * sdy
            if sl2 > 1e-12:
                u = ((p_on_dim[0] - na[0]) * sdx + (p_on_dim[1] - na[1]) * sdy) / sl2
                u = max(0.0, min(1.0, u))
                txy = (na[0] + u * sdx, na[1] + u * sdy)
            else:
                txy = na
            return new_seg_t + off_t, txy

    if best_vtx is not None:
        _, vi, is_end, ovp, _, off_t = best_vtx
        new_vp = None
        if not new_closed and len(new_pts) >= 2:
            if vi == 0:
                new_vp = new_pts[0]
            elif vi == n_old - 1:
                new_vp = new_pts[-1]
        if new_vp is None and len(new_pts) == len(old_pts):
            new_vp = new_pts[vi]
        if new_vp is None and new_pts:
            new_vp = min(new_pts, key=lambda p: _dist2d(p, ovp))
        if new_vp is not None:
            new_vt = (new_vp[0] - origin.X) * dx2 + (new_vp[1] - origin.Y) * dy2
            return new_vt + off_t, new_vp

    return old_t, p_on_dim


def _snapshot_affected_dimensions(doc, update_plans):
    """Find and snapshot all linear Dimensions across ALL views that reference any
    Railing (or its TopRail/HandRails) scheduled for path update.
    """
    if not update_plans:
        return []

    sub_id_to_plan = {}  # sub_eid_val -> (plan, role)
    for plan in update_plans:
        ex_elem = plan["existing_item"]["elem"]
        members = _get_railing_member_map(doc, ex_elem)
        for mid_val, (_, role) in members.items():
            sub_id_to_plan[mid_val] = (plan, role)

    if not sub_id_to_plan:
        return []

    snapshots = []
    for dim in FilteredElementCollector(doc).OfClass(Dimension).WhereElementIsNotElementType():
        try:
            view_id = dim.OwnerViewId
            if view_id is None or view_id == ElementId.InvalidElementId:
                continue
            curve = dim.Curve
            if not isinstance(curve, Line):
                continue
            refs = dim.References
            if refs is None or refs.Size < 2:
                continue

            has_affected = False
            for idx in range(refs.Size):
                r = refs.get_Item(idx)
                if r is not None and get_id_val(r.ElementId) in sub_id_to_plan:
                    has_affected = True
                    break
            if not has_affected:
                continue

            view = doc.GetElement(view_id)
            if view is None:
                continue

            origin = curve.Origin
            d_dir = curve.Direction.Normalize()
            witness_ts = _compute_dim_witness_ts(dim, origin, d_dir)

            # Extract each reference's coordinate and railing mapping
            ref_entries = []
            for idx in range(refs.Size):
                r = refs.get_Item(idx)
                eid_val = get_id_val(r.ElementId) if r is not None else -1
                proj_t, pt_xy = _ref_proj_t_from_geom(doc, r, origin, d_dir)
                plan_role = sub_id_to_plan.get(eid_val)
                ref_entries.append({
                    "orig_ref": r,
                    "is_railing": (plan_role is not None),
                    "plan": plan_role[0] if plan_role is not None else None,
                    "role": plan_role[1] if plan_role is not None else u"",
                    "old_t": proj_t,
                    "old_xy": pt_xy,
                })

            # Fill any missing old_t using witness_ts computed from dim.Origin & dim.Value
            if len(witness_ts) == len(ref_entries):
                used_wt = set()
                for entry in ref_entries:
                    if entry["old_t"] is not None:
                        best_wi = min(
                            range(len(witness_ts)),
                            key=lambda wi: abs(witness_ts[wi] - entry["old_t"]),
                        )
                        if abs(witness_ts[best_wi] - entry["old_t"]) <= mm_to_feet(5.0):
                            used_wt.add(best_wi)
                remaining_wt = [witness_ts[wi] for wi in range(len(witness_ts)) if wi not in used_wt]
                rem_iter = iter(remaining_wt)
                for entry in ref_entries:
                    if entry["old_t"] is None:
                        try:
                            entry["old_t"] = next(rem_iter)
                        except StopIteration:
                            entry["old_t"] = witness_ts[0] if witness_ts else 0.0

            # Compute expected new target (target_t, target_xy) for each railing reference
            for entry in ref_entries:
                if entry["is_railing"] and entry["old_t"] is not None:
                    plan = entry["plan"]
                    ex_item = plan["existing_item"]
                    t_new, xy_new = _map_old_railing_ref_to_new_target(
                        entry["old_t"],
                        origin,
                        d_dir,
                        ex_item["pts"],
                        ex_item["is_closed"],
                        plan["aligned_pts"],
                        plan["chain"]["is_closed"],
                    )
                    entry["target_t"] = t_new
                    entry["target_xy"] = xy_new
                else:
                    entry["target_t"] = entry["old_t"]
                    entry["target_xy"] = entry["old_xy"]

            # Save text/override/graphic properties
            overrides = None
            try:
                overrides = view.GetElementOverrides(dim.Id)
            except Exception:
                overrides = None

            seg_props = []
            single_props = None
            if dim.NumberOfSegments == 0:
                single_props = {
                    "value_override": getattr(dim, "ValueOverride", None),
                    "prefix": getattr(dim, "Prefix", None),
                    "suffix": getattr(dim, "Suffix", None),
                    "above": getattr(dim, "Above", None),
                    "below": getattr(dim, "Below", None),
                    "text_pos": getattr(dim, "TextPosition", None),
                    "origin": getattr(dim, "Origin", None),
                }
            else:
                for seg in dim.Segments:
                    seg_props.append({
                        "value_override": getattr(seg, "ValueOverride", None),
                        "prefix": getattr(seg, "Prefix", None),
                        "suffix": getattr(seg, "Suffix", None),
                        "above": getattr(seg, "Above", None),
                        "below": getattr(seg, "Below", None),
                        "text_pos": getattr(seg, "TextPosition", None),
                        "origin": getattr(seg, "Origin", None),
                    })

            # Create a finite bound line along dim.Curve for NewDimension
            if witness_ts and len(witness_ts) >= 2:
                t_a = min(witness_ts) - mm_to_feet(50.0)
                t_b = max(witness_ts) + mm_to_feet(50.0)
            else:
                t_a = -1.0
                t_b = 1.0
            if abs(t_b - t_a) < mm_to_feet(20.0):
                t_b = t_a + 1.0
            dim_line_bound = Line.CreateBound(
                origin + d_dir.Multiply(t_a),
                origin + d_dir.Multiply(t_b),
            )

            snapshots.append({
                "dim_id": dim.Id,
                "dim_id_val": get_id_val(dim.Id),
                "view_id": view_id,
                "view": view,
                "dim_type_id": dim.GetTypeId(),
                "dim_line": dim_line_bound,
                "origin": origin,
                "d_dir": d_dir,
                "ref_entries": ref_entries,
                "overrides": overrides,
                "single_props": single_props,
                "seg_props": seg_props,
            })
        except Exception:
            continue

    return snapshots


def _collect_geom_ref_candidates(geom_elem, origin, d_dir, role, source_rank, out_list, trf=None):
    """Collect candidate (Reference, cand_t, cand_xy, source_rank, geom_prio, role).
    source_rank: 0 = view geometry (preferred for plan/section Dim), 1 = fine 3D geometry.
    """
    if geom_elem is None:
        return
    for g in geom_elem:
        if isinstance(g, Solid):
            if g.Volume <= 1e-10 and g.Faces.Size == 0 and g.Edges.Size == 0:
                continue
            for f in g.Faces:
                if isinstance(f, PlanarFace):
                    try:
                        fn = trf.OfVector(f.FaceNormal) if trf is not None else f.FaceNormal
                        if abs(fn.DotProduct(d_dir)) < 0.99:
                            continue
                        fref = f.Reference
                        if fref is None:
                            continue
                        pt = trf.OfPoint(f.Origin) if trf is not None else f.Origin
                        ct = (pt - origin).DotProduct(d_dir)
                        fxy = (float(pt.X), float(pt.Y))
                        try:
                            xs, ys = [], []
                            for loop in f.EdgeLoops:
                                for ed in loop:
                                    c = ed.AsCurve()
                                    if c is not None:
                                        p0 = trf.OfPoint(c.GetEndPoint(0)) if trf is not None else c.GetEndPoint(0)
                                        xs.append(float(p0.X))
                                        ys.append(float(p0.Y))
                            if xs:
                                fxy = (0.5 * (min(xs) + max(xs)), 0.5 * (min(ys) + max(ys)))
                        except Exception:
                            pass
                        out_list.append((fref, ct, fxy, source_rank, 0, role))
                    except Exception:
                        continue
                elif isinstance(f, CylindricalFace):
                    try:
                        ax = trf.OfVector(f.Axis) if trf is not None else f.Axis
                        if abs(ax.DotProduct(d_dir)) > 0.05:
                            continue
                        fref = f.Reference
                        if fref is None:
                            continue
                        pt = trf.OfPoint(f.Origin) if trf is not None else f.Origin
                        ct = (pt - origin).DotProduct(d_dir)
                        fxy = (float(pt.X), float(pt.Y))
                        out_list.append((fref, ct, fxy, source_rank, 1, role))
                    except Exception:
                        continue
            for ed in g.Edges:
                try:
                    c = ed.AsCurve()
                    if not isinstance(c, Line):
                        continue
                    ld = trf.OfVector(c.Direction) if trf is not None else c.Direction
                    if abs(ld.DotProduct(d_dir)) > 0.05:
                        continue
                    eref = ed.Reference
                    if eref is None:
                        continue
                    mid = c.Evaluate(0.5, True)
                    if trf is not None:
                        mid = trf.OfPoint(mid)
                    ct = (mid - origin).DotProduct(d_dir)
                    out_list.append((eref, ct, (float(mid.X), float(mid.Y)), source_rank, 2, role))
                except Exception:
                    continue
        elif isinstance(g, Line):
            try:
                ld = trf.OfVector(g.Direction) if trf is not None else g.Direction
                if abs(ld.DotProduct(d_dir)) > 0.05:
                    continue
                cref = g.Reference
                if cref is None:
                    continue
                mid = g.Evaluate(0.5, True)
                if trf is not None:
                    mid = trf.OfPoint(mid)
                ct = (mid - origin).DotProduct(d_dir)
                out_list.append((cref, ct, (float(mid.X), float(mid.Y)), source_rank, 1, role))
            except Exception:
                continue
        elif isinstance(g, GeometryInstance):
            before = len(out_list)
            try:
                ig = g.GetInstanceGeometry()
                if ig is not None:
                    _collect_geom_ref_candidates(ig, origin, d_dir, role, source_rank, out_list, trf=trf)
            except Exception:
                pass
            if len(out_list) == before:
                try:
                    sg = g.GetSymbolGeometry()
                    if sg is not None:
                        sub_trf = g.Transform if trf is None else trf.Multiply(g.Transform)
                        _collect_geom_ref_candidates(sg, origin, d_dir, role, source_rank, out_list, trf=sub_trf)
                except Exception:
                    pass


def _find_ranked_railing_refs(doc, view, railing, origin, d_dir, target_t, target_xy, preferred_role, max_k=5):
    """Return up to max_k best Revit References on the updated Railing matching (target_t, target_xy)."""
    members = _get_railing_member_map(doc, railing)
    cands = []

    opt_view = Options()
    opt_view.ComputeReferences = True
    opt_view.IncludeNonVisibleObjects = False
    try:
        opt_view.View = view
    except Exception:
        opt_view.DetailLevel = ViewDetailLevel.Fine

    opt_fine = Options()
    opt_fine.ComputeReferences = True
    opt_fine.IncludeNonVisibleObjects = False
    opt_fine.DetailLevel = ViewDetailLevel.Fine

    for _, (el, role) in members.items():
        try:
            g1 = el.get_Geometry(opt_view)
            _collect_geom_ref_candidates(g1, origin, d_dir, role, 0, cands)
        except Exception:
            pass
        try:
            g2 = el.get_Geometry(opt_fine)
            _collect_geom_ref_candidates(g2, origin, d_dir, role, 1, cands)
        except Exception:
            pass

    if not cands:
        return []

    scored = []
    tol_close = mm_to_feet(12.0)
    max_dt = mm_to_feet(180.0)
    for ref, ct, cxy, src_rank, prio, role in cands:
        dt = abs(ct - target_t)
        if dt > max_dt:
            continue
        dxy = _dist2d(cxy, target_xy) if target_xy is not None else 0.0
        role_pen = 0 if (preferred_role and role == preferred_role) else 1
        key = (
            0 if dt <= tol_close else 1,
            round(dt, 4),
            src_rank,
            role_pen,
            prio,
            round(dxy, 3),
        )
        scored.append((key, ref, ct))

    scored.sort(key=lambda item: item[0])

    # Deduplicate by stable representation while keeping top max_k
    out = []
    seen_rep = set()
    for _, ref, ct in scored:
        try:
            rep = ref.ConvertToStableRepresentation(doc)
        except Exception:
            rep = None
        if rep is not None and rep in seen_rep:
            continue
        if rep is not None:
            seen_rep.add(rep)
        out.append((ref, ct))
        if len(out) >= max_k:
            break
    return out


def _apply_dim_text_props(target_obj, props):
    if props is None:
        return
    for attr, key in (
        ("ValueOverride", "value_override"),
        ("Prefix", "prefix"),
        ("Suffix", "suffix"),
        ("Above", "above"),
        ("Below", "below"),
    ):
        val = props.get(key)
        if val:
            try:
                setattr(target_obj, attr, val)
            except Exception:
                pass
    try:
        tp = props.get("text_pos")
        org = props.get("origin")
        if tp is not None and org is not None and tp.DistanceTo(org) > mm_to_feet(10.0):
            target_obj.TextPosition = tp
    except Exception:
        pass


def _restore_dimension_snapshot(doc, snap):
    """Recreate a snapshotted Dimension on the updated Railing geometry.
    Returns True if restored successfully, False otherwise.
    """
    view = snap["view"]
    dim_type = doc.GetElement(snap["dim_type_id"])
    dim_line = snap["dim_line"]
    origin = snap["origin"]
    d_dir = snap["d_dir"]
    entries = snap["ref_entries"]

    # For each entry, build list of candidate (Reference, t)
    cand_lists = []
    for entry in entries:
        if not entry["is_railing"]:
            cand_lists.append([(entry["orig_ref"], entry.get("target_t", 0.0))])
        else:
            railing = entry["plan"]["existing_item"]["elem"]
            ranked = _find_ranked_railing_refs(
                doc,
                view,
                railing,
                origin,
                d_dir,
                entry.get("target_t", 0.0),
                entry.get("target_xy"),
                entry.get("role", u""),
                max_k=4,
            )
            if not ranked:
                return False
            cand_lists.append(ranked)

    # Build candidate combinations (full cartesian product for 2-ref dims, bounded to <= 24)
    if len(cand_lists) == 2:
        combos = []
        for c0 in cand_lists[0]:
            for c1 in cand_lists[1]:
                combos.append([c0, c1])
    else:
        combos = [[cl[0] for cl in cand_lists]]
        for idx, cl in enumerate(cand_lists):
            if len(cl) > 1:
                for alt in cl[1:]:
                    alt_combo = list(combos[0])
                    alt_combo[idx] = alt
                    combos.append(alt_combo)

    for combo in combos:
        # Ensure consecutive references are not collapsed to zero length
        ref_arr = ReferenceArray()
        for ref, _ in combo:
            ref_arr.Append(ref)
        if ref_arr.Size < 2:
            continue

        st = SubTransaction(doc)
        st.Start()
        try:
            if isinstance(dim_type, DimensionType):
                new_dim = doc.Create.NewDimension(view, dim_line, ref_arr, dim_type)
            else:
                new_dim = doc.Create.NewDimension(view, dim_line, ref_arr)
            if new_dim is None:
                st.RollBack()
                continue

            if snap.get("overrides") is not None:
                try:
                    view.SetElementOverrides(new_dim.Id, snap["overrides"])
                except Exception:
                    pass

            if new_dim.NumberOfSegments == 0 and snap.get("single_props") is not None:
                _apply_dim_text_props(new_dim, snap["single_props"])
            elif new_dim.NumberOfSegments > 0 and snap.get("seg_props"):
                for s_idx, seg in enumerate(new_dim.Segments):
                    if s_idx < len(snap["seg_props"]):
                        _apply_dim_text_props(seg, snap["seg_props"][s_idx])

            st.Commit()
            return True
        except Exception:
            try:
                if st.HasStarted():
                    st.RollBack()
            except Exception:
                pass
            continue

    return False


class _DimSafeFailuresPreprocessor(IFailuresPreprocessor):
    """Delete warnings and resolve any residual invalid-dimension errors silently."""

    def PreprocessFailures(self, failuresAccessor):
        try:
            for msg in failuresAccessor.GetFailureMessages():
                sev = msg.GetSeverity()
                if sev == FailureSeverity.Warning:
                    failuresAccessor.DeleteWarning(msg)
                elif sev == FailureSeverity.Error:
                    try:
                        desc = (msg.GetDescriptionText() or u"").lower()
                        if u"dimension" in desc and msg.HasResolutions():
                            failuresAccessor.ResolveFailure(msg)
                    except Exception:
                        pass
        except Exception:
            pass
        return FailureProcessingResult.Continue


# ---------------------------------------------------------------------------
# Batch Create + In-Place Update Orchestrator (Single Undo TransactionGroup)
# ---------------------------------------------------------------------------

def execute_railing_sync_tasks(doc, tasks):
    """Create new Railings and update existing Railings IN-PLACE inside a single
    TransactionGroup (one Undo step), preserving ElementId, Dimensions, and Tags.

    Each task dict:
      - 'target': RoomRailingTarget
      - 'status': status dict from inspect_railing_targets()
      - 'type_id': ElementId (RailingType)
      - 'offset_mm': float
    """
    summary = {
        "rooms_done": 0,
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "deleted_orphans": 0,
        "doors_avoided": 0,
        "dims_preserved": 0,
        "dims_failed": 0,
        "errors": [],
    }
    if not tasks:
        return summary

    # Collect plans that need path update
    update_plans = []
    for tidx, task in enumerate(tasks):
        st_info = task["status"]
        for plan in st_info["chain_plans"]:
            if plan["action"] == u"update_path" and plan["existing_item"] is not None:
                update_plans.append(plan)

    # Snapshot all Dimensions referencing Railings about to undergo SetPath BEFORE editing
    dim_snapshots = _snapshot_affected_dimensions(doc, update_plans)

    tg = TransactionGroup(doc, u"Tạo / Cập nhật Railing theo Room (giữ Dim)")
    tg.Start()
    try:
        # Phase 1: Try SketchEditScope in-place path update (only if Revit supports it)
        scope_updated_ids = set()
        for plan in update_plans:
            ex_elem = plan["existing_item"]["elem"]
            ok = _try_update_via_sketch_scope(
                doc, ex_elem, plan["aligned_loop"], plan["existing_item"]["pts"]
            )
            if ok:
                scope_updated_ids.add(get_id_val(ex_elem.Id))

        # Keep only snapshots whose railing actually needs SetPath (not already updated cleanly by SketchEditScope)
        setpath_snapshots = []
        for snap in dim_snapshots:
            needs_restore = any(
                e["is_railing"] and get_id_val(e["plan"]["existing_item"]["elem"].Id) not in scope_updated_ids
                for e in snap["ref_entries"]
            )
            if needs_restore:
                setpath_snapshots.append(snap)

        # Phase 2: Delete temp dims -> SetPath -> Create new -> Update Type/Offset/Link -> Regenerate -> Restore dims
        t = Transaction(doc, u"Đồng bộ Railing theo Room")
        t.Start()
        try:
            opts = t.GetFailureHandlingOptions()
            opts.SetFailuresPreprocessor(_DimSafeFailuresPreprocessor())
            opts.SetClearAfterRollback(True)
            t.SetFailureHandlingOptions(opts)

            # Proactively remove dimensions attached to SetPath railings so Revit never pops up
            # "Delete Dimension(s)" dialog; they will be recreated immediately after Regenerate.
            if setpath_snapshots:
                del_dim_ids = List[ElementId]()
                for snap in setpath_snapshots:
                    if doc.GetElement(snap["dim_id"]) is not None:
                        del_dim_ids.Add(snap["dim_id"])
                if del_dim_ids.Count > 0:
                    doc.Delete(del_dim_ids)

            for tidx, task in enumerate(tasks):
                target = task["target"]
                st_info = task["status"]
                target_type_id = task["type_id"]
                target_off_mm = float(task.get("offset_mm", 0.0))
                target_off_ft = mm_to_feet(target_off_mm)

                room_had_activity = False

                for plan in st_info["chain_plans"]:
                    act = plan["action"]
                    c_idx = plan["chain_idx"]

                    if act == u"create" or plan["existing_item"] is None:
                        st = SubTransaction(doc)
                        st.Start()
                        try:
                            railing = Railing.Create(
                                doc, plan["aligned_loop"], target_type_id, target.level_id
                            )
                            if railing is None:
                                raise Exception(u"Railing.Create trả về None")
                            _set_railing_base_offset(railing, target_off_ft)
                            write_railing_link(railing, target.region)
                            st.Commit()
                            summary["created"] += 1
                            room_had_activity = True
                        except Exception as ex:
                            try:
                                if st.HasStarted():
                                    st.RollBack()
                            except Exception:
                                pass
                            summary["errors"].append(
                                u"Tạo mới '{}' - đoạn #{}: {}".format(target.label, c_idx + 1, ex)
                            )
                    else:
                        ex_item = plan["existing_item"]
                        railing = ex_item["elem"]
                        rid_val = ex_item["id_val"]
                        changed = (rid_val in scope_updated_ids)

                        st = SubTransaction(doc)
                        st.Start()
                        try:
                            if act == u"update_path" and rid_val not in scope_updated_ids:
                                railing.SetPath(plan["aligned_loop"])
                                changed = True

                            if target_type_id is not None and railing.GetTypeId() != target_type_id:
                                railing.ChangeTypeId(target_type_id)
                                changed = True

                            cur_off_mm = feet_to_mm(get_railing_base_offset_ft(railing))
                            if abs(cur_off_mm - target_off_mm) > 0.2:
                                _set_railing_base_offset(railing, target_off_ft)
                                changed = True

                            write_railing_link(railing, target.region)
                            st.Commit()

                            if changed:
                                summary["updated"] += 1
                            else:
                                summary["unchanged"] += 1
                            room_had_activity = True
                        except Exception as ex:
                            try:
                                if st.HasStarted():
                                    st.RollBack()
                            except Exception:
                                pass
                            summary["errors"].append(
                                u"Cập nhật '{}' - đoạn #{} (ID {}): {}".format(
                                    target.label, c_idx + 1, rid_val, ex
                                )
                            )

                # Remove orphaned linked railings in this room (e.g. merged chains after door removal)
                for orph in st_info.get("orphan_items", []):
                    st = SubTransaction(doc)
                    st.Start()
                    try:
                        doc.Delete(orph["elem"].Id)
                        st.Commit()
                        summary["deleted_orphans"] += 1
                        room_had_activity = True
                    except Exception as ex:
                        try:
                            if st.HasStarted():
                                st.RollBack()
                        except Exception:
                            pass
                        summary["errors"].append(
                            u"Xóa Railing thừa '{}' (ID {}): {}".format(
                                target.label, orph["id_val"], ex
                            )
                        )

                if room_had_activity:
                    summary["rooms_done"] += 1
                    summary["doors_avoided"] += len(target.avoided_door_ids)

            # Regenerate updated Railing geometry and restore all snapshotted Dimensions
            if setpath_snapshots:
                doc.Regenerate()
                for snap in setpath_snapshots:
                    ok = _restore_dimension_snapshot(doc, snap)
                    if ok:
                        summary["dims_preserved"] += 1
                    else:
                        summary["dims_failed"] += 1
                        summary["errors"].append(
                            u"Không khôi phục được Dim cũ (ID {}, View '{}')".format(
                                snap["dim_id_val"], snap["view"].Name
                            )
                        )

            t.Commit()
        except Exception:
            if t.HasStarted():
                t.RollBack()
            raise

        tg.Assimilate()
    except Exception:
        if tg.HasStarted():
            tg.RollBack()
        raise

    return summary
