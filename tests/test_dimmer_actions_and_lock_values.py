#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_dimmer_actions_and_lock_values.py
# Description: Indigo's Set Brightness, Brighten By and Dim By reach a Shelly
#              dimmer or RGBW through actionControlDevice (the only device
#              action callback Indigo calls), with Lock Off, the one try for a
#              device that reads offline and the missing-address line. On, off
#              and toggle are untouched for every type. Lock Off fails closed:
#              only a plainly false value leaves a device unlocked, and every
#              path that reads it agrees. A missing address names the command.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import types

import pytest

from command_wire import OK, Dev, build_rig, levels, read_timeout, refused

TURN_ON, TURN_OFF, TOGGLE, SET_BRIGHTNESS, BRIGHTEN_BY, DIM_BY = 4, 5, 6, 7, 8, 9

NOT_LOCKED = ["missing", None, "", "   ", False, 0, 0.0, "false", "FALSE", " False ",
              "0", "no", "No", "off", "OFF", "f", " F "]
LOCKED     = [True, 1, 2, 1.0, "true", "1", "yes", "on", "locked", "2", "enabled",
              [1], [], {"x": 1}]


@pytest.fixture
def rig(plugin_mod, monkeypatch):
    return build_rig(plugin_mod, monkeypatch)


def _dev(type_id="shellyDimmer", lock="missing", on=True, level=50, name="Desk Lamp Dimmer"):
    dev = Dev(type_id=type_id, name=name, on=on)
    dev.states["brightnessLevel"] = level
    dev.pluginProps["rgbw_profile"] = "light"
    if lock != "missing":
        dev.pluginProps["lock_off"] = lock
    return dev


def _act(rig, dev, device_action, value=None):
    rig.p.actionControlDevice(
        types.SimpleNamespace(deviceAction=device_action, actionValue=value), dev)


# ── finding 168: the brightness actions reach the dimmer ─────────────────────

@pytest.mark.parametrize("type_id", ["shellyDimmer", "shellyRGBW"])
@pytest.mark.parametrize("device_action, value, sends, level", [
    (SET_BRIGHTNESS, 60, {"on": "true", "brightness": 60}, 60),
    (BRIGHTEN_BY, 10, {"on": "true", "brightness": 60}, 60),
    (DIM_BY, 20, {"on": "true", "brightness": 30}, 30),
    (SET_BRIGHTNESS, 0, {"on": "false", "brightness": 0}, 0)],
    ids=["set-brightness", "brighten-by", "dim-by", "set-0"])
def test_each_brightness_action_is_sent_through_actionControlDevice(
        rig, type_id, device_action, value, sends, level):
    wire = rig.wire({"Light.Set": [OK]})
    dev = _dev(type_id)
    _act(rig, dev, device_action, value)
    assert [(c["method"], c["params"]) for c in wire.calls] == [("Light.Set", {"id": 0, **sends})]
    assert dev.written["brightnessLevel"] == level
    assert dev.written["onOffState"] is (level > 0)
    assert levels(rig, "ERROR") == [] and levels(rig, "WARNING") == []


@pytest.mark.parametrize("device_action, value", [(SET_BRIGHTNESS, 0), (DIM_BY, 50)],
                         ids=["brightness-0", "dim-to-0"])
def test_a_locked_dimmer_refuses_brightness_0_through_actionControlDevice(
        rig, device_action, value):
    wire = rig.wire({"Light.Set": [OK]})
    dev = _dev(lock=True)
    _act(rig, dev, device_action, value)
    assert wire.calls == [] and dev.written == {}
    assert rig.log == [("WARNING", "[Desk Lamp Dimmer] Brightness 0 blocked - device is locked")]


def test_a_dimmer_that_reads_offline_gets_one_try(rig):
    wire = rig.wire({"Light.Set": [refused]})
    dev = _dev()
    dev.states["deviceOnline"] = False
    _act(rig, dev, SET_BRIGHTNESS, 40)
    assert wire.sent() == ["Light.Set"]
    assert dev.written == {}
    assert len(levels(rig, "ERROR")) == 1


def test_a_dimmer_that_reads_online_is_tried_again_after_a_refusal(rig):
    """The same request as before for a device that reads online."""
    wire = rig.wire({"Light.Set": [refused, OK]})
    dev = _dev()
    _act(rig, dev, SET_BRIGHTNESS, 40)
    assert wire.sent() == ["Light.Set", "Light.Set"]
    assert dev.written["brightnessLevel"] == 40


def test_a_lost_reply_is_one_error_and_no_state(rig):
    wire = rig.wire({"Light.Set": [read_timeout]})
    dev = _dev()
    _act(rig, dev, BRIGHTEN_BY, 10)
    assert wire.sent() == ["Light.Set"], "a reply that may have been lost is not resent"
    assert dev.written == {}
    assert len(levels(rig, "ERROR")) == 1
    assert not any("failed to send" in m for m in levels(rig, "ERROR"))


def test_a_dimmer_with_no_address_says_so_once(rig):
    wire = rig.wire({})
    dev = _dev()
    dev.pluginProps["ip_address"] = "  "
    _act(rig, dev, SET_BRIGHTNESS, 40)
    assert wire.calls == []
    assert rig.log == [("ERROR", "[Desk Lamp Dimmer] Set Brightness not sent: "
                                 "no IP address configured")]


@pytest.mark.parametrize("device_action, sends", [
    (TURN_ON, {"on": "true"}), (TURN_OFF, {"on": "false"}), (TOGGLE, {"on": "false"})],
    ids=["on", "off", "toggle"])
