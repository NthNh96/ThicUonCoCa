# -*- coding: utf-8 -*-
"""FarClip:
Tu dong dieu chinh Far Clip (chieu sau) va Crop Trai/Phai cua Elevation View
om theo pham vi Room (ho tro ca Host Room va Revit Link Room), cach ranh gioi
tuong ngan Room hoac Room Separation Line ra ngoai mot khoang offset (mac dinh 300mm).
Giu Shift + Click de tuy chinh khoang offset (mm).
"""
from __future__ import division, print_function

import re

from Autodesk.Revit.DB import (
    BoundingBoxXYZ,
    BuiltInCategory,
    BuiltInParameter,
    ElevationMarker,
    FilteredElementCollector,
    Line,
    RevitLinkInstance,
    SpatialElementBoundaryLocation,
    SpatialElementBoundaryOptions,
    Transaction,
    Transform,
    View,
    ViewSection,
    ViewSheet,
    ViewType,
    Viewport,
    XYZ,
)
from Autodesk.Revit.DB.Architecture import Room

from pyrevit import DB, forms, revit, script

try:
    from revit_compat import get_element_name, get_id_val, mm_to_feet
except Exception:
    def get_id_val(element_id):
        if element_id is None:
            return -1
        if hasattr(element_id, "Value"):
            return int(element_id.Value)
        return int(element_id.IntegerValue)

    def mm_to_feet(mm_value):
        val = float(mm_value)
        if hasattr(DB, "UnitTypeId"):
            return DB.UnitUtils.ConvertToInternalUnits(val, DB.UnitTypeId.Millimeters)
        return val / 304.8

    def get_element_name(elem):
        if elem is None:
            return u""
        try:
            return DB.Element.Name.__get__(elem)
        except Exception:
            try:
                return elem.Name
            except Exception:
                return u""


doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()

TOOL_TITLE = u"FarClip"
CONFIG_SECTION = "tenkaizu_farclip_v1"
DEFAULT_OFFSET_MM = 300.0
MIN_FAR_CLIP_MM = 50.0
CLIP_FRONT_EPS_MM = 1.0

PLAN_VIEW_TYPES = (
    ViewType.FloorPlan,
    ViewType.CeilingPlan,
    ViewType.AreaPlan,
    ViewType.EngineeringPlan,
)
TARGET_VIEW_TYPES = (
    ViewType.Elevation,
    ViewType.Section,
)


# ==============================================================================
# TIỆN ÍCH CƠ BẢN & CẤU HÌNH OFFSET
# ==============================================================================
def to_unicode(val):
    if val is None:
        return u""
    try:
        return unicode(val)
    except NameError:
        return str(val)
    except Exception:
        return u""


def feet_to_mm(ft_value):
    val = float(ft_value)
    if hasattr(DB, "UnitTypeId"):
        return DB.UnitUtils.ConvertFromInternalUnits(val, DB.UnitTypeId.Millimeters)
    return val * 304.8


def natural_sort_key(text):
    parts = re.split(r"([0-9]+)", to_unicode(text))
    key = []
    for p in parts:
        if p and p.isdigit():
            try:
                key.append((0, int(p)))
                continue
            except Exception:
                pass
        key.append((1, p.lower()))
    return key


def load_offset_mm():
    try:
        cfg = script.get_config(CONFIG_SECTION)
        val = cfg.get_option("offset_mm", DEFAULT_OFFSET_MM)
        fval = float(val)
        if fval >= 0.0:
            return fval
    except Exception:
        pass
    return DEFAULT_OFFSET_MM


def save_offset_mm(offset_mm):
    try:
        cfg = script.get_config(CONFIG_SECTION)
        cfg.offset_mm = float(offset_mm)
        script.save_config()
    except Exception:
        pass


def configure_offset_if_shiftclick(current_offset_mm):
    """Giữ Shift + Click để thay đổi khoảng offset (mm) cách ranh giới Room."""
    is_shift = False
    try:
        is_shift = bool(__shiftclick__)
    except NameError:
        is_shift = False

    if not is_shift:
        return current_offset_mm, True

    raw = forms.ask_for_string(
        default=u"{:g}".format(current_offset_mm),
        prompt=u"Nhập khoảng cách mở rộng ra ngoài ranh giới Room / Room Separation Line (mm):",
        title=u"{} - Thiết lập Offset".format(TOOL_TITLE),
    )
    if raw is None:
        return current_offset_mm, False

    try:
        new_val = float(to_unicode(raw).strip().replace(u",", u"."))
        if new_val < 0.0:
            raise ValueError("negative")
    except Exception:
        forms.alert(
            u"Giá trị nhập không hợp lệ. Vui lòng nhập số không âm (ví dụ: 300).",
            title=TOOL_TITLE,
        )
        return current_offset_mm, False

    save_offset_mm(new_val)
    return new_val, True


def horizontal_unit(vec):
    if vec is None:
        return None
    v2 = XYZ(vec.X, vec.Y, 0.0)
    length = v2.GetLength()
    if length <= 1e-9:
        return None
    return v2.Normalize()


def get_view_axes(view):
    """Trả về (right_dir, look_dir) là 2 vector đơn vị nằm ngang (XY).
    look_dir = -ViewDirection (hướng từ mặt cắt nhìn sâu vào Far Clip).
    """
    try:
        right_dir = horizontal_unit(view.RightDirection)
        look_dir = horizontal_unit(view.ViewDirection.Negate())
    except Exception:
        return None, None
    if right_dir is None or look_dir is None:
        return None, None
    return right_dir, look_dir


# ==============================================================================
# THU THẬP ELEVATION MARKER & ROOM (HOST + REVIT LINK)
# ==============================================================================
def build_elevation_marker_map():
    """Ánh xạ view_id_int -> ElevationMarker chứa view đó."""
    marker_map = {}
    try:
        markers = FilteredElementCollector(doc).OfClass(ElevationMarker).ToElements()
    except Exception:
        markers = []

    for marker in markers:
        try:
            max_cnt = int(marker.MaximumViewCount)
        except Exception:
            max_cnt = 4
        for idx in range(max_cnt):
            try:
                vid = marker.GetViewId(idx)
                vid_int = get_id_val(vid)
                if vid_int > 0:
                    marker_map[vid_int] = marker
            except Exception:
                continue
    return marker_map


def get_view_phase(view):
    if view is None:
        return None
    try:
        p = view.get_Parameter(BuiltInParameter.VIEW_PHASE)
        if p and p.HasValue:
            pid = p.AsElementId()
            if pid and get_id_val(pid) > 0:
                return doc.GetElement(pid)
    except Exception:
        pass
    return None


