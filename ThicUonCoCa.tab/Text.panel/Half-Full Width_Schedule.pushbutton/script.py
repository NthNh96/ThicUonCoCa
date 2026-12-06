# -*- coding: utf-8 -*-
import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from Autodesk.Revit.DB import (
    ElementId,
    FilteredElementCollector,
    Material,
    SectionType,
    StorageType,
    Transaction,
    ViewSchedule,
)
from pyrevit import revit, forms, script

doc = revit.doc
uidoc = revit.uidoc
output = script.get_output()

DAKUTEN_MARK = u"\uff9e"
HANDAKUTEN_MARK = u"\uff9f"

HW_TO_FW_SINGLE = {
    u"\uff61": u"\u3002",
    u"\uff62": u"\u300c",
    u"\uff63": u"\u300d",
    u"\uff64": u"\u3001",
    u"\uff65": u"\u30fb",
    u"\uff66": u"\u30f2",
    u"\uff67": u"\u30a1",
    u"\uff68": u"\u30a3",
    u"\uff69": u"\u30a5",
    u"\uff6a": u"\u30a7",
    u"\uff6b": u"\u30a9",
    u"\uff6c": u"\u30e3",
    u"\uff6d": u"\u30e5",
    u"\uff6e": u"\u30e7",
    u"\uff6f": u"\u30c3",
    u"\uff70": u"\u30fc",
    u"\uff71": u"\u30a2",
    u"\uff72": u"\u30a4",
    u"\uff73": u"\u30a6",
    u"\uff74": u"\u30a8",
    u"\uff75": u"\u30aa",
    u"\uff76": u"\u30ab",
    u"\uff77": u"\u30ad",
    u"\uff78": u"\u30af",
    u"\uff79": u"\u30b1",
    u"\uff7a": u"\u30b3",
    u"\uff7b": u"\u30b5",
    u"\uff7c": u"\u30b7",
    u"\uff7d": u"\u30b9",
    u"\uff7e": u"\u30bb",
    u"\uff7f": u"\u30bd",
    u"\uff80": u"\u30bf",
    u"\uff81": u"\u30c1",
    u"\uff82": u"\u30c4",
    u"\uff83": u"\u30c6",
    u"\uff84": u"\u30c8",
    u"\uff85": u"\u30ca",
    u"\uff86": u"\u30cb",
    u"\uff87": u"\u30cc",
    u"\uff88": u"\u30cd",
    u"\uff89": u"\u30ce",
    u"\uff8a": u"\u30cf",
    u"\uff8b": u"\u30d2",
    u"\uff8c": u"\u30d5",
    u"\uff8d": u"\u30d8",
    u"\uff8e": u"\u30db",
    u"\uff8f": u"\u30de",
    u"\uff90": u"\u30df",
    u"\uff91": u"\u30e0",
    u"\uff92": u"\u30e1",
    u"\uff93": u"\u30e2",
    u"\uff94": u"\u30e4",
    u"\uff95": u"\u30e6",
    u"\uff96": u"\u30e8",
    u"\uff97": u"\u30e9",
    u"\uff98": u"\u30ea",
    u"\uff99": u"\u30eb",
    u"\uff9a": u"\u30ec",
    u"\uff9b": u"\u30ed",
    u"\uff9c": u"\u30ef",
    u"\uff9d": u"\u30f3",
}

FW_TO_HW_SINGLE = {fw: hw for hw, fw in HW_TO_FW_SINGLE.items()}

FW_MARKED_TO_HW = {
    u"\u30ac": u"\uff76" + DAKUTEN_MARK,
    u"\u30ae": u"\uff77" + DAKUTEN_MARK,
    u"\u30b0": u"\uff78" + DAKUTEN_MARK,
    u"\u30b2": u"\uff79" + DAKUTEN_MARK,
    u"\u30b4": u"\uff7a" + DAKUTEN_MARK,
    u"\u30b6": u"\uff7b" + DAKUTEN_MARK,
    u"\u30b8": u"\uff7c" + DAKUTEN_MARK,
    u"\u30ba": u"\uff7d" + DAKUTEN_MARK,
    u"\u30bc": u"\uff7e" + DAKUTEN_MARK,
    u"\u30be": u"\uff7f" + DAKUTEN_MARK,
    u"\u30c0": u"\uff80" + DAKUTEN_MARK,
    u"\u30c2": u"\uff81" + DAKUTEN_MARK,
    u"\u30c5": u"\uff82" + DAKUTEN_MARK,
    u"\u30c7": u"\uff83" + DAKUTEN_MARK,
    u"\u30c9": u"\uff84" + DAKUTEN_MARK,
    u"\u30d0": u"\uff8a" + DAKUTEN_MARK,
    u"\u30d3": u"\uff8b" + DAKUTEN_MARK,
    u"\u30d6": u"\uff8c" + DAKUTEN_MARK,
    u"\u30d9": u"\uff8d" + DAKUTEN_MARK,
    u"\u30dc": u"\uff8e" + DAKUTEN_MARK,
    u"\u30f4": u"\uff73" + DAKUTEN_MARK,
    u"\u30f7": u"\uff9c" + DAKUTEN_MARK,
    u"\u30fa": u"\uff66" + DAKUTEN_MARK,
    u"\u30d1": u"\uff8a" + HANDAKUTEN_MARK,
    u"\u30d4": u"\uff8b" + HANDAKUTEN_MARK,
    u"\u30d7": u"\uff8c" + HANDAKUTEN_MARK,
    u"\u30da": u"\uff8d" + HANDAKUTEN_MARK,
    u"\u30dd": u"\uff8e" + HANDAKUTEN_MARK,
}

