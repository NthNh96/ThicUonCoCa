# -*- coding: utf-8 -*-
"""Geometry & Reference extraction utilities for Walls and Doors in Revit 2024."""
from __future__ import division, print_function

from pyrevit import DB
from revit_compat import get_id_val, mm_to_feet


PARALLEL_TOL = 0.99
ORTHO_TOL = 0.05
VERTICAL_Z_TOL = 0.01


def flatten_xy(xyz, z=0.0):
    """Return a copy of XYZ projected onto horizontal plane z."""
    return DB.XYZ(xyz.X, xyz.Y, z)


def normalize_xy(vec):
    """Return normalized 2D XY vector or None if zero-length."""
    flat = DB.XYZ(vec.X, vec.Y, 0.0)
    length = flat.GetLength()
    if length < 1e-9:
        return None
    return flat / length


def get_wall_line_info(wall):
    """Extract canonical direction, endpoints, normal, width, and length of a straight Wall.

    Returns None if wall is curved, invalid, or curtain wall (when straight solid wall expected).
    """
    if not isinstance(wall, DB.Wall):
        return None

    loc = wall.Location
    if not isinstance(loc, DB.LocationCurve):
        return None

    curve = loc.Curve
    if not isinstance(curve, DB.Line):
        return None

    p0 = curve.GetEndPoint(0)
    p1 = curve.GetEndPoint(1)

    dir_vec = normalize_xy(p1 - p0)
    if dir_vec is None:
        return None

    # Canonical orientation: left-to-right, or bottom-to-top for vertical lines
    if dir_vec.X < -1e-6 or (abs(dir_vec.X) <= 1e-6 and dir_vec.Y < 0.0):
        dir_vec = dir_vec.Negate()
        p0, p1 = p1, p0

    # Exterior normal vector in XY
    normal_vec = None
    try:
        orient = normalize_xy(wall.Orientation)
        if orient is not None and abs(orient.DotProduct(dir_vec)) < ORTHO_TOL:
            normal_vec = orient
    except Exception:
        normal_vec = None

    if normal_vec is None:
        # Left-hand perpendicular to canonical dir_vec (points Up for horizontal, Left for vertical)
        normal_vec = DB.XYZ(-dir_vec.Y, dir_vec.X, 0.0)

    width = 0.0
    try:
        width = wall.Width
    except Exception:
        width = mm_to_feet(200.0)

    is_curtain = False
    try:
        if wall.WallType and wall.WallType.Kind == DB.WallKind.Curtain:
            is_curtain = True
    except Exception:
        pass

    return {
        'wall': wall,
        'p0': p0,
        'p1': p1,
        'dir_vec': dir_vec,
        'normal_vec': normal_vec,
        'length': p0.DistanceTo(p1),
        'width': width,
        'is_curtain': is_curtain,
        'z': p0.Z,
    }


def _collect_planar_faces_from_geom(geom_elem):
    """Recursively collect all PlanarFace objects with valid References from GeometryElement."""
    faces = []
    if geom_elem is None:
        return faces

    for geom_obj in geom_elem:
        if isinstance(geom_obj, DB.Solid):
            if geom_obj.Faces.Size > 0 and geom_obj.Volume > 1e-9:
                for face in geom_obj.Faces:
                    if isinstance(face, DB.PlanarFace) and face.Reference is not None:
                        faces.append(face)
        elif isinstance(geom_obj, DB.GeometryInstance):
            try:
                inst_geom = geom_obj.GetInstanceGeometry()
                faces.extend(_collect_planar_faces_from_geom(inst_geom))
            except Exception:
                pass
    return faces


def extract_solid_planar_faces(element, view=None):
    """Extract PlanarFaces with ComputeReferences=True safely (without View/DetailLevel clash)."""
    faces = []
    if view is not None:
        try:
            opt = DB.Options()
            opt.ComputeReferences = True
            opt.IncludeNonVisibleObjects = False
            opt.View = view
            faces = _collect_planar_faces_from_geom(element.get_Geometry(opt))
        except Exception:
            faces = []

    if not faces:
        try:
            opt = DB.Options()
            opt.ComputeReferences = True
            opt.IncludeNonVisibleObjects = False
            opt.DetailLevel = DB.ViewDetailLevel.Fine
            faces = _collect_planar_faces_from_geom(element.get_Geometry(opt))
        except Exception:
            faces = []

    return faces