def get_room_phase_id(room):
    try:
        p = room.get_Parameter(BuiltInParameter.ROOM_PHASE)
        if p and p.HasValue:
            return get_id_val(p.AsElementId())
    except Exception:
        pass
    return -1


def get_room_phase_name(room, rdoc):
    try:
        p = room.get_Parameter(BuiltInParameter.ROOM_PHASE)
        if p and p.HasValue:
            ph = rdoc.GetElement(p.AsElementId())
            if ph is not None:
                return to_unicode(get_element_name(ph)).strip()
    except Exception:
        pass
    return u""


def get_room_display_name(room):
    num = u""
    name = u""
    try:
        p_num = room.get_Parameter(BuiltInParameter.ROOM_NUMBER)
        if p_num and p_num.HasValue:
            num = to_unicode(p_num.AsString()).strip()
    except Exception:
        pass
    try:
        p_name = room.get_Parameter(BuiltInParameter.ROOM_NAME)
        if p_name and p_name.HasValue:
            name = to_unicode(p_name.AsString()).strip()
    except Exception:
        pass
    if num and name:
        return u"{} - {}".format(num, name)
    return name or num or u"Room #{}".format(get_id_val(room.Id))


def make_room_key(link_inst_id_int, room_id_int):
    return u"{}:{}".format(int(link_inst_id_int), int(room_id_int))


def transform_bb_to_world_tuple(bb, tf):
    if bb is None:
        return None
    if tf is None or tf.IsIdentity:
        return (bb.Min.X, bb.Min.Y, bb.Min.Z, bb.Max.X, bb.Max.Y, bb.Max.Z)
    corners = (
        XYZ(bb.Min.X, bb.Min.Y, bb.Min.Z),
        XYZ(bb.Max.X, bb.Min.Y, bb.Min.Z),
        XYZ(bb.Min.X, bb.Max.Y, bb.Min.Z),
        XYZ(bb.Max.X, bb.Max.Y, bb.Min.Z),
        XYZ(bb.Min.X, bb.Min.Y, bb.Max.Z),
        XYZ(bb.Max.X, bb.Min.Y, bb.Max.Z),
        XYZ(bb.Min.X, bb.Max.Y, bb.Max.Z),
        XYZ(bb.Max.X, bb.Max.Y, bb.Max.Z),
    )
    wpts = [tf.OfPoint(c) for c in corners]
    return (
        min(p.X for p in wpts),
        min(p.Y for p in wpts),
        min(p.Z for p in wpts),
        max(p.X for p in wpts),
        max(p.Y for p in wpts),
        max(p.Z for p in wpts),
    )


def get_room_level_z_world(room, rdoc, tf):
    try:
        lvl_id = room.LevelId
        if lvl_id and get_id_val(lvl_id) > 0:
            lvl = rdoc.GetElement(lvl_id)
            if lvl is not None:
                z_local = lvl.Elevation
                if tf is not None and (not tf.IsIdentity):
                    return tf.OfPoint(XYZ(0.0, 0.0, z_local)).Z
                return z_local
    except Exception:
        pass
    return None


