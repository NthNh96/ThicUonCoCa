# -*- coding: utf-8 -*-
"""Check Model - Giao dien Modeless WPF (cho phep thao tac View song song) + ExternalEvent."""
from __future__ import division, print_function

__persistentengine__ = True

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

_ACTIVE_WINDOW = None

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import Action
from System.Collections.Generic import List
from System.Collections.ObjectModel import ObservableCollection
from System.Diagnostics import Process
from System.Windows import MessageBox, MessageBoxButton, MessageBoxImage, RoutedEventHandler
from System.Windows.Controls import CheckBox
from System.Windows.Input import Keyboard, ModifierKeys
from System.Windows.Interop import WindowInteropHelper

from Autodesk.Revit.DB import ElementId, XYZ
from Autodesk.Revit.UI import ExternalEvent, IExternalEventHandler
from pyrevit import forms, revit

if "model_checker" in sys.modules:
    try:
        del sys.modules["model_checker"]
    except Exception:
        pass

from model_checker import (
    OVERRIDE_COLORS,
    apply_fixes,
    clear_check_dimensions,
    clear_color_overrides,
    create_check_dimensions,
    get_id_val,
    scan_model,
)


def _to_text(val):
    if val is None:
        return u""
    return u"{0}".format(val)


def _zoom_and_highlight_elements(uidoc, doc, element_ids, extra_bbox_ids=None):
    """Highlight tat ca element_ids va zoom vua khit thay tong the cac doi tuong do (kem Dim kiem tra)."""
    if not element_ids:
        return

    valid_ids = List[ElementId]()
    seen = set()
    for eid in element_ids:
        iv = get_id_val(eid)
        if iv in seen:
            continue
        if doc.GetElement(eid) is not None:
            seen.add(iv)
            valid_ids.Add(eid)

    if valid_ids.Count == 0:
        return

    # 1. Highlight tat ca doi tuong trong Revit Selection
    uidoc.Selection.SetElementIds(valid_ids)

    # 2. Tinh BoundingBox tong hop cua doi tuong + cac Dim kiem tra (neu co)
    bbox_ids = list(valid_ids)
    if extra_bbox_ids:
        for did in extra_bbox_ids:
            if doc.GetElement(did) is not None:
                bbox_ids.append(did)

    view = doc.ActiveView
    min_x = min_y = min_z = None
    max_x = max_y = max_z = None

    for eid in bbox_ids:
        el = doc.GetElement(eid)
        if el is None:
            continue
        bb = None
        try:
            if view is not None:
                bb = el.get_BoundingBox(view)
            if bb is None:
                bb = el.get_BoundingBox(None)
        except Exception:
            bb = None
        if bb is None:
            continue
        if min_x is None:
            min_x, min_y, min_z = bb.Min.X, bb.Min.Y, bb.Min.Z
            max_x, max_y, max_z = bb.Max.X, bb.Max.Y, bb.Max.Z
        else:
            if bb.Min.X < min_x:
                min_x = bb.Min.X
            if bb.Min.Y < min_y:
                min_y = bb.Min.Y
            if bb.Min.Z < min_z:
                min_z = bb.Min.Z
            if bb.Max.X > max_x:
                max_x = bb.Max.X
            if bb.Max.Y > max_y:
                max_y = bb.Max.Y
            if bb.Max.Z > max_z:
                max_z = bb.Max.Z

    zoomed = False
    if min_x is not None and view is not None:
        try:
            active_uiview = None
            for uiv in uidoc.GetOpenUIViews():
                if get_id_val(uiv.ViewId) == get_id_val(view.Id):
                    active_uiview = uiv
                    break
            if active_uiview is not None:
                dx = max_x - min_x
                dy = max_y - min_y
                dz = max_z - min_z
                pad_x = max(dx * 0.2, 2.0)
                pad_y = max(dy * 0.2, 2.0)
                pad_z = max(dz * 0.2, 1.0)
                c1 = XYZ(min_x - pad_x, min_y - pad_y, min_z - pad_z)
                c2 = XYZ(max_x + pad_x, max_y + pad_y, max_z + pad_z)
                active_uiview.ZoomAndCenterRectangle(c1, c2)
                zoomed = True
        except Exception:
            zoomed = False

    if not zoomed:
        try:
            uidoc.ShowElements(valid_ids)
        except Exception:
            pass


