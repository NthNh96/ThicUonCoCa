# -*- coding: utf-8 -*-
"""Auto Ceiling / Floor by Room with In-Place SketchEditScope Sync (Revit 2024 / pyRevit 7.0)."""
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

from boundary_engine import (
    MODE_LABELS,
    MODE_VISIBLE_WALLS,
    collect_rooms_for_view,
    compute_room_regions,
    get_active_level_id,
    get_id_val,
    get_room_label,
    normalize_room_text,
    parse_excluded_keywords,
)
from config_store import load_settings, save_settings
from inspect_ceiling import run_view_inspection
from sketch_sync import (
    KIND_CEILING,
    KIND_FLOOR,
    execute_finish_tasks,
    get_ceiling_types,
    get_floor_types,
    match_regions_to_existing,
)


doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()


def _brush(r, g, b):
    return SolidColorBrush(Color.FromRgb(r, g, b))


_BRUSH_ZEBRA = _brush(249, 250, 251)
_BRUSH_WHITE = _brush(255, 255, 255)
_BRUSH_BORDER = _brush(229, 231, 235)
_BRUSH_STATUS_NEW_BG = _brush(219, 234, 254)
_BRUSH_STATUS_NEW_FG = _brush(29, 78, 216)
_BRUSH_STATUS_ADD_BG = _brush(252, 227, 238)
_BRUSH_STATUS_ADD_FG = _brush(184, 13, 87)
_BRUSH_STATUS_UPD_BG = _brush(254, 243, 199)
_BRUSH_STATUS_UPD_FG = _brush(180, 83, 9)
_BRUSH_STATUS_OK_BG = _brush(220, 252, 231)
_BRUSH_STATUS_OK_FG = _brush(21, 128, 61)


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


def _find_default_type_name(names, preferred_name):
    """Find best matching type name in dropdown list (supports full/half-width)."""
    if not names:
        return None
    if not preferred_name:
        return names[0]
    pref_norm = normalize_room_text(preferred_name).strip()
    pref_no_star = pref_norm.lstrip(u"*").strip()

    # 1. Exact normalized match
    for n in names:
        if normalize_room_text(n).strip() == pref_norm:
            return n
    # 2. Substring match with full preferred token (e.g. *一般130)
    for n in names:
        if pref_norm in normalize_room_text(n):
            return n
    # 3. Substring match without leading '*' (e.g. 一般130)
    if pref_no_star:
        for n in names:
            if pref_no_star in normalize_room_text(n):
                return n
    return names[0]


def _fmt_mm(val):
    try:
        f = float(val)
        if abs(f - round(f)) < 0.05:
            return u"{}".format(int(round(f)))
        return u"{:.1f}".format(f)
    except Exception:
        return u"0"