def collect_all_rooms_and_links():
    """Thu thập toàn bộ Host Rooms và Linked Rooms (Area > 0) trong dự án."""
    host_rooms = []
    room_by_key = {}

    try:
        h_elems = (
            FilteredElementCollector(doc)
            .OfCategory(BuiltInCategory.OST_Rooms)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        h_elems = []

    for rm in h_elems:
        try:
            if getattr(rm, "Area", 0.0) <= 1e-6:
                continue
            rid = get_id_val(rm.Id)
            rkey = make_room_key(0, rid)
            item = {
                "room": rm,
                "room_id": rm.Id,
                "room_id_int": rid,
                "link_inst": None,
                "link_inst_id_int": 0,
                "doc": doc,
                "tf": Transform.Identity,
                "inv_tf": Transform.Identity,
                "is_link": False,
                "room_key": rkey,
                "phase_id": get_room_phase_id(rm),
                "phase_name": get_room_phase_name(rm, doc),
                "bb_world": transform_bb_to_world_tuple(rm.get_BoundingBox(None), None),
                "level_z": get_room_level_z_world(rm, doc, None),
                "label": get_room_display_name(rm),
                "_world_loops": None,
            }
            host_rooms.append(item)
            room_by_key[rkey] = item
        except Exception:
            continue

    link_contexts = []
    try:
        link_insts = (
            FilteredElementCollector(doc)
            .OfClass(RevitLinkInstance)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        link_insts = []

    for li in link_insts:
        try:
            ldoc = li.GetLinkDocument()
            if ldoc is None:
                continue
            ltf = li.GetTotalTransform()
            inv_tf = ltf.Inverse
            li_id_int = get_id_val(li.Id)
        except Exception:
            continue

        l_rooms = []
        try:
            l_elems = (
                FilteredElementCollector(ldoc)
                .OfCategory(BuiltInCategory.OST_Rooms)
                .WhereElementIsNotElementType()
                .ToElements()
            )
        except Exception:
            l_elems = []

        for rm in l_elems:
            try:
                if getattr(rm, "Area", 0.0) <= 1e-6:
                    continue
                rid = get_id_val(rm.Id)
                rkey = make_room_key(li_id_int, rid)
                item = {
                    "room": rm,
                    "room_id": rm.Id,
                    "room_id_int": rid,
                    "link_inst": li,
                    "link_inst_id_int": li_id_int,
                    "doc": ldoc,
                    "tf": ltf,
                    "inv_tf": inv_tf,
                    "is_link": True,
                    "room_key": rkey,
                    "phase_id": get_room_phase_id(rm),
                    "phase_name": get_room_phase_name(rm, ldoc),
                    "bb_world": transform_bb_to_world_tuple(rm.get_BoundingBox(None), ltf),
                    "level_z": get_room_level_z_world(rm, ldoc, ltf),
                    "label": u"{} [Link]".format(get_room_display_name(rm)),
                    "_world_loops": None,
                }
                l_rooms.append(item)
                room_by_key[rkey] = item
            except Exception:
                continue

        if l_rooms:
            link_contexts.append({
                "link_inst": li,
                "link_inst_id_int": li_id_int,
                "link_doc": ldoc,
                "tf": ltf,
                "inv_tf": inv_tf,
                "rooms": l_rooms,
            })

    return host_rooms, link_contexts, room_by_key


def get_all_host_levels():
    levels = []
    try:
        for lvl in FilteredElementCollector(doc).OfClass(DB.Level).ToElements():
            levels.append(lvl.Elevation)
    except Exception:
        pass
    levels.sort()
    return levels


# ==============================================================================
# TRÍCH XUẤT BIÊN DẠNG ROOM (WALL & ROOM SEPARATION LINE) TRONG TỌA ĐỘ WORLD XY
# ==============================================================================
def sample_curve_points_world(curve, tf):
    """Chuyển 1 curve biên Room thành danh sách điểm World XYZ (hỗ trợ cả đường cong)."""
    pts = []
    if isinstance(curve, Line):
        pts = [curve.GetEndPoint(0), curve.GetEndPoint(1)]
    else:
        try:
            tess = list(curve.Tessellate())
        except Exception:
            tess = []
        if len(tess) >= 8:
            pts = tess
        else:
            steps = 24
            for i in range(steps + 1):
                try:
                    pts.append(curve.Evaluate(float(i) / float(steps), True))
                except Exception:
                    continue
            if not pts and tess:
                pts = tess

    if tf is not None and (not tf.IsIdentity):
        return [tf.OfPoint(p) for p in pts]
    return pts


def get_room_world_boundary_loops(room_info):
    """Lấy các vòng biên dạng Room (Finish ưu tiên, fallback Center) dưới dạng
    list các polyline [(x, y), ...] trong tọa độ Host World.
    """
    cached = room_info.get("_world_loops")
    if cached is not None:
        return cached

    room = room_info["room"]
    tf = room_info["tf"]
    loops_out = []

    for loc_mode in (
        SpatialElementBoundaryLocation.Finish,
        SpatialElementBoundaryLocation.Center,
    ):
        try:
            opt = SpatialElementBoundaryOptions()
            opt.SpatialElementBoundaryLocation = loc_mode
            seg_loops = room.GetBoundarySegments(opt)
        except Exception:
            seg_loops = None

        if not seg_loops:
            continue

        for seg_loop in seg_loops:
            poly = []
            for seg in seg_loop:
                try:
                    crv = seg.GetCurve()
                except Exception:
                    crv = None
                if crv is None:
                    continue
                wpts = sample_curve_points_world(crv, tf)
                for wp in wpts:
                    xy = (wp.X, wp.Y)
                    if not poly:
                        poly.append(xy)
                    else:
                        dx = xy[0] - poly[-1][0]
                        dy = xy[1] - poly[-1][1]
                        if (dx * dx + dy * dy) > 1e-10:
                            poly.append(xy)
            if len(poly) >= 3:
                dx0 = poly[0][0] - poly[-1][0]
                dy0 = poly[0][1] - poly[-1][1]
                if (dx0 * dx0 + dy0 * dy0) <= 1e-10:
                    poly.pop()
                if len(poly) >= 3:
                    loops_out.append(poly)

        if loops_out:
            break

    room_info["_world_loops"] = loops_out
    return loops_out


def point_in_polygon_2d(px, py, poly):
    """Ray-casting 2D kiểm tra điểm (px, py) nằm trong đa giác."""
    n = len(poly)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / (yj - yi + 1e-15) + xi):
            inside = not inside
        j = i
    return inside


def point_in_room_loops_2d(px, py, room_info):
    """Kiểm tra điểm (px, py) có nằm trong Room (tính cả lỗ đảo bên trong)."""
    loops = get_room_world_boundary_loops(room_info)
    if not loops:
        return False
    hits = 0
    for poly in loops:
        if point_in_polygon_2d(px, py, poly):
            hits += 1
    return (hits % 2) == 1


# ==============================================================================
# NHẬN DIỆN ROOM CHỨA ELEVATION VIEW
# ==============================================================================
def _pt_in_bb(pt, bb_tuple, tol=0.05):
    if bb_tuple is None:
        return True
    return (
        (bb_tuple[0] - tol) <= pt.X <= (bb_tuple[3] + tol)
        and (bb_tuple[1] - tol) <= pt.Y <= (bb_tuple[4] + tol)
        and (bb_tuple[2] - tol) <= pt.Z <= (bb_tuple[5] + tol)
    )


def _pt_xy_in_bb(px, py, bb_tuple, tol=0.05):
    if bb_tuple is None:
        return True
    return (
        (bb_tuple[0] - tol) <= px <= (bb_tuple[3] + tol)
        and (bb_tuple[1] - tol) <= py <= (bb_tuple[4] + tol)
    )


def find_room_info_at_point_3d(pt_world, target_phase, target_phase_name, host_rooms, link_contexts, room_by_key):
    """Tìm Room (ưu tiên Host theo đúng Phase, sau đó Host mọi Phase, rồi Linked Rooms) chứa điểm 3D."""
    target_phase_id = get_id_val(target_phase.Id) if target_phase is not None else -1

    # 1. Host Room qua doc.GetRoomAtPoint theo Phase của View
    if target_phase is not None:
        try:
            rm = doc.GetRoomAtPoint(pt_world, target_phase)
            if rm is not None and getattr(rm, "Area", 0.0) > 1e-6:
                info = room_by_key.get(make_room_key(0, get_id_val(rm.Id)))
                if info is not None:
                    return info
        except Exception:
            pass

    # 2. Host Room qua doc.GetRoomAtPoint mặc định
    try:
        rm = doc.GetRoomAtPoint(pt_world)
        if rm is not None and getattr(rm, "Area", 0.0) > 1e-6:
            info = room_by_key.get(make_room_key(0, get_id_val(rm.Id)))
            if info is not None:
                if target_phase_id <= 0 or info["phase_id"] == target_phase_id:
                    return info
    except Exception:
        pass

    # 3. Fallback Host Room qua IsPointInRoom (ưu tiên đúng Phase trước)
    fallback_host = None
    for item in host_rooms:
        if not _pt_in_bb(pt_world, item["bb_world"]):
            continue
        try:
            if item["room"].IsPointInRoom(pt_world):
                if target_phase_id <= 0 or item["phase_id"] == target_phase_id:
                    return item
                if fallback_host is None:
                    fallback_host = item
        except Exception:
            continue
    if fallback_host is not None:
        return fallback_host

    # 4. Linked Rooms
    fallback_link = None
    for ctx in link_contexts:
        ldoc = ctx["link_doc"]
        pt_l = ctx["inv_tf"].OfPoint(pt_world)
        try:
            lrm = ldoc.GetRoomAtPoint(pt_l)
            if lrm is not None and getattr(lrm, "Area", 0.0) > 1e-6:
                info = room_by_key.get(make_room_key(ctx["link_inst_id_int"], get_id_val(lrm.Id)))
                if info is not None:
                    if (not target_phase_name) or (info["phase_name"] == target_phase_name):
                        return info
                    if fallback_link is None:
                        fallback_link = info
        except Exception:
            pass

        for item in ctx["rooms"]:
            if not _pt_in_bb(pt_world, item["bb_world"]):
                continue
            try:
                if item["room"].IsPointInRoom(pt_l):
                    if (not target_phase_name) or (item["phase_name"] == target_phase_name):
                        return item
                    if fallback_link is None:
                        fallback_link = item
            except Exception:
                continue

    return fallback_link


def find_room_info_at_xy_2d_fallback(px, py, z_ref, target_phase_id, target_phase_name, host_rooms, link_contexts):
    """Fallback kiểm tra 2D polygon khi Room có cao độ / Limit Offset bất thường."""
    z_tol = mm_to_feet(1800.0)

    def _z_ok(item):
        bb = item.get("bb_world")
        if bb is not None:
            if (bb[2] - z_tol) <= z_ref <= (bb[5] + z_tol):
                return True
        lz = item.get("level_z")
        if lz is not None and abs(z_ref - lz) <= z_tol:
            return True
        return bb is None and lz is None

    # Host Rooms
    fallback = None
    for item in host_rooms:
        if not _pt_xy_in_bb(px, py, item["bb_world"]):
            continue
        if not _z_ok(item):
            continue
        if point_in_room_loops_2d(px, py, item):
            if target_phase_id <= 0 or item["phase_id"] == target_phase_id:
                return item
            if fallback is None:
                fallback = item
    if fallback is not None:
        return fallback

    # Linked Rooms
    for ctx in link_contexts:
        for item in ctx["rooms"]:
            if not _pt_xy_in_bb(px, py, item["bb_world"]):
                continue
            if not _z_ok(item):
                continue
            if point_in_room_loops_2d(px, py, item):
                if (not target_phase_name) or (item["phase_name"] == target_phase_name):
                    return item
                if fallback is None:
                    fallback = item
    return fallback


def get_crop_world_z_and_u_range(view, right_dir):
    cb = view.CropBox
    if cb is None:
        return None
    tf = cb.Transform
    local_pts = (
        XYZ(cb.Min.X, cb.Min.Y, cb.Min.Z),
        XYZ(cb.Max.X, cb.Min.Y, cb.Min.Z),
        XYZ(cb.Min.X, cb.Max.Y, cb.Min.Z),
        XYZ(cb.Max.X, cb.Max.Y, cb.Min.Z),
        XYZ(cb.Min.X, cb.Min.Y, cb.Max.Z),
        XYZ(cb.Max.X, cb.Min.Y, cb.Max.Z),
        XYZ(cb.Min.X, cb.Max.Y, cb.Max.Z),
        XYZ(cb.Max.X, cb.Max.Y, cb.Max.Z),
    )
    wpts = [tf.OfPoint(p) if tf is not None else p for p in local_pts]
    us = [(p - view.Origin).DotProduct(right_dir) for p in wpts]
    zs = [p.Z for p in wpts]
    return min(us), max(us), min(zs), max(zs)


def build_z_probes(view, z_bot, z_top, all_level_zs):
    raw_zs = []

    try:
        if view.GenLevel is not None:
            lz = view.GenLevel.Elevation
            raw_zs.extend([
                lz + mm_to_feet(1000.0),
                lz + mm_to_feet(500.0),
                lz + mm_to_feet(1500.0),
                lz + mm_to_feet(250.0),
            ])
    except Exception:
        pass

    if z_bot is not None and z_top is not None:
        height = max(0.0, z_top - z_bot)
        for lz in all_level_zs:
            if (z_bot - mm_to_feet(500.0)) <= lz <= (z_top - mm_to_feet(150.0)):
                raw_zs.extend([
                    lz + mm_to_feet(1000.0),
                    lz + mm_to_feet(500.0),
                ])
        if height > mm_to_feet(200.0):
            raw_zs.extend([
                z_bot + 0.35 * height,
                z_bot + 0.55 * height,
                z_bot + 0.20 * height,
            ])
        else:
            raw_zs.append(0.5 * (z_bot + z_top))

    try:
        raw_zs.append(view.Origin.Z)
    except Exception:
        pass

    dedup = []
    min_gap = mm_to_feet(150.0)
    for z in raw_zs:
        if z_bot is not None and z_top is not None and (z_top - z_bot) > mm_to_feet(300.0):
            zc = max(z_bot + mm_to_feet(50.0), min(z_top - mm_to_feet(50.0), z))
        else:
            zc = z
        if all(abs(zc - ez) >= min_gap for ez in dedup):
            dedup.append(zc)

    return dedup or [view.Origin.Z]


def get_marker_center_xy(marker, active_view):
    if marker is None:
        return None
    bbs = []
    if active_view is not None and active_view.ViewType in PLAN_VIEW_TYPES:
        try:
            b = marker.get_BoundingBox(active_view)
            if b is not None:
                bbs.append(b)
        except Exception:
            pass
    try:
        b = marker.get_BoundingBox(None)
        if b is not None:
            bbs.append(b)
    except Exception:
        pass

    for bb in bbs:
        cx = 0.5 * (bb.Min.X + bb.Max.X)
        cy = 0.5 * (bb.Min.Y + bb.Max.Y)
        return (cx, cy)
    return None


def find_target_room_for_view(view, marker, active_view, host_rooms, link_contexts, room_by_key, all_level_zs):
    """Xác định Room chủ đạo mà Elevation View thuộc về (Host ưu tiên, sau đó Link)."""
    right_dir, look_dir = get_view_axes(view)
    if right_dir is None or look_dir is None:
        return None

    uz = get_crop_world_z_and_u_range(view, right_dir)
    if uz is not None:
        u_min, u_max, z_bot, z_top = uz
    else:
        u_min, u_max, z_bot, z_top = -mm_to_feet(1000.0), mm_to_feet(1000.0), None, None

    z_probes = build_z_probes(view, z_bot, z_top, all_level_zs)
    target_phase = get_view_phase(view)
    target_phase_id = get_id_val(target_phase.Id) if target_phase is not None else -1
    target_phase_name = to_unicode(get_element_name(target_phase)).strip() if target_phase is not None else u""

    def _probe_xy(px, py):
        for z in z_probes:
            info = find_room_info_at_point_3d(
                XYZ(px, py, z),
                target_phase,
                target_phase_name,
                host_rooms,
                link_contexts,
                room_by_key,
            )
            if info is not None:
                return info
        return None

    def _probe_xy_2d(px, py):
        z_ref = z_probes[0]
        return find_room_info_at_xy_2d_fallback(
            px, py, z_ref, target_phase_id, target_phase_name, host_rooms, link_contexts
        )

    orig = view.Origin

    # Ưu tiên 1: Dò ngay tại view.Origin (trên mặt cắt) và dịch nhẹ dọc look_dir
    for d_mm in (0.0, 100.0, 250.0, -100.0, 500.0, -250.0, 800.0):
        d_ft = mm_to_feet(d_mm)
        px = orig.X + look_dir.X * d_ft
        py = orig.Y + look_dir.Y * d_ft
        info = _probe_xy(px, py)
        if info is not None:
            return info

    # Ưu tiên 2: Dò tại tâm ElevationMarker (khi đường cắt bị kéo đè lên tường/cột)
    m_xy = get_marker_center_xy(marker, active_view)
    if m_xy is not None:
        mx, my = m_xy
        offsets = (
            (0.0, 0.0),
            (0.0, 150.0),
            (0.0, -150.0),
            (150.0, 0.0),
            (-150.0, 0.0),
            (0.0, 350.0),
        )
        for du_mm, dd_mm in offsets:
            du = mm_to_feet(du_mm)
            dd = mm_to_feet(dd_mm)
            px = mx + right_dir.X * du + look_dir.X * dd
            py = my + right_dir.Y * du + look_dir.Y * dd
            info = _probe_xy(px, py)
            if info is not None:
                return info

    # Ưu tiên 3: Dò dọc đường cắt hiện tại trong phạm vi Crop Trái/Phải
    span_u = max(0.0, u_max - u_min)
    if span_u > mm_to_feet(100.0):
        u_mid = 0.5 * (u_min + u_max)
        u_candidates = [u_mid]
        steps = max(4, min(12, int(round(span_u / mm_to_feet(600.0)))))
        for i in range(1, steps):
            u_candidates.append(u_min + span_u * (float(i) / float(steps)))

        hit_counts = {}
        hit_min_dist = {}
        hit_info = {}
        for d_mm in (100.0, 350.0, 800.0, 1400.0):
            d_ft = mm_to_feet(d_mm)
            for u_val in u_candidates:
                px = orig.X + right_dir.X * u_val + look_dir.X * d_ft
                py = orig.Y + right_dir.Y * u_val + look_dir.Y * d_ft
                info = _probe_xy(px, py)
                if info is not None:
                    rk = info["room_key"]
                    hit_counts[rk] = hit_counts.get(rk, 0) + 1
                    dist_sq = u_val * u_val + d_ft * d_ft
                    if rk not in hit_min_dist or dist_sq < hit_min_dist[rk]:
                        hit_min_dist[rk] = dist_sq
                    hit_info[rk] = info
            if hit_counts:
                best_rk = max(
                    hit_counts.keys(),
                    key=lambda rk: (hit_counts[rk], -hit_min_dist[rk]),
                )
                return hit_info[best_rk]

    # Ưu tiên 4: Bắn tia sâu hơn từ view.Origin về phía trước (khi marker đặt ngoài cửa nhìn vào)
    for d_mm in range(1000, 6200, 350):
        d_ft = mm_to_feet(d_mm)
        px = orig.X + look_dir.X * d_ft
        py = orig.Y + look_dir.Y * d_ft
        info = _probe_xy(px, py)
        if info is not None:
            return info

    # Ưu tiên 5: Fallback kiểm tra 2D đa giác biên Room (nếu Room có Limit Offset/height bất thường)
    for d_mm in (0.0, 150.0, 350.0, -150.0):
        d_ft = mm_to_feet(d_mm)
        px = orig.X + look_dir.X * d_ft
        py = orig.Y + look_dir.Y * d_ft
        info = _probe_xy_2d(px, py)
        if info is not None:
            return info

    if m_xy is not None:
        info = _probe_xy_2d(m_xy[0], m_xy[1])
        if info is not None:
            return info

    return None


# ==============================================================================
# TÍNH TOÁN PHẠM VI ROOM TRƯỚC MẶT CẮT -> FAR CLIP & CROP TRÁI/PHẢI
# ==============================================================================
def compute_room_view_extents(view, room_info):
    """Cắt đa giác biên Room theo nửa mặt phẳng trước mặt cắt (d >= eps) và trả về
    (u_min, u_max, d_max) theo tọa độ (right_dir, look_dir) gốc tại view.Origin.
    Trả về None nếu Room không có phần nào nằm trước mặt cắt.
    """
    right_dir, look_dir = get_view_axes(view)
    if right_dir is None or look_dir is None:
        return None

    loops = get_room_world_boundary_loops(room_info)
    if not loops:
        return None

    orig = view.Origin
    ox, oy = orig.X, orig.Y
    rx, ry = right_dir.X, right_dir.Y
    lx, ly = look_dir.X, look_dir.Y

    def _to_ud(pt_xy):
        dx = pt_xy[0] - ox
        dy = pt_xy[1] - oy
        return (dx * rx + dy * ry, dx * lx + dy * ly)

    def _clip_at_threshold(d_thresh):
        clipped_pts = []
        for poly in loops:
            n = len(poly)
            if n < 3:
                continue
            ud_poly = [_to_ud(p) for p in poly]
            for i in range(n):
                u0, d0 = ud_poly[i]
                u1, d1 = ud_poly[(i + 1) % n]
                in0 = d0 >= d_thresh
                in1 = d1 >= d_thresh
                if in0 and in1:
                    clipped_pts.append((u0, d0))
                    clipped_pts.append((u1, d1))
                elif in0 and (not in1):
                    clipped_pts.append((u0, d0))
                    denom = d1 - d0
                    if abs(denom) > 1e-12:
                        t = (d_thresh - d0) / denom
                        u_int = u0 + t * (u1 - u0)
                        clipped_pts.append((u_int, d_thresh))
                elif (not in0) and in1:
                    denom = d1 - d0
                    if abs(denom) > 1e-12:
                        t = (d_thresh - d0) / denom
                        u_int = u0 + t * (u1 - u0)
                        clipped_pts.append((u_int, d_thresh))
                    clipped_pts.append((u1, d1))
        return clipped_pts

    # Lọc với ngưỡng +1mm trước để tránh tường ngang nằm đúng trên đường cắt (cánh phía sau) làm phình Crop Trái/Phải
    pts = _clip_at_threshold(mm_to_feet(CLIP_FRONT_EPS_MM))
    if not pts:
        pts = _clip_at_threshold(0.0)
    if not pts:
        return None

    u_min = min(p[0] for p in pts)
    u_max = max(p[0] for p in pts)
    d_max = max(p[1] for p in pts)

    if d_max <= 1e-6 or (u_max - u_min) <= 1e-6:
        return None

    return u_min, u_max, d_max


def has_scope_box(view):
    try:
        p_sb = view.get_Parameter(BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
        if p_sb and p_sb.HasValue:
            eid = p_sb.AsElementId()
            if eid is not None and get_id_val(eid) > 0:
                return True
    except Exception:
        pass
    return False


def is_custom_non_rect_crop(view):
    """Trả về (is_custom_shape, is_simple_4_line_rect)."""
    try:
        sm = view.GetCropRegionShapeManager()
        if sm is None or (not sm.CanHaveShape) or (not sm.ShapeSet):
            return False, False
        loops = list(sm.GetCropShape())
        if len(loops) == 1:
            curves = list(loops[0])
            if len(curves) == 4 and all(isinstance(c, Line) for c in curves):
                return True, True
        return True, False
    except Exception:
        return False, False


def apply_far_clip_and_crop(view, room_info, offset_mm):
    """Áp dụng Crop Trái/Phải và Far Clip cho một View Elevation dựa trên room_info.
    Trả về dict kết quả để báo cáo.
    """
    vname = to_unicode(get_element_name(view))
    extents = compute_room_view_extents(view, room_info)
    if extents is None:
        return {
            "view_name": vname,
            "room_label": room_info["label"],
            "ok": False,
            "warnings": [],
            "error": u"Room nằm hoàn toàn phía sau mặt cắt Elevation (không có phần trước mặt cắt).",
        }

    u_min, u_max, d_max = extents
    offset_ft = mm_to_feet(offset_mm)

    new_u_min = u_min - offset_ft
    new_u_max = u_max + offset_ft
    new_far_ft = max(d_max + offset_ft, mm_to_feet(MIN_FAR_CLIP_MM))

    right_dir, _ = get_view_axes(view)
    warnings = []
    crop_updated = False
    far_updated = False
    old_far_mm = None

    try:
        p_far_old = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_OFFSET_FAR)
        if p_far_old and p_far_old.HasValue:
            old_far_mm = feet_to_mm(p_far_old.AsDouble())
    except Exception:
        old_far_mm = None

    # 1. Cập nhật CropBox Trái / Phải (giữ nguyên cao độ Trên / Dưới)
    scope_locked = has_scope_box(view)
    if scope_locked:
        warnings.append(u"View đang gắn Scope Box nên không thể chỉnh Crop Trái/Phải")
    else:
        custom_shape, simple_rect = is_custom_non_rect_crop(view)
        if custom_shape and (not simple_rect):
            warnings.append(u"View có Crop Shape đa giác tùy chỉnh nên giữ nguyên Crop Trái/Phải")
        else:
            try:
                if not view.CropBoxActive:
                    view.CropBoxActive = True

                if custom_shape and simple_rect:
                    sm = view.GetCropRegionShapeManager()
                    if sm is not None and sm.CanHaveShape:
                        sm.RemoveCropRegionShape()
                        doc.Regenerate()

                cb = view.CropBox
                tf = cb.Transform if cb.Transform is not None else Transform.Identity
                inv_tf = tf.Inverse

                pt_left_w = view.Origin + right_dir * new_u_min
                pt_right_w = view.Origin + right_dir * new_u_max
                pt_left_l = inv_tf.OfPoint(pt_left_w)
                pt_right_l = inv_tf.OfPoint(pt_right_w)

                x_min = min(pt_left_l.X, pt_right_l.X)
                x_max = max(pt_left_l.X, pt_right_l.X)

                new_cb = BoundingBoxXYZ()
                new_cb.Transform = tf
                new_cb.Min = XYZ(x_min, cb.Min.Y, cb.Min.Z)
                new_cb.Max = XYZ(x_max, cb.Max.Y, cb.Max.Z)
                view.CropBox = new_cb
                crop_updated = True
            except Exception as ex:
                warnings.append(u"Không thể chỉnh Crop Trái/Phải ({})".format(to_unicode(ex)))

    # Regenerate sau khi chỉnh CropBox để đảm bảo không ghi đè Far Clip
    try:
        doc.Regenerate()
    except Exception:
        pass

    # 2. Bật Far Clipping (nếu đang tắt) và gán Far Clip Offset
    try:
        p_clip = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_FAR_CLIPPING)
        if p_clip is not None:
            clip_val = p_clip.AsInteger()
            if clip_val == 0:
                if not p_clip.IsReadOnly:
                    p_clip.Set(1)  # 1 = Clip without line
                    doc.Regenerate()
                else:
                    warnings.append(u"View Template đang khóa Far Clipping = No clip")

        p_far = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_OFFSET_FAR)
        if p_far is not None:
            if not p_far.IsReadOnly:
                p_far.Set(new_far_ft)
                far_updated = True
            else:
                warnings.append(u"Tham số Far Clip Offset đang bị khóa (ReadOnly)")
        else:
            warnings.append(u"View không có tham số Far Clip Offset")
    except Exception as ex:
        warnings.append(u"Không thể chỉnh Far Clip ({})".format(to_unicode(ex)))

    return {
        "view_name": vname,
        "room_label": room_info["label"],
        "ok": bool(far_updated or crop_updated),
        "far_updated": far_updated,
        "crop_updated": crop_updated,
        "old_far_mm": old_far_mm,
        "new_far_mm": feet_to_mm(new_far_ft),
        "crop_width_mm": feet_to_mm(new_u_max - new_u_min),
        "warnings": warnings,
        "error": None if (far_updated or crop_updated) else (u"; ".join(warnings) or u"Không thể cập nhật View."),
    }


