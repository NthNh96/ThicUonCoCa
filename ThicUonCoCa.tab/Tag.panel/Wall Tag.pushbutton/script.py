# -*- coding: utf-8 -*-
"""Wall Tag tool for Revit Link walls (Modeless WPF + ExternalEvent)."""
from __future__ import division, print_function

__persistentengine__ = True

import ctypes
import io
import json
import os
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

_SINGLETON_ATTR = "_THICUONCOCA_WALLTAG_ACTIVE_WIN"

import clr
clr.AddReference("System")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Diagnostics import Process
from System.IO import File as NetFile
from System.Text import Encoding as NetEncoding
from System.Windows import MessageBox, MessageBoxButton, MessageBoxImage
from System.Windows.Interop import WindowInteropHelper

from Autodesk.Revit.DB import (
    BuiltInCategory,
    BuiltInParameter,
    FilteredElementCollector,
    Plane,
    RevitLinkInstance,
    SketchPlane,
    Transaction,
    ViewPlan,
    XYZ,
)
from Autodesk.Revit.DB.Architecture import Room, RoomTag
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI import ExternalEvent, IExternalEventHandler
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectSnapTypes, ObjectType

from pyrevit import forms, revit

# Reload engine cleanly if no modeless window is currently open
if getattr(sys, _SINGLETON_ATTR, None) is None and "wall_tag_engine" in sys.modules:
    try:
        del sys.modules["wall_tag_engine"]
    except Exception:
        pass

from wall_tag_engine import (
    LinkRoomBoundarySolver,
    ORIENT_AUTO,
    ORIENT_HORIZONTAL,
    TagWarningSwallower,
    ViewPlanContext,
    collect_existing_linked_wall_tags,
    collect_visible_linked_walls,
    find_nearest_linked_wall_for_click,
    get_id_val,
    get_linked_room_xy_bbox,
    get_loaded_links_in_view,
    is_invalid_id,
    is_target_already_tagged,
    mm_to_feet,
    place_wall_tags_batch,
    to_unicode,
)


# ============================================================================
# CONFIG PERSISTENCE (PER PROJECT + GLOBAL LAST)
# ============================================================================
def _get_config_path():
    base_dir = os.environ.get("APPDATA") or os.path.expanduser("~") or tempfile.gettempdir()
    cfg_dir = os.path.join(base_dir, "ThicUonCoCa")
    try:
        if not os.path.exists(cfg_dir):
            os.makedirs(cfg_dir)
        return os.path.join(cfg_dir, "WallTag_Config.json")
    except Exception:
        return os.path.join(tempfile.gettempdir(), "ThicUonCoCa_WallTag_Config.json")


CONFIG_PATH = _get_config_path()

DEFAULT_CONFIG = {
    "ext_tag_label": u"",
    "ext_tag_id": -1,
    "int_tag_label": u"",
    "int_tag_id": -1,
    "orientation": ORIENT_AUTO,
    "gap_mm": 1.2,
    "min_len_mm": 300.0,
    "skip_existing": True,
    "room_pick_mode": u"link_room",
}


def _get_doc_key(document):
    if document is None:
        return u""
    try:
        p = to_unicode(document.PathName).strip()
        if p:
            return p.lower()
    except Exception:
        pass
    try:
        t = to_unicode(document.Title).strip()
        if t:
            return u"title:" + t.lower()
    except Exception:
        pass
    return u""


def _read_json(path):
    if not path or not os.path.exists(path):
        return None
    try:
        raw = NetFile.ReadAllText(path, NetEncoding.UTF8)
        if raw:
            return json.loads(to_unicode(raw))
    except Exception:
        pass
    try:
        with io.open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_json(path, data):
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
    raw_u = to_unicode(raw)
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


def load_config(doc_key):
    cfg = dict(DEFAULT_CONFIG)
    store = _read_json(CONFIG_PATH)
    if not isinstance(store, dict):
        return cfg

    entry = None
    by_doc = store.get("by_doc")
    if doc_key and isinstance(by_doc, dict) and isinstance(by_doc.get(doc_key), dict):
        entry = by_doc.get(doc_key)
    elif isinstance(store.get("last"), dict):
        entry = store.get("last")

    if entry:
        for k in DEFAULT_CONFIG:
            if k in entry:
                cfg[k] = entry[k]
    return cfg


