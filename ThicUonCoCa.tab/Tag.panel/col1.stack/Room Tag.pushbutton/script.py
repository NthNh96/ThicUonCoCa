# -*- coding: utf-8 -*-
from __future__ import division

import io
import os
import json
import math
import tempfile
import clr

try:
    import unicodedata
except Exception:
    unicodedata = None

clr.AddReference("System")
clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

from System.IO import File as NetFile
from System.Text import Encoding as NetEncoding
from System.Windows.Forms import (
    Form, ComboBox, ComboBoxStyle, AutoCompleteMode, Button, Label,
    DialogResult, FormStartPosition, FormBorderStyle, Keys,
    Cursor, Cursors, MessageBox, MessageBoxButtons, MessageBoxIcon,
    TextRenderer
)
from System.Drawing import Point, Size, Font, FontStyle

from Autodesk.Revit.DB import (
    FilteredElementCollector, FamilySymbol, BuiltInCategory, BuiltInParameter,
    LinkElementId, LocationPoint, RevitLinkInstance, XYZ, UV, Plane, Transform,
    Transaction, ElementId, ViewPlan, ViewSection, PlanViewPlane, Options,
    Solid, GeometryInstance, PlanarFace, SolidUtils, BooleanOperationsUtils,
    BoundingBoxIntersectsFilter, Outline, ElementTransformUtils,
    IFailuresPreprocessor, FailureSeverity, FailureProcessingResult
)
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from Autodesk.Revit.Exceptions import OperationCanceledException

uidoc = __revit__.ActiveUIDocument
doc = uidoc.Document
view = doc.ActiveView

TAG_ROWS = [
    u"Tên phòng",
    u"Trần",
    u"Tường",
    u"Chân tường",
    u"Sàn",
    u"Tường eo",
]

LEGACY_CONFIG_PATH = os.path.join(tempfile.gettempdir(), "ThicUonCoCa_RoomTag_Config.json")
DEBUG_LOG_PATH = os.path.join(tempfile.gettempdir(), "ThicUonCoCa_RoomTag_Debug.log")
_DEBUG_LINES = []


def _get_config_path():
    base_dir = os.environ.get("APPDATA") or os.path.expanduser("~") or tempfile.gettempdir()
    cfg_dir = os.path.join(base_dir, "ThicUonCoCa")
    try:
        if not os.path.exists(cfg_dir):
            os.makedirs(cfg_dir)
        return os.path.join(cfg_dir, "RoomTag_History.json")
    except Exception:
        return LEGACY_CONFIG_PATH


CONFIG_PATH = _get_config_path()


def dbg(msg):
    try:
        _DEBUG_LINES.append(msg)
    except Exception:
        pass


