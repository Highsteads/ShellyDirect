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
from unittest.mock import _deleted as _MOCK_DELETED

import pytest

THIS       = Path(__file__).resolve()
TESTS_DIR  = THIS.parent
REPO_ROOT  = TESTS_DIR.parent
SERVER_DIR = REPO_ROOT / "ShellyDirect.indigoPlugin" / "Contents" / "Server Plugin"



class StubMock(MagicMock):
    """The mock every part of the stub ``indigo`` is made of.

    pytest 9.2's ``monkeypatch`` undoes a ``setattr`` by deleting the name
    when it was not in the object's ``__dict__`` before the patch. A child a
    MagicMock hands out through ``__getattr__`` is not in ``__dict__``, and on
    a plain MagicMock a delete marks the name gone for good, so every later
    test that reads, say, ``indigo.devices.iter`` would get AttributeError.
    On this class a delete puts back the child that was there before the
    patch, or forgets the name, so the next read works either way. Children
    are made of the same class, so it holds at any depth. Magic methods
    patched straight onto a stub part are not covered.
    The same class as Claude Bridge's tests/conftest.py.
    Guard: tests/test_harness_patch_restore.py.
    """

    def __setattr__(self, name, value):
        # A mock given as the patch is adopted as the child and replaces the
        # one that was there, so the earlier child is noted here, before the
        # patch lands. Without this an undo by delete would put the patch
        # itself back, and it would leak into every later test.
        children = self.__dict__.get("_mock_children")
        if children is not None and name not in self.__dict__:
            earlier = children.get(name)
            if earlier is not None and earlier is not _MOCK_DELETED:
                self.__dict__.setdefault("_stub_before_patch", {})[name] = earlier
        super().__setattr__(name, value)

    def __delattr__(self, name):
        earlier = self.__dict__.get("_stub_before_patch", {}).pop(name, None)
        super().__delattr__(name)
        if earlier is not None:
            self._mock_children[name] = earlier
        else:
            self._mock_children.pop(name, None)


# ── A blank IndigoSecrets before importing plugin.py ─────────────────────────
# plugin.py reads four keys from IndigoSecrets.py at import time. On a machine
# that has the real file the suite would run with real values inside the
# module, which GitHub's runner never has, and a test's output could carry
# them. So the stand-in is put in sys.modules first and the real file is
# never imported: every machine sees the same blank values. A test that needs
# a value sets it on the plugin module (monkeypatch.setattr(plugin_mod,
# "_SECRETS_INDIGO_IP", ...)).
SECRET_KEYS = ("INDIGO_SERVER_IP", "SHELLY_USERNAME", "SHELLY_PASSWORD",
               "SHELLY_DISCOVERY_SUBNETS")
_secrets = types.ModuleType("IndigoSecrets")
_secrets.__doc__ = "Test stand-in: every key blank. The real file is never read."
for _key in SECRET_KEYS:
    setattr(_secrets, _key, "")
sys.modules["IndigoSecrets"] = _secrets

# ── Install the indigo stub before importing plugin.py ───────────────────────
_indigo = types.ModuleType("indigo")
_indigo.PluginBase = object
_indigo.Dict       = dict
_indigo.List       = list
_indigo.server     = StubMock()
_indigo.server.version    = "2025.2"
_indigo.server.apiVersion = "3.0"
_indigo.devices    = StubMock()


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
_indigo.variables  = StubMock()
_indigo.variable   = StubMock()
_indigo.trigger    = StubMock()
# No kDimmerAction: Indigo has none (dimmer actions are kDeviceAction.*), and a
# stub that invents one hid a dead dimmer handler for every release to 4.3.2.
for _name in ("kDeviceAction", "kSensorAction",
              "kUniversalAction", "kStateImageSel", "kProtocol"):
    setattr(_indigo, _name, StubMock())
sys.modules["indigo"] = _indigo

# plugin.py expects cwd == Server Plugin (for `from plugin_utils import …`) and
# its dir on sys.path. tests dir on path so `from zoo_manifest import …` works.
sys.path.insert(0, str(SERVER_DIR))
sys.path.insert(0, str(TESTS_DIR))
os.chdir(str(SERVER_DIR))

# The names the suite is built on. A module that loaded but lacks one of
# these is a harness fault, so it fails at load, loudly, before any test runs.
REQUIRED_NAMES = ("Plugin", "ShellyLink", "indigo", "log", "as_bool",
                  "stale_hook_reason", "request_never_sent",
                  "wanted_switch_config", "channel_specs",
                  "_SECRETS_INDIGO_IP", "_SECRETS_SHELLY_USER",
                  "_SECRETS_SHELLY_PASS", "_SECRETS_SHELLY_SUBNETS")
SECRET_NAMES = ("_SECRETS_INDIGO_IP", "_SECRETS_SHELLY_USER",
                "_SECRETS_SHELLY_PASS", "_SECRETS_SHELLY_SUBNETS")


def load_plugin_module(path, name="plugin"):
    """Execute plugin.py at `path` as module `name` and check it.

    No catch round exec_module. plugin.py's module level only defines names
    (Plugin() is never built at import), so ANY exception is a real fault.
    Catching it, as this file once did, left a half-executed module whose
    tests failed with "no attribute" errors that said nothing about the
    cause, or passed on code that never ran. A module that loads but lacks a
    name in REQUIRED_NAMES, uses another indigo, or holds any secret other
    than the blank stand-in's raises ImportError naming what is wrong.
    Guard: tests/test_harness_patch_restore.py.
    """
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    missing = [n for n in REQUIRED_NAMES if not hasattr(module, n)]
    if missing:
        raise ImportError(f"plugin.py loaded without {', '.join(missing)}: "
                          "the test harness cannot run")
    if module.indigo is not _indigo:
        raise ImportError("plugin.py is not using the test stub of indigo")
    if any(getattr(module, n) != "" for n in SECRET_NAMES):
        raise ImportError("plugin.py holds secrets other than the blank stand-in")
    return module


_plugin = load_plugin_module(SERVER_DIR / "plugin.py")


@pytest.fixture
def plugin_mod():
    """The imported plugin module — for the pure classifier under test."""
    return _plugin
