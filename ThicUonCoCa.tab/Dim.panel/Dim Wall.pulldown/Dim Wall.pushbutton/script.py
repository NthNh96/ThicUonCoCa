# -*- coding: utf-8 -*-
"""Auto Dim Wall add-in for Revit 2024 (pyRevit 7.0)."""
from __future__ import division, print_function

import os
import sys
import traceback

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

        view_scale = 100
        try:
            if active_view.Scale and active_view.Scale > 0:
                view_scale = int(active_view.Scale)
        except Exception:
            view_scale = 100

        self.txt_status.Text = u"View hiện hành: {} (1:{}) • Revit 2024 • pyRevit 7.0".format(
            active_view.Name, view_scale
        )

        # Default spacing between 2 dim layers = 3mm on paper (300mm at 1:100, 600mm at 1:200, ...)
        self._default_th1_offset_mm = u"{}".format(int(round(8.0 * view_scale)))
        self._default_th2_offset_mm = u"{}".format(int(round(3.5 * view_scale)))
        default_spacing_mm = int(round(3.0 * view_scale))
        self.tb_offset_mm.Text = self._default_th1_offset_mm
        self.tb_spacing_mm.Text = u"{}".format(default_spacing_mm)

        # Populate DimensionType dropdown
        self.cb_dim_type.Items.Add(u"<Mặc định của Revit>")
        self._dim_type_map[u"<Mặc định của Revit>"] = None
        for name, dt in dim_types:
            self.cb_dim_type.Items.Add(name)
            self._dim_type_map[name] = dt
        self.cb_dim_type.SelectedIndex = 0
        self._user_picked_ref = False

        self.rb_mode_partition.Checked += self._on_mode_changed
        self.rb_mode_boundary.Checked += self._on_mode_changed
        self.rb_ref_center.Click += self._on_user_ref_click
        self.rb_ref_face.Click += self._on_user_ref_click

        self.btn_run.Click += self._on_run
        self.btn_cancel.Click += self._on_cancel

    def _on_user_ref_click(self, sender, args):
        self._user_picked_ref = True

    def _on_mode_changed(self, sender, args):
        is_boundary = bool(self.rb_mode_boundary.IsChecked)
        if not self._user_picked_ref:
            if is_boundary:
                self.rb_ref_face.IsChecked = True
            else:
                self.rb_ref_center.IsChecked = True
        cur_off = (self.tb_offset_mm.Text or u"").strip()
        if is_boundary and cur_off == self._default_th1_offset_mm:
            self.tb_offset_mm.Text = self._default_th2_offset_mm
        elif (not is_boundary) and cur_off == self._default_th2_offset_mm:
            self.tb_offset_mm.Text = self._default_th1_offset_mm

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

        if self.rb_ref_face.IsChecked:
            ref_mode = 'face'
        else:
            ref_mode = 'center'

        selected_dt_name = self.cb_dim_type.SelectedItem

        self.result = {
            'mode': mode,
            'ref_mode': ref_mode,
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
    ref_mode = cfg['ref_mode']

    created_count = 0
    skipped_items = []

    t = DB.Transaction(doc, u"Auto Dim Tường")
    t.Start()
    try:
        resolver = WallCenterlineRefResolver(doc, active_view)
        resolver.calibrate(ctx['walls'], ctx['grids'], z_elev)

        if mode == 'partition':
            created_count, skipped_items = run_th1_partition_dims(
                doc, active_view, ctx, resolver, offset_ft, spacing_ft, dim_type, z_elev,
                ref_mode=ref_mode,
            )
        else:
            created_count, skipped_items = run_th2_boundary_dims(
                doc, active_view, ctx, resolver, offset_ft, spacing_ft, dim_type, z_elev,
                ref_mode=ref_mode,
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
