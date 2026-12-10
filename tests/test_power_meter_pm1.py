#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_power_meter_pm1.py
# Description: v4.8.0, the Shelly Power Meter device (shellyPM): a meter with
#              no relay and one PM1 component (Plus PM Mini, PM Mini Gen 3,
#              Plug PM Gen 3). Discovery maps it, the poll writes only what the
#              Shelly sent, energy goes through the shared day/month code, the
#              midnight reset reads it, the live link knows its component, and
#              a new device says it is not yet proven.
#
#              Fixtures, and where they come from:
#              * DOCS_STATUS: the PM1.GetStatus example on Shelly's PM1
#                component page (shelly-api-docs.shelly.cloud/gen2/
#                ComponentsAndServices/PM1, read 10-12-2026), with pf and
#                aprtpower added as the page's field list describes them.
#              * RECORDED_STATUS: the "pm1:0" block of a real PM Mini Gen 3
#                (firmware 1.7.5) recorded in Luligu/matterbridge-shelly,
#                src/mock/shellypmminig3-84FCE63957F4.json (Apache-2.0). MAC
#                and ids left out.
#              No PM1 device has been tried here: built from the documents.
# Author:      CliveS & Claude Opus 5.5
# Date:        10-12-2026
# Version:     1.0

from __future__ import annotations

import types
import xml.etree.ElementTree as ET

import pytest
import requests

from test_energy_day_figures import _Dev, make_plugin   # noqa: F401  (fixture helpers)

DOCS_STATUS = {
    "id": 0, "voltage": 225.9, "current": 0.0, "apower": 0.0, "freq": 50,
    "pf": 0.98, "aprtpower": 0.0,
    "aenergy": {"total": 11.679, "by_minute": [0, 0, 0], "minute_ts": 1700000000},
    "ret_aenergy": {"total": 4.126, "by_minute": [0, 0, 0], "minute_ts": 1700000000},
    "errors": ["power_meter_failure", "out_of_range:voltage", "out_of_range:current",
               "out_of_range:apower", "out_of_range:aprtpower"],
}

RECORDED_STATUS = {
    "id": 0, "voltage": 234.5, "current": 0.043, "apower": 4.4, "freq": 50.1,
    "aenergy": {"total": 73112.963, "by_minute": [0, 0, 213.298], "minute_ts": 1779361680},
    "ret_aenergy": {"total": 0, "by_minute": [0, 0, 0], "minute_ts": 1779361680},
}


class FakeDev:
    def __init__(self, dev_id=21, name="Heat Pump Meter", states=None, props=None):
        self.id, self.name, self.deviceTypeId = dev_id, name, "shellyPM"
        self.pluginId    = "com.clives.indigoplugin.shellydirect"
        self.enabled     = True
        self.configured  = True
        self.pluginProps = {"ip_address": "192.168.1.61", "channel_id": "0"}
        self.pluginProps.update(props or {})
        self.states      = dict(states or {})

    def updateStatesOnServer(self, kv, **_kw):
        for item in kv:
            self.states[item["key"]] = item["value"]

    def updateStateOnServer(self, key, value, **_kw):
        self.states[key] = value


class FakeResp:
    def __init__(self, payload, status=200):
        self._payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code} error")

    def json(self):
        return self._payload


class _Logger:
    def __init__(self):
        self.lines = []

    def debug(self, msg, *a, **k):
        self.lines.append(str(msg))

    info = warning = error = debug


@pytest.fixture
def lines(plugin_mod, monkeypatch):
    out = []
    monkeypatch.setattr(plugin_mod, "log",
                        lambda msg, level="INFO": out.append((str(level).upper(), str(msg))))
    return out