def flush_debug_log():
    try:
        text = u"\n".join(_DEBUG_LINES) + u"\n"
        with io.open(DEBUG_LOG_PATH, "w", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass


# ============================================================================
# TIỆN ÍCH CƠ BẢN & CẤU HÌNH LƯU TẠM
# ============================================================================
def get_id_val(elem_id):
    if elem_id is None:
        return -1
    try:
        return int(elem_id.Value)
    except Exception:
        try:
            return int(elem_id.IntegerValue)
        except Exception:
            return -1


def is_invalid_id(elem_id):
    return elem_id is None or elem_id == ElementId.InvalidElementId or get_id_val(elem_id) == -1


def _to_text(val):
    if val is None:
        return u""
    try:
        if isinstance(val, unicode):
            return val
    except NameError:
        if isinstance(val, str):
            return val
    try:
        return val.decode("utf-8")
    except Exception:
        try:
            return u"{0}".format(val)
        except Exception:
            return u""


def _normalize_search_text(text):
    s = _to_text(text).strip().lower()
    if not s:
        return u""
    s = s.replace(u"đ", u"d")
    if unicodedata is not None:
        try:
            decomposed = unicodedata.normalize("NFD", s)
            s = u"".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
        except Exception:
            pass
    return s


def _get_doc_key(document):
    if document is None:
        return u""
    try:
        p = _to_text(document.PathName).strip()
        if p:
            return p.lower()
    except Exception:
        pass
    try:
        t = _to_text(document.Title).strip()
        if t:
            return u"title:" + t.lower()
    except Exception:
        pass
    return u""


def _read_json_file(path):
    if not path or not os.path.exists(path):
        return None
    try:
        raw = NetFile.ReadAllText(path, NetEncoding.UTF8)
        if raw:
            return json.loads(_to_text(raw))
    except Exception:
        pass
    try:
        with io.open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_json_file(path, data):
    if not path:
        return False
    try:
        parent = os.path.dirname(path)
        if parent and not os.path.exists(parent):
            os.makedirs(parent)
    except Exception:
        pass
    try:
        raw = json.dumps(data, ensure_ascii=False, indent=2)
    except Exception:
        raw = json.dumps(data, ensure_ascii=True, indent=2)
    raw_u = _to_text(raw)
    try:
        NetFile.WriteAllText(path, raw_u, NetEncoding.UTF8)
        return True
    except Exception:
        pass
    try:
        with io.open(path, "w", encoding="utf-8") as f:
            f.write(raw_u)
        return True
    except Exception:
        return False


def load_saved_choices(doc_key=None):
    """
    Trả về tuple (saved_map, from_same_doc).
    Ưu tiên lịch sử gần nhất của chính dự án hiện tại, nếu chưa có thì dùng lịch sử lần chạy gần nhất.
    """
    data = _read_json_file(CONFIG_PATH)
    if not isinstance(data, dict):
        data = _read_json_file(LEGACY_CONFIG_PATH)
    if not isinstance(data, dict):
        return {}, False

    if "last" in data or "by_doc" in data:
        by_doc = data.get("by_doc")
        if doc_key and isinstance(by_doc, dict):
            doc_entry = by_doc.get(doc_key)
            if isinstance(doc_entry, dict) and doc_entry:
                return doc_entry, True
        last_entry = data.get("last")
        if isinstance(last_entry, dict):
            return last_entry, False
        return {}, False

    # Tương thích định dạng phẳng cũ {row_name: label}
    return data, False


def save_choices(choice_map, doc_key=None):
    clean_map = {}
    for k, v in choice_map.items():
        ku = _to_text(k)
        if isinstance(v, dict):
            clean_map[ku] = {
                "label": _to_text(v.get("label", u"None")) or u"None",
                "id": int(v.get("id", -1)),
            }
        else:
            clean_map[ku] = {
                "label": _to_text(v) or u"None",
                "id": -1,
            }

    store = _read_json_file(CONFIG_PATH)
    if not isinstance(store, dict) or ("last" not in store and "by_doc" not in store):
        store = {"last": {}, "by_doc": {}, "doc_order": []}

    store["last"] = clean_map
    by_doc = store.get("by_doc")
    if not isinstance(by_doc, dict):
        by_doc = {}
    doc_order = store.get("doc_order")
    if not isinstance(doc_order, list):
        doc_order = list(by_doc.keys())

    if doc_key:
        dk = _to_text(doc_key)
        by_doc[dk] = clean_map
        if dk in doc_order:
            doc_order.remove(dk)
        doc_order.append(dk)
        while len(doc_order) > 30:
            oldest = doc_order.pop(0)
            if oldest in by_doc:
                del by_doc[oldest]

    store["by_doc"] = by_doc
    store["doc_order"] = doc_order
    _write_json_file(CONFIG_PATH, store)


def clamp(val, lo, hi):
    if lo > hi:
        return 0.5 * (lo + hi)
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


# ============================================================================
# HÌNH HỌC 2D TRÊN MẶT PHẲNG VIEW (U, V)
# ============================================================================
def clip_poly_to_rect(poly, rect):
    """Cắt đa giác 2D [(u, v), ...] theo hình chữ nhật (u0, v0, u1, v1) bằng Sutherland-Hodgman."""
    if not poly or rect is None:
        return list(poly) if poly else []
    u0, v0, u1, v1 = rect

    def clip_edge(pts, inside_fn, intersect_fn):
        if not pts:
            return []
        out = []
        prev = pts[-1]
        prev_in = inside_fn(prev)
        for cur in pts:
            cur_in = inside_fn(cur)
            if cur_in:
                if not prev_in:
                    out.append(intersect_fn(prev, cur))
                out.append(cur)
            elif prev_in:
                out.append(intersect_fn(prev, cur))
            prev = cur
            prev_in = cur_in
        return out

    def inter_u(a, b, u_edge):
        du = b[0] - a[0]
        if abs(du) < 1e-12:
            return (u_edge, a[1])
        t = (u_edge - a[0]) / du
        return (u_edge, a[1] + t * (b[1] - a[1]))

    def inter_v(a, b, v_edge):
        dv = b[1] - a[1]
        if abs(dv) < 1e-12:
            return (a[0], v_edge)
        t = (v_edge - a[1]) / dv
        return (a[0] + t * (b[0] - a[0]), v_edge)

    res = list(poly)
    res = clip_edge(res, lambda p: p[0] >= u0, lambda a, b: inter_u(a, b, u0))
    res = clip_edge(res, lambda p: p[0] <= u1, lambda a, b: inter_u(a, b, u1))
    res = clip_edge(res, lambda p: p[1] >= v0, lambda a, b: inter_v(a, b, v0))
    res = clip_edge(res, lambda p: p[1] <= v1, lambda a, b: inter_v(a, b, v1))
    return res


def poly_signed_area(poly):
    if not poly or len(poly) < 3:
        return 0.0
    area = 0.0
    n = len(poly)
    for i in range(n):
        u1, v1 = poly[i]
        u2, v2 = poly[(i + 1) % n]
        area += u1 * v2 - u2 * v1
    return 0.5 * area


def point_in_poly(u, v, poly):
    if not poly or len(poly) < 3:
        return False
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        ui, vi = poly[i]
        uj, vj = poly[j]
        if ((vi > v) != (vj > v)):
            u_cross = (uj - ui) * (v - vi) / (vj - vi + 1e-30) + ui
            if u < u_cross:
                inside = not inside
        j = i
    return inside


def vertical_intervals_at_u(loops, u):
    """Trả về các đoạn [(v0, v1), ...] bên trong tập vòng đa giác tại hoành độ U = u."""
    vs = []
    for poly in loops:
        n = len(poly)
        if n < 3:
            continue
        for i in range(n):
            u1, v1 = poly[i]
            u2, v2 = poly[(i + 1) % n]
            if (u1 <= u < u2) or (u2 <= u < u1):
                t = (u - u1) / (u2 - u1)
                vs.append(v1 + t * (v2 - v1))
    vs.sort()
    intervals = []
    for i in range(0, len(vs) - 1, 2):
        if vs[i + 1] - vs[i] > 1e-5:
            intervals.append((vs[i], vs[i + 1]))
    return intervals


def horizontal_intervals_at_v(loops, v):
    """Trả về các đoạn [(u0, u1), ...] bên trong tập vòng đa giác tại tung độ V = v."""
    us = []
    for poly in loops:
        n = len(poly)
        if n < 3:
            continue
        for i in range(n):
            u1, v1 = poly[i]
            u2, v2 = poly[(i + 1) % n]
            if (v1 <= v < v2) or (v2 <= v < v1):
                t = (v - v1) / (v2 - v1)
                us.append(u1 + t * (u2 - u1))
    us.sort()
    intervals = []
    for i in range(0, len(us) - 1, 2):
        if us[i + 1] - us[i] > 1e-5:
            intervals.append((us[i], us[i + 1]))
    return intervals


def point_in_loops(u, v, loops):
    cnt = 0
    for poly in loops:
        if point_in_poly(u, v, poly):
            cnt += 1
    return (cnt % 2) == 1


def rect_overlap(a, b, pad=0.0):
    return not (
        a[2] + pad <= b[0]
        or b[2] + pad <= a[0]
        or a[3] + pad <= b[1]
        or b[3] + pad <= a[1]
    )


def seg_intersects_rect(p1, p2, r):
    if (r[0] <= p1[0] <= r[2] and r[1] <= p1[1] <= r[3]) or (
        r[0] <= p2[0] <= r[2] and r[1] <= p2[1] <= r[3]
    ):
        return True

    def ccw(a, b, c):
        return (c[1] - a[1]) * (b[0] - a[0]) > (b[1] - a[1]) * (c[0] - a[0])

    def seg_seg(a, b, c, d):
        return (ccw(a, c, d) != ccw(b, c, d)) and (ccw(a, b, c) != ccw(a, b, d))

    corners = [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]
    for i in range(4):
        if seg_seg(p1, p2, corners[i], corners[(i + 1) % 4]):
            return True
    return False


# ============================================================================
# HỆ TỌA ĐỘ VIEW & CROP VIEW
# ============================================================================
class ViewFrame(object):
    def __init__(self, target_view):
        self.view = target_view
        self.is_plan = isinstance(target_view, ViewPlan)
        self.R = target_view.RightDirection.Normalize() if target_view.RightDirection else XYZ(1, 0, 0)
        self.U = target_view.UpDirection.Normalize() if target_view.UpDirection else XYZ(0, 1, 0)
        self.N = target_view.ViewDirection.Normalize() if target_view.ViewDirection else XYZ(0, 0, 1)
        self.O = target_view.Origin if target_view.Origin else XYZ.Zero
        try:
            self.scale = float(max(target_view.Scale, 1))
        except Exception:
            self.scale = 100.0

        self.cut_origin = self._compute_cut_origin()
        self.w_cut = self.cut_origin.DotProduct(self.N)
        (
            self.crop_rect,
            self.crop_loops,
            self.crop_regions,
            self.depth_range,
        ) = self._compute_crop_info()

    def _compute_cut_origin(self):
        if self.is_plan:
            try:
                vr = self.view.GetViewRange()
                lvl_id = vr.GetLevelId(PlanViewPlane.CutPlane)
                lvl = doc.GetElement(lvl_id)
                if lvl is not None:
                    cut_z = lvl.Elevation + vr.GetOffset(PlanViewPlane.CutPlane)
                    return XYZ(self.O.X, self.O.Y, cut_z)
            except Exception:
                pass
            try:
                if self.view.GenLevel is not None:
                    return XYZ(self.O.X, self.O.Y, self.view.GenLevel.Elevation + 4.0)
            except Exception:
                pass
        return self.O

    def _compute_crop_info(self):
        crop_loops = []
        crop_regions = []
        crop_rect = None
        depth_range = None
        self.split_region_candidates = []

        crop_active = False
        try:
            crop_active = bool(self.view.CropBoxActive)
        except Exception:
            crop_active = False

        cb_rect = None
        try:
            cb = self.view.CropBox
            if cb and cb.Min and cb.Max:
                cb_us, cb_vs, ws = [], [], []
                for x in (cb.Min.X, cb.Max.X):
                    for y in (cb.Min.Y, cb.Max.Y):
                        for z in (cb.Min.Z, cb.Max.Z):
                            pt = cb.Transform.OfPoint(XYZ(x, y, z))
                            u, v = self.to_uv(pt)
                            cb_us.append(u)
                            cb_vs.append(v)
                            ws.append(self.to_w(pt))
                cb_rect = (min(cb_us), min(cb_vs), max(cb_us), max(cb_vs))
                if not self.is_plan:
                    p_far = self.view.get_Parameter(BuiltInParameter.VIEWER_BOUND_ACTIVE_FAR)
                    if p_far is None or p_far.AsInteger() != 0:
                        depth_range = (min(ws), max(ws))
                else:
                    vr = self.view.GetViewRange()
                    bot_lvl = doc.GetElement(vr.GetLevelId(PlanViewPlane.ViewDepthPlane))
                    if bot_lvl is not None:
                        bot_z = bot_lvl.Elevation + vr.GetOffset(PlanViewPlane.ViewDepthPlane)
                        w1 = XYZ(self.O.X, self.O.Y, bot_z).DotProduct(self.N)
                        depth_range = (min(w1, self.w_cut), max(w1, self.w_cut))
        except Exception:
            pass

        def _build_regions_from_shapes(shapes, offsets, sign):
            regs = []
            for idx, cloop in enumerate(shapes):
                off = offsets[idx] if idx < len(offsets) else XYZ.Zero
                pts_2d = []
                lus, lvs = [], []
                for curve in cloop:
                    tess = curve.Tessellate()
                    for k in range(len(tess) - 1):
                        pt = tess[k]
                        if sign != 0 and off is not None:
                            pt = pt + off.Multiply(float(sign))
                        u, v = self.to_uv(pt)
                        pts_2d.append((u, v))
                        lus.append(u)
                        lvs.append(v)
                if len(pts_2d) >= 3 and lus and lvs:
                    regs.append({
                        "rect": (min(lus), min(lvs), max(lus), max(lvs)),
                        "loop": pts_2d,
                    })
            return regs

        def _regions_are_disjoint(regs):
            if len(regs) <= 1:
                return True
            tol = 0.05
            for i in range(len(regs)):
                a = regs[i]["rect"]
                for j in range(i + 1, len(regs)):
                    b = regs[j]["rect"]
                    ov_u = min(a[2], b[2]) - max(a[0], b[0])
                    ov_v = min(a[3], b[3]) - max(a[1], b[1])
                    if ov_u > tol and ov_v > tol:
                        return False
            return True

        if crop_active:
            try:
                csm = self.view.GetCropRegionShapeManager()
                if csm is not None:
                    shapes = csm.GetCropShape()
                    is_split = False
                    try:
                        is_split = bool(csm.Split)
                    except Exception:
                        is_split = False

                    if shapes and len(shapes) > 0:
                        offsets = []
                        has_nonzero_off = False
                        if is_split:
                            for idx in range(len(shapes)):
                                off = XYZ.Zero
                                try:
                                    o_val = csm.GetSplitRegionOffset(idx)
                                    if o_val is not None:
                                        off = o_val
                                        if off.GetLength() > 1e-4:
                                            has_nonzero_off = True
                                except Exception:
                                    off = XYZ.Zero
                                offsets.append(off)

                        raw_regs = _build_regions_from_shapes(shapes, offsets, 0)
                        cand_sets = []

                        if is_split and has_nonzero_off:
                            plus_regs = _build_regions_from_shapes(shapes, offsets, 1)
                            minus_regs = _build_regions_from_shapes(shapes, offsets, -1)
                            # Theo tài liệu Revit API, cộng GetSplitRegionOffset đưa loop về đúng vị trí
                            for name, rlist in (("plus", plus_regs), ("raw", raw_regs), ("minus", minus_regs)):
                                if rlist and _regions_are_disjoint(rlist):
                                    cand_sets.append((name, rlist))

                            # Thêm phương án tính từ CropBox + GetSplitRegionMinimum/Maximum (tọa độ model gốc)
                            if cb_rect is not None and len(raw_regs) >= 2:
                                try:
                                    n_sp = int(csm.NumberOfSplitRegions)
                                    c0 = raw_regs[0]["rect"]
                                    c1 = raw_regs[1]["rect"]
                                    split_along_u = abs(0.5 * (c1[0] + c1[2]) - 0.5 * (c0[0] + c0[2])) >= abs(
                                        0.5 * (c1[1] + c1[3]) - 0.5 * (c0[1] + c0[3])
                                    )
                                    prop_regs = []
                                    for idx in range(n_sp):
                                        pmin = float(csm.GetSplitRegionMinimum(idx))
                                        pmax = float(csm.GetSplitRegionMaximum(idx))
                                        if split_along_u:
                                            ru0 = cb_rect[0] + pmin * (cb_rect[2] - cb_rect[0])
                                            ru1 = cb_rect[0] + pmax * (cb_rect[2] - cb_rect[0])
                                            rv0, rv1 = cb_rect[1], cb_rect[3]
                                        else:
                                            ru0, ru1 = cb_rect[0], cb_rect[2]
                                            rv0 = cb_rect[1] + pmin * (cb_rect[3] - cb_rect[1])
                                            rv1 = cb_rect[1] + pmax * (cb_rect[3] - cb_rect[1])
                                        if ru1 > ru0 + 1e-4 and rv1 > rv0 + 1e-4:
                                            prop_regs.append({
                                                "rect": (ru0, rv0, ru1, rv1),
                                                "loop": [(ru0, rv0), (ru1, rv0), (ru1, rv1), (ru0, rv1)],
                                            })
                                    if prop_regs and _regions_are_disjoint(prop_regs):
                                        cand_sets.append(("prop", prop_regs))
                                except Exception:
                                    pass

                            self.split_region_candidates = cand_sets
                            crop_regions = cand_sets[0][1] if cand_sets else raw_regs
                        else:
                            crop_regions = raw_regs

                        if crop_regions:
                            crop_loops = [r["loop"] for r in crop_regions]
                            crop_rect = (
                                min(r["rect"][0] for r in crop_regions),
                                min(r["rect"][1] for r in crop_regions),
                                max(r["rect"][2] for r in crop_regions),
                                max(r["rect"][3] for r in crop_regions),
                            )
            except Exception:
                pass

            if not crop_regions and cb_rect is not None:
                crop_rect = cb_rect
                crop_regions = [{
                    "rect": crop_rect,
                    "loop": [
                        (crop_rect[0], crop_rect[1]),
                        (crop_rect[2], crop_rect[1]),
                        (crop_rect[2], crop_rect[3]),
                        (crop_rect[0], crop_rect[3]),
                    ],
                }]
                crop_loops = [crop_regions[0]["loop"]]

        self.cb_rect = cb_rect
        return crop_rect, crop_loops, crop_regions, depth_range

    def calibrate_split_regions(self, room_items):
        """
        Với Split Crop Region, tự đối chiếu các ứng viên tọa độ (plus / prop / raw / minus)
        với chính các Room đang chọn để chọn bộ vùng Crop khớp 100% tọa độ model.
        """
        if not self.split_region_candidates or len(self.split_region_candidates) <= 1 or not room_items:
            return

        room_rects = []
        for it in room_items:
            try:
                uv_r, _ = self.bb_to_uv_w(it.room.get_BoundingBox(None), it.transform)
                if uv_r is not None:
                    room_rects.append(uv_r)
            except Exception:
                pass

        if not room_rects:
            return

        best_name = None
        best_regs = None
        best_score = (-1, -1.0)
        for name, regs in self.split_region_candidates:
            covered_rooms = 0
            total_area = 0.0
            for rr in room_rects:
                hit = False
                for reg in regs:
                    cr = reg["rect"]
                    iu0 = max(rr[0], cr[0])
                    iv0 = max(rr[1], cr[1])
                    iu1 = min(rr[2], cr[2])
                    iv1 = min(rr[3], cr[3])
                    if iu1 > iu0 + 0.08 and iv1 > iv0 + 0.08:
                        hit = True
                        total_area += (iu1 - iu0) * (iv1 - iv0)
                if hit:
                    covered_rooms += 1
            score = (covered_rooms, total_area)
            dbg(u"SplitCandidate {0}: covered={1}/{2} area={3:.1f} rects={4}".format(
                name, covered_rooms, len(room_rects), total_area,
                [tuple(round(v, 2) for v in r["rect"]) for r in regs]
            ))
            if score > best_score:
                best_score = score
                best_name = name
                best_regs = regs

        if best_regs:
            self.crop_regions = best_regs
            self.crop_loops = [r["loop"] for r in best_regs]
            self.crop_rect = (
                min(r["rect"][0] for r in best_regs),
                min(r["rect"][1] for r in best_regs),
                max(r["rect"][2] for r in best_regs),
                max(r["rect"][3] for r in best_regs),
            )
            dbg(u"Selected split regions: {0}".format(best_name))

    def paper_mm(self, mm_val):
        return (float(mm_val) / 304.8) * self.scale

    def real_mm(self, mm_val):
        return float(mm_val) / 304.8

    def to_uv(self, pt):
        return (pt.DotProduct(self.R), pt.DotProduct(self.U))

    def to_w(self, pt):
        return pt.DotProduct(self.N)

    def from_uvw(self, u, v, w=None):
        if w is None:
            w = self.w_cut
        return self.R.Multiply(u) + self.U.Multiply(v) + self.N.Multiply(w)

    def to_new_room_tag_uv(self, pt):
        if self.is_plan:
            return UV(pt.X, pt.Y)
        rel = pt - self.O
        return UV(rel.DotProduct(self.R), rel.DotProduct(self.U))

    def is_uv_in_region(self, u, v, region_rect=None, region_loop=None, margin=0.0):
        rect = region_rect if region_rect is not None else self.crop_rect
        if rect is None:
            return True
        u0, v0, u1, v1 = rect
        if not (u0 + margin <= u <= u1 - margin and v0 + margin <= v <= v1 - margin):
            return False
        if region_loop is not None:
            return point_in_poly(u, v, region_loop)
        if self.crop_loops:
            return point_in_loops(u, v, self.crop_loops)
        return True

    def is_box_in_region(self, box, region_rect=None, region_loop=None, margin=0.0):
        rect = region_rect if region_rect is not None else self.crop_rect
        if rect is None:
            return True
        u0, v0, u1, v1 = rect
        if (
            box[0] < u0 + margin
            or box[2] > u1 - margin
            or box[1] < v0 + margin
            or box[3] > v1 - margin
        ):
            return False
        if region_loop is not None:
            for cu in (box[0], box[2]):
                for cv in (box[1], box[3]):
                    if not point_in_poly(cu, cv, region_loop):
                        return False
            return True
        if self.crop_loops:
            for cu in (box[0], box[2]):
                for cv in (box[1], box[3]):
                    if not point_in_loops(cu, cv, self.crop_loops):
                        return False
        return True

    def is_uv_in_crop(self, u, v, margin=0.0):
        return self.is_uv_in_region(u, v, margin=margin)

    def is_box_in_crop(self, box, margin=0.0):
        return self.is_box_in_region(box, margin=margin)

    def bb_to_uv_w(self, bb, transform=None):
        if bb is None or bb.Min is None or bb.Max is None:
            return None, None
        bt = bb.Transform if bb.Transform is not None else Transform.Identity
        us, vs, ws = [], [], []
        for x in (bb.Min.X, bb.Max.X):
            for y in (bb.Min.Y, bb.Max.Y):
                for z in (bb.Min.Z, bb.Max.Z):
                    p = bt.OfPoint(XYZ(x, y, z))
                    if transform is not None and not transform.IsIdentity:
                        p = transform.OfPoint(p)
                    u, v = self.to_uv(p)
                    us.append(u)
                    vs.append(v)
                    ws.append(self.to_w(p))
        return (min(us), min(vs), max(us), max(vs)), (min(ws), max(ws))


# ============================================================================
# ĐỐI TƯỢNG ROOM THỐNG NHẤT (HOST & LINK)
# ============================================================================
class RoomItem(object):
    def __init__(self, room, link_inst=None):
        self.room = room
        self.link_inst = link_inst
        self.is_linked = link_inst is not None
        self.room_doc = link_inst.GetLinkDocument() if self.is_linked else doc
        self.transform = link_inst.GetTotalTransform() if self.is_linked else Transform.Identity
        self.inv_transform = self.transform.Inverse
        self.link_elem_id = (
            LinkElementId(link_inst.Id, room.Id)
            if self.is_linked
            else LinkElementId(room.Id)
        )
        self.unique_key = (
            (get_id_val(link_inst.Id), get_id_val(room.Id))
            if self.is_linked
            else (0, get_id_val(room.Id))
        )

    def get_base_point_host(self):
        loc = self.room.Location
        if isinstance(loc, LocationPoint) and loc.Point is not None:
            return self.transform.OfPoint(loc.Point) if self.is_linked else loc.Point
        return None

    def is_point_in_room(self, pt_host):
        try:
            pt_local = self.inv_transform.OfPoint(pt_host) if self.is_linked else pt_host
            return bool(self.room.IsPointInRoom(pt_local))
        except Exception:
            return False

    def get_solids_host(self):
        solids = []
        try:
            shell = self.room.ClosedShell
            if shell is not None:
                for g in shell:
                    if isinstance(g, Solid) and g.Volume > 1e-6:
                        if self.is_linked and not self.transform.IsIdentity:
                            s_tr = SolidUtils.CreateTransformed(g, self.transform)
                            if s_tr is not None:
                                solids.append(s_tr)
                        else:
                            solids.append(g)
        except Exception:
            pass
        return solids


# ============================================================================
# CẮT KHỐI SOLID & QUÉT ĐỐI TƯỢNG TRẦN / SÀN / TƯỜNG / CHÂN TƯỜNG (HOST + LINK)
# ============================================================================
def iter_element_solids(geom_elem, transform=None):
    if geom_elem is None:
        return
    for g in geom_elem:
        if isinstance(g, Solid):
            if g.Volume > 1e-7 and g.Faces.Size > 0:
                if transform is not None and not transform.IsIdentity:
                    try:
                        s_tr = SolidUtils.CreateTransformed(g, transform)
                        if s_tr is not None:
                            yield s_tr
                    except Exception:
                        pass
                else:
                    yield g
        elif isinstance(g, GeometryInstance):
            try:
                inst_geom = g.GetInstanceGeometry()
                for s in iter_element_solids(inst_geom, transform):
                    yield s
            except Exception:
                pass


def slice_solid_loops_at_w(solid, vframe, w_slice):
    """
    Cắt Solid bằng mặt phẳng vuông góc N tại w_slice, trả về danh sách
    các mảnh cắt: [{"loops": [poly2d, ...], "rect": (u0, v0, u1, v1)}, ...].
    """
    pieces = []
    origin = vframe.from_uvw(0.0, 0.0, w_slice)

    for normal in (vframe.N, vframe.N.Negate()):
        try:
            plane = Plane.CreateByNormalAndOrigin(normal, origin)
            cut_s = BooleanOperationsUtils.CutWithHalfSpace(solid, plane)
            if cut_s is None or cut_s.Faces.Size == 0:
                continue
            for f in cut_s.Faces:
                if not isinstance(f, PlanarFace):
                    continue
                if abs(abs(f.FaceNormal.DotProduct(vframe.N)) - 1.0) > 0.005:
                    continue
                if abs(vframe.to_w(f.Origin) - w_slice) > 0.005:
                    continue
                f_loops = []
                us, vs = [], []
                for cloop in f.GetEdgesAsCurveLoops():
                    pts = []
                    for c in cloop:
                        tess = c.Tessellate()
                        for k in range(len(tess) - 1):
                            u, v = vframe.to_uv(tess[k])
                            pts.append((u, v))
                            us.append(u)
                            vs.append(v)
                    if len(pts) >= 3:
                        f_loops.append(pts)
                if f_loops and us and vs:
                    pieces.append({
                        "loops": f_loops,
                        "rect": (min(us), min(vs), max(us), max(vs)),
                    })
            if pieces:
                return pieces
        except Exception:
            pass

    # Fallback: lấy giao điểm các cạnh của Solid với mặt phẳng w_slice
    try:
        us, vs = [], []
        for edge in solid.Edges:
            pts = edge.Tessellate()
            for k in range(len(pts) - 1):
                p1, p2 = pts[k], pts[k + 1]
                w1, w2 = vframe.to_w(p1) - w_slice, vframe.to_w(p2) - w_slice
                if abs(w1) <= 0.003:
                    u, v = vframe.to_uv(p1)
                    us.append(u)
                    vs.append(v)
                elif (w1 < 0.0 and w2 > 0.0) or (w1 > 0.0 and w2 < 0.0):
                    t = w1 / (w1 - w2)
                    p = p1 + (p2 - p1).Multiply(t)
                    u, v = vframe.to_uv(p)
                    us.append(u)
                    vs.append(v)
        if len(us) >= 3:
            u0, v0, u1, v1 = min(us), min(vs), max(us), max(vs)
            if u1 - u0 > 1e-4 and v1 - v0 > 1e-4:
                box_poly = [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]
                pieces.append({"loops": [box_poly], "rect": (u0, v0, u1, v1)})
    except Exception:
        pass

    return pieces


class SceneModelCache(object):
    """Lưu danh sách phần tử Trần / Sàn / Mái / Tường / Chân tường (Host + Link) quanh vùng View."""

    TARGET_CATS = {
        int(BuiltInCategory.OST_Ceilings): "ceiling",
        int(BuiltInCategory.OST_Floors): "floor",
        int(BuiltInCategory.OST_Roofs): "roof",
        int(BuiltInCategory.OST_Walls): "wall",
        int(BuiltInCategory.OST_Cornices): "cornice",
    }

    def __init__(self, vframe):
        self.vframe = vframe
        self.opt = Options()
        self.opt.IncludeNonVisibleObjects = False
        try:
            self.opt.DetailLevel = vframe.view.DetailLevel
        except Exception:
            pass
        self.items_by_kind = {
            "ceiling": [],
            "floor": [],
            "roof": [],
            "wall": [],
            "cornice": [],
        }
        self._slice_cache = {}
        self._face_cache = {}
        self._collect()

    def _view_world_outline(self, transform_inv=None):
        vf = self.vframe
        if vf.crop_rect is None:
            return None
        u0, v0, u1, v1 = vf.crop_rect
        pad = 6.0
        u0, v0, u1, v1 = u0 - pad, v0 - pad, u1 + pad, v1 + pad
        if vf.depth_range is not None:
            w0, w1 = vf.depth_range[0] - 4.0, vf.depth_range[1] + 4.0
        else:
            w0, w1 = vf.w_cut - 60.0, vf.w_cut + 6.0
        pts = []
        for u in (u0, u1):
            for v in (v0, v1):
                for w in (w0, w1):
                    p = vf.from_uvw(u, v, w)
                    if transform_inv is not None:
                        p = transform_inv.OfPoint(p)
                    pts.append(p)
        return Outline(
            XYZ(min(p.X for p in pts), min(p.Y for p in pts), min(p.Z for p in pts)),
            XYZ(max(p.X for p in pts), max(p.Y for p in pts), max(p.Z for p in pts)),
        )

    def _scan_doc(self, src_doc, transform, use_view_collector):
        vf = self.vframe
        if use_view_collector:
            coll = FilteredElementCollector(src_doc, vf.view.Id).WhereElementIsNotElementType()
        else:
            coll = FilteredElementCollector(src_doc).WhereElementIsNotElementType()
            ol = self._view_world_outline(transform.Inverse if not transform.IsIdentity else None)
            if ol is not None:
                coll = coll.WherePasses(BoundingBoxIntersectsFilter(ol))

        idx_counter = sum(len(v) for v in self.items_by_kind.values())
        for elem in coll:
            cat = elem.Category
            if cat is None:
                continue
            cid = get_id_val(cat.Id)
            kind = self.TARGET_CATS.get(cid)
            if kind is None:
                continue
            try:
                bb = elem.get_BoundingBox(None)
            except Exception:
                bb = None
            uv_rect, w_span = vf.bb_to_uv_w(bb, transform)
            if uv_rect is None:
                continue
            if vf.crop_rect is not None and not rect_overlap(uv_rect, vf.crop_rect, pad=3.0):
                continue
            idx_counter += 1
            self.items_by_kind[kind].append({
                "key": idx_counter,
                "elem": elem,
                "transform": transform,
                "uv_rect": uv_rect,
                "w_span": w_span,
            })

    def _collect(self):
        self._scan_doc(doc, Transform.Identity, True)
        for li in FilteredElementCollector(doc, self.vframe.view.Id).OfClass(RevitLinkInstance):
            try:
                ldoc = li.GetLinkDocument()
                if ldoc is None:
                    continue
                tr = li.GetTotalTransform()
                self._scan_doc(ldoc, tr, False)
            except Exception:
                pass

    def get_cut_pieces(self, kind, target_rect, w_slice):
        """Lấy các mảnh cắt (rect, loops) của loại đối tượng `kind` tại mặt phẳng cắt `w_slice`."""
        vf = self.vframe
        results = []
        w_tol = 0.08
        for item in self.items_by_kind.get(kind, []):
            w0, w1 = item["w_span"]
            if not (w0 - w_tol <= w_slice <= w1 + w_tol):
                continue
            if not rect_overlap(item["uv_rect"], target_rect, pad=1.5):
                continue
            ckey = (item["key"], round(w_slice, 4))
            if ckey not in self._slice_cache:
                pcs = []
                try:
                    geom = item["elem"].get_Geometry(self.opt)
                    for s in iter_element_solids(geom, item["transform"]):
                        pcs.extend(slice_solid_loops_at_w(s, vf, w_slice))
                except Exception:
                    pcs = []
                self._slice_cache[ckey] = pcs
            for pc in self._slice_cache[ckey]:
                if rect_overlap(pc["rect"], target_rect, pad=1.5):
                    results.append(pc)
        return results

    def get_visible_back_wall_faces(self, target_rect, w_slice):
        """Tìm các mặt tường nhìn thấy phía sau mặt phẳng cắt (khi cả 2 tường cắt trái/phải nằm ngoài Crop)."""
        vf = self.vframe
        faces_info = []
        for item in self.items_by_kind.get("wall", []):
            w0, w1 = item["w_span"]
            if w0 > w_slice + 0.05:
                continue
            if vf.depth_range is not None and w1 < vf.depth_range[0] - 0.05:
                continue
            if not rect_overlap(item["uv_rect"], target_rect, pad=0.5):
                continue
            ckey = item["key"]
            if ckey not in self._face_cache:
                flist = []
                try:
                    geom = item["elem"].get_Geometry(self.opt)
                    for s in iter_element_solids(geom, item["transform"]):
                        for f in s.Faces:
                            if not isinstance(f, PlanarFace):
                                continue
                            if f.FaceNormal.DotProduct(vf.N) < 0.45:
                                continue
                            wf = vf.to_w(f.Origin)
                            if wf > w_slice + 0.02:
                                continue
                            loops_2d = []
                            us, vs = [], []
                            for cloop in f.GetEdgesAsCurveLoops():
                                pts = []
                                for c in cloop:
                                    tess = c.Tessellate()
                                    for k in range(len(tess) - 1):
                                        u, v = vf.to_uv(tess[k])
                                        pts.append((u, v))
                                        us.append(u)
                                        vs.append(v)
                                if len(pts) >= 3:
                                    loops_2d.append(pts)
                            if loops_2d and us and vs:
                                flist.append({
                                    "loops": loops_2d,
                                    "rect": (min(us), min(vs), max(us), max(vs)),
                                    "w": wf,
                                })
                except Exception:
                    flist = []
                self._face_cache[ckey] = flist

            for fi in self._face_cache[ckey]:
                if rect_overlap(fi["rect"], target_rect, pad=0.2):
                    faces_info.append(fi)
        faces_info.sort(key=lambda x: -x["w"])
        return faces_info


# ============================================================================
# TRÍCH XUẤT VÙNG ROOM HIỂN THỊ TRONG TỪNG CROP REGION & XÁC ĐỊNH MỤC TIÊU LEADER
# ============================================================================
def _get_room_w_candidates(room_item, vframe):
    """Tạo danh sách chiều sâu W dọc trục N ưu tiên từ mặt cắt View đến lòng khối Room."""
    cands = [vframe.w_cut, vframe.w_cut - 0.02, vframe.w_cut + 0.02]
    base_pt = room_item.get_base_point_host()
    if base_pt is not None:
        w_base = vframe.to_w(base_pt)
        if vframe.is_plan:
            cands.append(w_base + 1.0)
        cands.append(w_base)
    bb = room_item.room.get_BoundingBox(None)
    _, w_span = vframe.bb_to_uv_w(bb, room_item.transform)
    if w_span is not None and w_span[1] > w_span[0] + 1e-4:
        w0, w1 = w_span
        for frac in (0.5, 0.25, 0.75, 0.1, 0.9):
            w_val = w0 + (w1 - w0) * frac
            if vframe.depth_range is None or (
                vframe.depth_range[0] - 0.5 <= w_val <= vframe.depth_range[1] + 0.5
            ):
                cands.append(w_val)

    dedup = []
    for wv in cands:
        if not any(abs(wv - old) < 1e-4 for old in dedup):
            dedup.append(wv)
    return dedup, w_span


def extract_visible_room_sections(room_item, vframe):
    """
    Trả về DANH SÁCH các vùng hiển thị của Room trong từng Crop Region (hỗ trợ cả Split Crop Region):
    [{
        "w_room": float,
        "w_span": (w0, w1) or None,
        "raw_loops": [...],
        "vis_loops": [...],
        "raw_rect": (u0, v0, u1, v1),
        "vis_rect": (u0, v0, u1, v1),
        "crop_rect": (cu0, cv0, cu1, cv1) or None,
        "crop_loop": [...] or None,
        "anchor_uv": (u, v),
    }, ...]
    """
    solids = room_item.get_solids_host()
    w_candidates, w_span = _get_room_w_candidates(room_item, vframe)

    chosen_w = vframe.w_cut
    raw_pieces = []
    for w_try in w_candidates:
        pcs = []
        for s in solids:
            pcs.extend(slice_solid_loops_at_w(s, vframe, w_try))
        if pcs:
            raw_pieces = pcs
            chosen_w = w_try
            break

    # Xác định danh sách vùng Crop cần duyệt (nếu Split View thì có >= 2 vùng độc lập)
    if vframe.crop_regions:
        regions_to_check = vframe.crop_regions
    else:
        regions_to_check = [{"rect": None, "loop": None}]

    # Fallback bằng lưới IsPointInRoom nếu ClosedShell không lấy được mặt cắt
    if not raw_pieces:
        bb = room_item.room.get_BoundingBox(None)
        uv_rect, _ = vframe.bb_to_uv_w(bb, room_item.transform)
        if uv_rect is None:
            return []
        for reg in regions_to_check:
            r_rect = reg["rect"]
            r_loop = reg["loop"]
            if r_rect is not None:
                su0 = max(uv_rect[0], r_rect[0])
                sv0 = max(uv_rect[1], r_rect[1])
                su1 = min(uv_rect[2], r_rect[2])
                sv1 = min(uv_rect[3], r_rect[3])
                if su1 <= su0 or sv1 <= sv0:
                    continue
                search_rect = (su0, sv0, su1, sv1)
            else:
                search_rect = uv_rect

            nx, ny = 22, 22
            in_us, in_vs = [], []
            for w_try in w_candidates:
                for i in range(nx):
                    u = search_rect[0] + (search_rect[2] - search_rect[0]) * (i + 0.5) / nx
                    for j in range(ny):
                        v = search_rect[1] + (search_rect[3] - search_rect[1]) * (j + 0.5) / ny
                        if not vframe.is_uv_in_region(u, v, r_rect, r_loop):
                            continue
                        if room_item.is_point_in_room(vframe.from_uvw(u, v, w_try)):
                            in_us.append(u)
                            in_vs.append(v)
                if in_us:
                    chosen_w = w_try
                    break
            if in_us:
                du = 0.5 * (search_rect[2] - search_rect[0]) / nx
                dv = 0.5 * (search_rect[3] - search_rect[1]) / ny
                u0, v0, u1, v1 = min(in_us) - du, min(in_vs) - dv, max(in_us) + du, max(in_vs) + dv
                poly = [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]
                raw_pieces.append({"loops": [poly], "rect": (u0, v0, u1, v1)})

    if not raw_pieces:
        return []

    raw_loops = []
    for pc in raw_pieces:
        for lp in pc["loops"]:
            raw_loops.append(lp)

    raw_us = [p[0] for lp in raw_loops for p in lp]
    raw_vs = [p[1] for lp in raw_loops for p in lp]
    if not raw_us or not raw_vs:
        return []
    raw_rect = (min(raw_us), min(raw_vs), max(raw_us), max(raw_vs))

    sections = []
    for reg in regions_to_check:
        r_rect = reg["rect"]
        r_loop = reg["loop"]
        vis_loops = []
        for lp in raw_loops:
            clipped = clip_poly_to_rect(lp, r_rect) if r_rect is not None else list(lp)
            if len(clipped) >= 3 and abs(poly_signed_area(clipped)) > 1e-5:
                vis_loops.append(clipped)

        if not vis_loops:
            continue

        vis_us = [p[0] for lp in vis_loops for p in lp]
        vis_vs = [p[1] for lp in vis_loops for p in lp]
        vis_rect = (min(vis_us), min(vis_vs), max(vis_us), max(vis_vs))

        if vis_rect[2] - vis_rect[0] < 0.08 or vis_rect[3] - vis_rect[1] < 0.08:
            continue

        # Tìm điểm neo (anchor_uv) và kiểm tra chiều sâu w_valid nằm sâu trong Room + đúng Crop Region này
        anchor_uv, w_valid = find_best_interior_uv(
            room_item, vframe, vis_loops, vis_rect, chosen_w,
            region_rect=r_rect, region_loop=r_loop, extra_ws=w_candidates
        )
        if anchor_uv is None:
            continue

        sections.append({
            "w_room": w_valid,
            "w_span": w_span,
            "raw_loops": raw_loops,
            "vis_loops": vis_loops,
            "raw_rect": raw_rect,
            "vis_rect": vis_rect,
            "crop_rect": r_rect,
            "crop_loop": r_loop,
            "anchor_uv": anchor_uv,
        })

    # Fallback an toàn: nếu Room đã được chọn và giao với CropBox tổng (cb_rect) nhưng bị lệch vùng Split
    if not sections and vframe.cb_rect is not None:
        r_rect = vframe.cb_rect
        vis_loops = []
        for lp in raw_loops:
            clipped = clip_poly_to_rect(lp, r_rect)
            if len(clipped) >= 3 and abs(poly_signed_area(clipped)) > 1e-5:
                vis_loops.append(clipped)
        if vis_loops:
            vis_us = [p[0] for lp in vis_loops for p in lp]
            vis_vs = [p[1] for lp in vis_loops for p in lp]
            vis_rect = (min(vis_us), min(vis_vs), max(vis_us), max(vis_vs))
            if vis_rect[2] - vis_rect[0] >= 0.08 and vis_rect[3] - vis_rect[1] >= 0.08:
                anchor_uv, w_valid = find_best_interior_uv(
                    room_item, vframe, vis_loops, vis_rect, chosen_w,
                    region_rect=r_rect, region_loop=None, extra_ws=w_candidates
                )
                if anchor_uv is not None:
                    sections.append({
                        "w_room": w_valid,
                        "w_span": w_span,
                        "raw_loops": raw_loops,
                        "vis_loops": vis_loops,
                        "raw_rect": raw_rect,
                        "vis_rect": vis_rect,
                        "crop_rect": r_rect,
                        "crop_loop": None,
                        "anchor_uv": anchor_uv,
                    })

    return sections


def find_best_interior_uv(
    room_item, vframe, vis_loops, vis_rect, w_room,
    target_uv=None, region_rect=None, region_loop=None, extra_ws=None
):
    """Tìm cặp (anchor_uv, w_valid) nằm trong cả vis_loops, Crop Region hiện tại và IsPointInRoom."""
    u0, v0, u1, v1 = vis_rect
    mid_u = 0.5 * (u0 + u1) if target_uv is None else target_uv[0]
    mid_v = 0.5 * (v0 + v1) if target_uv is None else target_uv[1]

    w_tries = [w_room]
    if extra_ws:
        for wv in extra_ws:
            if not any(abs(wv - old) < 1e-4 for old in w_tries):
                w_tries.append(wv)

    for w_cur in w_tries:
        def is_valid(u, v):
            if not vframe.is_uv_in_region(u, v, region_rect, region_loop, margin=0.01):
                return False
            if not point_in_loops(u, v, vis_loops):
                return False
            return room_item.is_point_in_room(vframe.from_uvw(u, v, w_cur))

        if is_valid(mid_u, mid_v):
            return (mid_u, mid_v), w_cur

        best_pt = None
        best_score = -1e18
        nu = 15
        span_u = max(u1 - u0, 0.1)
        span_v = max(v1 - v0, 0.1)
        for i in range(nu):
            u = u0 + span_u * (i + 0.5) / nu
            v_ints = vertical_intervals_at_u(vis_loops, u)
            for iv0, iv1 in v_ints:
                for frac in (0.5, 0.35, 0.65, 0.2, 0.8):
                    v = iv0 + (iv1 - iv0) * frac
                    if not vframe.is_uv_in_region(u, v, region_rect, region_loop, margin=0.01):
                        continue
                    if room_item.is_point_in_room(vframe.from_uvw(u, v, w_cur)):
                        clearance = min(u - u0, u1 - u, v - iv0, iv1 - v)
                        dist_pen = math.hypot((u - mid_u) / span_u, (v - mid_v) / span_v)
                        score = clearance - 0.35 * dist_pen
                        if score > best_score:
                            best_score = score
                            best_pt = (u, v)

        if best_pt is not None:
            return best_pt, w_cur

    # Fallback kiểm tra tâm hình học Room nếu nằm trong vùng Crop này
    base_pt = room_item.get_base_point_host()
    if base_pt is not None:
        bu, bv = vframe.to_uv(base_pt)
        bw = vframe.to_w(base_pt)
        if vframe.is_uv_in_region(bu, bv, region_rect, region_loop) and room_item.is_point_in_room(base_pt):
            return (bu, bv), bw

    return None, w_room


def snap_into_room_and_crop(
    room_item, vframe, target_uv, interior_uv, w_room, region_rect=None, region_loop=None
):
    """
    Đưa điểm đích (u, v) trên bề mặt Trần/Tường/Chân tường/Sàn vào sát mép trong Room
    để đảm bảo 100% thỏa IsPointInRoom và nằm trong Crop Region hiện tại.
    """
    pad_crop = vframe.real_mm(2.0)
    tu, tv = target_uv
    r_rect = region_rect if region_rect is not None else vframe.crop_rect
    if r_rect is not None:
        cu0, cv0, cu1, cv1 = r_rect
        tu = clamp(tu, cu0 + pad_crop, cu1 - pad_crop)
        tv = clamp(tv, cv0 + pad_crop, cv1 - pad_crop)

    iu, iv = interior_uv
    du, dv = iu - tu, iv - tv
    dist = math.hypot(du, dv)
    if dist < 1e-6:
        return (iu, iv)

    # Thử nhích nhẹ 3mm -> 40mm vào phía trong Room để mũi leader chạm đúng nét đối tượng
    for real_off_mm in (3.0, 6.0, 12.0, 22.0, 40.0):
        step = min(vframe.real_mm(real_off_mm), 0.5 * dist)
        cu = tu + du * (step / dist)
        cv = tv + dv * (step / dist)
        if vframe.is_uv_in_region(cu, cv, r_rect, region_loop, margin=pad_crop) and room_item.is_point_in_room(
            vframe.from_uvw(cu, cv, w_room)
        ):
            return (cu, cv)

    # Tìm nhị phân điểm gần bề mặt đối tượng nhất mà vẫn thuộc Room
    lo, hi = 0.0, 1.0
    found = None
    for _ in range(12):
        mid = 0.5 * (lo + hi)
        cu = tu + du * mid
        cv = tv + dv * mid
        if vframe.is_uv_in_region(cu, cv, r_rect, region_loop, margin=pad_crop) and room_item.is_point_in_room(
            vframe.from_uvw(cu, cv, w_room)
        ):
            found = (cu, cv)
            hi = mid
        else:
            lo = mid

    if found is not None:
        fu, fv = found
        rem = math.hypot(iu - fu, iv - fv)
        if rem > vframe.real_mm(3.0):
            s = vframe.real_mm(2.0) / rem
            cand = (fu + (iu - fu) * s, fv + (iv - fv) * s)
            if room_item.is_point_in_room(vframe.from_uvw(cand[0], cand[1], w_room)):
                return cand
        return found

    return interior_uv


def _merge_1d_intervals(intervals, gap_tol=0.02):
    if not intervals:
        return []
    segs = sorted((min(a, b), max(a, b)) for a, b in intervals if abs(b - a) > 1e-4)
    if not segs:
        return []
    merged = [segs[0]]
    for s0, s1 in segs[1:]:
        p0, p1 = merged[-1]
        if s0 <= p1 + gap_tol:
            merged[-1] = (p0, max(p1, s1))
        else:
            merged.append((s0, s1))
    return merged


def detect_room_targets(room_item, rsec, vframe, scene_cache):
    """
    Xác định tọa độ mục tiêu (LeaderEnd) và hướng đặt leader cho từng đối tượng:
    - Trần -> chỉ đúng mặt dưới Trần (OST_Ceilings) hoặc đáy sàn/mái biên trên Room
    - Sàn -> chỉ đúng mặt trên Sàn hoàn thiện / sàn kết cấu (OST_Floors) hoặc biên dưới Room
    - Tường -> chỉ đúng mặt trong Tường đặc (OST_Walls, tự động né cửa sổ/cửa đi) trong Crop View
    - Chân tường -> chỉ đúng phào chân tường hoặc góc chân tường giáp sàn
    - Tường eo -> chỉ đúng vùng tường eo (giữa Chân tường và Tường)
    """
    vis_loops = rsec["vis_loops"]
    vis_rect = rsec["vis_rect"]
    w_room = rsec["w_room"]
    anchor_uv = rsec["anchor_uv"]
    r_rect = rsec["crop_rect"]
    r_loop = rsec["crop_loop"]
    u0, v0, u1, v1 = vis_rect
    vis_w = u1 - u0
    vis_h = v1 - v0

    if vframe.is_plan:
        return _detect_targets_plan(room_item, rsec, vframe, scene_cache)

    def _snap(uv):
        return snap_into_room_and_crop(
            room_item, vframe, uv, anchor_uv, w_room, region_rect=r_rect, region_loop=r_loop
        )

    targets = {}
    end_margin_u = min(vframe.paper_mm(2.0), 0.12 * vis_w)

    # ------------------------------------------------------------------
    # 1. TƯỜNG, TƯỜNG EO & CHÂN TƯỜNG (Ưu tiên tường cắt Trái -> Phải -> Tường đứng phía sau)
    # ------------------------------------------------------------------
    wall_pcs = scene_cache.get_cut_pieces("wall", vis_rect, w_room)
    cornice_pcs = scene_cache.get_cut_pieces("cornice", vis_rect, w_room)

    wall_tol = vframe.real_mm(220.0)
    left_segs = []   # (u_inner, v_a, v_b)
    right_segs = []  # (u_inner, v_a, v_b)

    for pc in wall_pcs:
        pu0, pv0, pu1, pv1 = pc["rect"]
        sv0 = max(pv0, v0 - vframe.real_mm(50.0))
        sv1 = min(pv1, v1 + vframe.real_mm(50.0))
        if sv1 - sv0 < vframe.real_mm(60.0):
            continue
        v_probe = clamp(0.5 * (sv0 + sv1), v0 + 0.02 * vis_h, v1 - 0.02 * vis_h)
        h_ints = horizontal_intervals_at_v(vis_loops, v_probe)
        if not h_ints:
            h_ints = [(u0, u1)]

        for ru0, ru1 in h_ints:
            # Mép phải của mảnh tường tiếp giáp biên trái của Room và nằm trong Crop Region này
            if abs(pu1 - ru0) <= wall_tol and vframe.is_uv_in_region(max(pu1, ru0), v_probe, r_rect, r_loop, margin=0.005):
                left_segs.append((max(pu1, ru0), max(sv0, v0), min(sv1, v1)))
            # Mép trái của mảnh tường tiếp giáp biên phải của Room và nằm trong Crop Region này
            if abs(pu0 - ru1) <= wall_tol and vframe.is_uv_in_region(min(pu0, ru1), v_probe, r_rect, r_loop, margin=0.005):
                right_segs.append((min(pu0, ru1), max(sv0, v0), min(sv1, v1)))

    chosen_side = None  # +1: tường bên trái (leader hướng sang phải); -1: tường bên phải (leader hướng sang trái)
    chosen_wall_u = None
    chosen_v_intervals = []

    def summarize_side(segs, pick_max_u):
        if not segs:
            return None, [], 0.0
        # Gom nhóm theo vị trí mặt tường gần lòng phòng nhất
        target_u = max(s[0] for s in segs) if pick_max_u else min(s[0] for s in segs)
        near = [(s[1], s[2]) for s in segs if abs(s[0] - target_u) <= vframe.real_mm(180.0)]
        merged = _merge_1d_intervals(near, gap_tol=vframe.real_mm(25.0))
        total_len = sum(b - a for a, b in merged)
        return target_u, merged, total_len

    lu, l_ints, l_len = summarize_side(left_segs, True)
    ru, r_ints, r_len = summarize_side(right_segs, False)

    # Ưu tiên tường bên trái (giống bản vẽ mẫu) nếu có đoạn tường đặc hợp lệ trong Crop View
    if l_len >= vframe.real_mm(120.0):
        chosen_side = 1
        chosen_wall_u = lu
        chosen_v_intervals = l_ints
    elif r_len >= vframe.real_mm(120.0):
        chosen_side = -1
        chosen_wall_u = ru
        chosen_v_intervals = r_ints

    if chosen_side is not None and chosen_v_intervals:
        # Tìm cao độ sàn tại vị trí sát tường
        u_near_wall = clamp(chosen_wall_u + chosen_side * vframe.real_mm(80.0), u0 + 0.02 * vis_w, u1 - 0.02 * vis_w)
        v_ints_near = vertical_intervals_at_u(vis_loops, u_near_wall)
        v_floor_wall = v_ints_near[0][0] if v_ints_near else v0
        v_ceil_wall = v_ints_near[-1][1] if v_ints_near else v1

        # Chọn đoạn tường đặc tốt nhất cho Tường & Tường eo (ưu tiên đoạn dưới/giữa phòng thay vì lanh tô sát trần)
        best_seg = max(
            chosen_v_intervals,
            key=lambda ab: (ab[1] - ab[0]) * (1.25 if ab[0] < v0 + 0.55 * vis_h else 0.75),
        )
        seg_a, seg_b = best_seg
        seg_h = seg_b - seg_a

        if seg_h > vframe.real_mm(1500.0):
            # Tường cao suốt phòng
            v_tuong = seg_a + min(0.42 * seg_h, vframe.real_mm(1250.0))
            v_tuong_eo = seg_a + min(0.24 * seg_h, vframe.real_mm(700.0))
        else:
            # Tường lửng dưới bệ cửa sổ (như ảnh minh họa) hoặc mảng tường ngắn
            v_tuong = seg_a + 0.72 * seg_h
            v_tuong_eo = seg_a + 0.42 * seg_h

        # Chân tường: kiểm tra đối tượng phào/len chân tường (OST_Cornices hoặc tường thấp <= 250mm) trước
        v_chan_tuong = None
        u_chan_tuong = chosen_wall_u
        for cpc in cornice_pcs:
            cu0, cv0, cu1, cv1 = cpc["rect"]
            if cv1 - cv0 <= vframe.real_mm(300.0) and abs(cv0 - v_floor_wall) <= vframe.real_mm(150.0):
                c_u = cu1 if chosen_side == 1 else cu0
                if abs(c_u - chosen_wall_u) <= vframe.real_mm(250.0):
                    u_chan_tuong = c_u
                    v_chan_tuong = 0.5 * (max(cv0, v_floor_wall) + min(cv1, v_ceil_wall))
                    break

        if v_chan_tuong is None:
            base_off = clamp(vframe.real_mm(42.0), 0.025 * vis_h, min(vframe.real_mm(75.0), 0.22 * vis_h))
            if chosen_v_intervals[0][0] <= v_floor_wall + vframe.real_mm(200.0):
                v_chan_tuong = max(v_floor_wall, chosen_v_intervals[0][0]) + base_off
            else:
                v_chan_tuong = v_floor_wall + base_off

        # Đảm bảo thứ tự cao độ: Chân tường < Tường eo < Tường để các đường gióng không bao giờ cắt nhau
        min_v_sep = min(vframe.real_mm(110.0), 0.12 * max(seg_h, 0.2))
        if v_tuong_eo <= v_chan_tuong + min_v_sep:
            v_tuong_eo = min(seg_b - 0.5 * min_v_sep, v_chan_tuong + min_v_sep)
        if v_tuong <= v_tuong_eo + min_v_sep:
            v_tuong = min(seg_b - 0.1 * seg_h, max(v_tuong, v_tuong_eo + min_v_sep))

        pt_tuong = _snap((chosen_wall_u, v_tuong))
        pt_tuong_eo = _snap((chosen_wall_u, v_tuong_eo))
        pt_chan = _snap((u_chan_tuong, v_chan_tuong))

        targets[u"Tường"] = {"uv": pt_tuong, "dir_u": chosen_side, "dir_v": 1, "group": "wall"}
        targets[u"Tường eo"] = {"uv": pt_tuong_eo, "dir_u": chosen_side, "dir_v": 1, "group": "wall"}
        targets[u"Chân tường"] = {"uv": pt_chan, "dir_u": chosen_side, "dir_v": 1, "group": "wall"}
    else:
        # Không có tường bị cắt nằm trong Crop View -> tìm mặt tường đứng phía sau (Back Wall) hoặc biên phòng
        back_faces = scene_cache.get_visible_back_wall_faces(vis_rect, w_room)
        picked_back = False
        u_probe = clamp(u0 + 0.18 * vis_w, u0 + end_margin_u, u1 - end_margin_u)
        for bf in back_faces:
            clipped_bf = [clip_poly_to_rect(lp, vis_rect) for lp in bf["loops"]]
            clipped_bf = [lp for lp in clipped_bf if len(lp) >= 3]
            if not clipped_bf:
                continue
            v_ints = vertical_intervals_at_u(clipped_bf, u_probe)
            if not v_ints:
                bu_mid = 0.5 * (max(bf["rect"][0], u0) + min(bf["rect"][2], u1))
                u_probe = clamp(bu_mid, u0 + end_margin_u, u1 - end_margin_u)
                v_ints = vertical_intervals_at_u(clipped_bf, u_probe)
            if v_ints:
                sa, sb = max(v_ints, key=lambda ab: ab[1] - ab[0])
                sh = sb - sa
                dir_u = 1 if u_probe <= 0.5 * (u0 + u1) else -1
                v_chan = v0 + clamp(vframe.real_mm(42.0), 0.025 * vis_h, 0.15 * vis_h)
                v_teo = sa + 0.35 * sh
                v_tg = sa + 0.65 * sh
                targets[u"Tường"] = {
                    "uv": _snap((u_probe, v_tg)),
                    "dir_u": dir_u, "dir_v": 1, "group": "wall"
                }
                targets[u"Tường eo"] = {
                    "uv": _snap((u_probe, v_teo)),
                    "dir_u": dir_u, "dir_v": 1, "group": "wall"
                }
                targets[u"Chân tường"] = {
                    "uv": _snap((u_probe, v_chan)),
                    "dir_u": dir_u, "dir_v": 1, "group": "wall"
                }
                chosen_side = dir_u
                picked_back = True
                break

        if not picked_back:
            # Fallback cuối: dựa trên biên trái/phải của vùng Room hiển thị trong Crop Region
            raw_u0, _, raw_u1, _ = rsec["raw_rect"]
            if abs(u0 - raw_u0) <= abs(u1 - raw_u1):
                chosen_side = 1
                u_edge = u0
            else:
                chosen_side = -1
                u_edge = u1
            v_chan = v0 + clamp(vframe.real_mm(42.0), 0.025 * vis_h, 0.12 * vis_h)
            v_teo = v0 + 0.22 * vis_h
            v_tg = v0 + 0.38 * vis_h
            targets[u"Tường"] = {
                "uv": _snap((u_edge, v_tg)),
                "dir_u": chosen_side, "dir_v": 1, "group": "wall"
            }
            targets[u"Tường eo"] = {
                "uv": _snap((u_edge, v_teo)),
                "dir_u": chosen_side, "dir_v": 1, "group": "wall"
            }
            targets[u"Chân tường"] = {
                "uv": _snap((u_edge, v_chan)),
                "dir_u": chosen_side, "dir_v": 1, "group": "wall"
            }

    # ------------------------------------------------------------------
    # 2. TRẦN & SÀN (Đặt lệch sang phần không gian thoáng so với nhóm tag tường)
    # ------------------------------------------------------------------
    if chosen_side == -1:
        pref_u_frac = 0.28
        cf_dir_u = 1
    else:
        pref_u_frac = 0.42
        cf_dir_u = 1

    u_pref = clamp(u0 + pref_u_frac * vis_w, u0 + end_margin_u, u1 - end_margin_u)

    # --- TRẦN ---
    ceil_pcs = scene_cache.get_cut_pieces("ceiling", vis_rect, w_room)
    if not ceil_pcs:
        for fallback_kind in ("floor", "roof"):
            for fpc in scene_cache.get_cut_pieces(fallback_kind, vis_rect, w_room):
                if fpc["rect"][1] >= v0 + 0.55 * vis_h:
                    ceil_pcs.append(fpc)

    best_ceil = None
    best_ceil_span = -1.0
    for cpc in ceil_pcs:
        cu0, cv0, cu1, cv1 = cpc["rect"]
        ov0 = max(cu0, u0 + end_margin_u)
        ov1 = min(cu1, u1 - end_margin_u)
        if ov1 <= ov0:
            continue
        if not (v0 + 0.45 * vis_h <= cv0 <= v1 + vframe.real_mm(350.0)):
            continue
        span = ov1 - ov0
        if span > best_ceil_span:
            best_ceil_span = span
            best_ceil = (ov0, ov1, cv0)

    if best_ceil is not None:
        ov0, ov1, ceil_bot_v = best_ceil
        u_c = clamp(u_pref, ov0 + 0.05 * (ov1 - ov0), ov1 - 0.05 * (ov1 - ov0))
        v_ints_c = vertical_intervals_at_u(vis_loops, u_c)
        room_top_c = v_ints_c[-1][1] if v_ints_c else v1
        v_c = min(ceil_bot_v, room_top_c)
    else:
        u_c = u_pref
        v_ints_c = vertical_intervals_at_u(vis_loops, u_c)
        if not v_ints_c:
            u_c = anchor_uv[0]
            v_ints_c = vertical_intervals_at_u(vis_loops, u_c)
        v_c = v_ints_c[-1][1] if v_ints_c else v1

    ceil_dir_u = cf_dir_u
    if ceil_dir_u == 1 and (u1 - u_c) < vframe.paper_mm(12.0) and (u_c - u0) > (u1 - u_c):
        ceil_dir_u = -1
    pt_ceil = _snap((u_c, v_c))
    targets[u"Trần"] = {"uv": pt_ceil, "dir_u": ceil_dir_u, "dir_v": -1, "group": "ceiling"}

    # --- SÀN ---
    floor_pcs = scene_cache.get_cut_pieces("floor", vis_rect, w_room)
    best_floor = None
    best_floor_score = (-1e9, -1e9)
    for fpc in floor_pcs:
        fu0, fv0, fu1, fv1 = fpc["rect"]
        ov0 = max(fu0, u0 + end_margin_u)
        ov1 = min(fu1, u1 - end_margin_u)
        if ov1 <= ov0:
            continue
        if not (v0 - vframe.real_mm(350.0) <= fv1 <= v0 + 0.45 * vis_h):
            continue
        span = ov1 - ov0
        score = (round(span, 1) > 0.25 * vis_w, fv1, span)
        if score > best_floor_score:
            best_floor_score = score
            best_floor = (ov0, ov1, fv1)

    if best_floor is not None:
        ov0, ov1, floor_top_v = best_floor
        u_f = clamp(u_c, ov0 + 0.05 * (ov1 - ov0), ov1 - 0.05 * (ov1 - ov0))
        v_ints_f = vertical_intervals_at_u(vis_loops, u_f)
        room_bot_f = v_ints_f[0][0] if v_ints_f else v0
        v_f = max(floor_top_v, room_bot_f)
    else:
        u_f = u_c
        v_ints_f = vertical_intervals_at_u(vis_loops, u_f)
        if not v_ints_f:
            u_f = anchor_uv[0]
            v_ints_f = vertical_intervals_at_u(vis_loops, u_f)
        v_f = v_ints_f[0][0] if v_ints_f else v0

    floor_dir_u = ceil_dir_u
    if floor_dir_u == 1 and (u1 - u_f) < vframe.paper_mm(12.0) and (u_f - u0) > (u1 - u_f):
        floor_dir_u = -1
    pt_floor = _snap((u_f, v_f))
    targets[u"Sàn"] = {"uv": pt_floor, "dir_u": floor_dir_u, "dir_v": 1, "group": "floor"}

    return targets


def _detect_targets_plan(room_item, rsec, vframe, scene_cache):
    """Hỗ trợ tương tự khi người dùng chạy tool trên Mặt bằng (ViewPlan)."""
    vis_rect = rsec["vis_rect"]
    w_room = rsec["w_room"]
    anchor_uv = rsec["anchor_uv"]
    r_rect = rsec["crop_rect"]
    r_loop = rsec["crop_loop"]
    u0, v0, u1, v1 = vis_rect
    vis_w = u1 - u0
    vis_h = v1 - v0

    def _snap(uv):
        return snap_into_room_and_crop(
            room_item, vframe, uv, anchor_uv, w_room, region_rect=r_rect, region_loop=r_loop
        )

    targets = {}
    wall_pcs = scene_cache.get_cut_pieces("wall", vis_rect, w_room)
    wall_tol = vframe.real_mm(250.0)
    left_u = None
    right_u = None
    for pc in wall_pcs:
        pu0, pv0, pu1, pv1 = pc["rect"]
        if pv1 - pv0 < 0.15 * vis_h:
            continue
        if abs(pu1 - u0) <= wall_tol and vframe.is_uv_in_region(max(pu1, u0), anchor_uv[1], r_rect, r_loop, margin=0.01):
            left_u = max(pu1, u0) if left_u is None else max(left_u, max(pu1, u0))
        if abs(pu0 - u1) <= wall_tol and vframe.is_uv_in_region(min(pu0, u1), anchor_uv[1], r_rect, r_loop, margin=0.01):
            right_u = min(pu0, u1) if right_u is None else min(right_u, min(pu0, u1))

    if left_u is not None:
        side = 1
        wu = left_u
    elif right_u is not None:
        side = -1
        wu = right_u
    else:
        side = 1
        wu = u0

    targets[u"Tường"] = {
        "uv": _snap((wu, v0 + 0.36 * vis_h)),
        "dir_u": side, "dir_v": 1, "group": "wall"
    }
    targets[u"Tường eo"] = {
        "uv": _snap((wu, v0 + 0.24 * vis_h)),
        "dir_u": side, "dir_v": 1, "group": "wall"
    }
    targets[u"Chân tường"] = {
        "uv": _snap((wu, v0 + 0.12 * vis_h)),
        "dir_u": side, "dir_v": 1, "group": "wall"
    }
    targets[u"Trần"] = {
        "uv": _snap((u0 + 0.38 * vis_w, v0 + 0.78 * vis_h)),
        "dir_u": 1, "dir_v": -1, "group": "ceiling"
    }
    targets[u"Sàn"] = {
        "uv": _snap((u0 + 0.38 * vis_w, v0 + 0.18 * vis_h)),
        "dir_u": 1, "dir_v": 1, "group": "floor"
    }
    return targets


# ============================================================================
# BỐ TRÍ VỊ TRÍ TAG HEAD + LEADER ELBOW CHỐNG CHỒNG ĐÈ & NẰM TRONG CROP VIEW
# ============================================================================
def compute_room_tag_layout(active_rows, room_item, rsec, targets, tag_metrics, vframe):
    """
    Tính toán {row_name: (head_uv, use_leader, end_uv, elbow_uv)} dựa trên kích thước thật
    đã đo của từng Room Tag, đảm bảo:
    - Mọi Room Tag và đường gióng đều nằm gọn trong đúng Crop Region hiện tại (kể cả Split View).
    - Leader có đoạn xiên ~52° + đoạn ngang chuẩn bản vẽ kỹ thuật.
    - Các tag không đè lên nhau và không tràn ra ngoài tường biên phòng khi phòng đủ rộng.
    """
    vis_loops = rsec["vis_loops"]
    vis_rect = rsec["vis_rect"]
    w_room = rsec["w_room"]
    anchor_uv = rsec["anchor_uv"]
    r_rect = rsec["crop_rect"]
    r_loop = rsec["crop_loop"]
    u0, v0, u1, v1 = vis_rect
    vis_w = u1 - u0
    vis_h = v1 - v0

    crop_pad = vframe.paper_mm(1.0)
    if r_rect is not None:
        bound_rect = (
            r_rect[0] + crop_pad,
            r_rect[1] + crop_pad,
            r_rect[2] - crop_pad,
            r_rect[3] - crop_pad,
        )
    else:
        bound_rect = (
            u0 + crop_pad,
            v0 + crop_pad,
            u1 - crop_pad,
            v1 - crop_pad,
        )

    tan_leader = math.tan(math.radians(52.0))
    shelf_std = vframe.paper_mm(3.5)
    shelf_min = vframe.paper_mm(1.5)
    row_gap_pad = vframe.paper_mm(1.4)

    def allowed_head_bounds(m, prefer_inside_room=True):
        hu0 = bound_rect[0] + m["left"]
        hu1 = bound_rect[2] - m["right"]
        hv0 = bound_rect[1] + m["bot"]
        hv1 = bound_rect[3] - m["top"]
        if prefer_inside_room:
            ru0 = max(hu0, u0 + m["left"] + vframe.paper_mm(0.4))
            ru1 = min(hu1, u1 - m["right"] - vframe.paper_mm(0.4))
            if ru1 >= ru0:
                hu0, hu1 = ru0, ru1
        return hu0, hv0, hu1, hv1

    def head_box(hu, hv, m):
        return (hu - m["left"], hv - m["bot"], hu + m["right"], hv + m["top"])

    def build_leader_placement(row_name, end_uv, dir_u, desired_v, fixed_elbow_u=None):
        m = tag_metrics[row_name]
        hu0, hv0, hu1, hv1 = allowed_head_bounds(m, prefer_inside_room=True)
        lim_u0 = max(bound_rect[0], u0) if (u1 - u0) >= (m["left"] + m["right"] + vframe.paper_mm(2.5)) else bound_rect[0]
        lim_u1 = min(bound_rect[2], u1) if (u1 - u0) >= (m["left"] + m["right"] + vframe.paper_mm(2.5)) else bound_rect[2]

        # Giới hạn thêm theo phạm vi chiều cao của chính Room để tag không bay ra khỏi phòng
        rv0 = max(hv0, v0 + m["bot"] + vframe.paper_mm(0.8))
        rv1 = min(hv1, v1 - m["top"] - vframe.paper_mm(0.8))
        hv = clamp(desired_v, rv0, rv1) if rv0 <= rv1 else clamp(desired_v, hv0, hv1)

        v_attach = hv + m["dv_center"]
        dv = abs(v_attach - end_uv[1])
        dx_angle = max(dv / tan_leader, vframe.paper_mm(2.0))

        def calc_for_dir(d_u):
            if fixed_elbow_u is not None:
                elb_u = fixed_elbow_u
            else:
                elb_u = end_uv[0] + d_u * dx_angle
            elb_u = clamp(elb_u, lim_u0 + shelf_min, lim_u1 - shelf_min)

            if d_u >= 0:
                hu = elb_u + shelf_std + m["left"]
                if hu > hu1 and hu1 >= hu0:
                    hu = hu1
                    max_elb = (hu - m["left"]) - shelf_min
                    elb_u = clamp(min(elb_u, max_elb), min(end_uv[0], lim_u1), lim_u1)
                hu = clamp(hu, hu0, hu1)
            else:
                hu = elb_u - shelf_std - m["right"]
                if hu < hu0 and hu1 >= hu0:
                    hu = hu0
                    min_elb = (hu + m["right"]) + shelf_min
                    elb_u = clamp(max(elb_u, min_elb), lim_u0, max(end_uv[0], lim_u0))
                hu = clamp(hu, hu0, hu1)
            return hu, elb_u

        hu, elb_u = calc_for_dir(dir_u)
        # Nếu hướng hiện tại bị ép ngược qua đầu mũi tên (do sát mép phòng/Crop), tự động lật hướng sang phía rộng hơn
        if fixed_elbow_u is None:
            if (dir_u >= 0 and hu - m["left"] < end_uv[0] + shelf_min and (end_uv[0] - lim_u0) > (lim_u1 - end_uv[0])) or (
                dir_u < 0 and hu + m["right"] > end_uv[0] - shelf_min and (lim_u1 - end_uv[0]) > (end_uv[0] - lim_u0)
            ):
                hu, elb_u = calc_for_dir(-dir_u)

        elb_uv = (elb_u, hv + m["dv_center"])
        return (hu, hv), end_uv, elb_uv

    placements = {}
    placed_boxes = []
    wall_boxes = []
    wall_side = None
    placed_segs = []

    # ------------------------------------------------------------------
    # 1. NHÓM TƯỜNG: Chân tường -> Tường eo -> Tường (Xếp cột thẳng hàng)
    # ------------------------------------------------------------------
    wall_order = [r for r in (u"Chân tường", u"Tường eo", u"Tường") if r in active_rows and r in targets]
    if wall_order:
        w_dir = targets[wall_order[0]]["dir_u"]
        wall_side = w_dir
        dv_rise = min(vframe.paper_mm(5.5), 0.18 * vis_h)
        raw_vs = []
        for r in wall_order:
            eu, ev = targets[r]["uv"]
            if ev + dv_rise > v1 - vframe.paper_mm(4.0):
                des_v = ev - dv_rise
            else:
                des_v = ev + dv_rise
            raw_vs.append(des_v)

        # Tách khoảng cách đứng tối thiểu giữa các dòng tag tường
        adj_vs = list(raw_vs)
        for i in range(1, len(wall_order)):
            m_prev = tag_metrics[wall_order[i - 1]]
            m_cur = tag_metrics[wall_order[i]]
            min_step = max(m_prev["top"] + m_cur["bot"] + row_gap_pad, vframe.paper_mm(4.0))
            if adj_vs[i] < adj_vs[i - 1] + min_step:
                adj_vs[i] = adj_vs[i - 1] + min_step

        # Nếu vượt biên trên của phòng/Crop thì dồn nhẹ cả cụm xuống nhưng vẫn giữ khoảng cách dòng
        top_r = wall_order[-1]
        _, hv0_top, _, hv1_top = allowed_head_bounds(tag_metrics[top_r])
        max_top_v = min(hv1_top, v1 - tag_metrics[top_r]["top"] - vframe.paper_mm(1.0))
        if adj_vs[-1] > max_top_v:
            shift_down = adj_vs[-1] - max_top_v
            adj_vs = [v_val - shift_down for v_val in adj_vs]
            bot_r = wall_order[0]
            _, hv0_bot, _, _ = allowed_head_bounds(tag_metrics[bot_r])
            min_bot_v = max(hv0_bot, v0 + tag_metrics[bot_r]["bot"] + vframe.paper_mm(0.8))
            if adj_vs[0] < min_bot_v:
                adj_vs[0] = min_bot_v
                for i in range(1, len(wall_order)):
                    m_prev = tag_metrics[wall_order[i - 1]]
                    m_cur = tag_metrics[wall_order[i]]
                    min_step = m_prev["top"] + m_cur["bot"] + vframe.paper_mm(0.8)
                    if adj_vs[i] < adj_vs[i - 1] + min_step:
                        adj_vs[i] = min(hv1_top, adj_vs[i - 1] + min_step)

        # Căn thẳng cột khuỷu gấp (elbow_u) cho nhóm tường và giữ gọn trong phòng + Crop Region
        room_lim_u0 = max(bound_rect[0], u0 + vframe.paper_mm(0.4))
        room_lim_u1 = min(bound_rect[2], u1 - vframe.paper_mm(0.4))
        if room_lim_u1 < room_lim_u0:
            room_lim_u0, room_lim_u1 = bound_rect[0], bound_rect[2]

        elbow_candidates = []
        for idx, r in enumerate(wall_order):
            eu, ev = targets[r]["uv"]
            dv = abs((adj_vs[idx] + tag_metrics[r]["dv_center"]) - ev)
            dx = max(dv / tan_leader, vframe.paper_mm(3.0))
            elbow_candidates.append(eu + w_dir * dx)
        shared_elbow_u = max(elbow_candidates) if w_dir >= 0 else min(elbow_candidates)
        if w_dir >= 0:
            max_elb_fit = min(
                room_lim_u1 - (tag_metrics[r]["left"] + tag_metrics[r]["right"] + shelf_min)
                for r in wall_order
            )
            min_elb_after_end = max(targets[r]["uv"][0] for r in wall_order) + vframe.paper_mm(1.5)
            if max_elb_fit >= min_elb_after_end:
                shared_elbow_u = min(shared_elbow_u, max_elb_fit)
        else:
            min_elb_fit = max(
                room_lim_u0 + (tag_metrics[r]["left"] + tag_metrics[r]["right"] + shelf_min)
                for r in wall_order
            )
            max_elb_before_end = min(targets[r]["uv"][0] for r in wall_order) - vframe.paper_mm(1.5)
            if min_elb_fit <= max_elb_before_end:
                shared_elbow_u = max(shared_elbow_u, min_elb_fit)

        for idx, r in enumerate(wall_order):
            head_uv, end_uv, elb_uv = build_leader_placement(
                r, targets[r]["uv"], w_dir, adj_vs[idx], fixed_elbow_u=shared_elbow_u
            )
            bx = head_box(head_uv[0], head_uv[1], tag_metrics[r])
            placements[r] = (head_uv, True, end_uv, elb_uv)
            placed_boxes.append((r, bx))
            wall_boxes.append((r, bx))
            placed_segs.append((end_uv, elb_uv))
            placed_segs.append((elb_uv, head_uv))

    # ------------------------------------------------------------------
    # 2. TRẦN & SÀN (Căn thẳng cột theo vùng thoáng, tránh nhóm tag tường)
    # ------------------------------------------------------------------
    cf_aligned_u = None
    room_u_left = max(bound_rect[0], u0 + vframe.paper_mm(0.5))
    room_u_right = min(bound_rect[2], u1 - vframe.paper_mm(0.5))
    if room_u_right < room_u_left:
        room_u_left, room_u_right = bound_rect[0], bound_rect[2]

    for r, default_drop_sign in ((u"Trần", -1), (u"Sàn", 1)):
        if r not in active_rows or r not in targets:
            continue
        m = tag_metrics[r]
        t_info = targets[r]
        eu, ev = t_info["uv"]
        d_u = t_info["dir_u"]
        dv_off = min(vframe.paper_mm(6.5), 0.22 * vis_h)
        needed_w = (dv_off / tan_leader) + shelf_std + m["left"] + m["right"] + vframe.paper_mm(1.5)

        if cf_aligned_u is not None:
            v_ints = vertical_intervals_at_u(vis_loops, cf_aligned_u)
            if v_ints:
                cand_v = v_ints[-1][1] if r == u"Trần" else v_ints[0][0]
                eu, ev = snap_into_room_and_crop(
                    room_item, vframe, (cf_aligned_u, cand_v), anchor_uv, w_room,
                    region_rect=r_rect, region_loop=r_loop
                )
        elif wall_boxes:
            if wall_side == 1:
                wall_max_u = max(bx[2] for _, bx in wall_boxes)
                if eu < wall_max_u + vframe.paper_mm(0.8) and (room_u_right - wall_max_u) >= needed_w:
                    cand_u = clamp(wall_max_u + vframe.paper_mm(1.2), room_u_left, room_u_right - needed_w)
                    v_ints = vertical_intervals_at_u(vis_loops, cand_u)
                    if v_ints:
                        cand_v = v_ints[-1][1] if r == u"Trần" else v_ints[0][0]
                        eu, ev = snap_into_room_and_crop(
                            room_item, vframe, (cand_u, cand_v), anchor_uv, w_room,
                            region_rect=r_rect, region_loop=r_loop
                        )
            elif wall_side == -1:
                wall_min_u = min(bx[0] for _, bx in wall_boxes)
                if (wall_min_u - room_u_left) >= needed_w:
                    max_start_u = wall_min_u - needed_w
                    if eu > max_start_u:
                        cand_u = clamp(0.5 * (room_u_left + max_start_u), room_u_left + vframe.paper_mm(1.0), max_start_u)
                        v_ints = vertical_intervals_at_u(vis_loops, cand_u)
                        if v_ints:
                            cand_v = v_ints[-1][1] if r == u"Trần" else v_ints[0][0]
                            eu, ev = snap_into_room_and_crop(
                                room_item, vframe, (cand_u, cand_v), anchor_uv, w_room,
                                region_rect=r_rect, region_loop=r_loop
                            )
                            d_u = 1

        # Nếu điểm đặt quá sát biên phải phòng/Crop thì tự quay leader sang trái hoặc dịch nhẹ sang trái
        if d_u >= 0 and eu + needed_w > room_u_right:
            if (room_u_right - needed_w) >= room_u_left + vframe.paper_mm(1.0):
                cand_u = room_u_right - needed_w
                v_ints = vertical_intervals_at_u(vis_loops, cand_u)
                if v_ints:
                    cand_v = v_ints[-1][1] if r == u"Trần" else v_ints[0][0]
                    eu, ev = snap_into_room_and_crop(
                        room_item, vframe, (cand_u, cand_v), anchor_uv, w_room,
                        region_rect=r_rect, region_loop=r_loop
                    )
            else:
                d_u = -1

        des_v = ev + default_drop_sign * dv_off
        head_uv, end_uv, elb_uv = build_leader_placement(r, (eu, ev), d_u, des_v)
        box = head_box(head_uv[0], head_uv[1], m)

        # Nếu vẫn giao cắt hộp chữ đã đặt, thử dịch theo chiều đứng về phía tâm phòng
        hu0, hv0, hu1, hv1 = allowed_head_bounds(m)
        step_v = max(m["top"] + m["bot"] + row_gap_pad, vframe.paper_mm(3.8))
        for attempt in range(1, 7):
            if not any(rect_overlap(box, obx, pad=vframe.paper_mm(0.6)) for _, obx in placed_boxes):
                break
            cand_v = des_v + (-default_drop_sign) * attempt * 0.65 * step_v
            if not (hv0 <= cand_v <= hv1):
                cand_v = des_v + default_drop_sign * attempt * 0.5 * step_v
            head_uv, end_uv, elb_uv = build_leader_placement(r, (eu, ev), d_u, cand_v)
            box = head_box(head_uv[0], head_uv[1], m)

        if cf_aligned_u is None:
            cf_aligned_u = end_uv[0]
        placements[r] = (head_uv, True, end_uv, elb_uv)
        placed_boxes.append((r, box))
        placed_segs.append((end_uv, elb_uv))
        placed_segs.append((elb_uv, head_uv))

    # ------------------------------------------------------------------
    # 3. TÊN PHÒNG (Không có leader, nằm trong cả Room lẫn Crop Region và tránh các tag khác)
    # ------------------------------------------------------------------
    if u"Tên phòng" in active_rows:
        m = tag_metrics[u"Tên phòng"]
        hu0, hv0, hu1, hv1 = allowed_head_bounds(m, prefer_inside_room=True)
        pref_u = clamp(0.5 * (u0 + u1), hu0, hu1)
        pref_v = clamp(0.52 * (v0 + v1), hv0, hv1)

        best_name_uv = None
        best_score = -1e18

        cand_grid = [(pref_u, pref_v)]
        nu, nv = 9, 9
        su0 = max(hu0, u0 + m["left"])
        su1 = min(hu1, u1 - m["right"])
        sv0 = max(hv0, v0 + m["bot"])
        sv1 = min(hv1, v1 - m["top"])
        if su1 < su0:
            su0, su1 = hu0, hu1
        if sv1 < sv0:
            sv0, sv1 = hv0, hv1

        for i in range(nu):
            cu = su0 + (su1 - su0) * (i + 0.5) / nu if su1 > su0 else 0.5 * (su0 + su1)
            for j in range(nv):
                cv = sv0 + (sv1 - sv0) * (j + 0.5) / nv if sv1 > sv0 else 0.5 * (sv0 + sv1)
                cand_grid.append((cu, cv))

        for cu, cv in cand_grid:
            cu_c = clamp(cu, hu0, hu1)
            cv_c = clamp(cv, hv0, hv1)
            bx = head_box(cu_c, cv_c, m)
            if not vframe.is_box_in_region(bx, r_rect, r_loop, margin=0.0):
                continue
            if not room_item.is_point_in_room(vframe.from_uvw(cu_c, cv_c, w_room)):
                continue

            overlap_pen = 0.0
            for _, obx in placed_boxes:
                if rect_overlap(bx, obx, pad=vframe.paper_mm(1.0)):
                    overlap_pen += 100.0
            for s1, s2 in placed_segs:
                if seg_intersects_rect(s1, s2, bx):
                    overlap_pen += 25.0

            dist_center = math.hypot(
                (cu_c - pref_u) / max(vis_w, 1.0),
                (cv_c - pref_v) / max(vis_h, 1.0),
            )
            score = -overlap_pen - 2.0 * dist_center
            if score > best_score:
                best_score = score
                best_name_uv = (cu_c, cv_c)

        if best_name_uv is None:
            best_name_uv = (
                clamp(anchor_uv[0], hu0, hu1),
                clamp(anchor_uv[1], hv0, hv1),
            )
        placements[u"Tên phòng"] = (best_name_uv, False, None, None)

    return placements


# ============================================================================
# BỘ LỌC CHỌN ROOM & FORM GIAO DIỆN
# ============================================================================
class HostRoomSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        if elem is None or elem.Category is None:
            return False
        return get_id_val(elem.Category.Id) == int(BuiltInCategory.OST_Rooms)

    def AllowReference(self, reference, position):
        return False


class LinkedRoomSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, RevitLinkInstance)

    def AllowReference(self, reference, position):
        if reference is None or is_invalid_id(reference.LinkedElementId):
            return False
        link_inst = doc.GetElement(reference.ElementId)
        if not isinstance(link_inst, RevitLinkInstance):
            return False
        link_doc = link_inst.GetLinkDocument()
        if link_doc is None:
            return False
        linked_elem = link_doc.GetElement(reference.LinkedElementId)
        if linked_elem is None or linked_elem.Category is None:
            return False
        return get_id_val(linked_elem.Category.Id) == int(BuiltInCategory.OST_Rooms)


