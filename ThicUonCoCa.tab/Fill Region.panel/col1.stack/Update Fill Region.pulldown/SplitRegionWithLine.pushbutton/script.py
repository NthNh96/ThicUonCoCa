# -*- coding: utf-8 -*-
__title__   = "Split Regions with Line"
__doc__ = """Version = 1.2
Date    = 17.12.2023
_____________________________________________________________________
Description:
Split Selected FilledRegions with a Detail Line (Supports Plan, Section, Elevation, etc.).

💡 Detail Line will be used to create an infinite plane!
_____________________________________________________________________
How-to:

-> Click on the button
-> Select Filled Regions
-> Select DetailLine
_____________________________________________________________________
Last update:
- [Updated]    - 1.2 Support Section, Elevation and other 2D views
- [12.01.2024] - 1.1 Minor Selection Bug Fixed
- [17.12.2023] - 1.0 RELEASE
_____________________________________________________________________
Author: Erik Frits"""

# ╦╔╦╗╔═╗╔═╗╦═╗╔╦╗╔═╗
# ║║║║╠═╝║ ║╠╦╝ ║ ╚═╗
# ╩╩ ╩╩  ╚═╝╩╚═ ╩ ╚═╝ IMPORTS
#==================================================
from Autodesk.Revit.DB import *
from Autodesk.Revit.UI.Selection import *
from pyrevit import forms


# ╦  ╦╔═╗╦═╗╦╔═╗╔╗ ╦  ╔═╗╔═╗
# ╚╗╔╝╠═╣╠╦╝║╠═╣╠╩╗║  ║╣ ╚═╗
#  ╚╝ ╩ ╩╩╚═╩╩ ╩╚═╝╩═╝╚═╝╚═╝ VARIABLES
#==================================================
uidoc       = __revit__.ActiveUIDocument
doc         = __revit__.ActiveUIDocument.Document #type: Document
app         = __revit__.Application
active_view = doc.ActiveView
selection   = uidoc.Selection #type: Selection


# ╔═╗╦ ╦╔═╗╔╗╔╔╦╗╦╔═╗╔╗╔╔═╗
# ╠╣ ║ ║║  ║║║ ║ ║║ ║║║║╚═╗
# ╚  ╚═╝╚═╝╝╚╝ ╩ ╩╚═╝╝╚╝╚═╝
#==================================================
def mirror_plane(plane):
    # Get the origin and normal of the original plane
    origin = plane.Origin
    normal = plane.Normal

    # Mirror the normal by reversing its direction
    mirrored_normal = XYZ(-normal.X, -normal.Y, -normal.Z)

    # Create a new mirrored plane with the same origin and mirrored normal
    mirrored_plane = Plane.CreateByNormalAndOrigin(mirrored_normal, origin)
    return mirrored_plane


def find_view_face(solid, view_dir):
    # Iterate through the faces of the solid parallel to the Active View
    for face in solid.Faces:
        if face.FaceNormal.IsAlmostEqualTo(view_dir):
            return face


def create_plane_from_line(line, view_dir):
    '''Create Infinite Plane from Line aligned with Active View'''
    crv      = line.Location.Curve
    pt_start = crv.GetEndPoint(0)
    pt_end   = crv.GetEndPoint(1)
    # Điểm thứ 3 dịch theo hướng pháp tuyến của View để đảm bảo mặt phẳng cắt vuông góc với View
    pt_third = pt_start + view_dir
    plane    = Plane.CreateByThreePoints(pt_start, pt_end, pt_third)
    return plane


# ╔═╗╦  ╔═╗╔═╗╔═╗╔═╗╔═╗
# ║  ║  ╠═╣╚═╗╚═╗║╣ ╚═╗
# ╚═╝╩═╝╩ ╩╚═╝╚═╝╚═╝╚═╝
#==================================================
class ISelectionFilter_Regions(ISelectionFilter):
    def AllowElement(self, element):
        if type(element) == FilledRegion:
            return True


class ISelectionFilter_DetailLine(ISelectionFilter):
    def AllowElement(self, element):
        if type(element) == DetailLine:
            return True


# ╔╦╗╔═╗╦╔╗╔
# ║║║╠═╣║║║║
# ╩ ╩╩ ╩╩╝╚╝
#==================================================
# 📦 Define Placeholders
selected_line    = None
selected_regions = None

# 1️⃣ Get FilledRegions
with forms.WarningBar(title='Pick Filled Region:'):
    try:
        ref_picked_objects = selection.PickObjects(ObjectType.Element, ISelectionFilter_Regions())
        selected_regions   = [doc.GetElement(ref) for ref in ref_picked_objects]
    except:
        pass


# 2️⃣ Get DetailLine
with forms.WarningBar(title='Pick Detail Line:'):
    try:
        ref_picked_object   = selection.PickObject(ObjectType.Element, ISelectionFilter_DetailLine())
        selected_line       = doc.GetElement(ref_picked_object)
    except:
        pass

# Check if elements were selected
if not selected_regions:
    forms.alert("FilledRegions weren't selected. Please Try Again.", exitscript=True)

if not selected_line:
    forms.alert("Detail Line wasn't selected. Please Try Again.", exitscript=True)


# 3️⃣ Create Plane from Line (Aligned with Active View)
view_dir = active_view.ViewDirection
plane    = create_plane_from_line(selected_line, view_dir)


# ✅ Ensure Elements
if not selected_line or not selected_regions:
    forms.alert('Select Region and Line.', exitscript=True)


# 🎯 Modify Shape
t = Transaction(doc, 'EF_Split Regions with Line')
t.Start()

for region in selected_regions:
    try:
        # 📦 Create Shape from Boundaries along ViewDirection
        boundaries = region.GetBoundaries()
        shape      = GeometryCreationUtilities.CreateExtrusionGeometry(boundaries, view_dir, 10) # 10 - height

        # ✂ Split Solid with Plane (In both directions)
        new_shape_1 = BooleanOperationsUtils.CutWithHalfSpace(shape, plane)
        new_shape_2 = BooleanOperationsUtils.CutWithHalfSpace(shape, mirror_plane(plane))

        # 🔝 Get Faces matching ViewDirection of new Geometries
        target_face_1 = find_view_face(new_shape_1, view_dir)
        target_face_2 = find_view_face(new_shape_2, view_dir)

        if not target_face_1 or not target_face_2:
            continue

        # 🔲 Get Face Outlines
        outline_1 = target_face_1.GetEdgesAsCurveLoops()
        outline_2 = target_face_2.GetEdgesAsCurveLoops()

        # 🔵 Get Filled Region Type
        fr_id = region.GetTypeId()

        # ✅ Create new FilledRegions
        filled_region1 = FilledRegion.Create(doc, fr_id, active_view.Id, outline_1)
        filled_region2 = FilledRegion.Create(doc, fr_id, active_view.Id, outline_2)

        # 🔥 Delete Old Filled Region
        if filled_region1 and filled_region2:
            doc.Delete(region.Id)

    except:
        import traceback
        print(traceback.format_exc())

t.Commit()