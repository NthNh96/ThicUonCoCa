# -*- coding: utf-8 -*-
"""Auto Dim Door/Window (Line) add-in for Revit 2024 (pyRevit 7.0).

Combines Dim Door/Win with Dim Line: anchors Doors, Windows, Curtain Walls & Mullions
strictly to Detail/Model Lines and Grids (never references Walls).
"""
from __future__ import division, print_function

import os
import sys
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))
_TAB_DIR = os.path.normpath(os.path.join(_HERE, '..', '..'))
_DOOR_BTN_DIR = os.path.normpath(os.path.join(_HERE, '..', 'DimDoorWindow.pushbutton'))
_LINE_BTN_DIR = os.path.normpath(os.path.join(_TAB_DIR, 'Dim Line.panel', 'DimLine.pushbutton'))

for _p in (_HERE, _DOOR_BTN_DIR, _LINE_BTN_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pyrevit import revit, DB, forms, script

from revit_compat import (
    get_id_val,
    get_linear_dimension_types,
    get_view_elevation,
    is_valid_plan_view,
)
from door_analysis import collect_door_window_context
from line_analysis import (
    _is_target_line_element,
    collect_line_view_context,
    list_available_line_styles,
)
from door_line_engine import run_door_window_line_dims


doc = revit.doc
uidoc = revit.uidoc
active_view = doc.ActiveView


def _get_preselected_line_ids():
    """Return set of ElementId integers for any Detail/Model Lines currently selected."""
    ids = set()
    try:
        sel_ids = uidoc.Selection.GetElementIds()
        for eid in sel_ids:
            el = doc.GetElement(eid)
            if el is not None and _is_target_line_element(el):
                ids.add(get_id_val(eid))
    except Exception:
        pass
    return ids


class AutoDimDoorWindowLineWindow(forms.WPFWindow):
    """Configuration dialog for Auto Dim Door/Window (Line)."""

    ALL_STYLES_LABEL = u"<Tất cả Detail / Model Line>"

    def __init__(self, xaml_path, dim_types, line_styles, preselected_count, view_scale):
        super(AutoDimDoorWindowLineWindow, self).__init__(xaml_path)
        self.result = None
        self._dim_type_map = {}

        scale_int = int(view_scale) if view_scale and view_scale > 0 else 100
        auto_spacing_mm = int(round(3.0 * scale_int))
        auto_offset_mm = int(round(4.5 * scale_int))

        self.txt_status.Text = u"View hiện hành: {} • Tỉ lệ 1:{} • Revit 2024 • pyRevit 7.0".format(
            active_view.Name, scale_int
        )
        self.tb_offset_mm.Text = u"{}".format(auto_offset_mm)
        self.tb_spacing_mm.Text = u"{}".format(auto_spacing_mm)
        self.txt_scale_hint.Text = (
            u"Tự động theo tỉ lệ View hiện hành (1:{}): khoảng cách 2 lớp = {} mm "
            u"(3.0mm × tỉ lệ; VD: 1:100 → 300mm, 1:200 → 600mm)."
        ).format(scale_int, auto_spacing_mm)

        # Pre-selection scope handling
        if preselected_count > 0:
            self.rb_scope_selected.Content = u"Chỉ các Line đang chọn ({} đường)".format(
                preselected_count
            )
            self.rb_scope_selected.IsChecked = True
        else:
            self.rb_scope_selected.Content = u"Chỉ các Line đang chọn (chưa chọn đường nào)"
            self.rb_scope_selected.IsEnabled = False
            self.rb_scope_view.IsChecked = True

        # Populate Line Style dropdown
        self.cb_line_style.Items.Add(self.ALL_STYLES_LABEL)
        for st_name in line_styles:
            self.cb_line_style.Items.Add(st_name)
        self.cb_line_style.SelectedIndex = 0

        # Populate DimensionType dropdown
        default_label = u"<Mặc định của Revit>"
        self.cb_dim_type.Items.Add(default_label)
        self._dim_type_map[default_label] = None
        selected_idx = 0
        for idx, (name, dt) in enumerate(dim_types):
            self.cb_dim_type.Items.Add(name)
            self._dim_type_map[name] = dt
            if selected_idx == 0 and (u'赤' in name or u'red' in name.lower()):
                selected_idx = idx + 1
        self.cb_dim_type.SelectedIndex = selected_idx

        self.btn_run.Click += self._on_run
        self.btn_cancel.Click += self._on_cancel

    def _parse_positive_float(self, text, label):
        try:
            val = float(text.strip().replace(',', '.'))
            if val > 0.0:
                return val
        except Exception:
            pass
        forms.alert(
            u"Giá trị '{}' không hợp lệ. Vui lòng nhập số dương (mm).".format(label),
            title=u"Auto Dim Cửa / Vách Kính (Line)",
        )
        return None

    def _on_run(self, sender, args):
        inc_doors = bool(self.chk_doors.IsChecked)
        inc_windows = bool(self.chk_windows.IsChecked)
        inc_curtain = bool(self.chk_curtain.IsChecked)
        if not (inc_doors or inc_windows or inc_curtain):
            forms.alert(
                u"Vui lòng chọn ít nhất một loại đối tượng cửa cần dim.",
                title=u"Auto Dim Cửa / Vách Kính (Line)",
            )
            return

        offset_mm = self._parse_positive_float(
            self.tb_offset_mm.Text, u"Khoảng cách từ dim tới cửa"
        )
        if offset_mm is None:
            return

        spacing_mm = self._parse_positive_float(
            self.tb_spacing_mm.Text, u"Khoảng cách giữa 2 lớp dim"
        )
        if spacing_mm is None:
            return

        use_selected = bool(self.rb_scope_selected.IsChecked)
        selected_style = self.cb_line_style.SelectedItem
        if selected_style == self.ALL_STYLES_LABEL:
            line_style_name = None
        else:
            line_style_name = selected_style

        selected_dt_name = self.cb_dim_type.SelectedItem
        self.result = {
            'use_selected': use_selected,
            'line_style_name': line_style_name,
            'include_doors': inc_doors,
            'include_windows': inc_windows,
            'include_curtain': inc_curtain,
            'dim_sliding_clear': bool(self.chk_sliding_clear.IsChecked),
            'dim_multipanel': bool(self.chk_multipanel.IsChecked),
            'merge_collinear': bool(self.chk_merge.IsChecked),
            'add_w_prefix': bool(self.chk_w_prefix.IsChecked),
            'offset_mm': offset_mm,
            'spacing_mm': spacing_mm,
            'dim_type': self._dim_type_map.get(selected_dt_name, None),
        }
        self.Close()

    def _on_cancel(self, sender, args):
        self.result = None
        self.Close()


def main():
    if not is_valid_plan_view(active_view):
        forms.alert(
            u"Vui lòng mở một View Mặt Bằng (Floor Plan / Ceiling Plan / Area Plan) trước khi chạy Auto Dim Cửa / Vách Kính (Line).",
            title=u"Auto Dim Cửa / Vách Kính (Line)",
            exitscript=True,
        )

    preselected_ids = _get_preselected_line_ids()
    line_styles = list_available_line_styles(doc, active_view)
    dim_types = get_linear_dimension_types(doc)
    view_scale = getattr(active_view, 'Scale', 100) or 100
    xaml_path = script.get_bundle_file('ui.xaml')

    win = AutoDimDoorWindowLineWindow(
        xaml_path, dim_types, line_styles, len(preselected_ids), view_scale
    )
    win.ShowDialog()

    if not win.result:
        return

    cfg = win.result
    target_ids = preselected_ids if cfg['use_selected'] else None
    line_ctx = collect_line_view_context(
        doc,
        active_view,
        selected_ids=target_ids,
        line_style_name=cfg['line_style_name'],
    )
    if not line_ctx['lines'] and not line_ctx['grids']:
        forms.alert(
            u"Không tìm thấy đường Line hoặc Grid hợp lệ nào khớp với điều kiện lọc trong View hiện hành.",
            title=u"Auto Dim Cửa / Vách Kính (Line)",
        )
        return

    if not line_ctx['lines'] and (cfg['use_selected'] or cfg['line_style_name'] is not None):
        forms.alert(
            u"Không tìm thấy đường Line thẳng hợp lệ nào khớp với bộ lọc đã chọn trong View hiện hành.",
            title=u"Auto Dim Cửa / Vách Kính (Line)",
        )
        return

    z_elev = get_view_elevation(active_view)
    created_count = 0
    skipped_items = []
    openings_count = 0

    t = DB.Transaction(doc, u"Auto Dim Cửa / Vách Kính (Line)")
    t.Start()
    try:
        door_ctx = collect_door_window_context(doc, active_view, z_elev, cfg)
        openings_count = len(door_ctx['openings'])

        if openings_count == 0:
            t.RollBack()
            forms.alert(
                u"Không tìm thấy Cửa đi / Cửa sổ / Vách kính hợp lệ nào trong View hiện hành.",
                title=u"Auto Dim Cửa / Vách Kính (Line)",
            )
            return

        created_count, skipped_items = run_door_window_line_dims(
            doc, active_view, door_ctx, line_ctx, cfg, z_elev
        )

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        try:
            script.get_output().print_code(traceback.format_exc())
        except Exception:
            pass
        forms.alert(
            u"Đã xảy ra lỗi khi tạo Dimension:\n{}".format(ex),
            title=u"Auto Dim Cửa / Vách Kính (Line)",
        )
        return

    msg = (
        u"Hoàn tất Auto Dim Cửa / Vách Kính (Line)!\n"
        u"- Số Line tham chiếu: {}\n"
        u"- Số cửa / vách kính đã xử lý: {}\n"
        u"- Số đường Dim đã tạo: {}\n"
        u"- Số mục bỏ qua: {}"
    ).format(len(line_ctx['lines']), openings_count, created_count, len(skipped_items))

    if skipped_items:
        out = script.get_output()
        out.print_md(u"### Chi tiết các mục bỏ qua (Auto Dim Cửa / Vách Kính - Line)")
        for item_id, reason in skipped_items[:50]:
            out.print_md(u"- Mục `{}`: {}".format(item_id, reason))
        if len(skipped_items) > 50:
            out.print_md(u"... và {} mục khác.".format(len(skipped_items) - 50))

    forms.alert(msg, title=u"Auto Dim Cửa / Vách Kính (Line)")


if __name__ == '__main__':
    main()
