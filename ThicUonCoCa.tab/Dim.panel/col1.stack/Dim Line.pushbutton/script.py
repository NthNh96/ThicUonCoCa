# -*- coding: utf-8 -*-
"""Auto Dim Line add-in for Revit 2024 (pyRevit 7.0)."""
from __future__ import division, print_function

import os
import sys
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from pyrevit import revit, DB, forms, script

from revit_compat import (
    get_id_val,
    get_linear_dimension_types,
    get_view_elevation,
    is_valid_plan_view,
    mm_to_feet,
)
from line_analysis import (
    _is_target_line_element,
    collect_line_view_context,
    list_available_line_styles,
)
from line_dim_engine import run_auto_dim_lines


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


class AutoDimLineWindow(forms.WPFWindow):
    """Configuration dialog for Auto Dim Line."""

    ALL_STYLES_LABEL = u"<Tất cả Detail / Model Line>"

    def __init__(self, xaml_path, dim_types, line_styles, preselected_count):
        super(AutoDimLineWindow, self).__init__(xaml_path)
        self.result = None
        self._dim_type_map = {}

        view_scale = 100
        try:
            if active_view.Scale and active_view.Scale > 0:
                view_scale = int(active_view.Scale)
        except Exception:
            view_scale = 100

        self.txt_status.Text = u"View hiện hành: {} (1:{}) • Revit 2024 • pyRevit 7.0".format(
            active_view.Name, view_scale
        )

        # Scale-aware defaults: offset = 8mm on paper, layer spacing = 3mm on paper
        self.tb_offset_mm.Text = u"{}".format(int(round(8.0 * view_scale)))
        self.tb_spacing_mm.Text = u"{}".format(int(round(3.0 * view_scale)))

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
        self.cb_dim_type.Items.Add(u"<Mặc định của Revit>")
        self._dim_type_map[u"<Mặc định của Revit>"] = None
        for name, dt in dim_types:
            self.cb_dim_type.Items.Add(name)
            self._dim_type_map[name] = dt
        self.cb_dim_type.SelectedIndex = 0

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
            title=u"Auto Dim Line",
        )
        return None

    def _on_run(self, sender, args):
        offset_mm = self._parse_positive_float(
            self.tb_offset_mm.Text, u"Khoảng cách offset"
        )
        if offset_mm is None:
            return
        spacing_mm = self._parse_positive_float(
            self.tb_spacing_mm.Text, u"Khoảng cách 2 lớp dim"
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
            u"Vui lòng mở một View Mặt Bằng (Floor Plan / Ceiling Plan / Area Plan) trước khi chạy Auto Dim Line.",
            title=u"Auto Dim Line",
            exitscript=True,
        )

    preselected_ids = _get_preselected_line_ids()
    line_styles = list_available_line_styles(doc, active_view)
    dim_types = get_linear_dimension_types(doc)
    xaml_path = script.get_bundle_file('ui.xaml')

    win = AutoDimLineWindow(xaml_path, dim_types, line_styles, len(preselected_ids))
    win.ShowDialog()

    if not win.result:
        return

    cfg = win.result
    target_ids = preselected_ids if cfg['use_selected'] else None
    ctx = collect_line_view_context(
        doc,
        active_view,
        selected_ids=target_ids,
        line_style_name=cfg['line_style_name'],
    )
    if not ctx['lines']:
        forms.alert(
            u"Không tìm thấy đường Line thẳng hợp lệ nào khớp với điều kiện lọc trong View hiện hành.",
            title=u"Auto Dim Line",
        )
        return

    offset_ft = mm_to_feet(cfg['offset_mm'])
    spacing_ft = mm_to_feet(cfg['spacing_mm'])
    dim_type = cfg['dim_type']
    z_elev = get_view_elevation(active_view)

    created_count = 0
    skipped_items = []

    t = DB.Transaction(doc, u"Auto Dim Line")
    t.Start()
    try:
        created_count, skipped_items = run_auto_dim_lines(
            doc, active_view, ctx, offset_ft, spacing_ft, dim_type, z_elev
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
            title=u"Auto Dim Line",
        )
        return

    msg = u"Hoàn tất Auto Dim Line!\n- Số đường Dim đã tạo: {}\n- Số mục bỏ qua: {}".format(
        created_count, len(skipped_items)
    )
    if skipped_items:
        out = script.get_output()
        out.print_md(u"### Chi tiết các mục bỏ qua (Auto Dim Line)")
        for item_idx, reason in skipped_items[:50]:
            out.print_md(u"- Mục `{}`: {}".format(item_idx, reason))
        if len(skipped_items) > 50:
            out.print_md(u"... và {} mục khác.".format(len(skipped_items) - 50))

    forms.alert(msg, title=u"Auto Dim Line")


if __name__ == '__main__':
    main()