# ==============================================================================
# XÁC ĐỊNH DANH SÁCH VIEW MỤC TIÊU TỪ SELECTION HOẶC ACTIVE VIEW
# ==============================================================================
def collect_views_in_rooms(selected_room_infos, marker_map, active_view, host_rooms, link_contexts, room_by_key, all_level_zs):
    """Tìm tất cả Elevation View nằm trong các Room người dùng đã chọn."""
    target_keys = set(info["room_key"] for info in selected_room_infos)
    candidates = []
    seen = set()

    # Nếu đang ở Plan View, ưu tiên quét các Elevation hiển thị trong Plan View đó
    if active_view is not None and active_view.ViewType in PLAN_VIEW_TYPES:
        try:
            markers = (
                FilteredElementCollector(doc, active_view.Id)
                .OfClass(ElevationMarker)
                .WhereElementIsNotElementType()
                .ToElements()
            )
            for mk in markers:
                try:
                    max_cnt = int(mk.MaximumViewCount)
                except Exception:
                    max_cnt = 4
                for idx in range(max_cnt):
                    vid = mk.GetViewId(idx)
                    vid_int = get_id_val(vid)
                    if vid_int > 0 and vid_int not in seen:
                        v = doc.GetElement(vid)
                        if v is not None and (not v.IsTemplate) and v.ViewType == ViewType.Elevation:
                            seen.add(vid_int)
                            candidates.append(v)
        except Exception:
            pass

    if not candidates:
        for v in FilteredElementCollector(doc).OfClass(ViewSection).ToElements():
            if v is None or v.IsTemplate or v.ViewType != ViewType.Elevation:
                continue
            vid_int = get_id_val(v.Id)
            if vid_int not in seen:
                seen.add(vid_int)
                candidates.append(v)

    matched = []
    for v in candidates:
        mk = marker_map.get(get_id_val(v.Id))
        rinfo = find_target_room_for_view(
            v, mk, active_view, host_rooms, link_contexts, room_by_key, all_level_zs
        )
        if rinfo is not None and rinfo["room_key"] in target_keys:
            matched.append((v, rinfo))

    matched.sort(key=lambda pair: natural_sort_key(get_element_name(pair[0])))
    return matched


