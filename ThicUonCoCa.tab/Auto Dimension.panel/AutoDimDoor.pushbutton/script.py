# -*- coding: utf-8 -*-
"""Auto Dim Door add-in for Revit 2024 (pyRevit 7.0)."""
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
    get_door_center_t_ref,
    get_door_facing_side_sign,
    get_door_jamb_t_refs,
    get_door_width_approx,
    get_wall_line_info,
    get_wall_outermost_end_refs,
    normalize_xy,
)
from dim_engine import (
    build_parallel_dim_line,
    create_linear_dimension,
)


doc = revit.doc
uidoc = revit.uidoc
active_view = doc.ActiveView


class AutoDimDoorWindow(forms.WPFWindow):
    """Configuration dialog for Auto Dim Door."""

    def __init__(self, xaml_path, dim_types, preselected_count):
        super(AutoDimDoorWindow, self).__init__(xaml_path)
        self.result = None
        self._dim_type_map = {}

        if preselected_count > 0:
            self.txt_status.Text = u"Đang chọn sẵn {} cửa • View: {}".format(
                preselected_count, active_view.Name
            )
        else:
            self.txt_status.Text = u"View hiện tại: {} (Revit 2024)".format(
                active_view.Name
            )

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
            title=u"Auto Dim Cửa",
        )
        return None

    def _on_run(self, sender, args):
        offset_mm = self._parse_positive_float(
            self.tb_offset_mm.Text, u"Khoảng cách Offset"
        )
        if offset_mm is None:
            return

        if self.rb_mode_chain_jamb.IsChecked:
            mode = 'chain_jamb'
        elif self.rb_mode_chain_center.IsChecked:
            mode = 'chain_center'
        else:
            mode = 'width_only'

        scope = 'view' if self.rb_scope_view.IsChecked else 'pick'
        selected_dt_name = self.cb_dim_type.SelectedItem

        self.result = {
            'scope': scope,
            'mode': mode,
            'follow_facing': bool(self.chk_follow_facing.IsChecked),
            'flip_side': bool(self.chk_flip_side.IsChecked),
            'offset_mm': offset_mm,
            'dim_type': self._dim_type_map.get(selected_dt_name, None),
        }
        self.Close()

    def _on_cancel(self, sender, args):
        self.result = None
        self.Close()


def collect_doors_in_view():
    """Return all Door FamilyInstances visible in the active view."""
    return list(
        DB.FilteredElementCollector(doc, active_view.Id)
        .OfCategory(DB.BuiltInCategory.OST_Doors)
        .WhereElementIsNotElementType()
        .ToElements()
    )


def pick_doors_interactively():
    """Prompt the user to pick doors on screen."""
    try:
        refs = uidoc.Selection.PickObjects(
            UI.Selection.ObjectType.Element,
            CategorySelectionFilter(DB.BuiltInCategory.OST_Doors),
            u"Chọn các cửa cần Dim rồi nhấn Finish",
        )
        return [doc.GetElement(r.ElementId) for r in refs]
    except Exception:
        return []


def _build_unhosted_door_frame(door):
    """Build a local wall-like frame for an unhosted door using Hand/Facing orientations."""
    loc = door.Location
    if not isinstance(loc, DB.LocationPoint):
        return None
    pt = loc.Point
    dir_vec = normalize_xy(door.HandOrientation) if hasattr(door, 'HandOrientation') else None
    if dir_vec is None:
        return None
    if dir_vec.X < -1e-6 or (abs(dir_vec.X) <= 1e-6 and dir_vec.Y < 0.0):
        dir_vec = dir_vec.Negate()

    normal_vec = normalize_xy(door.FacingOrientation) if hasattr(door, 'FacingOrientation') else None
    if normal_vec is None or abs(normal_vec.DotProduct(dir_vec)) > 0.05:
        normal_vec = DB.XYZ(-dir_vec.Y, dir_vec.X, 0.0)

    half_w = get_door_width_approx(door) * 0.5
    return {
        'wall': None,
        'p0': pt - dir_vec * half_w,
        'p1': pt + dir_vec * half_w,
        'dir_vec': dir_vec,
        'normal_vec': normal_vec,
        'length': half_w * 2.0,
        'width': mm_to_feet(150.0),
        'is_curtain': False,
        'z': pt.Z,
    }


