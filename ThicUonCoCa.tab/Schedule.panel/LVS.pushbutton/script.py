# -*- coding: utf-8 -*-
import clr
import re
import unicodedata

clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")
clr.AddReference("System")

import System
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
from System.Windows.Data import CollectionViewSource
from System.Windows.Input import Keyboard
from System.Windows.Markup import XamlReader
from System.Windows.Media import VisualTreeHelper

from Autodesk.Revit.DB import (
    BuiltInParameter,
    ElementId,
    FilteredElementCollector,
    Level,
    ScheduleFieldType,
    ScheduleSortOrder,
    SectionType,
    StorageType,
    Transaction,
    ViewSchedule
)
from pyrevit import revit

doc = revit.doc

PARAM_1_NAME = u"有効採光面積計算"
PARAM_2_NAME = u"有効換気面積計算"
PARAM_3_NAME = u"有効排煙面積計算"
ROOM_NAME_PARAM = u"面積 エリア 室名"
ALL_LEVELS_LABEL = u"Tất cả Level"
NO_LEVEL_LABEL = u"(Không có Level)"

_NAT_SPLIT_RE = re.compile(u"([0-9]+)")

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
                <TextBlock x:Name="txtScheduleInfo" VerticalAlignment="Center" FontSize="12" Foreground="#0F172A" FontWeight="SemiBold"/>
                <TextBlock DockPanel.Dock="Right" VerticalAlignment="Center" FontSize="11" Foreground="#64748B"
                           Text="Sắp xếp theo đúng Schedule hiện hành • Chỉ ghi các ô có thay đổi"/>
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

                    <DataGridTextColumn Header="Tên phòng" Binding="{Binding RoomName}" Width="140" IsReadOnly="True">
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
                <Button x:Name="btnCancel" Content="Hủy" Width="110" Height="36" Margin="0,0,10,0"
                        Background="#E2E8F0" Foreground="#1E293B" FontWeight="SemiBold" Cursor="Hand"/>
                <Button x:Name="btnFinish" Content="FINISH" Width="140" Height="36"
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


def _natural_sort_key(text):
    if not text:
        return ((0, u""),)
    parts = _NAT_SPLIT_RE.split(unicode(text).lower())
    key = []
    for p in parts:
        if not p:
            continue
        if p.isdigit():
            key.append((0, int(p)))
        else:
            key.append((1, p))
    return tuple(key)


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
        elements,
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
        self.Elements = list(elements)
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


def _build_level_cache():
    by_id = {}
    by_name = {}
    for lvl in FilteredElementCollector(doc).OfClass(Level):
        lid = _eid_int(lvl.Id)
        elev = float(lvl.Elevation)
        lname = _clean_str(lvl.Name)
        by_id[lid] = (lname, elev)
        if lname and lname not in by_name:
            by_name[lname] = elev
    return by_id, by_name


def get_element_level_info(elem, level_by_id, level_by_name):
    if elem is None:
        return u"", 0.0

    # 1. SpatialElement (Area, Room, Space) .Level
    try:
        lvl = getattr(elem, "Level", None)
        if lvl is not None:
            lname = _clean_str(lvl.Name)
            if lname:
                return lname, float(lvl.Elevation)
    except Exception:
        pass

    # 2. elem.LevelId
    try:
        lvl_id = getattr(elem, "LevelId", None)
        if lvl_id is not None and lvl_id != ElementId.InvalidElementId:
            lid = _eid_int(lvl_id)
            if lid in level_by_id:
                return level_by_id[lid]
            lvl = doc.GetElement(lvl_id)
            if lvl is not None and lvl.Name:
                return _clean_str(lvl.Name), float(getattr(lvl, "Elevation", 0.0))
    except Exception:
        pass

    # 3. BuiltInParameter fallbacks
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
                    lvl = doc.GetElement(eid)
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

    # 4. Named parameter fallbacks
    for pname in (u"レベル", u"Level", u"階"):
        try:
            p = elem.LookupParameter(pname)
            if p is not None and p.HasValue:
                val = _clean_str(p.AsString() if p.StorageType == StorageType.String else p.AsValueString())
                if val:
                    return val, level_by_name.get(val, 0.0)
        except Exception:
            pass

    return u"", 0.0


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