def save_config(cfg, doc_key):
    store = _read_json(CONFIG_PATH)
    if not isinstance(store, dict) or "last" not in store:
        store = {"last": {}, "by_doc": {}, "doc_order": []}

    clean = {}
    for k, default_v in DEFAULT_CONFIG.items():
        clean[k] = cfg.get(k, default_v)

    store["last"] = clean
    by_doc = store.get("by_doc")
    if not isinstance(by_doc, dict):
        by_doc = {}
    doc_order = store.get("doc_order")
    if not isinstance(doc_order, list):
        doc_order = list(by_doc.keys())

    if doc_key:
        dk = to_unicode(doc_key)
        by_doc[dk] = clean
        if dk in doc_order:
            doc_order.remove(dk)
        doc_order.append(dk)
        while len(doc_order) > 30:
            oldest = doc_order.pop(0)
            if oldest in by_doc:
                del by_doc[oldest]

    store["by_doc"] = by_doc
    store["doc_order"] = doc_order
    _write_json(CONFIG_PATH, store)


def _focus_revit_window():
    """Bring Revit main window to foreground so cursor & ESC respond immediately."""
    try:
        hwnd = Process.GetCurrentProcess().MainWindowHandle
        if hwnd and hwnd.ToInt64() != 0:
            ctypes.windll.user32.SetForegroundWindow(hwnd.ToInt64())
    except Exception:
        pass


def _show_info(msg, is_error=False):
    icon = MessageBoxImage.Error if is_error else MessageBoxImage.Information
    MessageBox.Show(to_unicode(msg), u"Wall Tag (Revit Link)", MessageBoxButton.OK, icon)


# ============================================================================
# WALL TAG TYPES COLLECTION & SMART DEFAULT MATCHING
# ============================================================================
def collect_wall_tag_types(document):
    """Return sorted list of (label, elem_id, family_name, type_name)."""
    items = []
    coll = (
        FilteredElementCollector(document)
        .OfCategory(BuiltInCategory.OST_WallTags)
        .WhereElementIsElementType()
    )
    for sym in coll:
        try:
            fam = to_unicode(getattr(sym, "FamilyName", u"")).strip()
        except Exception:
            fam = u""
        tname = u""
        try:
            p = sym.get_Parameter(BuiltInParameter.SYMBOL_NAME_PARAM)
            if p and p.AsString():
                tname = to_unicode(p.AsString()).strip()
        except Exception:
            pass
        if not tname:
            try:
                tname = to_unicode(sym.Name).strip()
            except Exception:
                tname = u""
        label = u"{} : {}".format(fam, tname) if fam and tname else (fam or tname or u"WallTag {}".format(get_id_val(sym.Id)))
        items.append((label, sym.Id, fam, tname))

    items.sort(key=lambda x: x[0].lower())
    return items


def _find_saved_or_smart_tag_index(tag_items, saved_id, saved_label, side_keywords, prefer_type_name=None):
    if saved_id and int(saved_id) > 0:
        for idx, (_, eid, _, _) in enumerate(tag_items):
            if get_id_val(eid) == int(saved_id):
                return idx
    if saved_label:
        sl = to_unicode(saved_label).strip().lower()
        for idx, (lbl, _, _, _) in enumerate(tag_items):
            if lbl.lower() == sl:
                return idx
    best_idx = None
    best_score = -1
    for idx, (lbl, _, fam, tname) in enumerate(tag_items):
        low = lbl.lower()
        score = 0
        for kw_rank, kw in enumerate(side_keywords):
            if kw in low:
                score += (100 - kw_rank * 10)
                break
        if score <= 0:
            continue
        if prefer_type_name and tname.lower() == prefer_type_name.lower():
            score += 40
        if u"かっこ" in low:
            score += 15
        if score > best_score:
            best_score = score
            best_idx = idx
    if best_idx is not None:
        return best_idx
    return 0 if tag_items else -1


def _resolve_tag_type_id_in_doc(document, label, saved_id):
    """Resolve Wall Tag ElementId safely in the active document (even if user switched projects)."""
    if saved_id is not None and not is_invalid_id(saved_id):
        el = document.GetElement(saved_id)
        if el is not None:
            return el.Id
    items = collect_wall_tag_types(document)
    target_l = to_unicode(label).strip().lower()
    for lbl, eid, _, _ in items:
        if lbl.lower() == target_l:
            return eid
    return None


