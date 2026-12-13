# -*- coding: utf-8 -*-
"""Dim Text - Gan nhanh chu cho Dimension voi giao dien Modeless WPF + ExternalEvent."""
from __future__ import division, print_function

__persistentengine__ = True

import ctypes
import io
import json
import math
import os
import tempfile
import time

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import Action, TimeSpan
from System.Diagnostics import Process
from System.Windows import (
    MessageBox,
    MessageBoxButton,
    MessageBoxImage,
    SystemParameters,
    WindowStartupLocation,
)
from System.Windows.Controls import Button, RadioButton, TextBox
from System.Windows.Input import Key
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Media import VisualTreeHelper
from System.Windows.Threading import DispatcherPriority, DispatcherTimer

from Autodesk.Revit import DB
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI import ExternalEvent, IExternalEventHandler
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from pyrevit import forms, revit

_HERE = os.path.dirname(os.path.abspath(__file__))
_ACTIVE_WINDOW = None

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
VK_ESCAPE = 0x1B
VK_LBUTTON = 0x01
ESC_LPARAM_DOWN = 0x00010001
ESC_LPARAM_UP = 0xC0010001


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("Left", ctypes.c_long),
        ("Top", ctypes.c_long),
        ("Right", ctypes.c_long),
        ("Bottom", ctypes.c_long),
    ]


user32 = ctypes.windll.user32
try:
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.PostMessageW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetFocus.restype = ctypes.c_void_p
    user32.IsChild.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
except Exception:
    pass


def _to_text(val):
    if val is None:
        return u""
    return u"{0}".format(val)


def _eid_val(eid):
    if eid is None:
        return -1
    return eid.Value if hasattr(eid, "Value") else eid.IntegerValue


def _get_revit_hwnd():
    try:
        return Process.GetCurrentProcess().MainWindowHandle
    except Exception:
        return None


def _focus_hwnd_int(h_int):
    try:
        if h_int:
            user32.SetForegroundWindow(h_int)
    except Exception:
        pass


def _focus_revit():
    try:
        hwnd = _get_revit_hwnd()
        if hwnd is not None:
            _focus_hwnd_int(hwnd.ToInt64())
    except Exception:
        pass


def _post_escape_to_revit():
    """Gui phim ESC vao cua so Revit de thoat PickObject an toan."""
    try:
        hwnd = _get_revit_hwnd()
        if hwnd is not None:
            h = hwnd.ToInt64()
            _focus_hwnd_int(h)
            target_h = h
            try:
                focused = user32.GetFocus()
                if focused and user32.IsChild(h, focused):
                    target_h = focused
            except Exception:
                target_h = h
            user32.PostMessageW(target_h, WM_KEYDOWN, VK_ESCAPE, ESC_LPARAM_DOWN)
            user32.PostMessageW(target_h, WM_KEYUP, VK_ESCAPE, ESC_LPARAM_UP)
            if target_h != h:
                user32.PostMessageW(h, WM_KEYDOWN, VK_ESCAPE, ESC_LPARAM_DOWN)
                user32.PostMessageW(h, WM_KEYUP, VK_ESCAPE, ESC_LPARAM_UP)
    except Exception:
        pass


