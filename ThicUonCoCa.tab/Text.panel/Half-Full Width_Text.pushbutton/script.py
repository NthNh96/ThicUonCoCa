# -*- coding: utf-8 -*-
import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from Autodesk.Revit.DB import FilteredElementCollector, TextNote, Transaction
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


def get_target_text_notes(scope_option):
    if scope_option == "view":
        active_view = uidoc.ActiveGraphicalView or doc.ActiveView
        if active_view is None:
            return []
        collector = FilteredElementCollector(doc, active_view.Id)
    else:
        collector = FilteredElementCollector(doc)
    elements = collector.OfClass(TextNote).WhereElementIsNotElementType().ToElements()
    return [el for el in elements if isinstance(el, TextNote)]


def update_text_note_content(note, new_text):
    try:
        fmt_text = note.GetFormattedText()
        fmt_text.SetPlainText(new_text)
        note.SetFormattedText(fmt_text)
        return True, None
    except Exception as ex1:
        try:
            note.Text = new_text
            return True, None
        except Exception as ex2:
            return False, "{0} | {1}".format(str(ex1), str(ex2))


def run_tool():
    scope_items = [
        ("1. View hien hanh (Active View)", "view"),
        ("2. Toan bo du an (Entire Project)", "project"),
    ]
    scope_map = {label: mode for label, mode in scope_items}
    selected_scope_label = forms.CommandSwitchWindow.show(
        [label for label, _ in scope_items],
        message="Chon pham vi ap dung cho Text (Annotate):",
        title="Halt-Full Width | Pham vi",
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
        title="Halt-Full Width | Chieu chuyen doi",
    )
    if not selected_dir_label:
        return
    direction_mode = direction_map[selected_dir_label]

    convert_fn = (
        convert_half_to_full if direction_mode == "hw_to_fw" else convert_full_to_half
    )

    text_notes = get_target_text_notes(scope_mode)
    if not text_notes:
        forms.alert(
            "Khong tim thay doi tuong Text (Annotate) nao trong pham vi da chon.",
            title="Halt-Full Width",
        )
        return

    updated_count = 0
    skipped_count = 0
    error_logs = []

    with Transaction(doc, "Convert Katakana") as t:
        t.Start()
        for note in text_notes:
            original_text = note.Text
            new_text = convert_fn(original_text)
            if new_text != original_text:
                ok, err = update_text_note_content(note, new_text)
                if ok:
                    updated_count += 1
                else:
                    error_logs.append((note.Id.IntegerValue, err))
            else:
                skipped_count += 1
        if updated_count > 0:
            doc.Regenerate()
        t.Commit()

    if error_logs:
        output.print_md("### Chi tiet cac TextNote loi:")
        for eid, err in error_logs:
            output.print_md("- ID `{0}`: {1}".format(eid, err))

    forms.alert(
        "Hoan tat!\n\n"
        "- Che do: {mode}\n"
        "- Pham vi: {scope}\n"
        "- Tong Text quet duoc: {total}\n"
        "- So Text da cap nhat: {updated}\n"
        "- So Text giu nguyen: {skipped}\n"
        "- So Text loi: {errors}".format(
            mode=selected_dir_label,
            scope=selected_scope_label,
            total=len(text_notes),
            updated=updated_count,
            skipped=skipped_count,
            errors=len(error_logs),
        ),
        title="Halt-Full Width | Ket qua",
    )


if __name__ == "__main__":
    run_tool()