def resolve_viewer_element_to_view(el, active_view, all_target_views_by_name):
    """Giải mã đối tượng OST_Viewers (mũi tên Elevation / đường Section khi click trên mặt bằng)
    sang đúng ViewSection tương ứng trong tài liệu.
    """
    if el is None:
        return None
    try:
        if el.Category is None or get_id_val(el.Category.Id) != int(BuiltInCategory.OST_Viewers):
            return None
    except Exception:
        return None

    # Cách 1: Kiểm tra parameter VIEW_NAME / Name của Viewer
    vname = u""
    try:
        p_vn = el.get_Parameter(BuiltInParameter.VIEW_NAME)
        if p_vn and p_vn.HasValue:
            vname = to_unicode(p_vn.AsString()).strip()
    except Exception:
        pass
    if not vname:
        vname = to_unicode(get_element_name(el)).strip()

    if vname and vname in all_target_views_by_name:
        cands = all_target_views_by_name[vname]
        if len(cands) == 1:
            return cands[0]
        # Nếu trùng tên giữa các loại View -> ưu tiên Id gần nhất với Viewer element
        el_id_int = get_id_val(el.Id)
        return min(cands, key=lambda v: abs(get_id_val(v.Id) - el_id_int))

    # Cách 2: Fallback kiểm tra các phần tử phụ thuộc (Dependent Elements)
    try:
        for dep_id in el.GetDependentElements(None):
            dep = doc.GetElement(dep_id)
            if isinstance(dep, ViewSection) and (not dep.IsTemplate) and dep.ViewType in TARGET_VIEW_TYPES:
                return dep
    except Exception:
        pass

    return None


