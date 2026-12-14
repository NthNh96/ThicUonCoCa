# -*- coding: utf-8 -*-
__title__ = "Move\nFurniture"
__doc__ = """Tự động di chuyển các family vật dụng tới sát 1 hoặc 2 mép tường hoàn thiện gần nhất:
- Hỗ trợ 9 category: Furniture, Furniture Systems, Plumbing Fixtures, Plumbing Equipment, Casework, Generic Models, Electrical Fixtures, Electrical Equipment, Mechanical Equipment.
- Quét chọn các vật dụng trước (hoặc chọn sẵn trước khi chạy tool), sau đó chọn 1 hoặc 2 tường muốn áp sát.
- Hỗ trợ áp sát đồng thời 2 mép tường giao góc (vuông góc hoặc góc xiên).
- Giữ nguyên vị trí tương đối giữa các vật dụng trong cùng lượt chọn (Move as Group).
- Hoạt động lặp liên tục, nhấn ESC để kết thúc."""

# ╦╔╦╗╔═╗╔═╗╦═╗╔╦╗╔═╗
# ║║║║╠═╝║ ║╠╦╝ ║ ╚═╗
# ╩╩ ╩╩  ╚═╝╩╚═ ╩ ╚═╝ IMPORTS
# ==================================================
import math
from System.Collections.Generic import List
from Autodesk.Revit.DB import (
    Arc,
    BuiltInCategory,
    Curve,
    CylindricalFace,
    ElementId,
    ElementTransformUtils,
    FailureProcessingResult,
    FailureSeverity,
    FamilyInstance,
    GeometryInstance,
    HostObjectUtils,
    IFailuresPreprocessor,
    Line,
    LocationCurve,
    Mesh,
    Options,
    PlanarFace,
    PolyLine,
    ShellLayerType,
    Solid,
    Transaction,
    ViewDetailLevel,
    Wall,
    XYZ,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI import TaskDialog
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType


# ╦  ╦╔═╗╦═╗╦╔═╗╔╗ ╦  ╔═╗╔═╗
# ╚╗╔╝╠═╣╠╦╝║╠═╣╠╩╗║  ║╣ ╚═╗
#  ╚╝ ╩ ╩╩╚═╩╩ ╩╚═╝╩═╝╚═╝╚═╝ VARIABLES
# ==================================================
uidoc = __revit__.ActiveUIDocument           # type: UIDocument
doc = uidoc.Document                         # type: Document
selection = uidoc.Selection                  # type: Selection

MM_TO_FT = 1.0 / 304.8
MIN_MOVE_FT = 0.05 * MM_TO_FT                # Bỏ qua dịch chuyển nhỏ hơn 0.05 mm
FACE_NORMAL_Z_TOL = 0.05                     # Chỉ xét mặt đứng của tường
Z_OVERLAP_TOL_FT = 5.0 * MM_TO_FT
SIN_PARALLEL_TOL = math.sin(math.radians(2.0))  # Ngưỡng coi 2 tường là song song

_SUBCAT_IGNORE_KEYWORDS = (
    u"clearance",
    u"maintenance",
    u"invisible",
    u"hidden",
    u"swing",
    u"reference",
    u"centerline",
    u"center line",
    u"axis",
    u"symbolic",
    u"opening",
)


def _eid_val(eid):
    if eid is None:
        return -1
    if hasattr(eid, "Value"):
        return int(eid.Value)
    return int(eid.IntegerValue)


def _build_allowed_category_ids():
    bic_names = (
        "OST_Furniture",
        "OST_FurnitureSystems",
        "OST_PlumbingFixtures",
        "OST_PlumbingEquipment",
        "OST_Casework",
        "OST_GenericModel",
        "OST_ElectricalFixtures",
        "OST_ElectricalEquipment",
        "OST_MechanicalEquipment",
    )
    cat_ids = set()
    for name in bic_names:
        bic = getattr(BuiltInCategory, name, None)
        if bic is not None:
            try:
                cat_ids.add(_eid_val(ElementId(bic)))
            except Exception:
                try:
                    cat_ids.add(int(bic))
                except Exception:
                    pass
    return cat_ids


ALLOWED_CAT_IDS = _build_allowed_category_ids()


# ╔═╗╦╦ ╔╦╗╔═╗╦═╗╔═╗  Θ  ╦ ╦╔═╗╦  ╔═╗╔═╗╦═╗╔═╗
# ╠╣ ║║  ║ ║╣ ╠╦╝╚═╗  &  ╠═╣║╣ ║  ╠═╝║╣ ╠╦╝╚═╗
# ╚  ╩╩═╝╩ ╚═╝╩╚═╚═╝     ╩ ╩╚═╝╩═╝╩  ╚═╝╩╚═╚═╝
# ==================================================
class WarningSwallower(IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        for fmsg in failuresAccessor.GetFailureMessages():
            if fmsg.GetSeverity() == FailureSeverity.Warning:
                failuresAccessor.DeleteWarning(fmsg)
        return FailureProcessingResult.Continue


def _is_valid_furniture_element(elem):
    if elem is None:
        return False
    cat = elem.Category
    if cat is None:
        return False
    if _eid_val(cat.Id) not in ALLOWED_CAT_IDS:
        return False
    # Loại trừ ElementType / FamilySymbol nếu vô tình lọt qua
    if elem.Location is None and not isinstance(elem, FamilyInstance):
        return False
    return True


class FurnitureSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return _is_valid_furniture_element(elem)

    def AllowReference(self, reference, position):
        return False


class WallSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        if not isinstance(elem, Wall):
            return False
        loc = elem.Location
        if not isinstance(loc, LocationCurve):
            return False
        curve = loc.Curve
        return isinstance(curve, Line) or isinstance(curve, Arc)

    def AllowReference(self, reference, position):
        return False


def _filter_top_level_elements(elements):
    """Loại bỏ nested shared family con nếu family cha cũng nằm trong tập chọn."""
    selected_ids = set(_eid_val(e.Id) for e in elements)
    result = []
    seen = set()
    for elem in elements:
        eid = _eid_val(elem.Id)
        if eid in seen:
            continue
        seen.add(eid)

        has_selected_ancestor = False
        if isinstance(elem, FamilyInstance):
            parent = getattr(elem, "SuperComponent", None)
            while parent is not None:
                if _eid_val(parent.Id) in selected_ids:
                    has_selected_ancestor = True
                    break
                parent = getattr(parent, "SuperComponent", None)
        if not has_selected_ancestor:
            result.append(elem)
    return result


# ╔═╗╔═╗╔═╗╔╦╗╔═╗╔╦╗╦═╗╦ ╦  ╔═╗╦═╗╔═╗╦╔═╗╔═╗╔╦╗╦╔═╗╔╗╔
# ║ ╦║╣ ║ ║║║║║╣  ║ ╠╦╝╚╦╝  ╠═╝╠╦╝║ ║║║╣ ║   ║ ║║ ║║║║
# ╚═╝╚═╝╚═╝╩ ╩╚═╝ ╩ ╩╚═ ╩   ╩  ╩╚═╚═╝╚╝╚═╝╚═╝ ╩ ╩╚═╝╝╚╝
# ==================================================
def _is_ignored_graphics_style(geom_obj):
    try:
        gs_id = geom_obj.GraphicsStyleId
        if gs_id is None or gs_id == ElementId.InvalidElementId:
            return False
        gs = doc.GetElement(gs_id)
        if gs is None or gs.GraphicsStyleCategory is None:
            return False
        cname = (gs.GraphicsStyleCategory.Name or u"").lower()
        for kw in _SUBCAT_IGNORE_KEYWORDS:
            if kw in cname:
                return True
    except Exception:
        pass
    return False


def _append_point(target, pt, xform):
    if xform is not None:
        pt = xform.OfPoint(pt)
    target.append((pt.X, pt.Y, pt.Z))


def _collect_geom_points(geom_elem, solid_pts, fallback_solid_pts, curve_pts, fallback_curve_pts, xform=None):
    """Thu thập điểm hình học thực tế (ưu tiên 3D Solid/Mesh, fallback Curve), chuẩn tọa độ World cho mọi cấp nested."""
    if geom_elem is None:
        return

    for obj in geom_elem:
        if isinstance(obj, GeometryInstance):
            try:
                inst_xform = obj.Transform
                if xform is not None:
                    next_xform = xform.Multiply(inst_xform)
                else:
                    next_xform = inst_xform
                sym_geom = obj.SymbolGeometry
                _collect_geom_points(
                    sym_geom, solid_pts, fallback_solid_pts, curve_pts, fallback_curve_pts, next_xform
                )
            except Exception:
                try:
                    inst_geom = obj.GetInstanceGeometry()
                    _collect_geom_points(
                        inst_geom, solid_pts, fallback_solid_pts, curve_pts, fallback_curve_pts, xform
                    )
                except Exception:
                    pass
            continue

        if isinstance(obj, Solid):
            try:
                if obj.Faces.Size == 0 and obj.Edges.Size == 0:
                    continue
                if obj.Volume <= 1e-11 and obj.Faces.Size == 0:
                    continue
            except Exception:
                continue

            target = fallback_solid_pts if _is_ignored_graphics_style(obj) else solid_pts
            added_face_pt = False
            try:
                for face in obj.Faces:
                    try:
                        mesh = face.Triangulate()
                        if mesh is not None:
                            for i in range(mesh.Vertices.Count):
                                _append_point(target, mesh.Vertices[i], xform)
                                added_face_pt = True
                    except Exception:
                        pass
            except Exception:
                pass

            if not added_face_pt:
                try:
                    for edge in obj.Edges:
                        for pt in edge.Tessellate():
                            _append_point(target, pt, xform)
                except Exception:
                    pass
            continue

        if isinstance(obj, Mesh):
            target = fallback_solid_pts if _is_ignored_graphics_style(obj) else solid_pts
            try:
                for i in range(obj.Vertices.Count):
                    _append_point(target, obj.Vertices[i], xform)
            except Exception:
                pass
            continue

        if isinstance(obj, Curve):
            target = fallback_curve_pts if _is_ignored_graphics_style(obj) else curve_pts
            try:
                for pt in obj.Tessellate():
                    _append_point(target, pt, xform)
            except Exception:
                pass
            continue

        if isinstance(obj, PolyLine):
            target = fallback_curve_pts if _is_ignored_graphics_style(obj) else curve_pts
            try:
                for pt in obj.GetCoordinates():
                    _append_point(target, pt, xform)
            except Exception:
                pass
            continue


def _get_element_points(elem, active_view):
    """Lấy tập điểm đại diện cho hình học thực tế của vật dụng."""
    solid_pts = []
    fallback_solid_pts = []
    curve_pts = []
    fallback_curve_pts = []

    # Ưu tiên 1: Hình học 3D Fine không gồm đối tượng ẩn
    try:
        opt3d = Options()
        opt3d.ComputeReferences = False
        opt3d.IncludeNonVisibleObjects = False
        opt3d.DetailLevel = ViewDetailLevel.Fine
        geom3d = elem.get_Geometry(opt3d)
        _collect_geom_points(geom3d, solid_pts, fallback_solid_pts, curve_pts, fallback_curve_pts)
    except Exception:
        pass

    if solid_pts:
        return solid_pts

    # Ưu tiên 2: Hình học theo Active View (hữu ích cho Family 2D như công tắc/ổ cắm)
    if active_view is not None:
        v_solid = []
        v_fb_solid = []
        v_curve = []
        v_fb_curve = []
        try:
            optv = Options()
            optv.ComputeReferences = False
            optv.IncludeNonVisibleObjects = False
            optv.View = active_view
            geomv = elem.get_Geometry(optv)
            _collect_geom_points(geomv, v_solid, v_fb_solid, v_curve, v_fb_curve)
        except Exception:
            pass

        if v_solid:
            return v_solid
        if fallback_solid_pts:
            return fallback_solid_pts
        if v_curve:
            return v_curve
        if curve_pts:
            return curve_pts
        if v_fb_solid:
            return v_fb_solid
        if v_fb_curve:
            return v_fb_curve
    else:
        if fallback_solid_pts:
            return fallback_solid_pts
        if curve_pts:
            return curve_pts

    if fallback_curve_pts:
        return fallback_curve_pts

    # Ưu tiên 3: Fallback BoundingBox
    bb = None
    try:
        if active_view is not None:
            bb = elem.get_BoundingBox(active_view)
    except Exception:
        bb = None
    if bb is None:
        try:
            bb = elem.get_BoundingBox(None)
        except Exception:
            bb = None

    if bb is not None:
        mn, mx = bb.Min, bb.Max
        return [
            (mn.X, mn.Y, mn.Z),
            (mx.X, mn.Y, mn.Z),
            (mx.X, mx.Y, mn.Z),
            (mn.X, mx.Y, mn.Z),
            (mn.X, mn.Y, mx.Z),
            (mx.X, mx.Y, mx.Z),
        ]

    return []


def _get_group_points_and_z_range(elements, active_view):
    all_pts = []
    z_min = None
    z_max = None
    for elem in elements:
        pts = _get_element_points(elem, active_view)
        for pt in pts:
            all_pts.append(pt)
            z = pt[2]
            if z_min is None or z < z_min:
                z_min = z
            if z_max is None or z > z_max:
                z_max = z
    return all_pts, z_min, z_max


# ╦ ╦╔═╗╦  ╦    ╔═╗╦╔╗╔╦╔═╗╦ ╦  ╔═╗╔═╗╔═╗╔═╗╔═╗
# ║║║╠═╣║  ║    ╠╣ ║║║║║╚═╗╠═╣  ╠╣ ╠═╣║  ║╣ ╚═╗
# ╚╩╝╩ ╩╩═╝╩═╝  ╚  ╩╝╚╝╩╚═╝╩ ╩  ╚  ╩ ╩╚═╝╚═╝╚═╝
# ==================================================
def _get_wall_unit_normal_2d_straight(wall, line):
    """Lấy vector pháp tuyến đơn vị 2D của tường thẳng."""
    try:
        orient = wall.Orientation
        if orient is not None:
            ln = math.hypot(orient.X, orient.Y)
            if ln > 1e-9:
                return (orient.X / ln, orient.Y / ln)
    except Exception:
        pass

    p0 = line.GetEndPoint(0)
    p1 = line.GetEndPoint(1)
    dx = p1.X - p0.X
    dy = p1.Y - p0.Y
    ln = math.hypot(dx, dy)
    if ln < 1e-9:
        return None
    return (-dy / ln, dx / ln)


def _get_face_z_bounds(face):
    try:
        mesh = face.Triangulate()
        if mesh is not None and mesh.Vertices.Count > 0:
            z0 = mesh.Vertices[0].Z
            z_min = z0
            z_max = z0
            for i in range(1, mesh.Vertices.Count):
                z = mesh.Vertices[i].Z
                if z < z_min:
                    z_min = z
                if z > z_max:
                    z_max = z
            return z_min, z_max
    except Exception:
        pass
    return None, None


def _get_wall_side_faces(wall, shell_type):
    """Lấy danh sách mặt bên hoàn thiện (hỗ trợ cả Basic Wall và Stacked Wall)."""
    walls_to_check = [wall]
    try:
        if getattr(wall, "IsStackedWall", False):
            sub_ids = wall.GetStackedWallMemberIds()
            sub_walls = [doc.GetElement(sid) for sid in sub_ids]
            sub_walls = [w for w in sub_walls if isinstance(w, Wall)]
            if sub_walls:
                walls_to_check = sub_walls
    except Exception:
        pass

    faces = []
    for w in walls_to_check:
        try:
            refs = HostObjectUtils.GetSideFaces(w, shell_type)
            for ref in refs:
                gobj = w.GetGeometryObjectFromReference(ref)
                if gobj is not None:
                    faces.append(gobj)
        except Exception:
            pass
    return faces


def _pick_representative_plane_proj(faces, n_ref, z_min, z_max):
    """Chọn tọa độ chiếu mặt hoàn thiện tốt nhất dọc theo n_ref (ưu tiên trùng cao độ Z)."""
    nx, ny = n_ref
    overlapping = []
    all_candidates = []

    for face in faces:
        if not isinstance(face, PlanarFace):
            continue
        try:
            fn = face.FaceNormal
            if abs(fn.Z) > FACE_NORMAL_Z_TOL:
                continue
            fn_len = math.hypot(fn.X, fn.Y)
            if fn_len < 1e-6:
                continue
            # Kiểm tra mặt song song với tường
            dot_n = abs((fn.X / fn_len) * nx + (fn.Y / fn_len) * ny)
            if dot_n < 0.95:
                continue
            orig = face.Origin
            proj = orig.X * nx + orig.Y * ny
            area = 0.0
            try:
                area = float(face.Area)
            except Exception:
                pass
            all_candidates.append((area, proj))

            if z_min is not None and z_max is not None:
                fz_min, fz_max = _get_face_z_bounds(face)
                if fz_min is not None and fz_max is not None:
                    if fz_max >= (z_min - Z_OVERLAP_TOL_FT) and fz_min <= (z_max + Z_OVERLAP_TOL_FT):
                        overlapping.append((area, proj))
        except Exception:
            pass

    pool = overlapping if overlapping else all_candidates
    if not pool:
        return None
    # Chọn mặt có diện tích lớn nhất trong nhóm phù hợp
    pool.sort(key=lambda item: item[0], reverse=True)
    return pool[0][1]


def _get_straight_wall_finish_bounds(wall, line, z_min, z_max):
    """Trả về (n_ref, d_low, d_high) dọc theo pháp tuyến đơn vị n_ref của tường thẳng."""
    n_ref = _get_wall_unit_normal_2d_straight(wall, line)
    if n_ref is None:
        return None, None, None
    nx, ny = n_ref

    ext_faces = _get_wall_side_faces(wall, ShellLayerType.Exterior)
    int_faces = _get_wall_side_faces(wall, ShellLayerType.Interior)

    p_ext = _pick_representative_plane_proj(ext_faces, n_ref, z_min, z_max)
    p_int = _pick_representative_plane_proj(int_faces, n_ref, z_min, z_max)

    if p_ext is not None and p_int is not None:
        return n_ref, min(p_ext, p_int), max(p_ext, p_int)

    # Fallback 1: Chiếu hình học 3D của tường (hữu ích cho Curtain Wall)
    wall_pts = _get_element_points(wall, None)
    if wall_pts:
        projs = [pt[0] * nx + pt[1] * ny for pt in wall_pts]
        return n_ref, min(projs), max(projs)

    # Fallback 2: LocationCurve +/- Width / 2
    p0 = line.GetEndPoint(0)
    base_proj = p0.X * nx + p0.Y * ny
    half_w = 0.0
    try:
        half_w = 0.5 * float(wall.Width)
    except Exception:
        pass
    return n_ref, base_proj - half_w, base_proj + half_w


def _compute_constraint_straight_wall(wall, line, group_pts, z_min, z_max):
    """Trả về ràng buộc tuyến tính (nx, ny, delta) để nhóm áp sát mép hoàn thiện gần nhất của tường thẳng."""
    n_ref, d_low, d_high = _get_straight_wall_finish_bounds(wall, line, z_min, z_max)
    if n_ref is None or d_low is None or d_high is None:
        return None

    nx, ny = n_ref
    projs = [pt[0] * nx + pt[1] * ny for pt in group_pts]
    g_min = min(projs)
    g_max = max(projs)
    g_mid = 0.5 * (g_min + g_max)
    d_mid = 0.5 * (d_low + d_high)

    if g_mid >= d_mid:
        # Nhóm nằm về phía mặt d_high -> đưa mép gần nhất (g_min) chạm đúng d_high
        delta = d_high - g_min
    else:
        # Nhóm nằm về phía mặt d_low -> đưa mép gần nhất (g_max) chạm đúng d_low
        delta = d_low - g_max

    return (nx, ny, delta)


def _get_arc_wall_finish_radii(wall, arc):
    """Lấy tâm 2D và 2 bán kính mặt hoàn thiện (r_low, r_high) của tường cong."""
    center = arc.Center
    cx, cy = center.X, center.Y
    radii = []

    for shell_type in (ShellLayerType.Exterior, ShellLayerType.Interior):
        for face in _get_wall_side_faces(wall, shell_type):
            if isinstance(face, CylindricalFace):
                try:
                    # Bán kính tại mặt trụ hoàn thiện
                    rad = face.get_Radius(0).GetLength()
                    if rad > 1e-6:
                        radii.append(rad)
                except Exception:
                    pass

    if len(radii) >= 2:
        return (cx, cy), min(radii), max(radii)

    r_base = float(arc.Radius)
    half_w = 0.0
    try:
        half_w = 0.5 * float(wall.Width)
    except Exception:
        pass
    return (cx, cy), max(0.0, r_base - half_w), r_base + half_w


def _compute_constraint_arc_wall(wall, arc, group_pts):
    """Trả về ràng buộc tuyến tính cục bộ (nx, ny, delta) theo phương xuyên tâm cho tường cong."""
    (cx, cy), r_low, r_high = _get_arc_wall_finish_radii(wall, arc)
    xs = [pt[0] for pt in group_pts]
    ys = [pt[1] for pt in group_pts]
    gx = 0.5 * (min(xs) + max(xs))
    gy = 0.5 * (min(ys) + max(ys))

    vx = gx - cx
    vy = gy - cy
    dist_mid = math.hypot(vx, vy)
    if dist_mid < 1e-6:
        return None
    nx = vx / dist_mid
    ny = vy / dist_mid

    # Chiếu hình học theo trục bán kính đi qua tâm nhóm (cục bộ tiếp tuyến mặt trụ)
    projs = [(pt[0] - cx) * nx + (pt[1] - cy) * ny for pt in group_pts]
    g_min = min(projs)
    g_max = max(projs)
    g_mid = 0.5 * (g_min + g_max)
    r_mid = 0.5 * (r_low + r_high)

    if g_mid >= r_mid:
        delta = r_high - g_min
    else:
        delta = r_low - g_max

    return (nx, ny, delta)


def _compute_wall_constraint(wall, group_pts, z_min, z_max):
    loc = wall.Location
    if not isinstance(loc, LocationCurve):
        return None
    curve = loc.Curve

    if isinstance(curve, Line):
        return _compute_constraint_straight_wall(wall, curve, group_pts, z_min, z_max)
    if isinstance(curve, Arc):
        return _compute_constraint_arc_wall(wall, curve, group_pts)
    return None


def _compute_move_vector(walls, elements, active_view):
    """Tính vector dịch chuyển để nhóm vật dụng áp sát 1 hoặc 2 mép tường hoàn thiện."""
    group_pts, z_min, z_max = _get_group_points_and_z_range(elements, active_view)
    if not group_pts:
        return None, None

    constraints = []
    for wall in walls:
        c = _compute_wall_constraint(wall, group_pts, z_min, z_max)
        if c is not None:
            constraints.append(c)

    if not constraints:
        return None, None

    if len(constraints) == 1:
        nx, ny, delta = constraints[0]
        if abs(delta) < MIN_MOVE_FT:
            return XYZ.Zero, None
        return XYZ(delta * nx, delta * ny, 0.0), None

    # 2 tường: giải hệ tuyến tính n1·v = d1 và n2·v = d2 (hỗ trợ cả vuông góc lẫn góc xiên)
    (n1x, n1y, d1) = constraints[0]
    (n2x, n2y, d2) = constraints[1]
    det = n1x * n2y - n1y * n2x

    if abs(det) < SIN_PARALLEL_TOL:
        # 2 tường song song -> tự động áp sát tường gần nhất
        if abs(d1) <= abs(d2):
            nx, ny, delta = n1x, n1y, d1
        else:
            nx, ny, delta = n2x, n2y, d2
        note = u"Hai tường đã chọn song song nhau nên chỉ áp sát vào tường gần nhất."
        if abs(delta) < MIN_MOVE_FT:
            return XYZ.Zero, note
        return XYZ(delta * nx, delta * ny, 0.0), note

    vx = (d1 * n2y - d2 * n1y) / det
    vy = (n1x * d2 - n2x * d1) / det
    vec = XYZ(vx, vy, 0.0)
    if vec.GetLength() < MIN_MOVE_FT:
        return XYZ.Zero, None
    return vec, None


# ╔╦╗╔═╗╦╔╗╔  ╦  ╔═╗╔═╗╔═╗
# ║║║╠═╣║║║║  ║  ║ ║║ ║╠═╝
# ╩ ╩╩ ╩╩╝╚╝  ╩═╝╚═╝╚═╝╩
# ==================================================
def _get_preselected_furniture():
    pre_ids = list(selection.GetElementIds())
    if not pre_ids:
        return []
    elems = []
    for eid in pre_ids:
        elem = doc.GetElement(eid)
        if _is_valid_furniture_element(elem):
            elems.append(elem)
    return elems


def _set_selection_ids(elements):
    id_list = List[ElementId]()
    for e in elements:
        id_list.Add(e.Id)
    try:
        selection.SetElementIds(id_list)
    except Exception:
        pass


def _clear_selection():
    try:
        selection.SetElementIds(List[ElementId]())
    except Exception:
        pass


def _move_group_to_walls(elements, walls, active_view):
    top_elems = _filter_top_level_elements(elements)
    if not top_elems:
        return

    pinned_elems = [e for e in top_elems if getattr(e, "Pinned", False)]
    movable_elems = [e for e in top_elems if not getattr(e, "Pinned", False)]

    if not movable_elems:
        TaskDialog.Show(
            "Move Furniture",
            u"Tất cả vật dụng đã chọn đang bị Pin nên không thể di chuyển.",
        )
        return

    move_vec, note = _compute_move_vector(walls, movable_elems, active_view)
    if move_vec is None:
        TaskDialog.Show(
            "Move Furniture",
            u"Không xác định được hình học của vật dụng hoặc tường đã chọn.",
        )
        return

    failed_count = 0
    if move_vec.GetLength() >= MIN_MOVE_FT:
        t = Transaction(doc, "Move Furniture to Wall")
        t.Start()
        try:
            fail_opts = t.GetFailureHandlingOptions()
            fail_opts.SetFailuresPreprocessor(WarningSwallower())
            t.SetFailureHandlingOptions(fail_opts)

            for elem in movable_elems:
                try:
                    ElementTransformUtils.MoveElement(doc, elem.Id, move_vec)
                except Exception:
                    failed_count += 1

            t.Commit()
        except Exception:
            if t.HasStarted():
                t.RollBack()
            raise

    if note or pinned_elems or failed_count > 0:
        msgs = []
        if note:
            msgs.append(u"- " + note)
        if pinned_elems:
            msgs.append(u"- {} vật dụng đang bị Pin nên được bỏ qua.".format(len(pinned_elems)))
        if failed_count > 0:
            msgs.append(
                u"- {} vật dụng không thể di chuyển (có thể bị khóa Host hoặc nằm trong Model Group).".format(
                    failed_count
                )
            )
        TaskDialog.Show("Move Furniture", u"\n".join(msgs))


def _pick_one_or_two_walls(wall_filter, elements):
    """Cho phép chọn 1 hoặc 2 tường (nhấn Finish để xác nhận, ESC để thoát)."""
    while True:
        _set_selection_ids(elements)
        try:
            wall_refs = selection.PickObjects(
                ObjectType.Element,
                wall_filter,
                "Chon 1 hoac 2 tuong hoan thien -> Finish (hoac ESC de thoat)",
            )
        except OperationCanceledException:
            return None

        walls = []
        seen_ids = set()
        if wall_refs:
            for ref in wall_refs:
                w = doc.GetElement(ref.ElementId)
                if isinstance(w, Wall):
                    wid = _eid_val(w.Id)
                    if wid not in seen_ids:
                        seen_ids.add(wid)
                        walls.append(w)

        if not walls:
            continue

        if len(walls) > 2:
            TaskDialog.Show(
                "Move Furniture",
                u"Bạn đã chọn {} tường. Vui lòng chỉ chọn 1 hoặc 2 tường.".format(len(walls)),
            )
            continue

        return walls


def main():
    furn_filter = FurnitureSelectionFilter()
    wall_filter = WallSelectionFilter()
    use_preselection = True

    while True:
        # Bước 1: Lấy vật dụng (ưu tiên selection sẵn có ở lượt đầu nếu hợp lệ)
        elements = []
        if use_preselection:
            use_preselection = False
            elements = _get_preselected_furniture()

        if not elements:
            try:
                refs = selection.PickObjects(
                    ObjectType.Element,
                    furn_filter,
                    "Quet chon vat dung -> Finish (hoac ESC de thoat)",
                )
            except OperationCanceledException:
                break

            if not refs:
                continue

            for ref in refs:
                elem = doc.GetElement(ref.ElementId)
                if _is_valid_furniture_element(elem):
                    elements.append(elem)

            if not elements:
                continue

        # Bước 2: Chọn 1 hoặc 2 tường hoàn thiện muốn vật dụng áp sát tới
        walls = _pick_one_or_two_walls(wall_filter, elements)
        if walls is None:
            _clear_selection()
            break

        # Bước 3: Di chuyển nhóm vật dụng sát mép tường
        active_view = doc.ActiveView
        _move_group_to_walls(elements, walls, active_view)

        _clear_selection()
        try:
            uidoc.RefreshActiveView()
        except Exception:
            pass


if __name__ == "__main__":
    main()
