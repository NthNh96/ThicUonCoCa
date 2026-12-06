# -*- coding: utf-8 -*-
import clr

clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System")

from System.Collections.ObjectModel import ObservableCollection
from System.ComponentModel import INotifyPropertyChanged, PropertyChangedEventArgs
from System.Runtime.InteropServices import Marshal
from System.Windows import (
    MessageBox,
    MessageBoxButton,
    MessageBoxImage,
    RoutedEventHandler
)
from System.Windows.Controls import Button
from System.Windows.Markup import XamlReader
from System.Windows.Media import VisualTreeHelper

from Autodesk.Revit.DB import (
    ViewSchedule,
    FilteredElementCollector,
    Transaction,
    StorageType,
    SectionType
)
from pyrevit import revit

doc = revit.doc

PARAM_1_NAME = u"有効採光面積計算"
PARAM_2_NAME = u"有効換気面積計算"
PARAM_3_NAME = u"有効排煙面積計算"
ROOM_NAME_PARAM = u"面積 エリア 室名"

XAML_UI = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="pyRevit - Nhập Dữ Liệu Excel Vào Schedule"
        Height="660" Width="1180"
        WindowStartupLocation="CenterScreen"
        Background="#F4F6F9">
    <Window.Resources>
        <Style TargetType="Button" x:Key="PickButtonStyle">
            <Setter Property="Background" Value="#E6E9EF"/>
            <Setter Property="Foreground" Value="#1E293B"/>
            <Setter Property="BorderBrush" Value="#CBD5E1"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Padding" Value="6,3"/>
            <Setter Property="Margin" Value="0,0,0,4"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
            <Setter Property="FontSize" Value="11"/>
        </Style>
    </Window.Resources>

    <Grid Margin="12">
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <Border Grid.Row="0" Background="White" CornerRadius="6" Padding="10" Margin="0,0,0,10" BorderBrush="#CBD5E1" BorderThickness="1">
            <DockPanel LastChildFill="True">
                <TextBlock x:Name="txtScheduleInfo" VerticalAlignment="Center" FontSize="12" Foreground="#334155" FontWeight="SemiBold"/>
                <TextBlock DockPanel.Dock="Right" VerticalAlignment="Center" FontSize="11" Foreground="#64748B"
                           Text=" Có thể bỏ trống hoặc sửa trực tiếp từng ô"/>
            </DockPanel>
        </Border>

        <Border Grid.Row="1" Background="White" CornerRadius="6" BorderBrush="#CBD5E1" BorderThickness="1" Padding="4">
            <DataGrid x:Name="dgRows"
                      AutoGenerateColumns="False"
                      CanUserAddRows="False"
                      CanUserDeleteRows="False"
                      HeadersVisibility="Column"
                      GridLinesVisibility="All"
                      HorizontalGridLinesBrush="#CBD5E1"
                      VerticalGridLinesBrush="#CBD5E1"
                      Background="White"
                      ScrollViewer.VerticalScrollBarVisibility="Auto">
                <DataGrid.ColumnHeaderStyle>
                    <Style TargetType="DataGridColumnHeader">
                        <Setter Property="Background" Value="#E2E8F0"/>
                        <Setter Property="Foreground" Value="#0F172A"/>
                        <Setter Property="FontWeight" Value="Bold"/>
                        <Setter Property="FontSize" Value="12"/>
                        <Setter Property="Padding" Value="8,6"/>
                        <Setter Property="BorderBrush" Value="#94A3B8"/>
                        <Setter Property="BorderThickness" Value="0,0,1,1"/>
                        <Setter Property="HorizontalContentAlignment" Value="Center"/>
                    </Style>
                </DataGrid.ColumnHeaderStyle>

                <DataGrid.Columns>
                    <DataGridTextColumn Header="Tên phòng" Binding="{Binding RoomName}" Width="120" IsReadOnly="True">
                        <DataGridTextColumn.ElementStyle>
                            <Style TargetType="TextBlock">
                                <Setter Property="Padding" Value="8,6"/>
                                <Setter Property="VerticalAlignment" Value="Center"/>
                                <Setter Property="FontSize" Value="12"/>
                                <Setter Property="FontWeight" Value="SemiBold"/>
                                <Setter Property="TextWrapping" Value="Wrap"/>
                            </Style>
                        </DataGridTextColumn.ElementStyle>
                    </DataGridTextColumn>

                    <DataGridTemplateColumn Width="*">
                        <DataGridTemplateColumn.Header>
                            <TextBlock Text="有効採光面積計算" TextWrapping="Wrap" TextAlignment="Center"/>
                        </DataGridTemplateColumn.Header>
                        <DataGridTemplateColumn.CellTemplate>
                            <DataTemplate>
                                <Grid Margin="3">
                                    <Grid.RowDefinitions>
                                        <RowDefinition Height="Auto"/>
                                        <RowDefinition Height="*"/>
                                    </Grid.RowDefinitions>
                                    <Button Grid.Row="0" Content="Chọn..."
                                            Style="{StaticResource PickButtonStyle}"
                                            HorizontalAlignment="Left"
                                            Tag="{Binding}"
                                            Uid="param1"/>
                                    <TextBox Grid.Row="1"
                                             Text="{Binding Param1Text, UpdateSourceTrigger=PropertyChanged}"
                                             AcceptsReturn="True"
                                             TextWrapping="Wrap"
                                             MinHeight="72"
                                             Padding="6,4"
                                             FontSize="11"
                                             FontFamily="Consolas"
                                             BorderBrush="#CBD5E1"
                                             BorderThickness="1"
                                             VerticalContentAlignment="Top"/>
                                </Grid>
                            </DataTemplate>
                        </DataGridTemplateColumn.CellTemplate>
                    </DataGridTemplateColumn>

                    <DataGridTemplateColumn Width="*">
                        <DataGridTemplateColumn.Header>
                            <TextBlock Text="有効換気面積計算" TextWrapping="Wrap" TextAlignment="Center"/>
                        </DataGridTemplateColumn.Header>
                        <DataGridTemplateColumn.CellTemplate>
                            <DataTemplate>
                                <Grid Margin="3">
                                    <Grid.RowDefinitions>
                                        <RowDefinition Height="Auto"/>
                                        <RowDefinition Height="*"/>
                                    </Grid.RowDefinitions>
                                    <Button Grid.Row="0" Content="Chọn..."
                                            Style="{StaticResource PickButtonStyle}"
                                            HorizontalAlignment="Left"
                                            Tag="{Binding}"
                                            Uid="param2"/>
                                    <TextBox Grid.Row="1"
                                             Text="{Binding Param2Text, UpdateSourceTrigger=PropertyChanged}"
                                             AcceptsReturn="True"
                                             TextWrapping="Wrap"
                                             MinHeight="72"
                                             Padding="6,4"
                                             FontSize="11"
                                             FontFamily="Consolas"
                                             BorderBrush="#CBD5E1"
                                             BorderThickness="1"
                                             VerticalContentAlignment="Top"/>
                                </Grid>
                            </DataTemplate>
                        </DataGridTemplateColumn.CellTemplate>
                    </DataGridTemplateColumn>

                    <DataGridTemplateColumn Width="*">
                        <DataGridTemplateColumn.Header>
                            <TextBlock Text="有効排煙面積計算" TextWrapping="Wrap" TextAlignment="Center"/>
                        </DataGridTemplateColumn.Header>
                        <DataGridTemplateColumn.CellTemplate>
                            <DataTemplate>
                                <Grid Margin="3">
                                    <Grid.RowDefinitions>
                                        <RowDefinition Height="Auto"/>
                                        <RowDefinition Height="*"/>
                                    </Grid.RowDefinitions>
                                    <Button Grid.Row="0" Content="Chọn..."
                                            Style="{StaticResource PickButtonStyle}"
                                            HorizontalAlignment="Left"
                                            Tag="{Binding}"
                                            Uid="param3"/>
                                    <TextBox Grid.Row="1"
                                             Text="{Binding Param3Text, UpdateSourceTrigger=PropertyChanged}"
                                             AcceptsReturn="True"
                                             TextWrapping="Wrap"
                                             MinHeight="72"
                                             Padding="6,4"
                                             FontSize="11"
                                             FontFamily="Consolas"
                                             BorderBrush="#CBD5E1"
                                             BorderThickness="1"
                                             VerticalContentAlignment="Top"/>
                                </Grid>
                            </DataTemplate>
                        </DataGridTemplateColumn.CellTemplate>
                    </DataGridTemplateColumn>
                </DataGrid.Columns>
            </DataGrid>
        </Border>

        <StackPanel Grid.Row="2" Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,12,0,0">
            <Button x:Name="btnCancel" Content="Hủy" Width="110" Height="36" Margin="0,0,10,0"
                    Background="#E2E8F0" Foreground="#1E293B" FontWeight="SemiBold"/>
            <Button x:Name="btnFinish" Content="FINISH" Width="140" Height="36"
                    Background="#16A34A" Foreground="White" FontWeight="Bold"/>
        </StackPanel>
    </Grid>
