# -*- coding: utf-8 -*-
"""Auto Dim Wall add-in for Revit 2024 (pyRevit 7.0)."""
from __future__ import division, print_function

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from pyrevit import revit, DB, forms, script

from revit_compat import (
    get_linear_dimension_types,
    get_view_elevation,
    is_valid_plan_view,
    mm_to_feet,
)
from wall_analysis import (
    WallCenterlineRefResolver,
    collect_view_context,
)
from wall_dim_th1 import run_th1_partition_dims
from wall_dim_th2 import run_th2_boundary_dims


doc = revit.doc
active_view = doc.ActiveView


class AutoDimWallWindow(forms.WPFWindow):
    """Configuration dialog for Auto Dim Wall."""

    def __init__(self, xaml_path, dim_types):
        super(AutoDimWallWindow, self).__init__(xaml_path)
        self.result = None
        self._dim_type_map = {}

        self.txt_status.Text = u"View hiện hành: {} • Revit 2024 • pyRevit 7.0".format(
            active_view.Name
        )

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
            title=u"Auto Dim Tường",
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

        if self.rb_mode_boundary.IsChecked:
            mode = 'boundary'
        else:
            mode = 'partition'

        selected_dt_name = self.cb_dim_type.SelectedItem

        self.result = {
            'mode': mode,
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
            u"Vui lòng mở một View Mặt Bằng (Floor Plan / Ceiling Plan / Area Plan) trước khi chạy Auto Dim Tường.",
            title=u"Auto Dim Tường",
            exitscript=True,
        )

    dim_types = get_linear_dimension_types(doc)
    xaml_path = script.get_bundle_file('ui.xaml')

    win = AutoDimWallWindow(xaml_path, dim_types)
    win.ShowDialog()

    if not win.result:
        return

    cfg = win.result
    ctx = collect_view_context(doc, active_view)
    if not ctx['walls']:
        forms.alert(
            u"Không tìm thấy tường thẳng hợp lệ nào trong View hiện hành.",
            title=u"Auto Dim Tường",
        )
        return

    offset_ft = mm_to_feet(cfg['offset_mm'])
    spacing_ft = mm_to_feet(cfg['spacing_mm'])
    dim_type = cfg['dim_type']
    z_elev = get_view_elevation(active_view)
    mode = cfg['mode']

    created_count = 0
    skipped_items = []

    t = DB.Transaction(doc, u"Auto Dim Tường")
    t.Start()
    try:
        resolver = WallCenterlineRefResolver(doc, active_view)
        resolver.calibrate(ctx['walls'], ctx['grids'], z_elev)

        if mode == 'partition':
            created_count, skipped_items = run_th1_partition_dims(
                doc, active_view, ctx, resolver, offset_ft, spacing_ft, dim_type, z_elev
            )
        else:
            created_count, skipped_items = run_th2_boundary_dims(
                doc, active_view, ctx, resolver, offset_ft, spacing_ft, dim_type, z_elev
            )

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert(
            u"Đã xảy ra lỗi khi tạo Dimension:\n{}".format(ex),
            title=u"Auto Dim Tường",
        )
        return

    mode_label = (
        u"TH1: Dim khoảng cách các tường ngăn phòng"
        if mode == 'partition'
        else u"TH2: Dim tường biên"
    )
    msg = u"Hoàn tất Auto Dim Tường ({})!\n- Số đường Dim đã tạo: {}\n- Số mục bỏ qua: {}".format(
        mode_label, created_count, len(skipped_items)
    )
    if skipped_items:
        out = script.get_output()
        out.print_md(u"### Chi tiết các mục bỏ qua ({})".format(mode_label))
        for item_idx, reason in skipped_items[:50]:
            out.print_md(u"- Mục `{}`: {}".format(item_idx, reason))
        if len(skipped_items) > 50:
            out.print_md(u"... và {} mục khác.".format(len(skipped_items) - 50))

    forms.alert(msg, title=u"Auto Dim Tường")


if __name__ == '__main__':
    main()
