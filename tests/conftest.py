#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    conftest.py
# Description: Shared pytest scaffold for the device-zoo tests. Installs a
#              minimal `indigo` module stub BEFORE plugin.py is imported, loads
#              the plugin module from the bundle, and exposes it as a fixture.
#              Mirrors the inline stub in Contents/Server Plugin/test_plugin.py
#              but lives at repo-root tests/ so the zoo fixtures stay OUT of the
#              shipped bundle.
# Author:      CliveS & Claude Opus 4.8
# Date:        13-06-2026

from __future__ import annotations

import importlib.util
import os
import sys
import types
from pathlib import Path
from unittest.mock import DEFAULT, MagicMock

import pytest

THIS       = Path(__file__).resolve()
TESTS_DIR  = THIS.parent
REPO_ROOT  = TESTS_DIR.parent
SERVER_DIR = REPO_ROOT / "ShellyDirect.indigoPlugin" / "Contents" / "Server Plugin"

# ── Install the indigo stub before importing plugin.py ───────────────────────
_indigo = types.ModuleType("indigo")
_indigo.PluginBase = object
_indigo.Dict       = dict
_indigo.List       = list
_indigo.server     = MagicMock()
_indigo.server.version    = "2025.2"
_indigo.server.apiVersion = "3.0"
_indigo.devices    = MagicMock()


def _device_by_id(dev_id):
    """indigo.devices[id] answers from what indigo.devices.iter() lists, as
    Indigo's own does, so a test that lists its devices also gets them when
    the plugin fetches one fresh by id (it re-reads a device before a props
    write). An id that is not listed gets what it got before: the mock's
    return_value, which a test may set. A test may also replace the whole
    collection."""
    for dev in _indigo.devices.iter():
        if getattr(dev, "id", None) == dev_id:
            return dev
    return DEFAULT


_indigo.devices.__getitem__.side_effect = _device_by_id
_indigo.variables  = MagicMock()
_indigo.variable   = MagicMock()
_indigo.trigger    = MagicMock()
# No kDimmerAction: Indigo has none (dimmer actions are kDeviceAction.*), and a
# stub that invents one hid a dead dimmer handler for every release to 4.3.2.
for _name in ("kDeviceAction", "kSensorAction",
              "kUniversalAction", "kStateImageSel", "kProtocol"):
    setattr(_indigo, _name, MagicMock())
sys.modules["indigo"] = _indigo

# plugin.py expects cwd == Server Plugin (for `from plugin_utils import …`) and
# its dir on sys.path. tests dir on path so `from zoo_manifest import …` works.
sys.path.insert(0, str(SERVER_DIR))
sys.path.insert(0, str(TESTS_DIR))
os.chdir(str(SERVER_DIR))

_spec = importlib.util.spec_from_file_location("plugin", str(SERVER_DIR / "plugin.py"))
_plugin = importlib.util.module_from_spec(_spec)
sys.modules["plugin"] = _plugin
try:
    _spec.loader.exec_module(_plugin)
except ModuleNotFoundError:
    # A MISSING DEPENDENCY is not "Plugin() init needs a full Indigo", which is
    # what the blanket catch below is for. Swallowing it leaves a module object
    # that exists but never finished executing, so every test downstream failed
    # with "module 'plugin' has no attribute ..." — an error that says nothing
    # about the real cause. It cost a CI run to work out. Let it speak.
    raise
except Exception:  # noqa: BLE001 - Plugin() init may need full Indigo; module-level defs are what we test
    pass


@pytest.fixture
def plugin_mod():
    """The imported plugin module — for the pure classifier under test."""
    return _plugin
