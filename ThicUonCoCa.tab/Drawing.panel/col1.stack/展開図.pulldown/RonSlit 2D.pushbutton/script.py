# -*- coding: utf-8 -*-
__title__ = "RonSlit\n2D"
__doc__ = (
    u"Quét chọn các View (Viewport) trên Sheet và tự động đặt / cập nhật family "
    u"Detail Item chứa tên 'スリット目地' vào viền ngoài khung cửa đi, cửa sổ và Lock theo khung cửa."
)

import os
import sys

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from Autodesk.Revit.DB import (
    Transaction,
    View,
    Viewport,
    ViewSheet,
    ViewType,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ISelectionFilter
from pyrevit import EXEC_PARAMS, forms, revit

from inspect_ronslit import export_sample_sheet_report
from ronslit_engine import (
    TARGET_FAMILY_KEYWORD,
    WarningSwallower,
    choose_default_slit_symbol,
    eid_int,
    find_slit_detail_symbols,
    get_el_name,
    get_family_name,
    sync_view_ronslit,
    to_unicode,
)

doc = revit.doc
uidoc = revit.uidoc

TOOL_TITLE = u"RonSlit 2D"


class ViewportSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, Viewport)

    def AllowReference(self, reference, position):
        return False


def is_supported_target_view(view):
    if view is None or not isinstance(view, View):
        return False
    if view.IsTemplate:
        return False
    return view.ViewType in (ViewType.Elevation, ViewType.Section)


def extract_views_from_elements(elements):
    views = []
    seen = set()
    for el in elements:
        if el is None:
            continue
        target_view = None
        if isinstance(el, Viewport):
            target_view = doc.GetElement(el.ViewId)
        elif isinstance(el, View):
            target_view = el

        if is_supported_target_view(target_view):
            vid = eid_int(target_view.Id)
            if vid not in seen:
                seen.add(vid)
                views.append(target_view)
    return views


def get_target_views():
    # 1. Ưu tiên các Viewport / View đã chọn sẵn trước khi bấm tool
    pre_sel_ids = list(uidoc.Selection.GetElementIds())
    if pre_sel_ids:
        pre_elems = [doc.GetElement(eid) for eid in pre_sel_ids]
        pre_views = extract_views_from_elements(pre_elems)
        if pre_views:
            return pre_views

    active_view = doc.ActiveView

    # 2. Nếu đang mở Sheet -> quét chọn các Viewport trên Sheet
    if isinstance(active_view, ViewSheet):
        vp_ids = list(active_view.GetAllViewports())
        if not vp_ids:
            forms.alert(
                u"Sheet hiện tại không có View (Viewport) nào.",
                title=TOOL_TITLE,
            )
            return []

        try:
            picked = uidoc.Selection.PickElementsByRectangle(
                ViewportSelectionFilter(),
                u"Quét chọn các View trên Sheet cần đặt / cập nhật RonSlit 2D (ESC để hủy)",
            )
        except OperationCanceledException:
            return []
        except Exception as ex:
            forms.alert(
                u"Không thể quét chọn View trên Sheet:\n{}".format(to_unicode(ex)),
                title=TOOL_TITLE,
            )
            return []

        views = extract_views_from_elements(picked)
        if not views:
            forms.alert(
                u"Không có View mặt đứng / mặt cắt (Elevation / Section) hợp lệ nào trong vùng quét.",
                title=TOOL_TITLE,
            )
        return views

    # 3. Nếu đang mở trực tiếp Elevation / Section -> chạy thẳng trên View hiện hành
    if is_supported_target_view(active_view):
        return [active_view]

    forms.alert(
        u"Vui lòng mở một Sheet để quét chọn các View (hoặc mở trực tiếp View mặt đứng / mặt cắt).",
        title=TOOL_TITLE,
    )
    return []


def select_slit_symbol():
    symbols = find_slit_detail_symbols(doc)
    if not symbols:
        forms.alert(
            u"Không tìm thấy family Detail Item nào có tên chứa '{}'.\n"
            u"Vui lòng load family '{}' vào dự án trước khi chạy tool.".format(
                TARGET_FAMILY_KEYWORD, TARGET_FAMILY_KEYWORD
            ),
            title=TOOL_TITLE,
        )
        return None

    default_sym = choose_default_slit_symbol(symbols)
    if default_sym is not None:
        return default_sym

    choice_map = {}
    for sym in symbols:
        label = u"{} : {}".format(get_family_name(sym), get_el_name(sym))
        if label in choice_map:
            label = u"{} (Id: {})".format(label, eid_int(sym.Id))
        choice_map[label] = sym

    picked_label = forms.SelectFromList.show(
        sorted(choice_map.keys()),
        title=u"Chọn Type family {} để đặt".format(TARGET_FAMILY_KEYWORD),
        multiselect=False,
    )
    if not picked_label:
        return None
    return choice_map.get(picked_label)


