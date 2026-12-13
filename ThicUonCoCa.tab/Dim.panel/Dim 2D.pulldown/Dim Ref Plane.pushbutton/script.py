# -*- coding: utf-8 -*-
"""Tool Dim Reference Plane (File Host) trên Revit 2024 (pyRevit 7.0).

- Chỉ dim Reference Plane của file Host (quét PickBox highlight xanh, toàn View hoặc vùng chọn sẵn).
- Tự động nhận diện mặt ngoài cho mặt bằng gấp khúc (L, U, cánh lồi, khe lõm).
- Gộp cụm thẳng hàng thành 1 dim liên tục, chống đè số dim và tắt leader dim.
"""
from __future__ import division, print_function

import ctypes
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from pyrevit import revit, forms, script
from Autodesk.Revit.DB import (
    Color,
    OverrideGraphicSettings,
    ReferencePlane,
    Transaction,
    ViewType,
)
from Autodesk.Revit.UI.Selection import PickBoxStyle
from Autodesk.Revit.Exceptions import OperationCanceledException

from refplane_dim_engine import (
    RefPlaneItem,
    collect_candidate_refplanes,
    create_refplane_dimensions,
    get_linear_dimension_types,
    mm_to_feet,
)

doc = revit.doc
uidoc = revit.uidoc
view = doc.ActiveView
output = script.get_output()
cfg = script.get_config()

HIGHLIGHT_COLOR = Color(0, 255, 0)

user32 = ctypes.windll.user32
VK_SHIFT = 0x10
VK_CONTROL = 0x11

SUPPORTED_VIEW_TYPES = (
    ViewType.FloorPlan,
    ViewType.CeilingPlan,
    ViewType.EngineeringPlan,
    ViewType.AreaPlan,
    ViewType.Section,
    ViewType.Elevation,
    ViewType.Detail,
)


def is_shift_down():
    return bool(user32.GetKeyState(VK_SHIFT) & 0x8000)


def is_ctrl_down():
    return bool(user32.GetKeyState(VK_CONTROL) & 0x8000)


def get_view_scale(active_view):
    try:
        if active_view.Scale and active_view.Scale > 0:
            return int(active_view.Scale)
    except Exception:
        pass
    return 100


def _get_saved_float_str(attr_name, fallback_num, allow_zero=False):
    try:
        val = getattr(cfg, attr_name, None)
        if val is not None:
            num = float(str(val).strip())
            if (allow_zero and num >= 0.0) or (not allow_zero and num > 0.0):
                return u"{:g}".format(num)
    except Exception:
        pass
    return u"{:g}".format(fallback_num)


def _save_config_values(offset_mm, align_tol_mm):
    try:
        cfg.last_offset_mm = u"{:g}".format(offset_mm)
        cfg.last_align_tol_mm = u"{:g}".format(align_tol_mm)
        script.save_config()
    except Exception:
        pass


def get_preselected_refplanes(active_view):
    """Lấy danh sách RefPlaneItem của các ReferencePlane file Host đang chọn sẵn."""
    items = []
    view_dir = active_view.ViewDirection.Normalize()
    try:
        for eid in uidoc.Selection.GetElementIds():
            elem = doc.GetElement(eid)
            if isinstance(elem, ReferencePlane) and elem.IsValidObject:
                it = RefPlaneItem(elem)
                n = it.get_normal_3d()
                if n is not None and abs(n.DotProduct(view_dir)) <= 0.95:
                    items.append(it)
    except Exception:
        pass
    return items


def segments_intersect_or_inside(a1, a2, b1, b2, pad=0.0):
    min_x = min(b1[0], b2[0]) - pad
    max_x = max(b1[0], b2[0]) + pad
    min_y = min(b1[1], b2[1]) - pad
    max_y = max(b1[1], b2[1]) + pad

    def _in_box(pt):
        return (min_x <= pt[0] <= max_x) and (min_y <= pt[1] <= max_y)

    if _in_box(a1) or _in_box(a2):
        return True

    seg_min_x, seg_max_x = min(a1[0], a2[0]), max(a1[0], a2[0])
    seg_min_y, seg_max_y = min(a1[1], a2[1]), max(a1[1], a2[1])
    if seg_max_x < min_x or seg_min_x > max_x or seg_max_y < min_y or seg_min_y > max_y:
        return False

    def _ccw(p, q, r):
        return (r[1] - p[1]) * (q[0] - p[0]) > (q[1] - p[1]) * (r[0] - p[0])

    def _seg_cross(p1, p2, q1, q2):
        return (_ccw(p1, q1, q2) != _ccw(p2, q1, q2)) and (_ccw(p1, p2, q1) != _ccw(p1, p2, q2))

    corners = [(min_x, min_y), (max_x, min_y), (max_x, max_y), (min_x, max_y)]
    for i in range(4):
        if _seg_cross(a1, a2, corners[i], corners[(i + 1) % 4]):
            return True
    return False