def _host(plugin_mod, reply, energy=(0.5, 7.25)):
    calls = {"urls": [], "energy": [], "online": 0, "failed": []}

    def _rget(url, params=None, timeout=None):
        calls["urls"].append(url)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def _calc_energy(dev_id, wh, **kw):
        calls["energy"].append((wh, kw.get("max_w")))
        return energy

    def _mark_online(dev):
        calls["online"] += 1

    host = types.SimpleNamespace(
        logger=_Logger(), last_polled={}, PM_READINGS=plugin_mod.Plugin.PM_READINGS,
        _target_ip=lambda d, **_k: d.pluginProps["ip_address"],
        _rget=_rget, _calc_energy=_calc_energy,
        _mirror_states=lambda *a, **k: None,
        _capture_unhandled_fields=lambda *a, **k: None,
        _mark_online=_mark_online,
        _poll_failed=lambda d, r="": calls["failed"].append(r),
        _pref_int=plugin_mod.Plugin._pref_int,
        _get_total_wh=plugin_mod.Plugin._get_total_wh)
    return host, calls


# ── discovery ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("app", ["PlusPMMini", "MiniPMG3", "PlugPMG3", "MiniPMG3ZB"])
def test_the_named_power_meters_map_to_the_new_type(plugin_mod, app):
    out = plugin_mod.detect_shelly_devices({"app": app}, [])
    assert [(d["device_type_id"], d["channel"], d["has_pm"]) for d in out] == \
        [("shellyPM", 0, True)]


def test_an_unknown_app_with_only_a_pm1_component_is_a_power_meter(plugin_mod):
    # Shelly's device pages list PM1 and no Switch for these meters.
    keys = ["sys", "wifi", "ble", "cloud", "mqtt", "ws", "pm1:0"]
    out = plugin_mod.detect_shelly_devices({"app": "PMMiniG9"}, keys)
    assert [(d["device_type_id"], d["source"]) for d in out] == [("shellyPM", "components")]


def test_a_relay_with_a_pm1_component_stays_a_relay(plugin_mod):
    out = plugin_mod.detect_shelly_devices({"app": "NewRelay"}, ["switch:0", "pm1:0"])
    assert [(d["device_type_id"], d["has_pm"]) for d in out] == [("shellyRelay", True)]


def test_meters_tick_box_creates_power_meters_too(plugin_mod):
    assert "shellyPM" in plugin_mod.CREATE_FAMILIES["inc_meters"]


def test_one_device_per_meter(plugin_mod):
    specs = plugin_mod.channel_specs("PM Mini Gen 3", True, "shellyPM", 1)
    assert [(s["type_id"], s["channel"], s["suffix"]) for s in specs] == [("shellyPM", 0, "")]


# ── the poll ─────────────────────────────────────────────────────────────────

def test_a_recorded_status_writes_power_readings_and_energy(plugin_mod, lines):
    host, calls = _host(plugin_mod, FakeResp(RECORDED_STATUS))
    dev = FakeDev()
    plugin_mod.Plugin._poll_pm(host, dev)
    assert calls["urls"] == ["http://192.168.1.61/rpc/PM1.GetStatus?id=0"]
    assert dev.states["sensorValue"] == 4.4
    assert dev.states["voltage"] == 234.5
    assert dev.states["current"] == 0.043
    assert dev.states["frequencyHz"] == 50.1
    assert dev.states["energyReturnedKwh"] == 0.0
    assert dev.states["energyKwhToday"] == 0.5 and dev.states["energyKwhMonth"] == 7.25
    # the lifetime total in Wh goes to the shared energy code, at a relay's limit
    assert calls["energy"] == [(73112.963, plugin_mod.RESET_CLIMB_MAX_W)]
    # this Shelly sent no pf or aprtpower: nothing is made up for them
    assert "powerFactor" not in dev.states and "apparentPowerVA" not in dev.states
    assert "deviceErrors" not in dev.states      # no errors sent, none shown before
    assert calls["online"] == 1 and 21 in host.last_polled


