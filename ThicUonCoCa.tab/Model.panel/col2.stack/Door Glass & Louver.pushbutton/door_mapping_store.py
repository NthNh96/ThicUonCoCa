# -*- coding: utf-8 -*-
"""Persistent storage for per-family parameter mapping profiles and UI preferences."""
from __future__ import division, print_function

import codecs
import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
PROFILES_PATH = os.path.join(_HERE, "door_mapping_profiles.json")
SETTINGS_PATH = os.path.join(_HERE, "door_tool_settings.json")


def _default_settings():
    return {
        "auto_sync_selection": True,
        "show_mapping_panel": False,
        "window_width": 1060.0,
        "window_height": 720.0,
    }


def load_tool_settings():
    data = _default_settings()
    if not os.path.isfile(SETTINGS_PATH):
        return data
    try:
        with codecs.open(SETTINGS_PATH, "r", "utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            data.update(raw)
    except Exception:
        pass
    return data


def save_tool_settings(settings):
    if not isinstance(settings, dict):
        return
    try:
        with codecs.open(SETTINGS_PATH, "w", "utf-8") as fh:
            json.dump(settings, fh, ensure_ascii=False, indent=2, sort_keys=True)
    except Exception:
        pass


def load_all_mapping_profiles():
    if not os.path.isfile(PROFILES_PATH):
        return {}
    try:
        with codecs.open(PROFILES_PATH, "r", "utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            return raw
    except Exception:
        pass
    return {}


def get_family_mapping_profile(family_name):
    if not family_name:
        return None
    profiles = load_all_mapping_profiles()
    profile = profiles.get(family_name)
    if isinstance(profile, dict):
        return profile
    return None


def save_family_mapping_profile(family_name, profile_dict):
    if not family_name or not isinstance(profile_dict, dict):
        return False
    profiles = load_all_mapping_profiles()
    profiles[family_name] = profile_dict
    try:
        with codecs.open(PROFILES_PATH, "w", "utf-8") as fh:
            json.dump(profiles, fh, ensure_ascii=False, indent=2, sort_keys=True)
        return True
    except Exception:
        return False


def delete_family_mapping_profile(family_name):
    if not family_name:
        return False
    profiles = load_all_mapping_profiles()
    if family_name in profiles:
        del profiles[family_name]
        try:
            with codecs.open(PROFILES_PATH, "w", "utf-8") as fh:
                json.dump(profiles, fh, ensure_ascii=False, indent=2, sort_keys=True)
            return True
        except Exception:
            return False
    return True
