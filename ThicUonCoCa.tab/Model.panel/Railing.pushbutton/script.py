# -*- coding: utf-8 -*-
"""Create & Update Railing along interior finish faces of walls in selected Rooms
while preserving Dimensions & Tags (Revit 2024 / pyRevit 7.0).
"""
from __future__ import division, print_function

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Windows import (
    CornerRadius,
    FontWeights,
    GridLength,
    GridUnitType,
    HorizontalAlignment,
    MessageBox,
    Thickness,
    VerticalAlignment,
)
from System.Windows.Controls import (
    Border,
    CheckBox,
    ColumnDefinition,
    ComboBox,
    Grid,
    TextBlock,
    TextBox,
)
from System.Windows.Input import Key
from System.Windows.Media import Color, SolidColorBrush

from Autodesk.Revit.DB import (
    BuiltInCategory,
    ElementId,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

from pyrevit import forms, revit, script

from railing_config import load_railing_settings, save_railing_settings
from railing_engine import (
    DEFAULT_DOOR_CLEARANCE_MM,
    DEFAULT_WINDOW_SILL_MAX_MM,
    collect_rooms_for_view,
    compute_room_railing_targets,
    find_default_railing_type_name,
    get_active_level_id,
    get_id_val,
    get_railing_types,
    get_room_label,
)
from railing_sync import (
    execute_railing_sync_tasks,
    inspect_railing_targets,
)


doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()


def _brush(r, g, b):
    return SolidColorBrush(Color.FromRgb(r, g, b))


_BRUSH_ZEBRA = _brush(249, 250, 251)
_BRUSH_WHITE = _brush(255, 255, 255)
_BRUSH_BORDER = _brush(229, 231, 235)
_BRUSH_NEW_BG = _brush(252, 227, 238)
_BRUSH_NEW_FG = _brush(184, 13, 87)
_BRUSH_UPD_BG = _brush(254, 243, 199)
_BRUSH_UPD_FG = _brush(180, 83, 9)
_BRUSH_OK_BG = _brush(209, 250, 229)
_BRUSH_OK_FG = _brush(27, 110, 94)
_BRUSH_DOOR_BG = _brush(236, 253, 245)
_BRUSH_DOOR_FG = _brush(27, 110, 94)
_BRUSH_NODOOR_BG = _brush(243, 244, 246)
_BRUSH_NODOOR_FG = _brush(107, 114, 128)


class RoomOrTagFilter(ISelectionFilter):
    def AllowElement(self, elem):
        try:
            if elem is None or elem.Category is None:
                return False
            cat_val = get_id_val(elem.Category.Id)
            return cat_val in (
                int(BuiltInCategory.OST_Rooms),
                int(BuiltInCategory.OST_RoomTags),
            )
        except Exception:
            return False

    def AllowReference(self, ref, pt):
        return False


def _pick_room_ids_interactive():
    try:
        refs = uidoc.Selection.PickObjects(
            ObjectType.Element,
            RoomOrTagFilter(),
            u"Chọn các Room hoặc Room Tag để tạo / cập nhật Railing (Ctrl thêm, Shift bớt), sau đó bấm Finish",
        )
        return [r.ElementId for r in refs]
    except OperationCanceledException:
        return None
    except Exception:
        return None


def _fmt_mm(val):
    try:
        f = float(val)
        if abs(f - round(f)) < 0.05:
            return u"{}".format(int(round(f)))
        return u"{:.1f}".format(f)
    except Exception:
        return u"0"


def _parse_float(text, fallback):
    try:
        return float((text or u"").strip().replace(u",", u"."))
    except Exception:
        return float(fallback)


class AutoRailingWindow(forms.WPFWindow):
    def __init__(self, xaml_path, active_view, railing_type_map, settings, picked_ids=None):
        super(AutoRailingWindow, self).__init__(xaml_path)
        self.active_view = active_view
        self.railing_type_map = railing_type_map
        self.railing_type_names = list(railing_type_map.keys())
        self.picked_ids = picked_ids

        self.action = None
        self.result_tasks = []
        self.result_clearance_mm = float(settings.get("door_clearance_mm", DEFAULT_DOOR_CLEARANCE_MM))
        self.result_sill_mm = float(settings.get("window_sill_max_mm", DEFAULT_WINDOW_SILL_MAX_MM))
        self.targets = []
        self.status_by_idx = {}
        self.failed_rooms = []
        self.row_controls = []

        # Populate bulk Railing Type dropdown
        for tname in self.railing_type_names:
            self.cb_bulk_type.Items.Add(tname)
        pref_name = find_default_railing_type_name(
            self.railing_type_names,
            settings.get("default_railing_type_name", u""),
        )
        if pref_name is not None:
            self.cb_bulk_type.SelectedItem = pref_name
        elif self.cb_bulk_type.Items.Count > 0:
            self.cb_bulk_type.SelectedIndex = 0

        self.tb_door_clearance.Text = _fmt_mm(self.result_clearance_mm)
        self.tb_bulk_offset.Text = _fmt_mm(settings.get("default_base_offset_mm", 0.0))
        self.chk_low_windows.IsChecked = bool(settings.get("include_low_windows", False))
        self.tb_window_sill.Text = _fmt_mm(self.result_sill_mm)
        self._update_sill_enabled()

        # Bind events (auto-recompute on Enter / LostFocus / checkbox toggle)
        self.btn_apply_bulk.Click += self._on_apply_bulk
        self.chk_low_windows.Checked += self._on_low_windows_toggled
        self.chk_low_windows.Unchecked += self._on_low_windows_toggled
        self.tb_door_clearance.LostFocus += self._on_numeric_param_changed
        self.tb_door_clearance.KeyDown += self._on_numeric_keydown
        self.tb_window_sill.LostFocus += self._on_numeric_param_changed
        self.tb_window_sill.KeyDown += self._on_numeric_keydown
        self.btn_pick_rooms.Click += self._on_pick_rooms
        self.btn_select_all.Click += self._on_select_all
        self.btn_select_none.Click += self._on_select_none
        self.btn_select_changed.Click += self._on_select_changed
        self.btn_reset_all_rooms.Click += self._on_reset_all_rooms
        self.btn_run.Click += self._on_run
        self.btn_cancel.Click += self._on_cancel

        self._recompute_and_render()

    def _update_sill_enabled(self):
        self.tb_window_sill.IsEnabled = bool(self.chk_low_windows.IsChecked)

    def _collect_settings_dict(self):
        clearance = max(0.0, _parse_float(self.tb_door_clearance.Text, DEFAULT_DOOR_CLEARANCE_MM))
        sill_mm = max(0.0, _parse_float(self.tb_window_sill.Text, DEFAULT_WINDOW_SILL_MAX_MM))
        base_off = _parse_float(self.tb_bulk_offset.Text, 0.0)
        return {
            "default_railing_type_name": self.cb_bulk_type.SelectedItem or u"",
            "door_clearance_mm": clearance,
            "default_base_offset_mm": base_off,
            "include_low_windows": bool(self.chk_low_windows.IsChecked),
            "window_sill_max_mm": sill_mm,
        }

    def _on_low_windows_toggled(self, sender, args):
        self._update_sill_enabled()
        self._recompute_and_render()

    def _on_numeric_keydown(self, sender, args):
        if args.Key == Key.Enter:
            args.Handled = True
            self._check_and_recompute_if_changed()

    def _on_numeric_param_changed(self, sender, args):
        self._check_and_recompute_if_changed()

    def _check_and_recompute_if_changed(self):
        new_clr = max(0.0, _parse_float(self.tb_door_clearance.Text, self.result_clearance_mm))
        new_sill = max(0.0, _parse_float(self.tb_window_sill.Text, self.result_sill_mm))
        clr_changed = abs(new_clr - self.result_clearance_mm) > 0.1
        sill_changed = bool(self.chk_low_windows.IsChecked) and abs(new_sill - self.result_sill_mm) > 0.1
        if clr_changed or sill_changed:
            self._recompute_and_render()

    def _on_reset_all_rooms(self, sender, args):
        self.picked_ids = None
        self._recompute_and_render()

    def _on_apply_bulk(self, sender, args):
        sel_type = self.cb_bulk_type.SelectedItem
        off_txt = self.tb_bulk_offset.Text.strip()
        for r in self.row_controls:
            if sel_type is not None:
                r["cmb_type"].SelectedItem = sel_type
            r["txt_offset"].Text = off_txt
        self._check_and_recompute_if_changed()

    def _snapshot_row_choices(self):
        snap = {}
        for r in self.row_controls:
            snap[r["target"].label] = {
                "checked": bool(r["chk_row"].IsChecked),
                "type_name": r["cmb_type"].SelectedItem,
                "offset_txt": r["txt_offset"].Text,
            }
        return snap

    def _recompute_and_render(self):
        prev_choices = self._snapshot_row_choices()
        clearance_mm = max(0.0, _parse_float(self.tb_door_clearance.Text, DEFAULT_DOOR_CLEARANCE_MM))
        sill_mm = max(0.0, _parse_float(self.tb_window_sill.Text, DEFAULT_WINDOW_SILL_MAX_MM))
        self.result_clearance_mm = clearance_mm
        self.result_sill_mm = sill_mm

        inc_rooms, _ = collect_rooms_for_view(
            doc, self.active_view, [], preselected_ids=self.picked_ids
        )

        self.targets, self.failed_rooms = compute_room_railing_targets(
            doc,
            self.active_view,
            inc_rooms,
            door_clearance_mm=clearance_mm,
            include_low_windows=bool(self.chk_low_windows.IsChecked),
            window_sill_max_mm=sill_mm,
            include_columns=True,
            include_separators=True,
        )

        bulk_type = self.cb_bulk_type.SelectedItem or (
            self.railing_type_names[0] if self.railing_type_names else None
        )
        bulk_off = _parse_float(self.tb_bulk_offset.Text, 0.0)
        self.status_by_idx = inspect_railing_targets(
            doc, self.targets, bulk_type_name=bulk_type, bulk_offset_mm=bulk_off
        )

        lvl_id = get_active_level_id(doc, self.active_view)
        lvl = doc.GetElement(lvl_id) if lvl_id != ElementId.InvalidElementId else None
        lvl_name = lvl.Name if lvl is not None else u"?"
        src_txt = u"Room đã chọn thủ công" if self.picked_ids else u"Tất cả Room trên Level"
        total_chains = sum(len(t.chains) for t in self.targets)
        sill_txt = u" | Tránh cửa sổ Sill <= {} mm".format(_fmt_mm(sill_mm)) if bool(self.chk_low_windows.IsChecked) else u""
        self.txt_status.Text = (
            u"View: {} | Level: {} | Nguồn: {} ({} Room, {} đoạn Railing, cách cửa {} mm{})"
            .format(
                self.active_view.Name,
                lvl_name,
                src_txt,
                len(self.targets),
                total_chains,
                _fmt_mm(clearance_mm),
                sill_txt,
            )
        )

        self._render_table(prev_choices=prev_choices)

    def _setup_grid_columns(self, grid):
        widths = [
            GridLength(28),
            GridLength(195),
            GridLength(106),
            GridLength(155),
            GridLength(72),
            GridLength(1, GridUnitType.Star),
            GridLength(82),
        ]
        for w in widths:
            cd = ColumnDefinition()
            cd.Width = w
            grid.ColumnDefinitions.Add(cd)

    def _build_header(self):
        self.grd_header.Children.Clear()
        self.grd_header.ColumnDefinitions.Clear()
        self._setup_grid_columns(self.grd_header)

        headers = [
            u"",
            u"Room / Vùng",
            u"Trạng thái",
            u"Đoạn / Cửa tránh",
            u"Tổng dài",
            u"Loại Railing (Railing Type)",
            u"Base Offset",
        ]
        for idx, title in enumerate(headers):
            tb = TextBlock()
            tb.Text = title
            tb.FontWeight = FontWeights.SemiBold
            tb.VerticalAlignment = VerticalAlignment.Center
            tb.Margin = Thickness(2, 0, 6, 0)
            Grid.SetColumn(tb, idx)
            self.grd_header.Children.Add(tb)

    def _render_table(self, prev_choices=None):
        self._build_header()
        self.pnl_rows.Children.Clear()
        self.row_controls = []
        prev_choices = prev_choices or {}

        bulk_type = self.cb_bulk_type.SelectedItem or (
            self.railing_type_names[0] if self.railing_type_names else None
        )
        bulk_off_txt = self.tb_bulk_offset.Text.strip() or u"0"

        for idx, target in enumerate(self.targets):
            saved = prev_choices.get(target.label)
            st = self.status_by_idx.get(idx, {})
            state_txt = st.get("state", u"Tạo mới")
            if state_txt == u"Đã khớp":
                st_bg, st_fg = _BRUSH_OK_BG, _BRUSH_OK_FG
            elif state_txt == u"Cần cập nhật":
                st_bg, st_fg = _BRUSH_UPD_BG, _BRUSH_UPD_FG
            else:
                st_bg, st_fg = _BRUSH_NEW_BG, _BRUSH_NEW_FG

            border = Border()
            border.Background = _BRUSH_ZEBRA if (idx % 2 == 1) else _BRUSH_WHITE
            border.BorderBrush = _BRUSH_BORDER
            border.BorderThickness = Thickness(0, 0, 0, 1)
            border.Padding = Thickness(4, 4, 4, 4)

            grid = Grid()
            self._setup_grid_columns(grid)

            chk_row = CheckBox()
            chk_row.IsChecked = saved["checked"] if saved is not None else True
            chk_row.VerticalAlignment = VerticalAlignment.Center
            chk_row.HorizontalAlignment = HorizontalAlignment.Center
            chk_row.Checked += self._update_summary
            chk_row.Unchecked += self._update_summary
            Grid.SetColumn(chk_row, 0)
            grid.Children.Add(chk_row)

            lbl = TextBlock()
            lbl.Text = target.label
            lbl.FontWeight = FontWeights.SemiBold
            lbl.VerticalAlignment = VerticalAlignment.Center
            lbl.Margin = Thickness(2, 0, 8, 0)
            lbl.ToolTip = u"{} | Tạo mới: {} • Cập nhật giữ Dim: {} • Đã khớp: {} • Thừa: {}".format(
                target.label,
                st.get("create_count", 0),
                st.get("update_count", 0),
                st.get("unchanged_count", 0),
                len(st.get("orphan_items", [])),
            )
            Grid.SetColumn(lbl, 1)
            grid.Children.Add(lbl)

            st_badge = Border()
            st_badge.Background = st_bg
            st_badge.CornerRadius = CornerRadius(3)
            st_badge.Padding = Thickness(6, 2, 6, 2)
            st_badge.HorizontalAlignment = HorizontalAlignment.Left
            st_badge.VerticalAlignment = VerticalAlignment.Center
            st_lbl = TextBlock()
            st_lbl.Text = state_txt
            st_lbl.Foreground = st_fg
            st_lbl.FontSize = 11.5
            st_lbl.FontWeight = FontWeights.SemiBold
            st_badge.Child = st_lbl
            Grid.SetColumn(st_badge, 2)
            grid.Children.Add(st_badge)

            n_chains = len(target.chains)
            n_doors = len(target.avoided_door_ids)
            info_badge = Border()
            info_badge.Background = _BRUSH_DOOR_BG if n_doors > 0 else _BRUSH_NODOOR_BG
            info_badge.CornerRadius = CornerRadius(3)
            info_badge.Padding = Thickness(6, 2, 6, 2)
            info_badge.HorizontalAlignment = HorizontalAlignment.Left
            info_badge.VerticalAlignment = VerticalAlignment.Center
            info_lbl = TextBlock()
            if n_doors > 0:
                info_lbl.Text = u"{} đoạn • tránh {} cửa".format(n_chains, n_doors)
                info_lbl.Foreground = _BRUSH_DOOR_FG
            else:
                info_lbl.Text = u"{} đoạn • không có cửa".format(n_chains)
                info_lbl.Foreground = _BRUSH_NODOOR_FG
            info_lbl.FontSize = 11.5
            info_lbl.FontWeight = FontWeights.SemiBold
            info_badge.Child = info_lbl
            Grid.SetColumn(info_badge, 3)
            grid.Children.Add(info_badge)

            len_lbl = TextBlock()
            len_lbl.Text = u"{:.2f} m".format(target.total_length_m)
            len_lbl.VerticalAlignment = VerticalAlignment.Center
            len_lbl.HorizontalAlignment = HorizontalAlignment.Right
            len_lbl.Margin = Thickness(0, 0, 10, 0)
            Grid.SetColumn(len_lbl, 4)
            grid.Children.Add(len_lbl)

            cmb_type = ComboBox()
            cmb_type.Height = 24
            cmb_type.Margin = Thickness(0, 0, 8, 0)
            for tname in self.railing_type_names:
                cmb_type.Items.Add(tname)

            sug_type = st.get("suggested_type_name")
            if saved is not None and saved.get("type_name") in self.railing_type_names:
                row_type = saved["type_name"]
            elif sug_type and sug_type in self.railing_type_names:
                row_type = sug_type
            else:
                row_type = bulk_type

            if row_type and row_type in self.railing_type_names:
                cmb_type.SelectedItem = row_type
            elif cmb_type.Items.Count > 0:
                cmb_type.SelectedIndex = 0
            Grid.SetColumn(cmb_type, 5)
            grid.Children.Add(cmb_type)

            txt_offset = TextBox()
            txt_offset.Height = 24
            txt_offset.HorizontalContentAlignment = HorizontalAlignment.Right
            txt_offset.VerticalContentAlignment = VerticalAlignment.Center
            txt_offset.Padding = Thickness(4, 0, 4, 0)
            if saved is not None:
                txt_offset.Text = saved["offset_txt"]
            elif st.get("matched_count", 0) > 0:
                txt_offset.Text = _fmt_mm(st.get("suggested_offset_mm", 0.0))
            else:
                txt_offset.Text = bulk_off_txt
            Grid.SetColumn(txt_offset, 6)
            grid.Children.Add(txt_offset)

            border.Child = grid
            self.pnl_rows.Children.Add(border)
            self.row_controls.append({
                "idx": idx,
                "target": target,
                "status": st,
                "state_txt": state_txt,
                "actionable": bool(st.get("actionable", True)),
                "chk_row": chk_row,
                "cmb_type": cmb_type,
                "txt_offset": txt_offset,
            })

        self._update_summary()

    def _update_summary(self, sender=None, args=None):
        checked = [r for r in self.row_controls if bool(r["chk_row"].IsChecked)]
        n_new = sum(1 for r in checked if r["state_txt"] == u"Tạo mới")
        n_upd = sum(1 for r in checked if r["state_txt"] == u"Cần cập nhật")
        n_ok = sum(1 for r in checked if r["state_txt"] == u"Đã khớp")
        total_chains = sum(len(r["target"].chains) for r in checked)
        self.txt_summary.Text = (
            u"Đã chọn: {}/{} Room ({} đoạn)  |  Tạo mới: {}  •  Cần cập nhật: {}  •  Đã khớp: {}"
            .format(len(checked), len(self.row_controls), total_chains, n_new, n_upd, n_ok)
        )

    def _on_select_all(self, sender, args):
        for r in self.row_controls:
            r["chk_row"].IsChecked = True
        self._update_summary()

    def _on_select_none(self, sender, args):
        for r in self.row_controls:
            r["chk_row"].IsChecked = False
        self._update_summary()

    def _on_select_changed(self, sender, args):
        for r in self.row_controls:
            r["chk_row"].IsChecked = bool(r["actionable"])
        self._update_summary()

    def _on_pick_rooms(self, sender, args):
        save_railing_settings(self._collect_settings_dict())
        self.action = "pick_rooms"
        self.Close()

    def _on_run(self, sender, args):
        new_clr = _parse_float(self.tb_door_clearance.Text, -1.0)
        if new_clr < 0.0:
            MessageBox.Show(u"Khoảng cách cách khung cửa phải là số >= 0 (mm).", u"Lỗi nhập liệu")
            return
        if bool(self.chk_low_windows.IsChecked):
            new_sill = _parse_float(self.tb_window_sill.Text, -1.0)
            if new_sill < 0.0:
                MessageBox.Show(u"Sill Height muốn tránh phải là số >= 0 (mm).", u"Lỗi nhập liệu")
                return
        self._check_and_recompute_if_changed()

        active_rows = [r for r in self.row_controls if bool(r["chk_row"].IsChecked)]
        if not active_rows:
            MessageBox.Show(u"Hãy tích chọn ít nhất 1 Room để tạo / cập nhật Railing.", u"Thiếu Room")
            return

        tasks = []
        for r in active_rows:
            target = r["target"]
            tname = r["cmb_type"].SelectedItem
            rtype = self.railing_type_map.get(tname)
            if rtype is None:
                MessageBox.Show(
                    u"Room '{}' chưa chọn loại Railing hợp lệ.".format(target.label),
                    u"Thiếu loại Railing",
                )
                return
            try:
                off_mm = float(r["txt_offset"].Text.strip().replace(u",", u"."))
            except Exception:
                MessageBox.Show(
                    u"Base Offset của '{}' phải là số (mm).".format(target.label),
                    u"Lỗi nhập liệu",
                )
                return

            tasks.append({
                "target": target,
                "status": r["status"],
                "type_id": rtype.Id,
                "type_name": tname,
                "offset_mm": off_mm,
            })

        save_railing_settings(self._collect_settings_dict())
        self.result_tasks = tasks
        self.action = "run"
        self.Close()

    def _on_cancel(self, sender, args):
        self.action = "cancel"
        self.Close()


def main():
    active_view = doc.ActiveView
    if active_view is None:
        MessageBox.Show(u"Không tìm thấy View đang mở.", u"Lỗi")
        return

    if get_active_level_id(doc, active_view) == ElementId.InvalidElementId:
        MessageBox.Show(
            u"View hiện tại '{}' không gắn với Level.\n"
            u"Vui lòng mở Floor Plan (VD: 作業1FL) rồi chạy lại.".format(active_view.Name),
            u"View không hợp lệ",
        )
        return

    railing_type_map = get_railing_types(doc)
    if not railing_type_map:
        MessageBox.Show(
            u"Dự án chưa có loại Railing Type nào.\n"
            u"Hãy tạo hoặc load ít nhất 1 Railing Type trước khi chạy tool.",
            u"Thiếu Railing Type",
        )
        return

    xaml_path = os.path.join(_HERE, "ui.xaml")

    # Use current Revit preselection if user already selected Rooms / RoomTags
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

    while True:
        settings = load_railing_settings()
        win = AutoRailingWindow(
            xaml_path, active_view, railing_type_map, settings, picked_ids=picked_ids
        )
        win.ShowDialog()

        if win.action == "pick_rooms":
            new_picked = _pick_room_ids_interactive()
            if new_picked is not None:
                picked_ids = new_picked if len(new_picked) > 0 else None
            continue

        if win.action != "run" or not win.result_tasks:
            return

        try:
            summary = execute_railing_sync_tasks(doc, win.result_tasks)
        except Exception as ex:
            MessageBox.Show(u"Lỗi giao dịch Revit:\n{}".format(ex), u"Lỗi")
            return

        if summary["errors"] or win.failed_rooms:
            output.print_md(u"### Chi tiết lỗi / bỏ qua (Railing)")
            for rm, reason in win.failed_rooms:
                output.print_md(u"- Room `{}`: {}".format(get_room_label(rm), reason))
            for err in summary["errors"]:
                output.print_md(u"- {}".format(err))

        MessageBox.Show(
            u"Hoàn tất Tạo / Cập nhật Railing!\n"
            u"- Tạo mới: {} Railing\n"
            u"- Cập nhật trực tiếp (giữ Dim & Tag): {} Railing\n"
            u"- Đã khớp (giữ nguyên): {} Railing\n"
            u"- Xóa Railing thừa: {}\n"
            u"- Dim đã bảo toàn & cập nhật: {}\n"
            u"- Đã tự động tránh: {} cửa / Curtain Wall (cách {} mm) | Lỗi: {}".format(
                summary["created"],
                summary["updated"],
                summary["unchanged"],
                summary["deleted_orphans"],
                summary.get("dims_preserved", 0),
                summary["doors_avoided"],
                _fmt_mm(win.result_clearance_mm),
                len(summary["errors"]),
            ),
            u"Kết quả Tạo / Cập nhật Railing",
        )
        return


if __name__ == "__main__":
    main()
