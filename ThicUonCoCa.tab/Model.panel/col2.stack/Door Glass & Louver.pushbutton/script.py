# -*- coding: utf-8 -*-
"""Door Glass & Louver - Modeless WPF tool with realistic elevation preview.

Features:
- Select any Revit door before or after opening (with live SelectionChanged auto-sync).
- Reads actual 3D/2D door geometry oriented to the ActiveView so the preview matches the
  real door (clear W x H, frame, upper transom panel, swing/slide lines, left/right flip).
- Auto-detects Japanese & English parameters without manual mapping (including shared
  slit parameters like スリット幅/スリット左 and automatic frame datum offset calibration).
- Supports editing Glass, Louver, and simultaneous "Kính + Lá sách" (5-segment vertical
  chain + horizontal chain) directly on the preview and writes straight to current Type.
"""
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
from System.Diagnostics import Process
from System.Windows import (
    FontWeights,
    GridLength,
    HorizontalAlignment,
    TextAlignment,
    TextTrimming,
    Thickness,
    VerticalAlignment,
    Visibility,
)
from System.Windows.Controls import (
    Button,
    Canvas,
    ComboBox,
    ComboBoxItem,
    TextBlock,
    TextBox,
)
from System.Windows.Input import Key, Keyboard, ModifierKeys
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Media import (
    Color,
    DoubleCollection,
    SolidColorBrush,
)
from System.Windows.Shapes import Ellipse, Line, Rectangle

from Autodesk.Revit.DB import ElementId
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI import ExternalEvent, IExternalEventHandler
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

from pyrevit import forms, revit

# Reload helper modules cleanly on reload / re-run
for _mod_name in ("door_mapping_store", "door_geometry_engine", "door_param_engine"):
    if _mod_name in sys.modules:
        try:
            del sys.modules[_mod_name]
        except Exception:
            pass

from door_mapping_store import (
    delete_family_mapping_profile,
    load_tool_settings,
    save_family_mapping_profile,
    save_tool_settings,
)
from door_param_engine import (
    LEAF_LABELS,
    ROLE_KEYS,
    ROLE_LABELS,
    FeatureModel,
    analyze_revit_door,
    apply_door_analysis_changes,
    fmt_mm,
    get_id_val,
    is_door_element,
    parse_mm,
    to_unicode,
)


def _brush(r, g, b, a=255):
    return SolidColorBrush(Color.FromArgb(a, r, g, b))


# Theme palette (Magenta #E11D74 + Monstera Teal #1B6E5E + Mint #26C48E)
BR_DIM_PINK = _brush(225, 29, 116)
BR_DIM_DARK_PINK = _brush(184, 13, 87)
BR_TEAL = _brush(27, 110, 94)
BR_MINT = _brush(38, 196, 142)
BR_LEAF_FILL = _brush(253, 246, 250)
BR_LEAF_INACTIVE = _brush(245, 247, 250)
BR_TRANSOM_FILL = _brush(244, 246, 249)
BR_FRAME_FILL = _brush(232, 236, 241)
BR_FRAME_STROKE = _brush(31, 41, 55)
BR_FRAME_LIGHT = _brush(156, 163, 175)
BR_SWING_LINE = _brush(100, 116, 139)
BR_GLASS_FILL = _brush(224, 247, 241, 215)
BR_GLASS_STROKE = _brush(27, 110, 94)
BR_GLASS_FADED = _brush(224, 247, 241, 115)
BR_LOUVER_FILL = _brush(236, 241, 247, 230)
BR_LOUVER_STROKE = _brush(71, 85, 105)
BR_LOUVER_SLAT = _brush(38, 196, 142)
BR_MUTED_DIM = _brush(107, 114, 128)
BR_WHITE = _brush(255, 255, 255)
BR_SOLVED_BG = _brush(240, 253, 244)
BR_LOCKED_BG = _brush(243, 244, 246)
BR_ERR_BG = _brush(254, 242, 242)
BR_ERR_BORDER = _brush(220, 38, 38)
BR_OK_BG = _brush(236, 253, 245)
BR_WARN_BG = _brush(255, 251, 235)
BR_WARN_BORDER = _brush(217, 119, 6)
BR_CHIP_ACTIVE_BG = _brush(225, 29, 116)
BR_CHIP_COMB_BG = _brush(27, 110, 94)
BR_CHIP_IDLE_BG = _brush(255, 255, 255)
BR_CHIP_IDLE_BORDER = _brush(203, 213, 225)
BR_TEXT_DARK = _brush(31, 41, 55)


class DoorSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return is_door_element(elem)

    def AllowReference(self, ref, pt):
        return False


def _make_element_id(int_val):
    try:
        return ElementId(int(int_val))
    except Exception:
        try:
            from System import Int64
            return ElementId(Int64(int_val))
        except Exception:
            return None


def _get_first_selected_door(uidoc, doc):
    if uidoc is None or doc is None:
        return None
    try:
        ids = uidoc.Selection.GetElementIds()
        for eid in ids:
            el = doc.GetElement(eid)
            if is_door_element(el):
                return el
    except Exception:
        pass
    return None


def _safe_active_view(uidoc):
    try:
        return uidoc.ActiveView if uidoc is not None else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# ExternalEventHandler
# ---------------------------------------------------------------------------
class DoorGlassLouverEventHandler(IExternalEventHandler):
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
        view = _safe_active_view(uidoc)

        try:
            if act == "pick":
                self.window.execute_pick_in_revit(uidoc, doc, view)
            elif act == "reload_current":
                self.window.execute_reload_current_in_revit(doc, view, data)
            elif act == "apply":
                self.window.execute_apply_in_revit(doc, view, data)
        except Exception as ex:
            self.window.set_status(u"Lỗi thực thi Revit API: {0}".format(to_unicode(ex)), level="error")

    def GetName(self):
        return "DoorGlassLouverExternalEventHandler"


