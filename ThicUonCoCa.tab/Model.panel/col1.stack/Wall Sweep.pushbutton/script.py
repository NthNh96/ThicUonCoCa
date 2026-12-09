# -*- coding: utf-8 -*-
"""Create & Update Wall Sweep around Walls enclosing selected Rooms (Revit 2024 / pyRevit 7.0)."""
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
from System.Windows.Media import Color, SolidColorBrush

from Autodesk.Revit.DB import (
    BuiltInCategory,
    ElementId,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

from pyrevit import forms, revit, script

from sweep_config import load_sweep_settings, save_sweep_settings
from sweep_engine import (
    MODE_VISIBLE_WALLS,
    collect_rooms_for_view,
    compute_room_sweep_targets,
    get_active_level_id,
    get_id_val,
    get_room_label,
    parse_excluded_keywords,
)
from sweep_sync import (
    execute_wall_sweep_tasks,
    find_default_sweep_type_name,
    get_wall_sweep_types,
    inspect_targets_status,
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
            u"Chọn các Room hoặc Room Tag (Ctrl thêm, Shift bớt), sau đó bấm Finish",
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


class WallSweepWindow(forms.WPFWindow):
    def __init__(self, xaml_path, active_view, sweep_type_map, settings, picked_ids=None):
        super(WallSweepWindow, self).__init__(xaml_path)
        self.active_view = active_view
        self.sweep_type_map = sweep_type_map
        self.sweep_type_names = list(sweep_type_map.keys())
        self.picked_ids = picked_ids

        self.action = None
        self.result_tasks = []
        self.result_mode = settings.get("mode", MODE_VISIBLE_WALLS)
        self.result_cleanup = bool(settings.get("cleanup_orphans", True))
        self.targets = []
        self.status_by_idx = {}
        self.failed_rooms = []
        self.excluded_rooms = []
        self.row_controls = []

        # Populate bulk Wall Sweep Type dropdown
        for tname in self.sweep_type_names:
            self.cb_bulk_type.Items.Add(tname)
        pref_name = find_default_sweep_type_name(
            self.sweep_type_names,
            settings.get("default_sweep_type_name", u"幅木 塩ビ H100"),
        )
        if pref_name is not None:
            self.cb_bulk_type.SelectedItem = pref_name
        elif self.cb_bulk_type.Items.Count > 0:
            self.cb_bulk_type.SelectedIndex = 0

        self.tb_bulk_level_off.Text = _fmt_mm(settings.get("default_offset_level_mm", 0.0))
        self.tb_bulk_wall_off.Text = _fmt_mm(settings.get("default_offset_wall_mm", 0.0))

        self.chk_cleanup.IsChecked = bool(settings.get("cleanup_orphans", True))
        self.tb_excluded.Text = settings.get("excluded_keywords_text", u"EV, EPS, PS, AL, 階段室")

        # Bind events
        self.btn_apply_bulk.Click += self._on_apply_bulk
        self.btn_recompute.Click += self._on_recompute
        self.btn_apply_filter.Click += self._on_recompute
        self.btn_select_all.Click += self._on_select_all
        self.btn_select_none.Click += self._on_select_none
        self.btn_select_changed.Click += self._on_select_changed
        self.btn_pick_rooms.Click += self._on_pick_rooms
        self.btn_run.Click += self._on_run
        self.btn_cancel.Click += self._on_cancel

        self._recompute_and_render()

    def _current_mode(self):
        return MODE_VISIBLE_WALLS

    def _collect_settings_dict(self):
        try:
            lvl_off = float(self.tb_bulk_level_off.Text.strip().replace(u",", u"."))
        except Exception:
            lvl_off = 0.0
        try:
            wall_off = float(self.tb_bulk_wall_off.Text.strip().replace(u",", u"."))
        except Exception:
            wall_off = 0.0
        return {
            "mode": MODE_VISIBLE_WALLS,
            "include_columns": True,
            "include_separators": True,
            "excluded_keywords_text": self.tb_excluded.Text or u"",
            "default_sweep_type_name": self.cb_bulk_type.SelectedItem or u"",
            "default_offset_level_mm": lvl_off,
            "default_offset_wall_mm": wall_off,
            "cleanup_orphans": bool(self.chk_cleanup.IsChecked),
        }

    def _on_recompute(self, sender, args):
        self._recompute_and_render()

    def _on_apply_bulk(self, sender, args):
        sel_type = self.cb_bulk_type.SelectedItem
        lvl_txt = self.tb_bulk_level_off.Text.strip()
        wall_txt = self.tb_bulk_wall_off.Text.strip()
        for r in self.row_controls:
            if sel_type is not None:
                r["cmb_type"].SelectedItem = sel_type
            r["txt_lvl_off"].Text = lvl_txt
            r["txt_wall_off"].Text = wall_txt

    def _recompute_and_render(self):
        keywords = parse_excluded_keywords(self.tb_excluded.Text)
        inc_rooms, exc_rooms = collect_rooms_for_view(
            doc, self.active_view, keywords, preselected_ids=self.picked_ids
        )
        self.excluded_rooms = exc_rooms

        self.targets, self.failed_rooms = compute_room_sweep_targets(
            doc,
            self.active_view,
            inc_rooms,
            mode=MODE_VISIBLE_WALLS,
            include_columns=True,
            include_separators=True,
        )

        bulk_type = self.cb_bulk_type.SelectedItem or (self.sweep_type_names[0] if self.sweep_type_names else u"")
        try:
            bulk_lvl = float(self.tb_bulk_level_off.Text.strip().replace(u",", u"."))
        except Exception:
            bulk_lvl = 0.0
        try:
            bulk_wall = float(self.tb_bulk_wall_off.Text.strip().replace(u",", u"."))
        except Exception:
            bulk_wall = 0.0

        self.status_by_idx, _, _ = inspect_targets_status(
            doc, self.targets, bulk_type, bulk_lvl, bulk_wall
        )

        lvl_id = get_active_level_id(doc, self.active_view)
        lvl = doc.GetElement(lvl_id) if lvl_id != ElementId.InvalidElementId else None
        lvl_name = lvl.Name if lvl is not None else u"?"
        src_txt = u"Room đã chọn thủ công" if self.picked_ids else u"Tất cả Room trên Level"
        total_walls = sum(len(t.wall_targets) for t in self.targets)
        self.txt_status.Text = u"View: {} | Level: {} | Nguồn: {} ({} Room, {} mặt tường, {} lỗi)".format(
            self.active_view.Name, lvl_name, src_txt, len(self.targets), total_walls, len(self.failed_rooms)
        )

        if exc_rooms:
            sample = u", ".join(get_room_label(r) for r, _ in exc_rooms[:5])
            if len(exc_rooms) > 5:
                sample += u", ..."
            self.txt_excluded_info.Text = u"Đã bỏ qua {} phòng: {}".format(len(exc_rooms), sample)
        else:
            self.txt_excluded_info.Text = u"Không có phòng nào bị loại trừ."

        self._render_table()

    def _setup_grid_columns(self, grid):
        widths = [
            GridLength(28),
            GridLength(220),
            GridLength(110),
            GridLength(1, GridUnitType.Star),
            GridLength(95),
            GridLength(95),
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
            u"Room / Vùng (số tường)",
            u"Trạng thái",
            u"Kiểu Wall Sweep (Type Name)",
            u"Offset Level",
            u"Offset Wall",
        ]
        for idx, title in enumerate(headers):
            tb = TextBlock()
            tb.Text = title
            tb.FontWeight = FontWeights.SemiBold
            tb.VerticalAlignment = VerticalAlignment.Center
            tb.Margin = Thickness(2, 0, 6, 0)
            Grid.SetColumn(tb, idx)
            self.grd_header.Children.Add(tb)

    def _render_table(self):
        self._build_header()
        self.pnl_rows.Children.Clear()
        self.row_controls = []

        for idx, target in enumerate(self.targets):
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
            chk_row.IsChecked = True
            chk_row.VerticalAlignment = VerticalAlignment.Center
            chk_row.HorizontalAlignment = HorizontalAlignment.Center
            chk_row.Checked += self._update_summary
            chk_row.Unchecked += self._update_summary
            Grid.SetColumn(chk_row, 0)
            grid.Children.Add(chk_row)

            lbl = TextBlock()
            lbl.Text = u"{} ({} tường)".format(target.label, len(target.wall_targets))
            lbl.FontWeight = FontWeights.SemiBold
            lbl.VerticalAlignment = VerticalAlignment.Center
            lbl.Margin = Thickness(2, 0, 8, 0)
            lbl.ToolTip = u"{} | Đã có Sweep: {}/{} tường | Sweep thừa: {}".format(
                target.label,
                st.get("matched_walls", 0),
                st.get("total_walls", 0),
                st.get("orphan_sweeps", 0),
            )
            Grid.SetColumn(lbl, 1)
            grid.Children.Add(lbl)

            badge = Border()
            badge.Background = st_bg
            badge.CornerRadius = CornerRadius(3)
            badge.Padding = Thickness(6, 2, 6, 2)
            badge.HorizontalAlignment = HorizontalAlignment.Left
            badge.VerticalAlignment = VerticalAlignment.Center
            st_lbl = TextBlock()
            st_lbl.Text = state_txt
            st_lbl.Foreground = st_fg
            st_lbl.FontSize = 11.5
            st_lbl.FontWeight = FontWeights.SemiBold
            badge.Child = st_lbl
            Grid.SetColumn(badge, 2)
            grid.Children.Add(badge)

            cmb_type = ComboBox()
            cmb_type.Height = 24
            cmb_type.Margin = Thickness(0, 0, 8, 0)
            for tname in self.sweep_type_names:
                cmb_type.Items.Add(tname)
            sug_type = st.get("suggested_type_name")
            if sug_type and sug_type in self.sweep_type_names:
                cmb_type.SelectedItem = sug_type
            elif cmb_type.Items.Count > 0:
                cmb_type.SelectedIndex = 0
            Grid.SetColumn(cmb_type, 3)
            grid.Children.Add(cmb_type)

            txt_lvl_off = TextBox()
            txt_lvl_off.Height = 24
            txt_lvl_off.HorizontalContentAlignment = HorizontalAlignment.Right
            txt_lvl_off.VerticalContentAlignment = VerticalAlignment.Center
            txt_lvl_off.Padding = Thickness(4, 0, 4, 0)
            txt_lvl_off.Margin = Thickness(0, 0, 8, 0)
            txt_lvl_off.Text = _fmt_mm(st.get("suggested_offset_level_mm", 0.0))
            Grid.SetColumn(txt_lvl_off, 4)
            grid.Children.Add(txt_lvl_off)

            txt_wall_off = TextBox()
            txt_wall_off.Height = 24
            txt_wall_off.HorizontalContentAlignment = HorizontalAlignment.Right
            txt_wall_off.VerticalContentAlignment = VerticalAlignment.Center
            txt_wall_off.Padding = Thickness(4, 0, 4, 0)
            txt_wall_off.Text = _fmt_mm(st.get("suggested_offset_wall_mm", 0.0))
            Grid.SetColumn(txt_wall_off, 5)
            grid.Children.Add(txt_wall_off)

            border.Child = grid
            self.pnl_rows.Children.Add(border)
            self.row_controls.append({
                "idx": idx,
                "target": target,
                "chk_row": chk_row,
                "cmb_type": cmb_type,
                "txt_lvl_off": txt_lvl_off,
                "txt_wall_off": txt_wall_off,
                "actionable": bool(st.get("actionable", True)),
                "state_txt": state_txt,
            })

        self._update_summary()

    def _update_summary(self, sender=None, args=None):
        checked = [r for r in self.row_controls if bool(r["chk_row"].IsChecked)]
        n_new = sum(1 for r in checked if r["state_txt"] == u"Tạo mới")
        n_upd = sum(1 for r in checked if r["state_txt"] == u"Cần cập nhật")
        n_ok = sum(1 for r in checked if r["state_txt"] == u"Đã khớp")
        total_w = sum(len(r["target"].wall_targets) for r in checked)
        self.txt_summary.Text = (
            u"Đã chọn: {}/{} Room ({} mặt tường)  |  Tạo mới: {}  •  Cần cập nhật: {}  •  Đã khớp: {}"
            .format(len(checked), len(self.row_controls), total_w, n_new, n_upd, n_ok)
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
        save_sweep_settings(self._collect_settings_dict())
        self.action = "pick_rooms"
        self.Close()

    def _on_run(self, sender, args):
        active_rows = [r for r in self.row_controls if bool(r["chk_row"].IsChecked)]
        if not active_rows:
            MessageBox.Show(u"Hãy tích chọn ít nhất 1 Room.", u"Thiếu Room")
            return

        tasks = []
        for r in active_rows:
            target = r["target"]
            tname = r["cmb_type"].SelectedItem
            etype = self.sweep_type_map.get(tname)
            if etype is None:
                MessageBox.Show(u"Room '{}' chưa chọn kiểu Wall Sweep hợp lệ.".format(target.label), u"Thiếu Type")
                return
            try:
                off_lvl = float(r["txt_lvl_off"].Text.strip().replace(u",", u"."))
            except Exception:
                MessageBox.Show(u"Offset Level của '{}' phải là số (mm).".format(target.label), u"Lỗi nhập liệu")
                return
            try:
                off_wall = float(r["txt_wall_off"].Text.strip().replace(u",", u"."))
            except Exception:
                MessageBox.Show(u"Offset Wall của '{}' phải là số (mm).".format(target.label), u"Lỗi nhập liệu")
                return

            tasks.append({
                "target": target,
                "type_id": etype.Id,
                "type_name": tname,
                "offset_level_mm": off_lvl,
                "offset_wall_mm": off_wall,
            })

        save_sweep_settings(self._collect_settings_dict())
        self.result_tasks = tasks
        self.result_mode = self._current_mode()
        self.result_cleanup = bool(self.chk_cleanup.IsChecked)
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
            u"Vui lòng mở Floor Plan hoặc Ceiling Plan (VD: 作業1FL) rồi chạy lại.".format(active_view.Name),
            u"View không hợp lệ",
        )
        return

    sweep_type_map = get_wall_sweep_types(doc)
    if not sweep_type_map:
        MessageBox.Show(
            u"Dự án chưa có loại Wall Sweep Type nào.\n"
            u"Hãy tạo hoặc load ít nhất 1 Wall Sweep Type trước khi chạy tool.",
            u"Thiếu Wall Sweep Type",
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
        settings = load_sweep_settings()
        win = WallSweepWindow(
            xaml_path, active_view, sweep_type_map, settings, picked_ids=picked_ids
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
            summary = execute_wall_sweep_tasks(
                doc, win.result_tasks, win.result_mode, cleanup_orphans=win.result_cleanup
            )
        except Exception as ex:
            MessageBox.Show(u"Lỗi giao dịch Revit:\n{}".format(ex), u"Lỗi")
            return

        if summary["errors"] or win.failed_rooms:
            output.print_md(u"### Chi tiết lỗi / bỏ qua (Wall Sweep)")
            for rm, reason in win.failed_rooms:
                output.print_md(u"- Room `{}`: {}".format(get_room_label(rm), reason))
            for err in summary["errors"]:
                output.print_md(u"- {}".format(err))

        MessageBox.Show(
            u"Hoàn tất Wall Sweep!\n"
            u"- Tạo mới: {} Wall Sweep\n"
            u"- Cập nhật: {} Wall Sweep\n"
            u"- Đã khớp (giữ nguyên): {} Wall Sweep\n"
            u"- Xóa Sweep thừa: {}\n"
            u"- Phòng bị loại trừ: {} | Lỗi: {}".format(
                summary["created"],
                summary["updated"],
                summary["unchanged"],
                summary["deleted_orphans"],
                len(win.excluded_rooms),
                len(summary["errors"]),
            ),
            u"Kết quả Tạo / Cập nhật Wall Sweep",
        )
        return


if __name__ == "__main__":
    main()
