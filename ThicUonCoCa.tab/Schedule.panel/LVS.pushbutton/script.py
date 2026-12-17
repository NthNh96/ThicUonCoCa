# -*- coding: utf-8 -*-
__persistentengine__ = True

import clr
import datetime
import re
import unicodedata

clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System")

import System
from System.Collections.ObjectModel import ObservableCollection
from System.ComponentModel import INotifyPropertyChanged, PropertyChangedEventArgs
from System.Diagnostics import Process
from System.Globalization import CompareOptions, CultureInfo
from System.Runtime.InteropServices import Marshal
from System.Windows import (
    MessageBox,
    MessageBoxButton,
    MessageBoxImage,
    MessageBoxResult,
    RoutedEventHandler,
    Visibility
)
from System.Windows.Controls import Button
from System.Windows.Data import CollectionViewSource
from System.Windows.Input import Keyboard
from System.Windows.Interop import WindowInteropHelper
from System.Windows.Markup import XamlReader
from System.Windows.Media import Color, SolidColorBrush, VisualTreeHelper

from Autodesk.Revit.DB import (
    BuiltInParameter,
    ElementId,
    FilteredElementCollector,
    Level,
    ScheduleFieldType,
    ScheduleSheetInstance,
    ScheduleSortOrder,
    SectionType,
    StorageType,
    Transaction,
    ViewSchedule,
    ViewSheet
)
from Autodesk.Revit.UI import ExternalEvent, IExternalEventHandler
from pyrevit import revit

PARAM_1_NAME = u"有効採光面積計算"
PARAM_2_NAME = u"有効換気面積計算"
PARAM_3_NAME = u"有効排煙面積計算"
ROOM_NAME_PARAM = u"面積 エリア 室名"
ALL_LEVELS_LABEL = u"Tất cả Level"
NO_LEVEL_LABEL = u"(Không có Level)"

_ACTIVE_WIN = None

_NAT_SPLIT_RE = re.compile(u"([0-9]+)")
_SPACE_COLLAPSE_RE = re.compile(u"\\s+")

_LEVEL_BIP_NAMES = (
    "ROOM_LEVEL_ID",
    "LEVEL_NAME",
    "SCHEDULE_LEVEL_PARAM",
    "FAMILY_LEVEL_PARAM",
    "INSTANCE_REFERENCE_LEVEL_PARAM",
    "FAMILY_BASE_LEVEL_PARAM",
    "WALL_BASE_CONSTRAINT",
)
_LEVEL_BIP_INTS = set()
for _bip_name in _LEVEL_BIP_NAMES:
    _bip_val = getattr(BuiltInParameter, _bip_name, None)
    if _bip_val is not None:
        _LEVEL_BIP_INTS.add(int(_bip_val))

_ROOM_NAME_BIP = getattr(BuiltInParameter, "ROOM_NAME", None)
_ROOM_NAME_BIP_INT = int(_ROOM_NAME_BIP) if _ROOM_NAME_BIP is not None else None

_CALC_PARAM_NAMES = set([PARAM_1_NAME, PARAM_2_NAME, PARAM_3_NAME])

_STATUS_BRUSH_NORMAL = SolidColorBrush(Color.FromRgb(71, 85, 105))
_STATUS_BRUSH_SUCCESS = SolidColorBrush(Color.FromRgb(21, 128, 61))
_STATUS_BRUSH_DIRTY = SolidColorBrush(Color.FromRgb(180, 83, 9))
for _br in (_STATUS_BRUSH_NORMAL, _STATUS_BRUSH_SUCCESS, _STATUS_BRUSH_DIRTY):
    if _br.CanFreeze:
        _br.Freeze()