def _project_t(point, origin, dir_vec):
    """Project 2D XY vector (point - origin) onto unit dir_vec."""
    dx = point.X - origin.X
    dy = point.Y - origin.Y
    return dx * dir_vec.X + dy * dir_vec.Y


def _project_perp(point, origin, normal_vec):
    """Signed perpendicular XY distance from origin along unit normal_vec."""
    dx = point.X - origin.X
    dy = point.Y - origin.Y
    return dx * normal_vec.X + dy * normal_vec.Y


def _get_wall_side_face_t_refs(other_wall, origin, dir_vec):
    """Return list of (t, Reference) for Exterior and Interior side faces of other_wall."""
    results = []
    for layer in (DB.ShellLayerType.Exterior, DB.ShellLayerType.Interior):
        try:
            refs = DB.HostObjectUtils.GetSideFaces(other_wall, layer)
            if not refs:
                continue
            ref = refs[0]
            geom_obj = other_wall.GetGeometryObjectFromReference(ref)
            if isinstance(geom_obj, DB.PlanarFace):
                normal = geom_obj.FaceNormal
                if abs(normal.Z) < VERTICAL_Z_TOL and abs(normal.DotProduct(dir_vec)) > PARALLEL_TOL:
                    t_val = _project_t(geom_obj.Origin, origin, dir_vec)
                    results.append((t_val, ref))
        except Exception:
            continue
    return results


def get_wall_end_refs(wall, wall_info, view=None, include_joined=True):
    """Return sorted [(t, Reference), ...] for vertical faces perpendicular to the wall.

    Handles both free-standing walls and mitered/butt-joined walls at corners.
    """
    p0 = wall_info['p0']
    dir_vec = wall_info['dir_vec']
    t_refs = []

    # 1. Wall's own solid faces perpendicular to dir_vec
    faces = extract_solid_planar_faces(wall, view=view)
    for face in faces:
        normal = face.FaceNormal
        if abs(normal.Z) < VERTICAL_Z_TOL and abs(normal.DotProduct(dir_vec)) > PARALLEL_TOL:
            t_val = _project_t(face.Origin, p0, dir_vec)
            t_refs.append((t_val, face.Reference))

    # 2. Joined perpendicular walls at Start (0) and End (1) — handles 45-deg mitered corners!
    if include_joined:
        loc = wall.Location
        wall_id_val = get_id_val(wall.Id)
        for end_idx in (0, 1):
            try:
                joined_elems = loc.ElementsAtJoin[end_idx]
            except Exception:
                continue
            if not joined_elems:
                continue
            for other in joined_elems:
                if not isinstance(other, DB.Wall):
                    continue
                if get_id_val(other.Id) == wall_id_val:
                    continue
                other_info = get_wall_line_info(other)
                if other_info is None or other_info['is_curtain']:
                    continue
                if abs(other_info['dir_vec'].DotProduct(dir_vec)) < ORTHO_TOL:
                    t_refs.extend(_get_wall_side_face_t_refs(other, p0, dir_vec))

    t_refs.sort(key=lambda item: item[0])
    return t_refs


def get_wall_outermost_end_refs(wall, wall_info, view=None):
    """Return [min_pair, max_pair] representing the outermost ends of a straight wall."""
    all_ends = get_wall_end_refs(wall, wall_info, view=view, include_joined=True)
    if len(all_ends) < 2:
        return []
    return [all_ends[0], all_ends[-1]]


def get_wall_thickness_t_refs(wall, wall_info):
    """Return [(t, Reference), (t, Reference)] for Exterior and Interior faces of a wall."""
    if wall_info['is_curtain']:
        return []
    p0 = wall_info['p0']
    normal_vec = wall_info['normal_vec']
    results = []
    for layer in (DB.ShellLayerType.Exterior, DB.ShellLayerType.Interior):
        try:
            refs = DB.HostObjectUtils.GetSideFaces(wall, layer)
            if not refs:
                continue
            ref = refs[0]
            geom_obj = wall.GetGeometryObjectFromReference(ref)
            if isinstance(geom_obj, DB.PlanarFace):
                t_val = _project_perp(geom_obj.Origin, p0, normal_vec)
                results.append((t_val, ref))
            else:
                # Fallback scalar using layer sign
                t_val = wall_info['width'] * (0.5 if layer == DB.ShellLayerType.Exterior else -0.5)
                results.append((t_val, ref))
        except Exception:
            continue
    results.sort(key=lambda item: item[0])
    return results