# ---------------------------------------------------------------------------
# Modeless WPF Window
# ---------------------------------------------------------------------------
class DoorGlassLouverWindow(forms.WPFWindow):
    def __init__(self, xaml_path, handler, ext_event, uiapp, init_uidoc, init_doc):
        super(DoorGlassLouverWindow, self).__init__(xaml_path)
        self.handler = handler
        self.ext_event = ext_event
        self.uiapp = uiapp
        self.handler.window = self

        self.settings = load_tool_settings()
        self.analysis = None
        # active_tab_id can be "main:glass", "main:louver", "main:combined", "sub:glass", "sub:louver", "sub:combined"
        self.active_tab_id = None
        self.mapping_drawer_open = bool(self.settings.get("show_mapping_panel", False))
        self.auto_sync_enabled = bool(self.settings.get("auto_sync_selection", True))

        self._suppress_ui = False
        self._dim_textboxes = {}  # tag_str -> TextBox
        self._mapping_combos = {}
        self._selection_hooked = False

        try:
            w = float(self.settings.get("window_width", 1040.0))
            h = float(self.settings.get("window_height", 720.0))
            if 780.0 <= w <= 2200.0:
                self.Width = w
            if 560.0 <= h <= 1400.0:
                self.Height = h
        except Exception:
            pass

        self.chk_auto_sync.IsChecked = self.auto_sync_enabled
        self._apply_mapping_drawer_state()
        self._set_revit_owner()
        self._wire_events()
        self._hook_revit_selection_changed()

        init_door = _get_first_selected_door(init_uidoc, init_doc)
        if init_door is not None:
            an = analyze_revit_door(init_doc, init_door, active_view=_safe_active_view(init_uidoc))
            self.load_analysis(an)
        else:
            self._render_empty_state(
                u"Chưa có cửa nào được chọn",
                u"Bạn có thể click chọn trực tiếp 1 cửa trên View Revit, hoặc bấm nút 'Chọn cửa (Pick)' ở trên.",
                show_map_btn=False,
            )

    def _set_revit_owner(self):
        try:
            helper = WindowInteropHelper(self)
            helper.Owner = Process.GetCurrentProcess().MainWindowHandle
        except Exception:
            pass

    def _wire_events(self):
        self.btn_pick_door.Click += self._on_pick_click
        self.chk_auto_sync.Checked += self._on_auto_sync_changed
        self.chk_auto_sync.Unchecked += self._on_auto_sync_changed
        self.btn_toggle_mapping.Click += self._on_toggle_mapping_click
        self.btn_empty_add_map.Click += self._on_open_mapping_click

        self.chk_feature_visible.Checked += self._on_feature_visible_1_changed
        self.chk_feature_visible.Unchecked += self._on_feature_visible_1_changed
        self.chk_feature_visible_2.Checked += self._on_feature_visible_2_changed
        self.chk_feature_visible_2.Unchecked += self._on_feature_visible_2_changed
        self.btn_center_h.Click += self._on_center_h_click
        self.btn_center_v.Click += self._on_center_v_click
        self.btn_swap_lr.Click += self._on_swap_lr_click

        self.btn_add_main_glass.Click += lambda s, a: self._on_add_manual_feature("main", "glass")
        self.btn_add_main_louver.Click += lambda s, a: self._on_add_manual_feature("main", "louver")
        self.btn_add_sub_glass.Click += lambda s, a: self._on_add_manual_feature("sub", "glass")
        self.btn_add_sub_louver.Click += lambda s, a: self._on_add_manual_feature("sub", "louver")

        self.tb_leaf_w_ref.LostFocus += self._on_leaf_ref_changed
        self.tb_leaf_w_ref.KeyDown += self._on_leaf_ref_keydown
        self.tb_leaf_h_ref.LostFocus += self._on_leaf_ref_changed
        self.tb_leaf_h_ref.KeyDown += self._on_leaf_ref_keydown

        self.btn_save_map.Click += self._on_save_map_click
        self.btn_reset_auto_map.Click += self._on_reset_auto_map_click

        self.btn_reset_values.Click += self._on_reset_values_click
        self.btn_apply.Click += self._on_apply_click
        self.btn_close.Click += self._on_close_click

        self.cnv_preview.SizeChanged += self._on_canvas_size_changed
        self.PreviewKeyDown += self._on_window_preview_keydown
        self.Closed += self._on_window_closed

    def _hook_revit_selection_changed(self):
        if self.uiapp is None:
            return
        try:
            self.uiapp.SelectionChanged += self._on_revit_selection_changed
            self._selection_hooked = True
        except Exception:
            self._selection_hooked = False

    def _unhook_revit_selection_changed(self):
        if self.uiapp is not None and self._selection_hooked:
            try:
                self.uiapp.SelectionChanged -= self._on_revit_selection_changed
            except Exception:
                pass
            self._selection_hooked = False

    def _on_revit_selection_changed(self, sender, args):
        if not self.auto_sync_enabled:
            return
        try:
            doc = args.GetDocument()
            sel_ids = args.GetSelectedElements()
            if doc is None or sel_ids is None:
                return
            picked_door = None
            for eid in sel_ids:
                el = doc.GetElement(eid)
                if is_door_element(el):
                    picked_door = el
                    break
            if picked_door is None:
                return
            new_id = get_id_val(picked_door.Id)
            if self.analysis is not None and self.analysis.door_id == new_id:
                return
            view = None
            try:
                if self.uiapp is not None and self.uiapp.ActiveUIDocument is not None:
                    view = self.uiapp.ActiveUIDocument.ActiveView
            except Exception:
                view = None
            an = analyze_revit_door(doc, picked_door, active_view=view)
            if an is not None:
                self.Dispatcher.BeginInvoke(Action(lambda: self.load_analysis(an)))
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # Revit API Execution Methods
    # -----------------------------------------------------------------------
    def execute_pick_in_revit(self, uidoc, doc, view):
        try:
            ref = uidoc.Selection.PickObject(
                ObjectType.Element,
                DoorSelectionFilter(),
                u"Chọn 1 cửa để chỉnh kích thước & vị trí kính / lá sách (ESC để hủy)",
            )
            if ref is None:
                return
            el = doc.GetElement(ref.ElementId)
            if not is_door_element(el):
                self.set_status(u"Đối tượng vừa chọn không phải là Cửa (Door).", level="warn")
                return
            an = analyze_revit_door(doc, el, active_view=view)
            self.load_analysis(an)
            self.Activate()
        except OperationCanceledException:
            self.set_status(u"Đã hủy chọn cửa.", level="info")
        except Exception as ex:
            self.set_status(u"Không thể chọn cửa: {0}".format(to_unicode(ex)), level="error")

    def execute_reload_current_in_revit(self, doc, view, door_id_int):
        if door_id_int is None or door_id_int < 0:
            return
        eid = _make_element_id(door_id_int)
        if eid is None:
            return
        el = doc.GetElement(eid)
        if is_door_element(el):
            an = analyze_revit_door(doc, el, active_view=view)
            self.load_analysis(an, keep_tab_id=self.active_tab_id)

    def execute_apply_in_revit(self, doc, view, analysis):
        if analysis is None:
            return
        eid = _make_element_id(analysis.door_id)
        live_door = doc.GetElement(eid) if eid is not None else None
        if not is_door_element(live_door):
            self.set_status(u"Không tìm thấy cửa trong mô hình (có thể đã bị xóa).", level="error")
            return

        res = apply_door_analysis_changes(doc, analysis, live_door=live_door, active_view=view)
        errs = res.get("errors", [])
        updated = res.get("updated", 0)

        # Preserve any manual leaf reference W/H overrides across Apply reload!
        keep_custom = dict(analysis.custom_leaf_dims) if getattr(analysis, "custom_leaf_dims", None) else None
        refreshed = analyze_revit_door(doc, live_door, active_view=view, custom_leaf_dims=keep_custom)
        if refreshed is not None:
            self.load_analysis(refreshed, keep_tab_id=self.active_tab_id, silent=True)

        if errs:
            self.set_status(
                u"Đã ghi {0} tham số, có cảnh báo: {1}".format(updated, u" | ".join(errs[:2])),
                level="error",
            )
        elif updated == 0:
            self.set_status(u"Không có thay đổi nào cần cập nhật vào Revit.", level="info")
        else:
            cnt = refreshed.same_type_count if refreshed else analysis.same_type_count
            self.set_status(
                u"Đã cập nhật {0} tham số trực tiếp vào Type hiện tại ({1} cửa cùng Type).".format(updated, cnt),
                level="ok",
            )

    # -----------------------------------------------------------------------
    # Active Tab / Mode Helpers
    # -----------------------------------------------------------------------
    def _is_combined_mode(self):
        return bool(self.active_tab_id and self.active_tab_id.endswith(":combined"))

    def _get_active_combined_pair(self):
        if self.analysis is None or not self._is_combined_mode():
            return None
        return self.analysis.get_combined_pair(self.active_tab_id)

    def _get_active_feature(self):
        if self.analysis is None or not self.active_tab_id:
            return None
        if self._is_combined_mode():
            pair = self._get_active_combined_pair()
            return pair.glass if pair is not None else None
        return self.analysis.get_feature(self.active_tab_id)

    def _get_active_leaf_key(self):
        if not self.active_tab_id or ":" not in self.active_tab_id:
            return "main"
        return self.active_tab_id.split(":", 1)[0]

    # -----------------------------------------------------------------------
    # UI State Loading & Feature Tabs
    # -----------------------------------------------------------------------
    def load_analysis(self, analysis, keep_tab_id=None, silent=False):
        self.analysis = analysis
        if analysis is None:
            self._render_empty_state(
                u"Chưa có cửa để hiển thị",
                u"Chọn 1 cửa trên Revit để bắt đầu.",
                show_map_btn=False,
            )
            return

        self.txt_door_title.Text = u"{0}  :  {1}".format(analysis.family_name, analysis.type_name)
        self.txt_type_count.Text = u"{0} cửa cùng Type".format(analysis.same_type_count)
        self.brd_type_count.Visibility = Visibility.Visible
        self.brd_profile_badge.Visibility = Visibility.Visible if analysis.used_saved_profile else Visibility.Collapsed

        kind_labels = {
            "sliding_single": u"Cửa trượt 1 cánh",
            "sliding_double": u"Cửa trượt 2 cánh",
            "swing_double": u"Cửa mở 2 cánh",
            "swing_uneven": u"Cửa 2 cánh lệch (親子)",
            "swing_single": u"Cửa mở 1 cánh",
        }
        kind_txt = kind_labels.get(analysis.door_kind, u"Cửa")
        upper_tag = u" • {0} {1} mm".format(analysis.upper_panel_label, fmt_mm(analysis.upper_panel_h)) if analysis.upper_panel_h > 40.0 else u""
        geom_tag = u" • Đồng bộ Model" if (analysis.geom_snap and analysis.geom_snap.valid) else u""
        if analysis.is_double:
            dim_txt = u"{0} • Cánh chính {1}×{2} mm | Cánh phụ {3}×{4} mm{5}{6}".format(
                kind_txt,
                fmt_mm(analysis.main_leaf_w),
                fmt_mm(analysis.main_leaf_h),
                fmt_mm(analysis.sub_leaf_w),
                fmt_mm(analysis.sub_leaf_h),
                upper_tag,
                geom_tag,
            )
        else:
            dim_txt = u"{0} • Lọt lòng W={1} × H={2} mm{3}{4}".format(
                kind_txt,
                fmt_mm(analysis.main_leaf_w),
                fmt_mm(analysis.main_leaf_h),
                upper_tag,
                geom_tag,
            )
        self.txt_door_subtitle.Text = dim_txt

        # Choose active tab: default to "Kính + Lá sách" when door has both!
        valid_tab_ids = [f.feature_id for f in analysis.features] + [p.pair_id for p in analysis.combined_pairs]
        if keep_tab_id and keep_tab_id in valid_tab_ids:
            self.active_tab_id = keep_tab_id
        elif analysis.combined_pairs:
            self.active_tab_id = analysis.combined_pairs[0].pair_id
        elif analysis.features:
            self.active_tab_id = analysis.features[0].feature_id
        else:
            self.active_tab_id = None

        self._rebuild_feature_tabs()
        self._refresh_active_feature_controls()
        self._rebuild_mapping_drawer()
        self._draw_preview()

        if not silent:
            if not analysis.features:
                self.set_status(
                    u"Không tự nhận diện được parameter Kính/Lá sách trên Family này. Bấm 'Map Parameter ▸' để gán thủ công.",
                    level="warn",
                )
            elif analysis.combined_pairs:
                self.set_status(
                    u"Đã tự nhận diện cả Kính & Lá sách — đang mở chế độ chỉnh đồng thời 'Kính + Lá sách'.",
                    level="info",
                )
            else:
                names = u", ".join([f.full_title for f in analysis.features])
                self.set_status(
                    u"Đã tự nhận diện: {0}. Nhập số trực tiếp trên hình preview rồi bấm 'Áp dụng vào Revit'.".format(names),
                    level="info",
                )

    def _rebuild_feature_tabs(self):
        self.pnl_feature_tabs.Children.Clear()
        if self.analysis is None or not self.analysis.features:
            tb = TextBlock()
            tb.Text = u"Chưa có nhóm Kính / Lá sách — bấm 'Map Parameter ▸' để gán thủ công"
            tb.Foreground = BR_MUTED_DIM
            tb.VerticalAlignment = VerticalAlignment.Center
            self.pnl_feature_tabs.Children.Add(tb)
            return

        # Build clean ordered tabs: per leaf -> Glass, Louver, and Combined ("Kính + Lá sách")!
        tab_items = []
        for lkey in ("main", "sub"):
            g = self.analysis.get_feature(u"{0}:glass".format(lkey))
            l = self.analysis.get_feature(u"{0}:louver".format(lkey))
            comb = self.analysis.get_combined_pair(u"{0}:combined".format(lkey))

            if comb is not None:
                tab_items.append((comb.pair_id, comb.full_title, True))
            if g is not None:
                lbl = u"{0}{1}".format(g.full_title, u"" if g.visible else u" (Tắt)")
                tab_items.append((g.feature_id, lbl, False))
            if l is not None:
                lbl = u"{0}{1}".format(l.full_title, u"" if l.visible else u" (Tắt)")
                tab_items.append((l.feature_id, lbl, False))

        for tid, label, is_comb in tab_items:
            is_active = (tid == self.active_tab_id)
            btn = Button()
            btn.Content = label
            btn.Height = 26
            btn.Padding = Thickness(12, 0, 12, 0)
            btn.Margin = Thickness(0, 0, 6, 0)
            btn.FontWeight = FontWeights.SemiBold
            btn.BorderThickness = Thickness(1)
            if is_active:
                btn.Background = BR_CHIP_COMB_BG if is_comb else BR_CHIP_ACTIVE_BG
                btn.BorderBrush = BR_TEAL if is_comb else BR_DIM_DARK_PINK
                btn.Foreground = BR_WHITE
            else:
                btn.Background = BR_CHIP_IDLE_BG
                btn.BorderBrush = BR_MINT if is_comb else BR_CHIP_IDLE_BORDER
                btn.Foreground = BR_TEAL if is_comb else BR_TEXT_DARK

            target_tid = tid
            btn.Click += lambda s, a, t=target_tid: self._on_select_feature_tab(t)
            self.pnl_feature_tabs.Children.Add(btn)

    def _on_select_feature_tab(self, tab_id):
        if self.active_tab_id == tab_id:
            return
        self.active_tab_id = tab_id
        self._rebuild_feature_tabs()
        self._refresh_active_feature_controls()
        self._rebuild_mapping_drawer()
        self._draw_preview()

    def _refresh_active_feature_controls(self):
        self._suppress_ui = True
        try:
            if self._is_combined_mode():
                pair = self._get_active_combined_pair()
                if pair is None:
                    self.chk_feature_visible.Visibility = Visibility.Collapsed
                    self.chk_feature_visible_2.Visibility = Visibility.Collapsed
                    return
                g, l = pair.glass, pair.louver
                if g.has_param("visible"):
                    self.chk_feature_visible.Visibility = Visibility.Visible
                    self.chk_feature_visible.Content = u"Hiện Kính"
                    self.chk_feature_visible.IsChecked = bool(g.visible)
                    self.chk_feature_visible.IsEnabled = g.is_role_editable("visible")
                else:
                    self.chk_feature_visible.Visibility = Visibility.Collapsed

                if l.has_param("visible"):
                    self.chk_feature_visible_2.Visibility = Visibility.Visible
                    self.chk_feature_visible_2.Content = u"Hiện Lá sách"
                    self.chk_feature_visible_2.IsChecked = bool(l.visible)
                    self.chk_feature_visible_2.IsEnabled = l.is_role_editable("visible")
                else:
                    self.chk_feature_visible_2.Visibility = Visibility.Collapsed

                can_h = g.is_role_editable("offset_left") or g.is_role_editable("offset_right") or l.is_role_editable("offset_left") or l.is_role_editable("offset_right")
                self.btn_center_h.IsEnabled = can_h
                self.btn_center_v.IsEnabled = False  # vertical centering belongs to single feature tab
                self.btn_swap_lr.IsEnabled = can_h
                self.tb_leaf_w_ref.Text = fmt_mm(g.leaf_w)
                self.tb_leaf_h_ref.Text = fmt_mm(g.leaf_h)
                return

            self.chk_feature_visible_2.Visibility = Visibility.Collapsed
            feat = self._get_active_feature()
            if feat is None:
                self.chk_feature_visible.Visibility = Visibility.Collapsed
                self.btn_center_h.IsEnabled = False
                self.btn_center_v.IsEnabled = False
                self.btn_swap_lr.IsEnabled = False
                self.tb_leaf_w_ref.Text = u""
                self.tb_leaf_h_ref.Text = u""
                return

            has_vis = feat.has_param("visible")
            self.chk_feature_visible.Visibility = Visibility.Visible if has_vis else Visibility.Collapsed
            if has_vis:
                self.chk_feature_visible.Content = u"Hiện {0}".format(feat.title)
                self.chk_feature_visible.IsChecked = bool(feat.visible)
                self.chk_feature_visible.IsEnabled = feat.is_role_editable("visible")

            can_h = feat.is_role_editable("offset_left") or feat.is_role_editable("offset_right")
            can_v = feat.is_role_editable("offset_top") or feat.is_role_editable("offset_bottom")
            self.btn_center_h.IsEnabled = can_h
            self.btn_center_v.IsEnabled = can_v
            self.btn_swap_lr.IsEnabled = can_h

            self.tb_leaf_w_ref.Text = fmt_mm(feat.leaf_w)
            self.tb_leaf_h_ref.Text = fmt_mm(feat.leaf_h)
        finally:
            self._suppress_ui = False

    def _render_empty_state(self, title, desc, show_map_btn=False):
        self.cnv_preview.Children.Clear()
        self._dim_textboxes = {}
        self.txt_empty_title.Text = title
        self.txt_empty_desc.Text = desc
        self.btn_empty_add_map.Visibility = Visibility.Visible if show_map_btn else Visibility.Collapsed
        self.pnl_empty_state.Visibility = Visibility.Visible

    # -----------------------------------------------------------------------
    # Realistic Elevation Preview Renderer (Model Geometry + Interactive Dims)
    # -----------------------------------------------------------------------
    def _draw_preview(self):
        self.cnv_preview.Children.Clear()
        self._dim_textboxes = {}

        if self.analysis is None:
            self._render_empty_state(
                u"Chưa có cửa để hiển thị",
                u"Chọn 1 cửa trên Revit (trước hoặc sau khi mở bảng) để xem preview kích thước.",
                show_map_btn=False,
            )
            return

        is_comb = self._is_combined_mode()
        active_pair = self._get_active_combined_pair() if is_comb else None
        active_feat = self._get_active_feature()
        if active_feat is None and active_pair is None:
            self._render_empty_state(
                u"Không tìm thấy tham số Kính / Lá sách tự động",
                u"Family '{0}' có thể dùng tên tham số đặc biệt. Bấm nút bên dưới để gán thủ công và lưu cho Family này.".format(
                    self.analysis.family_name
                ),
                show_map_btn=True,
            )
            return

        self.pnl_empty_state.Visibility = Visibility.Collapsed

        cw = float(self.cnv_preview.ActualWidth)
        ch = float(self.cnv_preview.ActualHeight)
        if cw < 120.0 or ch < 120.0:
            return

        geom = self.analysis.geom_snap
        has_geom = bool(geom is not None and geom.valid)

        is_double = self.analysis.is_double and self.analysis.sub_leaf_w > 100.0
        main_w = max(200.0, self.analysis.main_leaf_w)
        main_h = max(400.0, self.analysis.main_leaf_h)
        sub_w = max(200.0, self.analysis.sub_leaf_w) if is_double else 0.0
        sub_h = max(400.0, self.analysis.sub_leaf_h) if is_double else main_h

        # Optional transom / upper panel height above leaf (e.g. ラフ高 2600 - 高さ 2100 = 500mm)
        transom_h = 0.0
        transom_lbl = self.analysis.upper_panel_label
        if self.analysis.upper_panel_h > 40.0:
            transom_h = min(1000.0, float(self.analysis.upper_panel_h))
        elif has_geom and getattr(geom, "upper_panel_h", 0.0) > 40.0:
            transom_h = min(1000.0, float(geom.upper_panel_h))

        is_sliding_single = (self.analysis.door_kind == "sliding_single") and not is_double
        ghost_w = main_w * 0.40 if is_sliding_single else 0.0

        total_model_w = ghost_w + main_w + sub_w
        total_model_h = max(main_h, sub_h) + transom_h

        # Determine if bottom horizontal chain is needed (combined mode with unaligned glass & louver)
        need_bottom_h_chain = bool(is_comb and active_pair is not None and not active_pair.is_horizontally_aligned())

        pad_left = 78.0
        pad_right = 148.0
        pad_top = 86.0
        pad_bottom = 92.0 if need_bottom_h_chain else 58.0

        avail_w = max(80.0, cw - pad_left - pad_right)
        avail_h = max(120.0, ch - pad_top - pad_bottom)
        scale = min(avail_w / total_model_w, avail_h / total_model_h)

        draw_total_w = total_model_w * scale
        draw_total_h = total_model_h * scale

        origin_x = pad_left + (avail_w - draw_total_w) / 2.0
        origin_y = pad_top + (avail_h - draw_total_h) / 2.0

        floor_y = origin_y + draw_total_h
        main_x = origin_x + ghost_w * scale
        main_w_px = main_w * scale
        main_h_px = main_h * scale
        main_y = floor_y - main_h_px

        # Floor line
        self._add_line(origin_x - 28.0, floor_y, origin_x + draw_total_w + 34.0, floor_y, BR_FRAME_LIGHT, 1.0)

        # Ghost dashed sliding leaf on left for single sliding door
        if is_sliding_single and ghost_w > 1.0:
            gw_px = ghost_w * scale
            self._add_rect(origin_x, main_y, gw_px, main_h_px, None, BR_FRAME_LIGHT, 1.1, dashed=True)
            overlap_px = min(22.0, main_w_px * 0.12)
            self._add_line(main_x + overlap_px, main_y, main_x + overlap_px, floor_y, BR_FRAME_LIGHT, 1.0, dashed=True)

        # Build leaf rect dictionary
        leaf_rects = {
            "main": (main_x, main_y, main_w_px, main_h_px, main_w, main_h)
        }
        if is_double:
            sub_x = main_x + main_w_px + 2.0
            sub_w_px = sub_w * scale
            sub_h_px = sub_h * scale
            sub_y = floor_y - sub_h_px
            leaf_rects["sub"] = (sub_x, sub_y, sub_w_px, sub_h_px, sub_w, sub_h)

        # Outer frame strip matching actual frame thickness (e.g. 15mm A1 frame)
        frame_px = max(3.5, min(9.0, (geom.frame_left_mm if (has_geom and geom.frame_left_mm > 3.0) else 20.0) * scale))
        all_l = min(r[0] for r in leaf_rects.values())
        all_r = max(r[0] + r[2] for r in leaf_rects.values())
        all_top = min(r[1] for r in leaf_rects.values()) - (transom_h * scale)

        # Frame outer box behind leaves
        self._add_rect(
            all_l - frame_px,
            all_top - frame_px,
            (all_r - all_l) + frame_px * 2.0,
            (floor_y - all_top) + frame_px,
            BR_FRAME_FILL,
            BR_FRAME_STROKE,
            1.5,
        )

        # Optional Transom / Upper Panel (上部パネル / 上部ガラス) above door leaf
        if transom_h > 10.0:
            tr_h_px = transom_h * scale
            tr_y = min(r[1] for r in leaf_rects.values()) - tr_h_px
            is_upper_glass = (u"ガラス" in transom_lbl)
            tr_fill = BR_GLASS_FADED if is_upper_glass else BR_TRANSOM_FILL
            self._add_rect(all_l, tr_y, all_r - all_l, tr_h_px, tr_fill, BR_FRAME_STROKE, 1.2)
            if is_upper_glass and tr_h_px >= 14.0:
                tick = min(12.0, tr_h_px * 0.35)
                self._add_line(all_l + 4.0, tr_y + 4.0, all_l + 4.0 + tick, tr_y + 4.0 + tick, BR_TEAL, 0.9)
                self._add_line(all_r - 4.0 - tick, tr_y + tr_h_px - 4.0 - tick, all_r - 4.0, tr_y + tr_h_px - 4.0, BR_TEAL, 0.9)
            if tr_h_px >= 16.0:
                self._add_label(
                    u"{0} ({1})".format(transom_lbl, fmt_mm(transom_h)),
                    (all_l + all_r) / 2.0,
                    tr_y + tr_h_px / 2.0 - 7.0,
                    BR_MUTED_DIM,
                    font_size=10.0,
                )

        active_leaf_key = self._get_active_leaf_key()

        # Render door leaf panels + realistic swing/sliding elevation symbols!
        for lkey, rect_info in leaf_rects.items():
            lx, ly, lw_px, lh_px, lw_mm, lh_mm = rect_info
            is_active_leaf = (lkey == active_leaf_key)
            fill_br = BR_LEAF_FILL if is_active_leaf else BR_LEAF_INACTIVE
            stroke_br = BR_FRAME_STROKE if is_active_leaf else BR_FRAME_LIGHT
            self._add_rect(lx, ly, lw_px, lh_px, fill_br, stroke_br, 1.5 if is_active_leaf else 1.1)

            # Draw realistic elevation opening lines
            if self.analysis.door_kind.startswith("sliding"):
                arr_y = ly + lh_px * 0.52
                arr_cx = lx + lw_px * 0.46
                arr_len = min(36.0, lw_px * 0.24)
                slide_right = (lkey == "sub") or (
                    lkey == "main" and not is_double and has_geom and not getattr(geom, "pocket_on_left", True)
                )
                if slide_right:
                    self._add_line(arr_cx - arr_len / 2.0, arr_y, arr_cx + arr_len / 2.0, arr_y, BR_SWING_LINE, 1.1)
                    self._add_line(arr_cx + arr_len / 2.0, arr_y, arr_cx + arr_len / 2.0 - 8.0, arr_y - 3.5, BR_SWING_LINE, 1.1)
                else:
                    self._add_line(arr_cx - arr_len / 2.0, arr_y, arr_cx + arr_len / 2.0, arr_y, BR_SWING_LINE, 1.1)
                    self._add_line(arr_cx - arr_len / 2.0, arr_y, arr_cx - arr_len / 2.0 + 8.0, arr_y - 3.5, BR_SWING_LINE, 1.1)
            else:
                # Draw real swing triangle '<' or '>' matching Revit section/elevation!
                drew_real = False
                if has_geom and geom.swing_lines and lkey == "main" and not is_double:
                    sx_g = lw_px / max(1.0, lw_mm)
                    sy_g = lh_px / max(1.0, lh_mm)
                    for u0, z0, u1, z1 in geom.swing_lines:
                        x1 = lx + u0 * sx_g
                        y1 = floor_y - z0 * sy_g
                        x2 = lx + u1 * sx_g
                        y2 = floor_y - z1 * sy_g
                        self._add_line(x1, y1, x2, y2, BR_SWING_LINE, 1.0)
                        drew_real = True

                if not drew_real:
                    if is_double:
                        # Double swing: outer edges are hinges -> left leaf points '>', right leaf points '<'
                        hinge_left = (lkey == "main")
                    else:
                        hinge_left = geom.hinge_on_left if has_geom else True
                    mid_y = ly + lh_px * 0.5
                    if hinge_left:
                        self._add_line(lx, ly, lx + lw_px, mid_y, BR_SWING_LINE, 0.9, dashed=True)
                        self._add_line(lx, ly + lh_px, lx + lw_px, mid_y, BR_SWING_LINE, 0.9, dashed=True)
                    else:
                        self._add_line(lx + lw_px, ly, lx, mid_y, BR_SWING_LINE, 0.9, dashed=True)
                        self._add_line(lx + lw_px, ly + lh_px, lx, mid_y, BR_SWING_LINE, 0.9, dashed=True)

            if is_double:
                lbl = LEAF_LABELS.get(lkey, lkey)
                self._add_label(
                    u"{0} ({1})".format(lbl, fmt_mm(lw_mm)),
                    lx + lw_px / 2.0,
                    floor_y + 12.0,
                    BR_TEAL if is_active_leaf else BR_MUTED_DIM,
                    font_size=11.0,
                    bold=is_active_leaf,
                )

        # Render ALL Glass & Louver openings on their real calibrated positions
        has_sub_features = any(f.leaf_key == "sub" for f in self.analysis.features)
        is_symmetric_double = (
            is_double
            and not has_sub_features
            and self.analysis.door_kind in ("swing_double", "sliding_double")
            and "sub" in leaf_rects
        )

        for feat in self.analysis.features:
            if feat.leaf_key not in leaf_rects:
                continue
            lx, ly, lw_px, lh_px, lw_mm, lh_mm = leaf_rects[feat.leaf_key]
            sx = lw_px / max(1.0, feat.leaf_w)
            sy = lh_px / max(1.0, feat.leaf_h)

            fx = lx + feat.left * sx
            fy = ly + feat.top * sy
            fw_px = max(2.0, feat.width * sx)
            fh_px = max(2.0, feat.height * sy)

            if is_comb and active_pair is not None:
                is_hi = (feat is active_pair.glass or feat is active_pair.louver)
            else:
                is_hi = (active_feat is not None and feat.feature_id == active_feat.feature_id)

            self._draw_feature_shape(feat, fx, fy, fw_px, fh_px, is_hi)

            # Mirror symmetrically onto the 2nd leaf for symmetric double doors (両開 / 引分)!
            if is_symmetric_double and feat.leaf_key == "main":
                slx, sly, slw_px, slh_px, slw_mm, slh_mm = leaf_rects["sub"]
                ssx = slw_px / max(1.0, feat.leaf_w)
                ssy = slh_px / max(1.0, feat.leaf_h)
                # Mirror left <-> right symmetrically across center meeting stile
                m_left = feat.right
                m_fx = slx + m_left * ssx
                m_fy = sly + feat.top * ssy
                m_fw = max(2.0, feat.width * ssx)
                m_fh = max(2.0, feat.height * ssy)
                self._draw_feature_shape(feat, m_fx, m_fy, m_fw, m_fh, False)

        # Draw overall clear leaf dimensions (Left H and Bottom W unless bottom is occupied by louver H-chain)
        alx, aly, alw_px, alh_px, alw_mm, alh_mm = leaf_rects.get(active_leaf_key, leaf_rects["main"])
        left_dim_x = origin_x - 26.0
        self._draw_static_v_dim(
            aly,
            aly + alh_px,
            left_dim_x,
            origin_x - frame_px - 2.0,
            u"H = {0}".format(fmt_mm(alh_mm)),
        )
        if transom_h > 60.0:
            tr_top_y = aly - transom_h * scale
            self._draw_static_v_dim(
                tr_top_y,
                aly,
                left_dim_x,
                origin_x - frame_px - 2.0,
                u"{0}".format(fmt_mm(transom_h)),
            )
        if not need_bottom_h_chain:
            bot_dim_y = floor_y + (34.0 if is_double else 24.0)
            self._draw_static_h_dim(
                alx,
                alx + alw_px,
                bot_dim_y,
                floor_y + 3.0,
                u"W = {0}".format(fmt_mm(alw_mm)),
            )

        # Draw Interactive Dimension Chains!
        right_edge_x = all_r + frame_px
        top_anchor_y = all_top - frame_px

        if is_comb and active_pair is not None:
            self._draw_combined_interactive_dims(
                active_pair,
                alx,
                aly,
                alw_px,
                alh_px,
                top_anchor_y,
                floor_y,
                right_edge_x,
            )
        elif active_feat is not None:
            sx = alw_px / max(1.0, active_feat.leaf_w)
            sy = alh_px / max(1.0, active_feat.leaf_h)
            fx0 = alx + active_feat.left * sx
            fx1 = alx + (active_feat.left + active_feat.width) * sx
            fy0 = aly + active_feat.top * sy
            fy1 = aly + (active_feat.top + active_feat.height) * sy

            self._draw_interactive_h_chain(
                active_feat,
                xs=(alx, fx0, fx1, alx + alw_px),
                dim_y=top_anchor_y - 26.0,
                anchor_y=aly,
                feat_y=fy0,
                tag_prefix="single",
                above=True,
            )
            self._draw_interactive_v_chain(
                active_feat,
                ys=(aly, fy0, fy1, aly + alh_px),
                dim_x=right_edge_x + 28.0,
                leaf_right_x=alx + alw_px,
                feat_right_x=fx1,
            )

    def _draw_combined_interactive_dims(self, pair, alx, aly, alw_px, alh_px, top_anchor_y, floor_y, right_edge_x):
        """Render simultaneous Glass + Louver dimensions:
        - Right side: continuous 5-segment vertical chain (Top | Upper H | Gap | Lower H | Bottom)
        - Top: shared horizontal chain (or Glass horizontal chain)
        - Bottom (if unaligned): Louver horizontal chain."""
        sx = alw_px / max(1.0, pair.leaf_w)
        sy = alh_px / max(1.0, pair.leaf_h)

        # 1. Horizontal Chain(s)
        g = pair.glass
        l = pair.louver
        if pair.is_horizontally_aligned():
            fx0 = alx + g.left * sx
            fx1 = alx + (g.left + g.width) * sx
            self._draw_interactive_h_chain(
                g,
                xs=(alx, fx0, fx1, alx + alw_px),
                dim_y=top_anchor_y - 26.0,
                anchor_y=aly,
                feat_y=aly + g.top * sy,
                tag_prefix="comb_both",
                above=True,
            )
        else:
            # Top chain for Glass
            gx0 = alx + g.left * sx
            gx1 = alx + (g.left + g.width) * sx
            self._draw_interactive_h_chain(
                g,
                xs=(alx, gx0, gx1, alx + alw_px),
                dim_y=top_anchor_y - 26.0,
                anchor_y=aly,
                feat_y=aly + g.top * sy,
                tag_prefix="comb_glass",
                above=True,
            )
            # Bottom chain for Louver
            lx0 = alx + l.left * sx
            lx1 = alx + (l.left + l.width) * sx
            self._draw_interactive_h_chain(
                l,
                xs=(alx, lx0, lx1, alx + alw_px),
                dim_y=floor_y + 26.0,
                anchor_y=floor_y,
                feat_y=aly + (l.top + l.height) * sy,
                tag_prefix="comb_louver",
                above=False,
            )

        # 2. Right 5-Segment Vertical Chain: Top | Upper H | Gap | Lower H | Bottom
        info = pair.get_5_vertical_segments()
        upper = info["upper"]
        lower = info["lower"]

        y0 = aly
        y1 = aly + upper.top * sy
        y2 = aly + (upper.top + upper.height) * sy
        y3 = aly + lower.top * sy
        y4 = aly + (lower.top + lower.height) * sy
        y5 = aly + alh_px

        dim_x = right_edge_x + 28.0
        leaf_r = alx + alw_px
        u_r = alx + (upper.left + upper.width) * sx
        l_r = alx + (lower.left + lower.width) * sx

        # Extension lines
        self._add_line(leaf_r + 2.0, y0, dim_x + 6.0, y0, BR_DIM_PINK, 0.9)
        self._add_line(min(leaf_r, u_r), y1, dim_x + 6.0, y1, BR_DIM_PINK, 0.9)
        self._add_line(min(leaf_r, u_r), y2, dim_x + 6.0, y2, BR_DIM_PINK, 0.9)
        self._add_line(min(leaf_r, l_r), y3, dim_x + 6.0, y3, BR_DIM_PINK, 0.9)
        self._add_line(min(leaf_r, l_r), y4, dim_x + 6.0, y4, BR_DIM_PINK, 0.9)
        self._add_line(leaf_r + 2.0, y5, dim_x + 6.0, y5, BR_DIM_PINK, 0.9)

        ys_all = (y0, y1, y2, y3, y4, y5)
        self._add_line(dim_x, min(ys_all), dim_x, max(ys_all), BR_DIM_PINK, 1.3)
        for yy in ys_all:
            self._add_dot(dim_x, yy, 2.6, BR_DIM_PINK)

        box_w = 56.0
        box_h = 22.0
        raw_centers = [
            (y0 + y1) / 2.0,
            (y1 + y2) / 2.0,
            (y2 + y3) / 2.0,
            (y3 + y4) / 2.0,
            (y4 + y5) / 2.0,
        ]
        centers = self._spread_n_positions(raw_centers, min_gap=box_h + 7.0)

        u_lbl = u"H Kính" if upper.feature_type == "glass" else u"H Lá sách"
        l_lbl = u"H Lá sách" if lower.feature_type == "louver" else u"H Kính"

        gap_editable = (
            lower.is_axis_field_editable("top")
            or lower.is_axis_field_editable("bottom")
            or upper.is_axis_field_editable("bottom")
        )
        seg_specs = (
            ("comb_v:top", info["top"], upper.field_source_mode("top"), upper, "top", centers[0], raw_centers[0], u"Trên"),
            ("comb_v:upper_h", info["upper_h"], upper.field_source_mode("height"), upper, "height", centers[1], raw_centers[1], u_lbl),
            ("comb_v:gap", info["gap"], "solved" if gap_editable else "locked", None, None, centers[2], raw_centers[2], u"Giữa"),
            ("comb_v:lower_h", info["lower_h"], lower.field_source_mode("height"), lower, "height", centers[3], raw_centers[3], l_lbl),
            ("comb_v:bottom", info["bottom"], lower.field_source_mode("bottom"), lower, "bottom", centers[4], raw_centers[4], u"Dưới"),
        )

        for tag_key, val, mode, owner_feat, owner_field, cy, raw_cy, caption in seg_specs:
            if abs(cy - raw_cy) > 5.0:
                self._add_line(dim_x, raw_cy, dim_x + 12.0, cy, BR_DIM_PINK, 0.8, dashed=True)
            tb_x = dim_x + 12.0
            tb_y = cy - box_h / 2.0
            is_size_field = tag_key in ("comb_v:upper_h", "comb_v:lower_h")
            tooltip = self._build_dim_tooltip(owner_feat, owner_field, mode, custom_gap=(tag_key == "comb_v:gap"))
            self._add_dim_textbox_custom(tag_key, val, mode, is_size_field, tooltip, tb_x, tb_y, box_w, box_h)
            # Compact caption directly to the right of the textbox so 5 rows never collide!
            lbl = TextBlock()
            lbl.Text = caption
            lbl.Foreground = BR_DIM_DARK_PINK
            lbl.FontSize = 10.0
            lbl.FontWeight = FontWeights.SemiBold
            Canvas.SetLeft(lbl, tb_x + box_w + 5.0)
            Canvas.SetTop(lbl, tb_y + 4.0)
            self.cnv_preview.Children.Add(lbl)

    def _draw_feature_shape(self, feat, x, y, w, h, is_active):
        # Note: if 3D geometry exists (e.g. 玄関ドア where ガラス表示 only hides 2D hatch lines),
        # keep drawing the real glass/louver box instead of hiding it as OFF!
        if not feat.visible and feat.geom_rect is None:
            self._add_rect(x, y, w, h, None, BR_FRAME_LIGHT, 1.0, dashed=True)
            self._add_label(u"OFF", x + w / 2.0, y + h / 2.0 - 7.0, BR_FRAME_LIGHT, font_size=10.5, bold=True)
            return

        if feat.feature_type == "glass":
            fill = BR_GLASS_FILL if is_active else BR_GLASS_FADED
            stroke = BR_DIM_PINK if is_active else BR_GLASS_STROKE
            th = 1.8 if is_active else 1.1
            self._add_rect(x, y, w, h, fill, stroke, th)

            if w > 10.0 and h > 14.0:
                tick = min(13.0, w * 0.45, h * 0.16)
                t_br = BR_TEAL if is_active else BR_FRAME_LIGHT
                self._add_line(x + 3.0, y + 3.0, x + 3.0 + tick, y + 3.0 + tick, t_br, 1.0)
                self._add_line(x + 7.5, y + 3.0, x + 3.0 + tick, y + tick - 1.5, t_br, 0.9)
                self._add_line(x + w - 3.0 - tick, y + h - 3.0 - tick, x + w - 3.0, y + h - 3.0, t_br, 1.0)
                self._add_line(x + w - 3.0 - tick, y + h - tick + 1.5, x + w - 7.5, y + h - 3.0, t_br, 0.9)
        else:
            fill = BR_LOUVER_FILL if is_active else BR_LEAF_INACTIVE
            stroke = BR_DIM_PINK if is_active else BR_LOUVER_STROKE
            th = 1.8 if is_active else 1.1
            self._add_rect(x, y, w, h, fill, stroke, th)
            if w > 6.0 and h > 10.0:
                slat_br = BR_LOUVER_SLAT if is_active else BR_FRAME_LIGHT
                step = max(5.0, min(9.0, h / 8.0))
                yy = y + step
                while yy < y + h - 2.5:
                    self._add_line(x + 2.5, yy, x + w - 2.5, yy, slat_br, 1.0)
                    yy += step

    def _draw_interactive_h_chain(self, feat, xs, dim_y, anchor_y, feat_y, tag_prefix="single", above=True):
        x0, x1, x2, x3 = xs
        ext_pad = -6.0 if above else 6.0
        self._add_line(x0, dim_y + ext_pad, x0, anchor_y, BR_DIM_PINK, 0.9)
        self._add_line(x1, dim_y + ext_pad, x1, feat_y, BR_DIM_PINK, 0.9)
        self._add_line(x2, dim_y + ext_pad, x2, feat_y, BR_DIM_PINK, 0.9)
        self._add_line(x3, dim_y + ext_pad, x3, anchor_y, BR_DIM_PINK, 0.9)

        self._add_line(min(x0, x1, x2, x3), dim_y, max(x0, x1, x2, x3), dim_y, BR_DIM_PINK, 1.3)
        for xx in (x0, x1, x2, x3):
            self._add_dot(xx, dim_y, 2.7, BR_DIM_PINK)

        box_w = 54.0
        box_h = 24.0
        raw_centers = [(x0 + x1) / 2.0, (x1 + x2) / 2.0, (x2 + x3) / 2.0]
        centers = self._spread_n_positions(raw_centers, min_gap=box_w + 8.0)

        specs = (
            ("left", feat.left, centers[0], raw_centers[0], u"Trái"),
            ("width", feat.width, centers[1], raw_centers[1], u"Rộng W"),
            ("right", feat.right, centers[2], raw_centers[2], u"Phải"),
        )
        for field, val, cx, raw_cx, caption in specs:
            if abs(cx - raw_cx) > 6.0:
                self._add_line(raw_cx, dim_y, cx, dim_y + (-10.0 if above else 10.0), BR_DIM_PINK, 0.8, dashed=True)
            tb_y = (dim_y - 36.0) if above else (dim_y + 10.0)
            cap_y = (dim_y - 52.0) if above else (dim_y + 36.0)
            self._add_label(caption, cx, cap_y, BR_DIM_DARK_PINK, font_size=10.0, bold=True)

            mode = feat.field_source_mode(field)
            tooltip = self._build_dim_tooltip(feat, field, mode)
            tag_key = u"{0}:{1}".format(tag_prefix, field)
            self._add_dim_textbox_custom(tag_key, val, mode, (field == "width"), tooltip, cx - box_w / 2.0, tb_y, box_w, box_h)

    def _draw_interactive_v_chain(self, feat, ys, dim_x, leaf_right_x, feat_right_x):
        y0, y1, y2, y3 = ys
        self._add_line(leaf_right_x + 2.0, y0, dim_x + 6.0, y0, BR_DIM_PINK, 0.9)
        self._add_line(min(leaf_right_x, feat_right_x), y1, dim_x + 6.0, y1, BR_DIM_PINK, 0.9)
        self._add_line(min(leaf_right_x, feat_right_x), y2, dim_x + 6.0, y2, BR_DIM_PINK, 0.9)
        self._add_line(leaf_right_x + 2.0, y3, dim_x + 6.0, y3, BR_DIM_PINK, 0.9)

        self._add_line(dim_x, min(y0, y1, y2, y3), dim_x, max(y0, y1, y2, y3), BR_DIM_PINK, 1.3)
        for yy in (y0, y1, y2, y3):
            self._add_dot(dim_x, yy, 2.7, BR_DIM_PINK)

        box_w = 58.0
        box_h = 24.0
        raw_centers = [(y0 + y1) / 2.0, (y1 + y2) / 2.0, (y2 + y3) / 2.0]
        centers = self._spread_n_positions(raw_centers, min_gap=box_h + 14.0)

        specs = (
            ("top", feat.top, centers[0], raw_centers[0], u"Trên"),
            ("height", feat.height, centers[1], raw_centers[1], u"Cao H"),
            ("bottom", feat.bottom, centers[2], raw_centers[2], u"Dưới"),
        )
        for field, val, cy, raw_cy, caption in specs:
            if abs(cy - raw_cy) > 5.0:
                self._add_line(dim_x, raw_cy, dim_x + 12.0, cy, BR_DIM_PINK, 0.8, dashed=True)
            tb_x = dim_x + 12.0
            tb_y = cy - box_h / 2.0
            mode = feat.field_source_mode(field)
            tooltip = self._build_dim_tooltip(feat, field, mode)
            tag_key = u"single:{0}".format(field)
            self._add_dim_textbox_custom(tag_key, val, mode, (field == "height"), tooltip, tb_x, tb_y, box_w, box_h)
            self._add_label(caption, tb_x + box_w / 2.0, tb_y - 13.0, BR_DIM_DARK_PINK, font_size=9.5, bold=True)

    @staticmethod
    def _spread_n_positions(centers, min_gap):
        """Spread N sorted coordinates symmetrically so adjacent boxes never overlap."""
        n = len(centers)
        if n <= 1:
            return list(centers)
        pos = [float(c) for c in centers]
        # Iterative relaxation keeping the group centered around its original mean
        orig_mid = (pos[0] + pos[-1]) / 2.0
        for _ in range(12):
            changed = False
            for i in range(n - 1):
                gap = pos[i + 1] - pos[i]
                if gap < min_gap:
                    push = (min_gap - gap) / 2.0
                    pos[i] -= push
                    pos[i + 1] += push
                    changed = True
            if not changed:
                break
        new_mid = (pos[0] + pos[-1]) / 2.0
        shift = orig_mid - new_mid
        return [p + shift for p in pos]

    def _build_dim_tooltip(self, feat, field, mode, custom_gap=False):
        if custom_gap:
            if mode == "locked":
                return u"Khoảng giữa Kính & Lá sách (không có tham số dọc để dịch chuyển)."
            return u"Khoảng cách giữa Kính & Lá sách (mm).\nNhập số mới sẽ tự dịch ô dưới theo đúng khoảng cách này."
        if feat is None or not field:
            return u""
        role_lookup = {
            "left": "offset_left",
            "width": "width",
            "right": "offset_right",
            "top": "offset_top",
            "height": "height",
            "bottom": "offset_bottom",
        }
        r = role_lookup.get(field)
        pe = feat.role_map.get(r) if r else None
        delta = feat.param_deltas.get(r, 0.0) if r else 0.0
        if pe is not None and not pe.is_readonly:
            delta_note = u""
            if abs(delta) >= 0.5:
                sign = u"+" if delta > 0 else u""
                delta_note = u"\n(Bù khung {0}{1} mm → ghi {2} mm vào Family)".format(
                    sign, fmt_mm(delta), fmt_mm(getattr(feat, field, 0.0) + delta)
                )
            return u"Tham số gốc: {0} [{1}]{2}\nNhập số (mm) rồi nhấn Enter.".format(
                pe.name, u"Type" if pe.scope == "type" else u"Inst", delta_note
            )
        if mode == "solved":
            ro_note = u" ({0} là công thức)".format(pe.name) if pe is not None else u""
            return u"Tự quy đổi{0}: nhập số vào đây tool sẽ tự cập nhật tham số liên kết.".format(ro_note)
        return u"Không có tham số điều chỉnh cho trục này."

    def _add_dim_textbox_custom(self, tag_key, val, mode, is_size_field, tooltip, x, y, w, h):
        tb = TextBox()
        tb.Width = w
        tb.Height = h
        tb.Text = fmt_mm(val)
        tb.FontSize = 11.5
        tb.FontWeight = FontWeights.Bold
        tb.HorizontalContentAlignment = HorizontalAlignment.Center
        tb.VerticalContentAlignment = VerticalAlignment.Center
        tb.Padding = Thickness(2, 0, 2, 0)

        is_negative_err = (val < -0.05) or (is_size_field and val <= 0.5)
        if is_negative_err:
            tb.Background = BR_ERR_BG
            tb.BorderBrush = BR_ERR_BORDER
            tb.BorderThickness = Thickness(1.8)
            tb.Foreground = BR_ERR_BORDER
        elif mode == "direct":
            tb.Background = BR_WHITE
            tb.BorderBrush = BR_DIM_PINK
            tb.BorderThickness = Thickness(1.6)
            tb.Foreground = BR_DIM_DARK_PINK
        elif mode == "solved":
            tb.Background = BR_SOLVED_BG
            tb.BorderBrush = BR_MINT
            tb.BorderThickness = Thickness(1.5)
            tb.Foreground = BR_TEAL
        else:
            tb.Background = BR_LOCKED_BG
            tb.BorderBrush = BR_FRAME_LIGHT
            tb.BorderThickness = Thickness(1.0)
            tb.Foreground = BR_MUTED_DIM
            tb.IsReadOnly = True

        tb.ToolTip = tooltip
        tb.Tag = tag_key
        tb.GotKeyboardFocus += self._on_dim_tb_got_focus
        tb.LostFocus += self._on_dim_tb_commit
        tb.KeyDown += self._on_dim_tb_keydown

        Canvas.SetLeft(tb, x)
        Canvas.SetTop(tb, y)
        self.cnv_preview.Children.Add(tb)
        self._dim_textboxes[tag_key] = tb

    def _draw_static_h_dim(self, x0, x1, dim_y, ext_from_y, label):
        self._add_line(x0, ext_from_y, x0, dim_y + 5.0, BR_MUTED_DIM, 0.9)
        self._add_line(x1, ext_from_y, x1, dim_y + 5.0, BR_MUTED_DIM, 0.9)
        self._add_line(x0, dim_y, x1, dim_y, BR_MUTED_DIM, 1.1)
        self._add_dot(x0, dim_y, 2.2, BR_MUTED_DIM)
        self._add_dot(x1, dim_y, 2.2, BR_MUTED_DIM)
        self._add_label(label, (x0 + x1) / 2.0, dim_y - 16.0, BR_TEXT_DARK, font_size=11.0, bold=True)

    def _draw_static_v_dim(self, y0, y1, dim_x, ext_to_x, label):
        self._add_line(dim_x - 5.0, y0, ext_to_x, y0, BR_MUTED_DIM, 0.9)
        self._add_line(dim_x - 5.0, y1, ext_to_x, y1, BR_MUTED_DIM, 0.9)
        self._add_line(dim_x, y0, dim_x, y1, BR_MUTED_DIM, 1.1)
        self._add_dot(dim_x, y0, 2.2, BR_MUTED_DIM)
        self._add_dot(dim_x, y1, 2.2, BR_MUTED_DIM)
        self._add_label(label, dim_x - 26.0, (y0 + y1) / 2.0 - 8.0, BR_TEXT_DARK, font_size=10.5, bold=True)

    def _add_line(self, x1, y1, x2, y2, brush, thickness=1.0, dashed=False):
        ln = Line()
        ln.X1 = float(x1)
        ln.Y1 = float(y1)
        ln.X2 = float(x2)
        ln.Y2 = float(y2)
        ln.Stroke = brush
        ln.StrokeThickness = float(thickness)
        if dashed:
            dc = DoubleCollection()
            dc.Add(4.0)
            dc.Add(3.0)
            ln.StrokeDashArray = dc
        self.cnv_preview.Children.Add(ln)
        return ln

    def _add_rect(self, x, y, w, h, fill, stroke, thickness=1.0, dashed=False):
        rc = Rectangle()
        rc.Width = max(1.0, float(w))
        rc.Height = max(1.0, float(h))
        if fill is not None:
            rc.Fill = fill
        if stroke is not None:
            rc.Stroke = stroke
            rc.StrokeThickness = float(thickness)
        if dashed:
            dc = DoubleCollection()
            dc.Add(4.0)
            dc.Add(3.0)
            rc.StrokeDashArray = dc
        Canvas.SetLeft(rc, float(x))
        Canvas.SetTop(rc, float(y))
        self.cnv_preview.Children.Add(rc)
        return rc

    def _add_dot(self, cx, cy, r, brush):
        el = Ellipse()
        el.Width = float(r * 2.0)
        el.Height = float(r * 2.0)
        el.Fill = brush
        Canvas.SetLeft(el, float(cx - r))
        Canvas.SetTop(el, float(cy - r))
        self.cnv_preview.Children.Add(el)
        return el

    def _add_label(self, text, cx, top_y, brush, font_size=11.0, bold=False):
        tb = TextBlock()
        tb.Text = text
        tb.Foreground = brush
        tb.FontSize = float(font_size)
        if bold:
            tb.FontWeight = FontWeights.SemiBold
        tb.TextAlignment = TextAlignment.Center
        est_w = max(44.0, len(text) * font_size * 0.68)
        tb.Width = est_w
        Canvas.SetLeft(tb, float(cx - est_w / 2.0))
        Canvas.SetTop(tb, float(top_y))
        self.cnv_preview.Children.Add(tb)
        return tb

    # -----------------------------------------------------------------------
    # Mapping Drawer
    # -----------------------------------------------------------------------
    def _apply_mapping_drawer_state(self):
        if self.mapping_drawer_open:
            self.col_mapping_drawer.Width = GridLength(330.0)
            self.brd_mapping_drawer.Visibility = Visibility.Visible
            self.btn_toggle_mapping.Content = u"Ẩn Map ◂"
        else:
            self.col_mapping_drawer.Width = GridLength(0.0)
            self.brd_mapping_drawer.Visibility = Visibility.Collapsed
            self.btn_toggle_mapping.Content = u"Map Parameter ▸"

    def _rebuild_mapping_drawer(self):
        self.pnl_mapping_rows.Children.Clear()
        self.pnl_extra_params.Children.Clear()
        self._mapping_combos = {}

        if self.analysis is None:
            self.txt_map_feature_header.Text = u"Chưa chọn cửa"
            self.txt_extra_params_header.Visibility = Visibility.Collapsed
            return

        feat = self._get_active_feature()
        if feat is None:
            self.txt_map_feature_header.Text = u"Chọn '+ Kính' hoặc '+ Lá sách' ở trên để gán parameter:"
        else:
            note = u" (chuyển sang tab Kính / Lá sách riêng để sửa map từng ô)" if self._is_combined_mode() else u""
            self.txt_map_feature_header.Text = u"Ánh xạ cho: {0}{1}".format(feat.full_title, note)

            yesno_entries = [e for e in self.analysis.entries if e.is_yesno]
            length_entries = [e for e in self.analysis.entries if e.is_length]

            for role in ROLE_KEYS:
                lbl = TextBlock()
                lbl.Text = ROLE_LABELS.get(role, role)
                lbl.FontSize = 11.5
                lbl.FontWeight = FontWeights.SemiBold
                lbl.Foreground = BR_TEXT_DARK
                lbl.Margin = Thickness(0, 4, 0, 2)
                self.pnl_mapping_rows.Children.Add(lbl)

                cb = ComboBox()
                cb.Height = 25
                cb.FontSize = 11.5
                cb.Margin = Thickness(0, 0, 0, 3)

                none_item = ComboBoxItem()
                none_item.Content = u"— (Không gán / Tự suy ra) —"
                none_item.Tag = u""
                cb.Items.Add(none_item)

                pool = yesno_entries if role == "visible" else length_entries
                cur_entry = feat.role_map.get(role)
                selected_idx = 0
                for idx, pe in enumerate(pool):
                    ci = ComboBoxItem()
                    ci.Content = pe.display_label
                    ci.Tag = pe.key
                    cb.Items.Add(ci)
                    if cur_entry is not None and pe.key == cur_entry.key:
                        selected_idx = idx + 1

                cb.SelectedIndex = selected_idx
                r_key = role
                cb.SelectionChanged += lambda s, a, rk=r_key: self._on_mapping_combo_changed(rk, s)
                self.pnl_mapping_rows.Children.Add(cb)
                self._mapping_combos[role] = cb

        if self.analysis.extra_params:
            self.txt_extra_params_header.Visibility = Visibility.Visible
            for lkey, ftype, pe in self.analysis.extra_params[:15]:
                tb = TextBlock()
                tb.Text = u"• {0}".format(pe.display_label)
                tb.FontSize = 11.0
                tb.Foreground = BR_MUTED_DIM
                tb.TextTrimming = TextTrimming.CharacterEllipsis
                tb.Margin = Thickness(2, 1, 0, 1)
                self.pnl_extra_params.Children.Add(tb)
        else:
            self.txt_extra_params_header.Visibility = Visibility.Collapsed

    # -----------------------------------------------------------------------
    # UI Event Handlers
    # -----------------------------------------------------------------------
    def _get_anchor_mode(self, cb):
        try:
            item = cb.SelectedItem
            if item is not None and hasattr(item, "Tag") and item.Tag:
                return to_unicode(item.Tag)
        except Exception:
            pass
        return "auto"

    def _on_dim_tb_got_focus(self, sender, args):
        try:
            sender.SelectAll()
        except Exception:
            pass

    def _on_dim_tb_keydown(self, sender, args):
        if args.Key == Key.Enter:
            self._commit_dim_textbox(sender)
            args.Handled = True

    def _on_dim_tb_commit(self, sender, args):
        self._commit_dim_textbox(sender)

    def _commit_dim_textbox(self, tb):
        if self._suppress_ui or tb is None or tb.IsReadOnly:
            return
        tag = to_unicode(tb.Tag)
        if ":" not in tag:
            return
        prefix, field = tag.split(":", 1)
        h_anchor = self._get_anchor_mode(self.cb_anchor_h)
        v_anchor = self._get_anchor_mode(self.cb_anchor_v)

        if prefix == "single":
            feat = self._get_active_feature()
            if feat is None:
                return
            cur_val = getattr(feat, field, 0.0)
            new_val = parse_mm(tb.Text, fallback=cur_val)
            if abs(new_val - cur_val) < 0.05:
                tb.Text = fmt_mm(cur_val)
                return
            feat.edit_field(field, new_val, h_anchor=h_anchor, v_anchor=v_anchor)
            # If this leaf also has a combined pair sharing horizontal params, keep partner in sync
            pair = self.analysis.get_combined_pair(u"{0}:combined".format(feat.leaf_key)) if self.analysis else None
            if pair is not None and field in ("left", "width", "right"):
                pair.sync_shared_horizontal_from(feat)

        elif prefix in ("comb_both", "comb_glass", "comb_louver"):
            pair = self._get_active_combined_pair()
            if pair is None:
                return
            target = "both" if prefix == "comb_both" else ("glass" if prefix == "comb_glass" else "louver")
            ref_feat = pair.louver if target == "louver" else pair.glass
            cur_val = getattr(ref_feat, field, 0.0)
            new_val = parse_mm(tb.Text, fallback=cur_val)
            if abs(new_val - cur_val) < 0.05:
                tb.Text = fmt_mm(cur_val)
                return
            pair.edit_combined_horizontal(target, field, new_val, h_anchor=h_anchor)

        elif prefix == "comb_v":
            pair = self._get_active_combined_pair()
            if pair is None:
                return
            info = pair.get_5_vertical_segments()
            cur_val = info.get(field, 0.0)
            new_val = parse_mm(tb.Text, fallback=cur_val)
            if abs(new_val - cur_val) < 0.05:
                tb.Text = fmt_mm(cur_val)
                return
            pair.edit_combined_vertical(field, new_val, v_anchor=v_anchor)

        self._draw_preview()
        self._validate_and_show_status()

    def _validate_and_show_status(self):
        if self.analysis is None:
            return True
        errs = []
        for f in self.analysis.features:
            errs.extend(f.validate())
        warns = self.analysis.check_overlaps()

        if errs:
            self.set_status(errs[0], level="error")
            return False
        if warns:
            self.set_status(warns[0], level="warn")
            return True
        self.set_status(
            u"Preview đã cập nhật. Bấm 'Áp dụng vào Revit' (hoặc Ctrl+Enter) để ghi vào Type.",
            level="info",
        )
        return True

    def _on_pick_click(self, sender, args):
        self.handler.request("pick")
        self.ext_event.Raise()

    def _on_auto_sync_changed(self, sender, args):
        self.auto_sync_enabled = bool(self.chk_auto_sync.IsChecked)

    def _on_toggle_mapping_click(self, sender, args):
        self.mapping_drawer_open = not self.mapping_drawer_open
        self._apply_mapping_drawer_state()
        self._draw_preview()

    def _on_open_mapping_click(self, sender, args):
        self.mapping_drawer_open = True
        self._apply_mapping_drawer_state()
        self._draw_preview()

    def _on_feature_visible_1_changed(self, sender, args):
        if self._suppress_ui:
            return
        feat = self._get_active_feature()
        if feat is None:
            return
        feat.visible = bool(self.chk_feature_visible.IsChecked)
        self._rebuild_feature_tabs()
        self._draw_preview()
        self._validate_and_show_status()

    def _on_feature_visible_2_changed(self, sender, args):
        if self._suppress_ui:
            return
        pair = self._get_active_combined_pair()
        if pair is None:
            return
        pair.louver.visible = bool(self.chk_feature_visible_2.IsChecked)
        self._rebuild_feature_tabs()
        self._draw_preview()
        self._validate_and_show_status()

    def _on_center_h_click(self, sender, args):
        if self._is_combined_mode():
            pair = self._get_active_combined_pair()
            if pair is None:
                return
            pair.glass.center_horizontal()
            pair.louver.center_horizontal()
            if pair.is_horizontally_aligned():
                pair.sync_shared_horizontal_from(pair.glass)
        else:
            feat = self._get_active_feature()
            if feat is None:
                return
            feat.center_horizontal()
        self._draw_preview()
        self._validate_and_show_status()

    def _on_center_v_click(self, sender, args):
        feat = self._get_active_feature()
        if feat is None:
            return
        feat.center_vertical()
        self._draw_preview()
        self._validate_and_show_status()

    def _on_swap_lr_click(self, sender, args):
        if self._is_combined_mode():
            pair = self._get_active_combined_pair()
            if pair is None:
                return
            pair.glass.swap_left_right()
            if pair.is_horizontally_aligned():
                pair.sync_shared_horizontal_from(pair.glass)
            else:
                pair.louver.swap_left_right()
        else:
            feat = self._get_active_feature()
            if feat is None:
                return
            feat.swap_left_right()
        self._draw_preview()
        self._validate_and_show_status()

    def _on_add_manual_feature(self, leaf_key, feature_type):
        if self.analysis is None:
            return
        fid = u"{0}:{1}".format(leaf_key, feature_type)
        existing = self.analysis.get_feature(fid)
        if existing is not None:
            self.active_tab_id = fid
        else:
            lw = self.analysis.sub_leaf_w if (leaf_key == "sub" and self.analysis.sub_leaf_w > 100.0) else self.analysis.main_leaf_w
            lh = self.analysis.sub_leaf_h if (leaf_key == "sub" and self.analysis.sub_leaf_h > 100.0) else self.analysis.main_leaf_h
            if leaf_key == "sub":
                self.analysis.leaf_info["is_double"] = True
                if self.analysis.leaf_info["sub_leaf_w"] <= 100.0:
                    self.analysis.leaf_info["sub_leaf_w"] = lw
            role_map = {r: None for r in ROLE_KEYS}
            fm = FeatureModel(leaf_key, feature_type, role_map, lw, lh)
            self.analysis.features.append(fm)
            self.analysis.rebuild_combined_pairs()
            self.active_tab_id = fid

        self.mapping_drawer_open = True
        self._apply_mapping_drawer_state()
        self._rebuild_feature_tabs()
        self._refresh_active_feature_controls()
        self._rebuild_mapping_drawer()
        self._draw_preview()

    def _on_mapping_combo_changed(self, role, combo):
        if self._suppress_ui or self.analysis is None:
            return
        feat = self._get_active_feature()
        if feat is None:
            return
        item = combo.SelectedItem
        pkey = to_unicode(item.Tag) if (item is not None and hasattr(item, "Tag")) else u""
        feat.role_map[role] = self.analysis.entries_by_key.get(pkey) if pkey else None
        feat.calibrate_and_load()
        self._refresh_active_feature_controls()
        self._draw_preview()

    def _on_leaf_ref_keydown(self, sender, args):
        if args.Key == Key.Enter:
            self._on_leaf_ref_changed(sender, args)
            args.Handled = True

    def _on_leaf_ref_changed(self, sender, args):
        if self._suppress_ui or self.analysis is None:
            return
        lkey = self._get_active_leaf_key()
        cur_w = self.analysis.sub_leaf_w if lkey == "sub" else self.analysis.main_leaf_w
        cur_h = self.analysis.sub_leaf_h if lkey == "sub" else self.analysis.main_leaf_h
        new_w = max(150.0, parse_mm(self.tb_leaf_w_ref.Text, cur_w))
        new_h = max(300.0, parse_mm(self.tb_leaf_h_ref.Text, cur_h))
        if abs(new_w - cur_w) > 0.1 or abs(new_h - cur_h) > 0.1:
            self.analysis.custom_leaf_dims[lkey] = (new_w, new_h)
            if lkey == "sub":
                self.analysis.leaf_info["sub_leaf_w"] = new_w
                self.analysis.leaf_info["sub_leaf_h"] = new_h
            else:
                self.analysis.leaf_info["main_leaf_w"] = new_w
                self.analysis.leaf_info["main_leaf_h"] = new_h
            for f in self.analysis.features:
                if f.leaf_key == lkey:
                    f.leaf_w = new_w
                    f.leaf_h = new_h
                    # Recalculate right/bottom display without erasing pending edits
                    f.right = max(0.0, f.leaf_w - f.left - f.width)
                    f.bottom = max(0.0, f.leaf_h - f.top - f.height)
                    f.param_deltas["offset_right"] = (
                        (f.role_map["offset_right"].value_mm - f.right)
                        if (f.role_map.get("offset_right") is not None and f.role_map["offset_right"].is_length)
                        else f.param_deltas.get("offset_right", 0.0)
                    )
            self._draw_preview()
            self.set_status(
                u"Đã đổi W/H cánh tham chiếu thành {0}×{1} mm (bấm 'Lưu cho Family này' để nhớ vĩnh viễn cho Family này).".format(
                    fmt_mm(new_w), fmt_mm(new_h)
                ),
                level="info",
            )

    def _on_save_map_click(self, sender, args):
        if self.analysis is None:
            return
        prof = self.analysis.export_mapping_profile()
        ok = save_family_mapping_profile(self.analysis.family_name, prof)
        if ok:
            self.analysis.used_saved_profile = True
            self.brd_profile_badge.Visibility = Visibility.Visible
            self.set_status(
                u"Đã lưu ánh xạ parameter cho Family '{0}'.".format(self.analysis.family_name),
                level="ok",
            )
        else:
            self.set_status(u"Không thể lưu file mapping profile.", level="error")

    def _on_reset_auto_map_click(self, sender, args):
        if self.analysis is None:
            return
        delete_family_mapping_profile(self.analysis.family_name)
        self.handler.request("reload_current", self.analysis.door_id)
        self.ext_event.Raise()

    def _on_reset_values_click(self, sender, args):
        if self.analysis is None:
            return
        for f in self.analysis.features:
            f.reset()
        self._rebuild_feature_tabs()
        self._refresh_active_feature_controls()
        self._draw_preview()
        self.set_status(u"Đã khôi phục lại số đo gốc từ Revit.", level="info")

    def _on_apply_click(self, sender, args):
        if self.analysis is None:
            return
        focused = Keyboard.FocusedElement
        if isinstance(focused, TextBox) and focused in self._dim_textboxes.values():
            self._commit_dim_textbox(focused)

        if not self._validate_and_show_status():
            return
        self.handler.request("apply", self.analysis)
        self.ext_event.Raise()

    def _on_canvas_size_changed(self, sender, args):
        self._draw_preview()

    def _on_window_preview_keydown(self, sender, args):
        if args.Key == Key.Enter and (Keyboard.Modifiers & ModifierKeys.Control) == ModifierKeys.Control:
            self._on_apply_click(sender, args)
            args.Handled = True

    def _on_close_click(self, sender, args):
        self.Close()

    def _on_window_closed(self, sender, args):
        global _ACTIVE_WINDOW
        if _ACTIVE_WINDOW is self:
            _ACTIVE_WINDOW = None
        self._unhook_revit_selection_changed()
        try:
            save_tool_settings(
                {
                    "auto_sync_selection": bool(self.auto_sync_enabled),
                    "show_mapping_panel": bool(self.mapping_drawer_open),
                    "window_width": float(self.ActualWidth) if self.ActualWidth > 700 else 1040.0,
                    "window_height": float(self.ActualHeight) if self.ActualHeight > 500 else 720.0,
                }
            )
        except Exception:
            pass
        try:
            self.handler.window = None
            if self.ext_event is not None:
                self.ext_event.Dispose()
        except Exception:
            pass

    def set_status(self, message, level="info"):
        self.txt_status.Text = to_unicode(message)
        if level == "error":
            self.brd_status.Background = BR_ERR_BG
            self.brd_status.BorderBrush = BR_ERR_BORDER
            self.txt_status.Foreground = BR_ERR_BORDER
        elif level == "warn":
            self.brd_status.Background = BR_WARN_BG
            self.brd_status.BorderBrush = BR_WARN_BORDER
            self.txt_status.Foreground = BR_WARN_BORDER
        elif level == "ok":
            self.brd_status.Background = BR_OK_BG
            self.brd_status.BorderBrush = BR_MINT
            self.txt_status.Foreground = BR_TEAL
        else:
            self.brd_status.Background = BR_WHITE
            self.brd_status.BorderBrush = BR_CHIP_IDLE_BORDER
            self.txt_status.Foreground = BR_TEXT_DARK


def main():
    global _ACTIVE_WINDOW
    uidoc = revit.uidoc
    doc = revit.doc
    if doc is None or uidoc is None:
        return

    uiapp = None
    try:
        uiapp = __revit__
    except Exception:
        try:
            uiapp = uidoc.Application
        except Exception:
            uiapp = None

    if _ACTIVE_WINDOW is not None:
        try:
            if _ACTIVE_WINDOW.IsLoaded:
                _ACTIVE_WINDOW.Activate()
                door = _get_first_selected_door(uidoc, doc)
                if door is not None:
                    an = analyze_revit_door(doc, door, active_view=_safe_active_view(uidoc))
                    if an is not None:
                        _ACTIVE_WINDOW.load_analysis(an)
                return
        except Exception:
            _ACTIVE_WINDOW = None

    xaml_path = os.path.join(_HERE, "ui.xaml")
    handler = DoorGlassLouverEventHandler()
    ext_event = ExternalEvent.Create(handler)
    win = DoorGlassLouverWindow(xaml_path, handler, ext_event, uiapp, uidoc, doc)
    _ACTIVE_WINDOW = win
    win.Show()


if __name__ == "__main__":
    main()