XAML_UI = u"""
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="pyRevit - Nhập Dữ Liệu Excel Vào Schedule"
        Height="700" Width="1260"
        MinHeight="480" MinWidth="920"
        WindowStartupLocation="CenterScreen"
        Background="#F4F6F9">
    <Window.Resources>
        <Style TargetType="Button" x:Key="PickButtonStyle">
            <Setter Property="Background" Value="#E6E9EF"/>
            <Setter Property="Foreground" Value="#1E293B"/>
            <Setter Property="BorderBrush" Value="#CBD5E1"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Padding" Value="6,2"/>
            <Setter Property="Margin" Value="0,0,6,4"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
            <Setter Property="FontSize" Value="11"/>
        </Style>

        <Style TargetType="Button" x:Key="RevertButtonStyle">
            <Setter Property="Background" Value="#FEF2F2"/>
            <Setter Property="Foreground" Value="#B91C1C"/>
            <Setter Property="BorderBrush" Value="#FCA5A5"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Padding" Value="5,1"/>
            <Setter Property="Margin" Value="4,0,0,4"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="FontSize" Value="10"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
            <Setter Property="ToolTip" Value="Hoàn tác ô này về giá trị ban đầu"/>
        </Style>

        <Style TargetType="TextBox" x:Key="CellTextBoxBase">
            <Setter Property="AcceptsReturn" Value="True"/>
            <Setter Property="TextWrapping" Value="Wrap"/>
            <Setter Property="MinHeight" Value="72"/>
            <Setter Property="Padding" Value="6,4"/>
            <Setter Property="FontSize" Value="11"/>
            <Setter Property="FontFamily" Value="Consolas"/>
            <Setter Property="BorderBrush" Value="#CBD5E1"/>
            <Setter Property="BorderThickness" Value="1"/>
            <Setter Property="Background" Value="White"/>
            <Setter Property="VerticalContentAlignment" Value="Top"/>
        </Style>

        <Style TargetType="TextBox" x:Key="Param1TextBoxStyle" BasedOn="{StaticResource CellTextBoxBase}">
            <Style.Triggers>
                <DataTrigger Binding="{Binding IsParam1Dirty}" Value="True">
                    <Setter Property="BorderBrush" Value="#16A34A"/>
                    <Setter Property="BorderThickness" Value="2"/>
                    <Setter Property="Background" Value="#F0FDF4"/>
                </DataTrigger>
            </Style.Triggers>
        </Style>

        <Style TargetType="TextBox" x:Key="Param2TextBoxStyle" BasedOn="{StaticResource CellTextBoxBase}">
            <Style.Triggers>
                <DataTrigger Binding="{Binding IsParam2Dirty}" Value="True">
                    <Setter Property="BorderBrush" Value="#16A34A"/>
                    <Setter Property="BorderThickness" Value="2"/>
                    <Setter Property="Background" Value="#F0FDF4"/>
                </DataTrigger>
            </Style.Triggers>
        </Style>

        <Style TargetType="TextBox" x:Key="Param3TextBoxStyle" BasedOn="{StaticResource CellTextBoxBase}">
            <Style.Triggers>
                <DataTrigger Binding="{Binding IsParam3Dirty}" Value="True">
                    <Setter Property="BorderBrush" Value="#16A34A"/>
                    <Setter Property="BorderThickness" Value="2"/>
                    <Setter Property="Background" Value="#F0FDF4"/>
                </DataTrigger>
            </Style.Triggers>
        </Style>
    </Window.Resources>

    <Grid Margin="12">
        <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>

        <Border Grid.Row="0" Background="White" CornerRadius="6" Padding="10,8" Margin="0,0,0,8" BorderBrush="#CBD5E1" BorderThickness="1">
            <DockPanel LastChildFill="True">
                <TextBlock DockPanel.Dock="Right" VerticalAlignment="Center" FontSize="11" Foreground="#64748B" Margin="12,0,0,0"
                           Text="Có thể thao tác song song trên Revit • Bấm X góc phải trên để thoát"/>
                <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
                    <TextBlock x:Name="txtScheduleInfo" VerticalAlignment="Center" FontSize="12" Foreground="#0F172A" FontWeight="SemiBold"/>
                    <StackPanel x:Name="pnlSheetSchedule" Orientation="Horizontal" VerticalAlignment="Center" Visibility="Collapsed">
                        <TextBlock x:Name="txtSheetInfo" VerticalAlignment="Center" FontSize="12" Foreground="#334155" FontWeight="SemiBold" Margin="0,0,12,0"/>
                        <TextBlock Text="Schedule:" VerticalAlignment="Center" FontSize="12" Foreground="#0F172A" FontWeight="SemiBold" Margin="0,0,6,0"/>
                        <ComboBox x:Name="cmbScheduleSelector" MinWidth="260" MaxWidth="420" Height="28" VerticalContentAlignment="Center" Margin="0,0,10,0"/>
                        <TextBlock x:Name="txtSheetScheduleCount" VerticalAlignment="Center" FontSize="12" Foreground="#475569" FontWeight="SemiBold"/>
                    </StackPanel>
                </StackPanel>
            </DockPanel>
        </Border>

        <Border Grid.Row="1" Background="White" CornerRadius="6" Padding="10,8" Margin="0,0,0,8" BorderBrush="#CBD5E1" BorderThickness="1">
            <DockPanel LastChildFill="True">
                <TextBlock x:Name="txtFilterCount" DockPanel.Dock="Right" VerticalAlignment="Center"
                           FontSize="11" Foreground="#475569" FontWeight="SemiBold" Margin="12,0,0,0"/>
                <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
                    <TextBlock Text="Level:" VerticalAlignment="Center" FontSize="12" FontWeight="SemiBold" Foreground="#334155" Margin="0,0,6,0"/>
                    <ComboBox x:Name="cmbLevelFilter" Width="160" Height="28" VerticalContentAlignment="Center" Margin="0,0,16,0"/>

                    <TextBlock Text="Tên phòng:" VerticalAlignment="Center" FontSize="12" FontWeight="SemiBold" Foreground="#334155" Margin="0,0,6,0"/>
                    <TextBox x:Name="txtRoomFilter" Width="220" Height="28" VerticalContentAlignment="Center" Padding="6,2"
                             BorderBrush="#CBD5E1" BorderThickness="1" Margin="0,0,14,0"/>

                    <CheckBox x:Name="chkOnlyDirty" Content="Chỉ hiện dòng đã sửa" VerticalAlignment="Center"
                              FontSize="12" Foreground="#334155" Margin="0,0,14,0"/>

                    <Button x:Name="btnClearFilter" Content="Xóa lọc" Height="28" Padding="10,0"
                            Background="#F1F5F9" Foreground="#334155" BorderBrush="#CBD5E1" BorderThickness="1" Cursor="Hand"/>
                </StackPanel>
            </DockPanel>
        </Border>

        <Border Grid.Row="2" Background="White" CornerRadius="6" BorderBrush="#CBD5E1" BorderThickness="1" Padding="4">
            <DataGrid x:Name="dgRows"
                      AutoGenerateColumns="False"
                      CanUserAddRows="False"
                      CanUserDeleteRows="False"
                      CanUserSortColumns="False"
                      HeadersVisibility="Column"
                      GridLinesVisibility="All"
                      HorizontalGridLinesBrush="#CBD5E1"
                      VerticalGridLinesBrush="#CBD5E1"
                      Background="White"
                      VirtualizingStackPanel.IsVirtualizing="True"
                      VirtualizingStackPanel.VirtualizationMode="Standard"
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
                    <DataGridTextColumn Header="Level" Binding="{Binding LevelName}" Width="95" IsReadOnly="True">
                        <DataGridTextColumn.ElementStyle>
                            <Style TargetType="TextBlock">
                                <Setter Property="Padding" Value="6,6"/>
                                <Setter Property="VerticalAlignment" Value="Center"/>
                                <Setter Property="HorizontalAlignment" Value="Center"/>
                                <Setter Property="TextAlignment" Value="Center"/>
                                <Setter Property="FontSize" Value="12"/>
                                <Setter Property="FontWeight" Value="SemiBold"/>
                                <Setter Property="Foreground" Value="#334155"/>
                                <Setter Property="TextWrapping" Value="Wrap"/>
                            </Style>
                        </DataGridTextColumn.ElementStyle>
                    </DataGridTextColumn>

                    <DataGridTextColumn Header="Tên phòng" Binding="{Binding RoomName}" Width="150" IsReadOnly="True">
                        <DataGridTextColumn.ElementStyle>
                            <Style TargetType="TextBlock">
                                <Setter Property="Padding" Value="8,6"/>
                                <Setter Property="VerticalAlignment" Value="Center"/>
                                <Setter Property="FontSize" Value="12"/>
                                <Setter Property="FontWeight" Value="SemiBold"/>
                                <Setter Property="Foreground" Value="#0F172A"/>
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
                                    <DockPanel Grid.Row="0" LastChildFill="False">
                                        <Button DockPanel.Dock="Left" Content="Chọn..."
                                                Style="{StaticResource PickButtonStyle}"
                                                Tag="{Binding}"
                                                Uid="pick:param1"/>
                                        <TextBlock DockPanel.Dock="Left" Text="● Đã sửa" VerticalAlignment="Center"
                                                   Margin="0,0,0,4" FontSize="10" FontWeight="Bold" Foreground="#15803D">
                                            <TextBlock.Style>
                                                <Style TargetType="TextBlock">
                                                    <Setter Property="Visibility" Value="Collapsed"/>
                                                    <Style.Triggers>
                                                        <DataTrigger Binding="{Binding IsParam1Dirty}" Value="True">
                                                            <Setter Property="Visibility" Value="Visible"/>
                                                        </DataTrigger>
                                                    </Style.Triggers>
                                                </Style>
                                            </TextBlock.Style>
                                        </TextBlock>
                                        <TextBlock DockPanel.Dock="Left" Text="&lt;Nhiều giá trị&gt;" VerticalAlignment="Center"
                                                   Margin="0,0,0,4" FontSize="10" FontStyle="Italic" Foreground="#94A3B8"
                                                   ToolTip="Các đối tượng trong dòng gộp này đang có giá trị khác nhau; chỉ ghi đè khi bạn sửa ô này">
                                            <TextBlock.Style>
                                                <Style TargetType="TextBlock">
                                                    <Setter Property="Visibility" Value="Collapsed"/>
                                                    <Style.Triggers>
                                                        <DataTrigger Binding="{Binding ShowParam1Varying}" Value="True">
                                                            <Setter Property="Visibility" Value="Visible"/>
                                                        </DataTrigger>
                                                    </Style.Triggers>
                                                </Style>
                                            </TextBlock.Style>
                                        </TextBlock>
                                        <Button DockPanel.Dock="Right" Content="Hoàn tác"
                                                Tag="{Binding}"
                                                Uid="revert:param1">
                                            <Button.Style>
                                                <Style TargetType="Button" BasedOn="{StaticResource RevertButtonStyle}">
                                                    <Setter Property="Visibility" Value="Collapsed"/>
                                                    <Style.Triggers>
                                                        <DataTrigger Binding="{Binding IsParam1Dirty}" Value="True">
                                                            <Setter Property="Visibility" Value="Visible"/>
                                                        </DataTrigger>
                                                    </Style.Triggers>
                                                </Style>
                                            </Button.Style>
                                        </Button>
                                    </DockPanel>
                                    <TextBox Grid.Row="1"
                                             Style="{StaticResource Param1TextBoxStyle}"
                                             Text="{Binding Param1Text, UpdateSourceTrigger=PropertyChanged}"/>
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
                                    <DockPanel Grid.Row="0" LastChildFill="False">
                                        <Button DockPanel.Dock="Left" Content="Chọn..."
                                                Style="{StaticResource PickButtonStyle}"
                                                Tag="{Binding}"
                                                Uid="pick:param2"/>
                                        <TextBlock DockPanel.Dock="Left" Text="● Đã sửa" VerticalAlignment="Center"
                                                   Margin="0,0,0,4" FontSize="10" FontWeight="Bold" Foreground="#15803D">
                                            <TextBlock.Style>
                                                <Style TargetType="TextBlock">
                                                    <Setter Property="Visibility" Value="Collapsed"/>
                                                    <Style.Triggers>
                                                        <DataTrigger Binding="{Binding IsParam2Dirty}" Value="True">
                                                            <Setter Property="Visibility" Value="Visible"/>
                                                        </DataTrigger>
                                                    </Style.Triggers>
                                                </Style>
                                            </TextBlock.Style>
                                        </TextBlock>
                                        <TextBlock DockPanel.Dock="Left" Text="&lt;Nhiều giá trị&gt;" VerticalAlignment="Center"
                                                   Margin="0,0,0,4" FontSize="10" FontStyle="Italic" Foreground="#94A3B8"
                                                   ToolTip="Các đối tượng trong dòng gộp này đang có giá trị khác nhau; chỉ ghi đè khi bạn sửa ô này">
                                            <TextBlock.Style>
                                                <Style TargetType="TextBlock">
                                                    <Setter Property="Visibility" Value="Collapsed"/>
                                                    <Style.Triggers>
                                                        <DataTrigger Binding="{Binding ShowParam2Varying}" Value="True">
                                                            <Setter Property="Visibility" Value="Visible"/>
                                                        </DataTrigger>
                                                    </Style.Triggers>
                                                </Style>
                                            </TextBlock.Style>
                                        </TextBlock>
                                        <Button DockPanel.Dock="Right" Content="Hoàn tác"
                                                Tag="{Binding}"
                                                Uid="revert:param2">
                                            <Button.Style>
                                                <Style TargetType="Button" BasedOn="{StaticResource RevertButtonStyle}">
                                                    <Setter Property="Visibility" Value="Collapsed"/>
                                                    <Style.Triggers>
                                                        <DataTrigger Binding="{Binding IsParam2Dirty}" Value="True">
                                                            <Setter Property="Visibility" Value="Visible"/>
                                                        </DataTrigger>
                                                    </Style.Triggers>
                                                </Style>
                                            </Button.Style>
                                        </Button>
                                    </DockPanel>
                                    <TextBox Grid.Row="1"
                                             Style="{StaticResource Param2TextBoxStyle}"
                                             Text="{Binding Param2Text, UpdateSourceTrigger=PropertyChanged}"/>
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
                                    <DockPanel Grid.Row="0" LastChildFill="False">
                                        <Button DockPanel.Dock="Left" Content="Chọn..."
                                                Style="{StaticResource PickButtonStyle}"
                                                Tag="{Binding}"
                                                Uid="pick:param3"/>
                                        <TextBlock DockPanel.Dock="Left" Text="● Đã sửa" VerticalAlignment="Center"
                                                   Margin="0,0,0,4" FontSize="10" FontWeight="Bold" Foreground="#15803D">
                                            <TextBlock.Style>
                                                <Style TargetType="TextBlock">
                                                    <Setter Property="Visibility" Value="Collapsed"/>
                                                    <Style.Triggers>
                                                        <DataTrigger Binding="{Binding IsParam3Dirty}" Value="True">
                                                            <Setter Property="Visibility" Value="Visible"/>
                                                        </DataTrigger>
                                                    </Style.Triggers>
                                                </Style>
                                            </TextBlock.Style>
                                        </TextBlock>
                                        <TextBlock DockPanel.Dock="Left" Text="&lt;Nhiều giá trị&gt;" VerticalAlignment="Center"
                                                   Margin="0,0,0,4" FontSize="10" FontStyle="Italic" Foreground="#94A3B8"
                                                   ToolTip="Các đối tượng trong dòng gộp này đang có giá trị khác nhau; chỉ ghi đè khi bạn sửa ô này">
                                            <TextBlock.Style>
                                                <Style TargetType="TextBlock">
                                                    <Setter Property="Visibility" Value="Collapsed"/>
                                                    <Style.Triggers>
                                                        <DataTrigger Binding="{Binding ShowParam3Varying}" Value="True">
                                                            <Setter Property="Visibility" Value="Visible"/>
                                                        </DataTrigger>
                                                    </Style.Triggers>
                                                </Style>
                                            </TextBlock.Style>
                                        </TextBlock>
                                        <Button DockPanel.Dock="Right" Content="Hoàn tác"
                                                Tag="{Binding}"
                                                Uid="revert:param3">
                                            <Button.Style>
                                                <Style TargetType="Button" BasedOn="{StaticResource RevertButtonStyle}">
                                                    <Setter Property="Visibility" Value="Collapsed"/>
                                                    <Style.Triggers>
                                                        <DataTrigger Binding="{Binding IsParam3Dirty}" Value="True">
                                                            <Setter Property="Visibility" Value="Visible"/>
                                                        </DataTrigger>
                                                    </Style.Triggers>
                                                </Style>
                                            </Button.Style>
                                        </Button>
                                    </DockPanel>
                                    <TextBox Grid.Row="1"
                                             Style="{StaticResource Param3TextBoxStyle}"
                                             Text="{Binding Param3Text, UpdateSourceTrigger=PropertyChanged}"/>
                                </Grid>
                            </DataTemplate>
                        </DataGridTemplateColumn.CellTemplate>
                    </DataGridTemplateColumn>
                </DataGrid.Columns>
            </DataGrid>
        </Border>

        <DockPanel Grid.Row="3" Margin="0,10,0,0" LastChildFill="False">
            <TextBlock x:Name="txtDirtySummary" DockPanel.Dock="Left" VerticalAlignment="Center"
                       FontSize="12" FontWeight="SemiBold" Foreground="#475569"/>
            <StackPanel DockPanel.Dock="Right" Orientation="Horizontal">
                <Button x:Name="btnFinish" Content="FINISH" Width="150" Height="36"
                        Background="#16A34A" Foreground="White" FontWeight="Bold" Cursor="Hand"/>
            </StackPanel>
        </DockPanel>
    </Grid>
</Window>
"""


def _eid_int(eid):
    if eid is None:
        return -1
    if hasattr(eid, "Value"):
        return int(eid.Value)
    return int(eid.IntegerValue)


