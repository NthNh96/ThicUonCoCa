# -*- coding: utf-8 -*-
"""Persistent settings store for Fill Region from Model (Host + Link)."""
from __future__ import division, print_function

import io
import json
import os


_SETTINGS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "user_settings.json"
)


def default_settings():
    return {
        "filled_region_type": u"",
        "include_host": True,
        "include_link": True,
        "selection_mode": u"pick_box",  # pick_box | pick_host | pick_link | preselected
        "box_rule": u"crossing",        # crossing | enclosing
        "boolean_union": True,
        "clip_to_view_range": True,
        "categories_plan": None,        # None -> use smart defaults for Plan views
        "categories_section": None,     # None -> use smart defaults for Section/Elevation views
    }


def load_settings():
    cfg = default_settings()
    if not os.path.exists(_SETTINGS_FILE):
        return cfg
    try:
        with io.open(_SETTINGS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for k, v in raw.items():
                if k in cfg:
                    cfg[k] = v
    except Exception:
        pass
    return cfg


def save_settings(cfg):
    try:
        data = default_settings()
        for k in data:
            if k in cfg:
                data[k] = cfg[k]
        with io.open(_SETTINGS_FILE, "w", encoding="utf-8") as f:
            txt = json.dumps(data, ensure_ascii=False, indent=2)
            try:
                if not isinstance(txt, unicode):
                    txt = txt.decode("utf-8")
            except NameError:
                pass
            f.write(txt)
    except Exception:
        pass