# ============================================================================
# SELECTION FILTERS FOR LINKED ROOMS & LINKED ROOM TAGS
# ============================================================================
class LinkedRoomSelectionFilter(ISelectionFilter):
    """Allow selecting Rooms inside loaded Revit Link instances."""

    def __init__(self, host_doc):
        self.host_doc = host_doc

    def AllowElement(self, elem):
        return isinstance(elem, RevitLinkInstance)

    def AllowReference(self, reference, position):
        try:
            if reference is None or is_invalid_id(reference.LinkedElementId):
                return False
            li = self.host_doc.GetElement(reference.ElementId)
            if not isinstance(li, RevitLinkInstance):
                return False
            ldoc = li.GetLinkDocument()
            if ldoc is None:
                return False
            lelem = ldoc.GetElement(reference.LinkedElementId)
            if lelem is None or lelem.Category is None:
                return False
            if get_id_val(lelem.Category.Id) != int(BuiltInCategory.OST_Rooms):
                return False
            return float(getattr(lelem, "Area", 0.0)) > 1e-6
        except Exception:
            return False


class LinkedRoomTagSelectionFilter(ISelectionFilter):
    """Allow selecting Host RoomTags that tag a Room inside a Revit Link."""

    def __init__(self, host_doc):
        self.host_doc = host_doc

    def AllowElement(self, elem):
        try:
            if not isinstance(elem, RoomTag):
                return False
            trid = getattr(elem, "TaggedRoomId", None)
            if trid is None:
                return False
            if is_invalid_id(trid.LinkInstanceId) or is_invalid_id(trid.LinkedElementId):
                return False
            li = self.host_doc.GetElement(trid.LinkInstanceId)
            if not isinstance(li, RevitLinkInstance):
                return False
            ldoc = li.GetLinkDocument()
            if ldoc is None:
                return False
            rm = ldoc.GetElement(trid.LinkedElementId)
            return rm is not None and float(getattr(rm, "Area", 0.0)) > 1e-6
        except Exception:
            return False

    def AllowReference(self, reference, position):
        return False


def _resolve_linked_room_from_roomtag(host_doc, rtag):
    try:
        trid = getattr(rtag, "TaggedRoomId", None)
        if trid is None or is_invalid_id(trid.LinkInstanceId) or is_invalid_id(trid.LinkedElementId):
            return None
        li = host_doc.GetElement(trid.LinkInstanceId)
        if not isinstance(li, RevitLinkInstance):
            return None
        ldoc = li.GetLinkDocument()
        if ldoc is None:
            return None
        rm = ldoc.GetElement(trid.LinkedElementId)
        if isinstance(rm, Room) and float(getattr(rm, "Area", 0.0)) > 1e-6:
            return (li, rm)
    except Exception:
        pass
    return None


def collect_preselected_linked_rooms(uidoc, doc):
    """Detect any currently selected Linked Rooms or RoomTags pointing to Linked Rooms."""
    rooms = []
    seen = set()

    def _add(li, rm):
        key = (get_id_val(li.Id), get_id_val(rm.Id))
        if key not in seen:
            seen.add(key)
            rooms.append((li, rm))

    try:
        for eid in uidoc.Selection.GetElementIds():
            el = doc.GetElement(eid)
            if isinstance(el, RoomTag):
                res = _resolve_linked_room_from_roomtag(doc, el)
                if res is not None:
                    _add(res[0], res[1])
    except Exception:
        pass

    try:
        for rf in uidoc.Selection.GetReferences():
            if rf is None or is_invalid_id(rf.LinkedElementId):
                continue
            li = doc.GetElement(rf.ElementId)
            if not isinstance(li, RevitLinkInstance):
                continue
            ldoc = li.GetLinkDocument()
            if ldoc is None:
                continue
            lelem = ldoc.GetElement(rf.LinkedElementId)
            if isinstance(lelem, Room) and float(getattr(lelem, "Area", 0.0)) > 1e-6:
                _add(li, lelem)
    except Exception:
        pass

    return rooms


