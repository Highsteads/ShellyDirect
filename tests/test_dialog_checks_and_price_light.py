#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_dialog_checks_and_price_light.py
# Description: The plugin's Configure checks (every field accepts blank, the
#              value a house saves today and a never-saved default of each
#              type, and refuses one bad value on its own field), the device
#              dialog's restart test and Channel menus, the Set Light Effect
#              wording, help text, and the price light: one pass at a time, a
#              price that is not known uncolours the ring after a while, a
#              rate time with no zone is said once and shows no band, and a
#              plug not opted in is never sent anything.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import json
import threading
import time
import types
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from test_mac_identity import FakeDev
from test_webhook_identity import Devices, Resp

SERVER = Path(__file__).resolve().parent.parent / "ShellyDirect.indigoPlugin" / "Contents" / "Server Plugin"


# ── 1. Configure (findings 19, 69, 124) ─────────────────────────────────────

def _prefs(**over):
    """Configure as a house saves it today: the server address and subnets
    blank (IndigoSecrets supplies them), port 8178, the price light ticked
    with its two default thresholds."""
    values = {"indigo_server_ip": "", "discovery_subnets": "192.168.1",
              "webhook_port": "8178", "battery_stale_hours": "12",
              "mac_verify_minutes": "60", "price_light_enabled": True,
              "price_cheap_below": "20", "price_peak_above": "30",
              "timeout_secs": "3", "stale_minutes": "10", "logLevel": "20"}
    values.update(over)
    return values


def _check(plugin_mod, values):
    host = types.SimpleNamespace()
    ok, _v, errors = plugin_mod.Plugin.validatePrefsConfigUi(host, values)
    return ok, dict(errors)


@pytest.fixture
def no_secrets(plugin_mod, monkeypatch):
    monkeypatch.setattr(plugin_mod, "_SECRETS_INDIGO_IP", "")
    monkeypatch.setattr(plugin_mod, "_SECRETS_SHELLY_SUBNETS", "")


def test_the_house_settings_save_as_they_are(plugin_mod, monkeypatch):
    monkeypatch.setattr(plugin_mod, "_SECRETS_INDIGO_IP", "192.168.1.9")
    monkeypatch.setattr(plugin_mod, "_SECRETS_SHELLY_SUBNETS", "192.168.1")
    assert _check(plugin_mod, _prefs(discovery_subnets="")) == (True, {})


def test_a_never_saved_install_with_its_own_types_saves(plugin_mod, no_secrets):
    values = _prefs(webhook_port=8178, battery_stale_hours=12, mac_verify_minutes=60,
                    price_cheap_below=20.0, price_peak_above=30.0, price_light_enabled="true")
    assert _check(plugin_mod, values) == (True, {})


@pytest.mark.parametrize("field,good,bad", [
    ("webhook_port",        ["", "8178", 8178, " 8178 ", "1024", "65535", None,
                             "1", "80", "443", "1023", 80],
                            ["0", 0, "abc", "70000", "65536", "8178.5", "81²78", True, False,
                             "-8178"]),
    ("battery_stale_hours", ["", "12", 12, "1", 12.0, "8760", "8761", "100000", 100000],
                            ["0", "-1", "x", "nan", "inf", "1²", False, True, "9" * 5000]),
    ("indigo_server_ip",    ["", "192.168.1.5", "indigo-mac.local", "indigo", None],
                            ["192.168.1.300", "192.168.1", "http://192.168.1.5", "192.168.1.x",
                             "192.168.1.5:8176", "192.168.1.²", "two words"]),
])
def test_each_field_takes_blank_and_good_values_and_refuses_bad_ones(
        plugin_mod, no_secrets, field, good, bad):
    for value in good:
        ok, errors = _check(plugin_mod, _prefs(**{field: value}))
        assert ok and not errors, f"{field}={value!r} must save"
    for value in bad:
        ok, errors = _check(plugin_mod, _prefs(**{field: value}))
        assert not ok and list(errors) == [field], f"{field}={value!r} must be refused on its own field"
        assert errors[field].endswith(".")


@pytest.mark.parametrize("field", ["price_cheap_below", "price_peak_above"])
def test_the_price_thresholds(plugin_mod, no_secrets, field):
    for value in ("", "20" if field == "price_cheap_below" else "30", 25, 25.5, "-5"):
        if field == "price_peak_above" and value == "-5":
            continue                     # below the cheap threshold, tested below
        assert _check(plugin_mod, _prefs(**{field: value})) == (True, {}), value
    for value in ("nan", "inf", "-inf", "abc", "1²", True):
        ok, errors = _check(plugin_mod, _prefs(**{field: value}))
        assert not ok and list(errors) == [field], value


