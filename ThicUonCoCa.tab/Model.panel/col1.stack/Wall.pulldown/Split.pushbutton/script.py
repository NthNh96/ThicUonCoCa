# -*- coding: utf-8 -*-
__title__ = "Split"
__doc__ = """Split tường bằng cách click trực tiếp (có con trỏ dao & đường cắt giả định):
- Hiển thị con trỏ hình con dao và đường cắt giả định ngang qua tường trước khi click (như lệnh Split Elements mặc định của Revit).
- Tự động tìm tường vuông góc gần vị trí click nhất đang giao với tường được chọn.
- Chia tường thành 2 đoạn tại đúng đường tim (Centerline) của tường vuông góc đó.
- Tự động bật Allow Join cho 2 đầu mút mới tại vết cắt và Join Geometry với tường vuông góc."""

# ╦╔╦╗╔═╗╔═╗╦═╗╔╦╗╔═╗
# ║║║║╠═╝║ ║╠╦╝ ║ ╚═╗
# ╩╩ ╩╩  ╚═╝╩╚═ ╩ ╚═╝ IMPORTS
# ==================================================
import ctypes
import math
import threading
import time

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System.Windows.Forms")

from Autodesk.Revit.DB import *
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ObjectType, ISelectionFilter
from pyrevit import forms

import System
from System.Diagnostics import Process
from System.Threading import Thread, ThreadStart, ApartmentState
from System.Windows import (
    Window as WpfWindow,
    WindowStyle as WpfWindowStyle,
    ResizeMode as WpfResizeMode,
    Point as WpfPoint,
    PresentationSource as WpfPresentationSource,
    Visibility as WpfVisibility,
)
from System.Windows.Controls import Canvas as WpfCanvas
from System.Windows.Forms import Cursor as WinFormsCursor
from System.Windows.Interop import WindowInteropHelper as WpfWindowInteropHelper
from System.Windows.Media import (
    Brushes as WpfBrushes,
    SolidColorBrush as WpfSolidColorBrush,
    Color as WpfColor,
    PathGeometry as WpfPathGeometry,
    PathFigure as WpfPathFigure,
    PolyLineSegment as WpfPolyLineSegment,
    DoubleCollection as WpfDoubleCollection,
    PenLineCap as WpfPenLineCap,
    PenLineJoin as WpfPenLineJoin,
)
from System.Windows.Shapes import (
    Line as WpfLine,
    Path as WpfPath,
    Ellipse as WpfEllipse,
)
from System.Windows.Threading import (
    DispatcherTimer as WpfDispatcherTimer,
    Dispatcher as WpfDispatcher,
    DispatcherPriority as WpfDispatcherPriority,
)


# ╦  ╦╔═╗╦═╗╦╔═╗╔╗ ╦  ╔═╗╔═╗
# ╚╗╔╝╠═╣╠╦╝║╠═╣╠╩╗║  ║╣ ╚═╗
#  ╚╝ ╩ ╩╩╚═╩╩ ╩╚═╝╩═╝╚═╝╚═╝ VARIABLES
# ==================================================
uidoc = __revit__.ActiveUIDocument           # type: UIDocument
doc = __revit__.ActiveUIDocument.Document    # type: Document
selection = uidoc.Selection                  # type: Selection

MM_TO_FT = 1.0 / 304.8

ANGLE_TOL_DEG = 5.0                          # Sai số góc vuông góc cho phép
SIN_PERP_TOL = math.sin(math.radians(ANGLE_TOL_DEG))
Z_OVERLAP_MIN_FT = 10.0 * MM_TO_FT           # Cao độ Z phải chồng nhau tối thiểu 10mm
MIN_SEG_LEN_FT = 10.0 * MM_TO_FT             # Chiều dài tối thiểu của mỗi đoạn tường sau khi split
PERP_REACH_TOL_FT = 200.0 * MM_TO_FT         # Dung sai khoảng cách ngang từ vết cắt tới đoạn tường vuông góc
COLLINEAR_SPLIT_TOL_FT = 5.0 * MM_TO_FT      # Dung sai gộp các tường vuông góc thẳng hàng tại cùng 1 vết cắt
PREVIEW_OVERHANG_PX = 18.0                   # Phần nhô ra 2 bên tường của đường cắt giả định (pixel)
HOVER_EXTRA_PX = 6.0                         # Dung sai bắt chuột khi rê sát mép tường (pixel)


# ╦ ╦╦╔╗╔╔═╗╦═╗  ╦ ╦╔═╗╦  ╔═╗╔═╗╦═╗╔═╗
# ║║║║║║║╚═╗╠╦╝  ╠═╣║╣ ║  ╠═╝║╣ ╠╦╝╚═╗
# ╚╩╝╩╝╚╝╚═╝╩╚═  ╩ ╩╚═╝╩═╝╩  ╚═╝╩╚═╚═╝ WIN32 HELPERS
# ==================================================
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

_HWND_TYPE = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long

_user32 = ctypes.windll.user32
_user32.GetWindowLongW.argtypes = [_HWND_TYPE, ctypes.c_int]
_user32.GetWindowLongW.restype = ctypes.c_int
_user32.SetWindowLongW.argtypes = [_HWND_TYPE, ctypes.c_int, ctypes.c_int]
_user32.SetWindowLongW.restype = ctypes.c_int
_user32.SetWindowPos.argtypes = [
    _HWND_TYPE,
    _HWND_TYPE,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_uint,
]
_user32.SetWindowPos.restype = ctypes.c_int
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = _HWND_TYPE
_user32.GetWindowThreadProcessId.argtypes = [
    _HWND_TYPE,
    ctypes.POINTER(ctypes.c_uint),
]
_user32.GetWindowThreadProcessId.restype = ctypes.c_uint

_REVIT_PID = int(Process.GetCurrentProcess().Id)


def _is_revit_foreground():
    try:
        fg_hwnd = _user32.GetForegroundWindow()
        if not fg_hwnd:
            return True
        pid = ctypes.c_uint(0)
        _user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(pid))
        if pid.value == 0:
            return True
        return int(pid.value) == _REVIT_PID
    except Exception:
        return True


def _make_window_click_through(hwnd_int):
    try:
        ex_style = _user32.GetWindowLongW(int(hwnd_int), GWL_EXSTYLE)
        new_style = ex_style | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        _user32.SetWindowLongW(int(hwnd_int), GWL_EXSTYLE, new_style)
    except Exception:
        pass


