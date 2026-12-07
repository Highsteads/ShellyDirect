#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_missing_readings_other_polls.py
# Description: The Uni, i4, dimmer, RGBW, cover and BLU sensor polls write a
#              reading only when the reply carries it. A missing or null field
#              is unknown: no "off" input, no 0.0 V, no 0 W, no "stopped"
#              cover, and one bad BLU reading does not stop the others. A real
#              false or 0 is still written. The reply shapes follow the Shelly
#              Gen2+ RPC fields the plugin already reads (Input.GetStatus
#              "state", null for a button input; Voltmeter.GetStatus
#              "voltage"; Light/RGB/RGBW.GetStatus "output", "brightness",
#              "apower", "rgb", "white"; Cover.GetStatus "state",
#              "current_pos", "obstructed"). No such device exists to capture
#              a real reply from.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import types


IP = "192.168.1.70"


class Dev:
    def __init__(self, type_id, name="Porch Relay", states=None, props=None):
        self.id           = 401
        self.name         = name
        self.deviceTypeId = type_id
        self.pluginProps  = {"ip_address": IP, "channel_id": "0", "has_pm": True}
        if props:
            self.pluginProps.update(props)
        self.states  = dict(states or {})
        self.written = []

    def updateStatesOnServer(self, kv):
        for item in kv:
            self.states[item["key"]] = item["value"]
            self.written.append(item["key"])

    def updateStateOnServer(self, key, value, **_k):
        self.states[key] = value
        self.written.append(key)


class Resp:
    def __init__(self, payload, status=200):
        self.payload     = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"{self.status_code} error")

    def json(self):
        return self.payload


class _Logger:
    def __init__(self):
        self.lines = []

    def debug(self, msg, *a, **k):
        self.lines.append(str(msg))

    info = warning = error = debug


def _host(plugin_mod, replies):
    marks = []

    def _rget(url, params=None, timeout=None):
        for frag, resp in replies.items():
            if frag in url:
                return resp
        return Resp({}, status=404)

    host = types.SimpleNamespace(
        logger=_Logger(), last_polled={}, pluginPrefs={}, BLU_STALE_HOURS_DEFAULT=12,
        _target_ip=lambda d, **_k: IP,
        _rget=_rget,
        _pref_int=plugin_mod.Plugin._pref_int,
        _mirror_states=lambda *a, **k: None,
        _capture_unhandled_fields=lambda *a, **k: None,
        _poll_inputs=lambda *a, **k: None,
        _rgbw_set_component=lambda d, ip: "RGB",
        _mark_online=lambda d: marks.append("online"),
        _mark_offline=lambda d, r="": marks.append("offline"),
        _poll_failed=lambda d, r="": marks.append(("failed", r)))
    return host, marks


# ── Uni ──────────────────────────────────────────────────────────────────────

def test_uni_null_voltage_and_null_input_write_nothing_and_the_poll_succeeds(plugin_mod):
    host, marks = _host(plugin_mod, {
        "Switch.GetStatus":       Resp({"id": 0}),
        "Input.GetStatus?id=0":   Resp({"id": 0, "state": None}),
        "Input.GetStatus?id=1":   Resp({"id": 1}),
        "Voltmeter.GetStatus?id=0": Resp({"id": 0, "voltage": None}),
        "Voltmeter.GetStatus?id=1": Resp({"id": 1}),
    })
    dev = Dev("shellyUni", states={"onOffState": True, "input0": True, "voltage0": 12.6})
    plugin_mod.Plugin._poll_uni(host, dev)
    assert dev.written == []
    assert dev.states["voltage0"] == 12.6 and dev.states["input0"] is True
    assert marks == ["online"], "a null voltage used to fail the whole poll"


def test_uni_real_readings_including_false_and_0_v_are_written(plugin_mod):
    host, marks = _host(plugin_mod, {
        "Switch.GetStatus":       Resp({"id": 0, "output": False}),
        "Input.GetStatus?id=0":   Resp({"id": 0, "state": False}),
        "Input.GetStatus?id=1":   Resp({"id": 1, "state": True}),
        "Voltmeter.GetStatus?id=0": Resp({"id": 0, "voltage": 0.0}),
        "Voltmeter.GetStatus?id=1": Resp({"id": 1, "voltage": 12.1}),
    })
    dev = Dev("shellyUni", states={"onOffState": True})
    plugin_mod.Plugin._poll_uni(host, dev)
    assert dev.states["onOffState"] is False
    assert dev.states["input0"] is False and dev.states["input1"] is True
    assert dev.states["voltage0"] == 0.0 and dev.states["voltage1"] == 12.1


# ── i4 ───────────────────────────────────────────────────────────────────────

def test_i4_button_inputs_report_null_and_are_not_written_as_off(plugin_mod):
    host, marks = _host(plugin_mod, {
        "Input.GetStatus?id=0": Resp({"id": 0, "state": None}),
        "Input.GetStatus?id=1": Resp({"id": 1, "state": False}),
        "Input.GetStatus?id=2": Resp({"id": 2}),
        "Input.GetStatus?id=3": Resp({"id": 3, "state": True}),
    })
    dev = Dev("shellyI4", states={"onOffState": True})
    plugin_mod.Plugin._poll_i4(host, dev)
    assert "onOffState" not in dev.written and dev.states["onOffState"] is True
    assert dev.states["input1"] is False and dev.states["input3"] is True
    assert "input2" not in dev.states
    assert marks == ["online"]