class RoomSourceDialog(Form):
    """Hiển thị khi trong View hiện tại có cả Room của Host lẫn Room của Link."""

    def __init__(self, host_count, link_count):
        self.Text = u"Chọn nguồn Room cần Tag"
        self.ClientSize = Size(406, 214)
        self.StartPosition = FormStartPosition.CenterScreen
        self.FormBorderStyle = FormBorderStyle.FixedDialog
        self.MaximizeBox = False
        self.MinimizeBox = False
        self.choice = None

        lbl = Label()
        lbl.Text = u"Phát hiện Room ở cả file Host ({0}) và file Link ({1}):".format(
            host_count, link_count
        )
        lbl.Location = Point(16, 14)
        lbl.Size = Size(374, 22)
        lbl.Font = Font(lbl.Font, FontStyle.Bold)
        self.Controls.Add(lbl)

        options = [
            ("all_crop", u"Tất cả Room trong Crop View (Host + Link)"),
            ("pick_host", u"Quét / Click chọn Room trong file Host"),
            ("pick_link", u"Click chọn Room trong file Link"),
            ("pick_both", u"Chọn lần lượt cả Host và Link"),
        ]
        for idx, (code, text) in enumerate(options):
            btn = Button()
            btn.Text = text
            btn.Tag = code
            btn.Location = Point(20, 44 + idx * 38)
            btn.Size = Size(364, 32)
            btn.Click += self._on_pick
            self.Controls.Add(btn)

    def _on_pick(self, sender, args):
        self.choice = str(sender.Tag)
        self.DialogResult = DialogResult.OK
        self.Close()