def main():
    # Shift + Click -> Xuất file JSON tạm phân tích Sheet mẫu A17-3 展開図 Copy 1 Copy 1
    if EXEC_PARAMS.config_mode:
        out_path = os.path.join(_THIS_DIR, "_ronslit_inspect_sample.json")
        try:
            saved_path, data = export_sample_sheet_report(doc, out_path)
            if not data.get("sheet_found"):
                forms.alert(
                    u"Không tìm thấy Sheet 'A17-3 展開図 Copy 1 Copy 1'.\n"
                    u"Đã lưu danh sách Sheet A17 tại:\n{}".format(to_unicode(saved_path)),
                    title=TOOL_TITLE,
                )
            else:
                forms.alert(
                    u"Đã xuất dữ liệu mẫu Sheet '{} - {}' ({} View) ra file tạm:\n{}\n\n"
                    u"Hãy quay lại chat báo mình đọc file này để chỉnh code chuẩn 100% nhé!".format(
                        data.get("sheet_number", u""),
                        data.get("sheet_name", u""),
                        len(data.get("views", [])),
                        to_unicode(saved_path),
                    ),
                    title=TOOL_TITLE,
                )
        except Exception as ex:
            forms.alert(
                u"Lỗi khi xuất dữ liệu mẫu:\n{}".format(to_unicode(ex)),
                title=TOOL_TITLE,
            )
        return

    target_views = get_target_views()
    if not target_views:
        return

    symbol = select_slit_symbol()
    if symbol is None:
        return

    per_view_stats = []
    t = Transaction(doc, "RonSlit 2D")
    try:
        t.Start()
        fail_opts = t.GetFailureHandlingOptions()
        fail_opts.SetFailuresPreprocessor(WarningSwallower())
        t.SetFailureHandlingOptions(fail_opts)

        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()

        for view in target_views:
            st = sync_view_ronslit(doc, view, symbol)
            per_view_stats.append(st)

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert(
            u"Đã xảy ra lỗi khi chạy RonSlit 2D:\n{}".format(to_unicode(ex)),
            title=TOOL_TITLE,
        )
        return
    finally:
        t.Dispose()

    total_created = sum(s["created"] for s in per_view_stats)
    total_updated = sum(s["updated"] for s in per_view_stats)
    total_unchanged = sum(s["unchanged"] for s in per_view_stats)
    total_deleted = sum(s["deleted"] for s in per_view_stats)
    total_locked = sum(s["locked"] for s in per_view_stats)
    total_lock_failed = sum(s["lock_failed"] for s in per_view_stats)
    total_openings = sum(s["openings"] for s in per_view_stats)
    total_excluded = sum(s["excluded"] for s in per_view_stats)

    lines = [
        u"Đã xử lý {} View — {} cửa hợp lệ (bỏ qua {} cửa トイレブース/パーティション).".format(
            len(per_view_stats), total_openings, total_excluded
        ),
        u"- Đặt mới: {}   |   Cập nhật: {}   |   Giữ nguyên: {}   |   Đã xóa: {}".format(
            total_created, total_updated, total_unchanged, total_deleted
        ),
        u"- Trạng thái Lock với khung cửa: {}/{} đã khóa.".format(
            total_locked, total_locked + total_lock_failed
        ),
    ]

    if per_view_stats:
        lines.append(u"")
        lines.append(u"Chi tiết theo View:")
        max_show = 15
        for s in per_view_stats[:max_show]:
            lines.append(
                u"- {}: +{} mới, ~{} sửa, ={} giữ, -{} xóa (cửa: {})".format(
                    s["view_name"],
                    s["created"],
                    s["updated"],
                    s["unchanged"],
                    s["deleted"],
                    s["openings"],
                )
            )
        if len(per_view_stats) > max_show:
            lines.append(u"... và {} View khác.".format(len(per_view_stats) - max_show))

    forms.alert(u"\n".join(lines), title=TOOL_TITLE)


if __name__ == "__main__":
    main()