def test_the_documented_status_writes_returned_energy_and_the_faults(plugin_mod, lines):
    host, _ = _host(plugin_mod, FakeResp(DOCS_STATUS))
    dev = FakeDev()
    plugin_mod.Plugin._poll_pm(host, dev)
    assert dev.states["energyReturnedKwh"] == pytest.approx(0.0041, abs=1e-4)
    assert dev.states["powerFactor"] == 0.98
    assert dev.states["apparentPowerVA"] == 0.0
    assert dev.states["deviceErrors"] == (
        "power meter fault, voltage beyond what it can measure, current beyond "
        "what it can measure, power beyond what it can measure and apparent "
        "power beyond what it can measure")
    assert any(lvl == "WARNING" and "reports a fault" in msg for lvl, msg in lines)


def test_a_missing_power_keeps_the_last_reading(plugin_mod, lines):
    host, calls = _host(plugin_mod, FakeResp({"id": 0, "voltage": 230.0}))
    dev = FakeDev(states={"sensorValue": 812.0, "energyKwhToday": 3.5})
    plugin_mod.Plugin._poll_pm(host, dev)
    assert dev.states["sensorValue"] == 812.0
    assert dev.states["energyKwhToday"] == 3.5
    assert calls["energy"] == []          # no total: the baseline is never touched


@pytest.mark.parametrize("bad", [None, "text", True, -5, float("nan")])
def test_an_unreadable_energy_total_is_not_a_reading(plugin_mod, lines, bad):
    host, calls = _host(plugin_mod, FakeResp({"apower": 10.0, "aenergy": {"total": bad},
                                              "ret_aenergy": {"total": bad}}))
    dev = FakeDev()
    plugin_mod.Plugin._poll_pm(host, dev)
    assert calls["energy"] == []
    assert "energyReturnedKwh" not in dev.states


def test_a_reply_that_is_not_a_table_writes_nothing(plugin_mod, lines):
    host, calls = _host(plugin_mod, FakeResp([1, 2]))
    dev = FakeDev(states={"sensorValue": 5.0})
    plugin_mod.Plugin._poll_pm(host, dev)
    assert dev.states == {"sensorValue": 5.0} and calls["online"] == 0


@pytest.mark.parametrize("exc, word", [
    (requests.exceptions.ConnectionError("down"), "no route"),
    (requests.exceptions.Timeout("slow"), "timed out"),
])
def test_an_unreachable_meter_is_a_failed_poll(plugin_mod, lines, exc, word):
    host, calls = _host(plugin_mod, exc)
    plugin_mod.Plugin._poll_pm(host, FakeDev())
    assert calls["failed"] and word in calls["failed"][0]


def test_alarm_flags_in_words_and_cleared(plugin_mod, lines):
    host, _ = _host(plugin_mod, FakeResp({"apower": 3100.0, "flags": ["overpower", "overcurrent"]}))
    dev = FakeDev()
    plugin_mod.Plugin._poll_pm(host, dev)
    assert dev.states["meterAlarms"] == "power above its alarm level and current above its alarm level"
    host2, _ = _host(plugin_mod, FakeResp({"apower": 100.0}))     # flags absent: none set
    plugin_mod.Plugin._poll_pm(host2, dev)
    assert dev.states["meterAlarms"] == ""


def test_an_unknown_flag_is_shown_in_quotes(plugin_mod):
    assert plugin_mod.device_errors_phrase(["overheat"], plugin_mod.METER_FLAG_WORDS) == '"overheat"'


def test_nothing_is_written_for_a_stopped_meter(plugin_mod, lines):
    host, _ = _host(plugin_mod, FakeResp(RECORDED_STATUS))
    host._stopped_ids = {21}
    dev = FakeDev()
    plugin_mod.Plugin._poll_pm(host, dev)
    assert dev.states == {}


def test_the_poll_keeps_the_error_state(plugin_mod, lines):
    seen = []

    class Dev(FakeDev):
        def updateStatesOnServer(self, kv, **kw):
            seen.append(kw)
            super().updateStatesOnServer(kv)

    host, _ = _host(plugin_mod, FakeResp(RECORDED_STATUS))
    plugin_mod.Plugin._poll_pm(host, Dev())
    assert seen == [{"clearErrorState": False}]