# ── dimmer ───────────────────────────────────────────────────────────────────

def test_dimmer_partial_reply_writes_only_what_it_carries(plugin_mod):
    host, _ = _host(plugin_mod, {"Light.GetStatus": Resp({"id": 0, "brightness": 40})})
    dev = Dev("shellyDimmer", states={"onOffState": True, "powerWatts": 9.5})
    plugin_mod.Plugin._poll_dimmer(host, dev)
    assert dev.written == ["brightnessLevel"]
    assert dev.states["powerWatts"] == 9.5 and dev.states["onOffState"] is True


def test_dimmer_real_off_and_0_w_are_written(plugin_mod):
    host, _ = _host(plugin_mod, {"Light.GetStatus": Resp(
        {"id": 0, "output": False, "brightness": 0, "apower": 0.0})})
    dev = Dev("shellyDimmer", states={"onOffState": True, "powerWatts": 9.5})
    plugin_mod.Plugin._poll_dimmer(host, dev)
    assert dev.states["onOffState"] is False
    assert dev.states["brightnessLevel"] == 0 and dev.states["powerWatts"] == 0.0


# ── RGBW ─────────────────────────────────────────────────────────────────────

def test_rgbw_partial_reply_writes_only_what_it_carries(plugin_mod):
    host, _ = _host(plugin_mod, {"RGB.GetStatus": Resp({"id": 0, "output": True})})
    dev = Dev("shellyRGBW", states={"brightnessLevel": 70, "redLevel": 200,
                                    "powerWatts": 4.0, "whiteLevel": 10})
    plugin_mod.Plugin._poll_rgbw(host, dev)
    assert dev.states["onOffState"] is True
    assert dev.states["brightnessLevel"] == 70 and dev.states["redLevel"] == 200
    assert dev.states["powerWatts"] == 4.0 and dev.states["whiteLevel"] == 10


def test_rgbw_full_reply_is_written(plugin_mod):
    host, _ = _host(plugin_mod, {"RGB.GetStatus": Resp(
        {"id": 0, "output": False, "brightness": 0, "rgb": [0, 10, 255],
         "white": 0, "apower": 0.0})})
    dev = Dev("shellyRGBW")
    plugin_mod.Plugin._poll_rgbw(host, dev)
    assert dev.states["onOffState"] is False and dev.states["brightnessLevel"] == 0
    assert (dev.states["redLevel"], dev.states["greenLevel"], dev.states["blueLevel"]) == (0, 10, 255)
    assert dev.states["whiteLevel"] == 0 and dev.states["powerWatts"] == 0.0


# ── cover ────────────────────────────────────────────────────────────────────

def test_cover_with_no_state_is_not_written_as_stopped_or_closed(plugin_mod):
    host, marks = _host(plugin_mod, {"Cover.GetStatus": Resp({"id": 0, "current_pos": 40})})
    dev = Dev("shellyCover", states={"coverState": "open", "onOffState": True,
                                     "obstructed": True})
    plugin_mod.Plugin._poll_cover(host, dev)
    assert dev.states["coverState"] == "open" and dev.states["onOffState"] is True
    assert dev.states["obstructed"] is True
    assert dev.states["currentPosition"] == 40
    assert marks == ["online"]


def test_cover_real_state_is_written(plugin_mod):
    host, _ = _host(plugin_mod, {"Cover.GetStatus": Resp(
        {"id": 0, "state": "closed", "current_pos": 0, "obstructed": False})})
    dev = Dev("shellyCover", states={"coverState": "open", "onOffState": True})
    plugin_mod.Plugin._poll_cover(host, dev)
    assert dev.states["coverState"] == "closed" and dev.states["onOffState"] is False
    assert dev.states["obstructed"] is False and dev.states["currentPosition"] == 0


# ── BLU sensor: one bad reading does not stop the rest ───────────────────────

def test_one_bad_blu_reading_is_skipped_and_the_rest_are_written(plugin_mod, monkeypatch):
    host, marks = _host(plugin_mod, {})
    now = 1790460000
    monkeypatch.setattr(plugin_mod.time, "time", lambda: now)
    host._gateway_components = lambda ip: []
    host._blu_sensor_readings = lambda comps, bid: (
        {"rssi": -70, "battery": "n/a", "last_updated_ts": now - 60},
        [(2, "warm", 1), (3, 55.0, 2), (1, 97, 3)])
    host._obj_name_map = lambda ip, ids: {1: "battery", 2: "temperature", 3: "humidity"}
    dev = Dev("shellyBluSensor", props={"bthome_id": "200", "display_kind": "value"})
    plugin_mod.Plugin._poll_blu_sensor(host, dev)
    assert "temperature" not in dev.states
    assert dev.states["humidity"] == 55.0 and dev.states["battery"] == 97
    assert dev.states["rssi"] == -70
    assert marks == ["online"]