def _segments_intersect_or_touch_xy(info_a, info_b, tol_ft):
    """Check if straight wall B intersects or touches straight wall A in XY."""
    p0_a = info_a['p0']
    dir_a = info_a['dir_vec']
    norm_a = info_a['normal_vec']
    len_a = info_a['length']
    half_w_a = info_a['width'] * 0.5 + tol_ft

    # Project endpoints of wall B into wall A's local frame (t along A, s perp to A)
    t_b0 = _project_t(info_b['p0'], p0_a, dir_a)
    t_b1 = _project_t(info_b['p1'], p0_a, dir_a)
    s_b0 = _project_perp(info_b['p0'], p0_a, norm_a)
    s_b1 = _project_perp(info_b['p1'], p0_a, norm_a)

    half_w_b = info_b['width'] * 0.5 + tol_ft

    # Must fall within wall A's length span (expanded by half_w_b)
    if max(t_b0, t_b1) < -half_w_b or min(t_b0, t_b1) > len_a + half_w_b:
        return False

    # Wall B's perpendicular span must cross or touch wall A's thickness band
    if max(s_b0, s_b1) < -half_w_a or min(s_b0, s_b1) > half_w_a:
        return False

    return True


def get_intersecting_wall_refs(wall, wall_info, candidate_walls, view=None):
    """Find side face references of all perpendicular walls intersecting this wall."""
    wall_id_val = get_id_val(wall.Id)
    p0 = wall_info['p0']
    dir_vec = wall_info['dir_vec']
    tol_ft = mm_to_feet(100.0)

    t_refs = []
    for other in candidate_walls:
        if get_id_val(other.Id) == wall_id_val:
            continue
        other_info = get_wall_line_info(other)
        if other_info is None or other_info['is_curtain']:
            continue
        # Must be perpendicular to target wall
        if abs(other_info['dir_vec'].DotProduct(dir_vec)) >= ORTHO_TOL:
            continue
        if not _segments_intersect_or_touch_xy(wall_info, other_info, tol_ft):
            continue
        t_refs.extend(_get_wall_side_face_t_refs(other, p0, dir_vec))

    t_refs.sort(key=lambda item: item[0])
    return t_refs


def get_door_width_approx(door):
    """Estimate door width in internal feet for fallback jamb detection."""
    width_params = (
        DB.BuiltInParameter.DOOR_WIDTH,
        DB.BuiltInParameter.FAMILY_WIDTH_PARAM,
        DB.BuiltInParameter.GENERIC_WIDTH,
    )
    for elem in (door, getattr(door, 'Symbol', None)):
        if elem is None:
            continue
        for bip in width_params:
            try:
                p = elem.get_Parameter(bip)
                if p and p.HasValue:
                    val = p.AsDouble()
                    if val > 0.1:
                        return val
            except Exception:
                continue
    return mm_to_feet(900.0)


def get_door_center_t_ref(door, origin, dir_vec):
    """Return (t, Reference) for door CenterLeftRight reference plane."""
    loc = door.Location
    if not isinstance(loc, DB.LocationPoint):
        return None
    door_pt = loc.Point
    t_center = _project_t(door_pt, origin, dir_vec)

    try:
        refs = door.GetReferences(DB.FamilyInstanceReferenceType.CenterLeftRight)
        if refs and len(refs) > 0:
            return (t_center, refs[0])
    except Exception:
        pass
    return None