def get_target_views_and_room_overrides(marker_map, host_rooms, link_contexts, room_by_key, all_level_zs):
    """Trả về list các tuple (view, explicit_room_info_or_None)."""
    active_view = uidoc.ActiveView
    selected_ids = list(uidoc.Selection.GetElementIds())

    picked_views = []
    seen_view_ids = set()
    picked_rooms = []
    seen_room_keys = set()
    all_target_views_by_name = None

    def _get_views_by_name():
        if all_target_views_by_name is not None:
            return all_target_views_by_name
        mapping = {}
        try:
            for v in FilteredElementCollector(doc).OfClass(ViewSection).ToElements():
                if v is None or v.IsTemplate or v.ViewType not in TARGET_VIEW_TYPES:
                    continue
                vn = to_unicode(get_element_name(v)).strip()
                if vn:
                    if vn not in mapping:
                        mapping[vn] = []
                    mapping[vn].append(v)
        except Exception:
            pass
        return mapping

    def _add_view(v):
        if v is None or v.IsTemplate:
            return
        if v.ViewType not in TARGET_VIEW_TYPES:
            return
        vid_int = get_id_val(v.Id)
        if vid_int > 0 and vid_int not in seen_view_ids:
            seen_view_ids.add(vid_int)
            picked_views.append(v)

    for eid in selected_ids:
        el = doc.GetElement(eid)
        if el is None:
            continue

        if isinstance(el, View):
            _add_view(el)

        elif isinstance(el, ElevationMarker):
            try:
                max_cnt = int(el.MaximumViewCount)
            except Exception:
                max_cnt = 4
            for idx in range(max_cnt):
                try:
                    vid = el.GetViewId(idx)
                    if vid and get_id_val(vid) > 0:
                        _add_view(doc.GetElement(vid))
                except Exception:
                    continue

        elif isinstance(el, Viewport):
            try:
                _add_view(doc.GetElement(el.ViewId))
            except Exception:
                pass

        elif isinstance(el, Room):
            rkey = make_room_key(0, get_id_val(el.Id))
            rinfo = room_by_key.get(rkey)
            if rinfo is not None and rkey not in seen_room_keys:
                seen_room_keys.add(rkey)
                picked_rooms.append(rinfo)

        else:
            # Xử lý khi người dùng click trực tiếp mũi tên Elevation / đường Section (OST_Viewers) trên mặt bằng
            if all_target_views_by_name is None:
                all_target_views_by_name = _get_views_by_name()
            resolved_v = resolve_viewer_element_to_view(el, active_view, all_target_views_by_name)
            if resolved_v is not None:
                _add_view(resolved_v)

    # Trường hợp 1: Đã chọn View / Marker / Viewport
    if picked_views:
        # Nếu người dùng đồng thời chọn đúng 1 Room + Elevation(s) -> ưu tiên ép theo Room đó
        explicit_room = picked_rooms[0] if len(picked_rooms) == 1 else None
        return [(v, explicit_room) for v in picked_views]

    # Trường hợp 2: Người dùng chọn Room trên mặt bằng -> lấy toàn bộ Elevation nằm trong các Room đó
    if picked_rooms:
        matched = collect_views_in_rooms(
            picked_rooms, marker_map, active_view, host_rooms, link_contexts, room_by_key, all_level_zs
        )
        if not matched:
            forms.alert(
                u"Không tìm thấy Elevation View nào nằm trong Room đã chọn.",
                title=TOOL_TITLE,
            )
        return matched

    # Trường hợp 3: Đang mở trực tiếp View Elevation hoặc Section
    if active_view is not None and (not active_view.IsTemplate) and active_view.ViewType in TARGET_VIEW_TYPES:
        return [(active_view, None)]

    # Trường hợp 4: Đang ở Sheet hoặc Plan View (không chọn trước) -> hiện hộp chọn Elevation
    candidate_views = []
    list_title = u"Chọn Elevation để chỉnh FarClip"

    if active_view is not None and isinstance(active_view, ViewSheet):
        list_title = u"Chọn Elevation trên Sheet để chỉnh FarClip"
        for vid in active_view.GetAllPlacedViews():
            v = doc.GetElement(vid)
            if v is not None and (not v.IsTemplate) and v.ViewType in TARGET_VIEW_TYPES:
                vid_int = get_id_val(v.Id)
                if vid_int not in seen_view_ids:
                    seen_view_ids.add(vid_int)
                    candidate_views.append(v)

    elif active_view is not None and active_view.ViewType in PLAN_VIEW_TYPES:
        list_title = u"Chọn Elevation trong mặt bằng để chỉnh FarClip"
        try:
            markers = (
                FilteredElementCollector(doc, active_view.Id)
                .OfClass(ElevationMarker)
                .WhereElementIsNotElementType()
                .ToElements()
            )
            for mk in markers:
                try:
                    max_cnt = int(mk.MaximumViewCount)
                except Exception:
                    max_cnt = 4
                for idx in range(max_cnt):
                    vid = mk.GetViewId(idx)
                    vid_int = get_id_val(vid)
                    if vid_int > 0 and vid_int not in seen_view_ids:
                        v = doc.GetElement(vid)
                        if v is not None and (not v.IsTemplate) and v.ViewType == ViewType.Elevation:
                            seen_view_ids.add(vid_int)
                            candidate_views.append(v)
        except Exception:
            pass

    if not candidate_views:
        list_title = u"Chọn Elevation trong dự án để chỉnh FarClip"
        for v in FilteredElementCollector(doc).OfClass(ViewSection).ToElements():
            if v is None or v.IsTemplate or v.ViewType != ViewType.Elevation:
                continue
            vid_int = get_id_val(v.Id)
            if vid_int not in seen_view_ids:
                seen_view_ids.add(vid_int)
                candidate_views.append(v)

    if not candidate_views:
        forms.alert(u"Không tìm thấy Elevation View nào trong dự án.", title=TOOL_TITLE)
        return []

    candidate_views.sort(key=lambda v: natural_sort_key(get_element_name(v)))
    choice_map = {}
    ordered_labels = []
    for v in candidate_views:
        lbl = u"{} (Id: {})".format(to_unicode(get_element_name(v)), get_id_val(v.Id))
        choice_map[lbl] = v
        ordered_labels.append(lbl)

    selected_labels = forms.SelectFromList.show(
        ordered_labels,
        title=list_title,
        multiselect=True,
        button_name=u"Áp dụng FarClip",
    )
    if not selected_labels:
        return []

    return [(choice_map[lbl], None) for lbl in selected_labels]