def _clean_str(val):
    if val is None:
        return u""
    return unicode(val).strip()


def _raw_str(val):
    if val is None:
        return u""
    return unicode(val)


def _normalize_newlines(val):
    if not val:
        return u""
    return unicode(val).replace(u"\r\n", u"\n").replace(u"\r", u"\n").replace(u"\n", u"\r\n")


def _normalize_search(val):
    if not val:
        return u""
    try:
        return unicodedata.normalize("NFKC", unicode(val)).lower()
    except Exception:
        return unicode(val).lower()


def _normalize_match_key(val):
    if not val:
        return u""
    s = _normalize_search(val)
    return _SPACE_COLLAPSE_RE.sub(u" ", s).strip()


def _locale_text_key(seg):
    try:
        kd = CultureInfo.CurrentCulture.CompareInfo.GetSortKey(
            seg, CompareOptions.IgnoreCase | CompareOptions.IgnoreWidth
        ).KeyData
        return tuple(int(b) for b in kd)
    except Exception:
        return tuple(ord(ch) for ch in seg.lower())


def _natural_sort_key(text):
    if not text:
        return ((0, 0),)
    try:
        norm = unicodedata.normalize("NFKC", unicode(text))
    except Exception:
        norm = unicode(text)
    parts = _NAT_SPLIT_RE.split(norm)
    key = []
    for p in parts:
        if not p:
            continue
        if p.isdigit():
            key.append((0, int(p)))
        else:
            key.append((1, _locale_text_key(p)))
    return tuple(key) if key else ((0, 0),)


class _DescKey(object):
    def __init__(self, val):
        self.val = val

    def __lt__(self, other):
        return self.val > other.val

    def __gt__(self, other):
        return self.val < other.val

    def __eq__(self, other):
        return self.val == other.val

    def __le__(self, other):
        return self.val >= other.val

    def __ge__(self, other):
        return self.val <= other.val

    def __ne__(self, other):
        return self.val != other.val

    def __cmp__(self, other):
        if self.val > other.val:
            return -1
        if self.val < other.val:
            return 1
        return 0


class RoomRowItem(INotifyPropertyChanged):
    def __init__(
        self,
        element_ids,
        level_name,
        level_names,
        room_name,
        p1_text=u"",
        p2_text=u"",
        p3_text=u"",
        p1_varying=False,
        p2_varying=False,
        p3_varying=False,
        on_dirty_changed=None
    ):
        self.ElementIds = list(element_ids)
        self._level_name = level_name or u""
        self.LevelNames = list(level_names) if level_names else ([] if not level_name else [level_name])
        self._room_name = room_name or u""
        self._room_name_search = _normalize_search(self._room_name)

        self._orig_p1 = _normalize_newlines(p1_text)
        self._orig_p2 = _normalize_newlines(p2_text)
        self._orig_p3 = _normalize_newlines(p3_text)

        self._p1_text = self._orig_p1
        self._p2_text = self._orig_p2
        self._p3_text = self._orig_p3

        self._p1_varying = bool(p1_varying)
        self._p2_varying = bool(p2_varying)
        self._p3_varying = bool(p3_varying)

        self._p1_dirty = False
        self._p2_dirty = False
        self._p3_dirty = False

        self._on_dirty_changed = on_dirty_changed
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

    def _emit_dirty_changed(self):
        if self._on_dirty_changed is not None:
            self._on_dirty_changed()

    @property
    def LevelName(self):
        return self._level_name

    @property
    def RoomName(self):
        return self._room_name

    @property
    def HasAnyDirty(self):
        return self._p1_dirty or self._p2_dirty or self._p3_dirty

    @property
    def DirtyCount(self):
        return (1 if self._p1_dirty else 0) + (1 if self._p2_dirty else 0) + (1 if self._p3_dirty else 0)

    @property
    def IsParam1Dirty(self):
        return self._p1_dirty

    @property
    def IsParam2Dirty(self):
        return self._p2_dirty

    @property
    def IsParam3Dirty(self):
        return self._p3_dirty

    @property
    def ShowParam1Varying(self):
        return self._p1_varying and not self._p1_dirty

    @property
    def ShowParam2Varying(self):
        return self._p2_varying and not self._p2_dirty

    @property
    def ShowParam3Varying(self):
        return self._p3_varying and not self._p3_dirty

    @property
    def Param1Text(self):
        return self._p1_text

    @Param1Text.setter
    def Param1Text(self, value):
        new_val = u"" if value is None else unicode(value)
        if self._p1_text != new_val:
            self._p1_text = new_val
            new_dirty = (_normalize_newlines(new_val) != self._orig_p1)
            dirty_changed = (new_dirty != self._p1_dirty)
            self._p1_dirty = new_dirty
            self._notify("Param1Text")
            if dirty_changed:
                self._notify("IsParam1Dirty")
                self._notify("ShowParam1Varying")
                self._emit_dirty_changed()

    @property
    def Param2Text(self):
        return self._p2_text

    @Param2Text.setter
    def Param2Text(self, value):
        new_val = u"" if value is None else unicode(value)
        if self._p2_text != new_val:
            self._p2_text = new_val
            new_dirty = (_normalize_newlines(new_val) != self._orig_p2)
            dirty_changed = (new_dirty != self._p2_dirty)
            self._p2_dirty = new_dirty
            self._notify("Param2Text")
            if dirty_changed:
                self._notify("IsParam2Dirty")
                self._notify("ShowParam2Varying")
                self._emit_dirty_changed()

    @property
    def Param3Text(self):
        return self._p3_text

    @Param3Text.setter
    def Param3Text(self, value):
        new_val = u"" if value is None else unicode(value)
        if self._p3_text != new_val:
            self._p3_text = new_val
            new_dirty = (_normalize_newlines(new_val) != self._orig_p3)
            dirty_changed = (new_dirty != self._p3_dirty)
            self._p3_dirty = new_dirty
            self._notify("Param3Text")
            if dirty_changed:
                self._notify("IsParam3Dirty")
                self._notify("ShowParam3Varying")
                self._emit_dirty_changed()

    def set_param_from_excel(self, key, text):
        new_val = _normalize_newlines(text)
        if key == "param1":
            changed_text = (self._p1_text != new_val)
            self._p1_text = new_val
            new_dirty = (new_val != self._orig_p1) or self._p1_varying
            dirty_changed = (new_dirty != self._p1_dirty)
            self._p1_dirty = new_dirty
            if changed_text:
                self._notify("Param1Text")
            if dirty_changed:
                self._notify("IsParam1Dirty")
                self._notify("ShowParam1Varying")
                self._emit_dirty_changed()
        elif key == "param2":
            changed_text = (self._p2_text != new_val)
            self._p2_text = new_val
            new_dirty = (new_val != self._orig_p2) or self._p2_varying
            dirty_changed = (new_dirty != self._p2_dirty)
            self._p2_dirty = new_dirty
            if changed_text:
                self._notify("Param2Text")
            if dirty_changed:
                self._notify("IsParam2Dirty")
                self._notify("ShowParam2Varying")
                self._emit_dirty_changed()
        elif key == "param3":
            changed_text = (self._p3_text != new_val)
            self._p3_text = new_val
            new_dirty = (new_val != self._orig_p3) or self._p3_varying
            dirty_changed = (new_dirty != self._p3_dirty)
            self._p3_dirty = new_dirty
            if changed_text:
                self._notify("Param3Text")
            if dirty_changed:
                self._notify("IsParam3Dirty")
                self._notify("ShowParam3Varying")
                self._emit_dirty_changed()

    def revert_param(self, key):
        if key == "param1":
            was_dirty = self._p1_dirty
            changed_text = (self._p1_text != self._orig_p1)
            self._p1_text = self._orig_p1
            self._p1_dirty = False
            if changed_text:
                self._notify("Param1Text")
            if was_dirty:
                self._notify("IsParam1Dirty")
                self._notify("ShowParam1Varying")
                self._emit_dirty_changed()
        elif key == "param2":
            was_dirty = self._p2_dirty
            changed_text = (self._p2_text != self._orig_p2)
            self._p2_text = self._orig_p2
            self._p2_dirty = False
            if changed_text:
                self._notify("Param2Text")
            if was_dirty:
                self._notify("IsParam2Dirty")
                self._notify("ShowParam2Varying")
                self._emit_dirty_changed()
        elif key == "param3":
            was_dirty = self._p3_dirty
            changed_text = (self._p3_text != self._orig_p3)
            self._p3_text = self._orig_p3
            self._p3_dirty = False
            if changed_text:
                self._notify("Param3Text")
            if was_dirty:
                self._notify("IsParam3Dirty")
                self._notify("ShowParam3Varying")
                self._emit_dirty_changed()

    def mark_saved(self, p1_saved=False, p2_saved=False, p3_saved=False):
        if p1_saved:
            self._orig_p1 = _normalize_newlines(self._p1_text)
            self._p1_text = self._orig_p1
            self._p1_dirty = False
            self._p1_varying = False
            self._notify("Param1Text")
            self._notify("IsParam1Dirty")
            self._notify("ShowParam1Varying")
        if p2_saved:
            self._orig_p2 = _normalize_newlines(self._p2_text)
            self._p2_text = self._orig_p2
            self._p2_dirty = False
            self._p2_varying = False
            self._notify("Param2Text")
            self._notify("IsParam2Dirty")
            self._notify("ShowParam2Varying")
        if p3_saved:
            self._orig_p3 = _normalize_newlines(self._p3_text)
            self._p3_text = self._orig_p3
            self._p3_dirty = False
            self._p3_varying = False
            self._notify("Param3Text")
            self._notify("IsParam3Dirty")
            self._notify("ShowParam3Varying")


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
    non_empty_row_count = 0
    all_tongs = []
    max_dt_decimals = 0
    max_tong_decimals = 0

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

        non_empty_row_count += 1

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
            all_tongs.append(tong)
            current_group["tong"] = tong
            if u"." in tong:
                t_dec = len(tong.split(u".")[1])
                current_group["tong_decimals"] = max(current_group["tong_decimals"], t_dec)
                max_tong_decimals = max(max_tong_decimals, t_dec)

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
                    d_dec = len(dt.split(u".")[1])
                    current_group["dt_decimals"] = max(current_group["dt_decimals"], d_dec)
                    max_dt_decimals = max(max_dt_decimals, d_dec)

            dims_str = u"x".join([x for x in dim_parts if x != u""])
            if dims_str and dt:
                current_group["lines"].append(u"{0}={1}".format(dims_str, dt))
            elif dims_str:
                current_group["lines"].append(dims_str)
            elif dt:
                current_group["lines"].append(u"={0}".format(dt))

    if not groups:
        return u""

    # 1) Quét chỉ 1 hàng trong Excel -> 1 dòng gọn: AW1:2.300x1.200x3.00x2=16.560
    if non_empty_row_count == 1 and len(groups) == 1:
        g = groups[0]
        body_part = g["lines"][0] if g["lines"] else u""
        final_tong = g["tong"]
        if not final_tong and g["sum_dt"] > 0:
            dec = g["tong_decimals"] or g["dt_decimals"] or 3
            final_tong = u"{0:.{1}f}".format(g["sum_dt"], dec)
        if body_part:
            if u"=" not in body_part and final_tong:
                body_part = u"{0}={1}".format(body_part, final_tong)
        elif final_tong:
            body_part = u"={0}".format(final_tong)

        if g["code"] and body_part:
            return u"{0}:{1}".format(g["code"], body_part)
        if g["code"]:
            return u"{0}:".format(g["code"])
        return body_part

    # 2) Quét 1 nhóm nhưng nhiều hàng -> dùng =tổng ở cuối nhóm (không có 合計=)
    if len(groups) == 1:
        g = groups[0]
        output_lines = []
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

    # 3) Quét từ 2 nhóm trở lên:
    #    - Nhóm có >= 2 dòng -> tự tính tổng nhóm =...
    #    - Nhóm có 1 dòng -> không lặp tổng nhóm
    #    - Cuối cùng thêm dòng tổng toàn phòng: 合計=...
    output_lines = []
    total_sum_dt = 0.0
    for g in groups:
        total_sum_dt += g["sum_dt"]
        if g["code"]:
            output_lines.append(u"{0}:".format(g["code"]))

        if len(g["lines"]) == 1:
            single_line = g["lines"][0]
            if u"=" not in single_line and g["sum_dt"] > 0:
                dec = g["dt_decimals"] or max_dt_decimals or 3
                single_line = u"{0}={1:.{2}f}".format(single_line, g["sum_dt"], dec)
            output_lines.append(single_line)
        else:
            output_lines.extend(g["lines"])
            group_sub = u""
            if g["tong"]:
                t_val = _parse_float(g["tong"])
                if t_val is not None and abs(t_val - g["sum_dt"]) < 1e-4:
                    group_sub = g["tong"]
            if not group_sub and g["sum_dt"] > 0:
                dec = g["dt_decimals"] or max_dt_decimals or 3
                group_sub = u"{0:.{1}f}".format(g["sum_dt"], dec)
            if group_sub:
                output_lines.append(u"={0}".format(group_sub))

    grand_tong = u""
    for t_str in all_tongs:
        t_val = _parse_float(t_str)
        if t_val is not None and abs(t_val - total_sum_dt) < 1e-2:
            grand_tong = t_str
            break
    if not grand_tong and len(all_tongs) == 1:
        t_val = _parse_float(all_tongs[0])
        if t_val is not None and t_val > groups[0]["sum_dt"] + 1e-4:
            grand_tong = all_tongs[0]
    if not grand_tong and total_sum_dt > 0:
        dec = max_tong_decimals or max_dt_decimals or 3
        grand_tong = u"{0:.{1}f}".format(total_sum_dt, dec)

    if grand_tong:
        output_lines.append(u"合計={0}".format(grand_tong))

    return u"\r\n".join(output_lines)