# ============================================================================
# MODE 1: TAG ALL INTERIOR WALLS IN SELECTED LINKED ROOMS
# ============================================================================
def _pick_linked_rooms(uidoc, doc, pick_mode):
    rooms = []
    seen = set()

    def _add(li, rm):
        key = (get_id_val(li.Id), get_id_val(rm.Id))
        if key not in seen:
            seen.add(key)
            rooms.append((li, rm))

    if pick_mode == u"room_tag":
        prompt = u"Quét hoặc Click chọn các Room Tag (thuộc file Link) rồi nhấn Finish trên Options Bar"
        try:
            refs = uidoc.Selection.PickObjects(
                ObjectType.Element,
                LinkedRoomTagSelectionFilter(doc),
                prompt,
            )
        except OperationCanceledException:
            return []
        for r in refs:
            el = doc.GetElement(r.ElementId)
            res = _resolve_linked_room_from_roomtag(doc, el)
            if res is not None:
                _add(res[0], res[1])
    else:
        prompt = u"Click chọn các Room trong file Revit Link rồi nhấn Finish trên Options Bar (ESC để hủy)"
        try:
            refs = uidoc.Selection.PickObjects(
                ObjectType.LinkedElement,
                LinkedRoomSelectionFilter(doc),
                prompt,
            )
        except OperationCanceledException:
            return []
        for r in refs:
            if is_invalid_id(r.LinkedElementId):
                continue
            li = doc.GetElement(r.ElementId)
            if not isinstance(li, RevitLinkInstance):
                continue
            ldoc = li.GetLinkDocument()
            if ldoc is None:
                continue
            rm = ldoc.GetElement(r.LinkedElementId)
            if isinstance(rm, Room) and float(getattr(rm, "Area", 0.0)) > 1e-6:
                _add(li, rm)

    return rooms


def run_room_mode(uidoc, doc, view_ctx, links, cfg, ext_id, int_id):
    preselected = collect_preselected_linked_rooms(uidoc, doc)
    if preselected:
        selected_rooms = preselected
    else:
        _focus_revit_window()
        selected_rooms = _pick_linked_rooms(uidoc, doc, cfg["room_pick_mode"])

    if not selected_rooms:
        return u"Đã hủy chọn Room."

    pad_ft = mm_to_feet(2500.0)
    r_x0, r_y0, r_x1, r_y1 = 1e18, 1e18, -1e18, -1e18
    link_tf_map = {}
    for li, _, tf, _ in links:
        link_tf_map[get_id_val(li.Id)] = tf

    room_entries = []
    for li, rm in selected_rooms:
        lid = get_id_val(li.Id)
        tf = link_tf_map.get(lid)
        if tf is None:
            try:
                tf = li.GetTotalTransform()
            except Exception:
                tf = li.GetTransform()
        bb = get_linked_room_xy_bbox(rm, tf)
        if bb is not None:
            r_x0 = min(r_x0, bb[0])
            r_y0 = min(r_y0, bb[1])
            r_x1 = max(r_x1, bb[2])
            r_y1 = max(r_y1, bb[3])
        room_entries.append((li, rm, tf))

    search_xy = None
    if r_x1 > r_x0 and r_y1 > r_y0:
        search_xy = (r_x0 - pad_ft, r_y0 - pad_ft, r_x1 + pad_ft, r_y1 + pad_ft)

    solver = LinkRoomBoundarySolver(
        view_ctx,
        links,
        xy_bbox=search_xy,
        skip_curtain=False,
    )

    if not solver.wall_infos:
        _show_info(
            u"Không tìm thấy tường nào trong file Revit Link cắt qua mặt phẳng View hiện hành quanh các Room đã chọn."
        )
        return u"Không tìm thấy tường Link quanh Room đã chọn."

    wall_info_map = dict((wi.key, wi) for wi in solver.wall_infos)
    tagged_sides, existing_uv_rects = collect_existing_linked_wall_tags(doc, view_ctx, wall_info_map)

    min_len_ft = mm_to_feet(cfg["min_len_mm"])
    all_targets = []
    skipped_existing = 0
    failed_rooms = 0

    for _, rm, tf in room_entries:
        room_targets, reg_polys = solver.extract_room_wall_targets(rm, tf, min_len_ft)
        if reg_polys is None:
            failed_rooms += 1
            continue
        for tgt in room_targets:
            if cfg["skip_existing"] and is_target_already_tagged(tgt, tagged_sides):
                skipped_existing += 1
                continue
            all_targets.append(tgt)

    if not all_targets:
        msg = u"Không có mặt tường mới nào cần gắn Wall Tag."
        if skipped_existing > 0:
            msg += u"\n- Đã bỏ qua {} mặt tường vì đã có Wall Tag sẵn trong View.".format(skipped_existing)
        if failed_rooms > 0:
            msg += u"\n- Không xác định được biên khép kín cho {} Room.".format(failed_rooms)
        _show_info(msg)
        return u"Không có mặt tường mới nào cần gắn Tag (bỏ qua: {}).".format(skipped_existing)

    ext_count = sum(1 for t in all_targets if t["is_exterior"])
    int_count = len(all_targets) - ext_count

    created = []
    failed_tags = 0
    t = Transaction(doc, "Wall Tag - Theo Room (Revit Link)")
    t.Start()
    try:
        fail_opt = t.GetFailureHandlingOptions()
        fail_opt.SetFailuresPreprocessor(TagWarningSwallower())
        t.SetFailureHandlingOptions(fail_opt)

        created, failed_tags = place_wall_tags_batch(
            doc=doc,
            view_ctx=view_ctx,
            targets=all_targets,
            ext_tag_type_id=ext_id,
            int_tag_type_id=int_id,
            orientation_mode=cfg["orientation"],
            gap_paper_mm=cfg["gap_mm"],
            has_leader=False,
            placed_uv_rects=list(existing_uv_rects),
        )
        t.Commit()
    except Exception as ex:
        if t.HasStarted():
            t.RollBack()
        _show_info(u"Lỗi khi gắn Wall Tag:\n{}".format(to_unicode(ex)), is_error=True)
        return u"Lỗi khi gắn Wall Tag."

    status = u"Đã tạo {} Wall Tag cho {} Room (Ngoài: {} | Trong: {})".format(
        len(created), len(room_entries), ext_count, int_count
    )
    if skipped_existing > 0:
        status += u" • Bỏ qua trùng: {}".format(skipped_existing)
    if failed_tags > 0:
        status += u" • Lỗi: {}".format(failed_tags)
    return status


