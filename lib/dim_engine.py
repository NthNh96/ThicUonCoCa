# -*- coding: utf-8 -*-
"""Dimension creation engine with deduplication and safe error handling for Revit 2024."""
from __future__ import division, print_function

from pyrevit import DB
from revit_compat import mm_to_feet


def deduplicate_t_refs(doc, t_ref_pairs, min_gap_mm=2.0):
    """Sort (t, Reference) pairs by t and drop duplicates or references closer than min_gap_mm."""
    if not t_ref_pairs:
        return []

    min_gap_ft = mm_to_feet(min_gap_mm)
    sorted_pairs = sorted(t_ref_pairs, key=lambda item: item[0])

    cleaned = []
    seen_reprs = set()

    for t_val, ref in sorted_pairs:
        if ref is None:
            continue
        stable_repr = None
        try:
            stable_repr = ref.ConvertToStableRepresentation(doc)
        except Exception:
            stable_repr = None

        if stable_repr is not None and stable_repr in seen_reprs:
            continue

        if cleaned and abs(t_val - cleaned[-1][0]) < min_gap_ft:
            continue

        if stable_repr is not None:
            seen_reprs.add(stable_repr)
        cleaned.append((t_val, ref))

    return cleaned


def build_parallel_dim_line(p0, p1, dir_vec, normal_vec, offset_ft, z_elev, extend_ft=0.0):
    """Build a horizontal DB.Line parallel to dir_vec offset by offset_ft along normal_vec."""
    shift = normal_vec * offset_ft
    start_pt = DB.XYZ(
        p0.X + shift.X - dir_vec.X * extend_ft,
        p0.Y + shift.Y - dir_vec.Y * extend_ft,
        z_elev,
    )
    end_pt = DB.XYZ(
        p1.X + shift.X + dir_vec.X * extend_ft,
        p1.Y + shift.Y + dir_vec.Y * extend_ft,
        z_elev,
    )
    if start_pt.DistanceTo(end_pt) < 1e-4:
        end_pt = start_pt + DB.XYZ(dir_vec.X, dir_vec.Y, 0.0)
    return DB.Line.CreateBound(start_pt, end_pt)


def build_perpendicular_dim_line(anchor_pt, normal_vec, span_ft, z_elev):
    """Build a horizontal DB.Line along normal_vec centered at anchor_pt."""
    half = max(span_ft * 0.5, 0.5)
    start_pt = DB.XYZ(
        anchor_pt.X - normal_vec.X * half,
        anchor_pt.Y - normal_vec.Y * half,
        z_elev,
    )
    end_pt = DB.XYZ(
        anchor_pt.X + normal_vec.X * half,
        anchor_pt.Y + normal_vec.Y * half,
        z_elev,
    )
    return DB.Line.CreateBound(start_pt, end_pt)


def create_linear_dimension(doc, view, dim_line, t_ref_pairs, dim_type=None):
    """Safely create a linear dimension in the active Transaction.

    Returns:
        tuple(DB.Dimension or None, error_message or None)
    """
    cleaned = deduplicate_t_refs(doc, t_ref_pairs)
    if len(cleaned) < 2:
        return None, u"Không đủ mặt tham chiếu hợp lệ (< 2 references)."

    ref_array = DB.ReferenceArray()
    for _, ref in cleaned:
        ref_array.Append(ref)

    try:
        if dim_type is not None:
            dim = doc.Create.NewDimension(view, dim_line, ref_array, dim_type)
        else:
            dim = doc.Create.NewDimension(view, dim_line, ref_array)

        if dim is None:
            return None, u"Revit trả về Dimension rỗng."
        return dim, None
    except Exception as ex:
        return None, str(ex)