def pick_box_refplanes(active_view, candidates, prompt_msg):
    """Quét chọn Crossing PickBox cho Reference Plane file Host."""
    try:
        picked_box = uidoc.Selection.PickBox(PickBoxStyle.Crossing, prompt_msg)
    except OperationCanceledException:
        return None, False, False

    shift_pressed = is_shift_down()
    ctrl_pressed = is_ctrl_down()

    origin = active_view.Origin
    right_dir = active_view.RightDirection.Normalize()
    up_dir = active_view.UpDirection.Normalize()

    v_min = picked_box.Min - origin
    v_max = picked_box.Max - origin
    box_p1 = (v_min.DotProduct(right_dir), v_min.DotProduct(up_dir))
    box_p2 = (v_max.DotProduct(right_dir), v_max.DotProduct(up_dir))

    box_w = abs(box_p2[0] - box_p1[0])
    box_h = abs(box_p2[1] - box_p1[1])
    click_pad = mm_to_feet(1.5 * get_view_scale(active_view)) if (box_w < 0.05 and box_h < 0.05) else 0.0

    matched = []
    for item in candidates:
        a1, a2 = item.get_endpoints_2d(active_view)
        if segments_intersect_or_inside(a1, a2, box_p1, box_p2, pad=click_pad):
            matched.append(item)

    return matched, shift_pressed, ctrl_pressed


def sync_highlight_overrides(active_view, selected_dict, tracked):
    ogs_green = OverrideGraphicSettings()
    ogs_green.SetProjectionLineColor(HIGHLIGHT_COLOR)
    ogs_green.SetProjectionLineWeight(4)
    ogs_clear = OverrideGraphicSettings()

    with Transaction(doc, u"Preview Highlight Ref Planes") as t:
        t.Start()
        for key in list(tracked.keys()):
            if key not in selected_dict:
                eid = tracked.pop(key)
                elem = doc.GetElement(eid)
                if elem is not None and elem.IsValidObject:
                    try:
                        active_view.SetElementOverrides(eid, ogs_clear)
                    except Exception:
                        pass

        for key, item in selected_dict.items():
            if key in tracked:
                continue
            if item.elem is not None and item.elem.IsValidObject:
                try:
                    active_view.SetElementOverrides(item.elem_id, ogs_green)
                    tracked[key] = item.elem_id
                except Exception:
                    pass
        t.Commit()

    uidoc.RefreshActiveView()


def clear_all_highlights(active_view, tracked):
    if not tracked:
        return
    ogs_clear = OverrideGraphicSettings()
    with Transaction(doc, u"Clear Highlight Ref Planes") as t:
        t.Start()
        for key in list(tracked.keys()):
            eid = tracked.pop(key)
            elem = doc.GetElement(eid)
            if elem is not None and elem.IsValidObject:
                try:
                    active_view.SetElementOverrides(eid, ogs_clear)
                except Exception:
                    pass
        t.Commit()
    uidoc.RefreshActiveView()