def test_a_dimmer_on_off_and_toggle_are_as_before(rig, device_action, sends):
    wire = rig.wire({"Light.Set": [OK]})
    dev = _dev()
    dev.onState = True
    _act(rig, dev, device_action)
    assert [(c["method"], c["params"]) for c in wire.calls] == [("Light.Set", {"id": 0, **sends})]


@pytest.mark.parametrize("device_action, sends", [
    (TURN_ON, "true"), (TURN_OFF, "false"), (TOGGLE, "false")],
    ids=["on", "off", "toggle"])
def test_a_relay_on_off_and_toggle_are_untouched(rig, device_action, sends):
    wire = rig.wire({"Switch.Set": [OK]})
    dev = _dev("shellyRelay", name="Kettle Plug")
    dev.onState = True
    _act(rig, dev, device_action)
    assert wire.sent() == ["Switch.Set"]
    assert wire.calls[0]["params"]["on"] == sends


def test_a_brightness_action_on_a_relay_sends_nothing(rig):
    wire = rig.wire({})
    dev = _dev("shellyRelay", name="Kettle Plug")
    _act(rig, dev, SET_BRIGHTNESS, 40)
    assert wire.calls == [] and dev.written == {}


# ── N2: Lock Off fails closed ────────────────────────────────────────────────

@pytest.mark.parametrize("lock", NOT_LOCKED, ids=repr)
def test_is_locked_is_false_only_for_plainly_false_values(plugin_mod, lock):
    dev = _dev(lock=lock)
    assert plugin_mod.is_locked(dev) is False


@pytest.mark.parametrize("lock", LOCKED, ids=repr)
def test_is_locked_is_true_for_anything_else(plugin_mod, lock):
    dev = _dev(lock=lock)
    assert plugin_mod.is_locked(dev) is True


@pytest.mark.parametrize("lock", LOCKED, ids=repr)
def test_every_switch_off_path_refuses_a_locked_device(rig, monkeypatch, lock):
    wire = rig.wire({"Switch.Set": [OK], "Light.Set": [OK]})
    relay = _dev("shellyRelay", lock=lock, name="Kettle Plug")
    relay.onState = True
    _act(rig, relay, TURN_OFF)
    _act(rig, relay, TOGGLE)
    monkeypatch.setattr(rig.mod.indigo, "devices", {relay.id: relay})
    rig.p.actionOnForSeconds(types.SimpleNamespace(deviceId=relay.id, props={"seconds": "2"}))
    dimmer = _dev(lock=lock)
    _act(rig, dimmer, SET_BRIGHTNESS, 0)
    _act(rig, dimmer, DIM_BY, 90)
    monkeypatch.setattr(rig.mod.indigo, "devices", {dimmer.id: dimmer})
    rig.p.actionSetBrightness(types.SimpleNamespace(deviceId=dimmer.id,
                                                    props={"brightness": "0"}))
    assert wire.calls == []
    assert len(levels(rig, "WARNING")) == 6


@pytest.mark.parametrize("lock", NOT_LOCKED, ids=repr)
def test_every_switch_off_path_sends_for_an_unlocked_device(rig, monkeypatch, lock):
    wire = rig.wire({"Switch.Set": [OK], "Light.Set": [OK]})
    relay = _dev("shellyRelay", lock=lock, name="Kettle Plug")
    relay.onState = True
    _act(rig, relay, TURN_OFF)
    relay.onState = True
    _act(rig, relay, TOGGLE)
    dimmer = _dev(lock=lock)
    _act(rig, dimmer, SET_BRIGHTNESS, 0)
    assert wire.sent() == ["Switch.Set", "Switch.Set", "Light.Set"]
    assert levels(rig, "WARNING") == []


@pytest.mark.parametrize("lock, refused_", [(v, True) for v in ("locked", "2", [1])]
                         + [(v, False) for v in ("false", "0", None)], ids=repr)
def test_the_firmware_put_back_reads_the_lock_the_same_way(plugin_mod, lock, refused_):
    dev = _dev("shellyRelay", lock=lock, name="Kettle Plug")
    host = types.SimpleNamespace(
        _box_devices=lambda ip: [dev], _pref_int=plugin_mod.Plugin._pref_int,
        logger=types.SimpleNamespace(debug=lambda *a, **k: None),
        _rget=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stop here")))
    try:
        why = plugin_mod.Plugin._put_back_refusal(host, "192.168.1.50", 0, False,
                                                 {"timer": False}, 0)
    except RuntimeError:
        why = ""
    assert ("Lock Off is ticked" in (why or "")) is refused_


# ── N4: a missing address names the device and the command ──────────────────

@pytest.mark.parametrize("device_action, words", [
    (TURN_ON, "Turn On"), (TURN_OFF, "Turn Off"), (TOGGLE, "Toggle")])
def test_a_relay_with_no_address_names_the_command(rig, device_action, words):
    wire = rig.wire({})
    dev = _dev("shellyRelay", name="Kettle Plug")
    dev.pluginProps["ip_address"] = ""
    _act(rig, dev, device_action)
    assert wire.calls == []
    assert rig.log == [("ERROR", f"[Kettle Plug] {words} not sent: no IP address configured")]


def test_on_for_seconds_with_no_address_names_the_command(rig, monkeypatch):
    wire = rig.wire({})
    dev = _dev("shellyRelay", name="Kettle Plug")
    dev.pluginProps["ip_address"] = ""
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.p.actionOnForSeconds(types.SimpleNamespace(deviceId=dev.id, props={"seconds": "2"}))
    assert wire.calls == []
    assert rig.log == [("ERROR", "[Kettle Plug] Turn On For N Seconds not sent: "
                                 "no IP address configured")]