def test_cheap_above_peak_is_refused_on_peak(plugin_mod, no_secrets):
    ok, errors = _check(plugin_mod, _prefs(price_cheap_below="35", price_peak_above="30"))
    assert not ok and list(errors) == ["price_peak_above"]
    assert _check(plugin_mod, _prefs(price_cheap_below="30", price_peak_above="30"))[0]
    ok, errors = _check(plugin_mod, _prefs(price_cheap_below="", price_peak_above="10"))
    assert not ok and list(errors) == ["price_peak_above"], "a blank cheap field means 20"


def test_hidden_price_fields_never_stop_a_save(plugin_mod, no_secrets):
    for off in (False, "false", "", None):
        assert _check(plugin_mod, _prefs(price_light_enabled=off, price_cheap_below="nan",
                                         price_peak_above="abc"))[0], off


def test_an_ignored_server_address_never_stops_a_save(plugin_mod, monkeypatch):
    monkeypatch.setattr(plugin_mod, "_SECRETS_INDIGO_IP", "192.168.1.9")
    monkeypatch.setattr(plugin_mod, "_SECRETS_SHELLY_SUBNETS", "")
    assert _check(plugin_mod, _prefs(indigo_server_ip="not an address"))[0]


def test_an_odd_digit_in_a_subnet_is_a_field_error_not_a_crash(plugin_mod, no_secrets):
    ok, errors = _check(plugin_mod, _prefs(discovery_subnets="192.168.²"))
    assert not ok and list(errors) == ["discovery_subnets"]


def test_an_odd_digit_in_a_device_address_is_a_field_error_not_a_crash(plugin_mod, monkeypatch):
    monkeypatch.setattr(plugin_mod.indigo, "devices", Devices([]), raising=False)
    p = object.__new__(plugin_mod.Plugin)
    ok, _v, errors = p.validateDeviceConfigUi({"ip_address": "192.168.1.²"}, "shellyRelay", 0)
    assert not ok and "ip_address" in errors
    ok, _v, errors = p.validateDeviceConfigUi({"ip_address": "192.168.1.20"}, "shellyRelay", 0)
    assert ok and not errors


# ── 2. the first unchanged save (finding 116) ───────────────────────────────

def _changed(plugin_mod, old_props, new_props):
    a, b = FakeDev(props=old_props), FakeDev(props=new_props)
    for dev, props in ((a, old_props), (b, new_props)):
        dev.pluginProps = dict(props)
    return plugin_mod.Plugin.didDeviceCommPropertyChange(
        types.SimpleNamespace(RESTART_PROPS=plugin_mod.Plugin.RESTART_PROPS), a, b)


BASE = {"ip_address": "192.168.1.20", "has_pm": True}


@pytest.mark.parametrize("saved", [
    {"manage_switch_settings": False},
    {"manage_switch_settings": "false"},
    {"channel_id": "0"},
    {"channel_id": 0},
    {"display_kind": "value"},
    {"initial_state": "", "auto_off_minutes": "", "power_limit_w": "", "current_limit_a": ""},
])
def test_a_first_unchanged_save_does_not_restart_the_device(plugin_mod, saved):
    assert _changed(plugin_mod, dict(BASE), {**BASE, **saved}) is False


@pytest.mark.parametrize("saved", [
    {"manage_switch_settings": True},
    {"channel_id": "1"},
    {"display_kind": "onoff"},
    {"ip_address": "192.168.1.21"},
    {"auto_off_minutes": "5"},
])
def test_a_real_change_still_restarts_it(plugin_mod, saved):
    assert _changed(plugin_mod, dict(BASE), {**BASE, **saved}) is True


# ── 3. XML: Channel menus, help text, the effect action, ASCII ──────────────

def _device(type_id):
    root = ET.parse(SERVER / "Devices.xml").getroot()
    return next(d for d in root.iter("Device") if d.get("id") == type_id)


@pytest.mark.parametrize("type_id", ["shellyCover", "shellyEM"])
def test_cover_and_meter_dialogs_have_a_channel_menu_that_defaults_to_0(type_id):
    fields = list(_device(type_id).find("ConfigUI"))
    ids = [f.get("id") for f in fields]
    chan = fields[ids.index("channel_id")]
    assert chan.get("type") == "menu" and chan.get("defaultValue") == "0"
    assert [o.get("value") for o in chan.iter("Option")] == ["0", "1"]
    assert fields[ids.index("channel_id") - 1].get("type") == "separator", \
        "a field with no separator above renders under the previous heading"
    after = fields[ids.index("channel_id") + 2]
    assert after.get("type") == "separator"