class RoomTagOptionForm(Form):
    def __init__(self, room_items, tag_labels, label_to_id, doc_key=None):
        self.Text = u"Tùy chọn Tag Room"
        self.tag_labels = [_to_text(x) for x in tag_labels]
        self.label_to_id = {}
        self.id_to_label = {}
        self.lower_to_label = {}
        self.norm_cache = {}
        for lbl_text in self.tag_labels:
            eid = label_to_id.get(lbl_text, ElementId.InvalidElementId)
            self.label_to_id[lbl_text] = eid
            self.lower_to_label[lbl_text.lower()] = lbl_text
            self.norm_cache[lbl_text] = _normalize_search_text(lbl_text)
            if not is_invalid_id(eid):
                self.id_to_label[get_id_val(eid)] = lbl_text

        self.doc_key = doc_key if doc_key is not None else _get_doc_key(doc)
        self.selected_options = None
        self.combos = {}
        self._is_updating_combo = False

        pad_x = 18
        row_h = 40
        top_offset = 48
        btn_y = top_offset + len(TAG_ROWS) * row_h + 18
        btn_h = 34
        client_w = 570
        client_h = btn_y + btn_h + 26

        self.ClientSize = Size(client_w, client_h)
        self.StartPosition = FormStartPosition.CenterScreen
        self.FormBorderStyle = FormBorderStyle.FixedDialog
        self.MaximizeBox = False
        self.MinimizeBox = False

        n_host = sum(1 for it in room_items if not it.is_linked)
        n_link = sum(1 for it in room_items if it.is_linked)
        if n_host > 0 and n_link > 0:
            summary = u"Đã chọn {0} Room ({1} Host, {2} Link). Chọn hoặc nhập tên Type tag:".format(
                len(room_items), n_host, n_link
            )
        elif n_link > 0:
            summary = u"Đã chọn {0} Linked Room. Chọn hoặc nhập tên Type tag (None để bỏ qua):".format(n_link)
        else:
            summary = u"Đã chọn {0} Room. Chọn hoặc nhập tên Type tag (None để bỏ qua):".format(n_host)

        lbl_info = Label()
        lbl_info.Text = summary
        lbl_info.Location = Point(pad_x, 14)
        lbl_info.Size = Size(client_w - 2 * pad_x, 24)
        lbl_info.Font = Font(lbl_info.Font, FontStyle.Bold)
        self.Controls.Add(lbl_info)

        saved_map, from_same_doc = load_saved_choices(self.doc_key)
        combo_w = 396
        dropdown_w = self._compute_dropdown_width(combo_w)

        for idx, row_name in enumerate(TAG_ROWS):
            y = top_offset + idx * row_h

            lbl = Label()
            lbl.Text = row_name
            lbl.Location = Point(pad_x, y + 6)
            lbl.Size = Size(132, 24)
            self.Controls.Add(lbl)

            cmb = ComboBox()
            cmb.DropDownStyle = ComboBoxStyle.DropDown
            cmb.AutoCompleteMode = AutoCompleteMode.None
            cmb.IntegralHeight = False
            cmb.MaxDropDownItems = 14
            cmb.Location = Point(156, y + 2)
            cmb.Size = Size(combo_w, 28)
            cmb.DropDownWidth = dropdown_w

            initial_label = self._resolve_saved_entry(saved_map.get(row_name), from_same_doc)
            self._populate_combo(cmb, self.tag_labels, select_label=initial_label)

            cmb.TextUpdate += self._on_combo_text_update
            cmb.DropDown += self._on_combo_dropdown
            cmb.DropDownClosed += self._on_combo_dropdown_closed
            cmb.KeyDown += self._on_combo_key_down
            cmb.Leave += self._on_combo_leave
            cmb.Enter += self._on_combo_enter

            self.Controls.Add(cmb)
            self.combos[row_name] = cmb

        btn_reset = Button()
        btn_reset.Text = u"Đặt lại None"
        btn_reset.Location = Point(pad_x, btn_y)
        btn_reset.Size = Size(115, btn_h)
        btn_reset.Click += self._on_reset
        self.Controls.Add(btn_reset)

        btn_ok = Button()
        btn_ok.Text = u"Tag Room"
        btn_ok.Location = Point(client_w - pad_x - 102 - 10 - 104, btn_y)
        btn_ok.Size = Size(104, btn_h)
        btn_ok.Click += self._on_ok
        self.Controls.Add(btn_ok)

        btn_cancel = Button()
        btn_cancel.Text = u"Hủy"
        btn_cancel.Location = Point(client_w - pad_x - 102, btn_y)
        btn_cancel.Size = Size(102, btn_h)
        btn_cancel.DialogResult = DialogResult.Cancel
        self.Controls.Add(btn_cancel)

        self._btn_ok = btn_ok
        self._btn_cancel = btn_cancel
        self.AcceptButton = btn_ok
        self.CancelButton = btn_cancel

    def _compute_dropdown_width(self, min_w):
        max_w = min_w
        try:
            for lbl_text in self.tag_labels:
                sz = TextRenderer.MeasureText(lbl_text, self.Font)
                if sz.Width + 32 > max_w:
                    max_w = sz.Width + 32
        except Exception:
            for lbl_text in self.tag_labels:
                est = len(lbl_text) * 7 + 36
                if est > max_w:
                    max_w = est
        return min(max(max_w, min_w), 680)

    def _resolve_saved_entry(self, entry, from_same_doc):
        if entry is None:
            return u"None"
        saved_lbl = u"None"
        saved_id = -1
        if isinstance(entry, dict):
            saved_lbl = _to_text(entry.get("label", u"None")).strip() or u"None"
            try:
                saved_id = int(entry.get("id", -1))
            except Exception:
                saved_id = -1
        else:
            saved_lbl = _to_text(entry).strip() or u"None"

        if saved_lbl.lower() == u"none":
            return u"None"
        if saved_lbl in self.label_to_id:
            return saved_lbl
        if from_same_doc and saved_id in self.id_to_label:
            return self.id_to_label[saved_id]
        ci = self.lower_to_label.get(saved_lbl.lower())
        if ci is not None:
            return ci
        return u"None"

    def _filter_labels(self, query):
        q_raw = _to_text(query).strip()
        if not q_raw:
            return list(self.tag_labels)
        q_norm = _normalize_search_text(q_raw)
        tokens = [t for t in q_norm.split() if t]
        if not tokens:
            return list(self.tag_labels)

        scored = []
        for idx, lbl in enumerate(self.tag_labels):
            lbl_norm = self.norm_cache.get(lbl, _normalize_search_text(lbl))
            if not all(tok in lbl_norm for tok in tokens):
                continue

            if lbl_norm == q_norm:
                rank = 0
            elif lbl_norm.startswith(q_norm):
                rank = 1
            else:
                # Ưu tiên khớp ngay phần tên Type sau dấu ':'
                after_colon = lbl_norm.split(u":", 1)[1].strip() if u":" in lbl_norm else lbl_norm
                if after_colon.startswith(q_norm):
                    rank = 2
                else:
                    rank = 3
            scored.append((rank, idx, lbl))

        scored.sort(key=lambda x: (x[0], x[1]))
        return [x[2] for x in scored]

    def _populate_combo(self, cmb, items, select_label=None):
        self._is_updating_combo = True
        try:
            cmb.BeginUpdate()
            cmb.Items.Clear()
            sel_idx = -1
            for i, lbl_text in enumerate(items):
                cmb.Items.Add(lbl_text)
                if select_label is not None and lbl_text == select_label:
                    sel_idx = i
            cmb.EndUpdate()
            if sel_idx >= 0:
                cmb.SelectedIndex = sel_idx
                cmb.Text = select_label
            elif select_label is None:
                cmb.SelectedIndex = -1
        finally:
            self._is_updating_combo = False

    def _on_combo_enter(self, sender, args):
        if _to_text(sender.Text).strip().lower() == u"none":
            try:
                sender.SelectAll()
            except Exception:
                pass

    def _on_combo_text_update(self, sender, args):
        if self._is_updating_combo:
            return
        typed = _to_text(sender.Text)
        sel_start = sender.SelectionStart
        matches = self._filter_labels(typed)

        self._is_updating_combo = True
        try:
            if not matches and sender.DroppedDown:
                sender.DroppedDown = False

            sender.BeginUpdate()
            sender.Items.Clear()
            for item in matches:
                sender.Items.Add(item)
            sender.EndUpdate()
            sender.SelectedIndex = -1

            if typed.strip() and matches and sender.Focused:
                if not sender.DroppedDown:
                    self.AcceptButton = None
                    self.CancelButton = None
                    sender.DroppedDown = True
                Cursor.Current = Cursors.Default

            sender.Text = typed
            pos = min(max(sel_start, 0), len(typed))
            sender.SelectionStart = pos
            sender.SelectionLength = 0
        finally:
            self._is_updating_combo = False

    def _on_combo_dropdown(self, sender, args):
        self.AcceptButton = None
        self.CancelButton = None
        if self._is_updating_combo:
            return
        cur_text = _to_text(sender.Text).strip()
        # Nếu đang hiển thị đầy đủ một label hợp lệ (hoặc rỗng) mà danh sách trước đó đã bị lọc, nạp lại toàn bộ
        if sender.Items.Count < len(self.tag_labels):
            exact = self.lower_to_label.get(cur_text.lower())
            if cur_text == u"" or exact is not None:
                self._populate_combo(sender, self.tag_labels, select_label=(exact or u"None"))

    def _on_combo_dropdown_closed(self, sender, args):
        self.AcceptButton = self._btn_ok
        self.CancelButton = self._btn_cancel

    def _commit_combo_from_dropdown(self, cmb):
        chosen = None
        if cmb.SelectedIndex >= 0 and cmb.SelectedItem is not None:
            chosen = _to_text(cmb.SelectedItem)
        elif cmb.Items.Count > 0:
            chosen = _to_text(cmb.Items[0])

        if cmb.DroppedDown:
            cmb.DroppedDown = False
        self.AcceptButton = self._btn_ok
        self.CancelButton = self._btn_cancel

        if chosen and chosen in self.label_to_id:
            self._populate_combo(cmb, self.tag_labels, select_label=chosen)
            cmb.SelectionStart = len(chosen)
            cmb.SelectionLength = 0

    def _on_combo_key_down(self, sender, args):
        if sender.DroppedDown:
            if args.KeyCode == Keys.Enter:
                self._commit_combo_from_dropdown(sender)
                args.Handled = True
                args.SuppressKeyPress = True
            elif args.KeyCode == Keys.Escape:
                sender.DroppedDown = False
                self.AcceptButton = self._btn_ok
                self.CancelButton = self._btn_cancel
                args.Handled = True
                args.SuppressKeyPress = True

    def _resolve_combo_text(self, cmb):
        raw_text = _to_text(cmb.Text).strip()
        if not raw_text or raw_text.lower() == u"none":
            return u"None", "ok"
        if raw_text in self.label_to_id:
            return raw_text, "ok"
        ci = self.lower_to_label.get(raw_text.lower())
        if ci is not None:
            return ci, "ok"

        matches = self._filter_labels(raw_text)
        non_none = [m for m in matches if m != u"None"]
        if len(non_none) == 1:
            return non_none[0], "ok"
        if len(matches) == 1:
            return matches[0], "ok"
        if len(matches) > 1:
            return matches, "ambiguous"
        return None, "not_found"

    def _on_combo_leave(self, sender, args):
        if self._is_updating_combo:
            return
        resolved, status = self._resolve_combo_text(sender)
        if status == "ok":
            self._populate_combo(sender, self.tag_labels, select_label=resolved)

    def _on_reset(self, sender, args):
        for cmb in self.combos.values():
            self._populate_combo(cmb, self.tag_labels, select_label=u"None")

    def _on_ok(self, sender, args):
        result = {}
        to_save = {}
        for row_name in TAG_ROWS:
            cmb = self.combos[row_name]
            resolved, status = self._resolve_combo_text(cmb)
            if status == "not_found":
                MessageBox.Show(
                    self,
                    u"Không tìm thấy Room Tag nào khớp với '{0}' ở mục '{1}'.\nVui lòng chọn lại từ danh sách hoặc để trống / None.".format(
                        _to_text(cmb.Text).strip(), row_name
                    ),
                    u"Tùy chọn Tag Room",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning,
                )
                cmb.Focus()
                cmb.SelectAll()
                return
            if status == "ambiguous":
                typed_before = _to_text(cmb.Text).strip()
                MessageBox.Show(
                    self,
                    u"Từ khóa '{0}' ở mục '{1}' đang khớp với nhiều Room Tag ({2} kết quả).\nVui lòng chọn chính xác 1 loại tag từ danh sách.".format(
                        typed_before, row_name, len(resolved)
                    ),
                    u"Tùy chọn Tag Room",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Information,
                )
                self._populate_combo(cmb, resolved, select_label=None)
                cmb.Focus()
                self._is_updating_combo = True
                try:
                    self.AcceptButton = None
                    self.CancelButton = None
                    cmb.DroppedDown = True
                    cmb.Text = typed_before
                    cmb.SelectionStart = len(typed_before)
                    cmb.SelectionLength = 0
                finally:
                    self._is_updating_combo = False
                return

            self._populate_combo(cmb, self.tag_labels, select_label=resolved)
            eid = self.label_to_id.get(resolved, ElementId.InvalidElementId)
            to_save[row_name] = {
                "label": resolved,
                "id": get_id_val(eid) if not is_invalid_id(eid) else -1,
            }
            if not is_invalid_id(eid):
                result[row_name] = eid

        save_choices(to_save, doc_key=self.doc_key)
        self.selected_options = result
        self.DialogResult = DialogResult.OK
        self.Close()