def get_active_excel_app():
    try:
        return Marshal.GetActiveObject("Excel.Application")
    except Exception:
        raise Exception(
            u"Không tìm thấy cửa sổ Excel đang mở.\n"
            u"Hãy mở file Excel và bôi đen vùng dữ liệu trước khi bấm 'Chọn...'."
        )


def _build_level_cache(target_doc):
    by_id = {}
    by_name = {}
    for lvl in FilteredElementCollector(target_doc).OfClass(Level):
        lid = _eid_int(lvl.Id)
        elev = float(lvl.Elevation)
        lname = _clean_str(lvl.Name)
        by_id[lid] = (lname, elev)
        if lname and lname not in by_name:
            by_name[lname] = elev
    return by_id, by_name


def get_element_level_info(target_doc, elem, level_by_id, level_by_name):
    if elem is None:
        return u"", 0.0

    try:
        lvl = getattr(elem, "Level", None)
        if lvl is not None:
            lname = _clean_str(lvl.Name)
            if lname:
                return lname, float(lvl.Elevation)
    except Exception:
        pass

    try:
        lvl_id = getattr(elem, "LevelId", None)
        if lvl_id is not None and lvl_id != ElementId.InvalidElementId:
            lid = _eid_int(lvl_id)
            if lid in level_by_id:
                return level_by_id[lid]
            lvl = target_doc.GetElement(lvl_id)
            if lvl is not None and lvl.Name:
                return _clean_str(lvl.Name), float(getattr(lvl, "Elevation", 0.0))
    except Exception:
        pass

    for bip_name in _LEVEL_BIP_NAMES:
        bip = getattr(BuiltInParameter, bip_name, None)
        if bip is None:
            continue
        try:
            p = elem.get_Parameter(bip)
            if p is None or not p.HasValue:
                continue
            if p.StorageType == StorageType.ElementId:
                eid = p.AsElementId()
                if eid is not None and eid != ElementId.InvalidElementId:
                    lid = _eid_int(eid)
                    if lid in level_by_id:
                        return level_by_id[lid]
                    lvl = target_doc.GetElement(eid)
                    if lvl is not None and lvl.Name:
                        return _clean_str(lvl.Name), float(getattr(lvl, "Elevation", 0.0))
            elif p.StorageType == StorageType.String:
                val = _clean_str(p.AsString())
                if val:
                    return val, level_by_name.get(val, 0.0)
            else:
                val = _clean_str(p.AsValueString())
                if val:
                    return val, level_by_name.get(val, 0.0)
        except Exception:
            pass

    for pname in (u"レベル", u"Level", u"階", u"階数", u"フロア"):
        try:
            p = elem.LookupParameter(pname)
            if p is not None and p.HasValue:
                val = _clean_str(p.AsString() if p.StorageType == StorageType.String else p.AsValueString())
                if val:
                    return val, level_by_name.get(val, 0.0)
        except Exception:
            pass

    return u"", 0.0


def _get_param_by_id_or_name(target_doc, elem, pid_int, field_name=None, is_type_field=False):
    if elem is None:
        return None

    target = elem
    if is_type_field:
        try:
            tid = elem.GetTypeId()
            if tid is None or tid == ElementId.InvalidElementId:
                return None
            target = target_doc.GetElement(tid)
            if target is None:
                return None
        except Exception:
            return None

    if pid_int is not None and pid_int != -1:
        if pid_int < 0:
            try:
                bip = System.Enum.ToObject(BuiltInParameter, System.Int32(pid_int))
                p = target.get_Parameter(bip)
                if p is not None:
                    return p
            except Exception:
                pass
        else:
            if field_name:
                try:
                    p = target.LookupParameter(field_name)
                    if p is not None and _eid_int(p.Id) == pid_int:
                        return p
                except Exception:
                    pass
            try:
                for p in target.Parameters:
                    if _eid_int(p.Id) == pid_int:
                        return p
            except Exception:
                pass

    if field_name:
        try:
            return target.LookupParameter(field_name)
        except Exception:
            pass
    return None


def _get_param_display_text(target_doc, p, level_by_id):
    if p is None or not p.HasValue:
        return u""
    st = p.StorageType
    if st == StorageType.String:
        return _clean_str(p.AsString())
    elif st == StorageType.Integer:
        return _clean_str(p.AsValueString()) or unicode(p.AsInteger())
    elif st == StorageType.Double:
        return _clean_str(p.AsValueString()) or unicode(p.AsDouble())
    elif st == StorageType.ElementId:
        eid = p.AsElementId()
        if eid is None or eid == ElementId.InvalidElementId:
            return u""
        eid_i = _eid_int(eid)
        if eid_i in level_by_id:
            return level_by_id[eid_i][0]
        ref_el = target_doc.GetElement(eid)
        if ref_el is not None and hasattr(ref_el, "Name"):
            return _clean_str(ref_el.Name)
        return _clean_str(p.AsValueString())
    return u""


def _eval_combined_field_text(target_doc, elem, field, level_by_id, level_by_name):
    try:
        comb_list = field.GetCombinedParameters()
        if comb_list is None or len(comb_list) == 0:
            return False, u""
        chunks = []
        for cp in comb_list:
            pid_int = _eid_int(cp.ParamId)
            if pid_int in _LEVEL_BIP_INTS:
                val_txt, _ = get_element_level_info(target_doc, elem, level_by_id, level_by_name)
            else:
                p = _get_param_by_id_or_name(target_doc, elem, pid_int, None, False)
                if p is None:
                    p = _get_param_by_id_or_name(target_doc, elem, pid_int, None, True)
                val_txt = _get_param_display_text(target_doc, p, level_by_id)
            if val_txt:
                prefix = _raw_str(getattr(cp, "Prefix", u""))
                suffix = _raw_str(getattr(cp, "Suffix", u""))
                sep = _raw_str(getattr(cp, "Separator", u""))
                chunks.append((prefix + val_txt + suffix, sep))
        if not chunks:
            return True, u""
        out = []
        last_idx = len(chunks) - 1
        for i, (text_part, sep) in enumerate(chunks):
            out.append(text_part)
            if i < last_idx:
                out.append(sep)
        return True, _clean_str(u"".join(out))
    except Exception:
        return False, u""


def get_room_name_fallback(elem):
    if elem is None:
        return u""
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
    if _ROOM_NAME_BIP is not None:
        try:
            p2 = elem.get_Parameter(_ROOM_NAME_BIP)
            if p2 and p2.HasValue and p2.StorageType == StorageType.String:
                val = _clean_str(p2.AsString())
                if val:
                    return val
        except Exception:
            pass
    return u""


def get_existing_param_raw(elem, param_name):
    if elem is None:
        return u""
    p = elem.LookupParameter(param_name)
    if p and p.HasValue and p.StorageType == StorageType.String:
        val = p.AsString()
        if val is not None:
            return unicode(val)
    return u""


def get_group_param_state(elements, param_name):
    norm_vals = []
    for el in elements:
        norm_vals.append(_normalize_newlines(get_existing_param_raw(el, param_name)))
    if not norm_vals:
        return u"", False
    first = norm_vals[0]
    for v in norm_vals[1:]:
        if v != first:
            return u"", True
    return first, False


def _is_level_field(field):
    if field is None:
        return False
    pid_int = _eid_int(field.ParameterId)
    if pid_int in _LEVEL_BIP_INTS:
        return True
    fname = _clean_str(field.GetName())
    heading = _clean_str(field.ColumnHeading)
    for txt in (fname, heading):
        if not txt:
            continue
        low = _normalize_search(txt)
        if low in (u"レベル", u"level", u"階", u"階数", u"フロア"):
            return True
        if (u"レベル" in low or u"level" in low) and not any(
            bad in low for bad in (u"オフセット", u"offset", u"高さ", u"height", u"上部", u"upper", u"top")
        ):
            return True
    return False