def test_the_poll_device_dispatch_reaches_it(plugin_mod):
    called = []
    host = types.SimpleNamespace(_stopping=False)
    for name in ("_poll_relay", "_poll_uni", "_poll_cover", "_poll_dimmer", "_poll_i4",
                 "_poll_em", "_poll_rgbw", "_poll_blu_sensor"):
        setattr(host, name, lambda d: called.append("wrong"))
    host._poll_pm = lambda d: called.append(d.id)
    plugin_mod.Plugin._poll_device(host, FakeDev())
    assert called == [21]


# ── midnight ─────────────────────────────────────────────────────────────────

def test_midnight_reads_a_power_meter_through_pm1(plugin_mod, monkeypatch, lines):
    dev = _Dev(dev_id=21, type_id="shellyPM")
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=150_000.0)
    urls = []
    inner = p._rget
    p._rget = lambda url, *a, **k: (urls.append(url), inner(url))[1]
    p.energy_data["21"] = {"day_baseline_wh": 140_000.0, "day_date": "2026-12-09",
                           "month_baseline_wh": 100_000.0, "month_date": "2026-12"}
    p._midnight_reset("2026-12-10")
    assert urls == ["http://192.168.1.5/rpc/PM1.GetStatus?id=0"]
    entry = p.energy_data["21"]
    assert entry["day_baseline_wh"] == 150_000.0 and entry["day_date"] == "2026-12-10"
    assert entry["history"] == [{"date": "2026-12-09", "kwh": 10.0}]


# ── live link, sensor value, the XML ─────────────────────────────────────────

def test_the_live_link_knows_the_pm1_component(plugin_mod):
    assert plugin_mod.link_components("shellyPM", 0) == ("pm1:0",)


def test_the_value_is_the_power(plugin_mod):
    assert plugin_mod.sensor_supports_props("shellyPM") == \
        {"SupportsOnState": False, "SupportsSensorValue": True}


def _devices_xml(plugin_mod):
    from conftest import SERVER_DIR
    return ET.parse(SERVER_DIR / "Devices.xml").getroot()


def test_the_device_type_declares_every_state_the_poll_writes(plugin_mod):
    root = _devices_xml(plugin_mod)
    (pm,) = [d for d in root.iter("Device") if d.get("id") == "shellyPM"]
    assert pm.get("type") == "sensor"
    states = {s.get("id") for s in pm.iter("State")}
    written = {key for key, _f, _u in plugin_mod.Plugin.PM_READINGS} | {
        "energyReturnedKwh", "energyKwhToday", "energyKwhMonth", "energyDate",
        "meterAlarms", "deviceErrors", "deviceOnline", "liveConnection"}
    assert written <= states
    assert "sensorValue" not in states          # native, from SupportsSensorValue
    fields = {f.get("id"): f for f in pm.iter("Field")}
    assert fields["SupportsSensorValue"].get("defaultValue") == "true"
    assert "is_3phase" not in fields


# ── not yet proven ───────────────────────────────────────────────────────────

class _Base:
    def deviceCreated(self, dev):
        self.base_called = True


def _created_host(plugin_mod):
    p = object.__new__(type("Host", (plugin_mod.Plugin, _Base), {}))
    p.logger   = _Logger()
    p.pluginId = "com.clives.indigoplugin.shellydirect"
    return p


def test_a_new_power_meter_says_it_is_not_yet_proven(plugin_mod, lines):
    p = _created_host(plugin_mod)
    p.deviceCreated(FakeDev(name="Heat Pump Meter"))
    (line,) = [m for lvl, m in lines if lvl == "INFO"]
    assert '"Heat Pump Meter"' in line and "not yet been proven" in line
    assert line.isascii() and p.base_called


def test_a_proven_type_or_another_plugins_device_says_nothing(plugin_mod, lines):
    p = _created_host(plugin_mod)
    relay = FakeDev()
    relay.deviceTypeId = "shellyRelay"
    p.deviceCreated(relay)
    other = FakeDev()
    other.pluginId = "com.example.other"
    p.deviceCreated(other)
    assert lines == [] and p.base_called
