# -*- coding: utf-8 -*-
__title__   = "Merge\nFill Region"
__doc__ = """Version = 1.1
Date    = 17.12.2023
_____________________________________________________________________
Description:
Merge Selected FilledRegions into one Region (Supports Plan, Section, Elevation, etc.).
_____________________________________________________________________
How-to:

-> Click on the button
-> Select Filled Regions to merge
-> Click Finish in Top Left Corner
_____________________________________________________________________
Last update:
- [17.12.2023] - 1.0 RELEASE
- [Updated]    - 1.1 Support Section, Elevation and other 2D views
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
def find_view_faces(solid, view_dir):
    """Find Faces parallel to the Active View plane"""
    faces = []
    for face in solid.Faces:
        if isinstance(face, CylindricalFace): # Skip cylindrical faces
            continue

        try:
            # Kiểm tra mặt có hướng pháp tuyến trùng với hướng nhìn của View hiện tại
            if face.FaceNormal.IsAlmostEqualTo(view_dir):
                faces.append(face)
        except:
            pass

    return faces


# ╔═╗╦  ╔═╗╔═╗╔═╗╔═╗╔═╗
# ║  ║  ╠═╣╚═╗╚═╗║╣ ╚═╗
# ╚═╝╩═╝╩ ╩╚═╝╚═╝╚═╝╚═╝
class ISelectionFilter_Regions(ISelectionFilter):
    def AllowElement(self, element):
        if type(element) == FilledRegion:
            return True


# ╔╦╗╔═╗╦╔╗╔
# ║║║╠═╣║║║║
# ╩ ╩╩ ╩╩╝╚╝
#==================================================
# 📦 Define Placeholders
selected_regions = None

# 1️⃣ Get FilledRegions
with forms.WarningBar(title='Pick Filled Region:'):
    try:
        ref_picked_objects = selection.PickObjects(ObjectType.Element, ISelectionFilter_Regions())
        selected_regions   = [doc.GetElement(ref) for ref in ref_picked_objects]

        if not selected_regions:
            forms.alert("FilledRegions weren't selected. Please Try Again.", exitscript=True)
    except:
        pass

# ✅ Ensure more than 2 Elements
if not selected_regions or len(selected_regions) < 2:
    forms.alert('You need to select at least 2 FilledRegions', exitscript=True)


# 🎯 Modify Shape
t = Transaction(doc, 'EF_Merge FilledRegions')
t.Start()
try:
    # Lấy vector hướng nhìn vuông góc với mặt phẳng View hiện hành (Plan, Section, Elevation...)
    view_dir = active_view.ViewDirection

    shapes = []
    for region in selected_regions:
        # 1️⃣ Create Shape from Boundaries theo hướng vuông góc của View
        boundaries = region.GetBoundaries()
        shape      = GeometryCreationUtilities.CreateExtrusionGeometry(boundaries, view_dir, 10) # 10 - height
        shapes.append(shape)

    # 2️⃣ Combine Shapes
    new_shape = shapes.pop()
    for n, shape in enumerate(shapes):
        new_shape = BooleanOperationsUtils.ExecuteBooleanOperation(new_shape, shape, BooleanOperationsType.Union)

    # 🔝 Get Face matching the View direction
    target_faces  = find_view_faces(new_shape, view_dir)
    final_outline = None

    for n, face in enumerate(target_faces):
        outline = face.GetEdgesAsCurveLoops()
        if n == 0:
            final_outline = outline
            continue
        final_outline.AddRange(outline)

    # 🟦 Create FilledRegion from Face
    if final_outline:
        fr_id             = selected_regions[0].GetTypeId()
        new_filled_region = FilledRegion.Create(doc, fr_id, active_view.Id, final_outline)

        # 🔥 Remove Original FilledRegions
        if new_filled_region:
            for region in selected_regions:
                doc.Delete(region.Id)

except:
    import traceback
    print(traceback.format_exc())

t.Commit()