def test_the_battery_help_points_at_a_setting_that_is_further_down():
    fields = list(ET.parse(SERVER / "PluginConfig.xml").getroot())
    ids = [f.get("id") for f in fields]
    text = fields[ids.index("hlpBatteryStale")].find("Label").text
    assert "above" not in text and "Offline Detection Threshold" in text
    assert ids.index("stale_minutes") > ids.index("hlpBatteryStale")


def test_set_light_effect_says_it_does_nothing_and_still_loads():
    action = next(a for a in ET.parse(SERVER / "Actions.xml").getroot().iter("Action")
                  if a.get("id") == "actionSetEffect")
    assert action.find("CallbackMethod").text == "actionSetEffect"
    assert action.get("uiPath") != "hidden"
    text = " ".join(f.find("Label").text for f in action.iter("Field")
                    if f.get("type") == "label")
    assert text.startswith("Does nothing.")
    assert "Select Static" not in text


def test_set_light_effect_sends_nothing(plugin_mod, monkeypatch):
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    rgbw = FakeDev(dev_id=7, name="Strip", type_id="shellyRGBW", ip="192.168.1.30")
    monkeypatch.setattr(plugin_mod.indigo, "devices", Devices([rgbw]), raising=False)
    p = object.__new__(plugin_mod.Plugin)
    p._rget = p._rcommand = lambda *a, **k: pytest.fail("nothing is sent")
    p.actionSetEffect(types.SimpleNamespace(deviceId=7, props={"effect": "1"}))
    assert [lvl for lvl, _m in lines] == ["WARNING"]


@pytest.mark.parametrize("name", ["Actions.xml", "Devices.xml", "Events.xml",
                                  "MenuItems.xml", "PluginConfig.xml"])
def test_xml_text_is_ascii(name):
    for el in ET.parse(SERVER / name).getroot().iter():
        for text in [el.text or "", *el.attrib.values()]:
            assert text.isascii(), f"{name} <{el.tag}>: {text[:60]!r}"


def test_the_high_power_picker_reads_has_pm_as_the_alert_does(plugin_mod, monkeypatch):
    old = FakeDev(dev_id=1, name="Old Plug", ip="192.168.1.20")          # no has_pm stored
    off = FakeDev(dev_id=2, name="Plain Relay", ip="192.168.1.21", props={"has_pm": False})
    on  = FakeDev(dev_id=3, name="Kettle Plug", ip="192.168.1.22", props={"has_pm": True})
    old.pluginProps.pop("has_pm", None)
    monkeypatch.setattr(plugin_mod.indigo, "devices", Devices([old, off, on]), raising=False)
    p = object.__new__(plugin_mod.Plugin)
    names = [n for _i, n in p.getPMDevices()]
    assert names == ["Any Device", "Kettle Plug", "Old Plug"]


# ── 4. the price light (findings 18, 45, 65) ────────────────────────────────

RING   = "192.168.1.40"       # opted in
PLAIN  = "192.168.1.41"       # not opted in
NEVER  = "192.168.1.42"       # never had the box
ORIGINAL = {"mode": "switch", "colors": {"switch:0": {"on": {"rgb": [0, 0, 100]}}}}


def _plug(dev_id, ip, **props):
    dev = FakeDev(dev_id=dev_id, name=f"Test Plug {dev_id}", ip=ip,
                  props={"has_pm": True, **props}, states={"deviceOnline": True})
    return dev


def _price_rig(plugin_mod, monkeypatch, devs, price=None, rates=None):
    """A real Plugin with its real price-light code; the network records
    every request by address. `price` is the price variable's text and
    `rates` the rates variable's text."""
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    monkeypatch.setattr(plugin_mod.indigo, "devices", Devices(devs), raising=False)
    p = object.__new__(plugin_mod.Plugin)
    p.logger = types.SimpleNamespace(debug=lambda *a, **k: None, info=lambda *a, **k: None,
                                     warning=lambda *a, **k: None, error=lambda *a, **k: None)
    p.log_activity = False
    p._stopping = False
    p._props_lock = threading.RLock()
    p._led_applied = {}
    p._price_band = p._price_pence = None
    p._price_busy = threading.Lock()
    p.price_light_enabled = True
    p.price_cheap_below, p.price_peak_above = 20.0, 30.0
    p.price_rates_vars = ["rates", ""]
    p.price_now_var = "now"
    p.vars = {"rates": rates, "now": price}
    p._variable_text = lambda ref: p.vars.get(ref)
    p._device_components = lambda ip: {"switch:0", "pluguk_ui"}
    p._target_ip = lambda dev, **_k: dev.pluginProps.get("ip_address")
    p.requests = []

    def _rget(url, params=None, timeout=None, creds=None):
        host = url.split("//", 1)[1].split("/", 1)[0]
        p.requests.append((host, url.rsplit("/", 1)[1], params))
        return Resp(200, {"leds": ORIGINAL})

    def _rcommand(url, params=None, **_k):
        host = url.split("//", 1)[1].split("/", 1)[0]
        p.requests.append((host, url.rsplit("/", 1)[1], params))
        return Resp(200, {})
    p._rget, p._rcommand = _rget, _rcommand
    return p, lines