def _position_window_pixels(hwnd_int, left, top, width, height):
    try:
        _user32.SetWindowPos(
            int(hwnd_int),
            0,
            int(left),
            int(top),
            max(1, int(width)),
            max(1, int(height)),
            SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
    except Exception:
        pass


# ╔═╗╔═╗╔╦╗  ╔═╗╦  ╔═╗╔╦╗╔═╗╔╗╔╔╦╗╔═╗
# ║ ╦║╣  ║   ║╣ ║  ║╣ ║║║║╣ ║║║ ║ ╚═╗
# ╚═╝╚═╝ ╩   ╚═╝╩═╝╚═╝╩ ╩╚═╝╝╚╝ ╩ ╚═╝ GEOMETRY HELPERS (PURE PYTHON, THREAD-SAFE)
# ==================================================
def _eid_val(eid):
    if eid is None:
        return -1
    if hasattr(eid, "Value"):
        return eid.Value
    return eid.IntegerValue


def _dot2(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _dist_2d(pt_a, pt_b):
    return math.hypot(pt_a.X - pt_b.X, pt_a.Y - pt_b.Y)


def _intersect_lines_2d(p1, d1, p2, d2):
    det = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(det) < 1e-9:
        return None
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    s = (dx * d2[1] - dy * d2[0]) / det
    return (p1[0] + d1[0] * s, p1[1] + d1[1] * s)


def _dist_point_to_segment_2d(pt, seg_a, seg_b):
    ax, ay = seg_a
    bx, by = seg_b
    px, py = pt
    vx, vy = bx - ax, by - ay
    seg_len_sq = vx * vx + vy * vy
    if seg_len_sq < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * vx + (py - ay) * vy) / seg_len_sq
    t = max(0.0, min(1.0, t))
    proj_x = ax + t * vx
    proj_y = ay + t * vy
    return math.hypot(px - proj_x, py - proj_y)


def _project_pt3_pure(px, py, pz, proj):
    """Chiếu điểm 3D (float tuple) sang pixel vật lý bằng phép chiếu thuần Python (thread-safe)."""
    rect, r_vec, u_vec, u0, du, v0, dv, vp_w, vp_h, _ = proj
    u = px * r_vec[0] + py * r_vec[1] + pz * r_vec[2]
    v = px * u_vec[0] + py * u_vec[1] + pz * u_vec[2]
    sx = rect[0] + ((u - u0) / du) * vp_w
    sy = rect[3] - ((v - v0) / dv) * vp_h
    return (sx, sy)


def _screen_to_plan_xy_pure(mx, my, proj):
    """
    Giải ngược pixel màn hình (mx, my) -> tọa độ mặt bằng (wx, wy) cho ViewPlan (thuần Python).
    Trả về (wx, wy) hoặc None nếu view không phải mặt bằng song song XY.
    """
    rect, r_vec, u_vec, u0, du, v0, dv, vp_w, vp_h, _ = proj
    if abs(r_vec[2]) > 1e-4 or abs(u_vec[2]) > 1e-4:
        return None
    det = r_vec[0] * u_vec[1] - r_vec[1] * u_vec[0]
    if abs(det) < 1e-9:
        return None

    tx = (float(mx) - rect[0]) / vp_w
    ty = (rect[3] - float(my)) / vp_h
    u = u0 + tx * du
    v = v0 + ty * dv

    wx = (u * u_vec[1] - v * r_vec[1]) / det
    wy = (r_vec[0] * v - u_vec[0] * u) / det
    return (wx, wy)


def _find_nearest_perp_pure(target_rec, click_xy, all_recs, min_seg):
    """
    Tìm tường vuông góc gần `click_xy` nhất giao/tiếp xúc với `target_rec` (thuần Python, thread-safe).
    Trả về (split_loc_2d, s_split, cut_wc_2d, perp_id_list) hoặc (None, None, None, []).
    """
    t_id, t_p0, t_len, t_dir, t_wpt, _, _, t_w, t_zmin, t_zmax, _ = target_rec

    candidates = []
    for other in all_recs:
        o_id, _, _, o_dir, o_wpt, o_wc0, o_wc1, o_w, o_zmin, o_zmax, _ = other
        if o_id == t_id:
            continue

        if (min(t_zmax, o_zmax) - max(t_zmin, o_zmin)) <= Z_OVERLAP_MIN_FT:
            continue

        if abs(_dot2(t_dir, o_dir)) > SIN_PERP_TOL:
            continue

        inter_loc = _intersect_lines_2d(t_p0, t_dir, o_wpt, o_dir)
        if inter_loc is None:
            continue

        s_split = (inter_loc[0] - t_p0[0]) * t_dir[0] + (inter_loc[1] - t_p0[1]) * t_dir[1]
        if s_split < min_seg or s_split > (t_len - min_seg):
            continue

        inter_wc = _intersect_lines_2d(t_wpt, t_dir, o_wpt, o_dir)
        if inter_wc is None:
            inter_wc = inter_loc

        dist_to_other_seg = _dist_point_to_segment_2d(inter_wc, o_wc0, o_wc1)
        max_reach = 0.5 * t_w + 0.5 * o_w + PERP_REACH_TOL_FT
        if dist_to_other_seg > max_reach:
            continue

        dist_to_click = math.hypot(inter_loc[0] - click_xy[0], inter_loc[1] - click_xy[1])
        candidates.append((dist_to_click, dist_to_other_seg, s_split, inter_loc, inter_wc, o_id))

    if not candidates:
        return None, None, None, []

    candidates.sort(key=lambda item: (round(item[0], 4), item[1]))
    _, _, best_s, best_loc, best_wc, _ = candidates[0]

    perp_ids = []
    seen = set()
    for _, _, cand_s, _, _, cid in candidates:
        if abs(cand_s - best_s) <= COLLINEAR_SPLIT_TOL_FT:
            if cid not in seen:
                seen.add(cid)
                perp_ids.append(cid)

    return best_loc, best_s, best_wc, perp_ids


def _compute_preview_line_pure(mx, my, proj, wall_recs, min_seg):
    """
    Hit-test 60fps thuần Python trên tập tường đang hiển thị:
    trả về (sx1, sy1, sx2, sy2, scx, scy, snapped) hoặc None nếu chuột không nằm trên tường.
    """
    if proj is None or not wall_recs:
        return None

    click_xy = _screen_to_plan_xy_pure(mx, my, proj)
    if click_xy is None:
        return None

    px_per_ft = proj[9]
    extra_ft = HOVER_EXTRA_PX / max(px_per_ft, 1e-6)

    best_rec = None
    best_dist = 1e18

    for rec in wall_recs:
        _, _, _, _, _, wc0, wc1, w_width, _, _, _ = rec
        d = _dist_point_to_segment_2d(click_xy, wc0, wc1)
        if d <= (0.5 * w_width + extra_ft) and d < best_dist:
            best_dist = d
            best_rec = rec

    if best_rec is None:
        return None

    _, _, _, w_dir, w_pt, _, _, w_width, _, _, z_val = best_rec

    split_loc, _, cut_wc, perp_ids = _find_nearest_perp_pure(
        best_rec, click_xy, wall_recs, min_seg
    )
    snapped = (split_loc is not None and bool(perp_ids))

    if snapped and cut_wc is not None:
        cx, cy = cut_wc
    else:
        s_cur = (click_xy[0] - w_pt[0]) * w_dir[0] + (click_xy[1] - w_pt[1]) * w_dir[1]
        cx = w_pt[0] + w_dir[0] * s_cur
        cy = w_pt[1] + w_dir[1] * s_cur

    overhang_ft = PREVIEW_OVERHANG_PX / max(px_per_ft, 1e-6)
    half_cut = 0.5 * w_width + overhang_ft
    n_2d = (-w_dir[1], w_dir[0])

    s_a = _project_pt3_pure(cx - n_2d[0] * half_cut, cy - n_2d[1] * half_cut, z_val, proj)
    s_b = _project_pt3_pure(cx + n_2d[0] * half_cut, cy + n_2d[1] * half_cut, z_val, proj)
    s_c = _project_pt3_pure(cx, cy, z_val, proj)

    return (s_a[0], s_a[1], s_b[0], s_b[1], s_c[0], s_c[1], snapped)


# ╔═╗╦═╗╔═╗╦  ╦╦╔═╗╦ ╦  ╔═╗╦  ╦╔═╗╦═╗╦  ╔═╗╦ ╦
# ╠═╝╠╦╝║╣ ╚╗╔╝║║╣ ║║║  ║ ║╚╗╔╝║╣ ╠╦╝║  ╠═╣╚╦╝
# ╩  ╩╚═╚═╝ ╚╝ ╩╚═╝╚╩╝  ╚═╝ ╚╝ ╚═╝╩╚═╩═╝╩ ╩ ╩  WPF OVERLAY
# ==================================================
def _wpf_color(r, g, b, a=255):
    return WpfColor.FromArgb(
        System.Convert.ToByte(a),
        System.Convert.ToByte(r),
        System.Convert.ToByte(g),
        System.Convert.ToByte(b),
    )


def _wpf_brush(r, g, b, a=255):
    return WpfSolidColorBrush(_wpf_color(r, g, b, a))


def _build_polygon_geometry(points):
    fig = WpfPathFigure()
    fig.StartPoint = WpfPoint(float(points[0][0]), float(points[0][1]))
    fig.IsClosed = True
    fig.IsFilled = True
    seg = WpfPolyLineSegment()
    for px, py in points[1:]:
        seg.Points.Add(WpfPoint(float(px), float(py)))
    fig.Segments.Add(seg)
    geom = WpfPathGeometry()
    geom.Figures.Add(fig)
    return geom


class SplitPreviewOverlay(object):
    """
    Lớp phủ WPF trong suốt, xuyên chuột (click-through) chạy trên STA thread riêng:
    - Vẽ biểu tượng con dao (giống lệnh Split Elements mặc định của Revit) bám sát con trỏ chuột.
    - Vẽ đường cắt ngang giả định qua tường tại 60fps ngay khi rê chuột lên tường trước khi click.
    """

    def __init__(self, min_seg):
        self._lock = threading.Lock()
        self._stop_flag = False
        self._paused = False
        self._ready_event = threading.Event()
        self._dispatcher = None
        self._thread = None
        self.last_error = None

        self._min_seg = min_seg
        self._proj = None              # (rect, r_vec, u_vec, u0, du, v0, dv, vp_w, vp_h, px_per_ft)
        self._vp_rect = None           # (left, top, right, bottom) physical px
        self._wall_recs = ()           # tuple các bản ghi hình học tường thuần Python
        self._ref_preview = None       # fallback preview từ AllowReference (dùng cho View3D isometric)

    def start(self):
        self._stop_flag = False
        self._thread = Thread(ThreadStart(self._run_sta))
        self._thread.SetApartmentState(ApartmentState.STA)
        self._thread.IsBackground = True
        self._thread.Start()
        self._ready_event.wait(1.0)

    def pause(self):
        with self._lock:
            self._paused = True
            self._ref_preview = None

    def resume(self):
        with self._lock:
            self._paused = False
            self._ref_preview = None

    def update_scene(self, proj, rect_tuple, wall_recs):
        with self._lock:
            self._proj = proj
            if rect_tuple is not None:
                self._vp_rect = rect_tuple
            elif proj is not None:
                self._vp_rect = proj[0]
            self._wall_recs = tuple(wall_recs)
            self._ref_preview = None

    def update_projection(self, proj, ref_preview=None):
        with self._lock:
            if proj is not None:
                self._proj = proj
                self._vp_rect = proj[0]
            if ref_preview is not None:
                self._ref_preview = ref_preview

    def stop(self):
        with self._lock:
            self._stop_flag = True
        disp = self._dispatcher
        if disp is not None:
            try:
                disp.BeginInvokeShutdown(WpfDispatcherPriority.Send)
            except Exception:
                pass
        if self._thread is not None and self._thread.IsAlive:
            try:
                self._thread.Join(500)
            except Exception:
                pass

    def _create_knife_visual(self):
        """
        Tạo hình con dao cắt (scalpel) hướng chéo xuống trái, đầu mũi dao tại (0, 18),
        thân dao hướng lên phải giống biểu tượng Split Elements mặc định của Revit.
        """
        knife_canvas = WpfCanvas()
        knife_canvas.Width = 22.0
        knife_canvas.Height = 20.0
        knife_canvas.IsHitTestVisible = False

        outline_brush = _wpf_brush(30, 30, 30)
        blade_fill = _wpf_brush(255, 255, 255)
        handle_fill = _wpf_brush(245, 245, 245)
        accent_fill = _wpf_brush(225, 29, 116)  # Hồng Cánh Sen nhỏ ở chuôi dao

        # Lưỡi dao sắc nhọn (đầu mũi tại (0, 18))
        blade_path = WpfPath()
        blade_path.Data = _build_polygon_geometry([
            (0.0, 18.0),
            (8.5, 15.5),
            (6.0, 10.5),
            (1.5, 15.0),
        ])
        blade_path.Fill = blade_fill
        blade_path.Stroke = outline_brush
        blade_path.StrokeThickness = 1.4
        blade_path.StrokeLineJoin = WpfPenLineJoin.Round
        knife_canvas.Children.Add(blade_path)

        # Thân/cán dao chéo lên phải
        handle_path = WpfPath()
        handle_path.Data = _build_polygon_geometry([
            (5.8, 10.8),
            (15.2, 1.4),
            (18.6, 4.8),
            (8.8, 14.6),
        ])
        handle_path.Fill = handle_fill
        handle_path.Stroke = outline_brush
        handle_path.StrokeThickness = 1.4
        handle_path.StrokeLineJoin = WpfPenLineJoin.Round
        knife_canvas.Children.Add(handle_path)

        # Điểm nhấn nhỏ ở đuôi cán dao để dễ nhận diện trên cả nền sáng và tối
        cap_path = WpfPath()
        cap_path.Data = _build_polygon_geometry([
            (13.0, 3.6),
            (15.2, 1.4),
            (18.6, 4.8),
            (16.4, 7.0),
        ])
        cap_path.Fill = accent_fill
        cap_path.Stroke = outline_brush
        cap_path.StrokeThickness = 1.2
        cap_path.StrokeLineJoin = WpfPenLineJoin.Round
        knife_canvas.Children.Add(cap_path)

        return knife_canvas

    def _run_sta(self):
        try:
            self._dispatcher = WpfDispatcher.CurrentDispatcher

            win = WpfWindow()
            win.WindowStyle = WpfWindowStyle.None
            win.AllowsTransparency = True
            win.Background = WpfBrushes.Transparent
            win.Topmost = True
            win.ShowInTaskbar = False
            win.ShowActivated = False
            win.IsHitTestVisible = False
            win.ResizeMode = WpfResizeMode.NoResize
            win.Left = 0.0
            win.Top = 0.0
            win.Width = 100.0
            win.Height = 100.0

            canvas = WpfCanvas()
            canvas.Background = WpfBrushes.Transparent
            canvas.IsHitTestVisible = False
            canvas.ClipToBounds = True
            win.Content = canvas

            # Đường viền trắng mảnh phía sau giúp đường cắt luôn rõ nét trên mọi màu hatch tường
            line_halo = WpfLine()
            line_halo.Stroke = _wpf_brush(255, 255, 255, 195)
            line_halo.StrokeThickness = 3.2
            line_halo.StrokeStartLineCap = WpfPenLineCap.Flat
            line_halo.StrokeEndLineCap = WpfPenLineCap.Flat
            line_halo.Visibility = WpfVisibility.Collapsed
            canvas.Children.Add(line_halo)

            snapped_brush = _wpf_brush(55, 55, 55)
            unsnapped_brush = _wpf_brush(130, 130, 130)

            # Đường cắt giả định chính ngang qua tường (giống lệnh SL mặc định của Revit)
            line_main = WpfLine()
            line_main.Stroke = snapped_brush
            line_main.StrokeThickness = 1.5
            line_main.StrokeStartLineCap = WpfPenLineCap.Flat
            line_main.StrokeEndLineCap = WpfPenLineCap.Flat
            line_main.Visibility = WpfVisibility.Collapsed
            canvas.Children.Add(line_main)

            empty_pattern = WpfDoubleCollection()
            dashed_pattern = WpfDoubleCollection()
            dashed_pattern.Add(4.0)
            dashed_pattern.Add(3.0)

            # Chấm nhỏ màu xanh Mint tại tâm giao cắt khi đã bắt được tường vuông góc
            snap_dot = WpfEllipse()
            snap_dot.Width = 7.0
            snap_dot.Height = 7.0
            snap_dot.Fill = _wpf_brush(38, 196, 142)
            snap_dot.Stroke = _wpf_brush(23, 122, 102)
            snap_dot.StrokeThickness = 1.2
            snap_dot.Visibility = WpfVisibility.Collapsed
            canvas.Children.Add(snap_dot)

            # Hình con dao theo con trỏ chuột
            knife_visual = self._create_knife_visual()
            knife_visual.Visibility = WpfVisibility.Collapsed
            canvas.Children.Add(knife_visual)

            state = {"hwnd": None, "last_key": None}

            def _on_source_init(sender, args):
                hwnd = WpfWindowInteropHelper(win).Handle.ToInt64()
                state["hwnd"] = hwnd
                _make_window_click_through(hwnd)

            win.SourceInitialized += _on_source_init

            timer = WpfDispatcherTimer()
            timer.Interval = System.TimeSpan.FromMilliseconds(16)

            def _on_tick(sender, args):
                with self._lock:
                    stop_now = self._stop_flag
                    paused = self._paused
                    vp_rect = self._vp_rect
                    proj = self._proj
                    wall_recs = self._wall_recs
                    ref_preview = self._ref_preview

                if stop_now:
                    timer.Stop()
                    try:
                        win.Close()
                    except Exception:
                        pass
                    try:
                        WpfDispatcher.CurrentDispatcher.InvokeShutdown()
                    except Exception:
                        pass
                    return

                if paused or vp_rect is None or not _is_revit_foreground():
                    if win.Visibility != WpfVisibility.Hidden:
                        win.Visibility = WpfVisibility.Hidden
                    return

                left, top, right, bottom = vp_rect
                vp_w = right - left
                vp_h = bottom - top
                if vp_w <= 10 or vp_h <= 10:
                    if win.Visibility != WpfVisibility.Hidden:
                        win.Visibility = WpfVisibility.Hidden
                    return

                if win.Visibility != WpfVisibility.Visible:
                    win.Visibility = WpfVisibility.Visible

                # Hệ số chuyển từ physical pixels -> WPF DIPs (hỗ trợ chuẩn mọi mức DPI)
                scale_x = 1.0
                scale_y = 1.0
                try:
                    ps = WpfPresentationSource.FromVisual(win)
                    if ps is not None and ps.CompositionTarget is not None:
                        m = ps.CompositionTarget.TransformFromDevice
                        scale_x = float(m.M11)
                        scale_y = float(m.M22)
                except Exception:
                    pass

                hwnd = state["hwnd"]
                rect_key = (vp_rect, round(scale_x, 4), round(scale_y, 4))
                if hwnd is not None and state["last_key"] != rect_key:
                    win.Left = float(left) * scale_x
                    win.Top = float(top) * scale_y
                    win.Width = float(vp_w) * scale_x
                    win.Height = float(vp_h) * scale_y
                    _position_window_pixels(hwnd, left, top, vp_w, vp_h)
                    state["last_key"] = rect_key

                cpos = WinFormsCursor.Position
                mx, my = cpos.X, cpos.Y

                in_viewport = (left <= mx <= right) and (top <= my <= bottom)
                if not in_viewport:
                    knife_visual.Visibility = WpfVisibility.Collapsed
                    line_halo.Visibility = WpfVisibility.Collapsed
                    line_main.Visibility = WpfVisibility.Collapsed
                    snap_dot.Visibility = WpfVisibility.Collapsed
                    return

                # Hiển thị con dao bám sát con trỏ chuột (đầu mũi dao tại (0, 18) bên trong knife_visual)
                kx = (mx - left) * scale_x
                ky = (my - top) * scale_y
                WpfCanvas.SetLeft(knife_visual, kx + 1.0)
                WpfCanvas.SetTop(knife_visual, ky - 19.0)
                knife_visual.Visibility = WpfVisibility.Visible

                # Tính đường cắt giả định tức thời ở 60fps bằng hit-test thuần Python trên mặt bằng
                preview = _compute_preview_line_pure(mx, my, proj, wall_recs, self._min_seg)

                # Fallback cho View3D isometric (khi không giải ngược trực tiếp được trên mặt phẳng XY)
                if preview is None and ref_preview is not None:
                    rx1, ry1, rx2, ry2, rcx, rcy, r_snap, r_mx, r_my = ref_preview
                    if math.hypot(mx - r_mx, my - r_my) <= 8.0:
                        preview = (rx1, ry1, rx2, ry2, rcx, rcy, r_snap)

                if preview is not None:
                    sx1, sy1, sx2, sy2, scx, scy, snapped = preview
                    x1 = (sx1 - left) * scale_x
                    y1 = (sy1 - top) * scale_y
                    x2 = (sx2 - left) * scale_x
                    y2 = (sy2 - top) * scale_y

                    line_halo.X1 = x1
                    line_halo.Y1 = y1
                    line_halo.X2 = x2
                    line_halo.Y2 = y2
                    line_halo.Visibility = WpfVisibility.Visible

                    line_main.X1 = x1
                    line_main.Y1 = y1
                    line_main.X2 = x2
                    line_main.Y2 = y2
                    if snapped:
                        line_main.StrokeDashArray = empty_pattern
                        line_main.Stroke = snapped_brush
                    else:
                        line_main.StrokeDashArray = dashed_pattern
                        line_main.Stroke = unsnapped_brush
                    line_main.Visibility = WpfVisibility.Visible

                    if snapped:
                        cx_dip = (scx - left) * scale_x
                        cy_dip = (scy - top) * scale_y
                        WpfCanvas.SetLeft(snap_dot, cx_dip - 3.5)
                        WpfCanvas.SetTop(snap_dot, cy_dip - 3.5)
                        snap_dot.Visibility = WpfVisibility.Visible
                    else:
                        snap_dot.Visibility = WpfVisibility.Collapsed
                else:
                    line_halo.Visibility = WpfVisibility.Collapsed
                    line_main.Visibility = WpfVisibility.Collapsed
                    snap_dot.Visibility = WpfVisibility.Collapsed

            timer.Tick += _on_tick
            win.Show()
            timer.Start()
            self._ready_event.set()
            WpfDispatcher.Run()
        except Exception as ex:
            self.last_error = str(ex)
            self._ready_event.set()


# ╔═╗╔═╗╦  ╦  ╔═╗╔═╗╔╦╗╦╔═╗╔╗╔  &  ╦═╗╔═╗╦  ╦╦╔╦╗  ╦ ╦╔═╗╦  ╔═╗╔═╗╦═╗╔═╗
# ║  ║ ║║  ║  ║╣ ║   ║ ║║ ║║║║  &  ╠╦╝║╣ ╚╗╔╝║ ║   ╠═╣║╣ ║  ╠═╝║╣ ╠╦╝╚═╗
# ╚═╝╚═╝╩═╝╩═╝╚═╝╚═╝ ╩ ╩╚═╝╝╚╝  &  ╩╚═╚═╝ ╚╝ ╩ ╩   ╩ ╩╚═╝╩═╝╩  ╚═╝╩╚═╚═╝ REVIT HELPERS
# ==================================================
class WarningSwallower(IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        for fmsg in failuresAccessor.GetFailureMessages():
            if fmsg.GetSeverity() == FailureSeverity.Warning:
                failuresAccessor.DeleteWarning(fmsg)
        return FailureProcessingResult.Continue


def _get_wall_line_and_ends(wall):
    loc = wall.Location
    if not isinstance(loc, LocationCurve):
        return None, None, None
    curve = loc.Curve
    if not isinstance(curve, Line):
        return None, None, None
    p0 = curve.GetEndPoint(0)
    p1 = curve.GetEndPoint(1)
    if math.hypot(p1.X - p0.X, p1.Y - p0.Y) < 1e-4:
        return None, None, None
    return curve, p0, p1


def _get_wall_centerline_2d(wall, p0, p1):
    """
    Tính chính xác đường tim Wall Centerline 2D của tường bất kể Location Line đặt ở đâu.
    Trả về (wall_pt, dir_2d, wc0, wc1, total_w).
    """
    dx = p1.X - p0.X
    dy = p1.Y - p0.Y
    length_2d = math.hypot(dx, dy)
    dir_2d = (dx / length_2d, dy / length_2d)

    orient = wall.Orientation
    olen = math.hypot(orient.X, orient.Y)
    if olen > 1e-6:
        normal_2d = (orient.X / olen, orient.Y / olen)
    else:
        normal_2d = (-dir_2d[1], dir_2d[0])

    total_w = wall.Width if wall.Width > 1e-6 else 0.0
    ext_w = 0.0
    core_w = total_w
    dist_ext_to_core = total_w * 0.5

    try:
        cs = wall.WallType.GetCompoundStructure()
    except Exception:
        cs = None

    if cs is not None:
        try:
            layers = list(cs.GetLayers())
            if layers:
                cs_total = sum(layer.Width for layer in layers)
                if cs_total > 1e-6:
                    total_w = cs_total
                first_core = cs.GetFirstCoreLayerIndex()
                last_core = cs.GetLastCoreLayerIndex()
                if 0 <= first_core <= last_core < len(layers):
                    ext_w = sum(layers[i].Width for i in range(0, first_core))
                    core_w = sum(layers[i].Width for i in range(first_core, last_core + 1))
                    dist_ext_to_core = ext_w + core_w * 0.5
                else:
                    dist_ext_to_core = total_w * 0.5
        except Exception:
            pass

    wall_pt = None

    # Ưu tiên lấy mặt Finish Exterior thực tế từ geometry tường
    try:
        refs = HostObjectUtils.GetSideFaces(wall, ShellLayerType.Exterior)
    except Exception:
        refs = []

    for ref in refs:
        try:
            face = wall.GetGeometryObjectFromReference(ref)
        except Exception:
            face = None
        if not isinstance(face, PlanarFace):
            continue
        fn = face.FaceNormal
        if abs(fn.Z) > 1e-3:
            continue
        fn_len = math.hypot(fn.X, fn.Y)
        if fn_len < 1e-6:
            continue
        n_ext = (fn.X / fn_len, fn.Y / fn_len)
        if abs(_dot2(n_ext, normal_2d)) < 0.9:
            continue
        wall_pt = (
            face.Origin.X - n_ext[0] * (total_w * 0.5),
            face.Origin.Y - n_ext[1] * (total_w * 0.5),
        )
        break

    # Fallback: tính từ LocationCurve + WALL_KEY_REF_PARAM + Orientation
    if wall_pt is None:
        mid_x = 0.5 * (p0.X + p1.X)
        mid_y = 0.5 * (p0.Y + p1.Y)
        loc_line_val = 0
        try:
            param = wall.get_Parameter(BuiltInParameter.WALL_KEY_REF_PARAM)
            if param is not None:
                loc_line_val = param.AsInteger()
        except Exception:
            loc_line_val = 0

        if loc_line_val == 1:      # CoreCenterline
            x_loc = dist_ext_to_core
        elif loc_line_val == 2:    # FinishFaceExterior
            x_loc = 0.0
        elif loc_line_val == 3:    # FinishFaceInterior
            x_loc = total_w
        elif loc_line_val == 4:    # CoreExterior
            x_loc = ext_w
        elif loc_line_val == 5:    # CoreInterior
            x_loc = ext_w + core_w
        else:                      # 0: WallCenterline
            x_loc = total_w * 0.5

        wall_shift = x_loc - total_w * 0.5
        wall_pt = (
            mid_x + normal_2d[0] * wall_shift,
            mid_y + normal_2d[1] * wall_shift,
        )

    s0 = _dot2((p0.X - wall_pt[0], p0.Y - wall_pt[1]), dir_2d)
    s1 = _dot2((p1.X - wall_pt[0], p1.Y - wall_pt[1]), dir_2d)
    wc0 = (wall_pt[0] + dir_2d[0] * s0, wall_pt[1] + dir_2d[1] * s0)
    wc1 = (wall_pt[0] + dir_2d[0] * s1, wall_pt[1] + dir_2d[1] * s1)

    return wall_pt, dir_2d, wc0, wc1, total_w


def _build_wall_cache():
    """
    Thu thập tường thẳng trong View hiện hành:
    - wall_by_id: dict[id_val -> (Wall, p0_xyz, p1_xyz, pure_rec)]
    - pure_recs: list bản ghi hình học thuần Python (thread-safe cho overlay 60fps)
    """
    active_view = doc.ActiveView
    if active_view is not None:
        try:
            raw_walls = (
                FilteredElementCollector(doc, active_view.Id)
                .OfCategory(BuiltInCategory.OST_Walls)
                .WhereElementIsNotElementType()
                .ToElements()
            )
        except Exception:
            raw_walls = []
    else:
        raw_walls = (
            FilteredElementCollector(doc)
            .OfCategory(BuiltInCategory.OST_Walls)
            .WhereElementIsNotElementType()
            .ToElements()
        )

    wall_by_id = {}
    pure_recs = []

    for w in raw_walls:
        if not isinstance(w, Wall):
            continue
        try:
            wtype = w.WallType
            if wtype is None or wtype.Kind == WallKind.Curtain:
                continue
        except Exception:
            continue

        curve, p0, p1 = _get_wall_line_and_ends(w)
        if curve is None:
            continue

        bb = w.get_BoundingBox(None)
        if bb is None:
            continue

        try:
            wall_pt, dir_2d, wc0, wc1, total_w = _get_wall_centerline_2d(w, p0, p1)
        except Exception:
            continue

        wid = _eid_val(w.Id)
        w_len = _dist_2d(p0, p1)
        rec = (
            wid,
            (p0.X, p0.Y),
            w_len,
            dir_2d,
            wall_pt,
            wc0,
            wc1,
            total_w,
            bb.Min.Z,
            bb.Max.Z,
            p0.Z,
        )
        wall_by_id[wid] = (w, p0, p1, rec)
        pure_recs.append(rec)

    return wall_by_id, pure_recs


def _get_active_uiview():
    try:
        active_id = doc.ActiveView.Id
        for uv in uidoc.GetOpenUIViews():
            if uv.ViewId == active_id:
                return uv
    except Exception:
        pass
    return None


def _get_uiview_rect_tuple(uiview):
    if uiview is None:
        return None
    try:
        r = uiview.GetWindowRectangle()
        return (r.Left, r.Top, r.Right, r.Bottom)
    except Exception:
        return None


def _get_view_projection_pure(uiview, active_view):
    """
    Trả về tuple phép chiếu thuần Python (thread-safe):
    (rect_tuple, r_vec, u_vec, u0, du, v0, dv, vp_w, vp_h, px_per_ft)
    """
    if uiview is None or active_view is None:
        return None
    try:
        if isinstance(active_view, View3D) and active_view.IsPerspective:
            return None

        rect = uiview.GetWindowRectangle()
        corners = uiview.GetZoomCorners()
        if corners is None or len(corners) < 2:
            return None

        c0 = corners[0]
        c1 = corners[1]
        rd = active_view.RightDirection
        ud = active_view.UpDirection
        r_vec = (rd.X, rd.Y, rd.Z)
        u_vec = (ud.X, ud.Y, ud.Z)

        u0 = c0.X * r_vec[0] + c0.Y * r_vec[1] + c0.Z * r_vec[2]
        u1 = c1.X * r_vec[0] + c1.Y * r_vec[1] + c1.Z * r_vec[2]
        v0 = c0.X * u_vec[0] + c0.Y * u_vec[1] + c0.Z * u_vec[2]
        v1 = c1.X * u_vec[0] + c1.Y * u_vec[1] + c1.Z * u_vec[2]
        du = u1 - u0
        dv = v1 - v0
        if abs(du) < 1e-9 or abs(dv) < 1e-9:
            return None

        vp_w = float(rect.Right - rect.Left)
        vp_h = float(rect.Bottom - rect.Top)
        if vp_w <= 10.0 or vp_h <= 10.0:
            return None

        px_per_ft = abs(vp_w / du)
        rect_tuple = (rect.Left, rect.Top, rect.Right, rect.Bottom)
        return (rect_tuple, r_vec, u_vec, u0, du, v0, dv, vp_w, vp_h, px_per_ft)
    except Exception:
        return None


class WallSplitSelectionFilter(ISelectionFilter):
    def __init__(self, wall_by_id, pure_recs, min_seg, overlay):
        self._wall_by_id = wall_by_id
        self._pure_recs = pure_recs
        self._min_seg = min_seg
        self._overlay = overlay
        self._last_proj_sync = 0.0

    def _sync_projection_throttled(self):
        if self._overlay is None:
            return
        now = time.time()
        if (now - self._last_proj_sync) < 0.05:
            return
        self._last_proj_sync = now
        try:
            uiview = _get_active_uiview()
            proj = _get_view_projection_pure(uiview, doc.ActiveView)
            if proj is not None:
                self._overlay.update_projection(proj)
        except Exception:
            pass

    def AllowElement(self, elem):
        self._sync_projection_throttled()
        if not isinstance(elem, Wall):
            return False
        if _eid_val(elem.Id) in self._wall_by_id:
            return True
        try:
            wtype = elem.WallType
            if wtype is None or wtype.Kind == WallKind.Curtain:
                return False
        except Exception:
            return False
        loc = elem.Location
        if not isinstance(loc, LocationCurve):
            return False
        return isinstance(loc.Curve, Line)

    def AllowReference(self, reference, position):
        if self._overlay is not None and reference is not None and position is not None:
            try:
                self._last_proj_sync = time.time()
                uiview = _get_active_uiview()
                proj = _get_view_projection_pure(uiview, doc.ActiveView)
                if proj is not None:
                    ref_preview = None
                    entry = self._wall_by_id.get(_eid_val(reference.ElementId))
                    if entry is not None:
                        rec = entry[3]
                        _, _, _, w_dir, w_pt, _, _, w_width, _, _, z_val = rec
                        split_loc, _, cut_wc, perp_ids = _find_nearest_perp_pure(
                            rec, (position.X, position.Y), self._pure_recs, self._min_seg
                        )
                        snapped = (split_loc is not None and bool(perp_ids))
                        if snapped and cut_wc is not None:
                            cx, cy = cut_wc
                        else:
                            s_cur = (
                                (position.X - w_pt[0]) * w_dir[0]
                                + (position.Y - w_pt[1]) * w_dir[1]
                            )
                            cx = w_pt[0] + w_dir[0] * s_cur
                            cy = w_pt[1] + w_dir[1] * s_cur

                        overhang_ft = PREVIEW_OVERHANG_PX / max(proj[9], 1e-6)
                        half_cut = 0.5 * w_width + overhang_ft
                        n_2d = (-w_dir[1], w_dir[0])
                        s_a = _project_pt3_pure(
                            cx - n_2d[0] * half_cut, cy - n_2d[1] * half_cut, z_val, proj
                        )
                        s_b = _project_pt3_pure(
                            cx + n_2d[0] * half_cut, cy + n_2d[1] * half_cut, z_val, proj
                        )
                        s_c = _project_pt3_pure(cx, cy, z_val, proj)
                        cpos = WinFormsCursor.Position
                        ref_preview = (
                            s_a[0], s_a[1],
                            s_b[0], s_b[1],
                            s_c[0], s_c[1],
                            snapped,
                            cpos.X, cpos.Y,
                        )
                    self._overlay.update_projection(proj, ref_preview)
            except Exception:
                pass
        return True


def _get_wall_insert_ids(wall):
    try:
        ids = wall.FindInserts(True, True, True, True)
        return [eid for eid in ids if eid is not None and eid != ElementId.InvalidElementId]
    except Exception:
        return []


def _get_element_center_2d(elem):
    loc = getattr(elem, "Location", None)
    if isinstance(loc, LocationPoint) and loc.Point is not None:
        return (loc.Point.X, loc.Point.Y)
    if isinstance(loc, LocationCurve) and loc.Curve is not None:
        try:
            mid = loc.Curve.Evaluate(0.5, True)
            return (mid.X, mid.Y)
        except Exception:
            pass
    bb = elem.get_BoundingBox(None)
    if bb is not None:
        return (0.5 * (bb.Min.X + bb.Max.X), 0.5 * (bb.Min.Y + bb.Max.Y))
    return None


def _cleanup_split_inserts(wall_1, wall_2, orig_inserts, p0, w_dir, s_split):
    """Giữ đúng cửa/lỗ mở thuộc từng đoạn tường sau khi copy để tách tường."""
    if not orig_inserts:
        return

    copy_inserts = _get_wall_insert_ids(wall_2)
    if len(copy_inserts) != len(orig_inserts):
        return

    to_delete = []

    for eid in orig_inserts:
        ins = doc.GetElement(eid)
        if ins is None or not ins.IsValidObject:
            continue
        pt = _get_element_center_2d(ins)
        if pt is None:
            continue
        s_val = (pt[0] - p0.X) * w_dir[0] + (pt[1] - p0.Y) * w_dir[1]
        if s_val > s_split:
            to_delete.append(eid)

    for eid in copy_inserts:
        ins = doc.GetElement(eid)
        if ins is None or not ins.IsValidObject:
            continue
        pt = _get_element_center_2d(ins)
        if pt is None:
            continue
        s_val = (pt[0] - p0.X) * w_dir[0] + (pt[1] - p0.Y) * w_dir[1]
        if s_val <= s_split:
            to_delete.append(eid)

    for eid in to_delete:
        try:
            doc.Delete(eid)
        except Exception:
            pass


def _split_and_join_wall(clicked_wall, p0, p1, split_pt, s_split, target_perp_walls):
    if clicked_wall.GroupId is not None and clicked_wall.GroupId != ElementId.InvalidElementId:
        forms.alert(
            u"Không thể Split tường đang nằm trong Group.",
            title=__title__
        )
        return False

    orig_pinned = bool(clicked_wall.Pinned)
    try:
        orig_allow_0 = bool(WallUtils.IsWallJoinAllowedAtEnd(clicked_wall, 0))
    except Exception:
        orig_allow_0 = True
    try:
        orig_allow_1 = bool(WallUtils.IsWallJoinAllowedAtEnd(clicked_wall, 1))
    except Exception:
        orig_allow_1 = True

    orig_inserts = _get_wall_insert_ids(clicked_wall)

    dx = p1.X - p0.X
    dy = p1.Y - p0.Y
    wall_len = math.hypot(dx, dy)
    w_dir = (dx / wall_len, dy / wall_len)

    wall_2 = None

    with TransactionGroup(doc, __title__) as tg:
        tg.Start()
        try:
            # --- Transaction 1: Split tường & đưa 2 đầu mới về đường tim tường vuông góc + Allow Join ---
            with Transaction(doc, u"{} - Split & Extend".format(__title__)) as t1:
                t1.Start()
                opts1 = t1.GetFailureHandlingOptions()
                opts1.SetFailuresPreprocessor(WarningSwallower())
                t1.SetFailureHandlingOptions(opts1)

                if clicked_wall.Pinned:
                    clicked_wall.Pinned = False

                copied_ids = ElementTransformUtils.CopyElement(doc, clicked_wall.Id, XYZ.Zero)
                for cid in copied_ids:
                    el = doc.GetElement(cid)
                    if isinstance(el, Wall):
                        wall_2 = el
                        break

                if wall_2 is None:
                    t1.RollBack()
                    tg.RollBack()
                    return False

                if wall_2.Pinned:
                    wall_2.Pinned = False

                # Tạm tắt Allow Join tại các đầu sắp dịch chuyển để tránh auto-join sai trước khi tách
                try:
                    WallUtils.DisallowWallJoinAtEnd(clicked_wall, 1)
                except Exception:
                    pass
                try:
                    WallUtils.DisallowWallJoinAtEnd(wall_2, 0)
                except Exception:
                    pass
                try:
                    WallUtils.DisallowWallJoinAtEnd(wall_2, 1)
                except Exception:
                    pass

                _cleanup_split_inserts(clicked_wall, wall_2, orig_inserts, p0, w_dir, s_split)

                # Gán 2 đoạn tường mới tại đúng đường tim (Centerline) của tường vuông góc
                clicked_wall.Location.Curve = Line.CreateBound(p0, split_pt)
                wall_2.Location.Curve = Line.CreateBound(split_pt, p1)

                # Giữ nguyên trạng thái Allow/Disallow Join ở 2 đầu ngoài cùng ban đầu
                try:
                    if orig_allow_0:
                        WallUtils.AllowWallJoinAtEnd(clicked_wall, 0)
                    else:
                        WallUtils.DisallowWallJoinAtEnd(clicked_wall, 0)
                except Exception:
                    pass
                try:
                    if orig_allow_1:
                        WallUtils.AllowWallJoinAtEnd(wall_2, 1)
                    else:
                        WallUtils.DisallowWallJoinAtEnd(wall_2, 1)
                except Exception:
                    pass

                doc.Regenerate()

                # Bật Allow Join cho cả 2 đầu mút mới tại vết cắt
                try:
                    WallUtils.AllowWallJoinAtEnd(clicked_wall, 1)
                except Exception:
                    pass
                try:
                    WallUtils.AllowWallJoinAtEnd(wall_2, 0)
                except Exception:
                    pass

                doc.Regenerate()
                t1.Commit()

            # --- Transaction 2: Join Geometry giữa 2 đoạn tường mới và tường vuông góc ---
            with Transaction(doc, u"{} - Join Geometry".format(__title__)) as t2:
                t2.Start()
                opts2 = t2.GetFailureHandlingOptions()
                opts2.SetFailuresPreprocessor(WarningSwallower())
                t2.SetFailureHandlingOptions(opts2)

                for seg_wall in (clicked_wall, wall_2):
                    if seg_wall is None or not seg_wall.IsValidObject:
                        continue
                    for perp_wall in target_perp_walls:
                        if perp_wall is None or not perp_wall.IsValidObject:
                            continue
                        try:
                            if not JoinGeometryUtils.AreElementsJoined(doc, seg_wall, perp_wall):
                                JoinGeometryUtils.JoinGeometry(doc, seg_wall, perp_wall)
                        except Exception:
                            pass

                doc.Regenerate()

                if orig_pinned:
                    try:
                        clicked_wall.Pinned = True
                    except Exception:
                        pass
                    try:
                        wall_2.Pinned = True
                    except Exception:
                        pass

                t2.Commit()

            tg.Assimilate()
        except Exception as ex:
            tg.RollBack()
            forms.alert(u"Lỗi khi Split tường: {}".format(ex), title=__title__)
            return False

    uidoc.RefreshActiveView()
    return True


def _process_picked_wall(picked_ref, wall_by_id, pure_recs, min_seg):
    if picked_ref is None:
        return

    wall = doc.GetElement(picked_ref.ElementId)
    click_pt = picked_ref.GlobalPoint
    if not isinstance(wall, Wall) or click_pt is None:
        return

    wid = _eid_val(wall.Id)
    entry = wall_by_id.get(wid)
    if entry is not None:
        _, p0, p1, rec = entry
    else:
        wall_line, p0, p1 = _get_wall_line_and_ends(wall)
        if wall_line is None:
            forms.alert(
                u"Chỉ hỗ trợ tường thẳng có LocationCurve.",
                title=__title__
            )
            return
        bb = wall.get_BoundingBox(None)
        if bb is None:
            return
        wall_pt, dir_2d, wc0, wc1, total_w = _get_wall_centerline_2d(wall, p0, p1)
        rec = (
            wid,
            (p0.X, p0.Y),
            _dist_2d(p0, p1),
            dir_2d,
            wall_pt,
            wc0,
            wc1,
            total_w,
            bb.Min.Z,
            bb.Max.Z,
            p0.Z,
        )

    split_loc, s_split, _, perp_ids = _find_nearest_perp_pure(
        rec, (click_pt.X, click_pt.Y), pure_recs, min_seg
    )
    if split_loc is None or not perp_ids:
        forms.alert(
            u"Không tìm thấy tường vuông góc nào giao với tường vừa chọn.",
            title=__title__
        )
        return

    target_perp_walls = [
        wall_by_id[pid][0] for pid in perp_ids if pid in wall_by_id
    ]
    if not target_perp_walls:
        return

    split_pt = XYZ(split_loc[0], split_loc[1], p0.Z)
    _split_and_join_wall(wall, p0, p1, split_pt, s_split, target_perp_walls)


# ╦ ╦╔╗╔ ╦╔═╗╦╔╗╔
# ║ ║║║║ ║║ ║║║║║
# ╚═╝╝╚╝╚╝╚═╝╩╝╚╝ MAIN
# ==================================================
def main():
    if doc is None or doc.ActiveView is None:
        return

    min_seg = max(MIN_SEG_LEN_FT, doc.Application.ShortCurveTolerance * 2.0)
    overlay = SplitPreviewOverlay(min_seg)
    overlay.start()

    try:
        while True:
            wall_by_id, pure_recs = _build_wall_cache()
            uiview = _get_active_uiview()
            proj = _get_view_projection_pure(uiview, doc.ActiveView)
            rect_tuple = proj[0] if proj is not None else _get_uiview_rect_tuple(uiview)
            overlay.update_scene(proj, rect_tuple, pure_recs)
            overlay.resume()

            wall_filter = WallSplitSelectionFilter(
                wall_by_id, pure_recs, min_seg, overlay
            )

            try:
                picked_ref = selection.PickObject(
                    ObjectType.PointOnElement,
                    wall_filter,
                    u"Click lên tường cần Split gần tường vuông góc (nhấn ESC để thoát)."
                )
            except OperationCanceledException:
                break
            except Exception:
                break

            overlay.pause()
            _process_picked_wall(picked_ref, wall_by_id, pure_recs, min_seg)
    finally:
        overlay.stop()


if __name__ == "__main__":
    main()