# ============================================================================
# MODE 2: CONTINUOUS CLICK ON WALL FACE SIDE
# ============================================================================
def _ensure_active_sketch_plane(doc, view_ctx):
    try:
        if view_ctx.view.SketchPlane is not None:
            return True
    except Exception:
        pass
    t = Transaction(doc, "Set Active SketchPlane")
    t.Start()
    try:
        origin = XYZ(0.0, 0.0, view_ctx.cut_z)
        plane = Plane.CreateByNormalAndOrigin(XYZ.BasisZ, origin)
        sp = SketchPlane.Create(doc, plane)
        view_ctx.view.SketchPlane = sp
        t.Commit()
        return True
    except Exception:
        if t.HasStarted():
            t.RollBack()
        return False


def run_click_mode(uidoc, doc, view_ctx, links, cfg, ext_id, int_id):
    _ensure_active_sketch_plane(doc, view_ctx)

    search_xy = None
    if view_ctx.crop_xy_bbox is not None:
        pad_c = mm_to_feet(500.0)
        cx0, cy0, cx1, cy1 = view_ctx.crop_xy_bbox
        search_xy = (cx0 - pad_c, cy0 - pad_c, cx1 + pad_c, cy1 + pad_c)

    wall_infos = collect_visible_linked_walls(
        view_ctx,
        links,
        xy_bbox=search_xy,
        skip_curtain=False,
    )
    if not wall_infos:
        _show_info(
            u"Không tìm thấy bức tường nào trong file Revit Link hiển thị tại View hiện hành."
        )
        return u"Không tìm thấy tường trong Revit Link tại View hiện hành."

    max_search_ft = max(mm_to_feet(1500.0), view_ctx.paper_mm_to_ft(15.0))
    prompt = u"Click vào phía mặt tường (file Revit Link) cần gắn Wall Tag — Nhấn ESC để kết thúc"
    _focus_revit_window()

    count_ext = 0
    count_int = 0

    while True:
        try:
            pt = uidoc.Selection.PickPoint(ObjectSnapTypes.None, prompt)
        except OperationCanceledException:
            break
        except Exception as ex:
            _show_info(u"Không thể chọn điểm trên View hiện hành:\n{}".format(to_unicode(ex)), is_error=True)
            break

        if pt is None:
            break

        tgt = find_nearest_linked_wall_for_click((pt.X, pt.Y), wall_infos, view_ctx.cut_z, max_search_ft)
        if tgt is None:
            continue

        t = Transaction(doc, "Wall Tag - Click mặt tường (Revit Link)")
        t.Start()
        try:
            fail_opt = t.GetFailureHandlingOptions()
            fail_opt.SetFailuresPreprocessor(TagWarningSwallower())
            t.SetFailureHandlingOptions(fail_opt)

            created, _ = place_wall_tags_batch(
                doc=doc,
                view_ctx=view_ctx,
                targets=[tgt],
                ext_tag_type_id=ext_id,
                int_tag_type_id=int_id,
                orientation_mode=cfg["orientation"],
                gap_paper_mm=cfg["gap_mm"],
                has_leader=False,
                placed_uv_rects=[],
            )
            t.Commit()
            if created:
                if tgt["is_exterior"]:
                    count_ext += 1
                else:
                    count_int += 1
        except Exception:
            if t.HasStarted():
                t.RollBack()

    total = count_ext + count_int
    if total > 0:
        return u"Chế độ Click: Đã tạo {} Wall Tag (Ngoài: {} | Trong: {}).".format(total, count_ext, count_int)
    return u"Đã kết thúc chế độ Click phía mặt tường."