def _to(p, ip):
    return [r for r in p.requests if r[0] == ip]


def test_a_plug_not_opted_in_is_sent_nothing_whatever_the_price(plugin_mod, monkeypatch):
    ring  = _plug(1, RING, price_light=True)
    plain = _plug(2, PLAIN, price_light=False)
    never = _plug(3, NEVER)
    p, _lines = _price_rig(plugin_mod, monkeypatch, [ring, plain, never], price="14.6")
    p._update_price_light()                                 # cheap
    p.vars["now"] = "35"
    p._update_price_light()                                 # peak
    p.vars["now"] = ""
    p._update_price_light()                                 # unknown
    p._price_unknown_since = time.time() - plugin_mod.PRICE_STALE_SECS - 1
    p._update_price_light()                                 # unknown for long
    assert _to(p, PLAIN) == [] and _to(p, NEVER) == []
    assert _to(p, RING), "the opted-in plug was coloured"


def test_with_no_plug_opted_in_nothing_is_sent_or_said(plugin_mod, monkeypatch):
    plugs = [_plug(i, f"192.168.1.{40 + i}", price_light=False) for i in range(1, 4)]
    p, lines = _price_rig(plugin_mod, monkeypatch, plugs, price="",
                          rates=json.dumps([{"valid_from": "2026-12-07T16:00:00",
                                             "valid_to": None, "value_inc_vat": 30}]))
    for _ in range(3):
        p._update_price_light()
    p._price_unknown_since = time.time() - plugin_mod.PRICE_STALE_SECS - 1
    p._update_price_light()
    assert p.requests == [] and lines == []


def test_a_second_pass_while_one_runs_does_nothing(plugin_mod, monkeypatch):
    ring = _plug(1, RING, price_light=True)
    p, _lines = _price_rig(plugin_mod, monkeypatch, [ring], price="14.6")
    inside, release = threading.Event(), threading.Event()
    real = p._rget

    def slow_rget(url, **k):
        inside.set()
        release.wait(5)
        return real(url, **k)
    p._rget = slow_rget
    first = threading.Thread(target=p._update_price_light)
    first.start()
    assert inside.wait(5)
    started = []
    monkeypatch.setattr(plugin_mod.threading, "Thread",
                        lambda *a, **k: started.append(k) or pytest.fail("no second pass"))
    assert p._start_price_light() is False and started == []
    p._update_price_light()                       # straight in: returns at once
    release.set()
    first.join(5)
    assert [r[1] for r in p.requests].count("PLUGUK_UI.GetConfig") == 1
    assert [r[1] for r in p.requests].count("PLUGUK_UI.SetConfig") == 1
    assert not p._price_busy.locked(), "the lock is let go after the pass"


def test_the_tick_starts_a_pass_when_none_is_running(plugin_mod, monkeypatch):
    p, _lines = _price_rig(plugin_mod, monkeypatch, [])
    started = []

    class _T:
        def __init__(self, target=None, daemon=None, **_k):
            started.append(target)

        def start(self):
            pass
    monkeypatch.setattr(plugin_mod.threading, "Thread", _T)
    assert p._start_price_light() is True and len(started) == 1