HW_WITH_MARK_TO_FW = {
    (v[0], v[1]): k for k, v in FW_MARKED_TO_HW.items()
}

EXISTING_FULLWIDTH = set(FW_TO_HW_SINGLE.keys()) | set(FW_MARKED_TO_HW.keys())
EXISTING_HALFWIDTH = set(HW_TO_FW_SINGLE.keys()) | {DAKUTEN_MARK, HANDAKUTEN_MARK}

# Danh sach tat ca parameter muc tieu (Material + 35 parameter bo sung)
TARGET_PARAM_NAMES = set([
    # Material parameters
    u"\u6750\u6599 \u5206\u985e",              # 材料 分類[cite: 8]
    u"Mark",                                   # Mark[cite: 8]
    u"Description",                            # Description[cite: 8]
    u"Comments",                               # Comments[cite: 8]
    u"Manufacturer",                           # Manufacturer[cite: 8]
    u"Model",                                  # Model[cite: 8]
    u"\u6750\u6599 \u8a8d\u5b9a\u544a\u793a",  # 材料 認定公示[cite: 8]
    u"Name",                                   # Name[cite: 8]

    # 35 additional parameters
    u"\u4ed5\u4e0a\u8868 \u30b0\u30eb\u30fc\u30d7\u540d",                    # 仕上表 グループ名[cite: 9]
    u"\u4ed5\u4e0a\u8868* \u30b0\u30eb\u30fc\u30d7\u756a\u53f7",               # 仕上表* グループ番号[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u6574\u5217\u756a\u53f7",                          # 仕上表 整列番号[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u5225\u540d",                                      # 仕上表 別名[cite: 9]
    u"\u4ed5\u4e0a\u8868* \u884c\u9ad8 (\u6587\u5b57\u30b5\u30a4\u30ba)",    # 仕上表* 行高 (文字サイズ)[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u6392\u7159",                                      # 仕上表 排煙[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u5185\u88c5\u5236\u9650\u6839\u62e0",              # 仕上表 内装制限根拠[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u5185\u88c5\u5236\u9650",                          # 仕上表 内装制限[cite: 9]
    u"\u4ed5\u4e0a\u8868 FL",                                               # 仕上表 FL[cite: 9]
    u"\u4ed5\u4e0a\u8868 SL",                                               # 仕上表 SL[cite: 9]
    u"\u4ed5\u4e0a\u8868 CH",                                               # 仕上表 CH[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u4e0b\u5730 \u5e8a",                              # 仕上表 下地 床[cite: 9]
    u"\u5de5\u4e8b\u533a\u5206 \u4e0b\u5730 \u5e8a",                          # 工事区分 下地 床[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u4ed5\u4e0a \u5e8a",                              # 仕上表 仕上 床[cite: 9]
    u"\u5de5\u4e8b\u533a\u5206 \u4ed5\u4e0a \u5e8a",                          # 工事区分 仕上 床[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u5e45\u6728 H",                                    # 仕上表 幅木 H[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u5e45\u6728",                                      # 仕上表 幅木[cite: 9]
    u"\u5de5\u4e8b\u533a\u5206 \u4ed5\u4e0a \u5e45\u6728",                  # 工事区分 仕上 幅木[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u8170\u58c1 H",                                    # 仕上表 腰壁 H[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u4e0b\u5730 \u8170\u58c1",                          # 仕上表 下地 腰壁[cite: 9]
    u"\u5de5\u4e8b\u533a\u5206 \u4e0b\u5730 \u8170\u58c1",                  # 工事区分 下地 腰壁[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u4ed5\u4e0a \u8170\u58c1",                          # 仕上表 仕上 腰壁[cite: 9]
    u"\u5de5\u4e8b\u533a\u5206 \u4ed5\u4e0a \u8170\u58c1",                  # 工事区分 仕上 腰壁[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u4e0b\u5730 \u58c1",                              # 仕上表 下地 壁[cite: 9]
    u"\u5de5\u4e8b\u533a\u5206 \u4e0b\u5730 \u58c1",                          # 工事区分 下地 壁[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u4ed5\u4e0a \u58c1",                              # 仕上表 仕上 壁[cite: 9]
    u"\u5de5\u4e8b\u533a\u5206 \u4ed5\u4e0a \u58c1",                          # 工事区分 仕上 壁[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u5efb\u308a\u7e01",                              # 仕上表 廻り縁[cite: 9]
    u"\u5de5\u4e8b\u533a\u5206 \u4ed5\u4e0a \u5efb\u308a\u7e01",              # 工事区分 仕上 廻り縁[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u4e0b\u5730 \u5929\u4e95",                          # 仕上表 下地 天井[cite: 9]
    u"\u5de5\u4e8b\u533a\u5206 \u4e0b\u5730 \u5929\u4e95",                  # 工事区分 下地 天井[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u4ed5\u4e0a \u5929\u4e95",                          # 仕上表 仕上 天井[cite: 9]
    u"\u5de5\u4e8b\u533a\u5206 \u4ed5\u4e0a \u5929\u4e95",                  # 工事区分 仕上 天井[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u5099\u8003",                                      # 仕上表 備考[cite: 9]
    u"\u4ed5\u4e0a\u8868 \u5099\u8003 \u8a2d\u5099\u5de5\u4e8b",              # 仕上表 備考 設備工事[cite: 9]
])