class AutoFinishWindow(forms.WPFWindow):
    def __init__(self, xaml_path, active_view, ceiling_map, floor_map, settings, picked_ids=None):
        super(AutoFinishWindow, self).__init__(xaml_path)
        self.active_view = active_view
        self.ceiling_map = ceiling_map
        self.floor_map = floor_map
        self.ceiling_names = list(ceiling_map.keys())
        self.floor_names = list(floor_map.keys())
        self.picked_ids = picked_ids

        self.action = None
        self.result_tasks = []
        self.result_mode = settings.get("mode", MODE_VISIBLE_WALLS)
        self.failed_rooms = []
        self.excluded_rooms = []
        self.regions = []
        self.ceil_matches = {}
        self.floor_matches = {}
        self.row_controls = []

        # Populate Mode dropdown
        self._mode_keys = []
        selected_mode = settings.get("mode", MODE_VISIBLE_WALLS)
        selected_idx = 0
        for idx, (m_key, m_label) in enumerate(MODE_LABELS):
            self._mode_keys.append(m_key)
            self.cb_mode.Items.Add(m_label)
            if m_key == selected_mode:
                selected_idx = idx
        self.cb_mode.SelectedIndex = selected_idx

        # Apply saved settings
        self.chk_ceiling.IsChecked = bool(settings.get("do_ceiling", True))
        self.chk_floor.IsChecked = bool(settings.get("do_floor", True))
        use_update = bool(settings.get("in_place_update", True))
        self.rb_mode_update.IsChecked = use_update
        self.rb_mode_create_new.IsChecked = (not use_update)
        self.chk_columns.IsChecked = bool(settings.get("include_columns", True))
        self.chk_separators.IsChecked = bool(settings.get("include_separators", True))
        self.tb_excluded.Text = settings.get("excluded_keywords_text", u"EV, EPS, PS, AL, 階段室")

        self._default_ceil_off_mm = float(settings.get("default_ceiling_offset_mm", 2400.0))
        self._default_ceil_type_name = settings.get("default_ceiling_type_name", u"")
        self._default_floor_off_mm = float(settings.get("default_floor_offset_mm", 0.0))
        self._default_floor_type_name = settings.get("default_floor_type_name", u"*一般130")

        # Populate bulk Type & Height controls
        for cname in self.ceiling_names:
            self.cb_bulk_ceil.Items.Add(cname)
        pref_cname = _find_default_type_name(self.ceiling_names, self._default_ceil_type_name)
        if pref_cname is not None:
            self.cb_bulk_ceil.SelectedItem = pref_cname
        elif self.cb_bulk_ceil.Items.Count > 0:
            self.cb_bulk_ceil.SelectedIndex = 0
        self.tb_bulk_ceil_off.Text = _fmt_mm(self._default_ceil_off_mm)

        for fname in self.floor_names:
            self.cb_bulk_floor.Items.Add(fname)
        pref_fname = _find_default_type_name(self.floor_names, self._default_floor_type_name)
        if pref_fname is not None:
            self.cb_bulk_floor.SelectedItem = pref_fname
        elif self.cb_bulk_floor.Items.Count > 0:
            self.cb_bulk_floor.SelectedIndex = 0
        self.tb_bulk_floor_off.Text = _fmt_mm(self._default_floor_off_mm)

        # Bind events
        self.chk_ceiling.Checked += self._on_columns_toggle
        self.chk_ceiling.Unchecked += self._on_columns_toggle
        self.chk_floor.Checked += self._on_columns_toggle
        self.chk_floor.Unchecked += self._on_columns_toggle
        self.rb_mode_update.Checked += self._on_exec_mode_changed
        self.rb_mode_create_new.Checked += self._on_exec_mode_changed
        self.cb_mode.SelectionChanged += self._on_mode_changed
        self.btn_apply_bulk.Click += self._on_apply_bulk
        self.btn_recompute.Click += self._on_recompute
        self.btn_apply_filter.Click += self._on_recompute
        self.btn_select_all.Click += self._on_select_all
        self.btn_select_none.Click += self._on_select_none
        self.btn_select_changed.Click += self._on_select_changed
        self.btn_pick_rooms.Click += self._on_pick_rooms
        self.btn_inspect.Click += self._on_inspect
        self.btn_run.Click += self._on_run
        self.btn_cancel.Click += self._on_cancel

        self._update_obstacle_checkbox_state()
        self._update_bulk_controls_state()
        self._update_run_button_label()
        self._recompute_and_render()

    def _current_mode(self):
        idx = self.cb_mode.SelectedIndex
        if 0 <= idx < len(self._mode_keys):
            return self._mode_keys[idx]
        return MODE_VISIBLE_WALLS

    def _collect_settings_dict(self):
        try:
            c_off = float(self.tb_bulk_ceil_off.Text.strip().replace(u",", u"."))
        except Exception:
            c_off = self._default_ceil_off_mm
        try:
            f_off = float(self.tb_bulk_floor_off.Text.strip().replace(u",", u"."))
        except Exception:
            f_off = self._default_floor_off_mm
        return {
            "mode": self._current_mode(),
            "include_columns": bool(self.chk_columns.IsChecked),
            "include_separators": bool(self.chk_separators.IsChecked),
            "do_ceiling": bool(self.chk_ceiling.IsChecked),
            "do_floor": bool(self.chk_floor.IsChecked),
            "in_place_update": bool(self.rb_mode_update.IsChecked),
            "excluded_keywords_text": self.tb_excluded.Text or u"",
            "default_ceiling_offset_mm": c_off,
            "default_ceiling_type_name": self.cb_bulk_ceil.SelectedItem or self._default_ceil_type_name,
            "default_floor_offset_mm": f_off,
            "default_floor_type_name": self.cb_bulk_floor.SelectedItem or self._default_floor_type_name,
        }

    def _update_obstacle_checkbox_state(self):
        is_vis = (self._current_mode() == MODE_VISIBLE_WALLS)
        self.chk_columns.IsEnabled = is_vis
        self.chk_separators.IsEnabled = is_vis

    def _update_bulk_controls_state(self):
        do_c = bool(self.chk_ceiling.IsChecked)
        do_f = bool(self.chk_floor.IsChecked)
        self.cb_bulk_ceil.IsEnabled = do_c
        self.tb_bulk_ceil_off.IsEnabled = do_c
        self.cb_bulk_floor.IsEnabled = do_f
        self.tb_bulk_floor_off.IsEnabled = do_f
        self.btn_apply_bulk.IsEnabled = (do_c or do_f)

    def _on_apply_bulk(self, sender, args):
        do_c = bool(self.chk_ceiling.IsChecked)
        do_f = bool(self.chk_floor.IsChecked)
        sel_c = self.cb_bulk_ceil.SelectedItem
        c_off_txt = self.tb_bulk_ceil_off.Text.strip()
        sel_f = self.cb_bulk_floor.SelectedItem
        f_off_txt = self.tb_bulk_floor_off.Text.strip()

        if do_c:
            if sel_c:
                self._default_ceil_type_name = sel_c
            try:
                self._default_ceil_off_mm = float(c_off_txt.replace(u",", u"."))
            except Exception:
                pass
        if do_f:
            if sel_f:
                self._default_floor_type_name = sel_f
            try:
                self._default_floor_off_mm = float(f_off_txt.replace(u",", u"."))
            except Exception:
                pass

        for r in self.row_controls:
            if do_c and r["cmb_ceil"] is not None:
                if sel_c is not None:
                    r["cmb_ceil"].SelectedItem = sel_c
                if r["txt_ceil_off"] is not None:
                    r["txt_ceil_off"].Text = c_off_txt
            if do_f and r["cmb_floor"] is not None:
                if sel_f is not None:
                    r["cmb_floor"].SelectedItem = sel_f
                if r["txt_floor_off"] is not None:
                    r["txt_floor_off"].Text = f_off_txt

    def _on_mode_changed(self, sender, args):
        self._update_obstacle_checkbox_state()
        self._recompute_and_render()

    def _on_recompute(self, sender, args):
        self._recompute_and_render()

    def _is_create_new_mode(self):
        return bool(self.rb_mode_create_new.IsChecked)

    def _update_run_button_label(self):
        if self._is_create_new_mode():
            self.btn_run.Content = u"Tạo thêm mới"
        else:
            self.btn_run.Content = u"Tạo / Cập nhật"

    def _on_exec_mode_changed(self, sender, args):
        self._update_run_button_label()
        self._render_table()

    def _on_columns_toggle(self, sender, args):
        self._update_bulk_controls_state()
        self._render_table()

    def _recompute_and_render(self):
        keywords = parse_excluded_keywords(self.tb_excluded.Text)
        inc_rooms, exc_rooms = collect_rooms_for_view(
            doc, self.active_view, keywords, preselected_ids=self.picked_ids
        )
        self.excluded_rooms = exc_rooms

        mode = self._current_mode()
        self.regions, self.failed_rooms = compute_room_regions(
            doc,
            self.active_view,
            inc_rooms,
            mode=mode,
            include_columns=bool(self.chk_columns.IsChecked),
            include_separators=bool(self.chk_separators.IsChecked),
            fallback_to_room_boundary=True,
        )

        self.ceil_matches = match_regions_to_existing(doc, self.regions, KIND_CEILING)
        self.floor_matches = match_regions_to_existing(doc, self.regions, KIND_FLOOR)

        # Update status header
        lvl_id = get_active_level_id(doc, self.active_view)
        lvl = doc.GetElement(lvl_id) if lvl_id != ElementId.InvalidElementId else None
        lvl_name = lvl.Name if lvl is not None else u"?"
        src_txt = u"Room đã chọn thủ công" if self.picked_ids else u"Tất cả Room trên Level"
        self.txt_status.Text = u"View: {} | Level: {} | Nguồn: {} ({} vùng hợp lệ, {} lỗi biên)".format(
            self.active_view.Name, lvl_name, src_txt, len(self.regions), len(self.failed_rooms)
        )

        if exc_rooms:
            sample = u", ".join(get_room_label(r) for r, _ in exc_rooms[:5])
            if len(exc_rooms) > 5:
                sample += u", ..."
            self.txt_excluded_info.Text = u"Đã bỏ qua {} phòng: {}".format(len(exc_rooms), sample)
        else:
            self.txt_excluded_info.Text = u"Không có phòng nào bị loại trừ."

        self._render_table()

    def _setup_grid_columns(self, grid, do_c, do_f):
        widths = [
            GridLength(28),
            GridLength(185),
            GridLength(100),
        ]
        if do_c:
            widths.append(GridLength(1, GridUnitType.Star))
            widths.append(GridLength(78))
        if do_f:
            widths.append(GridLength(1, GridUnitType.Star))
            widths.append(GridLength(78))
        for w in widths:
            cd = ColumnDefinition()
            cd.Width = w
            grid.ColumnDefinitions.Add(cd)

    def _build_header(self, do_c, do_f):
        self.grd_header.Children.Clear()
        self.grd_header.ColumnDefinitions.Clear()
        self._setup_grid_columns(self.grd_header, do_c, do_f)

        headers = [u"", u"Room / Vùng (m²)", u"Trạng thái"]
        if do_c:
            headers.extend([u"Kiểu Trần (Ceiling Type)", u"Cao Trần"])
        if do_f:
            headers.extend([u"Kiểu Sàn (Floor Type)", u"Cao Sàn"])

        for idx, title in enumerate(headers):
            tb = TextBlock()
            tb.Text = title
            tb.FontWeight = FontWeights.SemiBold
            tb.VerticalAlignment = VerticalAlignment.Center
            tb.Margin = Thickness(2, 0, 6, 0)
            Grid.SetColumn(tb, idx)
            self.grd_header.Children.Add(tb)

    def _row_status(self, idx, do_c, do_f):
        c_m = self.ceil_matches.get(idx, {})
        f_m = self.floor_matches.get(idx, {})
        c_cnt = len(c_m.get("all_matches", []))
        f_cnt = len(f_m.get("all_matches", []))

        if self._is_create_new_mode():
            has_any = (do_c and c_cnt > 0) or (do_f and f_cnt > 0)
            if has_any:
                return u"Tạo thêm", _BRUSH_STATUS_ADD_BG, _BRUSH_STATUS_ADD_FG, True
            return u"Tạo mới", _BRUSH_STATUS_NEW_BG, _BRUSH_STATUS_NEW_FG, True

        statuses = []
        if do_c:
            if c_m.get("elem") is None:
                statuses.append("new")
            elif c_m.get("needs_sketch_update"):
                statuses.append("update")
            else:
                statuses.append("ok")
        if do_f:
            if f_m.get("elem") is None:
                statuses.append("new")
            elif f_m.get("needs_sketch_update"):
                statuses.append("update")
            else:
                statuses.append("ok")

        max_cnt = max(c_cnt if do_c else 0, f_cnt if do_f else 0)
        suffix = u" ({})".format(max_cnt) if max_cnt > 1 else u""

        if "update" in statuses:
            return u"Đổi biên" + suffix, _BRUSH_STATUS_UPD_BG, _BRUSH_STATUS_UPD_FG, True
        if "new" in statuses:
            return u"Tạo mới", _BRUSH_STATUS_NEW_BG, _BRUSH_STATUS_NEW_FG, True
        return u"Đã khớp" + suffix, _BRUSH_STATUS_OK_BG, _BRUSH_STATUS_OK_FG, False

    def _render_table(self):
        do_c = bool(self.chk_ceiling.IsChecked)
        do_f = bool(self.chk_floor.IsChecked)
        self._build_header(do_c, do_f)

        self.pnl_rows.Children.Clear()
        self.row_controls = []

        for idx, reg in enumerate(self.regions):
            c_m = self.ceil_matches.get(idx, {})
            f_m = self.floor_matches.get(idx, {})

            border = Border()
            border.Background = _BRUSH_ZEBRA if (idx % 2 == 1) else _BRUSH_WHITE
            border.BorderBrush = _BRUSH_BORDER
            border.BorderThickness = Thickness(0, 0, 0, 1)
            border.Padding = Thickness(4, 4, 4, 4)

            grid = Grid()
            self._setup_grid_columns(grid, do_c, do_f)

            status_text, st_bg, st_fg, is_actionable = self._row_status(idx, do_c, do_f)

            chk_row = CheckBox()
            chk_row.IsChecked = True
            chk_row.VerticalAlignment = VerticalAlignment.Center
            chk_row.HorizontalAlignment = HorizontalAlignment.Center
            chk_row.Checked += self._update_summary
            chk_row.Unchecked += self._update_summary
            Grid.SetColumn(chk_row, 0)
            grid.Children.Add(chk_row)

            lbl = TextBlock()
            lbl.Text = u"{} ({:.1f} m²)".format(reg.label, reg.area_m2)
            lbl.FontWeight = FontWeights.SemiBold
            lbl.VerticalAlignment = VerticalAlignment.Center
            lbl.Margin = Thickness(2, 0, 8, 0)
            lbl.ToolTip = u"{} | Nguồn biên: {}".format(reg.label, reg.source_note)
            Grid.SetColumn(lbl, 1)
            grid.Children.Add(lbl)

            badge = Border()
            badge.Background = st_bg
            badge.CornerRadius = CornerRadius(3)
            badge.Padding = Thickness(6, 2, 6, 2)
            badge.HorizontalAlignment = HorizontalAlignment.Left
            badge.VerticalAlignment = VerticalAlignment.Center
            st_lbl = TextBlock()
            st_lbl.Text = status_text
            st_lbl.Foreground = st_fg
            st_lbl.FontSize = 11.5
            st_lbl.FontWeight = FontWeights.SemiBold
            badge.Child = st_lbl
            Grid.SetColumn(badge, 2)
            grid.Children.Add(badge)

            col_idx = 3
            cmb_ceil = None
            txt_ceil_off = None
            cmb_floor = None
            txt_floor_off = None

            is_add_mode = self._is_create_new_mode()
            bulk_c_name = self.cb_bulk_ceil.SelectedItem or self._default_ceil_type_name
            bulk_c_off = self.tb_bulk_ceil_off.Text.strip() or _fmt_mm(self._default_ceil_off_mm)
            bulk_f_name = self.cb_bulk_floor.SelectedItem or self._default_floor_type_name
            bulk_f_off = self.tb_bulk_floor_off.Text.strip() or _fmt_mm(self._default_floor_off_mm)

            if do_c:
                cmb_ceil = ComboBox()
                cmb_ceil.Height = 24
                cmb_ceil.Margin = Thickness(0, 0, 6, 0)
                existing_c_name = None if is_add_mode else (c_m["info"]["type_name"] if c_m.get("info") else None)
                for cname in self.ceiling_names:
                    cmb_ceil.Items.Add(cname)
                if existing_c_name and existing_c_name not in self.ceiling_names:
                    cmb_ceil.Items.Insert(0, existing_c_name)
                if existing_c_name:
                    cmb_ceil.SelectedItem = existing_c_name
                else:
                    default_cname = _find_default_type_name(
                        self.ceiling_names, bulk_c_name
                    )
                    if default_cname is not None:
                        cmb_ceil.SelectedItem = default_cname
                    elif cmb_ceil.Items.Count > 0:
                        cmb_ceil.SelectedIndex = 0
                Grid.SetColumn(cmb_ceil, col_idx)
                grid.Children.Add(cmb_ceil)
                col_idx += 1

                txt_ceil_off = TextBox()
                txt_ceil_off.Height = 24
                txt_ceil_off.HorizontalContentAlignment = HorizontalAlignment.Right
                txt_ceil_off.VerticalContentAlignment = VerticalAlignment.Center
                txt_ceil_off.Padding = Thickness(4, 0, 4, 0)
                txt_ceil_off.Margin = Thickness(0, 0, 10, 0)
                if (not is_add_mode) and c_m.get("info"):
                    txt_ceil_off.Text = _fmt_mm(c_m["info"]["offset_mm"])
                else:
                    txt_ceil_off.Text = bulk_c_off
                Grid.SetColumn(txt_ceil_off, col_idx)
                grid.Children.Add(txt_ceil_off)
                col_idx += 1

            if do_f:
                cmb_floor = ComboBox()
                cmb_floor.Height = 24
                cmb_floor.Margin = Thickness(0, 0, 6, 0)
                existing_f_name = None if is_add_mode else (f_m["info"]["type_name"] if f_m.get("info") else None)
                for fname in self.floor_names:
                    cmb_floor.Items.Add(fname)
                if existing_f_name and existing_f_name not in self.floor_names:
                    cmb_floor.Items.Insert(0, existing_f_name)
                if existing_f_name:
                    cmb_floor.SelectedItem = existing_f_name
                else:
                    default_fname = _find_default_type_name(
                        self.floor_names, bulk_f_name
                    )
                    if default_fname is not None:
                        cmb_floor.SelectedItem = default_fname
                    elif cmb_floor.Items.Count > 0:
                        cmb_floor.SelectedIndex = 0
                Grid.SetColumn(cmb_floor, col_idx)
                grid.Children.Add(cmb_floor)
                col_idx += 1

                txt_floor_off = TextBox()
                txt_floor_off.Height = 24
                txt_floor_off.HorizontalContentAlignment = HorizontalAlignment.Right
                txt_floor_off.VerticalContentAlignment = VerticalAlignment.Center
                txt_floor_off.Padding = Thickness(4, 0, 4, 0)
                if (not is_add_mode) and f_m.get("info"):
                    txt_floor_off.Text = _fmt_mm(f_m["info"]["offset_mm"])
                else:
                    txt_floor_off.Text = bulk_f_off
                Grid.SetColumn(txt_floor_off, col_idx)
                grid.Children.Add(txt_floor_off)
                col_idx += 1

            border.Child = grid
            self.pnl_rows.Children.Add(border)
            self.row_controls.append({
                "idx": idx,
                "region": reg,
                "chk_row": chk_row,
                "cmb_ceil": cmb_ceil,
                "txt_ceil_off": txt_ceil_off,
                "cmb_floor": cmb_floor,
                "txt_floor_off": txt_floor_off,
                "is_actionable": is_actionable,
                "status_text": status_text,
            })

        self._update_summary()

    def _update_summary(self, sender=None, args=None):
        checked = [r for r in self.row_controls if bool(r["chk_row"].IsChecked)]
        if self._is_create_new_mode():
            self.txt_summary.Text = u"Chế độ Tạo thêm mới  |  Đã chọn: {}/{} vùng (không ghi đè model có sẵn)".format(
                len(checked), len(self.row_controls)
            )
            return
        n_new = sum(1 for r in checked if r["status_text"] == u"Tạo mới")
        n_upd = sum(1 for r in checked if r["status_text"].startswith(u"Đổi biên"))
        n_ok = sum(1 for r in checked if r["status_text"].startswith(u"Đã khớp"))
        self.txt_summary.Text = u"Đã chọn: {}/{} vùng  |  Tạo mới: {}  •  Cập nhật biên: {}  •  Đã khớp: {}".format(
            len(checked), len(self.row_controls), n_new, n_upd, n_ok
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
            r["chk_row"].IsChecked = bool(r["is_actionable"])
        self._update_summary()

    def _on_pick_rooms(self, sender, args):
        save_settings(self._collect_settings_dict())
        self.action = "pick_rooms"
        self.Close()

    def _on_inspect(self, sender, args):
        keywords = parse_excluded_keywords(self.tb_excluded.Text)
        report_path = os.path.join(_HERE, "inspect_report.txt")
        try:
            path, lines = run_view_inspection(
                doc, self.active_view, keywords, report_path, output=output
            )
            tail = u"\n".join(lines[-8:]) if len(lines) > 8 else u"\n".join(lines)
            MessageBox.Show(
                u"Đã hoàn tất phân tích trần vẽ sẵn trong view '{}'!\n\n{}\n\nFile báo cáo đầy đủ:\n{}".format(
                    self.active_view.Name, tail, path
                ),
                u"Phân tích & So khớp trần vẽ sẵn",
            )
        except Exception as ex:
            MessageBox.Show(u"Lỗi khi phân tích view: {}".format(ex), u"Lỗi")

    def _resolve_type_id(self, selected_name, type_map, existing_elem):
        if selected_name in type_map:
            return type_map[selected_name].Id
        if existing_elem is not None:
            return existing_elem.GetTypeId()
        return None

    def _on_run(self, sender, args):
        do_c = bool(self.chk_ceiling.IsChecked)
        do_f = bool(self.chk_floor.IsChecked)
        in_place = bool(self.rb_mode_update.IsChecked)

        if not do_c and not do_f:
            MessageBox.Show(u"Hãy tích chọn ít nhất 1 ô: Vẽ/Cập nhật Trần hoặc Sàn.", u"Thiếu lựa chọn")
            return

        active_rows = [r for r in self.row_controls if bool(r["chk_row"].IsChecked)]
        if not active_rows:
            MessageBox.Show(u"Hãy tích chọn ít nhất 1 Room / Vùng.", u"Thiếu Room")
            return

        tasks = []
        for r in active_rows:
            idx = r["idx"]
            reg = r["region"]

            if do_c:
                c_m = self.ceil_matches.get(idx, {})
                try:
                    c_off = float(r["txt_ceil_off"].Text.strip().replace(u",", u"."))
                except Exception:
                    MessageBox.Show(u"Cao độ Trần của '{}' phải là số (mm).".format(reg.label), u"Lỗi nhập liệu")
                    return
                c_type_id = self._resolve_type_id(
                    r["cmb_ceil"].SelectedItem, self.ceiling_map, c_m.get("elem") if in_place else None
                )
                if c_type_id is None:
                    MessageBox.Show(u"Dự án chưa có Ceiling Type hợp lệ.", u"Thiếu Type")
                    return
                if in_place and c_m.get("all_matches"):
                    # Update primary element (Sketch + Type + Offset) and sync Sketch of any extra layers
                    for m_i, m_item in enumerate(c_m["all_matches"]):
                        tasks.append({
                            "kind": KIND_CEILING,
                            "region": reg,
                            "existing_elem": m_item["elem"],
                            "needs_sketch_update": bool(m_item["needs_sketch_update"]),
                            "type_id": c_type_id if m_i == 0 else None,
                            "offset_mm": c_off if m_i == 0 else None,
                            "in_place_update": True,
                        })
                else:
                    tasks.append({
                        "kind": KIND_CEILING,
                        "region": reg,
                        "existing_elem": None,
                        "needs_sketch_update": True,
                        "type_id": c_type_id,
                        "offset_mm": c_off,
                        "in_place_update": False,
                    })

            if do_f:
                f_m = self.floor_matches.get(idx, {})
                try:
                    f_off = float(r["txt_floor_off"].Text.strip().replace(u",", u"."))
                except Exception:
                    MessageBox.Show(u"Cao độ Sàn của '{}' phải là số (mm).".format(reg.label), u"Lỗi nhập liệu")
                    return
                f_type_id = self._resolve_type_id(
                    r["cmb_floor"].SelectedItem, self.floor_map, f_m.get("elem") if in_place else None
                )
                if f_type_id is None:
                    MessageBox.Show(u"Dự án chưa có Floor Type hợp lệ.", u"Thiếu Type")
                    return
                if in_place and f_m.get("all_matches"):
                    for m_i, m_item in enumerate(f_m["all_matches"]):
                        tasks.append({
                            "kind": KIND_FLOOR,
                            "region": reg,
                            "existing_elem": m_item["elem"],
                            "needs_sketch_update": bool(m_item["needs_sketch_update"]),
                            "type_id": f_type_id if m_i == 0 else None,
                            "offset_mm": f_off if m_i == 0 else None,
                            "in_place_update": True,
                        })
                else:
                    tasks.append({
                        "kind": KIND_FLOOR,
                        "region": reg,
                        "existing_elem": None,
                        "needs_sketch_update": True,
                        "type_id": f_type_id,
                        "offset_mm": f_off,
                        "in_place_update": False,
                    })

        save_settings(self._collect_settings_dict())
        self.result_tasks = tasks
        self.result_mode = self._current_mode()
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
            u"Vui lòng mở Floor Plan hoặc Ceiling Plan (VD: 作業_1FL_天井) rồi chạy lại.".format(active_view.Name),
            u"View không hợp lệ",
        )
        return

    ceiling_map = get_ceiling_types(doc)
    floor_map = get_floor_types(doc)
    xaml_path = os.path.join(_HERE, "ui.xaml")

    # Use current Revit preselection if it contains Rooms/RoomTags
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
        settings = load_settings()
        win = AutoFinishWindow(
            xaml_path, active_view, ceiling_map, floor_map, settings, picked_ids=picked_ids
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
            summary = execute_finish_tasks(doc, win.result_tasks, win.result_mode)
        except Exception as ex:
            MessageBox.Show(u"Lỗi giao dịch Revit:\n{}".format(ex), u"Lỗi")
            return

        if summary["errors"] or win.failed_rooms:
            output.print_md(u"### Chi tiết lỗi / bỏ qua")
            for rm, reason in win.failed_rooms:
                output.print_md(u"- Room `{}`: {}".format(get_room_label(rm), reason))
            for err in summary["errors"]:
                output.print_md(u"- {}".format(err))

        MessageBox.Show(
            u"Hoàn tất!\n"
            u"- Trần: Tạo mới {} | Cập nhật giữ Tag/Dim {} | Đã khớp {}\n"
            u"- Sàn:  Tạo mới {} | Cập nhật giữ Tag/Dim {} | Đã khớp {}\n"
            u"- Phòng bị loại trừ: {} | Lỗi: {}".format(
                summary["ceil_created"], summary["ceil_updated"], summary["ceil_unchanged"],
                summary["floor_created"], summary["floor_updated"], summary["floor_unchanged"],
                len(win.excluded_rooms), len(summary["errors"]),
            ),
            u"Kết quả Tạo / Cập nhật Trần & Sàn",
        )
        return


if __name__ == "__main__":
    main()