def test_an_unknown_price_keeps_the_colour_a_while_then_uncolours_the_ring(plugin_mod, monkeypatch):
    ring = _plug(1, RING, price_light=True)
    p, lines = _price_rig(plugin_mod, monkeypatch, [ring], price="14.6")
    p._update_price_light()
    assert ring.pluginProps.get("led_original") and p._led_applied[1] == "cheap"
    p.requests.clear()
    p.vars["now"] = ""
    p._update_price_light()
    p._update_price_light()
    assert p.requests == [], "a short gap changes nothing"
    assert p._price_band == "cheap"
    p._price_unknown_since -= plugin_mod.PRICE_STALE_SECS
    p._update_price_light()
    sets = [r for r in p.requests if r[1] == "PLUGUK_UI.SetConfig"]
    assert len(sets) == 1 and json.loads(sets[0][2]["config"])["leds"] == ORIGINAL
    assert "led_original" not in ring.pluginProps and 1 not in p._led_applied
    assert p._price_band is None
    info = [m for lvl, m in lines if lvl == "INFO"]
    assert len(info) == 1 and "back as it was" in info[0]
    p.requests.clear()
    for _ in range(3):
        p._update_price_light()
    assert p.requests == [] and len(lines) == 1, "said and done once"
    p.vars["now"] = "35"
    p._update_price_light()
    assert p._led_applied[1] == "peak", "coloured again once the price is known"


def test_a_not_a_number_price_is_no_price(plugin_mod, monkeypatch):
    ring = _plug(1, RING, price_light=True)
    for text in ("nan", "inf", "-inf"):
        p, _lines = _price_rig(plugin_mod, monkeypatch, [ring], price=text)
        assert p._current_price() == (None, "")
        p._update_price_light()
        assert p.requests == []


def test_rate_times_with_no_zone_are_skipped_and_said_once(plugin_mod, monkeypatch):
    from datetime import datetime, timezone
    naive = json.dumps([
        {"valid_from": "2020-01-01T00:00:00", "valid_to": "2099-01-01T00:00:00", "value_inc_vat": 14.6},
    ])
    spans = plugin_mod.parse_rate_spans(naive)
    assert spans == []
    assert plugin_mod.price_now([(datetime(2020, 1, 1), None, 5.0)],
                                datetime.now(timezone.utc)) is None, "never a TypeError"
    ring = _plug(1, RING, price_light=True)
    p, lines = _price_rig(plugin_mod, monkeypatch, [ring], price="", rates=naive)
    for _ in range(4):
        p._update_price_light()
    warnings = [m for lvl, m in lines if lvl == "WARNING"]
    assert len(warnings) == 1 and "no time zone" in warnings[0] and "2020-01-01T00:00:00" in warnings[0]
    assert all(m.isascii() for _l, m in lines)
    assert p.requests == [], "no band shown from a list that cannot be read"
    p.vars["rates"] = naive.replace(":00\"", ":00Z\"")
    p._update_price_light()
    assert [m for lvl, m in lines if lvl == "INFO"] == ["The electricity rates list can be read again."]
    assert p._led_applied[1] == "cheap"


def test_a_mixed_list_uses_the_rows_with_a_zone(plugin_mod):
    from datetime import datetime, timezone
    rows = json.dumps([
        {"valid_from": "2026-12-07T00:00:00", "valid_to": "2026-12-08T00:00:00", "value_inc_vat": 99},
        {"valid_from": "2026-12-07T00:00:00Z", "valid_to": "2026-12-08T00:00:00Z", "value_inc_vat": 14},
        {"valid_from": "2026-12-07T00:00:00Z", "valid_to": None, "value_inc_vat": "nan"},
    ])
    unusable = []
    spans = plugin_mod.parse_rate_spans(rows, unusable)
    assert unusable == ["2026-12-07T00:00:00"]
    assert plugin_mod.price_now(spans, datetime(2026, 12, 7, 12, tzinfo=timezone.utc)) == 14


# ── 5. a refused server address never re-points the webhooks (AUDIT-P6b N6) ─

def _save(plugin_mod, p, values):
    """What Indigo does on Save: validate, and only when that passes, close."""
    ok, values, _errors = p.validatePrefsConfigUi(values)
    if ok:
        p.closedPrefsConfigUi(values, False)
    return ok


@pytest.mark.parametrize("typed", ["not an address", "http://192.168.1.5", "192.168.1.5:8176",
                                   "192.168.1.5/", "192.168.1.300", "192.168.1"])
def test_a_refused_server_address_never_reaches_the_repoint(plugin_mod, no_secrets, typed):
    p = object.__new__(plugin_mod.Plugin)
    p.server_ip = "192.168.1.9"
    p.indigo_log_handler = types.SimpleNamespace(setLevel=lambda *_a: None)
    repoints = []
    p._start_repoint_webhooks = lambda old: repoints.append((old, p.server_ip))
    assert _save(plugin_mod, p, _prefs(indigo_server_ip=typed)) is False
    assert repoints == [] and p.server_ip == "192.168.1.9"
    assert _save(plugin_mod, p, _prefs(indigo_server_ip="192.168.1.5")) is True
    assert repoints == [("192.168.1.9", "192.168.1.5")], "a good address is still re-pointed"