def convert_half_to_full(text):
    if not text:
        return text
    out = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in EXISTING_FULLWIDTH:
            out.append(ch)
            i += 1
            continue
        if i + 1 < n and text[i + 1] in (DAKUTEN_MARK, HANDAKUTEN_MARK):
            pair = (ch, text[i + 1])
            if pair in HW_WITH_MARK_TO_FW:
                out.append(HW_WITH_MARK_TO_FW[pair])
                i += 2
                continue
        if ch in HW_TO_FW_SINGLE:
            out.append(HW_TO_FW_SINGLE[ch])
        else:
            out.append(ch)
        i += 1
    return u"".join(out)


def convert_full_to_half(text):
    if not text:
        return text
    out = []
    for ch in text:
        if ch in FW_MARKED_TO_HW:
            out.append(FW_MARKED_TO_HW[ch])
        elif ch in FW_TO_HW_SINGLE:
            out.append(FW_TO_HW_SINGLE[ch])
        elif ch in EXISTING_HALFWIDTH:
            out.append(ch)
        else:
            out.append(ch)
    return u"".join(out)


def get_target_schedules(scope_option):
    if scope_option == "view":
        active_view = uidoc.ActiveGraphicalView or doc.ActiveView
        if isinstance(active_view, ViewSchedule) and not active_view.IsTitleblockRevisionSchedule:
            return [active_view]
        return []

    sc_elements = (
        FilteredElementCollector(doc)
        .OfClass(ViewSchedule)
        .WhereElementIsNotElementType()
        .ToElements()
    )
    return [
        el for el in sc_elements
        if isinstance(el, ViewSchedule)
        and not el.IsTemplate
        and not el.IsTitleblockRevisionSchedule
    ]


def collect_targets_in_schedule(schedule):
    """Thu thap cac element, element type, va material lien quan den Schedule."""
    target_elements = {}
    mat_ids = set()

    try:
        elems = (
            FilteredElementCollector(doc, schedule.Id)
            .WhereElementIsNotElementType()
            .ToElements()
        )
    except Exception:
        elems = []

    for el in elems:
        if el is None:
            continue

        if isinstance(el, Material):
            mat_ids.add(el.Id)
            continue

        target_elements[el.Id.IntegerValue] = el

        try:
            type_id = el.GetTypeId()
            if type_id != ElementId.InvalidElementId:
                type_el = doc.GetElement(type_id)
                if type_el is not None:
                    target_elements[type_el.Id.IntegerValue] = type_el
        except Exception:
            pass

        try:
            for mid in el.GetMaterialIds(False):
                if mid != ElementId.InvalidElementId:
                    mat_ids.add(mid)
        except Exception:
            pass

        try:
            for p in el.Parameters:
                if p.StorageType == StorageType.ElementId:
                    val_id = p.AsElementId()
                    if val_id != ElementId.InvalidElementId:
                        ref_el = doc.GetElement(val_id)
                        if isinstance(ref_el, Material):
                            mat_ids.add(val_id)
        except Exception:
            pass

    for mid in mat_ids:
        mat = doc.GetElement(mid)
        if isinstance(mat, Material):
            target_elements[mat.Id.IntegerValue] = mat

    return list(target_elements.values())


