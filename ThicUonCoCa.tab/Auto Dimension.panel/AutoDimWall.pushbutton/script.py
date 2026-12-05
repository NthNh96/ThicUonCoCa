# -*- coding: utf-8 -*-
"""Auto Dim Wall add-in for Revit 2024 (pyRevit 7.0)."""
from __future__ import division, print_function

from pyrevit import revit, DB, UI, forms, script

from revit_compat import (
    CategorySelectionFilter,
    get_id_val,
    get_linear_dimension_types,
    get_selected_elements_by_category,
    get_view_elevation,
    is_valid_plan_view,
    mm_to_feet,
)
from geom_utils import (
    get_intersecting_wall_refs,
    get_wall_line_info,
    get_wall_outermost_end_refs,
    get_wall_thickness_t_refs,
)
from dim_engine import (
    build_parallel_dim_line,
    build_perpendicular_dim_line,
    create_linear_dimension,
    deduplicate_t_refs,
)


doc = revit.doc
uidoc = revit.uidoc
active_view = doc.ActiveView


class AutoDimWallWindow(forms.WPFWindow):
    """Configuration dialog for Auto Dim Wall."""

    def __init__(self, xaml_path, dim_types, preselected_count):
        super(AutoDimWallWindow, self).__init__(xaml_path)
        self.result = None
        self._dim_type_map = {}

        if preselected_count > 0:
            self.txt_status.Text = u"Đang chọn sẵn {} tường • View: {}".format(
                preselected_count, active_view.Name
            )
        else:
            self.txt_status.Text = u"View hiện tại: {} (Revit 2024)".format(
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

    def _parse_positive_float(self, text, label, allow_zero=False):
        try:
            val = float(text.strip().replace(',', '.'))
            if allow_zero and val >= 0.0:
                return val
            if not allow_zero and val > 0.0:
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
            self.tb_offset_mm.Text, u"Khoảng cách Offset"
        )
        if offset_mm is None:
            return
        spacing_mm = self._parse_positive_float(
            self.tb_spacing_mm.Text, u"Khoảng cách 2 lớp Dim"
        )
        if spacing_mm is None:
            return
        min_len_mm = self._parse_positive_float(
            self.tb_min_length_mm.Text, u"Chiều dài tường tối thiểu", allow_zero=True
        )
        if min_len_mm is None:
            return

        if self.rb_mode_chain.IsChecked:
            mode = 'chain'
        elif self.rb_mode_thickness.IsChecked:
            mode = 'thickness'
        else:
            mode = 'length'

        scope = 'view' if self.rb_scope_view.IsChecked else 'pick'
        selected_dt_name = self.cb_dim_type.SelectedItem

        self.result = {
            'scope': scope,
            'mode': mode,
            'add_overall': bool(self.chk_add_overall.IsChecked),
            'flip_side': bool(self.chk_flip_side.IsChecked),
            'offset_mm': offset_mm,
            'spacing_mm': spacing_mm,
            'min_length_mm': min_len_mm,
            'dim_type': self._dim_type_map.get(selected_dt_name, None),
        }
        self.Close()

    def _on_cancel(self, sender, args):
        self.result = None
        self.Close()


def collect_walls_in_view():
    """Return all Wall instances visible in the active view."""
    return list(
        DB.FilteredElementCollector(doc, active_view.Id)
        .OfCategory(DB.BuiltInCategory.OST_Walls)
        .WhereElementIsNotElementType()
        .ToElements()
    )


def pick_walls_interactively():
    """Prompt the user to pick walls on screen."""
    try:
        refs = uidoc.Selection.PickObjects(
            UI.Selection.ObjectType.Element,
            CategorySelectionFilter(DB.BuiltInCategory.OST_Walls),
            u"Chọn các tường cần Dim rồi nhấn Finish",
        )
        return [doc.GetElement(r.ElementId) for r in refs]
    except Exception:
        return []