def _get_param_for_schedule_field(elem, field):
    if elem is None or field is None:
        return None

    target = elem
    try:
        if field.FieldType == ScheduleFieldType.ElementType:
            tid = elem.GetTypeId()
            if tid is None or tid == ElementId.InvalidElementId:
                return None
            target = doc.GetElement(tid)
            if target is None:
                return None
    except Exception:
        pass

    pid = field.ParameterId
    if pid is None or pid == ElementId.InvalidElementId:
        return None

    pid_int = _eid_int(pid)
    if pid_int < 0:
        try:
            bip = System.Enum.ToObject(BuiltInParameter, System.Int32(pid_int))
            p = target.get_Parameter(bip)
            if p is not None:
                return p
        except Exception:
            pass
    else:
        try:
            fname = _clean_str(field.GetName())
            if fname:
                p = target.LookupParameter(fname)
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

    try:
        fname = _clean_str(field.GetName())
        if fname:
            return target.LookupParameter(fname)
    except Exception:
        pass
    return None


def _is_level_field(field):
    if field is None:
        return False
    pid_int = _eid_int(field.ParameterId)
    if pid_int in _LEVEL_BIP_INTS:
        return True
    fname = _clean_str(field.GetName())
    if fname in (u"レベル", u"Level", u"階"):
        return True
    return False


def _get_field_display_and_sort_value(elem, field, level_by_id, level_by_name):
    """Returns (resolved_bool, display_text, group_key, sort_key)."""
    if _is_level_field(field):
        lname, elev = get_element_level_info(elem, level_by_id, level_by_name)
        if lname:
            return True, lname, lname, (1, elev, _natural_sort_key(lname))
        return True, u"", u"", (0, 0.0, ((0, u""),))

    p = _get_param_for_schedule_field(elem, field)
    if p is None:
        return False, u"", None, (0, ((0, u""),))

    if not p.HasValue:
        return True, u"", u"", (0, ((0, u""),))

    st = p.StorageType
    if st == StorageType.String:
        raw = p.AsString() or u""
        disp = _clean_str(raw)
        return True, disp, disp, (1, _natural_sort_key(disp))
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
            return True, u"", u"", (0, ((0, u""),))
        eid_i = _eid_int(eid)
        if eid_i in level_by_id:
            lname, elev = level_by_id[eid_i]
            return True, lname, lname, (1, elev, _natural_sort_key(lname))
        ref_el = doc.GetElement(eid)
        name = _clean_str(ref_el.Name) if (ref_el is not None and hasattr(ref_el, "Name")) else _clean_str(p.AsValueString())
        return True, name, eid_i, (1, _natural_sort_key(name))

    return True, u"", u"", (0, ((0, u""),))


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


