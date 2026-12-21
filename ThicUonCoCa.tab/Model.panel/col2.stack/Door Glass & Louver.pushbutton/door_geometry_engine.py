# -*- coding: utf-8 -*-
"""Extract actual 3D/2D elevation geometry of a Revit Door FamilyInstance
oriented to match the user's ActiveView (or front elevation).

Correctly separates:
- Clear door opening W x H (e.g. 900 x 2100 from floor Z=0) vs rebated leaf/frame (930 x 2110)
- Upper transom / panel (e.g. 上部パネル 500mm above 2100 -> total 2600)
- Glass openings, Louver openings (including both multi-slat and flat-panel louver solids)
- Actual floor undercut gap (leaf_bottom_z_mm, e.g. 5mm) and elevation swing lines '<' / '>'.
"""
from __future__ import division, print_function

import math
import unicodedata

try:
    from Autodesk.Revit.DB import (
        GeometryInstance,
        Line,
        Options,
        Solid,
        ViewDetailLevel,
        ViewType,
        XYZ,
    )
    _HAS_REVIT = True
except Exception:
    _HAS_REVIT = False

FEET_TO_MM = 304.8


def _to_u(val):
    if val is None:
        return u""
    try:
        if isinstance(val, unicode):
            return val
    except NameError:
        if isinstance(val, str):
            return val
    try:
        return u"{0}".format(val)
    except Exception:
        return u""


def _norm(val):
    t = _to_u(val)
    try:
        t = unicodedata.normalize("NFKC", t)
    except Exception:
        pass
    return t.strip().lower()


def _has_any(text, keys):
    for k in keys:
        if k in text:
            return True
    return False


_GLASS_MAT_KEYS = (u"glass", u"glaz", u"ガラス", u"硝子", u"ｶﾞﾗｽ", u"透明", u"vision", u"スリット")
_LOUVER_MAT_KEYS = (u"louver", u"louvre", u"ガラリ", u"ｶﾞﾗﾘ", u"ルーバー", u"ルーパー", u"換気", u"通気", u"grille", u"vent")
_FRAME_MAT_KEYS = (u"frame", u"mullion", u"jamb", u"trim", u"casing", u"sill", u"枠", u"額縁", u"敷居", u"沓摺")
_PANEL_MAT_KEYS = (u"panel", u"leaf", u"door", u"扉", u"戸", u"パネル", u"建具")
_HARDWARE_KEYS = (u"handle", u"lever", u"lock", u"hinge", u"closer", u"hardware", u"ハンドル", u"レバー", u"金物", u"錠", u"丁番", u"クローザー", u"ドアクローザ")


class Rect2D(object):
    """Axis-aligned 2D rectangle in door elevation coordinates (mm).
    u increases Left -> Right in viewer's perspective; z increases Bottom (floor=0) -> Top."""

    def __init__(self, u0, u1, z0, z1, kind="panel", subcat=u"", material=u""):
        self.u0 = float(min(u0, u1))
        self.u1 = float(max(u0, u1))
        self.z0 = float(min(z0, z1))
        self.z1 = float(max(z0, z1))
        self.kind = kind
        self.subcat = _to_u(subcat)
        self.material = _to_u(material)

    @property
    def width(self):
        return max(0.0, self.u1 - self.u0)

    @property
    def height(self):
        return max(0.0, self.z1 - self.z0)

    @property
    def area(self):
        return self.width * self.height

    @property
    def cx(self):
        return (self.u0 + self.u1) / 2.0

    @property
    def cz(self):
        return (self.z0 + self.z1) / 2.0

    def shifted(self, du, dz):
        return Rect2D(self.u0 + du, self.u1 + du, self.z0 + dz, self.z1 + dz, self.kind, self.subcat, self.material)


