# -*- coding: utf-8 -*-
"""1-Click Quick Sync Ceiling / Floor to updated Walls & Rooms (Revit 2024 / pyRevit 7.0).

Updates existing Ceiling & Floor Sketches IN-PLACE via SketchEditScope so
ElementId, Spot Elevations, Tags, and Ceiling Height Dimensions across all
other views remain 100% intact.
"""
from __future__ import division, print_function

import os
import sys

_PANEL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CORE_DIR = os.path.join(_PANEL_DIR, "Creat Ceiling & Floor.pushbutton")
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)

import clr
clr.AddReference("PresentationFramework")
from System.Windows import MessageBox

from Autodesk.Revit.DB import BuiltInCategory, ElementId
from pyrevit import revit, script

from boundary_engine import (
    MODE_VISIBLE_WALLS,
    collect_rooms_for_view,
    compute_room_regions,
    get_active_level_id,
    get_id_val,
    parse_excluded_keywords,
)
from config_store import load_settings
from sketch_sync import (
    KIND_CEILING,
    KIND_FLOOR,
    execute_finish_tasks,
    match_regions_to_existing,
)


doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()


def main():
    active_view = doc.ActiveView
    if active_view is None:
        MessageBox.Show(u"Không tìm thấy View đang mở.", u"Lỗi")
        return

    if get_active_level_id(doc, active_view) == ElementId.InvalidElementId:
        MessageBox.Show(
            u"View hiện tại '{}' không gắn với Level.\n"
            u"Vui lòng mở Floor Plan hoặc Ceiling Plan (VD: 作業_1FL_天井) rồi chạy lại.".format(active_view.Name),
            u"View không hợp lệ",
        )
        return

    settings = load_settings()
    mode = settings.get("mode") or MODE_VISIBLE_WALLS
    include_columns = bool(settings.get("include_columns", True))
    include_separators = bool(settings.get("include_separators", True))
    do_c = bool(settings.get("do_ceiling", True))
    do_f = bool(settings.get("do_floor", True))
    keywords = parse_excluded_keywords(settings.get("excluded_keywords_text", u"EV, EPS, PS, AL, 階段室"))

    # Use preselected rooms if user selected specific rooms
    picked_ids = None
    try:
        sel_ids = list(uidoc.Selection.GetElementIds())
        if sel_ids:
            valid_sel = []
            for eid in sel_ids:
                e = doc.GetElement(eid)
                if e is not None and e.Category is not None:
                    cv = get_id_val(e.Category.Id)
                    if cv in (int(BuiltInCategory.OST_Rooms), int(BuiltInCategory.OST_RoomTags)):
                        valid_sel.append(eid)
            if valid_sel:
                picked_ids = valid_sel
    except Exception:
        picked_ids = None

    inc_rooms, exc_rooms = collect_rooms_for_view(
        doc, active_view, keywords, preselected_ids=picked_ids
    )
    if not inc_rooms:
        MessageBox.Show(
            u"Không tìm thấy Room hợp lệ nào trên Level của view '{}'.\n"
            u"(Đã bỏ qua {} phòng chứa từ khóa loại trừ)".format(active_view.Name, len(exc_rooms)),
            u"Cập nhật Trần / Sàn",
        )
        return

    regions, failed_rooms = compute_room_regions(
        doc,
        active_view,
        inc_rooms,
        mode=mode,
        include_columns=include_columns,
        include_separators=include_separators,
        fallback_to_room_boundary=True,
    )

    tasks = []
    if do_c:
        c_matches = match_regions_to_existing(doc, regions, KIND_CEILING)
        for idx, reg in enumerate(regions):
            m = c_matches.get(idx)
            if m and m.get("all_matches"):
                for m_item in m["all_matches"]:
                    tasks.append({
                        "kind": KIND_CEILING,
                        "region": reg,
                        "existing_elem": m_item["elem"],
                        "needs_sketch_update": bool(m_item["needs_sketch_update"]),
                        "type_id": None,      # Keep existing Ceiling Type
                        "offset_mm": None,    # Keep existing Ceiling Height
                        "in_place_update": True,
                    })

    if do_f:
        f_matches = match_regions_to_existing(doc, regions, KIND_FLOOR)
        for idx, reg in enumerate(regions):
            m = f_matches.get(idx)
            if m and m.get("all_matches"):
                for m_item in m["all_matches"]:
                    tasks.append({
                        "kind": KIND_FLOOR,
                        "region": reg,
                        "existing_elem": m_item["elem"],
                        "needs_sketch_update": bool(m_item["needs_sketch_update"]),
                        "type_id": None,      # Keep existing Floor Type
                        "offset_mm": None,    # Keep existing Floor Height
                        "in_place_update": True,
                    })

    if not tasks:
        MessageBox.Show(
            u"Không tìm thấy Trần hoặc Sàn hiện có nào để đồng bộ trên view '{}'.\n"
            u"Hãy dùng nút 'Trần / Sàn Theo Room' để tạo mới hoặc kiểm tra khớp biên.".format(active_view.Name),
            u"Cập nhật Trần / Sàn",
        )
        return

    try:
        summary = execute_finish_tasks(doc, tasks, mode)
    except Exception as ex:
        MessageBox.Show(u"Lỗi khi cập nhật Trần / Sàn:\n{}".format(ex), u"Lỗi")
        return

    if summary["errors"]:
        output.print_md(u"### Lỗi khi cập nhật Trần / Sàn")
        for err in summary["errors"]:
            output.print_md(u"- {}".format(err))

    MessageBox.Show(
        u"Đồng bộ hoàn tất (giữ nguyên ElementId, Tag độ cao & Dim chiều cao)!\n"
        u"- Trần: Đã cập nhật biên {} | Đã khớp {}\n"
        u"- Sàn:  Đã cập nhật biên {} | Đã khớp {}\n"
        u"- Phòng loại trừ: {} | Lỗi: {}".format(
            summary["ceil_updated"], summary["ceil_unchanged"],
            summary["floor_updated"], summary["floor_unchanged"],
            len(exc_rooms), len(summary["errors"]),
        ),
        u"Cập nhật Trần / Sàn",
    )


if __name__ == "__main__":
    main()