def get_room_tag_types(document):
    collector = (
        FilteredElementCollector(document)
        .OfClass(FamilySymbol)
        .OfCategory(BuiltInCategory.OST_RoomTags)
    )
    labels = ["None"]
    label_to_id = {"None": ElementId.InvalidElementId}
    entries = []

    for sym in collector:
        try:
            fam_name = sym.Family.Name if sym.Family else ""
            p = sym.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            type_name = p.AsString() if (p and p.AsString()) else sym.Name
            base_label = u"{0} : {1}".format(fam_name, type_name) if fam_name else type_name

            label = base_label
            idx_dup = 2
            while label in label_to_id:
                label = u"{0} ({1})".format(base_label, idx_dup)
                idx_dup += 1

            entries.append((label.lower(), label, sym.Id))
        except Exception:
            pass

    entries.sort(key=lambda x: x[0])
    for _, label, eid in entries:
        labels.append(label)
        label_to_id[label] = eid

    return labels, label_to_id


# ============================================================================
# THU THẬP & CHỌN ROOM (HOST + LINK)
# ============================================================================
def _is_placed_room(elem):
    if elem is None or elem.Category is None:
        return False
    if get_id_val(elem.Category.Id) != int(BuiltInCategory.OST_Rooms):
        return False
    try:
        if elem.Area <= 1e-6:
            return False
    except Exception:
        pass
    loc = elem.Location
    return isinstance(loc, LocationPoint) and loc.Point is not None