def get_door_jamb_t_refs(door, host_wall, wall_info, view=None):
    """Return [(t_left, ref_left), (t_right, ref_right)] for a door's opening width.

    Strategy 1: Built-in FamilyInstanceReferenceType.Left & Right reference planes.
    Strategy 2 (Fallback for custom families): Wall solid opening jamb faces cut by the door.
    """
    loc = door.Location
    if not isinstance(loc, DB.LocationPoint):
        return []
    door_pt = loc.Point
    origin = wall_info['p0']
    dir_vec = wall_info['dir_vec']
    normal_vec = wall_info['normal_vec']

    approx_w = get_door_width_approx(door)
    t_center = _project_t(door_pt, origin, dir_vec)

    # Strategy 1: Standard Left / Right FamilyInstance reference planes
    try:
        left_refs = door.GetReferences(DB.FamilyInstanceReferenceType.Left)
        right_refs = door.GetReferences(DB.FamilyInstanceReferenceType.Right)
        if left_refs and right_refs and len(left_refs) > 0 and len(right_refs) > 0:
            # Order along wall dir_vec using door's HandOrientation alignment
            hand = normalize_xy(door.HandOrientation) if hasattr(door, 'HandOrientation') else None
            if hand is not None and hand.DotProduct(dir_vec) < 0:
                left_ref, right_ref = right_refs[0], left_refs[0]
            else:
                left_ref, right_ref = left_refs[0], right_refs[0]
            return [
                (t_center - approx_w * 0.5, left_ref),
                (t_center + approx_w * 0.5, right_ref),
            ]
    except Exception:
        pass

    # Strategy 2: Host wall opening jamb faces (vertical planar faces perpendicular to wall_dir)
    if host_wall is not None:
        faces = extract_solid_planar_faces(host_wall, view=view)
        search_half = approx_w * 0.75 + mm_to_feet(100.0)
        perp_limit = wall_info['width'] + mm_to_feet(150.0)

        left_candidates = []
        right_candidates = []
        for face in faces:
            normal = face.FaceNormal
            if abs(normal.Z) >= VERTICAL_Z_TOL:
                continue
            if abs(normal.DotProduct(dir_vec)) <= PARALLEL_TOL:
                continue
            # Must be near this door along the wall and across the wall
            t_face = _project_t(face.Origin, origin, dir_vec)
            s_face = abs(_project_perp(face.Origin, door_pt, normal_vec))
            if s_face > perp_limit:
                continue
            dt = t_face - t_center
            if abs(dt) > search_half or abs(dt) < mm_to_feet(50.0):
                continue
            if dt < 0:
                left_candidates.append((abs(dt - (-approx_w * 0.5)), t_face, face.Reference))
            else:
                right_candidates.append((abs(dt - (approx_w * 0.5)), t_face, face.Reference))

        if left_candidates and right_candidates:
            left_candidates.sort(key=lambda item: item[0])
            right_candidates.sort(key=lambda item: item[0])
            return [
                (left_candidates[0][1], left_candidates[0][2]),
                (right_candidates[0][1], right_candidates[0][2]),
            ]

    # Strategy 3: Door FamilyInstance symbol solid faces (handles Curtain Wall / flush doors)
    try:
        opt = DB.Options()
        opt.ComputeReferences = True
        opt.IncludeNonVisibleObjects = False
        if view is not None:
            opt.View = view
        else:
            opt.DetailLevel = DB.ViewDetailLevel.Fine
        geom_elem = door.get_Geometry(opt)
        sym_t_refs = []
        if geom_elem is not None:
            for g_obj in geom_elem:
                if isinstance(g_obj, DB.GeometryInstance):
                    xform = g_obj.Transform
                    sym_geom = g_obj.GetSymbolGeometry()
                    if sym_geom is None:
                        continue
                    for s_obj in sym_geom:
                        if isinstance(s_obj, DB.Solid) and s_obj.Faces.Size > 0 and s_obj.Volume > 1e-9:
                            for face in s_obj.Faces:
                                if isinstance(face, DB.PlanarFace) and face.Reference is not None:
                                    w_norm = xform.OfVector(face.FaceNormal)
                                    if abs(w_norm.Z) < VERTICAL_Z_TOL and abs(w_norm.DotProduct(dir_vec)) > PARALLEL_TOL:
                                        w_orig = xform.OfPoint(face.Origin)
                                        sym_t_refs.append((_project_t(w_orig, origin, dir_vec), face.Reference))
        if len(sym_t_refs) >= 2:
            sym_t_refs.sort(key=lambda item: item[0])
            if sym_t_refs[-1][0] - sym_t_refs[0][0] > mm_to_feet(200.0):
                return [sym_t_refs[0], sym_t_refs[-1]]
    except Exception:
        pass

    return []


def get_door_facing_side_sign(doors, wall_info):
    """Determine +1 or -1 along wall_info['normal_vec'] matching doors' FacingOrientation."""
    normal_vec = wall_info['normal_vec']
    score = 0.0
    for door in doors:
        try:
            facing = normalize_xy(door.FacingOrientation)
            if facing is not None:
                score += facing.DotProduct(normal_vec)
        except Exception:
            continue
    return -1.0 if score < -1e-6 else 1.0