def _detect_room_name_column(visible_fields, room_param_id_int):
    """
    Detect the exact visible column in the active ViewSchedule that displays Room Name.
    Priority:
      1. ROOM_NAME_PARAM ('面積 エリア 室名') by name/heading/paramId or inside CombinedParameter
      2. BuiltInParameter.ROOM_NAME ('名前' / 'Name') or inside CombinedParameter
      3. Visible column whose name/heading contains room-name keywords ('室名', '部屋名', 'エリア名', '名前', 'name')
    Returns (col_idx, field) or (None, None).
    """
    best = None
    best_tier = 99

    for col_idx, f in visible_fields:
        f_name = _clean_str(f.GetName())
        f_head = _clean_str(f.ColumnHeading)
        if f_name in _CALC_PARAM_NAMES or f_head in _CALC_PARAM_NAMES:
            continue
        if _is_level_field(f):
            continue

        f_pid = _eid_int(f.ParameterId)
        tier = None

        # Tier 1: exact match to ROOM_NAME_PARAM
        if f_name == ROOM_NAME_PARAM or f_head == ROOM_NAME_PARAM or (room_param_id_int is not None and f_pid == room_param_id_int):
            tier = 1
        elif f.FieldType == ScheduleFieldType.CombinedParameter:
            try:
                comb_pids = set(_eid_int(cp.ParamId) for cp in f.GetCombinedParameters())
                if room_param_id_int is not None and room_param_id_int in comb_pids:
                    tier = 1
                elif _ROOM_NAME_BIP_INT is not None and _ROOM_NAME_BIP_INT in comb_pids:
                    tier = 2
            except Exception:
                pass

        # Tier 2: BuiltInParameter.ROOM_NAME
        if tier is None and _ROOM_NAME_BIP_INT is not None and f_pid == _ROOM_NAME_BIP_INT:
            tier = 2

        # Tier 3: Keyword match
        if tier is None:
            combined_label = _normalize_search(f_name + u" " + f_head)
            if any(kw in combined_label for kw in (u"室名", u"部屋名", u"エリア名", u"room name", u"area name")):
                tier = 3
            elif _normalize_search(f_name) in (u"名前", u"name") or _normalize_search(f_head) in (u"名前", u"name"):
                tier = 4

        if tier is not None and tier < best_tier:
            best_tier = tier
            best = (col_idx, f)
            if best_tier == 1:
                break

    if best is not None:
        return best
    return None, None


def _get_field_display_and_sort_value(target_doc, elem, field, level_by_id, level_by_name):
    """Returns (resolved_bool, display_text, group_key, sort_key)."""
    if field is None or elem is None:
        return False, u"", None, (0, ((0, 0),))

    if _is_level_field(field):
        lname, elev = get_element_level_info(target_doc, elem, level_by_id, level_by_name)
        if lname:
            return True, lname, _normalize_match_key(lname), (1, elev, _natural_sort_key(lname))
        return True, u"", u"", (0, 0.0, ((0, 0),))

    try:
        if field.FieldType == ScheduleFieldType.CombinedParameter:
            ok, disp = _eval_combined_field_text(target_doc, elem, field, level_by_id, level_by_name)
            if not ok:
                return False, u"", None, (0, ((0, 0),))
            if not disp:
                return True, u"", u"", (0, ((0, 0),))
            return True, disp, _normalize_match_key(disp), (1, _natural_sort_key(disp))
    except Exception:
        pass

    is_type_field = False
    try:
        is_type_field = (field.FieldType == ScheduleFieldType.ElementType)
    except Exception:
        pass

    pid_int = _eid_int(field.ParameterId)
    fname = _clean_str(field.GetName())
    p = _get_param_by_id_or_name(target_doc, elem, pid_int, fname, is_type_field)
    if p is None:
        return False, u"", None, (0, ((0, 0),))

    if not p.HasValue:
        return True, u"", u"", (0, ((0, 0),))

    st = p.StorageType
    if st == StorageType.String:
        raw = p.AsString() or u""
        disp = _clean_str(raw)
        if not disp:
            return True, u"", u"", (0, ((0, 0),))
        return True, disp, _normalize_match_key(disp), (1, _natural_sort_key(disp))
    elif st == StorageType.Integer:
        iv = int(p.AsInteger())
        disp = _clean_str(p.AsValueString()) or unicode(iv)
        return True, disp, iv, (1, float(iv))
    elif st == StorageType.Double:
        dv = float(p.AsDouble())
        disp = _clean_str(p.AsValueString()) or unicode(dv)
        return True, disp, round(dv, 6), (1, dv)
    elif st == StorageType.ElementId:
        eid = p.AsElementId()
        if eid is None or eid == ElementId.InvalidElementId:
            return True, u"", u"", (0, ((0, 0),))
        eid_i = _eid_int(eid)
        if eid_i in level_by_id:
            lname, elev = level_by_id[eid_i]
            return True, lname, _normalize_match_key(lname), (1, elev, _natural_sort_key(lname))
        ref_el = target_doc.GetElement(eid)
        name = _clean_str(ref_el.Name) if (ref_el is not None and hasattr(ref_el, "Name")) else _clean_str(p.AsValueString())
        return True, name, eid_i, (1, _natural_sort_key(name))

    return True, u"", u"", (0, ((0, 0),))


def _get_schedule_cell_text(schedule, body, r, c):
    try:
        txt = schedule.GetCellText(SectionType.Body, r, c)
        if txt is not None:
            return _clean_str(txt)
    except Exception:
        pass
    try:
        txt = body.GetCellText(r, c)
        if txt is not None:
            return _clean_str(txt)
    except Exception:
        pass
    return u""


def _is_horizontally_merged(body, r, c):
    try:
        mc = body.GetMergedCell(r, c)
        if mc is not None and mc.Right > mc.Left:
            return True
    except Exception:
        pass
    return False


def _normalize_cell_compare(txt):
    if not txt:
        return u""
    return _normalize_newlines(txt).strip()


