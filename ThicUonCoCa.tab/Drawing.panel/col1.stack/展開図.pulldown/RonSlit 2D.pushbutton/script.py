# -*- coding: utf-8 -*-
__title__ = "RonSlit\n2D"
__doc__ = (
    u"Quét chọn các View (Viewport) trên Sheet và tự động đặt / cập nhật family "
    u"Detail Item chứa tên 'スリット目地' vào viền ngoài khung cửa đi, cửa sổ, "
    u"khung mép ngoài cùng Mullion của Curtain Wall và Lock theo khung (Revit 2024.3.6)."
)

import os
import sys

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Windows import Visibility
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Markup import XamlReader
from Autodesk.Revit.DB import (
    Transaction,
    View,
    Viewport,
    ViewSheet,
    ViewType,
)
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ISelectionFilter
from pyrevit import EXEC_PARAMS, forms, revit, script

from inspect_ronslit import export_sample_sheet_report
from ronslit_engine import (
    TARGET_FAMILY_KEYWORD,
    WarningSwallower,
    choose_default_slit_symbol,
    eid_int,
    find_slit_detail_symbols,
    get_el_name,
    get_family_name,
    sync_view_ronslit,
    to_unicode,
)

doc = revit.doc
uidoc = revit.uidoc

TOOL_TITLE = u"RonSlit 2D"
DEFAULT_BOTTOM_MODE = u"fixed"   # "fixed" (nhập mm từ Level) hoặc "sweep" (tự động theo Wall: Sweep)
DEFAULT_OFFSET_MM = 60.0

_DIALOG_XAML = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="RonSlit 2D"
        Width="540" SizeToContent="Height"
        WindowStartupLocation="CenterScreen"
        ResizeMode="NoResize"
        Background="#FFFDFEFE"
        FontFamily="Segoe UI">
    <Border Padding="18,16,18,16">
        <StackPanel>
            <TextBlock x:Name="TxtHeader"
                       Text="Cấu hình điểm dưới RonSlit 2D"
                       FontSize="15" FontWeight="SemiBold"
                       Foreground="#FF1B6E5E" Margin="0,0,0,4"/>
            <TextBlock x:Name="TxtSubHeader"
                       Text="Chọn khoảng cách điểm dưới RonSlit so với Level trong từng View:"
                       FontSize="12" Foreground="#FF555555"
                       TextWrapping="Wrap" Margin="0,0,0,12"/>

            <Border BorderBrush="#FFE5D5DF" BorderThickness="1" CornerRadius="6"
                    Background="#FFFCF6F9" Padding="12,10,12,10" Margin="0,0,0,10">
                <StackPanel>
                    <RadioButton x:Name="RbFixed"
                                 Content="Cách Level trong View một khoảng cố định (mm):"
                                 FontSize="12.5" FontWeight="SemiBold"
                                 Foreground="#FF222222" GroupName="BottomMode"
                                 Margin="0,0,0,8"/>

                    <Grid Margin="20,0,0,2">
                        <Grid.ColumnDefinitions>
                            <ColumnDefinition Width="*"/>
                            <ColumnDefinition Width="Auto"/>
                        </Grid.ColumnDefinitions>
                        <TextBox x:Name="TxtOffsetMm" Grid.Column="0"
                                 Height="30" Padding="8,4,8,4"
                                 FontSize="13.5" FontWeight="SemiBold"
                                 VerticalContentAlignment="Center"
                                 BorderBrush="#FFE11D74" BorderThickness="1.2"/>
                        <TextBlock Grid.Column="1" Text="mm"
                                   FontSize="13" FontWeight="SemiBold"
                                   Foreground="#FF666666"
                                   VerticalAlignment="Center" Margin="8,0,4,0"/>
                    </Grid>
                </StackPanel>
            </Border>

            <Border BorderBrush="#FFDCEAE6" BorderThickness="1" CornerRadius="6"
                    Background="#FFF6FCFA" Padding="12,10,12,10" Margin="0,0,0,8">
                <StackPanel>
                    <RadioButton x:Name="RbSweep"
                                 Content="Tự động theo mép trên Wall: Sweep (巾木)"
                                 FontSize="12.5" FontWeight="SemiBold"
                                 Foreground="#FF222222" GroupName="BottomMode"/>
                    <TextBlock Text="Tự dò độ cao Wall: Sweep tại từng cạnh cửa (mặc định 0 mm nếu không có Sweep)."
                               FontSize="11" Foreground="#FF666666"
                               TextWrapping="Wrap" Margin="20,4,0,0"/>
                </StackPanel>
            </Border>

            <TextBlock x:Name="TxtError" Text="" Foreground="#FFC61C5E"
                       FontSize="11.5" Margin="2,0,2,8" Visibility="Collapsed"/>

            <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,4,0,0">
                <Button x:Name="BtnCancel" Content="Hủy" Width="84" Height="30"
                        Margin="0,0,8,0" IsCancel="True"
                        Background="#FFF3F4F6" BorderBrush="#FFD1D5DB" Foreground="#FF333333"
                        FontSize="12.5" Cursor="Hand"/>
                <Button x:Name="BtnOk" Content="Thực hiện" Width="106" Height="30"
                        IsDefault="True"
                        Background="#FFE11D74" BorderBrush="#FFB80D57" Foreground="#FFFFFFFF"
                        FontSize="12.5" FontWeight="SemiBold" Cursor="Hand"/>
            </StackPanel>
        </StackPanel>
    </Border>