def _get_cursor_screen_xy():
    try:
        pt = _POINT()
        if user32.GetCursorPos(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except Exception:
        pass
    return None


def _get_window_rect(hwnd_int):
    if not hwnd_int:
        return None
    try:
        rc = _RECT()
        if user32.GetWindowRect(hwnd_int, ctypes.byref(rc)):
            return (int(rc.Left), int(rc.Top), int(rc.Right), int(rc.Bottom))
    except Exception:
        pass
    return None


def _is_left_mouse_down():
    try:
        return bool(user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)
    except Exception:
        return False


def _find_ancestor(dep_obj, target_type):
    cur = dep_obj
    while cur is not None:
        if isinstance(cur, target_type):
            return cur
        try:
            cur = VisualTreeHelper.GetParent(cur)
        except Exception:
            break
    return None


# ---------------------------------------------------------------------------
# History Persistence (UTF-8 JSON in %APPDATA%\ThicUonCoCa\DimText_History.json)
# ---------------------------------------------------------------------------
def _get_history_path():
    base_dir = os.environ.get("APPDATA") or os.path.expanduser("~") or tempfile.gettempdir()
    cfg_dir = os.path.join(base_dir, "ThicUonCoCa")
    try:
        if not os.path.exists(cfg_dir):
            os.makedirs(cfg_dir)
        return os.path.join(cfg_dir, "DimText_History.json")
    except Exception:
        return os.path.join(tempfile.gettempdir(), "ThicUonCoCa_DimText_History.json")


def _default_history():
    return {
        "value_mode": "actual",
        "replace_text": u"",
        "above": u"",
        "prefix": u"",
        "suffix": u"",
        "below": u"",
        "window_left": None,
        "window_top": None,
    }


def load_history():
    data = _default_history()
    path = _get_history_path()
    if not os.path.exists(path):
        return data
    try:
        with io.open(path, "r", encoding="utf-8") as fp:
            loaded = json.load(fp)
        if isinstance(loaded, dict):
            for k in data.keys():
                if k in loaded:
                    data[k] = loaded[k]
    except Exception:
        pass
    return data


def save_history(data):
    path = _get_history_path()
    try:
        try:
            raw = json.dumps(data, ensure_ascii=False, indent=2)
        except Exception:
            raw = json.dumps(data, ensure_ascii=True, indent=2)
        if not isinstance(raw, type(u"")):
            raw = raw.decode("utf-8")
        with io.open(path, "w", encoding="utf-8") as fp:
            fp.write(raw)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Revit Dimension Selection & Segment Resolution
# ---------------------------------------------------------------------------
class DimensionSelectionFilter(ISelectionFilter):
    """Chi cho phep chon Dimension (loai tru SpotDimension)."""

    def AllowElement(self, elem):
        return isinstance(elem, DB.Dimension) and not isinstance(elem, DB.SpotDimension)

    def AllowReference(self, reference, position):
        return False


def _has_segments(dim):
    try:
        segs = dim.Segments
        return segs is not None and segs.Size > 0
    except Exception:
        return False


def _get_active_uiview_rect(uidoc, view):
    """Lay hinh chu nhat pixel man hinh (Left, Top, Right, Bottom) cua View hien hanh."""
    if uidoc is None or view is None:
        return None
    try:
        target_vid = _eid_val(view.Id)
        for uiv in uidoc.GetOpenUIViews():
            if _eid_val(uiv.ViewId) == target_vid:
                rc = uiv.GetWindowRectangle()
                if rc.Right > rc.Left and rc.Bottom > rc.Top:
                    return (int(rc.Left), int(rc.Top), int(rc.Right), int(rc.Bottom))
    except Exception:
        pass
    return None


def _get_click_model_point(uidoc, view, cursor_xy, picked_ref):
    """Chuyen toa do con tro chuot luc click sang toa do model tren View hien hanh."""
    if cursor_xy is not None and view is not None:
        try:
            active_uiview = None
            target_vid = _eid_val(view.Id)
            for uiv in uidoc.GetOpenUIViews():
                if _eid_val(uiv.ViewId) == target_vid:
                    active_uiview = uiv
                    break
            if active_uiview is not None:
                rect = active_uiview.GetWindowRectangle()
                w_px = rect.Right - rect.Left
                h_px = rect.Bottom - rect.Top
                cx, cy = cursor_xy
                if w_px > 0 and h_px > 0 and rect.Left <= cx <= rect.Right and rect.Top <= cy <= rect.Bottom:
                    corners = active_uiview.GetZoomCorners()
                    if corners is not None and len(corners) >= 2:
                        u = float(cx - rect.Left) / float(w_px)
                        v = float(rect.Bottom - cy) / float(h_px)
                        c0 = corners[0]
                        c1 = corners[1]
                        diag = c1 - c0
                        rx = view.RightDirection
                        uy = view.UpDirection
                        w_ft = diag.DotProduct(rx)
                        h_ft = diag.DotProduct(uy)
                        return c0 + rx.Multiply(u * w_ft) + uy.Multiply(v * h_ft)
        except Exception:
            pass

    try:
        gp = picked_ref.GlobalPoint
        if gp is not None and gp.GetLength() > 1e-6:
            return gp
    except Exception:
        pass

    return None


def _proj_2d(pt, rx, uy):
    return (pt.DotProduct(rx), pt.DotProduct(uy))


def _dist_2d(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _find_nearest_segment(dim, click_xyz, view):
    """Tim DimensionSegment gan diem click nhat trong Dim lien tuc nhieu doan."""
    segs = list(dim.Segments)
    if not segs:
        return None
    if click_xyz is None or view is None:
        return segs[0]

    try:
        rx = view.RightDirection
        uy = view.UpDirection
    except Exception:
        return segs[0]

    click_2d = _proj_2d(click_xyz, rx, uy)

    d2 = None
    try:
        curve = dim.Curve
        if isinstance(curve, DB.Line):
            d3 = curve.Direction
            dx = d3.DotProduct(rx)
            dy = d3.DotProduct(uy)
            dlen = math.hypot(dx, dy)
            if dlen > 1e-6:
                d2 = (dx / dlen, dy / dlen)
    except Exception:
        d2 = None

    best_seg = segs[0]
    best_score = float("inf")

    for seg in segs:
        d_text = float("inf")
        try:
            tp = seg.TextPosition
            if tp is not None:
                d_text = _dist_2d(click_2d, _proj_2d(tp, rx, uy))
        except Exception:
            pass

        d_origin = float("inf")
        d_body = float("inf")
        try:
            orig = seg.Origin
            if orig is not None:
                orig_2d = _proj_2d(orig, rx, uy)
                d_origin = _dist_2d(click_2d, orig_2d)
                seg_val = seg.Value
                if d2 is not None and seg_val is not None and seg_val > 1e-6:
                    rel_x = click_2d[0] - orig_2d[0]
                    rel_y = click_2d[1] - orig_2d[1]
                    t = rel_x * d2[0] + rel_y * d2[1]
                    dp = abs(rel_x * (-d2[1]) + rel_y * d2[0])
                    dt = max(0.0, abs(t) - (seg_val * 0.5))
                    d_body = math.hypot(dt, dp)
                else:
                    d_body = d_origin
        except Exception:
            pass

        base_dist = min(d_text, d_body)
        tie_break = min(d_text, d_origin)
        if tie_break == float("inf"):
            tie_break = 0.0
        score = base_dist + 1e-4 * tie_break

        if score < best_score:
            best_score = score
            best_seg = seg

    return best_seg


def _read_actual_value_str(target):
    """Doc chuoi gia tri thuc (VD: '1,819') tu Dimension hoac DimensionSegment."""
    try:
        vs = target.ValueString
        if vs:
            return _to_text(vs)
    except Exception:
        pass
    try:
        v = target.Value
        if v is not None:
            return u"{0:,.0f}".format(v * 304.8)
    except Exception:
        pass
    return u""


def _get_preselected_dim_value(uidoc, doc):
    """Neu dang chon san Dimension trong Revit thi lay gia tri thuc de hien thi mau."""
    try:
        ids = uidoc.Selection.GetElementIds()
        for eid in ids:
            el = doc.GetElement(eid)
            if isinstance(el, DB.Dimension) and not isinstance(el, DB.SpotDimension):
                if _has_segments(el):
                    segs = list(el.Segments)
                    if segs:
                        val_str = _read_actual_value_str(segs[0])
                        if val_str:
                            return val_str
                else:
                    val_str = _read_actual_value_str(el)
                    if val_str:
                        return val_str
    except Exception:
        pass
    return None


def apply_text_to_target(target, opts):
    """Ap dung cac truong Dimension Text vao Dimension don hoac DimensionSegment.

    Luu y Revit API: khi ValueOverride co gia tri (che do Replace With Text),
    Revit se bo qua Prefix va Suffix. Do do o che do Replace With Text can gop
    truc tiep Prefix + ReplaceText + Suffix vao ValueOverride de hien thi day du.
    """
    use_replace = (opts.get("value_mode") == "replace")
    replace_text = _to_text(opts.get("replace_text", u""))
    above_text = _to_text(opts.get("above", u""))
    prefix_text = _to_text(opts.get("prefix", u""))
    suffix_text = _to_text(opts.get("suffix", u""))
    below_text = _to_text(opts.get("below", u""))

    if use_replace:
        combined_val = prefix_text + replace_text + suffix_text
        target.ValueOverride = combined_val
        target.Prefix = u""
        target.Suffix = u""
    else:
        target.ValueOverride = u""
        target.Prefix = prefix_text
        target.Suffix = suffix_text

    target.Above = above_text
    target.Below = below_text


# ---------------------------------------------------------------------------
# ExternalEventHandler (Continuous Pick Loop inside Revit API context)
# ---------------------------------------------------------------------------
class DimTextEventHandler(IExternalEventHandler):
    """Chay vong lap PickObject lien tiep trong ngu canh Revit API tu cua so Modeless."""

    def __init__(self):
        self.window = None

    def Execute(self, uiapp):
        win = self.window
        if win is None or win.is_closed:
            return

        uidoc = uiapp.ActiveUIDocument
        if uidoc is None or uidoc.Document is None:
            win.on_pick_ended(paused=False)
            return

        dim_filter = DimensionSelectionFilter()
        win.update_uiview_rect(_get_active_uiview_rect(uidoc, uidoc.Document.ActiveView))
        win.on_pick_started()

        try:
            while not win.is_closed and not win.cancel_requested and not win.paused_for_edit:
                try:
                    picked_ref = uidoc.Selection.PickObject(
                        ObjectType.Element,
                        dim_filter,
                        u"Kích vào Dimension cần gán text (nhấn ESC để dừng)",
                    )
                except OperationCanceledException:
                    break
                except Exception:
                    break

                if win.is_closed or win.cancel_requested or win.paused_for_edit:
                    break

                cursor_xy = _get_cursor_screen_xy()

                cur_uidoc = uiapp.ActiveUIDocument
                if cur_uidoc is None or cur_uidoc.Document is None:
                    break
                cur_doc = cur_uidoc.Document
                cur_view = cur_doc.ActiveView
                win.update_uiview_rect(_get_active_uiview_rect(cur_uidoc, cur_view))

                dim = cur_doc.GetElement(picked_ref.ElementId)
                if not isinstance(dim, DB.Dimension) or isinstance(dim, DB.SpotDimension):
                    continue

                opts = win.get_current_options()
                win.persist_history(opts)

                if _has_segments(dim):
                    click_xyz = _get_click_model_point(cur_uidoc, cur_view, cursor_xy, picked_ref)
                    seg = _find_nearest_segment(dim, click_xyz, cur_view)
                    target = seg
                else:
                    target = dim

                if target is None:
                    continue

                t = DB.Transaction(cur_doc, u"Dim Text")
                try:
                    t.Start()
                    apply_text_to_target(target, opts)
                    t.Commit()
                except Exception as ex:
                    if t.HasStarted() and not t.HasEnded():
                        t.RollBack()
                    err_msg = _to_text(ex)
                    if "numeric" in err_msg.lower():
                        MessageBox.Show(
                            u"Revit không cho phép 'Replace With Text' bằng số thuần túy.\n"
                            u"Hãy thêm chữ/ký tự hoặc dùng dấu phẩy (VD: 1,800).",
                            u"Dim Text",
                            MessageBoxButton.OK,
                            MessageBoxImage.Warning,
                        )
                    else:
                        MessageBox.Show(
                            u"Không thể cập nhật Dimension này:\n{0}".format(err_msg),
                            u"Dim Text",
                            MessageBoxButton.OK,
                            MessageBoxImage.Warning,
                        )
                    continue

                sample_val = _read_actual_value_str(target)
                if sample_val:
                    win.update_actual_value_display(sample_val)

                try:
                    cur_uidoc.RefreshActiveView()
                except Exception:
                    pass
        finally:
            if not win.is_closed:
                try:
                    cur_uidoc = uiapp.ActiveUIDocument
                    if cur_uidoc is not None and cur_uidoc.Document is not None:
                        win.update_uiview_rect(
                            _get_active_uiview_rect(cur_uidoc, cur_uidoc.Document.ActiveView)
                        )
                except Exception:
                    pass
                win.on_pick_ended(paused=bool(win.paused_for_edit))

    def GetName(self):
        return "DimTextExternalEventHandler"


# ---------------------------------------------------------------------------
# Modeless WPF Window
# ---------------------------------------------------------------------------
class DimTextWindow(forms.WPFWindow):
    def __init__(self, xaml_path, handler, ext_event, initial_actual_val=None):
        super(DimTextWindow, self).__init__(xaml_path)
        self.handler = handler
        self.ext_event = ext_event
        self.handler.window = self

        self.is_closed = False
        self.cancel_requested = False
        self.paused_for_edit = False
        self._session_active = False
        self._in_pick_loop = False
        self._suppress_events = False
        self._actual_value_str = initial_actual_val or u"1,819"
        self._pending_focus_ctrl = None
        self._pause_timestamp = 0.0
        self._mouse_at_pause = None
        self._last_uiview_rect = None

        self._resume_timer = DispatcherTimer()
        self._resume_timer.Interval = TimeSpan.FromMilliseconds(100)
        self._resume_timer.Tick += self._on_resume_timer_tick

        self._set_revit_owner()
        self._load_from_history()
        self._update_value_preview()
        self._wire_events()

    def _set_revit_owner(self):
        try:
            hwnd = _get_revit_hwnd()
            if hwnd is not None:
                helper = WindowInteropHelper(self)
                helper.Owner = hwnd
        except Exception:
            pass

    def _get_self_hwnd_int(self):
        try:
            h = WindowInteropHelper(self).Handle
            if h is not None:
                return h.ToInt64()
        except Exception:
            pass
        return 0

    def _load_from_history(self):
        self._suppress_events = True
        try:
            hist = load_history()
            use_replace = (hist.get("value_mode") == "replace")
            self.rb_replace_text.IsChecked = use_replace
            self.rb_use_actual.IsChecked = not use_replace

            self.tb_replace_text.Text = _to_text(hist.get("replace_text", u""))
            self.tb_replace_text.IsEnabled = use_replace

            self.tb_above.Text = _to_text(hist.get("above", u""))
            self.tb_prefix.Text = _to_text(hist.get("prefix", u""))
            self.tb_suffix.Text = _to_text(hist.get("suffix", u""))
            self.tb_below.Text = _to_text(hist.get("below", u""))

            w_left = hist.get("window_left")
            w_top = hist.get("window_top")
            if w_left is not None and w_top is not None:
                try:
                    lf = float(w_left)
                    tp = float(w_top)
                    v_left = float(SystemParameters.VirtualScreenLeft)
                    v_top = float(SystemParameters.VirtualScreenTop)
                    v_right = v_left + float(SystemParameters.VirtualScreenWidth)
                    v_bottom = v_top + float(SystemParameters.VirtualScreenHeight)
                    if (v_left - 50.0) <= lf <= (v_right - 120.0) and (v_top - 20.0) <= tp <= (v_bottom - 80.0):
                        self.WindowStartupLocation = WindowStartupLocation.Manual
                        self.Left = lf
                        self.Top = tp
                except Exception:
                    pass
        finally:
            self._suppress_events = False

    def _wire_events(self):
        self.rb_use_actual.Checked += self._on_value_mode_changed
        self.rb_replace_text.Checked += self._on_value_mode_changed
        self.tb_replace_text.TextChanged += self._on_replace_text_changed
        self.btn_pick.Click += self._on_pick_click
        self.btn_clear.Click += self._on_clear_click
        self.btn_close.Click += self._on_close_click
        self.PreviewMouseUp += self._on_preview_mouse_up
        self.PreviewKeyDown += self._on_preview_key_down
        self.Closed += self._on_window_closed

    def _on_value_mode_changed(self, sender, args):
        if self._suppress_events:
            return
        use_replace = bool(self.rb_replace_text.IsChecked)
        self.tb_replace_text.IsEnabled = use_replace
        self._update_value_preview()
        if use_replace:
            self._pending_focus_ctrl = self.tb_replace_text
            if not self._in_pick_loop:
                try:
                    self.tb_replace_text.Focus()
                    self.tb_replace_text.SelectAll()
                except Exception:
                    pass

    def _on_replace_text_changed(self, sender, args):
        if self._suppress_events:
            return
        self._update_value_preview()

    def _update_value_preview(self):
        if bool(self.rb_replace_text.IsChecked):
            self.tb_value_preview.Text = _to_text(self.tb_replace_text.Text)
        else:
            self.tb_value_preview.Text = self._actual_value_str

    def update_actual_value_display(self, actual_str):
        if self.is_closed:
            return
        self._actual_value_str = actual_str or u"1,819"
        self._update_value_preview()

    def update_uiview_rect(self, rect_tuple):
        if rect_tuple is not None:
            self._last_uiview_rect = rect_tuple

    def get_current_options(self):
        opts = {
            "value_mode": "replace" if bool(self.rb_replace_text.IsChecked) else "actual",
            "replace_text": _to_text(self.tb_replace_text.Text),
            "above": _to_text(self.tb_above.Text),
            "prefix": _to_text(self.tb_prefix.Text),
            "suffix": _to_text(self.tb_suffix.Text),
            "below": _to_text(self.tb_below.Text),
            "window_left": None,
            "window_top": None,
        }
        try:
            lf = float(self.Left)
            tp = float(self.Top)
            if not math.isnan(lf) and not math.isnan(tp):
                opts["window_left"] = lf
                opts["window_top"] = tp
        except Exception:
            pass
        return opts

    def persist_history(self, opts=None):
        if opts is None:
            opts = self.get_current_options()
        save_history(opts)

    def _refresh_pick_button(self):
        if self.is_closed:
            return
        try:
            if self._in_pick_loop:
                self.btn_pick.IsEnabled = False
                self.btn_pick.Content = u"Đang chọn Dim... (ESC để dừng)"
            elif self._session_active and self.paused_for_edit:
                self.btn_pick.IsEnabled = True
                self.btn_pick.Content = u"Đang sửa text (đưa chuột ra Revit)"
            else:
                self.btn_pick.IsEnabled = True
                self.btn_pick.Content = u"Chọn Dim (Liên tiếp)"
        except Exception:
            pass

    def on_pick_started(self):
        self._in_pick_loop = True
        self.paused_for_edit = False
        self._resume_timer.Stop()
        self._refresh_pick_button()

    def on_pick_ended(self, paused=False):
        self._in_pick_loop = False
        if paused and self._session_active and not self.is_closed and not self.cancel_requested:
            self.paused_for_edit = True
            self._pause_timestamp = time.time()
            self._mouse_at_pause = _get_cursor_screen_xy()
            self._refresh_pick_button()
            self._schedule_focus_restore()
            self._resume_timer.Start()
        else:
            self._session_active = False
            self.paused_for_edit = False
            self.cancel_requested = False
            self._resume_timer.Stop()
            self._refresh_pick_button()

    def _schedule_focus_restore(self):
        """Dua focus ve lai o nhap trong cua so WPF ngay sau khi PickObject tam dung."""
        def _do_focus():
            if self.is_closed or not self.paused_for_edit:
                return
            try:
                _focus_hwnd_int(self._get_self_hwnd_int())
                self.Activate()
                ctrl = self._pending_focus_ctrl
                if ctrl is not None and isinstance(ctrl, TextBox) and ctrl.IsEnabled and not ctrl.IsReadOnly:
                    ctrl.Focus()
            except Exception:
                pass

        try:
            self.Dispatcher.BeginInvoke(DispatcherPriority.Input, Action(_do_focus))
        except Exception:
            _do_focus()

    def _request_pause_for_edit(self, focus_ctrl=None):
        """Tam dung PickObject de nguoi dung sua text thoai mai ma khong can nhan ESC."""
        if not self._in_pick_loop or self.paused_for_edit:
            return
        self._pending_focus_ctrl = focus_ctrl
        self.paused_for_edit = True
        try:
            self.Dispatcher.BeginInvoke(
                DispatcherPriority.Background,
                Action(_post_escape_to_revit),
            )
        except Exception:
            _post_escape_to_revit()

    def _resume_picking(self):
        """Tiep tuc vong lap chon Dim lien tiep voi noi dung text vua sua."""
        if self.is_closed or self._in_pick_loop:
            return
        self._resume_timer.Stop()
        self.paused_for_edit = False
        self.cancel_requested = False
        self._session_active = True
        self.persist_history()
        _focus_revit()
        try:
            self.ext_event.Raise()
        except Exception:
            self._session_active = False
            self._refresh_pick_button()

    def _on_resume_timer_tick(self, sender, args):
        if self.is_closed or not self._session_active or not self.paused_for_edit or self._in_pick_loop:
            self._resume_timer.Stop()
            return
        # Cho it nhat 250ms sau khi tam dung de focus vao o nhap on dinh
        if (time.time() - self._pause_timestamp) < 0.25:
            return
        if _is_left_mouse_down():
            return

        cur_xy = _get_cursor_screen_xy()
        if cur_xy is None:
            return
        if self._mouse_at_pause is not None and cur_xy == self._mouse_at_pause:
            return

        cx, cy = cur_xy
        # Kiem tra chuot da ra khoi cua so WPF (co dem 16px)
        wpf_rc = _get_window_rect(self._get_self_hwnd_int())
        if wpf_rc is not None:
            wl, wt, wr, wb = wpf_rc
            margin = 16
            if (wl - margin) <= cx <= (wr + margin) and (wt - margin) <= cy <= (wb + margin):
                return

        # Kiem tra chuot dang nam trong vung ve Revit (UIView)
        uiv_rc = self._last_uiview_rect
        if uiv_rc is not None:
            ul, ut, ur, ub = uiv_rc
            if ul <= cx <= ur and ut <= cy <= ub:
                self._resume_picking()
                return
        else:
            revit_hwnd = _get_revit_hwnd()
            if revit_hwnd is not None:
                rev_rc = _get_window_rect(revit_hwnd.ToInt64())
                if rev_rc is not None:
                    rl, rt, rr, rb = rev_rc
                    if rl <= cx <= rr and (rt + 120) <= cy <= rb:
                        self._resume_picking()

    def _on_preview_mouse_up(self, sender, args):
        if not self._in_pick_loop:
            return
        # Bo qua neu dang bam nut Dong
        btn = _find_ancestor(args.OriginalSource, Button)
        if btn is self.btn_close:
            return

        tb = _find_ancestor(args.OriginalSource, TextBox)
        if tb is not None and not tb.IsReadOnly and tb.IsEnabled:
            self._request_pause_for_edit(focus_ctrl=tb)
            return

        rb = _find_ancestor(args.OriginalSource, RadioButton)
        if rb is not None:
            target_tb = self.tb_replace_text if rb is self.rb_replace_text else None
            self._request_pause_for_edit(focus_ctrl=target_tb)
            return

        if btn is self.btn_clear:
            self._request_pause_for_edit(focus_ctrl=None)

    def _on_pick_click(self, sender, args):
        if self._in_pick_loop:
            return
        self._resume_picking()

    def _on_clear_click(self, sender, args):
        self._suppress_events = True
        try:
            self.rb_use_actual.IsChecked = True
            self.rb_replace_text.IsChecked = False
            self.tb_replace_text.Text = u""
            self.tb_replace_text.IsEnabled = False
            self.tb_above.Text = u""
            self.tb_prefix.Text = u""
            self.tb_suffix.Text = u""
            self.tb_below.Text = u""
            self._update_value_preview()
        finally:
            self._suppress_events = False
        self.persist_history()

    def _on_preview_key_down(self, sender, args):
        if args.Key == Key.Escape:
            if self._in_pick_loop:
                self._session_active = False
                self.paused_for_edit = False
                self.cancel_requested = True
                args.Handled = True
                _post_escape_to_revit()
            elif self._session_active and self.paused_for_edit:
                self._session_active = False
                self.paused_for_edit = False
                self._resume_timer.Stop()
                args.Handled = True
                self._refresh_pick_button()
        elif args.Key == Key.Return and self._session_active and self.paused_for_edit:
            args.Handled = True
            self._resume_picking()

    def _on_close_click(self, sender, args):
        self.Close()

    def _on_window_closed(self, sender, args):
        global _ACTIVE_WINDOW
        self._resume_timer.Stop()
        self.persist_history()
        was_picking = self._in_pick_loop
        self._session_active = False
        self.paused_for_edit = False
        self.is_closed = True
        self.cancel_requested = True
        if was_picking:
            _post_escape_to_revit()

        if _ACTIVE_WINDOW is self:
            _ACTIVE_WINDOW = None
        try:
            self.handler.window = None
            if (not was_picking) and (self.ext_event is not None):
                self.ext_event.Dispose()
                self.ext_event = None
        except Exception:
            pass


def main():
    global _ACTIVE_WINDOW
    uidoc = revit.uidoc
    doc = revit.doc
    if uidoc is None or doc is None:
        return

    if _ACTIVE_WINDOW is not None:
        try:
            if _ACTIVE_WINDOW.IsLoaded and not _ACTIVE_WINDOW.is_closed:
                _ACTIVE_WINDOW.Activate()
                return
        except Exception:
            _ACTIVE_WINDOW = None

    initial_val = _get_preselected_dim_value(uidoc, doc)
    xaml_path = os.path.join(_HERE, "ui.xaml")
    handler = DimTextEventHandler()
    ext_event = ExternalEvent.Create(handler)
    win = DimTextWindow(xaml_path, handler, ext_event, initial_actual_val=initial_val)
    _ACTIVE_WINDOW = win
    win.Show()


if __name__ == "__main__":
    main()