class DoorGeometrySnapshot(object):
    """Normalized 2D elevation geometry snapshot (mm), with origin (0, 0) at
    bottom-left of the clear door opening (floor level z=0)."""

    def __init__(self):
        self.valid = False
        self.is_mirrored_in_view = False
        self.hand_flipped = False
        self.facing_flipped = False
        self.hinge_on_left = True

        self.outer_rect = None
        self.clear_rect = None
        self.transom_rects = []
        self.upper_panel_h = 0.0
        self.leaf_rects = []
        self.frame_rects = []
        self.glass_rects = []
        self.louver_rects = []
        self.swing_lines = []

        # Insets & floor undercut
        self.frame_left_mm = 0.0
        self.frame_right_mm = 0.0
        self.frame_top_mm = 0.0
        self.frame_bottom_mm = 0.0
        self.leaf_bottom_z_mm = 0.0  # e.g. 5mm undercut above floor Z=0
        self.pocket_on_left = True   # True if sliding pocket extends to the left of the leaf


def _unit_xy(vec):
    if vec is None:
        return None
    vx = float(vec.X)
    vy = float(vec.Y)
    length = math.hypot(vx, vy)
    if length < 1e-6:
        return None
    return XYZ(vx / length, vy / length, 0.0)


def _determine_elevation_axes(door_inst, active_view):
    loc = getattr(door_inst, "Location", None)
    origin = loc.Point if (loc is not None and hasattr(loc, "Point") and loc.Point is not None) else XYZ.Zero

    hand = _unit_xy(getattr(door_inst, "HandOrientation", None))
    facing = _unit_xy(getattr(door_inst, "FacingOrientation", None))
    if hand is None:
        hand = XYZ.BasisX
    if facing is None:
        facing = XYZ.BasisY

    hand_flipped = bool(getattr(door_inst, "HandFlipped", False))
    facing_flipped = bool(getattr(door_inst, "FacingFlipped", False))

    default_right = _unit_xy(XYZ.BasisZ.CrossProduct(facing))
    if default_right is None:
        default_right = hand

    u_axis = default_right

    if active_view is not None:
        try:
            vtype = active_view.ViewType
            if vtype in (ViewType.Section, ViewType.Elevation, ViewType.ThreeD):
                vr = _unit_xy(active_view.RightDirection)
                if vr is not None:
                    dot_r = hand.DotProduct(vr)
                    if abs(dot_r) > 0.25:
                        u_axis = hand if dot_r > 0.0 else hand.Negate()
        except Exception:
            pass

    is_mirrored = (hand.DotProduct(u_axis) < 0.0)
    hinge_on_left = (hand.DotProduct(u_axis) > 0.0)
    return origin, u_axis, is_mirrored, hinge_on_left, hand_flipped, facing_flipped


def _get_solid_metadata(doc, solid):
    subcat = u""
    mat_name = u""
    transparency = 0

    try:
        gid = solid.GraphicsStyleId
        if gid is not None and doc is not None:
            gs = doc.GetElement(gid)
            if gs is not None and gs.GraphicsStyleCategory is not None:
                subcat = _to_u(gs.GraphicsStyleCategory.Name)
    except Exception:
        pass

    try:
        faces = solid.Faces
        if faces is not None and faces.Size > 0:
            for f in faces:
                mid = f.MaterialElementId
                if mid is not None and doc is not None:
                    mat = doc.GetElement(mid)
                    if mat is not None:
                        mat_name = _to_u(mat.Name)
                        try:
                            transparency = int(mat.Transparency)
                        except Exception:
                            transparency = 0
                        break
    except Exception:
        pass

    return subcat, mat_name, transparency


def _project_solid_to_rect(solid, transform, origin, u_axis):
    u_min = None
    u_max = None
    z_min = None
    z_max = None

    def _visit_pt(pt):
        if transform is not None:
            pt = transform.OfPoint(pt)
        dv = pt - origin
        u = (dv.X * u_axis.X + dv.Y * u_axis.Y) * FEET_TO_MM
        z = dv.Z * FEET_TO_MM
        return u, z

    try:
        edges = solid.Edges
        if edges is not None and edges.Size > 0:
            for ed in edges:
                try:
                    pts = ed.Tessellate()
                except Exception:
                    try:
                        c = ed.AsCurve()
                        pts = (c.GetEndPoint(0), c.GetEndPoint(1))
                    except Exception:
                        pts = ()
                for pt in pts:
                    u, z = _visit_pt(pt)
                    if u_min is None or u < u_min:
                        u_min = u
                    if u_max is None or u > u_max:
                        u_max = u
                    if z_min is None or z < z_min:
                        z_min = z
                    if z_max is None or z > z_max:
                        z_max = z
    except Exception:
        return None

    if u_min is None or z_min is None:
        return None
    if (u_max - u_min) < 1.0 or (z_max - z_min) < 1.0:
        return None
    return (u_min, u_max, z_min, z_max)