class CheckModelEventHandler(IExternalEventHandler):
    """ExternalEventHandler chay cac thao tac Revit API an toan tu cua so Modeless."""

    def __init__(self):
        self.window = None
        self.action = None
        self.payload = None

    def request(self, action, payload=None):
        self.action = action
        self.payload = payload

    def Execute(self, uiapp):
        if self.window is None or self.action is None:
            return
        act = self.action
        data = self.payload
        self.action = None
        self.payload = None

        uidoc = uiapp.ActiveUIDocument
        if uidoc is None or uidoc.Document is None:
            return
        doc = uidoc.Document

        try:
            if act == "scan":
                self.window.execute_scan_in_revit(uidoc, doc)
            elif act == "fix":
                self.window.execute_fix_in_revit(uidoc, doc, data)
            elif act == "zoom":
                self.window.execute_zoom_in_revit(uidoc, doc, data)
            elif act == "clear_override":
                self.window.execute_clear_override_in_revit(doc)
            elif act == "clear_dims":
                self.window.execute_clear_dims_in_revit(doc)
        except Exception as ex:
            MessageBox.Show(
                u"Đã xảy ra lỗi khi thực thi:\n{0}".format(_to_text(ex)),
                u"Check Model",
                MessageBoxButton.OK,
                MessageBoxImage.Error,
            )

    def GetName(self):
        return "CheckModelExternalEventHandler"


