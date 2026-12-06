# -*- coding: utf-8 -*-
"""Tạo 1 Filled Region duy nhất từ các đối tượng được chọn (Model Host + Model Link).

- Quét khung liên tiếp để chọn cộng dồn cho cả Model Host và Model Link.
- Đối tượng được chọn sẽ giữ màu highlight cam nổi bật liên tục trên màn hình.
- Giữ phím Shift trên bàn phím + quét khung để bớt đối tượng.
- Nhấn ESC để kết thúc chọn và chuyển vùng đang highlight thành 1 Filled Region hoàn chỉnh.
"""
from __future__ import division, print_function

import os
import sys
import threading
import time
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
try:
    clr.AddReference("System.Windows.Forms")
except Exception:
    pass

from System.Collections.Generic import List
from System.Windows import Thickness, Visibility
from System.Windows.Controls import CheckBox

from Autodesk.Revit.DB import (
    ElementId,
    Reference,
    RevitLinkInstance,
    TransactionGroup,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import (
    ISelectionFilter,
    ObjectType,
    PickBoxStyle,
)

from pyrevit import forms, revit, script

from config_store import load_settings, save_settings
from fill_engine import (
    CATEGORY_GROUPS,
    PickBoxSession,
    ViewFrame,
    clear_selection_highlight,
    collect_shapes_from_references,
    create_single_filled_region,
    default_category_keys_for_view,
    finalize_temp_highlight_region,
    get_filled_region_types,
    get_visible_loaded_links,
    is_element_valid_model,
    is_picked_box_point_click,
    is_plan_view,
    is_supported_view,
    picked_box_to_uv,
    update_temp_highlight_region,
)


doc = revit.doc
uidoc = revit.uidoc


# ---------------------------------------------------------------------------
# Physical Shift Key Watcher during Revit Modal PickBox
# ---------------------------------------------------------------------------

try:
    import ctypes
    _get_async_key_state = ctypes.windll.user32.GetAsyncKeyState
except Exception:
    _get_async_key_state = None

_VK_SHIFT = 0x10
_VK_LSHIFT = 0xA0
_VK_RSHIFT = 0xA1
_VK_LBUTTON = 0x01


def _is_shift_down():
    """Check physical Shift key state across Win32, WinForms, and WPF."""
    if _get_async_key_state is not None:
        try:
            if (_get_async_key_state(_VK_SHIFT) & 0x8000) != 0:
                return True
            if (_get_async_key_state(_VK_LSHIFT) & 0x8000) != 0:
                return True
            if (_get_async_key_state(_VK_RSHIFT) & 0x8000) != 0:
                return True
            return False
        except Exception:
            pass
    try:
        from System.Windows.Forms import Control, Keys
        if (Control.ModifierKeys & Keys.Shift) == Keys.Shift:
            return True
    except Exception:
        pass
    try:
        from System.Windows.Input import Keyboard, ModifierKeys
        if (Keyboard.Modifiers & ModifierKeys.Shift) == ModifierKeys.Shift:
            return True
    except Exception:
        pass
    return False


def _is_lbutton_down():
    if _get_async_key_state is not None:
        try:
            return (_get_async_key_state(_VK_LBUTTON) & 0x8000) != 0
        except Exception:
            pass
    try:
        from System.Windows.Forms import Control, MouseButtons
        return (Control.MouseButtons & MouseButtons.Left) == MouseButtons.Left
    except Exception:
        pass
    return False


class _ShiftKeyMonitor(object):
    """Polls physical Shift + Left-Mouse state at 15ms intervals while PickBox blocks."""

    def __init__(self):
        self.shift_during_drag = False
        self._stop = False
        self._thread = None

    def start(self):
        self.shift_during_drag = False
        self._stop = False
        self._thread = threading.Thread(target=self._poll_loop)
        self._thread.daemon = True
        self._thread.start()

    def _poll_loop(self):
        saw_mouse_released = not _is_lbutton_down()
        while not self._stop:
            lb = _is_lbutton_down()
            if not lb:
                saw_mouse_released = True
            elif saw_mouse_released and _is_shift_down():
                self.shift_during_drag = True
            time.sleep(0.015)

    def stop_and_check(self):
        shift_at_finish = _is_shift_down()
        self._stop = True
        if self._thread is not None:
            try:
                self._thread.join(0.05)
            except Exception:
                pass
        return bool(shift_at_finish or self.shift_during_drag)


# ---------------------------------------------------------------------------
# Selection Filters for Manual PickObjects Modes
# ---------------------------------------------------------------------------

class HostModelSelectionFilter(ISelectionFilter):
    def __init__(self, allowed_group_keys):
        self._allowed = allowed_group_keys

    def AllowElement(self, elem):
        return is_element_valid_model(elem, self._allowed)

    def AllowReference(self, reference, position):
        return True


class LinkedModelSelectionFilter(ISelectionFilter):
    def __init__(self, host_doc, allowed_group_keys):
        self._doc = host_doc
        self._allowed = allowed_group_keys

    def AllowElement(self, elem):
        return isinstance(elem, RevitLinkInstance)

    def AllowReference(self, reference, position):
        try:
            if reference is None:
                return False
            lid = getattr(reference, "LinkedElementId", ElementId.InvalidElementId)
            if lid is None or lid == ElementId.InvalidElementId:
                return False
            link_inst = self._doc.GetElement(reference.ElementId)
            if not isinstance(link_inst, RevitLinkInstance):
                return False
            ldoc = link_inst.GetLinkDocument()
            if ldoc is None:
                return False
            lelem = ldoc.GetElement(lid)
            return is_element_valid_model(lelem, self._allowed)
        except Exception:
            return False


# ---------------------------------------------------------------------------
# Pre-selection Helper (supports Revit 2023+ Linked pre-selection too)
# ---------------------------------------------------------------------------

def _get_preselected_references():
    refs = []
    try:
        raw_refs = uidoc.Selection.GetReferences()
        if raw_refs:
            for r in raw_refs:
                if r is not None:
                    refs.append(r)
    except Exception:
        pass

    if not refs:
        try:
            ids = uidoc.Selection.GetElementIds()
            if ids:
                for eid in ids:
                    el = doc.GetElement(eid)
                    if el is not None and not isinstance(el, RevitLinkInstance):
                        try:
                            refs.append(Reference(el))
                        except Exception:
                            pass
        except Exception:
            pass
    return refs


# ---------------------------------------------------------------------------
# WPF Configuration Dialog
# ---------------------------------------------------------------------------

class FillRegionDialog(forms.WPFWindow):
    def __init__(self, xaml_path, view, fr_types, visible_links, preselected_refs, saved_cfg):
        super(FillRegionDialog, self).__init__(xaml_path)
        self.result = None
        self._view = view
        self._is_plan = is_plan_view(view)
        self._fr_type_map = {}
        self._cat_checkboxes = {}
        self._preselected_count = len(preselected_refs)
        self._link_count = len(visible_links)

        # Header status
        scale = 100
        try:
            if view.Scale and view.Scale > 0:
                scale = int(view.Scale)
        except Exception:
            scale = 100
        vkind = u"Mặt bằng" if self._is_plan else u"Mặt cắt / Mặt đứng / Chi tiết"
        self.txt_status.Text = u"View: {} ({}, 1:{}) • Link đang bật: {}".format(
            view.Name, vkind, scale, self._link_count
        )

        # Link source label
        if self._link_count > 0:
            link_titles = []
            for li in visible_links:
                try:
                    link_titles.append(li.GetLinkDocument().Title)
                except Exception:
                    pass
            if link_titles:
                preview = u", ".join(link_titles[:2])
                if len(link_titles) > 2:
                    preview += u", +{}".format(len(link_titles) - 2)
                self.chk_include_link.Content = u"Model Link ({} file: {})".format(
                    self._link_count, preview
                )
            else:
                self.chk_include_link.Content = u"Model Link ({} file)".format(self._link_count)
        else:
            self.chk_include_link.Content = u"Model Link (Không có link nào đang bật trong View)"

        # Filled Region Type ComboBox
        last_fr_name = saved_cfg.get("filled_region_type") or u""
        selected_idx = 0
        for idx, (name, ft) in enumerate(fr_types):
            self.cb_fr_type.Items.Add(name)
            self._fr_type_map[name] = ft
            if name == last_fr_name:
                selected_idx = idx
        if self.cb_fr_type.Items.Count > 0:
            self.cb_fr_type.SelectedIndex = selected_idx

        # Restore checkboxes
        self.chk_include_host.IsChecked = bool(saved_cfg.get("include_host", True))
        self.chk_include_link.IsChecked = bool(saved_cfg.get("include_link", True))
        self.chk_boolean_union.IsChecked = bool(saved_cfg.get("boolean_union", True))
        self.chk_clip_view.IsChecked = bool(saved_cfg.get("clip_to_view_range", True))

        if saved_cfg.get("box_rule") == u"enclosing":
            self.rb_box_enclosing.IsChecked = True
        else:
            self.rb_box_crossing.IsChecked = True

        # Preselection radio
        if self._preselected_count > 0:
            self.rb_mode_preselected.Visibility = Visibility.Visible
            self.rb_mode_preselected.Content = u"Dùng các đối tượng đang chọn sẵn ({} đối tượng)".format(
                self._preselected_count
            )

        # Selection mode restore
        last_mode = saved_cfg.get("selection_mode") or u"pick_box"
        if self._preselected_count > 0 and last_mode == u"preselected":
            self.rb_mode_preselected.IsChecked = True
        elif last_mode == u"pick_host":
            self.rb_mode_host.IsChecked = True
        elif last_mode == u"pick_link":
            self.rb_mode_link.IsChecked = True
        else:
            self.rb_mode_box.IsChecked = True

        # Category checkboxes
        saved_cat_key = "categories_plan" if self._is_plan else "categories_section"
        saved_cats = saved_cfg.get(saved_cat_key)
        if isinstance(saved_cats, list):
            active_cats = set(saved_cats)
        else:
            active_cats = set(default_category_keys_for_view(view))

        for gkey, glabel, _, _, _ in CATEGORY_GROUPS:
            cb = CheckBox()
            cb.Content = glabel
            cb.IsChecked = gkey in active_cats
            cb.Margin = Thickness(0, 2, 8, 2)
            self.grid_categories.Children.Add(cb)
            self._cat_checkboxes[gkey] = cb

        if not self._is_plan:
            self.txt_cat_hint.Text = (
                u"Gợi ý: trên Mặt cắt / Mặt đứng, Sàn/Trần/Mái đã được bật mặc định cùng Tường, Cột, Dầm, Móng."
            )

        # Wire events
        self.rb_mode_box.Checked += self._on_mode_changed
        self.rb_mode_host.Checked += self._on_mode_changed
        self.rb_mode_link.Checked += self._on_mode_changed
        self.rb_mode_preselected.Checked += self._on_mode_changed

        self.btn_cat_all.Click += self._on_cat_all
        self.btn_cat_struct.Click += self._on_cat_struct
        self.btn_cat_wallcol.Click += self._on_cat_wallcol
        self.btn_cat_default.Click += self._on_cat_default
        self.btn_cat_none.Click += self._on_cat_none

        self.btn_run.Click += self._on_run
        self.btn_cancel.Click += self._on_cancel

        self._update_ui_state()

    def _set_categories(self, keys):
        key_set = set(keys)
        for k, cb in self._cat_checkboxes.items():
            cb.IsChecked = k in key_set

    def _on_cat_all(self, sender, args):
        self._set_categories([g[0] for g in CATEGORY_GROUPS])

    def _on_cat_struct(self, sender, args):
        self._set_categories([
            u"walls", u"str_cols", u"arch_cols", u"framing", u"floors", u"foundations"
        ])

    def _on_cat_wallcol(self, sender, args):
        self._set_categories([u"walls", u"str_cols", u"arch_cols"])

    def _on_cat_default(self, sender, args):
        self._set_categories(default_category_keys_for_view(self._view))

    def _on_cat_none(self, sender, args):
        self._set_categories([])

    def _on_mode_changed(self, sender, args):
        self._update_ui_state()

    def _update_ui_state(self):
        is_box = bool(self.rb_mode_box.IsChecked)
        self.pnl_box_options.IsEnabled = is_box
        self.pnl_box_options.Opacity = 1.0 if is_box else 0.55
        self.pnl_sources.IsEnabled = is_box
        self.pnl_sources.Opacity = 1.0 if is_box else 0.55

        if is_box:
            self.btn_run.Content = u"Quét khung & Tạo Fill"
        elif bool(self.rb_mode_host.IsChecked):
            self.btn_run.Content = u"Chọn Host & Tạo Fill"
        elif bool(self.rb_mode_link.IsChecked):
            self.btn_run.Content = u"Chọn Link & Tạo Fill"
        else:
            self.btn_run.Content = u"Tạo Fill ngay"

    def _on_run(self, sender, args):
        sel_name = self.cb_fr_type.SelectedItem
        if not sel_name or sel_name not in self._fr_type_map:
            forms.alert(
                u"Vui lòng chọn loại Filled Region Type.",
                title=u"Tạo Filled Region",
            )
            return

        if bool(self.rb_mode_box.IsChecked):
            mode = u"pick_box"
        elif bool(self.rb_mode_host.IsChecked):
            mode = u"pick_host"
        elif bool(self.rb_mode_link.IsChecked):
            mode = u"pick_link"
        else:
            mode = u"preselected"

        inc_host = bool(self.chk_include_host.IsChecked)
        inc_link = bool(self.chk_include_link.IsChecked)
        if mode == u"pick_box" and not inc_host and not inc_link:
            forms.alert(
                u"Vui lòng tích ít nhất 1 nguồn: Model Host hoặc Model Link.",
                title=u"Tạo Filled Region",
            )
            return

        selected_cats = [k for k, cb in self._cat_checkboxes.items() if bool(cb.IsChecked)]
        if mode != u"preselected" and not selected_cats:
            forms.alert(
                u"Vui lòng tích chọn ít nhất 1 Category để lọc đối tượng.",
                title=u"Tạo Filled Region",
            )
            return

        box_rule = u"enclosing" if bool(self.rb_box_enclosing.IsChecked) else u"crossing"
        use_union = bool(self.chk_boolean_union.IsChecked)
        clip_view = bool(self.chk_clip_view.IsChecked)

        # Persist settings
        cfg_save = load_settings()
        cfg_save["filled_region_type"] = sel_name
        cfg_save["include_host"] = inc_host
        cfg_save["include_link"] = inc_link
        cfg_save["selection_mode"] = mode if mode != u"preselected" else u"pick_box"
        cfg_save["box_rule"] = box_rule
        cfg_save["boolean_union"] = use_union
        cfg_save["clip_to_view_range"] = clip_view
        cfg_save["categories_plan" if self._is_plan else "categories_section"] = selected_cats
        save_settings(cfg_save)

        self.result = {
            "fr_type": self._fr_type_map[sel_name],
            "fr_type_name": sel_name,
            "mode": mode,
            "include_host": inc_host,
            "include_link": inc_link,
            "box_enclosing": (box_rule == u"enclosing"),
            "allowed_categories": set(selected_cats),
            "boolean_union": use_union,
            "clip_to_view": clip_view,
        }
        self.DialogResult = True
        self.Close()

    def _on_cancel(self, sender, args):
        self.DialogResult = False
        self.Close()


# ---------------------------------------------------------------------------
# Continuous PickBox Loop with Persistent Color Highlight + Shift-Subtract
# ---------------------------------------------------------------------------

def _get_view_scale(view):
    try:
        if view is not None and view.Scale and view.Scale > 0:
            return int(view.Scale)
    except Exception:
        pass
    return 100


def _run_continuous_pickbox_flow(vframe, cfg):
    """Keep sweeping boxes across Host + Link with persistent color highlight until ESC.

    - Normal box drag -> adds matching elements & highlights them in bright Orange-Amber.
    - Shift + box drag -> removes matching elements from highlight.
    - ESC -> if >=1 element is highlighted, strips temporary highlight override and
      commits the single FilledRegion cleanly as 1 Undo entry; if 0 elements, rolls back.
    """
    enclosing = cfg["box_enclosing"]
    style = PickBoxStyle.Enclosing if enclosing else PickBoxStyle.Crossing
    rule_txt = u"Bao trọn" if enclosing else u"Chạm khung"
    scale = _get_view_scale(vframe.view)
    fr_type_id = cfg["fr_type"].Id
    use_union = cfg["boolean_union"]

    session = PickBoxSession(
        doc,
        vframe,
        include_host=cfg["include_host"],
        include_link=cfg["include_link"],
        allowed_group_keys=cfg["allowed_categories"],
        clip_to_view=cfg["clip_to_view"],
    )
    # Pre-index visible Host + Link elements BEFORE opening TransactionGroup
    session._ensure_indexed()
    clear_selection_highlight(uidoc)

    tg = TransactionGroup(doc, u"Tạo Filled Region từ đối tượng (Host + Link)")
    tg.Start()
    assimilated = False
    temp_fr_id = None

    try:
        while True:
            _, cur_stats = session.get_results()
            tot = cur_stats["host_count"] + cur_stats["link_count"]
            if tot == 0:
                prompt = (
                    u"Quét chọn Host + Link ({}) • Giữ Shift + quét để bớt • Nhấn ESC để thoát"
                ).format(rule_txt)
            else:
                prompt = (
                    u"Đang highlight: {} đối tượng ({} Host, {} Link) • Quét để thêm • "
                    u"Giữ Shift + quét để bớt • Nhấn ESC để tạo Fill"
                ).format(tot, cur_stats["host_count"], cur_stats["link_count"])

            shift_mon = _ShiftKeyMonitor()
            shift_mon.start()
            try:
                pb = uidoc.Selection.PickBox(style, prompt)
            except OperationCanceledException:
                shift_mon.stop_and_check()
                break

            is_shift = shift_mon.stop_and_check()
            box_uv = picked_box_to_uv(pb, vframe, view_scale=scale)
            # Single-click / Shift+click always acts as hit-test even in Enclosing mode
            eff_enclosing = False if is_picked_box_point_click(pb, vframe, view_scale=scale) else enclosing

            changed_cnt = (
                session.remove_box(box_uv, enclosing=eff_enclosing)
                if is_shift
                else session.add_box(box_uv, enclosing=eff_enclosing)
            )

            if changed_cnt > 0 or (temp_fr_id is not None and session.count() == 0):
                shapes_now, _ = session.get_results()
                temp_fr_id, _, _ = update_temp_highlight_region(
                    doc,
                    uidoc,
                    vframe,
                    fr_type_id,
                    temp_fr_id,
                    shapes_now,
                    use_boolean_union=use_union,
                )

        # User pressed ESC -> finalize if elements are highlighted, else rollback cleanly
        if session.count() > 0 and temp_fr_id is not None:
            final_fr = finalize_temp_highlight_region(doc, uidoc, vframe.view, temp_fr_id)
            if final_fr is not None:
                tg.Assimilate()
                assimilated = True
                return
        tg.RollBack()
        assimilated = True
        try:
            uidoc.RefreshActiveView()
        except Exception:
            pass
    finally:
        if not assimilated:
            try:
                if tg.HasStarted():
                    tg.RollBack()
            except Exception:
                pass
            try:
                uidoc.RefreshActiveView()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Main Execution Flow
# ---------------------------------------------------------------------------

def main():
    view = doc.ActiveView
    if not is_supported_view(view):
        forms.alert(
            u"Vui lòng mở View Mặt bằng (Floor/Ceiling/Structural/Area Plan), "
            u"Mặt cắt (Section), Mặt đứng (Elevation) hoặc Detail trước khi chạy lệnh.",
            title=u"Tạo Filled Region",
            exitscript=True,
        )

    fr_types = get_filled_region_types(doc)
    if not fr_types:
        forms.alert(
            u"Project chưa có Filled Region Type nào.",
            title=u"Tạo Filled Region",
            exitscript=True,
        )

    visible_links = get_visible_loaded_links(doc, view)
    preselected_refs = _get_preselected_references()
    saved_cfg = load_settings()

    xaml_path = os.path.join(_HERE, "ui.xaml")
    dlg = FillRegionDialog(
        xaml_path, view, fr_types, visible_links, preselected_refs, saved_cfg
    )
    if not dlg.ShowDialog() or dlg.result is None:
        return

    cfg = dlg.result
    vframe = ViewFrame(doc, view)

    try:
        mode = cfg["mode"]
        if mode == u"pick_box":
            _run_continuous_pickbox_flow(vframe, cfg)
            return

        shapes = []
        stats = {"host_count": 0, "link_count": 0, "link_names": []}

        if mode == u"pick_host":
            try:
                refs = uidoc.Selection.PickObjects(
                    ObjectType.Element,
                    HostModelSelectionFilter(cfg["allowed_categories"]),
                    u"Quét/Click chọn đối tượng Model Host (Ctrl thêm, Shift bớt), rồi bấm Finish",
                )
            except OperationCanceledException:
                return
            if not refs:
                return
            shapes, stats = collect_shapes_from_references(
                doc,
                vframe,
                refs,
                allowed_group_keys=cfg["allowed_categories"],
                clip_to_view=cfg["clip_to_view"],
            )
        elif mode == u"pick_link":
            if not visible_links:
                forms.alert(
                    u"Không tìm thấy Model Link nào đang bật trong View hiện hành.",
                    title=u"Tạo Filled Region",
                )
                return
            try:
                refs = uidoc.Selection.PickObjects(
                    ObjectType.LinkedElement,
                    LinkedModelSelectionFilter(doc, cfg["allowed_categories"]),
                    u"Click chọn các đối tượng trong Model Link, rồi bấm Finish trên Options Bar",
                )
            except OperationCanceledException:
                return
            if not refs:
                return
            shapes, stats = collect_shapes_from_references(
                doc,
                vframe,
                refs,
                allowed_group_keys=cfg["allowed_categories"],
                clip_to_view=cfg["clip_to_view"],
            )
        else:
            if not preselected_refs:
                return
            shapes, stats = collect_shapes_from_references(
                doc,
                vframe,
                preselected_refs,
                allowed_group_keys=None,
                clip_to_view=cfg["clip_to_view"],
            )

        if not shapes:
            forms.alert(
                u"Không tìm thấy đối tượng Model hợp lệ nào trong vùng đã chọn.",
                title=u"Tạo Filled Region",
            )
            return

        created_fr, _, _, err_msg = create_single_filled_region(
            doc,
            vframe,
            cfg["fr_type"].Id,
            shapes,
            use_boolean_union=cfg["boolean_union"],
        )

        if created_fr is None:
            forms.alert(
                err_msg or u"Không thể tạo Filled Region.",
                title=u"Tạo Filled Region",
            )
            return

        try:
            sel_ids = List[ElementId]()
            sel_ids.Add(created_fr.Id)
            uidoc.Selection.SetElementIds(sel_ids)
            uidoc.RefreshActiveView()
        except Exception:
            pass

    except Exception as ex:
        try:
            script.get_output().print_code(traceback.format_exc())
        except Exception:
            pass
        forms.alert(
            u"Lỗi trong quá trình thực thi:\n{}".format(ex),
            title=u"Tạo Filled Region",
        )


if __name__ == "__main__":
    main()