# ==============================================================================
# BÁO CÁO KẾT QUẢ & ĐIỂM CHẠY CHÍNH
# ==============================================================================
def show_summary(results, offset_mm):
    ok_items = [r for r in results if r["ok"]]
    fail_items = [r for r in results if not r["ok"]]
    warn_items = [r for r in ok_items if r.get("warnings")]

    # Nếu chạy nhiều view (> 8), in bảng gọn gàng ra cửa sổ output
    if len(results) > 8:
        output.print_md(
            u"### FarClip — Hoàn tất ({}/{} View, Offset = {:g} mm)".format(
                len(ok_items), len(results), offset_mm
            )
        )
        rows = []
        for r in results:
            if r["ok"]:
                far_str = u"{:,.0f} mm".format(r["new_far_mm"])
                crop_str = u"{:,.0f} mm".format(r["crop_width_mm"]) if r.get("crop_updated") else u"(giữ nguyên)"
                status = u"OK" if not r.get("warnings") else u"OK (Lưu ý: {})".format(u"; ".join(r["warnings"]))
            else:
                far_str = u"-"
                crop_str = u"-"
                status = u"Bỏ qua: {}".format(r.get("error") or u"Lỗi")
            rows.append([
                r["view_name"],
                r.get("room_label") or u"-",
                far_str,
                crop_str,
                status,
            ])
        output.print_table(
            rows,
            columns=[u"Elevation View", u"Room", u"Far Clip", u"Rộng Crop", u"Trạng thái"],
        )
        return

    lines = [
        u"Đã xử lý {}/{} View (Offset ra ngoài ranh giới Room: {:g} mm):".format(
            len(ok_items), len(results), offset_mm
        ),
        u"",
    ]

    for r in ok_items:
        far_txt = u"{:,.0f} mm".format(r["new_far_mm"])
        if r.get("old_far_mm") is not None:
            far_txt = u"{:,.0f} -> {:,.0f} mm".format(r["old_far_mm"], r["new_far_mm"])
        crop_txt = u"{:,.0f} mm".format(r["crop_width_mm"]) if r.get("crop_updated") else u"giữ nguyên"
        line = u"• {}  [Room: {}]\n   Far Clip: {}  |  Rộng Crop: {}".format(
            r["view_name"], r["room_label"], far_txt, crop_txt
        )
        if r.get("warnings"):
            line += u"\n   Lưu ý: {}".format(u"; ".join(r["warnings"]))
        lines.append(line)

    if fail_items:
        lines.append(u"")
        lines.append(u"Không cập nhật được:")
        for r in fail_items:
            lines.append(u"• {}: {}".format(r["view_name"], r.get("error") or u"Không rõ nguyên nhân"))

    forms.alert(u"\n".join(lines), title=TOOL_TITLE, warn_icon=bool(fail_items or warn_items))