def get_schedule_ordered_rows(schedule):
    """
    Returns list of dicts in the EXACT display order of the active ViewSchedule:
      {
        "elements": [Element, ...],
        "level_name": unicode,
        "level_names": [unicode, ...],
        "room_name": unicode,
      }
    """
    level_by_id, level_by_name = _build_level_cache()

    visible_elems = list(FilteredElementCollector(doc, schedule.Id).WhereElementIsNotElementType())
    room_elems = []
    for el in visible_elems:
        r_name = get_room_name_from_param(el)
        if r_name:
            room_elems.append((el, r_name))

    if not room_elems:
        return []

    sched_def = schedule.Definition
    is_itemized = bool(sched_def.IsItemized)
    sort_group_fields = list(sched_def.GetSortGroupFields())
    field_order = list(sched_def.GetFieldOrder())

    sample_el = room_elems[0][0]
    room_param = sample_el.LookupParameter(ROOM_NAME_PARAM)
    room_param_id_int = _eid_int(room_param.Id) if room_param is not None else None

    visible_fields = []
    room_col_idx = None
    level_col_idx = None
    col_idx = 0
    for fid in field_order:
        f = sched_def.GetField(fid)
        if f.IsHidden:
            continue
        visible_fields.append((col_idx, f))
        f_name = _clean_str(f.GetName())
        f_pid = _eid_int(f.ParameterId)
        if room_col_idx is None:
            if f_name == ROOM_NAME_PARAM or (room_param_id_int is not None and f_pid == room_param_id_int):
                room_col_idx = col_idx
        if level_col_idx is None and _is_level_field(f):
            level_col_idx = col_idx
        col_idx += 1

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
            raw_groups.append(([el], idx))
    else:
        grouped_map = {}
        grouped_order = []
        for idx, (el, r_name) in enumerate(room_elems):
            lvl_name, _ = get_element_level_info(el, level_by_id, level_by_name)
            if sg_field_objs:
                g_key_parts = []
                any_unresolved = False
                for f, _ in sg_field_objs:
                    resolved, _, g_val, _ = _get_field_display_and_sort_value(el, f, level_by_id, level_by_name)
                    if resolved:
                        g_key_parts.append(g_val)
                    else:
                        any_unresolved = True
                if any_unresolved or not g_key_parts:
                    g_key_parts.append(lvl_name)
                    g_key_parts.append(r_name)
                g_key = tuple(g_key_parts)
            else:
                g_key = (lvl_name, r_name)

            if g_key not in grouped_map:
                grouped_map[g_key] = ([], idx)
                grouped_order.append(g_key)
            grouped_map[g_key][0].append(el)

        for g_key in grouped_order:
            raw_groups.append(grouped_map[g_key])

    # Step 2: Build rich metadata + SortGroupFields sort_key for each group
    groups = []
    for el_list, orig_idx in raw_groups:
        first_el = el_list[0]
        r_name = get_room_name_from_param(first_el)

        # Collect unique level names for this group (ordered by elevation)
        lvl_seen = {}
        for el in el_list:
            ln, elev = get_element_level_info(el, level_by_id, level_by_name)
            if ln and ln not in lvl_seen:
                lvl_seen[ln] = elev
        sorted_lvls = sorted(lvl_seen.keys(), key=lambda x: (lvl_seen[x], _natural_sort_key(x)))
        lvl_display = u", ".join(sorted_lvls) if sorted_lvls else u""

        # Compute sort key from ScheduleSortGroupFields (matches Revit even for hidden sort fields)
        sort_key_parts = []
        for f, is_desc in sg_field_objs:
            resolved, _, _, s_val = _get_field_display_and_sort_value(first_el, f, level_by_id, level_by_name)
            if not resolved:
                s_val = (0, ((0, u""),))
            sort_key_parts.append(_DescKey(s_val) if is_desc else s_val)
        sort_key_parts.append(_eid_int(first_el.Id))
        sort_key_parts.append(orig_idx)

        # Compute expected visible cell text per visible column for matching against SectionType.Body
        col_texts = {}
        for c_idx, f in visible_fields:
            vals = []
            all_resolved = True
            for el in el_list:
                resolved, disp, _, _ = _get_field_display_and_sort_value(el, f, level_by_id, level_by_name)
                if not resolved:
                    all_resolved = False
                    break
                vals.append(_normalize_cell_compare(disp))
            if all_resolved and vals:
                first_v = vals[0]
                if all(v == first_v for v in vals[1:]):
                    col_texts[c_idx] = first_v
                else:
                    # Revit shows blank cell when grouped elements have differing values
                    col_texts[c_idx] = u""

        groups.append({
            "elements": el_list,
            "level_name": lvl_display,
            "level_names": sorted_lvls,
            "room_name": r_name,
            "sort_key": tuple(sort_key_parts),
            "col_texts": col_texts,
        })

    # Pre-sort by Revit's SortGroupFields so ties & hidden-column orders are already exact
    groups.sort(key=lambda g: g["sort_key"])

    # Step 3: Read rendered Schedule body rows using ViewSchedule.GetCellText (exact Revit visual order)
    table_data = schedule.GetTableData()
    body = table_data.GetSectionData(SectionType.Body)
    num_cols = body.NumberOfColumns
    num_rows = body.NumberOfRows

    # Fallback header detection if room_col_idx wasn't found via fields
    if room_col_idx is None and num_cols > 0 and num_rows > 0:
        for c in range(num_cols):
            for r in range(min(3, num_rows)):
                if _get_schedule_cell_text(schedule, body, r, c) == ROOM_NAME_PARAM:
                    room_col_idx = c
                    break
            if room_col_idx is not None:
                break

    col_headers = {}
    for c_idx, f in visible_fields:
        hdrs = set()
        h1 = _clean_str(f.ColumnHeading)
        h2 = _clean_str(f.GetName())
        if h1:
            hdrs.add(h1)
        if h2:
            hdrs.add(h2)
        col_headers[c_idx] = hdrs

    start_row = body.FirstRowNumber if hasattr(body, "FirstRowNumber") else 0
    end_row = (body.LastRowNumber + 1) if hasattr(body, "LastRowNumber") else num_rows
    end_row = min(end_row, num_rows)

    ordered_groups = []
    used_indices = set()

    # Build fast index by room_name for O(1) candidate lookup
    indices_by_room = {}
    for gi, g in enumerate(groups):
        indices_by_room.setdefault(g["room_name"], []).append(gi)

    if num_cols > 0 and end_row > start_row and (room_col_idx is not None or level_col_idx is not None):
        for r in range(start_row, end_row):
            row_cells = [_get_schedule_cell_text(schedule, body, r, c) for c in range(num_cols)]
            if not any(row_cells):
                continue

            # Skip column header rows near top
            if sched_def.ShowHeaders and r < start_row + 3:
                hdr_matches = 0
                non_empty_cnt = 0
                for c_idx, hdr_set in col_headers.items():
                    if c_idx < num_cols and row_cells[c_idx]:
                        non_empty_cnt += 1
                        if row_cells[c_idx] in hdr_set:
                            hdr_matches += 1
                if non_empty_cnt > 0 and hdr_matches == non_empty_cnt:
                    continue

            # Skip horizontally merged group header / footer / grand total banner rows
            if num_cols > 1 and room_col_idx is not None and _is_horizontally_merged(body, r, room_col_idx):
                continue

            # Determine candidate groups for this rendered schedule row
            if room_col_idx is not None and room_col_idx < num_cols:
                r_room = row_cells[room_col_idx]
                if not r_room:
                    continue
                candidates = [gi for gi in indices_by_room.get(r_room, []) if gi not in used_indices]
                if not candidates:
                    continue
            else:
                candidates = [gi for gi in range(len(groups)) if gi not in used_indices]
                if not candidates:
                    break

            # Narrow candidates by Level column if visible and populated
            if level_col_idx is not None and level_col_idx < num_cols:
                r_lvl = row_cells[level_col_idx]
                if r_lvl:
                    lvl_matched = [
                        gi for gi in candidates
                        if groups[gi]["level_name"] == r_lvl or r_lvl in groups[gi]["level_names"]
                    ]
                    if lvl_matched:
                        candidates = lvl_matched

            # Pick best candidate using all other visible columns (tie-broken by pre-sorted order)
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
                        elif actual and expected:
                            score -= 2
                    if best_score is None or score > best_score:
                        best_score = score
                        best_gi = gi

            used_indices.add(best_gi)
            ordered_groups.append(groups[best_gi])

    # Append any remaining groups not matched by body scan (already in SortGroupFields order)
    for gi, g in enumerate(groups):
        if gi not in used_indices:
            ordered_groups.append(g)

    return ordered_groups