class CheckModelWindow(forms.WPFWindow):
    def __init__(self, xaml_path, handler, ext_event, init_uidoc, init_doc):
        super(CheckModelWindow, self).__init__(xaml_path)
        self.handler = handler
        self.ext_event = ext_event
        self.handler.window = self

        self.all_items = []
        self.overridden_ids = []
        self.check_dim_ids = []
        self._last_selected_cat = None
        self._last_checked_item = None
        self._suppress_filter_event = False
        self.view_items = ObservableCollection[object]()

        self.dg_results.ItemsSource = self.view_items
        self._set_revit_owner()
        self._wire_events()

        self.execute_scan_in_revit(init_uidoc, init_doc)

    def _set_revit_owner(self):
        """Gan Owner la cua so chinh cua Revit de cua so Modeless khong bi chim phia sau."""
        try:
            helper = WindowInteropHelper(self)
            helper.Owner = Process.GetCurrentProcess().MainWindowHandle
        except Exception:
            pass

    def _wire_events(self):
        self.btn_scan.Click += self._on_scan_click
        self.btn_fix.Click += self._on_fix_click
        self.btn_close.Click += self._on_close_click
        self.btn_select_all.Click += self._on_select_all
        self.btn_unselect_all.Click += self._on_unselect_all
        self.btn_zoom.Click += self._on_zoom_click
        self.btn_zoom_checked.Click += self._on_zoom_checked_click
        self.btn_clear_override.Click += self._on_clear_override_click
        self.btn_clear_dims.Click += self._on_clear_dims_click
        self.cmb_cat_filter.SelectionChanged += self._on_filter_changed
        self.dg_results.MouseDoubleClick += self._on_row_double_click
        self.dg_results.CellEditEnding += self._on_cell_edit_ending
        self.dg_results.AddHandler(CheckBox.ClickEvent, RoutedEventHandler(self._on_checkbox_click))
        self.Closed += self._on_window_closed

    def _get_options(self):
        idx = self.cmb_scope.SelectedIndex
        scope_mode = "project" if idx == 0 else ("view" if idx == 1 else "selection")

        step_str = _to_text(self.cmb_step.SelectedItem.Content)
        step_mm = float(step_str)

        tol_str = _to_text(self.cmb_max_tol.SelectedItem.Content)
        max_tol_mm = None if u"Không" in tol_str else float(tol_str)

        straighten = bool(self.chk_straighten.IsChecked)
        check_hosted = bool(self.chk_hosted.IsChecked)
        include_sketch = bool(self.chk_sketch_elems.IsChecked)

        override_rgb = None
        if bool(self.chk_override_color.IsChecked):
            cname = _to_text(self.cmb_override_color.SelectedItem.Content)
            override_rgb = OVERRIDE_COLORS.get(cname, (255, 87, 34))

        auto_dim = bool(self.chk_auto_dim_on_zoom.IsChecked)

        return (
            scope_mode,
            step_mm,
            max_tol_mm,
            straighten,
            check_hosted,
            include_sketch,
            override_rgb,
            auto_dim,
        )

    def _get_current_selected_cat_name(self):
        sel_idx = self.cmb_cat_filter.SelectedIndex
        if sel_idx <= 0 or self.cmb_cat_filter.SelectedItem is None:
            return None
        sel_text = _to_text(self.cmb_cat_filter.SelectedItem)
        return sel_text.rsplit(u" (", 1)[0]

    def _refresh_category_filter(self, preserve_cat=None):
        cats = sorted(list(set([it.CategoryName for it in self.all_items])))
        self._suppress_filter_event = True
        try:
            self.cmb_cat_filter.Items.Clear()
            self.cmb_cat_filter.Items.Add(u"Tất cả ({0})".format(len(self.all_items)))
            target_idx = 0
            for idx, c in enumerate(cats):
                cnt = sum(1 for it in self.all_items if it.CategoryName == c)
                self.cmb_cat_filter.Items.Add(u"{0} ({1})".format(c, cnt))
                if preserve_cat is not None and c == preserve_cat:
                    target_idx = idx + 1
            self.cmb_cat_filter.SelectedIndex = target_idx
            self._last_selected_cat = preserve_cat if target_idx > 0 else None
        finally:
            self._suppress_filter_event = False

    def _apply_filter(self):
        self.view_items.Clear()
        self._last_checked_item = None
        cat_name = self._get_current_selected_cat_name()
        if cat_name is None:
            for it in self.all_items:
                self.view_items.Add(it)
            return
        for it in self.all_items:
            if it.CategoryName == cat_name:
                self.view_items.Add(it)

    def _refresh_grid_safe(self):
        try:
            self.dg_results.Items.Refresh()
        except Exception:
            pass

    # ---- Cac ham thuc thi trong Revit API context ----

    def execute_scan_in_revit(self, uidoc, doc):
        (
            scope_mode,
            step_mm,
            max_tol_mm,
            straighten,
            check_hosted,
            include_sketch,
            _,
            _,
        ) = self._get_options()

        prev_cat = self._last_selected_cat
        total, results, grid_count = scan_model(
            doc, uidoc, scope_mode, step_mm, max_tol_mm,
            straighten, check_hosted, include_sketch,
        )
        self.all_items = results
        self._refresh_category_filter(preserve_cat=prev_cat)
        self._apply_filter()

        if grid_count == 0:
            self.txt_summary.Text = u"Không tìm thấy Grid thẳng nào trong dự án để làm chuẩn!"
            self.btn_fix.IsEnabled = False
        elif not results:
            self.txt_summary.Text = (
                u"Đã quét {0} đối tượng theo {1} Grid chuẩn: Tất cả đều tròn số!"
            ).format(total, grid_count)
            self.btn_fix.IsEnabled = False
        else:
            fixable = sum(1 for r in results if r.CanFix)
            self.txt_summary.Text = (
                u"Đã quét {0} đối tượng ({1} Grid) • Phát hiện {2} đối tượng bị lẻ ({3} có thể tự động sửa)"
            ).format(total, grid_count, len(results), fixable)
            self.btn_fix.IsEnabled = fixable > 0

    def execute_fix_in_revit(self, uidoc, doc, selected_items):
        (
            _,
            step_mm,
            max_tol_mm,
            straighten,
            check_hosted,
            _,
            override_rgb,
            _,
        ) = self._get_options()

        fixed_count, failed_count, fixed_ids, diag_notes = apply_fixes(
            doc, selected_items, step_mm, max_tol_mm,
            straighten, check_hosted, override_color_rgb=override_rgb,
        )

        if fixed_ids:
            seen = set(get_id_val(e) for e in self.overridden_ids)
            for eid in fixed_ids:
                if get_id_val(eid) not in seen:
                    self.overridden_ids.append(eid)
                    seen.add(get_id_val(eid))

        self.execute_scan_in_revit(uidoc, doc)

        msg = u"Đã làm tròn thành công {0} đối tượng theo Grid chuẩn!".format(fixed_count)
        if override_rgb is not None and fixed_count > 0:
            msg += u"\nĐã Override màu {0} đối tượng thay đổi trên View hiện hành.".format(fixed_count)
        if failed_count > 0:
            msg += u"\nCó {0} đối tượng không thể di chuyển (do bị ràng buộc hoặc Pin).".format(failed_count)
        if diag_notes:
            msg += u"\n\n[Chi tiết đối tượng chưa về đúng số đích]:\n" + u"\n".join(diag_notes[:10])
        MessageBox.Show(msg, u"Check Model - Hoàn tất", MessageBoxButton.OK, MessageBoxImage.Information)

    def execute_zoom_in_revit(self, uidoc, doc, target_items):
        if not target_items:
            return
        auto_dim = bool(self.chk_auto_dim_on_zoom.IsChecked)
        new_dim_ids = []
        if auto_dim:
            new_dim_ids = create_check_dimensions(doc, target_items, old_dim_ids=self.check_dim_ids)
            self.check_dim_ids = new_dim_ids

        elem_ids = [it.ElementId for it in target_items]
        _zoom_and_highlight_elements(uidoc, doc, elem_ids, extra_bbox_ids=new_dim_ids)

    def execute_clear_override_in_revit(self, doc):
        cleared = clear_color_overrides(doc, self.overridden_ids)
        self.overridden_ids = []
        if cleared == 0:
            MessageBox.Show(
                u"Không tìm thấy đối tượng nào đang có màu Override của Check Model trên View hiện hành.",
                u"Check Model",
                MessageBoxButton.OK,
                MessageBoxImage.Information,
            )
            return
        MessageBox.Show(
            u"Đã xóa màu Override của {0} đối tượng trên View hiện hành.".format(cleared),
            u"Check Model",
            MessageBoxButton.OK,
            MessageBoxImage.Information,
        )

    def execute_clear_dims_in_revit(self, doc):
        if not self.check_dim_ids:
            MessageBox.Show(
                u"Chưa có Dim kiểm tra nào được tạo trong phiên làm việc này.",
                u"Check Model",
                MessageBoxButton.OK,
                MessageBoxImage.Information,
            )
            return
        deleted = clear_check_dimensions(doc, self.check_dim_ids)
        self.check_dim_ids = []
        MessageBox.Show(
            u"Đã xóa {0} Dim kiểm tra.".format(deleted),
            u"Check Model",
            MessageBoxButton.OK,
            MessageBoxImage.Information,
        )

    # ---- WPF Event Handlers ----

    def _on_checkbox_click(self, sender, args):
        cb = args.OriginalSource
        if not isinstance(cb, CheckBox):
            return
        item = cb.DataContext
        if item is None or not hasattr(item, "IsSelected"):
            return

        new_state = bool(cb.IsChecked)
        if not item.CanFix:
            item.IsSelected = False
            cb.IsChecked = False
            return

        item.IsSelected = new_state
        is_shift = (Keyboard.Modifiers & ModifierKeys.Shift) == ModifierKeys.Shift
        changed_many = False

        if is_shift and self._last_checked_item is not None:
            idx_a = self.dg_results.Items.IndexOf(self._last_checked_item)
            idx_b = self.dg_results.Items.IndexOf(item)
            if idx_a >= 0 and idx_b >= 0:
                lo = min(idx_a, idx_b)
                hi = max(idx_a, idx_b)
                for i in range(lo, hi + 1):
                    row_it = self.dg_results.Items[i]
                    if hasattr(row_it, "CanFix") and row_it.CanFix:
                        row_it.IsSelected = new_state
                    elif not new_state and hasattr(row_it, "IsSelected"):
                        row_it.IsSelected = False
                changed_many = True
        else:
            sel_rows = self.dg_results.SelectedItems
            if sel_rows is not None and sel_rows.Count > 1 and sel_rows.Contains(item):
                for row_it in sel_rows:
                    if hasattr(row_it, "CanFix") and row_it.CanFix:
                        row_it.IsSelected = new_state
                    elif not new_state and hasattr(row_it, "IsSelected"):
                        row_it.IsSelected = False
                changed_many = True

        self._last_checked_item = item
        if changed_many:
            try:
                self.Dispatcher.BeginInvoke(Action(self._refresh_grid_safe))
            except Exception:
                self._refresh_grid_safe()

    def _on_cell_edit_ending(self, sender, args):
        # Doi ket thuc edit cell roi refresh cot Do lech / Trang thai / Sua
        try:
            self.Dispatcher.BeginInvoke(Action(self._refresh_grid_safe))
        except Exception:
            pass

    def _on_scan_click(self, sender, args):
        self.handler.request("scan")
        self.ext_event.Raise()

    def _on_fix_click(self, sender, args):
        # Dam bao commit o dang edit (neu nguoi dung vua go so xong bam Fix ngay)
        try:
            self.dg_results.CommitEdit()
            self.dg_results.CommitEdit()
        except Exception:
            pass

        selected = [it for it in self.all_items if it.IsSelected and it.CanFix]
        if not selected:
            MessageBox.Show(
                u"Vui lòng tick chọn ít nhất 1 đối tượng có thể sửa.",
                u"Check Model",
                MessageBoxButton.OK,
                MessageBoxImage.Information,
            )
            return
        self.handler.request("fix", selected)
        self.ext_event.Raise()

    def _on_select_all(self, sender, args):
        for it in self.view_items:
            if it.CanFix:
                it.IsSelected = True
        self.dg_results.Items.Refresh()

    def _on_unselect_all(self, sender, args):
        for it in self.view_items:
            it.IsSelected = False
        self.dg_results.Items.Refresh()

    def _on_zoom_click(self, sender, args):
        items = []
        sel_rows = self.dg_results.SelectedItems
        if sel_rows is not None and sel_rows.Count > 0:
            for row in sel_rows:
                if hasattr(row, "ElementId"):
                    items.append(row)
        if not items:
            items = [it for it in self.view_items if it.IsSelected]
        if not items:
            return
        self.handler.request("zoom", items)
        self.ext_event.Raise()

    def _on_zoom_checked_click(self, sender, args):
        items = [it for it in self.view_items if it.IsSelected]
        if not items:
            MessageBox.Show(
                u"Chưa có đối tượng nào được tick ở cột 'Sửa'.",
                u"Check Model",
                MessageBoxButton.OK,
                MessageBoxImage.Information,
            )
            return
        self.handler.request("zoom", items)
        self.ext_event.Raise()

    def _on_row_double_click(self, sender, args):
        # Khong zoom khi nguoi dung double-click vao cot 'Lam tron (mm)' de sua so
        try:
            cur_col = self.dg_results.CurrentColumn
            if cur_col is not None and u"Làm tròn" in _to_text(cur_col.Header):
                return
        except Exception:
            pass
        self._on_zoom_click(sender, args)

    def _on_clear_override_click(self, sender, args):
        self.handler.request("clear_override")
        self.ext_event.Raise()

    def _on_clear_dims_click(self, sender, args):
        self.handler.request("clear_dims")
        self.ext_event.Raise()

    def _on_filter_changed(self, sender, args):
        if self._suppress_filter_event:
            return
        self._last_selected_cat = self._get_current_selected_cat_name()
        self._apply_filter()

    def _on_close_click(self, sender, args):
        self.Close()

    def _on_window_closed(self, sender, args):
        global _ACTIVE_WINDOW
        if _ACTIVE_WINDOW is self:
            _ACTIVE_WINDOW = None
        try:
            self.handler.window = None
            if self.ext_event is not None:
                self.ext_event.Dispose()
        except Exception:
            pass


def main():
    global _ACTIVE_WINDOW
    uidoc = revit.uidoc
    doc = revit.doc
    if doc is None:
        return

    if _ACTIVE_WINDOW is not None:
        try:
            if _ACTIVE_WINDOW.IsLoaded:
                _ACTIVE_WINDOW.Activate()
                return
        except Exception:
            _ACTIVE_WINDOW = None

    xaml_path = os.path.join(_HERE, "ui.xaml")
    handler = CheckModelEventHandler()
    ext_event = ExternalEvent.Create(handler)
    win = CheckModelWindow(xaml_path, handler, ext_event, uidoc, doc)
    _ACTIVE_WINDOW = win
    win.Show()


if __name__ == "__main__":
    main()