def get_schedule_ordered_rows(target_doc, schedule):
    """
    Returns list of dicts in the EXACT display order and with the EXACT room name
    displayed in the active ViewSchedule:
      {
        "elements": [Element, ...],
        "level_name": unicode,
        "level_names": [unicode, ...],
        "room_name": unicode,
      }
    """
    level_by_id, level_by_name = _build_level_cache(target_doc)
    level_norm_map = {}
    for ln in level_by_name.keys():
        level_norm_map[_normalize_match_key(ln)] = ln

    visible_elems = list(FilteredElementCollector(target_doc, schedule.Id).WhereElementIsNotElementType())
    if not visible_elems:
        return []

    sched_def = schedule.Definition
    is_itemized = bool(sched_def.IsItemized)
    sort_group_fields = list(sched_def.GetSortGroupFields())
    field_order = list(sched_def.GetFieldOrder())

    sample_el = visible_elems[0]
    room_param = sample_el.LookupParameter(ROOM_NAME_PARAM)
    room_param_id_int = _eid_int(room_param.Id) if room_param is not None else None

    visible_fields = []
    level_col_idx = None
    col_idx = 0
    for fid in field_order:
        f = sched_def.GetField(fid)
        if f.IsHidden:
            continue
        visible_fields.append((col_idx, f))
        if level_col_idx is None and _is_level_field(f):
            level_col_idx = col_idx
        col_idx += 1

    room_col_idx, room_field = _detect_room_name_column(visible_fields, room_param_id_int)

    # Extract each element's room name using the Schedule's actual room field first
    room_elems = []
    for el in visible_elems:
        r_name = u""
        if room_field is not None:
            ok, disp, _, _ = _get_field_display_and_sort_value(target_doc, el, room_field, level_by_id, level_by_name)
            if ok and disp:
                r_name = disp
        if not r_name:
            r_name = get_room_name_fallback(el)
        if r_name:
            room_elems.append((el, r_name))

    if not room_elems:
        return []

    # Pre-resolve sort/group ScheduleField objects
    sg_field_objs = []
    for sgf in sort_group_fields:
        try:
            f = sched_def.GetField(sgf.FieldId)
            is_desc = (sgf.SortOrder == ScheduleSortOrder.Descending)
            sg_field_objs.append((f, is_desc))
        except Exception:
            pass

    # Step 1: Partition elements into exact schedule row groups (disjoint!)
    raw_groups = []
    if is_itemized:
        for idx, (el, r_name) in enumerate(room_elems):
            raw_groups.append(([el], r_name, idx))
    else:
        grouped_map = {}
        grouped_order = []
        for idx, (el, r_name) in enumerate(room_elems):
            lvl_name, _ = get_element_level_info(target_doc, el, level_by_id, level_by_name)
            if sg_field_objs:
                g_key_parts = []
                any_unresolved = False
                for f, _ in sg_field_objs:
                    resolved, _, g_val, _ = _get_field_display_and_sort_value(target_doc, el, f, level_by_id, level_by_name)
                    if resolved:
                        g_key_parts.append(g_val)
                    else:
                        any_unresolved = True
                if any_unresolved or not g_key_parts:
                    g_key_parts.append(_normalize_match_key(lvl_name))
                    g_key_parts.append(_normalize_match_key(r_name))
                g_key = tuple(g_key_parts)
            else:
                g_key = (_normalize_match_key(lvl_name), _normalize_match_key(r_name))

            if g_key not in grouped_map:
                grouped_map[g_key] = ([], r_name, idx)
                grouped_order.append(g_key)
            grouped_map[g_key][0].append(el)

        for g_key in grouped_order:
            raw_groups.append(grouped_map[g_key])

    # Step 2: Build metadata + SortGroupFields sort_key + visible column cache for each group
    groups = []
    for el_list, r_name, orig_idx in raw_groups:
        first_el = el_list[0]

        lvl_seen = {}
        for el in el_list:
            ln, elev = get_element_level_info(target_doc, el, level_by_id, level_by_name)
            if ln and ln not in lvl_seen:
                lvl_seen[ln] = elev
                level_norm_map[_normalize_match_key(ln)] = ln
        sorted_lvls = sorted(lvl_seen.keys(), key=lambda x: (lvl_seen[x], _natural_sort_key(x)))
        lvl_display = u", ".join(sorted_lvls) if sorted_lvls else u""

        sort_key_parts = []
        for f, is_desc in sg_field_objs:
            resolved, _, _, s_val = _get_field_display_and_sort_value(target_doc, first_el, f, level_by_id, level_by_name)
            if not resolved:
                s_val = (0, ((0, 0),))
            sort_key_parts.append(_DescKey(s_val) if is_desc else s_val)
        sort_key_parts.append(_eid_int(first_el.Id))
        sort_key_parts.append(orig_idx)

        col_texts = {}
        for c_idx, f in visible_fields:
            vals = []
            all_resolved = True
            for el in el_list:
                resolved, disp, _, _ = _get_field_display_and_sort_value(target_doc, el, f, level_by_id, level_by_name)
                if not resolved:
                    all_resolved = False
                    break
                vals.append(_normalize_cell_compare(disp))
            if all_resolved and vals:
                first_v = vals[0]
                if all(v == first_v for v in vals[1:]):
                    col_texts[c_idx] = first_v
                else:
                    col_texts[c_idx] = u""

        groups.append({
            "elements": el_list,
            "level_name": lvl_display,
            "level_names": sorted_lvls,
            "level_norms": set(_normalize_match_key(x) for x in sorted_lvls),
            "room_name": r_name,
            "room_norm": _normalize_match_key(r_name),
            "sort_key": tuple(sort_key_parts),
            "col_texts": col_texts,
        })

    # Pre-sort by Revit's SortGroupFields (handles ties & hidden sort columns accurately)
    groups.sort(key=lambda g: g["sort_key"])

    # Step 3: Read rendered Schedule body rows via ViewSchedule.GetCellText (exact visual order & room name)
    table_data = schedule.GetTableData()
    body = table_data.GetSectionData(SectionType.Body)
    num_cols = body.NumberOfColumns
    num_rows = body.NumberOfRows

    # Fallback header detection if room_col_idx wasn't resolved via visible_fields
    if room_col_idx is None and num_cols > 0 and num_rows > 0:
        for c in range(num_cols):
            for r in range(min(4, num_rows)):
                ct = _get_schedule_cell_text(schedule, body, r, c)
                if ct == ROOM_NAME_PARAM or any(kw in _normalize_search(ct) for kw in (u"室名", u"部屋名", u"エリア名", u"room name")):
                    room_col_idx = c
                    break
            if room_col_idx is not None:
                break

    col_headers_norm = {}
    for c_idx, f in visible_fields:
        hdrs = set()
        for raw_h in (f.ColumnHeading, f.GetName()):
            nh = _normalize_match_key(raw_h)
            if nh:
                hdrs.add(nh)
        col_headers_norm[c_idx] = hdrs

    start_row = body.FirstRowNumber if hasattr(body, "FirstRowNumber") else 0
    end_row = (body.LastRowNumber + 1) if hasattr(body, "LastRowNumber") else num_rows
    end_row = min(end_row, num_rows)

    ordered_groups = []
    used_indices = set()

    indices_by_room_exact = {}
    indices_by_room_norm = {}
    for gi, g in enumerate(groups):
        indices_by_room_exact.setdefault(g["room_name"], []).append(gi)
        indices_by_room_norm.setdefault(g["room_norm"], []).append(gi)

    current_header_level = u""

    if num_cols > 0 and end_row > start_row and (room_col_idx is not None or level_col_idx is not None):
        for r in range(start_row, end_row):
            row_cells = [_get_schedule_cell_text(schedule, body, r, c) for c in range(num_cols)]
            if not any(row_cells):
                continue

            # Skip column header rows near top
            if sched_def.ShowHeaders and r < start_row + 4:
                hdr_matches = 0
                non_empty_cnt = 0
                for c_idx, hdr_set in col_headers_norm.items():
                    if c_idx < num_cols and row_cells[c_idx]:
                        non_empty_cnt += 1
                        if _normalize_match_key(row_cells[c_idx]) in hdr_set:
                            hdr_matches += 1
                if non_empty_cnt > 0 and (
                    hdr_matches == non_empty_cnt
                    or (hdr_matches >= 2 and hdr_matches * 2 >= non_empty_cnt)
                ):
                    continue

            # Detect horizontally merged group header / footer / grand total banner rows
            if num_cols > 1 and (
                _is_horizontally_merged(body, r, 0)
                or (room_col_idx is not None and room_col_idx < num_cols and _is_horizontally_merged(body, r, room_col_idx))
            ):
                first_txt_norm = _normalize_match_key(row_cells[0])
                if first_txt_norm in level_norm_map:
                    current_header_level = level_norm_map[first_txt_norm]
                continue

            # Detect single-column group header row (only col 0 populated with Level name)
            if num_cols > 1 and row_cells[0] and not any(row_cells[1:]):
                first_txt_norm = _normalize_match_key(row_cells[0])
                if first_txt_norm in level_norm_map and room_col_idx != 0:
                    current_header_level = level_norm_map[first_txt_norm]
                    continue

            # Match candidate element groups for this Schedule row
            r_room = u""
            if room_col_idx is not None and room_col_idx < num_cols:
                r_room = row_cells[room_col_idx]
                if not r_room:
                    continue
                candidates = [gi for gi in indices_by_room_exact.get(r_room, []) if gi not in used_indices]
                if not candidates:
                    r_room_norm = _normalize_match_key(r_room)
                    candidates = [gi for gi in indices_by_room_norm.get(r_room_norm, []) if gi not in used_indices]
                if not candidates:
                    continue
            else:
                candidates = [gi for gi in range(len(groups)) if gi not in used_indices]
                if not candidates:
                    break

            # Narrow candidates by visible Level column or active Level group header
            effective_lvl = u""
            if level_col_idx is not None and level_col_idx < num_cols and row_cells[level_col_idx]:
                effective_lvl = row_cells[level_col_idx]
            elif current_header_level:
                effective_lvl = current_header_level

            if effective_lvl:
                eff_norm = _normalize_match_key(effective_lvl)
                lvl_matched = [
                    gi for gi in candidates
                    if groups[gi]["level_name"] == effective_lvl
                    or effective_lvl in groups[gi]["level_names"]
                    or eff_norm in groups[gi]["level_norms"]
                ]
                if lvl_matched:
                    candidates = lvl_matched

            # Pick best candidate using all other visible columns (tie-broken by SortGroupFields pre-sort)
            best_gi = candidates[0]
            if len(candidates) > 1:
                best_score = None
                for gi in candidates:
                    score = 0
                    g_cols = groups[gi]["col_texts"]
                    for c_idx, expected in g_cols.items():
                        if c_idx >= num_cols:
                            continue
                        actual = _normalize_cell_compare(row_cells[c_idx])
                        if actual == expected:
                            score += 2 if actual else 1
                        elif _normalize_match_key(actual) == _normalize_match_key(expected) and actual:
                            score += 1
                        elif actual and expected:
                            score -= 2
                    if best_score is None or score > best_score:
                        best_score = score
                        best_gi = gi

            used_indices.add(best_gi)
            matched = dict(groups[best_gi])
            # Always display the exact room name text as shown in the active Schedule
            if r_room:
                matched["room_name"] = r_room
            if not matched["level_name"] and effective_lvl:
                matched["level_name"] = effective_lvl
                matched["level_names"] = [effective_lvl]
            ordered_groups.append(matched)

    # Append any remaining unmatched groups in SortGroupFields order
    for gi, g in enumerate(groups):
        if gi not in used_indices:
            ordered_groups.append(g)

    return ordered_groups


def _set_param_for_element_ids(target_doc, element_ids, param_name, new_val):
    updated = 0
    val_to_set = _normalize_newlines(new_val)
    for eid in element_ids:
        el = target_doc.GetElement(eid)
        if el is None:
            continue
        param = el.LookupParameter(param_name)
        if param is not None and not param.IsReadOnly and param.StorageType == StorageType.String:
            current_val = _normalize_newlines(param.AsString() or u"")
            if val_to_set != current_val:
                param.Set(val_to_set)
                updated += 1
    return updated


def get_schedules_on_sheet(target_doc, sheet):
    instances = list(
        FilteredElementCollector(target_doc, sheet.Id)
        .OfClass(ScheduleSheetInstance)
        .WhereElementIsNotElementType()
    )
    seen_ids = set()
    schedules = []
    for inst in instances:
        try:
            if getattr(inst, "IsTitleblockRevisionSchedule", False):
                continue
        except Exception:
            pass
        sid = inst.ScheduleId
        if sid is None or sid == ElementId.InvalidElementId:
            continue
        sid_int = _eid_int(sid)
        if sid_int in seen_ids:
            continue
        sched = target_doc.GetElement(sid)
        if isinstance(sched, ViewSchedule) and not sched.IsTemplate:
            if getattr(sched, "IsTitleblockRevisionSchedule", False):
                continue
            if getattr(sched, "IsInternalKeynoteSchedule", False):
                continue
            seen_ids.add(sid_int)
            schedules.append(sched)

    schedules.sort(key=lambda s: _natural_sort_key(_clean_str(s.Name)))
    return schedules


def get_preselected_schedule_id_on_sheet(target_doc, sheet):
    try:
        uidoc = revit.uidoc
        if uidoc is None:
            return None
        sel_ids = uidoc.Selection.GetElementIds()
        if not sel_ids:
            return None
        for eid in sel_ids:
            el = target_doc.GetElement(eid)
            if isinstance(el, ScheduleSheetInstance) and el.OwnerViewId == sheet.Id:
                if not getattr(el, "IsTitleblockRevisionSchedule", False):
                    return _eid_int(el.ScheduleId)
    except Exception:
        pass
    return None


def inspect_schedule_for_lvs(target_doc, schedule):
    """Returns (ordered_rows, missing_params, row_payloads)."""
    ordered_rows = get_schedule_ordered_rows(target_doc, schedule)
    sample_elem = None
    for row_data in ordered_rows:
        if row_data["elements"]:
            sample_elem = row_data["elements"][0]
            break

    if sample_elem is None:
        try:
            for el in FilteredElementCollector(target_doc, schedule.Id).WhereElementIsNotElementType():
                sample_elem = el
                break
        except Exception:
            sample_elem = None

    target_params = [PARAM_1_NAME, PARAM_2_NAME, PARAM_3_NAME]
    if sample_elem is None:
        missing_params = []
    else:
        missing_params = [p for p in target_params if sample_elem.LookupParameter(p) is None]

    row_payloads = []
    if not missing_params and ordered_rows:
        for row_data in ordered_rows:
            el_list = row_data["elements"]
            p1_val, p1_var = get_group_param_state(el_list, PARAM_1_NAME)
            p2_val, p2_var = get_group_param_state(el_list, PARAM_2_NAME)
            p3_val, p3_var = get_group_param_state(el_list, PARAM_3_NAME)
            row_payloads.append({
                "element_ids": [el.Id for el in el_list],
                "level_name": row_data["level_name"],
                "level_names": row_data["level_names"],
                "room_name": row_data["room_name"],
                "p1_val": p1_val,
                "p1_var": p1_var,
                "p2_val": p2_val,
                "p2_var": p2_var,
                "p3_val": p3_val,
                "p3_var": p3_var,
            })

    return ordered_rows, missing_params, row_payloads