# ============================================================================
# EXTERNAL EVENT HANDLER FOR MODELESS EXECUTION
# ============================================================================
class WallTagEventHandler(IExternalEventHandler):
    def __init__(self):
        self.window = None
        self.action = None
        self.cfg = None

    def request(self, action, cfg):
        self.action = action
        self.cfg = cfg

    def Execute(self, uiapp):
        win = self.window
        act = self.action
        cfg = self.cfg
        self.action = None
        self.cfg = None

        if win is None or act is None or cfg is None:
            return

        uidoc = uiapp.ActiveUIDocument
        if uidoc is None or uidoc.Document is None:
            win.set_busy(False, u"Không có tài liệu Revit nào đang mở.")
            return

        doc = uidoc.Document
        view = doc.ActiveView

        try:
            if not isinstance(view, ViewPlan):
                _show_info(u"Vui lòng chuyển sang View Mặt bằng (Floor Plan / Ceiling Plan / Area Plan) trước khi gắn Wall Tag.")
                win.set_busy(False, u"View hiện tại không phải Mặt bằng.")
                return

            links = get_loaded_links_in_view(doc, view)
            if not links:
                _show_info(
                    u"Không tìm thấy file Revit Link nào đang hiển thị trong View hiện hành.\n"
                    u"Tool Wall Tag chỉ áp dụng cho tường thuộc file Revit Link."
                )
                win.set_busy(False, u"Không có Revit Link hiển thị trong View hiện hành.")
                return

            win.update_view_header(view, len(links))

            ext_id = _resolve_tag_type_id_in_doc(doc, cfg["ext_tag_label"], cfg["ext_elem_id"])
            int_id = _resolve_tag_type_id_in_doc(doc, cfg["int_tag_label"], cfg["int_elem_id"])
            if ext_id is None or int_id is None:
                _show_info(u"Không tìm thấy loại Wall Tag đã chọn trong dự án hiện tại. Vui lòng chọn lại.", is_error=True)
                win.reload_tag_types_for_doc(doc)
                win.set_busy(False, u"Đã cập nhật lại danh sách Wall Tag theo dự án hiện hành.")
                return

            save_config(cfg, _get_doc_key(doc))
            view_ctx = ViewPlanContext(doc, view)

            if act == "room":
                status_msg = run_room_mode(uidoc, doc, view_ctx, links, cfg, ext_id, int_id)
            elif act == "click":
                status_msg = run_click_mode(uidoc, doc, view_ctx, links, cfg, ext_id, int_id)
            else:
                status_msg = u"Sẵn sàng."

            win.set_busy(False, status_msg)
        except Exception as ex:
            _show_info(u"Đã xảy ra lỗi khi thực thi:\n{}".format(to_unicode(ex)), is_error=True)
            win.set_busy(False, u"Lỗi thực thi — Vui lòng thử lại.")

    def GetName(self):
        return "WallTagModelessExternalEventHandler"