def dim_doors(target_doors, cfg):
    """Execute door dimensioning inside a single Revit Transaction."""
    offset_ft = mm_to_feet(cfg['offset_mm'])
    flip_sign = -1.0 if cfg['flip_side'] else 1.0
    follow_facing = cfg['follow_facing']
    dim_type = cfg['dim_type']
    mode = cfg['mode']
    z_elev = get_view_elevation(active_view)

    created_count = 0
    skipped_items = []

    # Group doors by host wall id
    host_groups = {}
    unhosted_doors = []

    for door in target_doors:
        host = getattr(door, 'Host', None)
        if isinstance(host, DB.Wall):
            wid = get_id_val(host.Id)
            if wid not in host_groups:
                host_groups[wid] = {'wall': host, 'doors': []}
            host_groups[wid]['doors'].append(door)
        else:
            unhosted_doors.append(door)

    t = DB.Transaction(doc, u"Auto Dim Cửa")
    t.Start()
    try:
        # 1. Process doors hosted on Walls
        for wid, group in host_groups.items():
            host_wall = group['wall']
            doors = group['doors']
            wall_info = get_wall_line_info(host_wall)

            if wall_info is None:
                for d in doors:
                    skipped_items.append((get_id_val(d.Id), u"Tường chủ là tường cong hoặc không hợp lệ"))
                continue

            p0 = wall_info['p0']
            p1 = wall_info['p1']
            dir_vec = wall_info['dir_vec']

            facing_sign = get_door_facing_side_sign(doors, wall_info) if follow_facing else 1.0
            normal_vec = wall_info['normal_vec'] * (facing_sign * flip_sign)
            total_offset = wall_info['width'] * 0.5 + offset_ft

            if mode == 'width_only':
                for door in doors:
                    did = get_id_val(door.Id)
                    jamb_refs = get_door_jamb_t_refs(door, host_wall, wall_info, view=active_view)
                    if len(jamb_refs) < 2:
                        skipped_items.append((did, u"Không tìm thấy mặt Left/Right hoặc mép ô cửa"))
                        continue

                    door_pt = door.Location.Point
                    half_w = get_door_width_approx(door) * 0.5
                    dp0 = door_pt - dir_vec * half_w
                    dp1 = door_pt + dir_vec * half_w

                    door_facing_sign = (
                        get_door_facing_side_sign([door], wall_info) if follow_facing else 1.0
                    )
                    door_normal = wall_info['normal_vec'] * (door_facing_sign * flip_sign)
                    dim_line = build_parallel_dim_line(
                        dp0, dp1, dir_vec, door_normal, total_offset, z_elev
                    )
                    dim, err = create_linear_dimension(
                        doc, active_view, dim_line, jamb_refs, dim_type=dim_type
                    )
                    if dim is not None:
                        created_count += 1
                    else:
                        skipped_items.append((did, err))

            elif mode in ('chain_jamb', 'chain_center'):
                wall_ends = get_wall_outermost_end_refs(host_wall, wall_info, view=active_view)
                chain_refs = list(wall_ends)
                valid_doors = 0

                for door in doors:
                    did = get_id_val(door.Id)
                    if mode == 'chain_jamb':
                        jamb_refs = get_door_jamb_t_refs(
                            door, host_wall, wall_info, view=active_view
                        )
                        if len(jamb_refs) >= 2:
                            chain_refs.extend(jamb_refs)
                            valid_doors += 1
                        else:
                            skipped_items.append((did, u"Không lấy được 2 mép cửa (Left/Right)"))
                    else:
                        c_ref = get_door_center_t_ref(door, p0, dir_vec)
                        if c_ref is not None:
                            chain_refs.append(c_ref)
                            valid_doors += 1
                        else:
                            skipped_items.append((did, u"Family cửa không có mặt tim CenterLeftRight"))

                if valid_doors == 0:
                    continue

                if len(chain_refs) < 2:
                    skipped_items.append(
                        (wid, u"Tường chủ không đủ mặt đầu tường để định vị cửa")
                    )
                    continue

                dim_line = build_parallel_dim_line(
                    p0, p1, dir_vec, normal_vec, total_offset, z_elev
                )
                dim, err = create_linear_dimension(
                    doc, active_view, dim_line, chain_refs, dim_type=dim_type
                )
                if dim is not None:
                    created_count += 1
                else:
                    skipped_items.append((wid, u"Lỗi Dim tường {}: {}".format(wid, err)))

        # 2. Process unhosted doors (only width_only supported)
        for door in unhosted_doors:
            did = get_id_val(door.Id)
            if mode != 'width_only':
                skipped_items.append((did, u"Cửa không gắn trên tường (chỉ hỗ trợ Dim bề rộng)"))
                continue
            frame = _build_unhosted_door_frame(door)
            if frame is None:
                skipped_items.append((did, u"Không xác định được hướng cửa"))
                continue
            jamb_refs = get_door_jamb_t_refs(door, None, frame, view=active_view)
            if len(jamb_refs) < 2:
                skipped_items.append((did, u"Family cửa không có Reference Left/Right"))
                continue
            normal_vec = frame['normal_vec'] * flip_sign
            dim_line = build_parallel_dim_line(
                frame['p0'], frame['p1'], frame['dir_vec'], normal_vec, offset_ft, z_elev
            )
            dim, err = create_linear_dimension(
                doc, active_view, dim_line, jamb_refs, dim_type=dim_type
            )
            if dim is not None:
                created_count += 1
            else:
                skipped_items.append((did, err))

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert(
            u"Đã xảy ra lỗi khi tạo Dimension cửa:\n{}".format(ex),
            title=u"Auto Dim Cửa",
        )
        return None, None

    return created_count, skipped_items