def get_preselected_room_items():
    items = []
    seen = set()

    # 1. Các Room thuộc file Link được chọn trước (Tab + Click)
    try:
        for ref in uidoc.Selection.GetReferences():
            if ref is None or is_invalid_id(ref.LinkedElementId):
                continue
            li = doc.GetElement(ref.ElementId)
            if not isinstance(li, RevitLinkInstance):
                continue
            ldoc = li.GetLinkDocument()
            if ldoc is None:
                continue
            rm = ldoc.GetElement(ref.LinkedElementId)
            if _is_placed_room(rm):
                it = RoomItem(rm, li)
                if it.unique_key not in seen:
                    seen.add(it.unique_key)
                    items.append(it)
    except Exception:
        pass

    # 2. Các Room thuộc file Host được chọn trước
    try:
        for eid in uidoc.Selection.GetElementIds():
            elem = doc.GetElement(eid)
            if _is_placed_room(elem):
                it = RoomItem(elem, None)
                if it.unique_key not in seen:
                    seen.add(it.unique_key)
                    items.append(it)
    except Exception:
        pass

    return items


def find_rooms_in_active_view(vframe):
    """Tìm các Room (Host & Link) giao với mặt phẳng cắt và ít nhất 1 vùng Crop của View hiện tại."""
    host_items = []
    link_items = []
    w_tol = 0.25

    def _overlaps_any_crop(uv_r):
        if vframe.cb_rect is not None and rect_overlap(uv_r, vframe.cb_rect):
            return True
        if vframe.crop_regions:
            return any(rect_overlap(uv_r, reg["rect"]) for reg in vframe.crop_regions)
        if vframe.crop_rect is not None:
            return rect_overlap(uv_r, vframe.crop_rect)
        return True

    def _overlaps_view_depth(w_sp):
        if w_sp[0] - w_tol <= vframe.w_cut <= w_sp[1] + w_tol:
            return True
        if vframe.depth_range is not None:
            return not (w_sp[1] < vframe.depth_range[0] - w_tol or w_sp[0] > vframe.depth_range[1] + w_tol)
        return False

    # Host rooms
    for rm in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_Rooms).WhereElementIsNotElementType():
        if not _is_placed_room(rm):
            continue
        uv_r, w_sp = vframe.bb_to_uv_w(rm.get_BoundingBox(None))
        if uv_r is None:
            continue
        if not _overlaps_view_depth(w_sp):
            continue
        if not _overlaps_any_crop(uv_r):
            continue
        host_items.append(RoomItem(rm, None))

    # Linked rooms trong các RevitLinkInstance đang hiển thị ở View
    for li in FilteredElementCollector(doc, vframe.view.Id).OfClass(RevitLinkInstance):
        try:
            ldoc = li.GetLinkDocument()
            if ldoc is None:
                continue
            tr = li.GetTotalTransform()
            for rm in FilteredElementCollector(ldoc).OfCategory(BuiltInCategory.OST_Rooms).WhereElementIsNotElementType():
                if not _is_placed_room(rm):
                    continue
                uv_r, w_sp = vframe.bb_to_uv_w(rm.get_BoundingBox(None), tr)
                if uv_r is None:
                    continue
                if not _overlaps_view_depth(w_sp):
                    continue
                if not _overlaps_any_crop(uv_r):
                    continue
                link_items.append(RoomItem(rm, li))
        except Exception:
            pass

    return host_items, link_items