# ============================================================================
# MODELESS WPF OPTIONS WINDOW
# ============================================================================
class WallTagWindow(forms.WPFWindow):
    def __init__(self, xaml_path, handler, ext_event, init_doc, init_view, links_count):
        super(WallTagWindow, self).__init__(xaml_path)
        self.handler = handler
        self.ext_event = ext_event
        self.handler.window = self
        self.tag_items = []

        self._set_revit_owner()
        self.update_view_header(init_view, links_count)

        cfg = load_config(_get_doc_key(init_doc))
        self._populate_tag_types(init_doc, cfg)

        self._orient_keys = [ORIENT_AUTO, ORIENT_HORIZONTAL]
        self.cb_orientation.Items.Add(u"Tự động theo phương tường (Ngang / Dọc)")
        self.cb_orientation.Items.Add(u"Luôn nằm ngang (Horizontal)")
        self.cb_orientation.SelectedIndex = 1 if cfg.get("orientation", ORIENT_AUTO) == ORIENT_HORIZONTAL else 0

        self.tb_gap_mm.Text = u"{}".format(cfg.get("gap_mm", 1.2))
        self.tb_min_len_mm.Text = u"{}".format(int(round(float(cfg.get("min_len_mm", 300.0)))))
        self.chk_skip_existing.IsChecked = bool(cfg.get("skip_existing", True))

        if cfg.get("room_pick_mode", u"link_room") == u"room_tag":
            self.rb_pick_room_tag.IsChecked = True
        else:
            self.rb_pick_link_room.IsChecked = True

        self.btn_mode_room.Click += self._on_mode_room
        self.btn_mode_click.Click += self._on_mode_click
        self.btn_cancel.Click += self._on_cancel
        self.Closed += self._on_window_closed

    def _set_revit_owner(self):
        """Pin Revit as Owner so modeless dialog stays above Revit without blocking canvas input."""
        try:
            helper = WindowInteropHelper(self)
            helper.Owner = Process.GetCurrentProcess().MainWindowHandle
        except Exception:
            pass

    def update_view_header(self, view, links_count):
        try:
            self.txt_view_info.Text = u"View: {} (1:{}) • {} Revit Link đang hiển thị".format(
                to_unicode(view.Name), int(view.Scale), links_count
            )
        except Exception:
            pass

    def _populate_tag_types(self, document, cfg):
        self.tag_items = collect_wall_tag_types(document)
        self.cb_ext_tag.Items.Clear()
        self.cb_int_tag.Items.Clear()

        for lbl, _, _, _ in self.tag_items:
            self.cb_ext_tag.Items.Add(lbl)
            self.cb_int_tag.Items.Add(lbl)

        ext_idx = _find_saved_or_smart_tag_index(
            self.tag_items,
            cfg.get("ext_tag_id", -1),
            cfg.get("ext_tag_label", u""),
            side_keywords=(u"外側", u"exterior", u"ext", u"ngoài", u"ngoai", u"外"),
        )
        if 0 <= ext_idx < len(self.tag_items):
            self.cb_ext_tag.SelectedIndex = ext_idx

        pref_tname = self.tag_items[ext_idx][3] if (0 <= ext_idx < len(self.tag_items)) else None
        int_idx = _find_saved_or_smart_tag_index(
            self.tag_items,
            cfg.get("int_tag_id", -1),
            cfg.get("int_tag_label", u""),
            side_keywords=(u"内側", u"interior", u"int", u"trong", u"内"),
            prefer_type_name=pref_tname,
        )
        if 0 <= int_idx < len(self.tag_items):
            self.cb_int_tag.SelectedIndex = int_idx

    def reload_tag_types_for_doc(self, document):
        cfg = load_config(_get_doc_key(document))
        self._populate_tag_types(document, cfg)

    def set_busy(self, is_busy, status_text=None):
        try:
            self.btn_mode_room.IsEnabled = not is_busy
            self.btn_mode_click.IsEnabled = not is_busy
            if status_text is not None:
                self.txt_live_status.Text = to_unicode(status_text)
        except Exception:
            pass

    def _collect_cfg(self):
        ext_idx = self.cb_ext_tag.SelectedIndex
        int_idx = self.cb_int_tag.SelectedIndex
        if ext_idx < 0 or int_idx < 0 or ext_idx >= len(self.tag_items) or int_idx >= len(self.tag_items):
            _show_info(u"Vui lòng chọn đủ loại Wall Tag cho phía ngoài và phía trong tường.")
            return None

        try:
            gap_mm = float(self.tb_gap_mm.Text.strip().replace(u",", u"."))
            if gap_mm < 0.0:
                gap_mm = 0.0
        except Exception:
            gap_mm = 1.2

        try:
            min_len_mm = float(self.tb_min_len_mm.Text.strip().replace(u",", u"."))
            if min_len_mm < 0.0:
                min_len_mm = 0.0
        except Exception:
            min_len_mm = 300.0

        ori_idx = self.cb_orientation.SelectedIndex
        ori_key = self._orient_keys[ori_idx] if 0 <= ori_idx < len(self._orient_keys) else ORIENT_AUTO

        ext_item = self.tag_items[ext_idx]
        int_item = self.tag_items[int_idx]

        return {
            "ext_tag_label": ext_item[0],
            "ext_tag_id": get_id_val(ext_item[1]),
            "ext_elem_id": ext_item[1],
            "int_tag_label": int_item[0],
            "int_tag_id": get_id_val(int_item[1]),
            "int_elem_id": int_item[1],
            "orientation": ori_key,
            "gap_mm": gap_mm,
            "min_len_mm": min_len_mm,
            "skip_existing": bool(self.chk_skip_existing.IsChecked),
            "room_pick_mode": u"room_tag" if bool(self.rb_pick_room_tag.IsChecked) else u"link_room",
        }

    def _on_mode_room(self, sender, args):
        cfg = self._collect_cfg()
        if cfg is None:
            return
        self.set_busy(True, u"Đang chờ chọn Room / Room Tag trong Revit (nhấn Finish hoặc ESC)...")
        self.handler.request("room", cfg)
        self.ext_event.Raise()

    def _on_mode_click(self, sender, args):
        cfg = self._collect_cfg()
        if cfg is None:
            return
        self.set_busy(True, u"Đang bật chế độ Click phía mặt tường — Click trên View, nhấn ESC để dừng...")
        self.handler.request("click", cfg)
        self.ext_event.Raise()

    def _on_cancel(self, sender, args):
        self.Close()

    def _on_window_closed(self, sender, args):
        if getattr(sys, _SINGLETON_ATTR, None) is self:
            setattr(sys, _SINGLETON_ATTR, None)
        try:
            self.handler.window = None
            if self.ext_event is not None:
                self.ext_event.Dispose()
        except Exception:
            pass