def _classify_solid_kind(subcat, mat_name, transparency, width_mm, height_mm):
    ns = _norm(subcat)
    nm = _norm(mat_name)
    both = u"{0} {1}".format(ns, nm)

    if _has_any(both, _HARDWARE_KEYS):
        return "hardware"
    if _has_any(both, _LOUVER_MAT_KEYS):
        return "louver"
    if _has_any(both, _GLASS_MAT_KEYS) or transparency >= 40:
        return "glass"
    if _has_any(both, _FRAME_MAT_KEYS):
        return "frame"
    if _has_any(both, _PANEL_MAT_KEYS):
        return "panel"
    if width_mm < 65.0 and height_mm < 65.0:
        return "hardware"
    return "unknown"


def _merge_rects(rects, tol_u=12.0, tol_z=28.0):
    if not rects:
        return []
    merged = [Rect2D(r.u0, r.u1, r.z0, r.z1, r.kind, r.subcat, r.material) for r in rects]
    changed = True
    while changed:
        changed = False
        out = []
        used = [False] * len(merged)
        for i in range(len(merged)):
            if used[i]:
                continue
            cur = merged[i]
            used[i] = True
            for j in range(i + 1, len(merged)):
                if used[j]:
                    continue
                oth = merged[j]
                if (
                    cur.u0 - tol_u <= oth.u1
                    and oth.u0 - tol_u <= cur.u1
                    and cur.z0 - tol_z <= oth.z1
                    and oth.z0 - tol_z <= cur.z1
                ):
                    cur = Rect2D(
                        min(cur.u0, oth.u0),
                        max(cur.u1, oth.u1),
                        min(cur.z0, oth.z0),
                        max(cur.z1, oth.z1),
                        cur.kind,
                        cur.subcat or oth.subcat,
                        cur.material or oth.material,
                    )
                    used[j] = True
                    changed = True
            out.append(cur)
        merged = out
    return merged


def _detect_slat_clusters_as_louvers(unknown_rects, existing_louver_rects):
    thin_bars = [
        r for r in unknown_rects
        if r.width >= 50.0 and 2.0 <= r.height <= 36.0 and r.width > r.height * 2.2
    ]
    if len(thin_bars) < 3:
        return list(existing_louver_rects), unknown_rects

    groups = []
    used = set()
    for i, a in enumerate(thin_bars):
        if i in used:
            continue
        grp = [a]
        used.add(i)
        for j in range(i + 1, len(thin_bars)):
            if j in used:
                continue
            b = thin_bars[j]
            if abs(a.u0 - b.u0) <= 10.0 and abs(a.u1 - b.u1) <= 10.0:
                grp.append(b)
                used.add(j)
        if len(grp) >= 3:
            grp.sort(key=lambda r: r.z0)
            max_gap = 0.0
            for k in range(len(grp) - 1):
                gap = grp[k + 1].z0 - grp[k].z1
                if gap > max_gap:
                    max_gap = gap
            if max_gap <= 85.0:
                groups.append(grp)

    if not groups:
        return list(existing_louver_rects), unknown_rects

    slat_ids = set()
    new_louvers = list(existing_louver_rects)
    for grp in groups:
        for r in grp:
            slat_ids.add(id(r))
        new_louvers.append(
            Rect2D(
                min(r.u0 for r in grp),
                max(r.u1 for r in grp),
                min(r.z0 for r in grp),
                max(r.z1 for r in grp),
                "louver",
                u"AutoSlats",
                u"",
            )
        )

    rem = [r for r in unknown_rects if id(r) not in slat_ids]
    return new_louvers, rem