class DimRefPlaneWindow(forms.WPFWindow):
    """Cửa sổ cấu hình cho công cụ Dim Reference Plane (File Host)."""

    def __init__(self, xaml_path, dim_types, preselected_count):
        super(DimRefPlaneWindow, self).__init__(xaml_path)
        self.result = None
        self._dim_type_map = {}

        scale = get_view_scale(view)
        self.txt_status.Text = u"View hiện hành: {} (1:{}) • Revit 2024 • pyRevit 7.0".format(
            view.Name, scale
        )

        # Khoảng cách 2 lớp dim mặc định = 3.0mm trên khổ giấy * tỉ lệ View
        default_layer_mm = int(round(3.0 * scale))
        default_offset_mm = int(round(4.0 * scale))
        self.tb_offset_mm.Text = _get_saved_float_str("last_offset_mm", default_offset_mm, allow_zero=True)
        self.tb_spacing_mm.Text = u"{}".format(default_layer_mm)
        self.tb_align_tol_mm.Text = _get_saved_float_str("last_align_tol_mm", 500.0, allow_zero=False)

        if preselected_count >= 2:
            self.rb_mode_preselected.Content = u"Chỉ các Reference Plane đang chọn ({} đối tượng)".format(
                preselected_count
            )
            self.rb_mode_preselected.IsEnabled = True
            self.rb_mode_preselected.IsChecked = True
        else:
            self.rb_mode_preselected.Content = u"Chỉ các Reference Plane đang chọn ({} đối tượng - cần >= 2)".format(
                preselected_count
            ) if preselected_count == 1 else u"Chỉ các Reference Plane đang chọn (chưa chọn)"
            self.rb_mode_preselected.IsEnabled = False
            self.rb_mode_pickbox.IsChecked = True

        self.cb_dim_type.Items.Add(u"<Mặc định của Revit>")
        self._dim_type_map[u"<Mặc định của Revit>"] = None
        for name, dt in dim_types:
            self.cb_dim_type.Items.Add(name)
            self._dim_type_map[name] = dt
        self.cb_dim_type.SelectedIndex = 0

        self.btn_run.Click += self._on_run
        self.btn_cancel.Click += self._on_cancel

    def _parse_float(self, text, label, allow_zero=False):
        try:
            val = float(text.strip().replace(",", "."))
            if (allow_zero and val >= 0.0) or (not allow_zero and val > 0.0):
                return val
        except Exception:
            pass
        cond = u"không âm" if allow_zero else u"dương"
        forms.alert(
            u"Giá trị '{}' không hợp lệ. Vui lòng nhập số {} (đơn vị mm).".format(label, cond),
            title=u"Dim Ref Plane",
        )
        return None

    def _on_run(self, sender, args):
        selected_sides = set()
        if self.cb_top.IsChecked:
            selected_sides.add(u"Trên")
        if self.cb_bottom.IsChecked:
            selected_sides.add(u"Dưới")
        if self.cb_left.IsChecked:
            selected_sides.add(u"Trái")
        if self.cb_right.IsChecked:
            selected_sides.add(u"Phải")
        if not selected_sides:
            forms.alert(
                u"Vui lòng tích chọn ít nhất 1 phía đặt Dimension (Trên / Dưới / Trái / Phải).",
                title=u"Dim Ref Plane",
            )
            return

        offset_mm = self._parse_float(self.tb_offset_mm.Text, u"Khoảng cách từ biên Ref Plane", allow_zero=True)
        if offset_mm is None:
            return
        spacing_mm = self._parse_float(self.tb_spacing_mm.Text, u"Khoảng cách 2 lớp dim song song", allow_zero=False)
        if spacing_mm is None:
            return
        align_tol_mm = self._parse_float(self.tb_align_tol_mm.Text, u"Sai số gộp cụm thẳng hàng", allow_zero=False)
        if align_tol_mm is None:
            return

        if self.rb_mode_all.IsChecked:
            select_mode = "all"
        elif self.rb_mode_preselected.IsChecked and self.rb_mode_preselected.IsEnabled:
            select_mode = "preselected"
        else:
            select_mode = "pickbox"

        dt_name = self.cb_dim_type.SelectedItem
        self.result = {
            "select_mode": select_mode,
            "selected_sides": selected_sides,
            "offset_mm": offset_mm,
            "spacing_mm": spacing_mm,
            "align_tol_mm": align_tol_mm,
            "dim_type": self._dim_type_map.get(dt_name, None),
        }
        self.Close()

    def _on_cancel(self, sender, args):
        self.result = None
        self.Close()