</Window>
"""


class ViewportSelectionFilter(ISelectionFilter):
    def AllowElement(self, elem):
        return isinstance(elem, Viewport)

    def AllowReference(self, reference, position):
        return False


def is_supported_target_view(view):
    if view is None or not isinstance(view, View):
        return False
    if view.IsTemplate:
        return False
    return view.ViewType in (ViewType.Elevation, ViewType.Section)


def extract_views_from_elements(elements):
    views = []
    seen = set()
    for el in elements:
        if el is None:
            continue
        target_view = None
        if isinstance(el, Viewport):
            target_view = doc.GetElement(el.ViewId)
        elif isinstance(el, View):
            target_view = el

        if is_supported_target_view(target_view):
            vid = eid_int(target_view.Id)
            if vid not in seen:
                seen.add(vid)
                views.append(target_view)
    return views


def get_target_views():
    # 1. Ưu tiên các Viewport / View đã chọn sẵn trước khi bấm tool
    pre_sel_ids = list(uidoc.Selection.GetElementIds())
    if pre_sel_ids:
        pre_elems = [doc.GetElement(eid) for eid in pre_sel_ids]
        pre_views = extract_views_from_elements(pre_elems)
        if pre_views:
            return pre_views

    active_view = doc.ActiveView

    # 2. Nếu đang mở Sheet -> quét chọn các Viewport trên Sheet
    if isinstance(active_view, ViewSheet):
        vp_ids = list(active_view.GetAllViewports())
        if not vp_ids:
            forms.alert(
                u"Sheet hiện tại không có View (Viewport) nào.",
                title=TOOL_TITLE,
            )
            return []

        try:
            picked = uidoc.Selection.PickElementsByRectangle(
                ViewportSelectionFilter(),
                u"Quét chọn các View trên Sheet cần đặt / cập nhật RonSlit 2D (ESC để hủy)",
            )
        except OperationCanceledException:
            return []
        except Exception as ex:
            forms.alert(
                u"Không thể quét chọn View trên Sheet:\n{}".format(to_unicode(ex)),
                title=TOOL_TITLE,
            )
            return []

        views = extract_views_from_elements(picked)
        if not views:
            forms.alert(
                u"Không có View mặt đứng / mặt cắt (Elevation / Section) hợp lệ nào trong vùng quét.",
                title=TOOL_TITLE,
            )
        return views

    # 3. Nếu đang mở trực tiếp Elevation / Section -> chạy thẳng trên View hiện hành
    if is_supported_target_view(active_view):
        return [active_view]

    forms.alert(
        u"Vui lòng mở một Sheet để quét chọn các View (hoặc mở trực tiếp View mặt đứng / mặt cắt).",
        title=TOOL_TITLE,
    )
    return []


def select_slit_symbol():
    symbols = find_slit_detail_symbols(doc)
    if not symbols:
        forms.alert(
            u"Không tìm thấy family Detail Item nào có tên chứa '{}'.\n"
            u"Vui lòng load family '{}' vào dự án trước khi chạy tool.".format(
                TARGET_FAMILY_KEYWORD, TARGET_FAMILY_KEYWORD
            ),
            title=TOOL_TITLE,
        )
        return None

    default_sym = choose_default_slit_symbol(symbols)
    if default_sym is not None:
        return default_sym

    choice_map = {}
    for sym in symbols:
        label = u"{} : {}".format(get_family_name(sym), get_el_name(sym))
        if label in choice_map:
            label = u"{} (Id: {})".format(label, eid_int(sym.Id))
        choice_map[label] = sym

    picked_label = forms.SelectFromList.show(
        sorted(choice_map.keys()),
        title=u"Chọn Type family {} để đặt".format(TARGET_FAMILY_KEYWORD),
        multiselect=False,
    )
    if not picked_label:
        return None
    return choice_map.get(picked_label)


def _format_num_str(val):
    try:
        f = float(val)
        if abs(f - round(f)) < 1e-6:
            return u"{}".format(int(round(f)))
        return u"{:.1f}".format(f)
    except Exception:
        return u"60"


def ask_bottom_offset_option(view_count):
    """
    Hiển thị hộp thoại nhập khoảng cách điểm dưới RonSlit so với Level trong từng View (mm)
    hoặc chọn tự động theo mép trên Wall: Sweep.
    Trả về (confirmed, bottom_offset_mm_or_None).
    """
    cfg = script.get_config()
    saved_mode = to_unicode(getattr(cfg, "bottom_mode", DEFAULT_BOTTOM_MODE)).strip().lower()
    if saved_mode not in (u"fixed", u"sweep"):
        saved_mode = DEFAULT_BOTTOM_MODE
    try:
        saved_offset = float(getattr(cfg, "bottom_offset_mm", DEFAULT_OFFSET_MM))
    except Exception:
        saved_offset = DEFAULT_OFFSET_MM

    win = XamlReader.Parse(_DIALOG_XAML)
    try:
        WindowInteropHelper(win).Owner = uidoc.Application.MainWindowHandle
    except Exception:
        pass
    txt_sub = win.FindName("TxtSubHeader")
    rb_fixed = win.FindName("RbFixed")
    rb_sweep = win.FindName("RbSweep")
    txt_offset = win.FindName("TxtOffsetMm")
    txt_error = win.FindName("TxtError")
    btn_ok = win.FindName("BtnOk")
    btn_cancel = win.FindName("BtnCancel")

    if view_count == 1:
        txt_sub.Text = u"Đã chọn 1 View — Chọn vị trí điểm dưới RonSlit so với Level trong View:"
    else:
        txt_sub.Text = u"Đã chọn {} View — Chọn vị trí điểm dưới RonSlit so với Level trong từng View:".format(
            view_count
        )

    txt_offset.Text = _format_num_str(saved_offset)
    if saved_mode == u"sweep":
        rb_sweep.IsChecked = True
    else:
        rb_fixed.IsChecked = True

    state = {"confirmed": False, "offset_mm": None, "mode": saved_mode}

    def _sync_enabled(sender=None, args=None):
        is_fixed = bool(rb_fixed.IsChecked)
        txt_offset.IsEnabled = is_fixed
        if is_fixed:
            txt_offset.Focus()
            txt_offset.SelectAll()

    rb_fixed.Checked += _sync_enabled
    rb_sweep.Checked += _sync_enabled

    def _on_ok(sender, args):
        if bool(rb_sweep.IsChecked):
            state["confirmed"] = True
            state["mode"] = u"sweep"
            state["offset_mm"] = None
            win.DialogResult = True
            win.Close()
            return

        raw = to_unicode(txt_offset.Text).strip().replace(u",", u".")
        try:
            val_mm = float(raw)
        except Exception:
            txt_error.Text = u"Vui lòng nhập số hợp lệ (ví dụ: 0, 60, 100, 150...)."
            txt_error.Visibility = Visibility.Visible
            txt_offset.Focus()
            txt_offset.SelectAll()
            return

        state["confirmed"] = True
        state["mode"] = u"fixed"
        state["offset_mm"] = val_mm
        win.DialogResult = True
        win.Close()

    def _on_cancel(sender, args):
        win.DialogResult = False
        win.Close()

    btn_ok.Click += _on_ok
    btn_cancel.Click += _on_cancel

    def _on_loaded(sender, args):
        _sync_enabled()

    win.Loaded += _on_loaded

    res = win.ShowDialog()
    if not res or not state["confirmed"]:
        return False, None

    try:
        cfg.bottom_mode = state["mode"]
        if state["offset_mm"] is not None:
            cfg.bottom_offset_mm = float(state["offset_mm"])
        script.save_config()
    except Exception:
        pass

    return True, state["offset_mm"]


def main():
    # Shift + Click -> Xuất file JSON tạm phân tích Sheet mẫu A17-3 展開図 Copy 1 Copy 1
    if EXEC_PARAMS.config_mode:
        out_path = os.path.join(_THIS_DIR, "_ronslit_inspect_sample.json")
        try:
            saved_path, data = export_sample_sheet_report(doc, out_path)
            if not data.get("sheet_found"):
                forms.alert(
                    u"Không tìm thấy Sheet 'A17-3 展開図 Copy 1 Copy 1'.\n"
                    u"Đã lưu danh sách Sheet A17 tại:\n{}".format(to_unicode(saved_path)),
                    title=TOOL_TITLE,
                )
            else:
                forms.alert(
                    u"Đã xuất dữ liệu mẫu Sheet '{} - {}' ({} View) ra file tạm:\n{}\n\n"
                    u"Hãy quay lại chat báo mình đọc file này để chỉnh code chuẩn 100% nhé!".format(
                        data.get("sheet_number", u""),
                        data.get("sheet_name", u""),
                        len(data.get("views", [])),
                        to_unicode(saved_path),
                    ),
                    title=TOOL_TITLE,
                )
        except Exception as ex:
            forms.alert(
                u"Lỗi khi xuất dữ liệu mẫu:\n{}".format(to_unicode(ex)),
                title=TOOL_TITLE,
            )
        return

    target_views = get_target_views()
    if not target_views:
        return

    symbol = select_slit_symbol()
    if symbol is None:
        return

    confirmed, bottom_offset_mm = ask_bottom_offset_option(len(target_views))
    if not confirmed:
        return

    per_view_stats = []
    t = Transaction(doc, "RonSlit 2D")
    try:
        t.Start()
        fail_opts = t.GetFailureHandlingOptions()
        fail_opts.SetFailuresPreprocessor(WarningSwallower())
        t.SetFailureHandlingOptions(fail_opts)

        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()

        for view in target_views:
            st = sync_view_ronslit(doc, view, symbol, bottom_offset_mm=bottom_offset_mm)
            per_view_stats.append(st)

        t.Commit()
    except Exception as ex:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        forms.alert(
            u"Đã xảy ra lỗi khi chạy RonSlit 2D:\n{}".format(to_unicode(ex)),
            title=TOOL_TITLE,
        )
        return
    finally:
        t.Dispose()

    total_created = sum(s["created"] for s in per_view_stats)
    total_updated = sum(s["updated"] for s in per_view_stats)
    total_unchanged = sum(s["unchanged"] for s in per_view_stats)
    total_deleted = sum(s["deleted"] for s in per_view_stats)
    total_locked = sum(s["locked"] for s in per_view_stats)
    total_lock_failed = sum(s["lock_failed"] for s in per_view_stats)
    total_openings = sum(s["openings"] for s in per_view_stats)
    total_excluded = sum(s["excluded"] for s in per_view_stats)

    if bottom_offset_mm is None:
        bottom_desc = u"Tự động theo mép trên Wall: Sweep (巾木)"
    else:
        sign_str = u"+" if bottom_offset_mm >= 0 else u""
        bottom_desc = u"Cách Level trong View {}{} mm".format(sign_str, _format_num_str(bottom_offset_mm))

    lines = [
        u"Đã xử lý {} View — {} cửa hợp lệ (bỏ qua {} cửa トイレブース/パーティション).".format(
            len(per_view_stats), total_openings, total_excluded
        ),
        u"- Đáy RonSlit: {}".format(bottom_desc),
        u"- Đặt mới: {}   |   Cập nhật: {}   |   Giữ nguyên: {}   |   Đã xóa: {}".format(
            total_created, total_updated, total_unchanged, total_deleted
        ),
        u"- Trạng thái Lock với khung cửa: {}/{} đã khóa.".format(
            total_locked, total_locked + total_lock_failed
        ),
    ]

    if per_view_stats:
        lines.append(u"")
        lines.append(u"Chi tiết theo View:")
        max_show = 15
        for s in per_view_stats[:max_show]:
            lvl_label = s.get("level_name") or u"Z={}mm".format(_format_num_str(s.get("level_z_mm", 0.0)))
            lines.append(
                u"- {} [{}]: +{} mới, ~{} sửa, ={} giữ, -{} xóa (cửa: {})".format(
                    s["view_name"],
                    lvl_label,
                    s["created"],
                    s["updated"],
                    s["unchanged"],
                    s["deleted"],
                    s["openings"],
                )
            )
        if len(per_view_stats) > max_show:
            lines.append(u"... và {} View khác.".format(len(per_view_stats) - max_show))

    forms.alert(u"\n".join(lines), title=TOOL_TITLE)


if __name__ == "__main__":
    main()