def _detect_inset_louver_boxes(candidate_rects, glass_rects, clear_u0, clear_u1, clear_z0, clear_z1):
    """Detect flat-panel louver boxes modeled as a single inset rectangular solid
    inside the door leaf (common in Japanese families like dドア_A7s-P)."""
    cw = clear_u1 - clear_u0
    ch = clear_z1 - clear_z0
    found = []
    for r in candidate_rects:
        # Must sit strictly inside the leaf bounds and be noticeably smaller than the full leaf
        if r.width < 60.0 or r.height < 60.0:
            continue
        if r.width > cw * 0.85 or r.height > ch * 0.65:
            continue
        if r.u0 < clear_u0 + 15.0 or r.u1 > clear_u1 - 15.0:
            continue
        if r.z0 < clear_z0 + 15.0 or r.z1 > clear_z1 - 15.0:
            continue
        # Must not overlap an existing glass rect
        overlaps_glass = False
        for g in glass_rects:
            ox = min(r.u1, g.u1) - max(r.u0, g.u0)
            oz = min(r.z1, g.z1) - max(r.z0, g.z0)
            if ox > 5.0 and oz > 5.0:
                overlaps_glass = True
                break
        if overlaps_glass:
            continue
        # Prefer boxes in lower half of leaf OR horizontally aligned with glass (slit column!)
        aligned_with_glass = any(
            abs(r.u0 - g.u0) <= 15.0 and abs(r.u1 - g.u1) <= 15.0
            for g in glass_rects
        )
        in_lower_half = (r.cz < clear_z0 + ch * 0.55)
        if aligned_with_glass or in_lower_half:
            found.append(Rect2D(r.u0, r.u1, r.z0, r.z1, "louver", r.subcat, r.material))
    return _merge_rects(found, tol_u=10.0, tol_z=10.0)


def _extract_elevation_swing_lines(door_inst, active_view, origin, u_axis):
    lines_out = []
    if not _HAS_REVIT or active_view is None:
        return lines_out
    try:
        if active_view.ViewType not in (ViewType.Section, ViewType.Elevation):
            return lines_out
        opt = Options()
        opt.View = active_view
        opt.IncludeNonVisibleObjects = False
        geom = door_inst.get_Geometry(opt)
        if geom is None:
            return lines_out

        def _walk_curves(gelem, xf):
            for obj in gelem:
                if isinstance(obj, GeometryInstance):
                    sub_xf = xf.Multiply(obj.Transform) if xf is not None else obj.Transform
                    sg = obj.GetSymbolGeometry()
                    if sg is not None:
                        _walk_curves(sg, sub_xf)
                elif isinstance(obj, Line):
                    p0 = obj.GetEndPoint(0)
                    p1 = obj.GetEndPoint(1)
                    if xf is not None:
                        p0 = xf.OfPoint(p0)
                        p1 = xf.OfPoint(p1)
                    d0 = p0 - origin
                    d1 = p1 - origin
                    u0 = (d0.X * u_axis.X + d0.Y * u_axis.Y) * FEET_TO_MM
                    z0 = d0.Z * FEET_TO_MM
                    u1 = (d1.X * u_axis.X + d1.Y * u_axis.Y) * FEET_TO_MM
                    z1 = d1.Z * FEET_TO_MM
                    du = abs(u1 - u0)
                    dz = abs(z1 - z0)
                    if du > 120.0 and dz > 120.0:
                        lines_out.append((u0, z0, u1, z1))

        _walk_curves(geom, None)
    except Exception:
        pass
    return lines_out


