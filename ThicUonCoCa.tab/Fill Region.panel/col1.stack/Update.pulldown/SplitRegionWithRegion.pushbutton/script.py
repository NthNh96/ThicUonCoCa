# -*- coding: utf-8 -*-
__title__   = "Split Regions with Region"
__doc__ = """Version = 1.1
Date    = 17.12.2023
_____________________________________________________________________
Description:
Split Selected FilledRegion with another Region (Supports Plan, Section, Elevation, etc.).

💡 First Region will be cut!
_____________________________________________________________________
How-to:

-> Click on the button
-> Select Filled Region to cut
-> Select another Filled Region 
_____________________________________________________________________
Last update:
- [Updated]    - 1.1 Support Section, Elevation and other 2D views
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
active_view = doc.ActiveView
selection   = uidoc.Selection #type: Selection


# ╔═╗╦ ╦╔═╗╔╗╔╔╦╗╦╔═╗╔╗╔╔═╗
# ╠╣ ║ ║║  ║║║ ║ ║║ ║║║║╚═╗
# ╚  ╚═╝╚═╝╝╚╝ ╩ ╩╚═╝╝╚╝╚═╝
#==================================================
def find_view_face(solid, view_dir):
    # Iterate through the faces of the solid parallel to the Active View
    for face in solid.Faces:
        if face.FaceNormal.IsAlmostEqualTo(view_dir):
            return face


# ╔═╗╦  ╔═╗╔═╗╔═╗╔═╗╔═╗
# ║  ║  ╠═╣╚═╗╚═╗║╣ ╚═╗
# ╚═╝╩═╝╩ ╩╚═╝╚═╝╚═╝╚═╝
#==================================================
class ISelectionFilter_Regions(ISelectionFilter):
    def AllowElement(self, element):
        if type(element) == FilledRegion:
            return True


# ╔╦╗╔═╗╦╔╗╔
# ║║║╠═╣║║║║
# ╩ ╩╩ ╩╩╝╚╝
#==================================================
# 📦 Define Placeholders
cutting_region, selected_region = None, None

# 1️⃣ Get Main Region
with forms.WarningBar(title='Pick Main Filled Region:'):
    try:
        ref_picked_object = selection.PickObject(ObjectType.Element, ISelectionFilter_Regions())
        selected_region   = doc.GetElement(ref_picked_object)

        if not selected_region:
            forms.alert("Main FilledRegion wasn't selected. Please Try Again.", exitscript=True)
    except:
        pass

# 2️⃣ Get Cutting Region
with forms.WarningBar(title='Pick Cutting Filled Region:'):
    try:
        ref_picked_object = selection.PickObject(ObjectType.Element, ISelectionFilter_Regions())
        cutting_region    = doc.GetElement(ref_picked_object)

        if not cutting_region:
            forms.alert("Cutting FilledRegion wasn't selected. Please Try Again.", exitscript=True)
    except:
        import traceback
        print(traceback.format_exc())
        pass

if not selected_region or not cutting_region:
    forms.alert("Both Main and Cutting FilledRegions are required. Please Try Again.", exitscript=True)


# 🎯 Modify Shape
t = Transaction(doc, 'EF_Split Region with Region')
t.Start()
try:
    view_dir = active_view.ViewDirection

    # 1️⃣ Create Shapes from Boundaries along ViewDirection
    boundaries = selected_region.GetBoundaries()
    shape      = GeometryCreationUtilities.CreateExtrusionGeometry(boundaries, view_dir, 10) # 10 - height

    boundaries_cut = cutting_region.GetBoundaries()
    shape_cut      = GeometryCreationUtilities.CreateExtrusionGeometry(boundaries_cut, view_dir, 10) # 10 - height

    # 2️⃣ Boolean Difference (Cut)
    new_shape = BooleanOperationsUtils.ExecuteBooleanOperation(shape, shape_cut, BooleanOperationsType.Difference)

    # 3️⃣ Get Face Outline matching ViewDirection
    target_face = find_view_face(new_shape, view_dir)
    if target_face:
        outline_1 = target_face.GetEdgesAsCurveLoops()

        # 4️⃣ Create FilledRegion from Face
        fr_id          = selected_region.GetTypeId()
        filled_region1 = FilledRegion.Create(doc, fr_id, active_view.Id, outline_1)

        # 5️⃣ Remove Initial FilledRegion
        if filled_region1:
            doc.Delete(selected_region.Id)

except:
    import traceback
    print(traceback.format_exc())

t.Commit()