class RevitActionEventHandler(IExternalEventHandler):
    def __init__(self):
        self.pending_payload = None

    def Execute(self, uiapp):
        payload = self.pending_payload
        self.pending_payload = None
        if not payload:
            return

        action = payload.get("action")
        target_doc = payload.get("doc")
        on_done = payload.get("on_done")

        if target_doc is None or not target_doc.IsValidObject:
            if action == "load":
                on_done(False, None, [], [], u"Tài liệu Revit đã đóng hoặc không còn hợp lệ.")
            else:
                on_done(False, 0, 0, u"Tài liệu Revit đã đóng hoặc không còn hợp lệ.", [])
            return

        if action == "load":
            sched_id = payload.get("schedule_id")
            try:
                sched = target_doc.GetElement(sched_id)
                if not isinstance(sched, ViewSchedule):
                    on_done(False, None, [], [], u"Schedule đã bị xóa hoặc không còn hợp lệ.")
                    return
                _, missing_params, row_payloads = inspect_schedule_for_lvs(target_doc, sched)
                on_done(True, sched.Name, missing_params, row_payloads, None)
            except Exception as ex:
                on_done(False, None, [], [], unicode(ex))
            return

        if action == "apply":
            dirty_ops = payload.get("dirty_ops", [])
            updated_cells = 0
            updated_params = 0
            saved_records = []

            t = Transaction(target_doc, u"Nhập dữ liệu Excel vào Schedule (chỉ ô đã sửa)")
            t.Start()
            try:
                for op in dirty_ops:
                    row_item = op["row_item"]
                    p1 = op["p1"]
                    p2 = op["p2"]
                    p3 = op["p3"]

                    if p1 is not None:
                        updated_cells += 1
                        updated_params += _set_param_for_element_ids(target_doc, row_item.ElementIds, PARAM_1_NAME, p1)
                    if p2 is not None:
                        updated_cells += 1
                        updated_params += _set_param_for_element_ids(target_doc, row_item.ElementIds, PARAM_2_NAME, p2)
                    if p3 is not None:
                        updated_cells += 1
                        updated_params += _set_param_for_element_ids(target_doc, row_item.ElementIds, PARAM_3_NAME, p3)

                    saved_records.append((row_item, p1 is not None, p2 is not None, p3 is not None))

                t.Commit()
            except Exception as ex:
                if t.HasStarted():
                    t.RollBack()
                on_done(False, 0, 0, unicode(ex), [])
                return

            on_done(True, updated_cells, updated_params, None, saved_records)

    def GetName(self):
        return "LVS Revit Action Handler"