def _interactive_pick_refplanes(active_view, candidates):
    """Vòng lặp quét PickBox + highlight xanh RGB(0,255,0) cho Reference Plane file Host."""
    selected_dict = {}
    tracked = {}

    try:
        initial_items, _, _ = pick_box_refplanes(
            active_view,
            candidates,
            u"Quét chọn Reference Plane | Nhấn ESC để hủy...",
        )
        if initial_items is None:
            return None

        for item in initial_items:
            selected_dict[item.key] = item

        sync_highlight_overrides(active_view, selected_dict, tracked)

        while True:
            box_items, shift_pressed, ctrl_pressed = pick_box_refplanes(
                active_view,
                candidates,
                u"Giữ CTRL + quét để THÊM | Giữ SHIFT + quét để BỎ CHỌN | Nhấn ESC để tạo DIM...",
            )

            if box_items is None:
                choice = forms.CommandSwitchWindow.show(
                    [
                        u"Tạo DIM ngay",
                        u"Tiếp tục quét (CTRL: thêm / SHIFT: bỏ chọn)",
                        u"Hủy bỏ",
                    ],
                    message=(
                        u"Đang chọn {} Reference Plane.\n"
                        u"Bạn muốn tạo DIM ngay hay tiếp tục chỉnh sửa vùng chọn?"
                    ).format(len(selected_dict)),
                    title=u"Xác nhận tạo DIM Reference Plane",
                )
                if choice == u"Tạo DIM ngay":
                    break
                elif choice == u"Tiếp tục quét (CTRL: thêm / SHIFT: bỏ chọn)":
                    continue
                else:
                    return None

            if shift_pressed and not ctrl_pressed:
                for item in box_items:
                    selected_dict.pop(item.key, None)
            elif ctrl_pressed and not shift_pressed:
                for item in box_items:
                    selected_dict[item.key] = item
            else:
                selected_dict = {item.key: item for item in box_items}

            sync_highlight_overrides(active_view, selected_dict, tracked)

        return list(selected_dict.values())
    finally:
        try:
            if tracked:
                clear_all_highlights(active_view, tracked)
        except Exception:
            pass


def main():
    if view.ViewType not in SUPPORTED_VIEW_TYPES:
        forms.alert(
            u"View hiện hành không hỗ trợ tạo Dimension cho Reference Plane.\n"
            u"Vui lòng mở Floor Plan, Ceiling Plan, Engineering Plan, Area Plan, Section, Elevation hoặc Detail View.",
            title=u"Dim Ref Plane",
            exitscript=True,
        )

    preselected = get_preselected_refplanes(view)
    dim_types = get_linear_dimension_types(doc)
    xaml_path = script.get_bundle_file("ui.xaml")

    win = DimRefPlaneWindow(xaml_path, dim_types, len(preselected))
    win.ShowDialog()
    if not win.result:
        return

    opts = win.result
    _save_config_values(opts["offset_mm"], opts["align_tol_mm"])

    select_mode = opts["select_mode"]
    if select_mode == "preselected":
        final_items = preselected
    else:
        candidates = collect_candidate_refplanes(doc, view)
        if not candidates:
            forms.alert(
                u"Không tìm thấy Reference Plane hợp lệ nào trong View hiện hành.",
                title=u"Dim Ref Plane",
            )
            return

        if select_mode == "all":
            final_items = candidates
        else:
            final_items = _interactive_pick_refplanes(view, candidates)
            if final_items is None:
                return

    if len(final_items) < 2:
        forms.alert(
            u"Cần ít nhất 2 Reference Plane cùng phương (ngang hoặc đứng) để tạo chuỗi Dimension.",
            title=u"Dim Ref Plane",
        )
        return

    offset_ft = mm_to_feet(opts["offset_mm"])
    spacing_ft = mm_to_feet(opts["spacing_mm"])
    align_tol_ft = mm_to_feet(opts["align_tol_mm"])
    dim_type = opts["dim_type"]

    stats = None
    t = Transaction(doc, u"Dim Reference Plane")
    t.Start()
    try:
        stats = create_refplane_dimensions(
            doc=doc,
            active_view=view,
            items=final_items,
            selected_sides=opts["selected_sides"],
            offset_ft=offset_ft,
            spacing_ft=spacing_ft,
            align_tol_ft=align_tol_ft,
            dim_type=dim_type,
        )
        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert(
            u"Đã xảy ra lỗi khi tạo Dimension:\n{}".format(ex),
            title=u"Dim Ref Plane",
        )
        return

    output.print_md(
        u"**Hoàn tất Dim Reference Plane:** Đã tạo **{}** chuỗi Dimension ({}) từ **{}** Reference Plane "
        u"(Số đoạn đã chỉnh chống đè chữ: **{}** | Leader: **Tắt**).".format(
            stats["created_count"],
            u", ".join(sorted(opts["selected_sides"])),
            len(final_items),
            stats["adjusted_text_count"],
        )
    )
    for err in stats["errors"]:
        output.print_md(u"- Cảnh báo: {}".format(err))


if __name__ == "__main__":
    main()