def dim_walls(target_walls, all_view_walls, cfg):
    """Execute wall dimensioning inside a single Revit Transaction."""
    offset_ft = mm_to_feet(cfg['offset_mm'])
    spacing_ft = mm_to_feet(cfg['spacing_mm'])
    min_len_ft = mm_to_feet(cfg['min_length_mm'])
    side_sign = -1.0 if cfg['flip_side'] else 1.0
    dim_type = cfg['dim_type']
    mode = cfg['mode']
    add_overall = cfg['add_overall']
    z_elev = get_view_elevation(active_view)

    created_count = 0
    skipped_items = []

    t = DB.Transaction(doc, u"Auto Dim Tường")
    t.Start()
    try:
        for wall in target_walls:
            wall_id_val = get_id_val(wall.Id)
            info = get_wall_line_info(wall)
            if info is None:
                skipped_items.append((wall_id_val, u"Tường cong hoặc không hợp lệ"))
                continue

            if info['length'] < min_len_ft:
                skipped_items.append((wall_id_val, u"Ngắn hơn chiều dài tối thiểu"))
                continue

            p0 = info['p0']
            p1 = info['p1']
            dir_vec = info['dir_vec']
            normal_vec = info['normal_vec'] * side_sign
            base_offset = info['width'] * 0.5 + offset_ft

            if mode == 'thickness':
                t_refs = get_wall_thickness_t_refs(wall, info)
                if len(t_refs) < 2:
                    skipped_items.append((wall_id_val, u"Không lấy được 2 mặt bề dày tường"))
                    continue
                mid_pt = (p0 + p1) * 0.5
                dim_line = build_perpendicular_dim_line(
                    mid_pt, info['normal_vec'], info['width'] + mm_to_feet(400.0), z_elev
                )
                dim, err = create_linear_dimension(
                    doc, active_view, dim_line, t_refs, dim_type=dim_type
                )
                if dim is not None:
                    created_count += 1
                else:
                    skipped_items.append((wall_id_val, err))

            elif mode == 'length':
                end_refs = get_wall_outermost_end_refs(wall, info, view=active_view)
                if len(end_refs) < 2:
                    skipped_items.append((wall_id_val, u"Không tìm thấy đủ 2 mặt đầu tường"))
                    continue
                dim_line = build_parallel_dim_line(
                    p0, p1, dir_vec, normal_vec, base_offset, z_elev
                )
                dim, err = create_linear_dimension(
                    doc, active_view, dim_line, end_refs, dim_type=dim_type
                )
                if dim is not None:
                    created_count += 1
                else:
                    skipped_items.append((wall_id_val, err))

            elif mode == 'chain':
                end_refs = get_wall_outermost_end_refs(wall, info, view=active_view)
                inter_refs = get_intersecting_wall_refs(
                    wall, info, all_view_walls, view=active_view
                )
                chain_refs = deduplicate_t_refs(doc, end_refs + inter_refs)

                if len(chain_refs) < 2:
                    skipped_items.append((wall_id_val, u"Không đủ mặt tham chiếu tạo chuỗi Dim"))
                    continue

                # Inner chain dimension
                inner_line = build_parallel_dim_line(
                    p0, p1, dir_vec, normal_vec, base_offset, z_elev
                )
                dim_chain, err = create_linear_dimension(
                    doc, active_view, inner_line, chain_refs, dim_type=dim_type
                )
                if dim_chain is not None:
                    created_count += 1
                else:
                    skipped_items.append((wall_id_val, err))
                    continue

                # Optional outer overall wall length dimension (only if chain has > 2 refs)
                if add_overall and len(chain_refs) > 2:
                    overall_refs = [chain_refs[0], chain_refs[-1]]
                    outer_line = build_parallel_dim_line(
                        p0, p1, dir_vec, normal_vec, base_offset + spacing_ft, z_elev
                    )
                    dim_overall, _ = create_linear_dimension(
                        doc, active_view, outer_line, overall_refs, dim_type=dim_type
                    )
                    if dim_overall is not None:
                        created_count += 1

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert(
            u"Đã xảy ra lỗi khi tạo Dimension:\n{}".format(ex),
            title=u"Auto Dim Tường",
        )
        return None, None

    return created_count, skipped_items


def main():
    if not is_valid_plan_view(active_view):
        forms.alert(
            u"Vui lòng mở một View Mặt Bằng (Floor Plan / Ceiling Plan / Area Plan) trước khi chạy Auto Dim Tường.",
            title=u"Auto Dim Tường",
            exitscript=True,
        )

    preselected = get_selected_elements_by_category(
        uidoc, doc, DB.BuiltInCategory.OST_Walls
    )
    dim_types = get_linear_dimension_types(doc)

    xaml_path = script.get_bundle_file('ui.xaml')
    win = AutoDimWallWindow(xaml_path, dim_types, len(preselected))
    win.ShowDialog()

    if not win.result:
        return

    cfg = win.result
    all_view_walls = collect_walls_in_view()

    if cfg['scope'] == 'view':
        target_walls = all_view_walls
    else:
        target_walls = preselected if preselected else pick_walls_interactively()

    if not target_walls:
        forms.alert(
            u"Không có tường nào được chọn để Dim.",
            title=u"Auto Dim Tường",
        )
        return

    created_count, skipped_items = dim_walls(target_walls, all_view_walls, cfg)
    if created_count is None:
        return

    msg = u"Hoàn tất Auto Dim Tường!\n- Số đường Dim đã tạo: {}\n- Số tường bỏ qua: {}".format(
        created_count, len(skipped_items)
    )
    if skipped_items:
        out = script.get_output()
        out.print_md(u"### Chi tiết các tường bỏ qua (Auto Dim Tường)")
        for wid, reason in skipped_items[:50]:
            out.print_md(u"- Wall ID `{}`: {}".format(wid, reason))
        if len(skipped_items) > 50:
            out.print_md(u"... và {} tường khác.".format(len(skipped_items) - 50))

    forms.alert(msg, title=u"Auto Dim Tường")


if __name__ == '__main__':
    main()