</Window>
"""


class RoomRowItem(INotifyPropertyChanged):
    def __init__(self, elements, room_name, p1_text=u"", p2_text=u"", p3_text=u""):
        self.Elements = list(elements)
        self._room_name = room_name
        self._p1_text = p1_text
        self._p2_text = p2_text
        self._p3_text = p3_text
        self._handlers = []

    def add_PropertyChanged(self, handler):
        self._handlers.append(handler)

    def remove_PropertyChanged(self, handler):
        if handler in self._handlers:
            self._handlers.remove(handler)

    def _notify(self, prop_name):
        args = PropertyChangedEventArgs(prop_name)
        for h in list(self._handlers):
            h(self, args)

    @property
    def RoomName(self):
        return self._room_name

    @property
    def Param1Text(self):
        return self._p1_text

    @Param1Text.setter
    def Param1Text(self, value):
        if self._p1_text != value:
            self._p1_text = value
            self._notify("Param1Text")

    @property
    def Param2Text(self):
        return self._p2_text

    @Param2Text.setter
    def Param2Text(self, value):
        if self._p2_text != value:
            self._p2_text = value
            self._notify("Param2Text")

    @property
    def Param3Text(self):
        return self._p3_text

    @Param3Text.setter
    def Param3Text(self, value):
        if self._p3_text != value:
            self._p3_text = value
            self._notify("Param3Text")


def _clean_str(val):
    if val is None:
        return u""
    return unicode(val).strip()


def _parse_float(val):
    if val is None:
        return None
    s = unicode(val).strip().replace(u",", u"")
    if not s:
        return None
    try:
        return float(s)
    except Exception:
        return None


def _read_selection_rows_preserving_format(selection):
    r_cnt = selection.Rows.Count
    c_cnt = selection.Columns.Count
    if r_cnt <= 0 or c_cnt <= 0:
        return []

    rows = []
    for r in range(1, r_cnt + 1):
        row_vals = []
        for c in range(1, c_cnt + 1):
            cell = selection.Cells(r, c)
            txt = None
            try:
                t = cell.Text
                if t is not None and unicode(t) != u"###":
                    txt = _clean_str(t)
            except Exception:
                txt = None

            if txt is None or txt == u"":
                try:
                    v = cell.Value2
                    if v is not None:
                        txt = _clean_str(v)
                except Exception:
                    txt = u""

            row_vals.append(txt or u"")
        rows.append(row_vals)
    return rows


def format_excel_selection_to_text(excel_app, col_mode):
    selection = excel_app.Selection
    if selection is None:
        raise Exception(u"Không tìm thấy vùng ô đang chọn trên Excel.")

    rows = _read_selection_rows_preserving_format(selection)
    if not rows:
        raise Exception(u"Vùng ô được chọn trên Excel đang trống.")

    is_7col = (col_mode == "7col")
    expected_cols = 7 if is_7col else 6

    groups = []
    current_group = None

    for r in rows:
        padded = list(r) + [u""] * max(0, expected_cols - len(r))
        code = _clean_str(padded[0])

        if is_7col:
            rong = _clean_str(padded[1])
            cao = _clean_str(padded[2])
            hsch = _clean_str(padded[3])
            sl = _clean_str(padded[4])
            dt = _clean_str(padded[5])
            tong = _clean_str(padded[6])
            dim_parts = [rong, cao, hsch, sl]
        else:
            rong = _clean_str(padded[1])
            cao = _clean_str(padded[2])
            hsch = u""
            sl = _clean_str(padded[3])
            dt = _clean_str(padded[4])
            tong = _clean_str(padded[5])
            dim_parts = [rong, cao, sl]

        all_fields = [code] + dim_parts + [dt, tong]
        if not any(all_fields):
            continue

        if code:
            current_group = {
                "code": code,
                "lines": [],
                "tong": tong,
                "sum_dt": 0.0,
                "dt_decimals": 0,
                "tong_decimals": 0
            }
            groups.append(current_group)
        elif current_group is None:
            current_group = {
                "code": u"",
                "lines": [],
                "tong": tong,
                "sum_dt": 0.0,
                "dt_decimals": 0,
                "tong_decimals": 0
            }
            groups.append(current_group)

        if tong:
            current_group["tong"] = tong
            if u"." in tong:
                current_group["tong_decimals"] = max(current_group["tong_decimals"], len(tong.split(u".")[1]))

        if any(dim_parts) or dt:
            dt_val = _parse_float(dt)
            if dt_val is None and all(_parse_float(x) is not None for x in dim_parts if x != u""):
                prod = 1.0
                for x in dim_parts:
                    if x != u"":
                        prod *= _parse_float(x)
                dt_val = prod
                if not dt:
                    dt = u"{0:.3f}".format(prod)

            if dt_val is not None:
                current_group["sum_dt"] += dt_val
                if u"." in dt:
                    current_group["dt_decimals"] = max(current_group["dt_decimals"], len(dt.split(u".")[1]))

            dims_str = u"x".join([x for x in dim_parts if x != u""])
            if dims_str and dt:
                current_group["lines"].append(u"{0}={1}".format(dims_str, dt))
            elif dims_str:
                current_group["lines"].append(dims_str)
            elif dt:
                current_group["lines"].append(u"={0}".format(dt))

    output_lines = []
    for g in groups:
        if g["code"]:
            output_lines.append(u"{0}:".format(g["code"]))
        output_lines.extend(g["lines"])

        final_tong = g["tong"]
        if not final_tong and g["sum_dt"] > 0:
            dec = g["tong_decimals"] or g["dt_decimals"] or 3
            final_tong = u"{0:.{1}f}".format(g["sum_dt"], dec)
        if final_tong:
            output_lines.append(u"={0}".format(final_tong))

    return u"\r\n".join(output_lines)


def get_active_excel_app():
    try:
        return Marshal.GetActiveObject("Excel.Application")
    except Exception:
        raise Exception(
            u"Không tìm thấy cửa sổ Excel đang mở.\n"
            u"Hãy mở file Excel và bôi đen vùng dữ liệu trước khi bấm 'Chọn...'."
        )


def get_room_name_from_param(elem):
    p = elem.LookupParameter(ROOM_NAME_PARAM)
    if p and p.HasValue:
        if p.StorageType == StorageType.String:
            val = _clean_str(p.AsString())
            if val:
                return val
        elif p.StorageType == StorageType.Integer:
            return unicode(p.AsInteger())
        elif p.StorageType == StorageType.Double:
            return unicode(p.AsDouble())
    return u""


def get_grouped_schedule_rooms(schedule):
    visible_elems = list(FilteredElementCollector(doc, schedule.Id).WhereElementIsNotElementType())
    elems_by_room_name = {}
    for el in visible_elems:
        r_name = get_room_name_from_param(el)
        if r_name:
            elems_by_room_name.setdefault(r_name, []).append(el)

    table_data = schedule.GetTableData()
    body = table_data.GetSectionData(SectionType.Body)

    room_col_idx = None
    sched_def = schedule.Definition
    visible_field_col = 0
    for field_id in sched_def.GetFieldOrder():
        field = sched_def.GetField(field_id)
        if field.IsHidden:
            continue
        if _clean_str(field.GetName()) == ROOM_NAME_PARAM:
            room_col_idx = visible_field_col
            break
        visible_field_col += 1

    if room_col_idx is None:
        for c in range(body.NumberOfColumns):
            for r in range(min(3, body.NumberOfRows)):
                if _clean_str(body.GetCellText(r, c)) == ROOM_NAME_PARAM:
                    room_col_idx = c
                    break
            if room_col_idx is not None:
                break

    ordered_names = []
    seen_names = set()

    if room_col_idx is not None and room_col_idx < body.NumberOfColumns:
        start_row = body.FirstRowNumber if hasattr(body, "FirstRowNumber") else 0
        end_row = (body.LastRowNumber + 1) if hasattr(body, "LastRowNumber") else body.NumberOfRows
        for r in range(start_row, min(end_row, body.NumberOfRows)):
            cell_val = _clean_str(body.GetCellText(r, room_col_idx))
            if not cell_val or cell_val == ROOM_NAME_PARAM:
                continue
            if cell_val in elems_by_room_name and cell_val not in seen_names:
                seen_names.add(cell_val)
                ordered_names.append(cell_val)

    for el in visible_elems:
        r_name = get_room_name_from_param(el)
        if r_name and r_name not in seen_names:
            seen_names.add(r_name)
            ordered_names.append(r_name)

    grouped_results = []
    for r_name in ordered_names:
        grouped_results.append((r_name, elems_by_room_name.get(r_name, [])))

    return grouped_results


def get_existing_param_text(elem, param_name):
    p = elem.LookupParameter(param_name)
    if p and p.HasValue and p.StorageType == StorageType.String:
        val = p.AsString()
        if val:
            return val.replace(u"\n", u"\r\n") if u"\r\n" not in val else val
    return u""


def _set_param_for_elements(elements, param_name, new_val):
    updated = 0
    val_to_set = new_val or u""
    for el in elements:
        param = el.LookupParameter(param_name)
        if param is not None and not param.IsReadOnly and param.StorageType == StorageType.String:
            current_val = param.AsString() or u""
            if val_to_set != current_val:
                param.Set(val_to_set)
                updated += 1
    return updated


def main():
    active_view = doc.ActiveView
    if not isinstance(active_view, ViewSchedule):
        MessageBox.Show(
            u"Vui lòng mở bảng thống kê (Schedule) cần điền dữ liệu trước khi chạy tool.",
            u"Cảnh báo",
            MessageBoxButton.OK,
            MessageBoxImage.Warning
        )
        return

    grouped_rooms = get_grouped_schedule_rooms(active_view)
    if not grouped_rooms:
        MessageBox.Show(
            u"Không tìm thấy phòng nào trong Schedule hiện hành.",
            u"Thông báo",
            MessageBoxButton.OK,
            MessageBoxImage.Information
        )
        return

    sample_elem = None
    for _, el_list in grouped_rooms:
        if el_list:
            sample_elem = el_list[0]
            break

    target_params = [PARAM_1_NAME, PARAM_2_NAME, PARAM_3_NAME]
    missing_params = [p for p in target_params if sample_elem is None or sample_elem.LookupParameter(p) is None]
    if missing_params:
        MessageBox.Show(
            u"Không tìm thấy các biến sau trên đối tượng của Schedule này:\n- {0}".format(u"\n- ".join(missing_params)),
            u"Lỗi biến",
            MessageBoxButton.OK,
            MessageBoxImage.Error
        )
        return

    obs_items = ObservableCollection[RoomRowItem]()
    for room_name, el_list in grouped_rooms:
        first_el = el_list[0] if el_list else None
        p1_old = get_existing_param_text(first_el, PARAM_1_NAME) if first_el else u""
        p2_old = get_existing_param_text(first_el, PARAM_2_NAME) if first_el else u""
        p3_old = get_existing_param_text(first_el, PARAM_3_NAME) if first_el else u""
        obs_items.Add(RoomRowItem(el_list, room_name, p1_old, p2_old, p3_old))

    win = XamlReader.Parse(XAML_UI)
    txt_schedule_info = win.FindName("txtScheduleInfo")
    dg_rows = win.FindName("dgRows")
    btn_cancel = win.FindName("btnCancel")
    btn_finish = win.FindName("btnFinish")

    txt_schedule_info.Text = u"Schedule: {0} ({1} phòng)".format(active_view.Name, len(obs_items))
    dg_rows.ItemsSource = obs_items

    state = {"confirmed": False}

    def on_cancel(sender, e):
        state["confirmed"] = False
        win.Close()

    def on_finish(sender, e):
        state["confirmed"] = True
        win.Close()

    def on_datagrid_button_click(sender, e):
        src = e.OriginalSource
        btn = None
        while src is not None:
            if isinstance(src, Button) and src.Content == u"Chọn...":
                btn = src
                break
            try:
                src = VisualTreeHelper.GetParent(src)
            except Exception:
                break

        if btn is None:
            return

        row_item = btn.Tag
        uid = btn.Uid
        if row_item is None or not uid:
            return

        try:
            excel_app = get_active_excel_app()
            col_mode = "7col" if uid == "param1" else "6col"
            formatted = format_excel_selection_to_text(excel_app, col_mode)
            if not formatted:
                MessageBox.Show(
                    u"Không tạo được nội dung từ vùng ô đã chọn.",
                    u"Thông báo",
                    MessageBoxButton.OK,
                    MessageBoxImage.Warning
                )
                return
            if uid == "param1":
                row_item.Param1Text = formatted
            elif uid == "param2":
                row_item.Param2Text = formatted
            elif uid == "param3":
                row_item.Param3Text = formatted
            e.Handled = True
        except Exception as ex:
            MessageBox.Show(
                unicode(ex),
                u"Lỗi đọc dữ liệu Excel",
                MessageBoxButton.OK,
                MessageBoxImage.Error
            )
            e.Handled = True

    btn_cancel.Click += on_cancel
    btn_finish.Click += on_finish
    dg_rows.AddHandler(Button.ClickEvent, RoutedEventHandler(on_datagrid_button_click))

    win.ShowDialog()

    if not state["confirmed"]:
        return

    updated_count = 0
    t = Transaction(doc, u"Nhập dữ liệu Excel vào 3 biến Schedule")
    t.Start()
    try:
        for row_item in obs_items:
            updated_count += _set_param_for_elements(row_item.Elements, PARAM_1_NAME, row_item.Param1Text)
            updated_count += _set_param_for_elements(row_item.Elements, PARAM_2_NAME, row_item.Param2Text)
            updated_count += _set_param_for_elements(row_item.Elements, PARAM_3_NAME, row_item.Param3Text)
        t.Commit()
    except Exception as ex:
        if t.HasStarted():
            t.RollBack()
        MessageBox.Show(
            u"Lỗi khi ghi vào Revit:\n{0}".format(unicode(ex)),
            u"Lỗi",
            MessageBoxButton.OK,
            MessageBoxImage.Error
        )
        return

    MessageBox.Show(
        u"Đã cập nhật xong {0} lượt biến vào Schedule.".format(updated_count),
        u"Hoàn tất",
        MessageBoxButton.OK,
        MessageBoxImage.Information
    )


if __name__ == "__main__":
    main()