def _set_param_for_elements(elements, param_name, new_val):
    updated = 0
    val_to_set = _normalize_newlines(new_val)
    for el in elements:
        param = el.LookupParameter(param_name)
        if param is not None and not param.IsReadOnly and param.StorageType == StorageType.String:
            current_val = _normalize_newlines(param.AsString() or u"")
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

    ordered_rows = get_schedule_ordered_rows(active_view)
    if not ordered_rows:
        MessageBox.Show(
            u"Không tìm thấy phòng nào trong Schedule hiện hành.",
            u"Thông báo",
            MessageBoxButton.OK,
            MessageBoxImage.Information
        )
        return

    sample_elem = None
    for row_data in ordered_rows:
        if row_data["elements"]:
            sample_elem = row_data["elements"][0]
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

    win = XamlReader.Parse(XAML_UI)
    txt_schedule_info = win.FindName("txtScheduleInfo")
    txt_filter_count = win.FindName("txtFilterCount")
    txt_dirty_summary = win.FindName("txtDirtySummary")
    cmb_level_filter = win.FindName("cmbLevelFilter")
    txt_room_filter = win.FindName("txtRoomFilter")
    chk_only_dirty = win.FindName("chkOnlyDirty")
    btn_clear_filter = win.FindName("btnClearFilter")
    dg_rows = win.FindName("dgRows")
    btn_cancel = win.FindName("btnCancel")
    btn_finish = win.FindName("btnFinish")

    obs_items = ObservableCollection[RoomRowItem]()

    def update_dirty_summary():
        dirty_cells = sum(item.DirtyCount for item in obs_items)
        dirty_rows = sum(1 for item in obs_items if item.HasAnyDirty)
        if dirty_cells == 0:
            txt_dirty_summary.Text = u"Chưa có ô nào thay đổi"
        else:
            txt_dirty_summary.Text = u"Đã sửa: {0} ô ({1} dòng) — chỉ các ô này sẽ được cập nhật khi bấm FINISH".format(
                dirty_cells, dirty_rows
            )

    level_options = [ALL_LEVELS_LABEL]
    seen_levels = set()
    has_no_level = False

    for row_data in ordered_rows:
        el_list = row_data["elements"]
        lvl_display = row_data["level_name"]
        lvl_list = row_data["level_names"]
        r_name = row_data["room_name"]

        if lvl_list:
            for ln in lvl_list:
                if ln not in seen_levels:
                    seen_levels.add(ln)
                    level_options.append(ln)
        else:
            has_no_level = True

        p1_val, p1_var = get_group_param_state(el_list, PARAM_1_NAME)
        p2_val, p2_var = get_group_param_state(el_list, PARAM_2_NAME)
        p3_val, p3_var = get_group_param_state(el_list, PARAM_3_NAME)

        obs_items.Add(
            RoomRowItem(
                el_list,
                lvl_display,
                lvl_list,
                r_name,
                p1_val,
                p2_val,
                p3_val,
                p1_var,
                p2_var,
                p3_var,
                on_dirty_changed=update_dirty_summary
            )
        )

    if has_no_level:
        level_options.append(NO_LEVEL_LABEL)

    for opt in level_options:
        cmb_level_filter.Items.Add(opt)
    cmb_level_filter.SelectedIndex = 0

    txt_schedule_info.Text = u"Schedule: {0} ({1} dòng)".format(active_view.Name, len(obs_items))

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

    def refresh_filter():
        sel = cmb_level_filter.SelectedItem
        filter_state["level"] = unicode(sel) if sel is not None else ALL_LEVELS_LABEL
        filter_state["room"] = _normalize_search(_clean_str(txt_room_filter.Text))
        filter_state["only_dirty"] = bool(chk_only_dirty.IsChecked)
        collection_view.Refresh()
        visible_cnt = sum(1 for _ in collection_view)
        txt_filter_count.Text = u"Hiển thị: {0} / {1} dòng".format(visible_cnt, len(obs_items))

    def on_filter_changed(sender, e):
        refresh_filter()

    def on_clear_filter(sender, e):
        cmb_level_filter.SelectedIndex = 0
        txt_room_filter.Text = u""
        chk_only_dirty.IsChecked = False
        refresh_filter()

    # Keep filter view updated if 'Chỉ hiện dòng đã sửa' is active and user reverts a cell
    def on_dirty_changed_wrapper():
        update_dirty_summary()
        if filter_state["only_dirty"]:
            refresh_filter()

    for item in obs_items:
        item._on_dirty_changed = on_dirty_changed_wrapper

    update_dirty_summary()
    refresh_filter()

    state = {"confirmed": False}

    def on_cancel(sender, e):
        state["confirmed"] = False
        win.Close()

    def on_finish(sender, e):
        try:
            Keyboard.ClearFocus()
        except Exception:
            pass
        state["confirmed"] = True
        win.Close()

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

    cmb_level_filter.SelectionChanged += on_filter_changed
    txt_room_filter.TextChanged += on_filter_changed
    chk_only_dirty.Checked += on_filter_changed
    chk_only_dirty.Unchecked += on_filter_changed
    btn_clear_filter.Click += on_clear_filter
    btn_cancel.Click += on_cancel
    btn_finish.Click += on_finish
    dg_rows.AddHandler(Button.ClickEvent, RoutedEventHandler(on_datagrid_button_click))

    win.ShowDialog()

    if not state["confirmed"]:
        return

    dirty_cells_total = sum(item.DirtyCount for item in obs_items)
    if dirty_cells_total == 0:
        MessageBox.Show(
            u"Không có ô nào thay đổi. Dữ liệu trong Schedule giữ nguyên.",
            u"Thông báo",
            MessageBoxButton.OK,
            MessageBoxImage.Information
        )
        return

    updated_cells = 0
    updated_params = 0
    t = Transaction(doc, u"Nhập dữ liệu Excel vào Schedule (chỉ ô đã sửa)")
    t.Start()
    try:
        for row_item in obs_items:
            if row_item.IsParam1Dirty:
                updated_cells += 1
                updated_params += _set_param_for_elements(row_item.Elements, PARAM_1_NAME, row_item.Param1Text)
            if row_item.IsParam2Dirty:
                updated_cells += 1
                updated_params += _set_param_for_elements(row_item.Elements, PARAM_2_NAME, row_item.Param2Text)
            if row_item.IsParam3Dirty:
                updated_cells += 1
                updated_params += _set_param_for_elements(row_item.Elements, PARAM_3_NAME, row_item.Param3Text)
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
        u"Đã cập nhật xong {0} ô đã sửa ({1} lượt biến) vào Schedule.".format(updated_cells, updated_params),
        u"Hoàn tất",
        MessageBoxButton.OK,
        MessageBoxImage.Information
    )


if __name__ == "__main__":
    main()
