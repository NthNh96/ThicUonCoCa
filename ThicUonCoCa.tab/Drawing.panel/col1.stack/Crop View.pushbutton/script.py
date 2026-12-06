# -*- coding: utf-8 -*-
import clr

clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Windows import Window
from System.Windows.Markup import XamlReader

from Autodesk.Revit.DB import (
    BoundingBoxXYZ,
    FilteredElementCollector,
    Grid,
    Transaction,
    UnitTypeId,
    UnitUtils,
    XYZ,
)
from pyrevit import forms, revit, script

doc = revit.doc
view = doc.ActiveView

CONFIG_KEY = "crop_by_grid_distance_mm"

XAML_CONTENT = """
<Grid xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
      xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
      Margin="16">
    <Grid.RowDefinitions>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="8"/>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="14"/>
        <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <TextBlock Grid.Row="0"
               Text="Nhap khoang cach D tu truc den Crop (mm):"
               FontSize="13"
               FontWeight="Medium"/>

    <TextBox Grid.Row="2"
             x:Name="txtDistance"
             Width="230"
             Height="28"
             FontSize="13"
             Padding="6,3"/>

    <StackPanel Grid.Row="4"
                Orientation="Horizontal"
                HorizontalAlignment="Right">
        <Button x:Name="btnCancel"
                Content="Cancel"
                Width="75"
                Height="28"
                Margin="0,0,8,0"/>
        <Button x:Name="btnFinish"
                Content="Finish"
                Width="85"
                Height="28"
                IsDefault="True"/>
    </StackPanel>
</Grid>
"""


class DistanceOptionWindow(Window):
    def __init__(self, default_mm=1500.0):
        self.Title = "Dieu Chinh Crop View Theo Truc"
        self.SizeToContent = getattr(self, "SizeToContent")
        from System.Windows import SizeToContent, WindowStartupLocation, ResizeMode

        self.SizeToContent = SizeToContent.WidthAndHeight
        self.WindowStartupLocation = WindowStartupLocation.CenterScreen
        self.ResizeMode = ResizeMode.NoResize
        self.Topmost = True

        root = XamlReader.Parse(XAML_CONTENT)
        self.Content = root

        self.txt_distance = root.FindName("txtDistance")
        self.btn_finish = root.FindName("btnFinish")
        self.btn_cancel = root.FindName("btnCancel")

        self.txt_distance.Text = "{:g}".format(default_mm)
        self.txt_distance.SelectAll()
        self.txt_distance.Focus()

        self.btn_finish.Click += self.on_finish
        self.btn_cancel.Click += self.on_cancel

        self.distance_mm = None
        self.confirmed = False

    def on_finish(self, sender, args):
        raw = (self.txt_distance.Text or "").strip().replace(",", ".")
        try:
            value = float(raw)
        except ValueError:
            forms.alert("Vui long nhap mot gia tri so hop le.", title="Loi nhap lieu")
            return

        self.distance_mm = value
        self.confirmed = True
        self.Close()

    def on_cancel(self, sender, args):
        self.confirmed = False
        self.Close()


def get_grid_extents_in_crop_coords(target_view, crop_box):
    """Lay (min_x, max_x, min_y, max_y) cua cac truc trong he toa do CropBox."""
    inv_tf = crop_box.Transform.Inverse

    grids = (
        FilteredElementCollector(doc, target_view.Id)
        .OfClass(Grid)
        .WhereElementIsNotElementType()
        .ToElements()
    )

    x_vals = []
    y_vals = []

    for grid in grids:
        curve = grid.Curve
        if curve is None:
            continue

        p0_local = inv_tf.OfPoint(curve.GetEndPoint(0))
        p1_local = inv_tf.OfPoint(curve.GetEndPoint(1))
        pm_local = inv_tf.OfPoint(curve.Evaluate(0.5, True))

        dx = abs(p1_local.X - p0_local.X)
        dy = abs(p1_local.Y - p0_local.Y)

        if dy >= dx:
            x_vals.extend([p0_local.X, pm_local.X, p1_local.X])

        if dx >= dy:
            y_vals.extend([p0_local.Y, pm_local.Y, p1_local.Y])

    if not x_vals or not y_vals:
        return None

    return min(x_vals), max(x_vals), min(y_vals), max(y_vals)


def run():
    if view is None or not hasattr(view, "CropBox"):
        forms.alert("View hien tai khong ho tro Crop Box.", title="Thong bao")
        return

    config = script.get_config()
    saved_mm = getattr(config, CONFIG_KEY, 1500.0)

    win = DistanceOptionWindow(default_mm=saved_mm)
    win.ShowDialog()

    if not win.confirmed or win.distance_mm is None:
        return

    distance_feet = UnitUtils.ConvertToInternalUnits(
        win.distance_mm, UnitTypeId.Millimeters
    )

    setattr(config, CONFIG_KEY, win.distance_mm)
    script.save_config()

    with Transaction(doc, "Adjust Crop View by Grid") as t:
        t.Start()

        if not view.CropBoxActive:
            view.CropBoxActive = True

        shape_mgr = view.GetCropRegionShapeManager()
        if shape_mgr is not None and shape_mgr.CanHaveShape:
            try:
                shape_mgr.RemoveCropRegionShape()
            except Exception:
                pass

        crop_box = view.CropBox
        extents = get_grid_extents_in_crop_coords(view, crop_box)
        if extents is None:
            t.RollBack()
            forms.alert(
                "Khong tim thay du ca truc ngang va truc doc trong view nay.",
                title="Thong bao",
            )
            return

        min_x, max_x, min_y, max_y = extents

        updated_box = BoundingBoxXYZ()
        updated_box.Transform = crop_box.Transform
        updated_box.Min = XYZ(min_x - distance_feet, min_y - distance_feet, crop_box.Min.Z)
        updated_box.Max = XYZ(max_x + distance_feet, max_y + distance_feet, crop_box.Max.Z)

        view.CropBox = updated_box
        t.Commit()


if __name__ == "__main__":
    run()