# ============================================================================
# MAIN ENTRY POINT
# ============================================================================
def main():
    uidoc = revit.uidoc
    doc = revit.doc
    if uidoc is None or doc is None:
        return

    existing = getattr(sys, _SINGLETON_ATTR, None)
    if existing is not None:
        try:
            if existing.IsLoaded:
                existing.Activate()
                return
        except Exception:
            setattr(sys, _SINGLETON_ATTR, None)

    active_view = doc.ActiveView
    if not isinstance(active_view, ViewPlan):
        _show_info(u"Vui lòng mở View Mặt bằng (Floor Plan / Ceiling Plan / Area Plan) trước khi chạy Wall Tag.")
        return

    links = get_loaded_links_in_view(doc, active_view)
    if not links:
        _show_info(
            u"Không tìm thấy file Revit Link nào đang hiển thị trong View hiện hành.\n"
            u"Tool Wall Tag chỉ áp dụng cho tường thuộc file Revit Link."
        )
        return

    tag_items = collect_wall_tag_types(doc)
    if not tag_items:
        _show_info(u"Dự án hiện tại chưa load Family Wall Tag (OST_WallTags) nào.")
        return

    xaml_path = os.path.join(_HERE, "ui.xaml")
    handler = WallTagEventHandler()
    ext_event = ExternalEvent.Create(handler)
    win = WallTagWindow(xaml_path, handler, ext_event, doc, active_view, len(links))
    setattr(sys, _SINGLETON_ATTR, win)
    win.Show()


if __name__ == "__main__":
    main()
