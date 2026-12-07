#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_dimmer_steps_and_lock_reading.py
# Description: Dim By on a light that reads off sends nothing (it used to
#              switch the light on at a lower level). A missing brightness or
#              step gives a plain line and sends nothing, never "exception".
#              Lock Off read from props that cannot be read is locked.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import types

import pytest

from command_wire import OK, Dev, build_rig, levels

SET_BRIGHTNESS, BRIGHTEN_BY, DIM_BY = 7, 8, 9


@pytest.fixture
def rig(plugin_mod, monkeypatch):
    return build_rig(plugin_mod, monkeypatch)


def _dimmer(on=True, level=50):
    dev = Dev(type_id="shellyDimmer", name="Desk Lamp Dimmer", on=on)
    dev.states["brightnessLevel"] = level
    return dev


def _act(rig, dev, device_action, value=None):
    rig.p.actionControlDevice(
        types.SimpleNamespace(deviceAction=device_action, actionValue=value), dev)


def test_dim_by_on_a_light_that_is_off_sends_nothing(rig):
    wire = rig.wire({"Light.Set": [OK]})
    dev = _dimmer(on=False, level=50)
    _act(rig, dev, DIM_BY, 10)
    assert wire.calls == [] and dev.written == {}
    assert levels(rig, "ERROR") == [] and levels(rig, "WARNING") == []
    assert any("Dim By sent nothing" in m for _l, m in rig.p.logger.lines)


def test_dim_by_on_a_light_that_is_on_still_dims_it(rig):
    wire = rig.wire({"Light.Set": [OK]})
    dev = _dimmer(on=True, level=50)
    _act(rig, dev, DIM_BY, 10)
    assert [(c["method"], c["params"]) for c in wire.calls] == [
        ("Light.Set", {"id": 0, "on": "true", "brightness": 40})]


@pytest.mark.parametrize("device_action, value, level, words", [
    (DIM_BY, None, 50, "Dim By not sent: no step was given"),
    (DIM_BY, 10, None, "Dim By not sent: its brightness is not known"),
    (BRIGHTEN_BY, "", 50, "Brighten By not sent: no step was given"),
    (BRIGHTEN_BY, 10, None, "Brighten By not sent: its brightness is not known"),
    (SET_BRIGHTNESS, None, 50, "Set Brightness not sent: no brightness was given"),
    (SET_BRIGHTNESS, "nan", 50, "Set Brightness not sent: no brightness was given")],
    ids=["dim-no-step", "dim-no-level", "brighten-no-step", "brighten-no-level",
         "set-none", "set-nan"])
def test_a_missing_number_is_a_plain_line_and_nothing_is_sent(
        rig, device_action, value, level, words):
    wire = rig.wire({"Light.Set": [OK]})
    dev = _dimmer(on=True, level=level)
    _act(rig, dev, device_action, value)
    assert wire.calls == [] and dev.written == {}
    assert levels(rig, "WARNING") == [f"[Desk Lamp Dimmer] {words}"]
    assert not any("exception" in m for _l, m in rig.log)


# ── Lock Off: props that cannot be read lock the device (audit M37) ──────────

class _UnreadableProps:
    def get(self, *_a, **_k):
        raise RuntimeError("props not readable")


def test_unreadable_props_read_as_locked(plugin_mod):
    dev = types.SimpleNamespace(pluginProps=_UnreadableProps())
    assert plugin_mod.is_locked(dev) is True


def test_a_relay_with_unreadable_props_is_not_switched_off(rig):
    wire = rig.wire({"Switch.Set": [OK]})
    dev = Dev(on=True)
    rig.p._command_ip = lambda d: "192.168.1.50"
    dev.pluginProps = _UnreadableProps()
    _act(rig, dev, rig.mod.indigo.kDeviceAction.TurnOff)
    assert wire.calls == []
    assert levels(rig, "WARNING") == ["[Side Gate Relay] Turn Off blocked - device is locked"]