def pick_host_rooms():
    items = []
    seen = set()
    refs = uidoc.Selection.PickObjects(
        ObjectType.Element,
        HostRoomSelectionFilter(),
        u"Quét hoặc click chọn Room trong file Host (Ctrl: thêm, Shift: bỏ), sau đó bấm Finish"
    )
    for r in refs:
        if r is None or is_invalid_id(r.ElementId):
            continue
        rm = doc.GetElement(r.ElementId)
        if _is_placed_room(rm):
            it = RoomItem(rm, None)
            if it.unique_key not in seen:
                seen.add(it.unique_key)
                items.append(it)
    return items


def pick_linked_rooms():
    items = []
    seen = set()
    refs = uidoc.Selection.PickObjects(
        ObjectType.LinkedElement,
        LinkedRoomSelectionFilter(),
        u"Click chọn từng Room thuộc file Revit Link (Ctrl: thêm, Shift: bỏ), sau đó bấm Finish"
    )
    for r in refs:
        if r is None or is_invalid_id(r.LinkedElementId):
            continue
        li = doc.GetElement(r.ElementId)
        if not isinstance(li, RevitLinkInstance):
            continue
        ldoc = li.GetLinkDocument()
        if ldoc is None:
            continue
        rm = ldoc.GetElement(r.LinkedElementId)
        if _is_placed_room(rm):
            it = RoomItem(rm, li)
            if it.unique_key not in seen:
                seen.add(it.unique_key)
                items.append(it)
    return items


