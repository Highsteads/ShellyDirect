#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_lock_off.py
# Description: Lock Off stops Indigo switching a device off: Turn Off, Toggle
#              to off, Turn On For N Seconds and brightness 0 are refused with
#              one warning and nothing is sent, on a relay and on a dimmer
#              alike, whether the setting arrives as a real bool or as text.
#              Turn On, and anything on a device that is not locked, is sent
#              as before. These tests drive the real Plugin methods with
#              requests.get replaced by a recorder.
# Author:      CliveS & Claude Fable 5.2
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import types
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from command_wire import OK, Dev, build_rig, levels

SERVER_DIR = (Path(__file__).resolve().parent.parent / "ShellyDirect.indigoPlugin"
              / "Contents" / "Server Plugin")

TURN_ON, TURN_OFF, TOGGLE, SET_BRIGHTNESS, BRIGHTEN_BY, DIM_BY = 4, 5, 6, 7, 8, 9

LOCKED   = [True, "true", "True", "1", "yes"]
UNLOCKED = [False, "false", "False", "0", "", None, "missing"]


@pytest.fixture
def rig(plugin_mod, monkeypatch):
    return build_rig(plugin_mod, monkeypatch)


def _dev(lock, type_id="shellyRelay", on=True, name="Always On Plug", level=50):
    dev = Dev(type_id=type_id, name=name, on=on)
    dev.states["brightnessLevel"] = level
    if lock != "missing":
        dev.pluginProps["lock_off"] = lock
    return dev


def _std(rig, dev, device_action, value=None):
    rig.p.actionControlDevice(
        types.SimpleNamespace(deviceAction=device_action, actionValue=value), dev)


def _dim(rig, dev, device_action, value=None):
    rig.p.actionControlDimmer(
        types.SimpleNamespace(deviceAction=device_action, actionValue=value), dev)


def _refused(rig, wire, dev, line):
    assert wire.sent() == [] and dev.written == {}
    assert rig.log == [("WARNING", f"[{dev.name}] {line}")]


OFF_LINE    = "Turn Off blocked - device is locked"
TOGGLE_LINE = "Toggle to Off blocked - device is locked"
ZERO_LINE   = "Brightness 0 blocked - device is locked"


# ── the relay ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lock", LOCKED, ids=repr)
def test_a_locked_relay_refuses_turn_off_and_toggle_to_off(rig, lock):
    wire = rig.wire({})
    dev = _dev(lock)
    _std(rig, dev, TURN_OFF)
    _refused(rig, wire, dev, OFF_LINE)
    rig.log.clear()
    _std(rig, dev, TOGGLE)
    _refused(rig, wire, dev, TOGGLE_LINE)


@pytest.mark.parametrize("lock", UNLOCKED, ids=repr)
def test_a_relay_that_is_not_locked_is_switched_off(rig, lock):
    """The text "false" used to count as locked, because any text is true."""
    wire = rig.wire({"Switch.Set": [OK]})
    dev = _dev(lock)
    _std(rig, dev, TURN_OFF)
    dev.onState = True
    _std(rig, dev, TOGGLE)
    assert [c["params"]["on"] for c in wire.calls] == ["false", "false"]
    assert levels(rig, "WARNING") == []


@pytest.mark.parametrize("lock", LOCKED, ids=repr)
def test_a_locked_relay_is_still_switched_on(rig, lock):
    wire = rig.wire({"Switch.Set": [OK]})
    dev = _dev(lock, on=False)
    _std(rig, dev, TURN_ON)
    _std(rig, dev, TOGGLE)                              # off -> on is not a turn-off
    assert [c["params"]["on"] for c in wire.calls] == ["true", "true"]
    assert rig.log == []


@pytest.mark.parametrize("lock, sends", [(v, []) for v in LOCKED]
                         + [(v, ["Switch.Set"]) for v in UNLOCKED], ids=repr)
def test_turn_on_for_seconds_honours_the_lock_however_it_is_stored(
        rig, monkeypatch, lock, sends):
    wire = rig.wire({"Switch.Set": [OK]})
    dev = _dev(lock)
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.p.actionOnForSeconds(types.SimpleNamespace(deviceId=dev.id, props={"seconds": "2"}))
    assert wire.sent() == sends
    assert len(levels(rig, "WARNING")) == (0 if sends else 1)


# ── a dimmer or light, through the standard on/off controls ──────────────────

@pytest.mark.parametrize("type_id", ["shellyDimmer", "shellyRGBW"])
@pytest.mark.parametrize("lock", LOCKED, ids=repr)
def test_a_locked_light_refuses_turn_off_and_toggle_to_off(rig, type_id, lock):
    wire = rig.wire({})
    dev = _dev(lock, type_id=type_id, name="Hall Dimmer")
    dev.pluginProps["rgbw_profile"] = "light"
    _std(rig, dev, TURN_OFF)
    _refused(rig, wire, dev, OFF_LINE)
    rig.log.clear()
    _std(rig, dev, TOGGLE)
    _refused(rig, wire, dev, TOGGLE_LINE)


# ── a dimmer, through the dimmer handler ─────────────────────────────────────

@pytest.mark.parametrize("lock", LOCKED, ids=repr)
@pytest.mark.parametrize("device_action, value, level, line", [
    (TURN_OFF, None, 50, OFF_LINE),
    (TOGGLE, None, 50, TOGGLE_LINE),
    (SET_BRIGHTNESS, 0, 50, ZERO_LINE),
    (SET_BRIGHTNESS, -5, 50, ZERO_LINE),
    (DIM_BY, 50, 50, ZERO_LINE),
    (DIM_BY, 80, 50, ZERO_LINE)],
    ids=["turn-off", "toggle", "brightness-0", "brightness-below-0", "dim-to-0",
         "dim-past-0"])