def extract_door_geometry_snapshot(
    doc,
    door_inst,
    active_view=None,
    clear_w_hint=None,
    clear_h_hint=None,
    is_sliding=False,
    total_h_hint=None,
):
    """Extract a complete DoorGeometrySnapshot aligned with the clear opening (0..W, 0..H)."""
    snap = DoorGeometrySnapshot()
    if not _HAS_REVIT or doc is None or door_inst is None:
        return snap

    try:
        origin, u_axis, is_mirrored, hinge_on_left, hand_fl, face_fl = _determine_elevation_axes(
            door_inst, active_view
        )
        snap.is_mirrored_in_view = is_mirrored
        snap.hinge_on_left = hinge_on_left
        snap.hand_flipped = hand_fl
        snap.facing_flipped = face_fl

        opt = Options()
        opt.DetailLevel = ViewDetailLevel.Fine
        opt.ComputeReferences = False
        opt.IncludeNonVisibleObjects = False
        geom = door_inst.get_Geometry(opt)
        if geom is None:
            return snap

        raw_solids = []

        def _walk_solids(gelem, xf):
            for obj in gelem:
                if isinstance(obj, GeometryInstance):
                    inst_g = None
                    try:
                        inst_g = obj.GetInstanceGeometry()
                    except Exception:
                        inst_g = None
                    if inst_g is not None and xf is None:
                        _walk_solids(inst_g, None)
                    else:
                        sub_xf = xf.Multiply(obj.Transform) if xf is not None else obj.Transform
                        sg = obj.GetSymbolGeometry()
                        if sg is not None:
                            _walk_solids(sg, sub_xf)
                elif isinstance(obj, Solid):
                    try:
                        if obj.Volume <= 1e-8 or obj.Faces.Size == 0:
                            continue
                    except Exception:
                        continue
                    proj = _project_solid_to_rect(obj, xf, origin, u_axis)
                    if proj is None:
                        continue
                    u0, u1, z0, z1 = proj
                    subcat, mat_name, transp = _get_solid_metadata(doc, obj)
                    kind = _classify_solid_kind(subcat, mat_name, transp, u1 - u0, z1 - z0)
                    if kind == "hardware":
                        continue
                    raw_solids.append(Rect2D(u0, u1, z0, z1, kind, subcat, mat_name))

        _walk_solids(geom, None)

        # Also inspect Shared Nested Sub-Components
        try:
            sub_ids = door_inst.GetSubComponentIds()
            if sub_ids is not None:
                for sid in sub_ids:
                    sub_el = doc.GetElement(sid)
                    if sub_el is None:
                        continue
                    sg = sub_el.get_Geometry(opt)
                    if sg is not None:
                        _walk_solids(sg, None)
        except Exception:
            pass

        if not raw_solids:
            return snap

        glass_raw = [r for r in raw_solids if r.kind == "glass"]
        louver_raw = [r for r in raw_solids if r.kind == "louver"]
        frame_raw = [r for r in raw_solids if r.kind == "frame"]
        panel_raw = [r for r in raw_solids if r.kind == "panel"]
        unknown_raw = [r for r in raw_solids if r.kind == "unknown"]

        louver_raw, unknown_raw = _detect_slat_clusters_as_louvers(unknown_raw, louver_raw)

        glass_merged = _merge_rects(glass_raw, tol_u=8.0, tol_z=8.0)
        louver_merged = _merge_rects(louver_raw, tol_u=14.0, tol_z=45.0)

        outer_u0 = min(r.u0 for r in raw_solids)
        outer_u1 = max(r.u1 for r in raw_solids)
        outer_z0 = min(r.z0 for r in raw_solids)
        outer_z1 = max(r.z1 for r in raw_solids)

        # Tall panels starting near floor z <= 120mm
        panel_candidates = [
            r for r in (panel_raw + unknown_raw)
            if r.width >= 250.0 and r.height >= 1200.0 and r.z0 <= 120.0
        ]
        # Separate unlabeled outer frames enclosing a door leaf
        if len(panel_candidates) > 1:
            enclosed_frame_ids = set()
            for a in panel_candidates:
                for b in panel_candidates:
                    if a is b:
                        continue
                    dw = a.width - b.width
                    if (
                        10.0 <= dw <= 180.0
                        and b.width >= 300.0
                        and b.height >= 1400.0
                        and a.u0 <= b.u0 + 2.0
                        and a.u1 >= b.u1 - 2.0
                        and a.z1 >= b.z1 - 5.0
                    ):
                        enclosed_frame_ids.add(id(a))
                        break
            if enclosed_frame_ids and len(enclosed_frame_ids) < len(panel_candidates):
                for r in panel_candidates:
                    if id(r) in enclosed_frame_ids:
                        frame_raw.append(r)
                panel_candidates = [r for r in panel_candidates if id(r) not in enclosed_frame_ids]
            panel_candidates.sort(key=lambda r: r.area, reverse=True)

        # Transom / upper panels starting above z >= 1600mm
        transom_candidates = [
            r for r in (panel_raw + unknown_raw + glass_merged)
            if r.z0 >= 1600.0 and r.width >= 250.0 and r.height >= 100.0
        ]

        # Extract merged leaf solids
        if panel_candidates:
            leaf_z_max = min(max(r.z1 for r in panel_candidates), outer_z1)
            if transom_candidates:
                min_tr_z = min(r.z0 for r in transom_candidates)
                if 1600.0 <= min_tr_z < leaf_z_max - 80.0:
                    leaf_z_max = min_tr_z
            leaves_in_zone = [r for r in panel_candidates if r.z1 <= leaf_z_max + 40.0]
            if not leaves_in_zone:
                leaves_in_zone = panel_candidates
            merged_leaves = _merge_rects(leaves_in_zone, tol_u=5.0, tol_z=5.0)
            merged_leaves.sort(key=lambda r: r.u0)
        else:
            merged_leaves = [Rect2D(outer_u0, outer_u1, max(0.0, outer_z0), outer_z1, "panel")]

        leaf_u0 = min(r.u0 for r in merged_leaves)
        leaf_u1 = max(r.u1 for r in merged_leaves)
        leaf_z0 = min(r.z0 for r in merged_leaves)
        leaf_z1 = max(r.z1 for r in merged_leaves)

        # Floor undercut gap (e.g. +5mm when door leaf starts at z=5 above floor z=0)
        if 0.0 <= leaf_z0 <= 30.0:
            snap.leaf_bottom_z_mm = round(leaf_z0, 1)
        else:
            snap.leaf_bottom_z_mm = 0.0

        # ------------------------------------------------------------------
        # Calibrate TRUE Clear Opening Box [clear_u0..clear_u1, clear_z0..clear_z1]
        # For Swing doors: clear opening is centered on the door (W = clear_w_hint, e.g. 900)
        #                  and rises from floor Z=0 to H = clear_h_hint (e.g. 2100),
        #                  even when the physical rebated leaf solid is 930 x 2110!
        # For Sliding doors: keep the physical leaf width (e.g. 1000 when clear opening is 有効900).
        # ------------------------------------------------------------------
        leaf_mid_u = (leaf_u0 + leaf_u1) / 2.0
        clear_u0, clear_u1 = leaf_u0, leaf_u1
        clear_z0 = 0.0 if abs(leaf_z0) <= 35.0 else leaf_z0
        clear_z1 = leaf_z1

        if clear_w_hint is not None and clear_w_hint >= 300.0:
            leaf_span = leaf_u1 - leaf_u0
            if not is_sliding:
                # Swing door: clear opening centered inside rebated leaf (e.g. 900 inside 930)
                if leaf_span - 120.0 <= clear_w_hint <= leaf_span + 40.0:
                    clear_u0 = leaf_mid_u - clear_w_hint / 2.0
                    clear_u1 = leaf_mid_u + clear_w_hint / 2.0
            else:
                # Sliding doors:
                # - Symmetric 2-side jamb overlap (e.g. HD7s: 1080 - 1030 = 50 -> 25mm each side)
                # - Single-side pocket overlap (e.g. D7s/D5s: 1025 - 1000 = 25mm tucked into pocket 戸袋!)
                left_ext = leaf_u0 - outer_u0
                right_ext = outer_u1 - leaf_u1
                pocket_on_left = (left_ext >= right_ext)
                snap.pocket_on_left = pocket_on_left

                diff_sl = leaf_span - clear_w_hint
                if 35.0 <= diff_sl <= 80.0:
                    clear_u0 = leaf_mid_u - clear_w_hint / 2.0
                    clear_u1 = leaf_mid_u + clear_w_hint / 2.0
                elif 10.0 <= diff_sl < 35.0:
                    # The 25mm overlap is ALWAYS on the pocket (戸袋) side (the side with ~925mm outer extension)!
                    if pocket_on_left:
                        clear_u0 = leaf_u0 + diff_sl
                        clear_u1 = leaf_u1
                    else:
                        clear_u0 = leaf_u0
                        clear_u1 = leaf_u1 - diff_sl

        if clear_h_hint is not None and clear_h_hint >= 1200.0:
            # Accept nominal clear_h_hint if close to leaf height (within +/- 80mm, e.g. 2100 vs 2110)
            if abs((leaf_z1 - clear_z0) - clear_h_hint) <= 80.0:
                clear_z1 = clear_z0 + clear_h_hint
        else:
            # Snap minor rebate/undercut (e.g. 2095 or 2110 -> 2100 if close)
            raw_h = clear_z1 - clear_z0
            if raw_h > 1500.0 and abs(round(raw_h / 50.0) * 50.0 - raw_h) <= 12.0:
                clear_z1 = clear_z0 + round(raw_h / 50.0) * 50.0

        # Filter glass & louver rects inside door leaf height (exclude transom glass!)
        leaf_glass = [
            r for r in glass_merged
            if r.z0 < clear_z1 - 40.0 and r.width >= 20.0 and r.height >= 20.0
        ]
        leaf_louver = [
            r for r in louver_merged
            if r.z0 < clear_z1 - 40.0 and r.width >= 20.0 and r.height >= 20.0
        ]

        # If no labeled louver solids found, look for flat inset louver boxes inside the leaf!
        if not leaf_louver:
            inset_pool = [r for r in (panel_raw + unknown_raw) if r.z1 <= clear_z1 + 30.0]
            leaf_louver = _detect_inset_louver_boxes(
                inset_pool, leaf_glass, clear_u0, clear_u1, clear_z0, clear_z1
            )

        # Shift all coordinates so (0, 0) = bottom-left of clear opening (floor Z=0)
        du = -clear_u0
        dz = -clear_z0

        snap.clear_rect = Rect2D(0.0, clear_u1 - clear_u0, 0.0, clear_z1 - clear_z0, "clear")
        snap.outer_rect = Rect2D(outer_u0 + du, outer_u1 + du, outer_z0 + dz, outer_z1 + dz, "outer")
        snap.leaf_rects = [r.shifted(du, dz) for r in merged_leaves]
        snap.transom_rects = [r.shifted(du, dz) for r in transom_candidates if r.z0 >= clear_z1 - 60.0]
        snap.frame_rects = [r.shifted(du, dz) for r in frame_raw]
        snap.glass_rects = [r.shifted(du, dz) for r in leaf_glass]
        snap.louver_rects = [r.shifted(du, dz) for r in leaf_louver]

        # Upper panel / transom height (e.g. 2600 - 2100 = 500mm in SD 900x2600!)
        upper_h = 0.0
        if snap.transom_rects:
            top_tr = max(r.z1 for r in snap.transom_rects)
            if top_tr > snap.clear_rect.z1 + 60.0:
                upper_h = top_tr - snap.clear_rect.z1
        elif snap.outer_rect.z1 > snap.clear_rect.z1 + 120.0:
            upper_h = snap.outer_rect.z1 - snap.clear_rect.z1
        elif total_h_hint is not None and total_h_hint > snap.clear_rect.z1 + 120.0:
            upper_h = total_h_hint - snap.clear_rect.z1
        snap.upper_panel_h = round(upper_h) if upper_h > 60.0 else 0.0

        # Frame / leaf-rebate insets relative to clear opening (used for datum calibration!)
        snap.frame_left_mm = max(0.0, clear_u0 - min(outer_u0, leaf_u0))
        snap.frame_right_mm = max(0.0, max(outer_u1, leaf_u1) - clear_u1)
        snap.frame_top_mm = max(0.0, leaf_z1 - clear_z1)
        snap.frame_bottom_mm = max(0.0, clear_z0 - outer_z0)

        raw_swing = _extract_elevation_swing_lines(door_inst, active_view, origin, u_axis)
        for u0, z0, u1, z1 in raw_swing:
            snap.swing_lines.append((u0 + du, z0 + dz, u1 + du, z1 + dz))

        snap.valid = (snap.clear_rect.width >= 200.0 and snap.clear_rect.height >= 500.0)
    except Exception:
        snap.valid = False

    return snap