def main():
    global _ACTIVE_WIN

    target_doc = revit.doc
    if target_doc is None:
        return

    active_view = target_doc.ActiveView
    is_schedule_view = isinstance(active_view, ViewSchedule)
    is_sheet_view = isinstance(active_view, ViewSheet)

    if not is_schedule_view and not is_sheet_view:
        MessageBox.Show(
            u"Vui lòng mở bảng thống kê (Schedule) hoặc bản vẽ (Sheet) chứa Schedule cần điền dữ liệu trước khi chạy tool.",
            u"Cảnh báo",
            MessageBoxButton.OK,
            MessageBoxImage.Warning
        )
        return

    # Đóng cửa sổ tool cũ nếu đang mở để tránh trùng lặp
    if _ACTIVE_WIN is not None:
        try:
            _ACTIVE_WIN.Close()
        except Exception:
            pass
        _ACTIVE_WIN = None

    sheet_schedules = []
    initial_sched_idx = 0
    initial_missing = []
    initial_payloads = []

    if is_schedule_view:
        ordered_rows, initial_missing, initial_payloads = inspect_schedule_for_lvs(target_doc, active_view)
        if not ordered_rows and not initial_missing:
            MessageBox.Show(
                u"Không tìm thấy phòng nào trong Schedule hiện hành.",
                u"Thông báo",
                MessageBoxButton.OK,
                MessageBoxImage.Information
            )
            return
        if initial_missing:
            MessageBox.Show(
                u"Không tìm thấy các biến sau trên đối tượng của Schedule này:\n- {0}".format(u"\n- ".join(initial_missing)),
                u"Lỗi biến",
                MessageBoxButton.OK,
                MessageBoxImage.Error
            )
            return
        sheet_schedules = [active_view]
        initial_sched_idx = 0
    else:
        sheet_schedules = get_schedules_on_sheet(target_doc, active_view)
        if not sheet_schedules:
            MessageBox.Show(
                u"Không tìm thấy bảng thống kê (Schedule) nào được đặt trên Sheet hiện hành.",
                u"Thông báo",
                MessageBoxButton.OK,
                MessageBoxImage.Information
            )
            return

        preselected_sid = get_preselected_schedule_id_on_sheet(target_doc, active_view)
        chosen_idx = None
        if preselected_sid is not None:
            for idx, s in enumerate(sheet_schedules):
                if _eid_int(s.Id) == preselected_sid:
                    chosen_idx = idx
                    break

        if chosen_idx is not None:
            _, initial_missing, initial_payloads = inspect_schedule_for_lvs(target_doc, sheet_schedules[chosen_idx])
            initial_sched_idx = chosen_idx
        else:
            # Ưu tiên chọn mặc định Schedule đầu tiên trên Sheet có đủ 3 biến và có dòng dữ liệu
            fallback_compat = None
            cached_first = None
            for idx, s in enumerate(sheet_schedules):
                rows_s, miss_s, payloads_s = inspect_schedule_for_lvs(target_doc, s)
                if idx == 0:
                    cached_first = (miss_s, payloads_s)
                if not miss_s and payloads_s:
                    initial_sched_idx = idx
                    initial_missing = miss_s
                    initial_payloads = payloads_s
                    fallback_compat = None
                    break
                if not miss_s and fallback_compat is None:
                    fallback_compat = (idx, miss_s, payloads_s)
            else:
                if fallback_compat is not None:
                    initial_sched_idx, initial_missing, initial_payloads = fallback_compat
                elif cached_first is not None:
                    initial_sched_idx = 0
                    initial_missing, initial_payloads = cached_first

    # Tạo ExternalEvent ngay trong API context để đọc/ghi dữ liệu an toàn từ cửa sổ Modeless
    revit_handler = RevitActionEventHandler()
    revit_event = ExternalEvent.Create(revit_handler)

    win = XamlReader.Parse(XAML_UI)
    try:
        WindowInteropHelper(win).Owner = Process.GetCurrentProcess().MainWindowHandle
    except Exception:
        pass

    txt_schedule_info = win.FindName("txtScheduleInfo")
    pnl_sheet_schedule = win.FindName("pnlSheetSchedule")
    txt_sheet_info = win.FindName("txtSheetInfo")
    cmb_schedule_selector = win.FindName("cmbScheduleSelector")
    txt_sheet_schedule_count = win.FindName("txtSheetScheduleCount")
    txt_filter_count = win.FindName("txtFilterCount")
    txt_dirty_summary = win.FindName("txtDirtySummary")
    cmb_level_filter = win.FindName("cmbLevelFilter")
    txt_room_filter = win.FindName("txtRoomFilter")
    chk_only_dirty = win.FindName("chkOnlyDirty")
    btn_clear_filter = win.FindName("btnClearFilter")
    dg_rows = win.FindName("dgRows")
    btn_finish = win.FindName("btnFinish")

    obs_items = ObservableCollection[RoomRowItem]()

    sheet_schedule_ids = [s.Id for s in sheet_schedules]
    sheet_schedule_names = [s.Name for s in sheet_schedules]

    state = {
        "closed": False,
        "busy": False,
        "last_saved_msg": u"",
        "suppress_filter": False,
        "suppress_sched_change": False,
        "current_sched_idx": initial_sched_idx,
        "current_sched_name": sheet_schedule_names[initial_sched_idx],
        "has_valid_schedule": True,
    }

    if is_sheet_view:
        txt_schedule_info.Visibility = Visibility.Collapsed
        pnl_sheet_schedule.Visibility = Visibility.Visible
        sheet_num = _clean_str(getattr(active_view, "SheetNumber", u""))
        sheet_name = _clean_str(active_view.Name)
        txt_sheet_info.Text = u"Sheet: {0}".format(sheet_num or sheet_name)
        txt_sheet_info.ToolTip = u"{0} - {1}".format(sheet_num, sheet_name) if (sheet_num and sheet_name) else (sheet_num or sheet_name)
        state["suppress_sched_change"] = True
        for s_name in sheet_schedule_names:
            cmb_schedule_selector.Items.Add(s_name)
        cmb_schedule_selector.SelectedIndex = initial_sched_idx
        state["suppress_sched_change"] = False
    else:
        txt_schedule_info.Visibility = Visibility.Visible
        pnl_sheet_schedule.Visibility = Visibility.Collapsed

    collection_view = CollectionViewSource.GetDefaultView(obs_items)

    filter_state = {
        "level": ALL_LEVELS_LABEL,
        "room": u"",
        "only_dirty": False,
    }

    def filter_predicate(item):
        sel_lvl = filter_state["level"]
        if sel_lvl and sel_lvl != ALL_LEVELS_LABEL:
            if sel_lvl == NO_LEVEL_LABEL:
                if item.LevelNames:
                    return False
            else:
                if sel_lvl not in item.LevelNames:
                    return False

        room_kw = filter_state["room"]
        if room_kw and room_kw not in item._room_name_search:
            return False

        if filter_state["only_dirty"] and not item.HasAnyDirty:
            return False

        return True

    collection_view.Filter = System.Predicate[System.Object](filter_predicate)
    dg_rows.ItemsSource = collection_view

    def update_dirty_summary():
        if state["closed"]:
            return
        if not state["has_valid_schedule"]:
            return
        dirty_cells = sum(item.DirtyCount for item in obs_items)
        dirty_rows = sum(1 for item in obs_items if item.HasAnyDirty)
        if dirty_cells == 0:
            if state["last_saved_msg"]:
                txt_dirty_summary.Text = state["last_saved_msg"]
                txt_dirty_summary.Foreground = _STATUS_BRUSH_SUCCESS
            else:
                txt_dirty_summary.Text = u"Chưa có ô nào thay đổi"
                txt_dirty_summary.Foreground = _STATUS_BRUSH_NORMAL
        else:
            txt_dirty_summary.Text = u"Đã sửa: {0} ô ({1} dòng) — chỉ các ô này sẽ được cập nhật khi bấm FINISH".format(
                dirty_cells, dirty_rows
            )
            txt_dirty_summary.Foreground = _STATUS_BRUSH_DIRTY

    def refresh_filter():
        if state["closed"] or state["suppress_filter"]:
            return
        sel = cmb_level_filter.SelectedItem
        filter_state["level"] = unicode(sel) if sel is not None else ALL_LEVELS_LABEL
        filter_state["room"] = _normalize_search(_clean_str(txt_room_filter.Text))
        filter_state["only_dirty"] = bool(chk_only_dirty.IsChecked)
        try:
            collection_view.Refresh()
        except Exception:
            pass
        visible_cnt = sum(1 for _ in collection_view)
        txt_filter_count.Text = u"Hiển thị: {0} / {1} dòng".format(visible_cnt, len(obs_items))

    def on_dirty_changed_wrapper():
        state["last_saved_msg"] = u""
        update_dirty_summary()
        if filter_state["only_dirty"]:
            refresh_filter()

    def populate_ui_with_schedule(sched_name, missing_params, row_payloads):
        state["current_sched_name"] = sched_name or u""
        state["last_saved_msg"] = u""
        state["suppress_filter"] = True
        try:
            obs_items.Clear()
            cmb_level_filter.Items.Clear()
            txt_room_filter.Text = u""
            chk_only_dirty.IsChecked = False

            level_options = [ALL_LEVELS_LABEL]
            seen_levels = set()
            has_no_level = False

            if not missing_params and row_payloads:
                for p in row_payloads:
                    lvl_list = p["level_names"]
                    if lvl_list:
                        for ln in lvl_list:
                            if ln not in seen_levels:
                                seen_levels.add(ln)
                                level_options.append(ln)
                    else:
                        has_no_level = True

                    obs_items.Add(
                        RoomRowItem(
                            p["element_ids"],
                            p["level_name"],
                            lvl_list,
                            p["room_name"],
                            p["p1_val"],
                            p["p2_val"],
                            p["p3_val"],
                            p["p1_var"],
                            p["p2_var"],
                            p["p3_var"],
                            on_dirty_changed=on_dirty_changed_wrapper
                        )
                    )

            if has_no_level:
                level_options.append(NO_LEVEL_LABEL)

            for opt in level_options:
                cmb_level_filter.Items.Add(opt)
            cmb_level_filter.SelectedIndex = 0
        finally:
            state["suppress_filter"] = False

        if is_sheet_view:
            txt_sheet_schedule_count.Text = u"({0} dòng)".format(len(obs_items))
        else:
            txt_schedule_info.Text = u"Schedule: {0} ({1} dòng)".format(state["current_sched_name"], len(obs_items))

        if missing_params:
            state["has_valid_schedule"] = False
            btn_finish.IsEnabled = False
            txt_dirty_summary.Text = u"Schedule này thiếu biến: {0}".format(u", ".join(missing_params))
            txt_dirty_summary.Foreground = _STATUS_BRUSH_DIRTY
        elif not row_payloads:
            state["has_valid_schedule"] = False
            btn_finish.IsEnabled = False
            txt_dirty_summary.Text = u"Schedule này không có dòng phòng nào."
            txt_dirty_summary.Foreground = _STATUS_BRUSH_NORMAL
        else:
            state["has_valid_schedule"] = True
            btn_finish.IsEnabled = True
            update_dirty_summary()

        refresh_filter()

    populate_ui_with_schedule(sheet_schedule_names[initial_sched_idx], initial_missing, initial_payloads)

    def on_filter_changed(sender, e):
        refresh_filter()

    def on_clear_filter(sender, e):
        state["suppress_filter"] = True
        try:
            cmb_level_filter.SelectedIndex = 0
            txt_room_filter.Text = u""
            chk_only_dirty.IsChecked = False
        finally:
            state["suppress_filter"] = False
        refresh_filter()

    def set_busy_ui(is_busy):
        state["busy"] = is_busy
        if state["closed"]:
            return
        if is_sheet_view:
            cmb_schedule_selector.IsEnabled = not is_busy
        btn_finish.IsEnabled = (not is_busy) and state["has_valid_schedule"]

    def on_schedule_load_done(ok, sched_name, missing_params, row_payloads, err_msg):
        if state["closed"]:
            return
        state["busy"] = False
        if is_sheet_view:
            cmb_schedule_selector.IsEnabled = True

        if not ok:
            state["has_valid_schedule"] = False
            btn_finish.IsEnabled = False
            MessageBox.Show(
                u"Lỗi khi đọc Schedule:\n{0}".format(err_msg or u""),
                u"Lỗi",
                MessageBoxButton.OK,
                MessageBoxImage.Error
            )
            return

        populate_ui_with_schedule(sched_name, missing_params, row_payloads)

    def on_schedule_selection_changed(sender, e):
        if state["closed"] or state["suppress_sched_change"]:
            return
        new_idx = cmb_schedule_selector.SelectedIndex
        if new_idx < 0 or new_idx >= len(sheet_schedule_ids) or new_idx == state["current_sched_idx"]:
            return
        if state["busy"]:
            state["suppress_sched_change"] = True
            cmb_schedule_selector.SelectedIndex = state["current_sched_idx"]
            state["suppress_sched_change"] = False
            return

        dirty_cells = sum(item.DirtyCount for item in obs_items)
        if dirty_cells > 0:
            res = MessageBox.Show(
                u"Có {0} ô đã sửa chưa bấm FINISH.\nBạn có muốn chuyển sang Schedule khác và bỏ các thay đổi chưa lưu không?".format(dirty_cells),
                u"Xác nhận chuyển Schedule",
                MessageBoxButton.YesNo,
                MessageBoxImage.Question
            )
            if res != MessageBoxResult.Yes:
                state["suppress_sched_change"] = True
                cmb_schedule_selector.SelectedIndex = state["current_sched_idx"]
                state["suppress_sched_change"] = False
                return

        state["current_sched_idx"] = new_idx
        set_busy_ui(True)
        txt_dirty_summary.Text = u"Đang tải Schedule..."
        txt_dirty_summary.Foreground = _STATUS_BRUSH_NORMAL

        revit_handler.pending_payload = {
            "action": "load",
            "doc": target_doc,
            "schedule_id": sheet_schedule_ids[new_idx],
            "on_done": on_schedule_load_done,
        }
        try:
            revit_event.Raise()
        except Exception as ex:
            set_busy_ui(False)
            MessageBox.Show(
                u"Không thể tải Schedule từ Revit:\n{0}".format(unicode(ex)),
                u"Lỗi",
                MessageBoxButton.OK,
                MessageBoxImage.Error
            )

    def on_apply_done(ok, updated_cells, updated_params, err_msg, saved_records):
        if state["closed"]:
            return
        set_busy_ui(False)

        if not ok:
            MessageBox.Show(
                u"Lỗi khi ghi vào Revit:\n{0}".format(err_msg or u""),
                u"Lỗi",
                MessageBoxButton.OK,
                MessageBoxImage.Error
            )
            return

        for row_item, s1, s2, s3 in saved_records:
            row_item.mark_saved(s1, s2, s3)

        now_str = datetime.datetime.now().strftime("%H:%M:%S")
        state["last_saved_msg"] = u"✓ Đã cập nhật {0} ô ({1} lượt biến) vào Schedule lúc {2}".format(
            updated_cells, updated_params, now_str
        )
        update_dirty_summary()
        if filter_state["only_dirty"]:
            refresh_filter()

    def on_finish(sender, e):
        if state["busy"] or state["closed"] or not state["has_valid_schedule"]:
            return
        try:
            Keyboard.ClearFocus()
        except Exception:
            pass

        dirty_ops = []
        for row_item in obs_items:
            if row_item.HasAnyDirty:
                dirty_ops.append({
                    "row_item": row_item,
                    "p1": row_item.Param1Text if row_item.IsParam1Dirty else None,
                    "p2": row_item.Param2Text if row_item.IsParam2Dirty else None,
                    "p3": row_item.Param3Text if row_item.IsParam3Dirty else None,
                })

        if not dirty_ops:
            txt_dirty_summary.Text = u"Không có ô nào thay đổi. Dữ liệu trong Schedule giữ nguyên."
            txt_dirty_summary.Foreground = _STATUS_BRUSH_NORMAL
            return

        set_busy_ui(True)
        txt_dirty_summary.Text = u"Đang ghi dữ liệu vào Revit..."
        txt_dirty_summary.Foreground = _STATUS_BRUSH_NORMAL

        revit_handler.pending_payload = {
            "action": "apply",
            "doc": target_doc,
            "dirty_ops": dirty_ops,
            "on_done": on_apply_done,
        }
        try:
            revit_event.Raise()
        except Exception as ex:
            set_busy_ui(False)
            MessageBox.Show(
                u"Không thể gửi lệnh cập nhật tới Revit:\n{0}".format(unicode(ex)),
                u"Lỗi",
                MessageBoxButton.OK,
                MessageBoxImage.Error
            )

    def on_datagrid_button_click(sender, e):
        src = e.OriginalSource
        btn = None
        while src is not None:
            if isinstance(src, Button) and src.Uid and (src.Uid.startswith("pick:") or src.Uid.startswith("revert:")):
                btn = src
                break
            try:
                src = VisualTreeHelper.GetParent(src)
            except Exception:
                break

        if btn is None:
            return

        row_item = btn.Tag
        uid = unicode(btn.Uid)
        if row_item is None or not uid:
            return

        if uid.startswith("revert:"):
            param_key = uid.split(":", 1)[1]
            row_item.revert_param(param_key)
            e.Handled = True
            return

        if uid.startswith("pick:"):
            param_key = uid.split(":", 1)[1]
            try:
                excel_app = get_active_excel_app()
                col_mode = "7col" if param_key == "param1" else "6col"
                formatted = format_excel_selection_to_text(excel_app, col_mode)
                if not formatted:
                    MessageBox.Show(
                        u"Không tạo được nội dung từ vùng ô đã chọn.",
                        u"Thông báo",
                        MessageBoxButton.OK,
                        MessageBoxImage.Warning
                    )
                    e.Handled = True
                    return
                row_item.set_param_from_excel(param_key, formatted)
                e.Handled = True
            except Exception as ex:
                MessageBox.Show(
                    unicode(ex),
                    u"Lỗi đọc dữ liệu Excel",
                    MessageBoxButton.OK,
                    MessageBoxImage.Error
                )
                e.Handled = True

    def on_window_closed(sender, e):
        global _ACTIVE_WIN
        state["closed"] = True
        if _ACTIVE_WIN is win:
            _ACTIVE_WIN = None
        try:
            revit_event.Dispose()
        except Exception:
            pass

    if is_sheet_view:
        cmb_schedule_selector.SelectionChanged += on_schedule_selection_changed
    cmb_level_filter.SelectionChanged += on_filter_changed
    txt_room_filter.TextChanged += on_filter_changed
    chk_only_dirty.Checked += on_filter_changed
    chk_only_dirty.Unchecked += on_filter_changed
    btn_clear_filter.Click += on_clear_filter
    btn_finish.Click += on_finish
    dg_rows.AddHandler(Button.ClickEvent, RoutedEventHandler(on_datagrid_button_click))
    win.Closed += on_window_closed

    # Giữ strong reference trên Window để tránh GC khi chạy modeless
    win.Tag = (revit_handler, revit_event, obs_items)
    _ACTIVE_WIN = win
    win.Show()


if __name__ == "__main__":
    main()