def test_a_locked_dimmer_refuses_every_way_to_off(rig, lock, device_action, value,
                                                  level, line):
    wire = rig.wire({})
    dev = _dev(lock, type_id="shellyDimmer", name="Hall Dimmer", level=level)
    _dim(rig, dev, device_action, value)
    _refused(rig, wire, dev, line)


@pytest.mark.parametrize("lock", LOCKED, ids=repr)
@pytest.mark.parametrize("device_action, value, on, sends", [
    (TURN_ON, None, False, {"on": "true"}),
    (TOGGLE, None, False, {"on": "true"}),
    (SET_BRIGHTNESS, 1, True, {"on": "true", "brightness": 1}),
    (SET_BRIGHTNESS, 60, True, {"on": "true", "brightness": 60}),
    (BRIGHTEN_BY, 10, True, {"on": "true", "brightness": 60}),
    (DIM_BY, 49, True, {"on": "true", "brightness": 1})],
    ids=["turn-on", "toggle-to-on", "brightness-1", "brightness-60", "brighten",
         "dim-to-1"])
def test_a_locked_dimmer_still_takes_anything_that_leaves_it_on(rig, lock, device_action,
                                                                value, on, sends):
    wire = rig.wire({"Light.Set": [OK]})
    dev = _dev(lock, type_id="shellyDimmer", name="Hall Dimmer", on=on)
    _dim(rig, dev, device_action, value)
    assert [c["params"] for c in wire.calls] == [{"id": 0, **sends}]
    assert rig.log == []


@pytest.mark.parametrize("lock", UNLOCKED, ids=repr)
@pytest.mark.parametrize("device_action, value, sends", [
    (TURN_OFF, None, {"on": "false"}),
    (TOGGLE, None, {"on": "false"}),
    (SET_BRIGHTNESS, 0, {"on": "false", "brightness": 0}),
    (DIM_BY, 50, {"on": "false", "brightness": 0})],
    ids=["turn-off", "toggle", "brightness-0", "dim-to-0"])
def test_a_dimmer_that_is_not_locked_goes_off_as_before(rig, lock, device_action, value,
                                                        sends):
    wire = rig.wire({"Light.Set": [OK]})
    dev = _dev(lock, type_id="shellyDimmer", name="Hall Dimmer")
    _dim(rig, dev, device_action, value)
    assert [c["params"] for c in wire.calls] == [{"id": 0, **sends}]
    assert levels(rig, "WARNING") == []


# ── the plugin's own Set Brightness action ───────────────────────────────────

@pytest.mark.parametrize("lock", LOCKED, ids=repr)
def test_set_brightness_of_nought_is_refused_on_a_locked_dimmer(rig, monkeypatch, lock):
    wire = rig.wire({"Light.Set": [OK]})
    dev = _dev(lock, type_id="shellyDimmer", name="Hall Dimmer")
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.p.actionSetBrightness(types.SimpleNamespace(deviceId=dev.id,
                                                    props={"brightness": "0"}))
    _refused(rig, wire, dev, ZERO_LINE)
    rig.log.clear()
    rig.p.actionSetBrightness(types.SimpleNamespace(deviceId=dev.id,
                                                    props={"brightness": "1"}))
    assert [c["params"] for c in wire.calls] == [{"id": 0, "on": "true", "brightness": 1}]
    assert rig.log == []


@pytest.mark.parametrize("lock", UNLOCKED, ids=repr)
def test_set_brightness_of_nought_is_sent_when_not_locked(rig, monkeypatch, lock):
    wire = rig.wire({"Light.Set": [OK]})
    dev = _dev(lock, type_id="shellyDimmer", name="Hall Dimmer")
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.p.actionSetBrightness(types.SimpleNamespace(deviceId=dev.id,
                                                    props={"brightness": "0"}))
    assert [c["params"] for c in wire.calls] == [{"id": 0, "on": "false", "brightness": 0}]


# ── what the dialogs say ─────────────────────────────────────────────────────

def _field_text(xml_name, owner_tag, owner_id, field_id):
    owner = next(e for e in ET.parse(SERVER_DIR / xml_name).getroot().iter(owner_tag)
                 if e.get("id") == owner_id)
    field = next(f for f in owner.iter("Field") if f.get("id") == field_id)
    return " ".join(field.findtext("Label").split())


def test_the_lock_off_help_says_what_it_covers_and_what_it_cannot():
    label = _field_text("Devices.xml", "Device", "shellyRelay", "lock_off")
    text  = _field_text("Devices.xml", "Device", "shellyRelay", "hlpLock")
    assert "Indigo" in label and "power monitor" not in label
    for covered in ("Turn Off", "Toggle", "All Off", "Turn On For N Seconds",
                    "brightness 0"):
        assert covered in text, covered
    for not_covered in ("own button", "Shelly app", "schedule set on the Shelly"):
        assert not_covered in text, not_covered
    assert "Turn On still works" in text


def test_the_on_for_seconds_help_says_decimals_are_taken_and_a_lock_refuses_it():
    text = _field_text("Actions.xml", "Action", "actionOnForSeconds", "hlp")
    assert "decimal" in text and "2.5" in text
    assert "refused" in text and "Lock Off" in text