def update_target_parameters(element, convert_fn):
    updated_params = 0
    skipped_params = 0

    for p in element.Parameters:
        try:
            p_name = p.Definition.Name
        except Exception:
            continue

        if p_name not in TARGET_PARAM_NAMES:
            continue

        if p.StorageType != StorageType.String or p.IsReadOnly:
            skipped_params += 1
            continue

        cur_val = p.AsString()
        if not cur_val:
            continue

        new_val = convert_fn(cur_val)
        if new_val != cur_val:
            try:
                p.Set(new_val)
                updated_params += 1
            except Exception:
                skipped_params += 1

    return updated_params, skipped_params


def update_schedule_editable_cells(schedule, convert_fn):
    updated_cells = 0
    skipped_cells = 0

    table_data = schedule.GetTableData()
    if table_data is None:
        return updated_cells, skipped_cells

    for sec_type in [SectionType.Header, SectionType.Body]:
        section = table_data.GetSectionData(sec_type)
        if section is None or section.NumberOfRows <= 0 or section.NumberOfColumns <= 0:
            continue

        for r in range(section.NumberOfRows):
            for c in range(section.NumberOfColumns):
                try:
                    cur_text = section.GetCellText(r, c)
                except Exception:
                    continue

                if not cur_text:
                    continue

                new_text = convert_fn(cur_text)
                if new_text != cur_text:
                    try:
                        section.SetCellText(r, c, new_text)
                        updated_cells += 1
                    except Exception:
                        skipped_cells += 1

    return updated_cells, skipped_cells


def run_tool():
    scope_items = [
        ("1. Schedule hien hanh (Active Schedule)", "view"),
        ("2. Toan bo du an (Entire Project)", "project"),
    ]
    scope_map = {label: mode for label, mode in scope_items}
    selected_scope_label = forms.CommandSwitchWindow.show(
        [label for label, _ in scope_items],
        message="Chon pham vi Schedule ap dung:",
        title="Schedule Katakana | Pham vi",
    )
    if not selected_scope_label:
        return
    scope_mode = scope_map[selected_scope_label]

    direction_items = [
        ("Half Width -> Full Width", "hw_to_fw"),
        ("Full Width -> Half Width", "fw_to_hw"),
    ]
    direction_map = {label: mode for label, mode in direction_items}
    selected_dir_label = forms.CommandSwitchWindow.show(
        [label for label, _ in direction_items],
        message="Chon chieu chuyen doi Katakana:",
        title="Schedule Katakana | Chieu chuyen doi",
    )
    if not selected_dir_label:
        return
    direction_mode = direction_map[selected_dir_label]

    convert_fn = (
        convert_half_to_full if direction_mode == "hw_to_fw" else convert_full_to_half
    )

    schedules = get_target_schedules(scope_mode)
    if not schedules:
        forms.alert(
            "Khong tim thay Schedule nao phu hop trong pham vi da chon.",
            title="Schedule Katakana",
        )
        return

    unique_targets = {}
    for sc in schedules:
        for obj in collect_targets_in_schedule(sc):
            unique_targets[obj.Id.IntegerValue] = obj

    updated_param_count = 0
    skipped_param_count = 0
    updated_cell_count = 0
    skipped_cell_count = 0

    with Transaction(doc, "Schedule Katakana Conversion") as t:
        t.Start()

        for obj in unique_targets.values():
            u_p, s_p = update_target_parameters(obj, convert_fn)
            updated_param_count += u_p
            skipped_param_count += s_p

        for sc in schedules:
            u_c, s_c = update_schedule_editable_cells(sc, convert_fn)
            updated_cell_count += u_c
            skipped_cell_count += s_c

        if updated_param_count > 0 or updated_cell_count > 0:
            doc.Regenerate()

        t.Commit()

    forms.alert(
        "Hoan tat!\n\n"
        "- Che do: {mode}\n"
        "- Pham vi: {scope}\n"
        "- So Schedule quet: {sc_total}\n"
        "- So doi tuong quet (Element/Type/Material): {obj_total}\n"
        "- Parameter da doi: {p_upd} | Bo qua/chi doc: {p_skip}\n"
        "- O text Schedule da doi: {c_upd} | Bo qua/chi doc: {c_skip}".format(
            mode=selected_dir_label,
            scope=selected_scope_label,
            sc_total=len(schedules),
            obj_total=len(unique_targets),
            p_upd=updated_param_count,
            p_skip=skipped_param_count,
            c_upd=updated_cell_count,
            c_skip=skipped_cell_count,
        ),
        title="Schedule Katakana | Ket qua",
    )


if __name__ == "__main__":
    run_tool()