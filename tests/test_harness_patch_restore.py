#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_harness_patch_restore.py
# Description: Guards for the test harness itself: the indigo stub survives a
#              monkeypatch undo that deletes the patched name (pytest 9.2),
#              plugin.py's load fails loudly, and the secrets are the blank
#              stand-in on every machine
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026 23:15 GMT
# Version:     1.0
"""Guards for tests/conftest.py.

pytest 9.2 undoes ``monkeypatch.setattr(obj, name, value)`` with a delete when
``name`` was not in ``obj.__dict__`` before the patch. These tests do that
delete by hand as well as through monkeypatch, so they fail on any pytest if
the stub goes back to a plain MagicMock.
"""
import sys
from unittest.mock import MagicMock

import pytest

from conftest import SECRET_KEYS, SECRET_NAMES, SERVER_DIR, load_plugin_module

STUB_PARTS = ("server", "devices", "variables", "variable", "trigger")


@pytest.mark.parametrize("part", STUB_PARTS)
def test_a_deleted_patch_leaves_the_method_readable(part):
    obj = getattr(sys.modules["indigo"], part)
    before = obj.someMethodNoTestUses
    obj.someMethodNoTestUses = lambda *a, **k: "patched"
    del obj.someMethodNoTestUses          # what the 9.2 undo does
    assert obj.someMethodNoTestUses is before


@pytest.mark.parametrize("namespace,method", [
    ("devices", "iter"), ("devices", "get"), ("server", "getPlugin"),
    ("server", "log"), ("variables", "iter"), ("trigger", "execute"),
])
def test_a_shared_method_survives_a_real_patch_undo(monkeypatch, namespace, method):
    target = getattr(sys.modules["indigo"], namespace)
    original = getattr(target, method)
    for _ in range(2):
        with monkeypatch.context() as patch:
            replacement = lambda *args, **kwargs: None  # noqa: E731
            patch.setattr(target, method, replacement)
            assert getattr(target, method) is replacement
        assert getattr(target, method) is original


def test_a_mock_given_as_the_patch_does_not_leak(monkeypatch):
    devices = sys.modules["indigo"].devices
    before = devices.iter
    with monkeypatch.context() as mp:
        mp.setattr(devices, "iter", MagicMock(return_value=["FAKE"]))
        assert devices.iter() == ["FAKE"]
    assert devices.iter is before


def test_the_device_lookup_still_answers_after_an_undo(monkeypatch):
    """conftest's indigo.devices[id] reads indigo.devices.iter(): after a
    patch of iter is undone, the lookup must still work."""
    devices = sys.modules["indigo"].devices
    dev = MagicMock()
    dev.id = 4242
    with monkeypatch.context() as mp:
        mp.setattr(devices, "iter", lambda *a, **k: [dev])
        assert devices[4242] is dev
    devices[1]            # no AttributeError after the undo


def test_a_plain_magicmock_does_have_the_fault():
    """The mutant: proves the checks above can fail."""
    m = MagicMock()
    _ = m.method
    m.method = 1
    del m.method
    with pytest.raises(AttributeError):
        _ = m.method


# ── plugin.py loads loudly ───────────────────────────────────────────────────

def _copy_plugin(tmp_path, extra):
    src = (SERVER_DIR / "plugin.py").read_text(encoding="utf-8")
    dst = tmp_path / "plugin_copy.py"
    dst.write_text(src + "\n" + extra + "\n", encoding="utf-8")
    return dst


def test_a_fault_at_import_is_not_swallowed(tmp_path):
    path = _copy_plugin(tmp_path, "raise NameError('planted fault')")
    try:
        with pytest.raises(NameError, match="planted fault"):
            load_plugin_module(path, name="plugin_copy_fault")
    finally:
        sys.modules.pop("plugin_copy_fault", None)


def test_a_missing_name_fails_the_load(tmp_path):
    path = _copy_plugin(tmp_path, "del ShellyLink")
    try:
        with pytest.raises(ImportError, match="ShellyLink"):
            load_plugin_module(path, name="plugin_copy_missing")
    finally:
        sys.modules.pop("plugin_copy_missing", None)


def test_the_real_plugin_loads_with_every_required_name(plugin_mod):
    assert sys.modules["plugin"] is plugin_mod
    assert hasattr(plugin_mod.Plugin, "runConcurrentThread")


# ── secrets: the blank stand-in, never the real file ─────────────────────────

def test_the_secrets_module_is_the_blank_stand_in():
    secrets = sys.modules["IndigoSecrets"]
    assert getattr(secrets, "__file__", None) is None
    for key in SECRET_KEYS:
        assert getattr(secrets, key) == ""


def test_the_plugin_holds_only_blank_secrets(plugin_mod):
    for name in SECRET_NAMES:
        assert getattr(plugin_mod, name) == ""


def test_a_plugin_holding_a_real_secret_fails_the_load(tmp_path):
    path = _copy_plugin(tmp_path, "_SECRETS_INDIGO_IP = '192.0.2.10'")
    try:
        with pytest.raises(ImportError, match="secrets"):
            load_plugin_module(path, name="plugin_copy_secret")
    finally:
        sys.modules.pop("plugin_copy_secret", None)