def main():
    offset_mm = load_offset_mm()
    offset_mm, proceed = configure_offset_if_shiftclick(offset_mm)
    if not proceed:
        return

    host_rooms, link_contexts, room_by_key = collect_all_rooms_and_links()
    if (not host_rooms) and (not link_contexts):
        forms.alert(
            u"Không tìm thấy Room hợp lệ nào trong file hiện tại hoặc file Revit Link.",
            title=TOOL_TITLE,
        )
        return

    marker_map = build_elevation_marker_map()
    all_level_zs = get_all_host_levels()

    targets = get_target_views_and_room_overrides(
        marker_map, host_rooms, link_contexts, room_by_key, all_level_zs
    )
    if not targets:
        return

    active_view = uidoc.ActiveView
    results = []

    t = Transaction(doc, u"FarClip theo Room ({:g}mm)".format(offset_mm))
    t.Start()
    try:
        for view, explicit_room in targets:
            vname = to_unicode(get_element_name(view))
            room_info = explicit_room
            if room_info is None:
                marker = marker_map.get(get_id_val(view.Id))
                room_info = find_target_room_for_view(
                    view,
                    marker,
                    active_view,
                    host_rooms,
                    link_contexts,
                    room_by_key,
                    all_level_zs,
                )

            if room_info is None:
                results.append({
                    "view_name": vname,
                    "room_label": None,
                    "ok": False,
                    "warnings": [],
                    "error": u"Không tìm thấy Room chứa View này (kiểm tra vị trí Elevation Marker / đường cắt / Phase).",
                })
                continue

            res = apply_far_clip_and_crop(view, room_info, offset_mm)
            results.append(res)

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and (not t.HasEnded()):
            t.RollBack()
        forms.alert(
            u"Lỗi khi cập nhật FarClip:\n{}".format(to_unicode(ex)),
            title=TOOL_TITLE,
        )
        return

    show_summary(results, offset_mm)


if __name__ == "__main__":
    main()