def main():
    if not is_valid_plan_view(active_view):
        forms.alert(
            u"Vui lòng mở một View Mặt Bằng (Floor Plan / Ceiling Plan / Area Plan) trước khi chạy Auto Dim Cửa.",
            title=u"Auto Dim Cửa",
            exitscript=True,
        )

    preselected = get_selected_elements_by_category(
        uidoc, doc, DB.BuiltInCategory.OST_Doors
    )
    dim_types = get_linear_dimension_types(doc)

    xaml_path = script.get_bundle_file('ui.xaml')
    win = AutoDimDoorWindow(xaml_path, dim_types, len(preselected))
    win.ShowDialog()

    if not win.result:
        return

    cfg = win.result
    if cfg['scope'] == 'view':
        target_doors = collect_doors_in_view()
    else:
        target_doors = preselected if preselected else pick_doors_interactively()

    if not target_doors:
        forms.alert(
            u"Không có cửa nào được chọn để Dim.",
            title=u"Auto Dim Cửa",
        )
        return

    created_count, skipped_items = dim_doors(target_doors, cfg)
    if created_count is None:
        return

    msg = u"Hoàn tất Auto Dim Cửa!\n- Số đường Dim đã tạo: {}\n- Số mục bỏ qua: {}".format(
        created_count, len(skipped_items)
    )
    if skipped_items:
        out = script.get_output()
        out.print_md(u"### Chi tiết các cửa bỏ qua (Auto Dim Cửa)")
        for eid, reason in skipped_items[:50]:
            out.print_md(u"- Element ID `{}`: {}".format(eid, reason))
        if len(skipped_items) > 50:
            out.print_md(u"... và {} mục khác.".format(len(skipped_items) - 50))

    forms.alert(msg, title=u"Auto Dim Cửa")


if __name__ == '__main__':
    main()