def select_target_rooms(vframe):
    # Nếu người dùng đã chọn sẵn Room (Host và/hoặc Link) trước khi bấm nút thì dùng ngay
    pre = get_preselected_room_items()
    if pre:
        return pre

    host_in_view, link_in_view = find_rooms_in_active_view(vframe)
    has_host = len(host_in_view) > 0
    has_link = len(link_in_view) > 0

    if not has_host and not has_link:
        # Fallback kiểm tra toàn bộ dự án nếu Room chưa hiện vùng cắt
        has_host = any(
            _is_placed_room(r)
            for r in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_Rooms).WhereElementIsNotElementType()
        )
        for li in FilteredElementCollector(doc).OfClass(RevitLinkInstance):
            ldoc = li.GetLinkDocument()
            if ldoc is not None and any(
                _is_placed_room(r)
                for r in FilteredElementCollector(ldoc).OfCategory(BuiltInCategory.OST_Rooms).WhereElementIsNotElementType()
            ):
                has_link = True
                break

    try:
        if has_host and not has_link:
            return pick_host_rooms()
        if has_link and not has_host:
            return pick_linked_rooms()

        src_dlg = RoomSourceDialog(len(host_in_view), len(link_in_view))
        if src_dlg.ShowDialog() != DialogResult.OK or not src_dlg.choice:
            return []

        if src_dlg.choice == "all_crop":
            merged = []
            seen = set()
            for it in host_in_view + link_in_view:
                if it.unique_key not in seen:
                    seen.add(it.unique_key)
                    merged.append(it)
            return merged
        if src_dlg.choice == "pick_host":
            return pick_host_rooms()
        if src_dlg.choice == "pick_link":
            return pick_linked_rooms()
        if src_dlg.choice == "pick_both":
            combined = []
            seen = set()
            try:
                for it in pick_host_rooms():
                    if it.unique_key not in seen:
                        seen.add(it.unique_key)
                        combined.append(it)
            except OperationCanceledException:
                pass
            try:
                for it in pick_linked_rooms():
                    if it.unique_key not in seen:
                        seen.add(it.unique_key)
                        combined.append(it)
            except OperationCanceledException:
                pass
            return combined
    except OperationCanceledException:
        return []

    return []


# ============================================================================
# TẠO, ĐO BBOX THẬT & CẤU HÌNH LEADER CHO ROOM TAG (HOST + LINK)
# ============================================================================
class RoomTagWarningSwallower(IFailuresPreprocessor):
    def PreprocessFailures(self, failures_accessor):
        try:
            for fmsg in failures_accessor.GetFailureMessages():
                if fmsg.GetSeverity() == FailureSeverity.Warning:
                    failures_accessor.DeleteWarning(fmsg)
        except Exception:
            pass
        return FailureProcessingResult.Continue


def create_initial_room_tag(vframe, room_item, tag_type_id, anchor_uv, w_room):
    pt_init = vframe.from_uvw(anchor_uv[0], anchor_uv[1], w_room)
    uv_candidates = [
        vframe.to_new_room_tag_uv(pt_init),
        UV(pt_init.X, pt_init.Y),
        UV(0.0, 0.0),
    ]
    tag = None
    for uv_try in uv_candidates:
        try:
            tag = doc.Create.NewRoomTag(room_item.link_elem_id, uv_try, vframe.view.Id)
            if tag is not None:
                break
        except Exception:
            tag = None

    if tag is None:
        return None

    try:
        if not is_invalid_id(tag_type_id):
            tag.ChangeTypeId(tag_type_id)
    except Exception:
        pass

    try:
        tag.HasLeader = False
    except Exception:
        pass

    move_tag_head_to_uv(tag, vframe, anchor_uv)
    return tag


def move_tag_head_to_uv(tag, vframe, head_uv):
    if tag is None:
        return
    try:
        cur_head = tag.TagHeadPosition
        w_tag = vframe.to_w(cur_head)
        desired = vframe.from_uvw(head_uv[0], head_uv[1], w_tag)
        try:
            tag.TagHeadPosition = desired
        except Exception:
            delta = desired - cur_head
            if delta.GetLength() > 1e-5:
                ElementTransformUtils.MoveElement(doc, tag.Id, delta)
    except Exception:
        pass


def measure_tag_metrics(tag, vframe):
    """Đo kích thước thật của nhãn Room Tag (khi HasLeader=False) quanh TagHeadPosition."""
    default_half_w = vframe.paper_mm(6.0)
    default_half_h = vframe.paper_mm(1.5)
    fallback = {
        "left": default_half_w,
        "right": default_half_w,
        "bot": default_half_h,
        "top": default_half_h,
        "dv_center": 0.0,
    }
    if tag is None:
        return fallback

    try:
        bb = tag.get_BoundingBox(vframe.view)
        uv_rect, _ = vframe.bb_to_uv_w(bb)
        if uv_rect is None:
            return fallback
        hu, hv = vframe.to_uv(tag.TagHeadPosition)
        bb_w = uv_rect[2] - uv_rect[0]
        bb_h = uv_rect[3] - uv_rect[1]
        max_w = vframe.paper_mm(70.0)
        max_h = vframe.paper_mm(25.0)
        if bb_w <= 1e-4 or bb_h <= 1e-4 or bb_w > max_w or bb_h > max_h:
            return fallback

        # Chống lệch tọa độ BoundingBox ở Split Crop Region nếu TagHeadPosition không nằm trong uv_rect
        if not (uv_rect[0] - vframe.paper_mm(2.0) <= hu <= uv_rect[2] + vframe.paper_mm(2.0)):
            half_w = max(0.5 * bb_w, vframe.paper_mm(1.5))
            half_h = max(0.5 * bb_h, vframe.paper_mm(1.0))
            return {
                "left": half_w,
                "right": half_w,
                "bot": half_h,
                "top": half_h,
                "dv_center": 0.0,
            }

        left = max(hu - uv_rect[0], vframe.paper_mm(1.5))
        right = max(uv_rect[2] - hu, vframe.paper_mm(1.5))
        bot = max(hv - uv_rect[1], vframe.paper_mm(1.0))
        top = max(uv_rect[3] - hv, vframe.paper_mm(1.0))
        dv_center = 0.5 * (uv_rect[1] + uv_rect[3]) - hv
        return {
            "left": left,
            "right": right,
            "bot": bot,
            "top": top,
            "dv_center": dv_center,
        }
    except Exception:
        return fallback


def prepare_tag_head_and_leader_state(tag, vframe, head_uv, use_leader):
    """Pha 2: Bật/tắt HasLeader và đặt TagHeadPosition trước khi Regenerate."""
    if tag is None:
        return
    try:
        tag.HasLeader = bool(use_leader)
    except Exception:
        pass
    move_tag_head_to_uv(tag, vframe, head_uv)


def _build_leader_w_candidates(tag, vframe, room_item, rsec):
    """Tổng hợp các chiều sâu W hợp lệ dọc trục N để đặt LeaderEnd chuẩn xác cho cả Host lẫn Link."""
    raw_ws = [rsec["w_room"]]
    try:
        raw_ws.append(vframe.to_w(tag.LeaderEnd))
    except Exception:
        pass
    raw_ws.append(vframe.w_cut)
    try:
        raw_ws.append(vframe.to_w(tag.TagHeadPosition))
    except Exception:
        pass
    base_pt = room_item.get_base_point_host()
    if base_pt is not None:
        raw_ws.append(vframe.to_w(base_pt))

    w_span = rsec.get("w_span")
    if w_span is not None and w_span[1] > w_span[0] + 1e-4:
        w0, w1 = w_span
        for frac in (0.5, 0.25, 0.75, 0.1, 0.9, 0.02, 0.98):
            raw_ws.append(w0 + (w1 - w0) * frac)

    dedup = []
    for wv in raw_ws:
        if not any(abs(wv - old) < 1e-4 for old in dedup):
            dedup.append(wv)
    return dedup


def apply_leader_geometry(tag, vframe, room_item, rsec, row_name, end_uv, elbow_uv):
    """Pha 3: Đặt LeaderEnd (ưu tiên w_room + quét mọi W hợp lệ) và LeaderElbow."""
    if tag is None:
        return

    w_tag = vframe.to_w(tag.TagHeadPosition)
    w_cands = _build_leader_w_candidates(tag, vframe, room_item, rsec)
    w_used = w_tag
    end_ok = False
    last_err = None

    if end_uv is not None:
        eu, ev = end_uv
        iu, iv = rsec["anchor_uv"]
        fracs = (0.0, 0.015, 0.03, 0.06, 0.12, 0.25, 0.50, 0.80, 1.0)

        # Lượt 1: ưu tiên các tọa độ (cu, cv, w) đã thỏa room.IsPointInRoom
        for frac in fracs:
            if end_ok:
                break
            cu = eu + (iu - eu) * frac
            cv = ev + (iv - ev) * frac
            for w_try in w_cands:
                pt_end = vframe.from_uvw(cu, cv, w_try)
                if not room_item.is_point_in_room(pt_end):
                    continue
                try:
                    tag.LeaderEnd = pt_end
                    actual_u, actual_v = vframe.to_uv(tag.LeaderEnd)
                    if math.hypot(actual_u - cu, actual_v - cv) < 0.5:
                        w_used = w_try
                        end_ok = True
                        break
                except Exception as ex:
                    last_err = ex

        # Lượt 2: nếu IsPointInRoom lệch nhẹ (Linked transform / biên phức tạp), thử gán trực tiếp qua w_cands
        if not end_ok:
            for frac in fracs:
                if end_ok:
                    break
                cu = eu + (iu - eu) * frac
                cv = ev + (iv - ev) * frac
                for w_try in w_cands:
                    pt_end = vframe.from_uvw(cu, cv, w_try)
                    try:
                        tag.LeaderEnd = pt_end
                        actual_u, actual_v = vframe.to_uv(tag.LeaderEnd)
                        if math.hypot(actual_u - cu, actual_v - cv) < 0.5:
                            w_used = w_try
                            end_ok = True
                            break
                    except Exception as ex:
                        last_err = ex

        if not end_ok:
            dbg(
                u"WARN LeaderEnd fail room={0} row={1} end=({2:.3f},{3:.3f}) w_room={4:.3f} w_tag={5:.3f} err={6}".format(
                    room_item.unique_key, row_name, eu, ev, rsec["w_room"], w_tag, last_err
                )
            )

    if elbow_uv is not None:
        for w_elb in (w_tag, w_used, rsec["w_room"]):
            try:
                tag.LeaderElbow = vframe.from_uvw(elbow_uv[0], elbow_uv[1], w_elb)
                break
            except Exception:
                continue


def clamp_tag_inside_crop_postcheck(tag, vframe, r_rect, use_leader, elbow_uv, m=None):
    """Kiểm tra hậu kỳ vị trí tag theo đúng Crop Region của nó và kéo gọn vào trong nếu bị tràn mép."""
    if tag is None or r_rect is None:
        return
    try:
        hu, hv = vframe.to_uv(tag.TagHeadPosition)
        cu0, cv0, cu1, cv1 = r_rect
        pad = vframe.paper_mm(0.8)
        left_e = m["left"] if m else 0.0
        right_e = m["right"] if m else 0.0
        bot_e = m["bot"] if m else 0.0
        top_e = m["top"] if m else 0.0

        nhu = clamp(hu, cu0 + pad + left_e, cu1 - pad - right_e)
        nhv = clamp(hv, cv0 + pad + bot_e, cv1 - pad - top_e)
        if abs(nhu - hu) > 1e-4 or abs(nhv - hv) > 1e-4:
            move_tag_head_to_uv(tag, vframe, (nhu, nhv))

        if use_leader and elbow_uv is not None:
            w_tag = vframe.to_w(tag.TagHeadPosition)
            elu = clamp(elbow_uv[0], cu0 + pad, cu1 - pad)
            elv = clamp(elbow_uv[1] + (nhv - hv), cv0 + pad, cv1 - pad)
            tag.LeaderElbow = vframe.from_uvw(elu, elv, w_tag)
    except Exception:
        pass


def tag_selected_rooms(vframe, room_items, selected_options):
    if not selected_options or not room_items:
        return

    del _DEBUG_LINES[:]
    vframe.calibrate_split_regions(room_items)
    dbg(
        u"Start view={0} scale={1} crop_regions={2} rooms={3}".format(
            vframe.view.Name, vframe.scale, len(vframe.crop_regions), len(room_items)
        )
    )

    scene_cache = SceneModelCache(vframe)
    room_contexts = []
    for r_item in room_items:
        rsecs = extract_visible_room_sections(r_item, vframe)
        dbg(u"Room {0} linked={1} -> {2} visible section(s)".format(r_item.unique_key, r_item.is_linked, len(rsecs)))
        for rsec in rsecs:
            targets = detect_room_targets(r_item, rsec, vframe, scene_cache)
            room_contexts.append((r_item, rsec, targets))

    if not room_contexts:
        flush_debug_log()
        return

    with Transaction(doc, "Tag Selected Rooms") as t:
        t.Start()
        fail_opt = t.GetFailureHandlingOptions()
        fail_opt.SetFailuresPreprocessor(RoomTagWarningSwallower())
        t.SetFailureHandlingOptions(fail_opt)

        for _, sym_id in selected_options.items():
            sym = doc.GetElement(sym_id)
            if isinstance(sym, FamilySymbol) and not sym.IsActive:
                sym.Activate()

        # Bước 1: Tạo nháp các Room Tag (HasLeader=False) tại điểm neo hợp lệ để đo kích thước chữ thật
        created_per_section = []
        for r_item, rsec, targets in room_contexts:
            row_tags = {}
            for row_name in TAG_ROWS:
                if row_name not in selected_options:
                    continue
                sym_id = selected_options[row_name]
                tag = create_initial_room_tag(
                    vframe, r_item, sym_id, rsec["anchor_uv"], rsec["w_room"]
                )
                if tag is not None:
                    row_tags[row_name] = tag
            if row_tags:
                created_per_section.append((r_item, rsec, targets, row_tags))

        doc.Regenerate()

        # Bước 2: Đo kích thước thật từng Tag, tính bố cục, bật HasLeader & đặt TagHeadPosition
        leader_jobs = []
        post_items = []
        for r_item, rsec, targets, row_tags in created_per_section:
            metrics = {}
            for row_name, tag in row_tags.items():
                metrics[row_name] = measure_tag_metrics(tag, vframe)

            placements = compute_room_tag_layout(
                row_tags.keys(), r_item, rsec, targets, metrics, vframe
            )

            for row_name, tag in row_tags.items():
                if row_name not in placements:
                    continue
                head_uv, use_leader, end_uv, elbow_uv = placements[row_name]
                if row_name == u"Tên phòng":
                    use_leader = False
                    end_uv = None
                    elbow_uv = None
                else:
                    use_leader = True

                prepare_tag_head_and_leader_state(tag, vframe, head_uv, use_leader)
                if use_leader:
                    leader_jobs.append((tag, r_item, rsec, row_name, end_uv, elbow_uv))
                post_items.append((tag, rsec["crop_rect"], use_leader, elbow_uv, metrics.get(row_name)))

        doc.Regenerate()

        # Bước 3: Gán LeaderEnd (với w_room + đa chiều sâu W) và LeaderElbow sau khi leader đã khởi tạo
        for tag, r_item, rsec, row_name, end_uv, elbow_uv in leader_jobs:
            apply_leader_geometry(tag, vframe, r_item, rsec, row_name, end_uv, elbow_uv)

        doc.Regenerate()

        # Bước 4: Kiểm tra hậu kỳ giữ gọn trong đúng Split Crop Region của từng Tag
        for tag, r_rect, use_leader, elbow_uv, m in post_items:
            clamp_tag_inside_crop_postcheck(tag, vframe, r_rect, use_leader, elbow_uv, m)

        t.Commit()

    flush_debug_log()


# ============================================================================
# HÀM CHÍNH
# ============================================================================
def main():
    if not isinstance(view, (ViewPlan, ViewSection)):
        raise Exception(u"Vui lòng mở Mặt cắt (Section), Mặt đứng (Elevation) hoặc Mặt bằng (Plan) trước khi chạy tool.")

    tag_labels, label_to_id = get_room_tag_types(doc)
    if len(tag_labels) <= 1:
        raise Exception(u"Dự án hiện tại chưa có Room Tag Family/Type nào.")

    vframe = ViewFrame(view)
    room_items = select_target_rooms(vframe)
    if not room_items:
        return

    dlg = RoomTagOptionForm(room_items, tag_labels, label_to_id)
    if dlg.ShowDialog() == DialogResult.OK and dlg.selected_options:
        tag_selected_rooms(vframe, room_items, dlg.selected_options)


if __name__ == "__main__":
    main()
