#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_switch_settings.py
# Description: Manage Switch Settings from Indigo. The plugin writes a Shelly's
#              own switch configuration only for a device that has the box
#              ticked, only for the fields that are filled in, and only when
#              the device differs. A blank Turn Off After leaves the Shelly's
#              own auto-off alone (a relay that pulses a door depends on the
#              one set on the device). nan, inf, negative, out-of-range and
#              too-small values are refused in the dialog and never written.
#              These tests drive the real Plugin methods with requests.get
#              replaced by a recorder, and assert on the requests really sent.
# Author:      CliveS & Claude Fable 5.2
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import json
import time
import types
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from command_wire import IP, Dev, Resp, build_rig, levels, refused

DEVICES_XML = (Path(__file__).resolve().parent.parent / "ShellyDirect.indigoPlugin"
               / "Contents" / "Server Plugin" / "Devices.xml")

MAC = "AABBCC000031"

# What a relay that pulses a door holds: its own two-second auto-off.
PULSE_RELAY = {"id": 0, "auto_on": False, "auto_off": True, "auto_off_delay": 2.0,
               "initial_state": "off", "power_limit": 4480, "current_limit": 16.0}


def _managed(**fields):
    props = {"manage_switch_settings": True, "auto_off_minutes": "",
             "power_limit_w": "", "current_limit_a": "", "initial_state": "",
             "mac_address": MAC}
    props.update(fields)
    return props


@pytest.fixture
def rig(plugin_mod, monkeypatch):
    r = build_rig(plugin_mod, monkeypatch)
    # The poll gate (_target_ip) runs for real: the MAC was checked just now.
    r.p.fail_count             = {}
    r.p.mac_verify_secs        = 3600
    r.p._mac_verified          = {101: time.time()}
    r.p._switch_setting_warned = set()
    return r


def _configs_sent(wire):
    return [json.loads(c["params"]["config"])
            for c in wire.calls if c["method"] == "Switch.SetConfig"]


# ── a blank Turn Off After leaves the Shelly's own auto-off alone ────────────

@pytest.mark.parametrize("blank", ["", "   ", None, "missing"], ids=repr)
def test_a_blank_turn_off_after_is_not_in_the_wanted_config(plugin_mod, blank):
    props = _managed(initial_state="on", power_limit_w="2000")
    if blank == "missing":
        del props["auto_off_minutes"]
    else:
        props["auto_off_minutes"] = blank
    want = plugin_mod.wanted_switch_config(props)
    assert want == {"power_limit": 2000, "initial_state": "on"}
    assert "auto_off" not in want and "auto_off_delay" not in want


@pytest.mark.parametrize("blank", ["", "   ", None], ids=repr)
def test_a_blank_field_never_writes_auto_off_to_a_relay_that_pulses(rig, blank):
    """The garage-door case: Manage is ticked for After a Power Cut only. The
    relay's own two-second auto-off must not be touched, or the door contact
    would stay made."""
    wire = rig.wire({"Switch.GetConfig": [Resp(dict(PULSE_RELAY))],
                     "Switch.SetConfig": [Resp({"restart_required": False})]})
    dev = Dev(name="Side Gate Relay",
              props=_managed(auto_off_minutes=blank, initial_state="restore_last"))
    changes = rig.p._apply_switch_settings(dev)
    assert wire.sent() == ["Switch.GetConfig", "Switch.SetConfig"]
    sent = _configs_sent(wire)
    assert sent == [{"initial_state": "restore_last"}] and changes == sent[0]
    for call in wire.calls:
        assert "auto_off" not in str(call["params"]), call


def test_a_blank_field_and_nothing_else_set_sends_nothing_at_all(rig):
    wire = rig.wire({})
    assert rig.p._apply_switch_settings(Dev(props=_managed())) == {}
    assert wire.sent() == [] and rig.log == []


def test_a_typed_nought_means_never_and_is_written(rig):
    wire = rig.wire({"Switch.GetConfig": [Resp(dict(PULSE_RELAY))],
                     "Switch.SetConfig": [Resp({"restart_required": False})]})
    rig.p._apply_switch_settings(Dev(props=_managed(auto_off_minutes="0")))
    assert _configs_sent(wire) == [{"auto_off": False}]


@pytest.mark.parametrize("typed, want", [
    ("0", {"auto_off": False}), ("0.0", {"auto_off": False}), (0, {"auto_off": False}),
    ("90", {"auto_off": True, "auto_off_delay": 5400.0}),
    (" 90 ", {"auto_off": True, "auto_off_delay": 5400.0}),
    ("0.5", {"auto_off": True, "auto_off_delay": 30.0}),
    ("0.0334", {"auto_off": True, "auto_off_delay": 2.0}),
    ("10080", {"auto_off": True, "auto_off_delay": 604800.0})])
def test_turn_off_after_as_typed(plugin_mod, typed, want):
    assert plugin_mod.wanted_switch_config(_managed(auto_off_minutes=typed)) == want


# ── nan, inf, negative, out of range, too small: never raised, never written ─

BAD_MINUTES = ["nan", "inf", "-inf", "1e999", "-5", "-0.5", "abc", "5 minutes", "1,5",
               "0.0001", "10081", "1e300", float("nan"), float("inf"), True, [], {}]
BAD_WATTS   = ["nan", "inf", "-inf", "1e999", "-1", "0.5", "0.99", "abc", "10001",
               float("inf"), float("nan"), True, [2000]]
BAD_AMPS    = ["nan", "inf", "-inf", "1e999", "-1", "0.04", "abc", "101",
               float("inf"), float("nan"), True]


@pytest.mark.parametrize("prop, bad", (
    [("auto_off_minutes", v) for v in BAD_MINUTES]
    + [("power_limit_w", v) for v in BAD_WATTS]
    + [("current_limit_a", v) for v in BAD_AMPS]), ids=repr)
def test_an_unusable_value_is_left_out_and_nothing_raises(plugin_mod, prop, bad):
    props = _managed(initial_state="on", **{prop: bad})
    assert plugin_mod.switch_setting(prop, bad) == ("bad", None)
    assert plugin_mod.wanted_switch_config(props) == {"initial_state": "on"}
    assert plugin_mod.switch_setting_problems(props) == [(prop, bad)]


@pytest.mark.parametrize("props, want", [
    (_managed(power_limit_w="2500"), {"power_limit": 2500}),
    (_managed(power_limit_w="2500.7"), {"power_limit": 2500}),
    (_managed(power_limit_w="1"), {"power_limit": 1}),
    (_managed(power_limit_w=3000), {"power_limit": 3000}),
    (_managed(current_limit_a="13"), {"current_limit": 13.0}),
    (_managed(current_limit_a="6.5"), {"current_limit": 6.5}),
    (_managed(current_limit_a="0.1"), {"current_limit": 0.1})])
def test_a_usable_limit_is_wanted_as_before(plugin_mod, props, want):
    assert plugin_mod.wanted_switch_config(props) == want
    assert plugin_mod.switch_setting_problems(props) == []
    assert all(type(v) is type(want[k]) for k, v in
               plugin_mod.wanted_switch_config(props).items())


@pytest.mark.parametrize("nought", ["0", "0.0", " 0 ", 0, 0.0], ids=repr)
def test_a_limit_of_nought_is_left_alone_as_it_always_was(plugin_mod, nought):
    props = _managed(power_limit_w=nought, current_limit_a=nought, initial_state="on")
    assert plugin_mod.wanted_switch_config(props) == {"initial_state": "on"}
    assert plugin_mod.switch_setting_problems(props) == []


def test_nothing_is_a_problem_while_manage_is_unticked(plugin_mod):
    props = _managed(manage_switch_settings=False, power_limit_w="inf",
                     auto_off_minutes="nan")
    assert plugin_mod.switch_setting_problems(props) == []
    assert plugin_mod.wanted_switch_config(props) == {}


@pytest.mark.parametrize("junk", [None, 5, "props", []], ids=repr)
def test_props_that_are_not_props_do_not_raise(plugin_mod, junk):
    assert plugin_mod.switch_setting_problems(junk) == []


@pytest.mark.parametrize("prop, bad", [("power_limit_w", "inf"), ("power_limit_w", "0.5"),
                                       ("current_limit_a", "nan"),
                                       ("auto_off_minutes", "abc"),
                                       ("auto_off_minutes", "0.0001"),
                                       ("power_limit_w", float("inf"))], ids=repr)
def test_an_unusable_value_in_the_props_writes_nothing_and_warns_once(rig, prop, bad):
    """It reached the props some other way than the dialog. Nothing is read
    from or written to the Shelly, one warning names the device and the
    field, and a second run adds no second warning."""
    wire = rig.wire({"Switch.GetConfig": [Resp(dict(PULSE_RELAY))],
                     "Switch.SetConfig": [Resp({"restart_required": False})]})
    dev = Dev(name="Lamp Plug", props=_managed(initial_state="on", **{prop: bad}))
    assert rig.p._apply_switch_settings(dev) == {}
    assert rig.p._apply_switch_settings(dev) == {}
    assert wire.sent() == []
    assert [lvl for lvl, _m in rig.log] == ["WARNING"]
    line = rig.log[0][1]
    assert dev.name in line and rig.mod.SWITCH_SETTING_FIELDS[prop][0] in line
    assert repr(bad)[:20] in line and "not a usable value" in line
    assert line.isascii()


def test_the_warning_is_given_again_for_a_different_bad_value(rig):
    rig.wire({})
    dev = Dev(props=_managed(power_limit_w="inf"))
    rig.p._apply_switch_settings(dev)
    dev.pluginProps["power_limit_w"] = "nan"
    rig.p._apply_switch_settings(dev)
    assert len(levels(rig, "WARNING")) == 2


# ── the device dialog refuses them with a plain message on the field ─────────

def _validate(rig, **fields):
    rig.p._validate_pick  = lambda *a: None
    rig.p._address_clash  = lambda *a: ""
    values = {"ip_address": IP}
    values.update(_managed(**fields))
    return rig.p.validateDeviceConfigUi(values, "shellyRelay", 101)


@pytest.mark.parametrize("prop, bad", (
    [("auto_off_minutes", v) for v in BAD_MINUTES if isinstance(v, str)]
    + [("power_limit_w", v) for v in BAD_WATTS if isinstance(v, str)]
    + [("current_limit_a", v) for v in BAD_AMPS if isinstance(v, str)]), ids=repr)
def test_the_dialog_refuses_an_unusable_value_on_its_own_field(rig, prop, bad):
    ok, _values, errors = _validate(rig, **{prop: bad})
    assert ok is False
    assert list(errors) == [prop]
    message = errors[prop]
    assert message == rig.mod.SWITCH_SETTING_FIELDS[prop][1]
    assert "blank" in message and message.isascii() and ";" not in message


@pytest.mark.parametrize("fields", [
    {}, {"auto_off_minutes": "0"}, {"auto_off_minutes": "30"},
    {"auto_off_minutes": "0.5"}, {"power_limit_w": "2000"}, {"current_limit_a": "10"},
    {"power_limit_w": "0", "current_limit_a": "0"},
    {"auto_off_minutes": "120", "power_limit_w": "3000", "current_limit_a": "13",
     "initial_state": "off"}], ids=repr)
def test_the_dialog_accepts_blank_and_usable_values(rig, fields):
    ok, _values, errors = _validate(rig, **fields)
    assert ok is True and len(errors) == 0


def test_the_dialog_does_not_judge_the_fields_while_manage_is_unticked(rig):
    ok, _values, errors = _validate(rig, manage_switch_settings=False,
                                    power_limit_w="inf", auto_off_minutes="abc")
    assert ok is True and len(errors) == 0


# ── only a difference is written, and only for a managed device ──────────────

SAME   = Resp({"id": 0, "auto_off": True, "auto_off_delay": 7200.0, "power_limit": 2000,
               "current_limit": 10.0, "initial_state": "off"})
FILLED = dict(auto_off_minutes="120", power_limit_w="2000", current_limit_a="10",
              initial_state="off")


def test_a_device_that_already_matches_gets_no_setconfig(rig):
    wire = rig.wire({"Switch.GetConfig": [SAME]})
    assert rig.p._apply_switch_settings(Dev(props=_managed(**FILLED))) == {}
    assert wire.sent() == ["Switch.GetConfig"]
    assert rig.log == []


def test_a_managed_device_that_differs_gets_exactly_one_setconfig(rig):
    wire = rig.wire({"Switch.GetConfig": [Resp(dict(PULSE_RELAY))],
                     "Switch.SetConfig": [Resp({"restart_required": False})]})
    dev = Dev(props=_managed(**FILLED))
    changes = rig.p._apply_switch_settings(dev)
    assert wire.sent() == ["Switch.GetConfig", "Switch.SetConfig"]
    assert _configs_sent(wire) == [{"auto_off_delay": 7200.0, "power_limit": 2000,
                                    "current_limit": 10.0}] == [changes]
    assert [lvl for lvl, _m in rig.log] == ["INFO"]


def test_an_unmanaged_device_is_never_read_or_written(rig):
    wire = rig.wire({})
    dev = Dev(props=_managed(manage_switch_settings=False, **FILLED))
    assert rig.p._apply_switch_settings(dev) == {}
    assert wire.sent() == [] and rig.log == []


def test_a_shelly_that_cannot_be_read_gets_no_setconfig(rig):
    wire = rig.wire({"Switch.GetConfig": [refused]})
    assert rig.p._apply_switch_settings(Dev(props=_managed(**FILLED))) == {}
    assert wire.sent() == ["Switch.GetConfig"]
    assert [lvl for lvl, _m in rig.log] == ["WARNING"]


# ── the paths that run by themselves: device start, six-hourly, reconnect ────

class _Now:
    """threading.Thread stand-in: runs the target at once, in this thread."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._call = lambda: target(*args, **(kwargs or {}))

    def start(self):
        self._call()


def _start(rig, monkeypatch, dev):
    p = rig.p
    p._sensor_display = lambda d: d
    p._keep_churn_out_of_sql_logger = p._sync_live_state = lambda *a, **k: None
    p._poll_device = p._configure_webhooks = p._backfill_mac = lambda *a, **k: None
    p.last_seen, p._links_checked = {}, 0.0
    dev.stateListOrDisplayStateIdChanged = lambda: None
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    monkeypatch.setattr(rig.mod.threading, "Thread", _Now)
    p.deviceStartComm(dev)


def _six_hourly(rig, monkeypatch, devs):
    p = rig.p
    p.server_ip, p._dup_warned, p.webhook_repair_fails = "192.168.1.2", set(), {}
    p._duplicate_device_ids = lambda: (set(), [])
    monkeypatch.setattr(rig.mod.indigo, "devices",
                        types.SimpleNamespace(iter=lambda _filter: list(devs)))
    p._check_webhook_health()


HOOKS_UNREAD = Resp(status=500)       # the webhook half of the check: nothing to do


@pytest.mark.parametrize("run", ["start", "six-hourly"])
def test_a_matching_device_gets_no_setconfig_when_the_plugin_runs_by_itself(
        rig, monkeypatch, run):
    wire = rig.wire({"Switch.GetConfig": [SAME], "Webhook.List": [HOOKS_UNREAD]})
    dev = Dev(props=_managed(**FILLED))
    dev.states["deviceOnline"] = True
    for _again in range(3):
        if run == "start":
            _start(rig, monkeypatch, dev)
        else:
            _six_hourly(rig, monkeypatch, [dev])
    assert wire.sent("Switch.SetConfig") == []
    assert wire.sent("Switch.GetConfig") == ["Switch.GetConfig"] * 3
    assert rig.log == []


@pytest.mark.parametrize("run", ["start", "six-hourly"])
def test_a_managed_device_that_differs_gets_exactly_one_setconfig_by_itself(
        rig, monkeypatch, run):
    wire = rig.wire({"Switch.GetConfig": [Resp(dict(PULSE_RELAY)), SAME],
                     "Switch.SetConfig": [Resp({"restart_required": False})],
                     "Webhook.List": [HOOKS_UNREAD]})
    dev = Dev(props=_managed(**FILLED))
    dev.states["deviceOnline"] = True
    for _again in range(3):                     # the second and third find it right
        if run == "start":
            _start(rig, monkeypatch, dev)
        else:
            _six_hourly(rig, monkeypatch, [dev])
    assert wire.sent("Switch.SetConfig") == ["Switch.SetConfig"]


@pytest.mark.parametrize("run", ["start", "six-hourly"])
@pytest.mark.parametrize("props", [
    {"mac_address": MAC},                                    # never had the fields
    _managed(manage_switch_settings=False),                  # unticked, blank
    _managed(manage_switch_settings=False, **FILLED),        # unticked, filled in
    _managed(manage_switch_settings="false", **FILLED)],
    ids=["no-fields", "unticked-blank", "unticked-filled", "unticked-as-text"])
def test_an_unmanaged_device_gets_nothing_ever(rig, monkeypatch, run, props):
    wire = rig.wire({"Webhook.List": [HOOKS_UNREAD]})
    dev = Dev(props=props)
    dev.states["deviceOnline"] = True
    for _again in range(2):
        if run == "start":
            _start(rig, monkeypatch, dev)
        else:
            _six_hourly(rig, monkeypatch, [dev])
    assert [m for m in wire.sent() if m.startswith("Switch.")] == []
    assert rig.log == []


def test_the_six_hourly_check_leaves_an_offline_or_disabled_device_alone(rig, monkeypatch):
    wire = rig.wire({"Webhook.List": [HOOKS_UNREAD]})
    offline = Dev(101, "Kettle Plug", props=_managed(**FILLED))
    offline.states["deviceOnline"] = False
    disabled = Dev(102, "Lamp Plug", enabled=False, props=_managed(**FILLED))
    _six_hourly(rig, monkeypatch, [offline, disabled])
    assert [m for m in wire.sent() if m.startswith("Switch.")] == []


def test_a_device_coming_back_online_writes_no_switch_settings(rig):
    """Reconnecting is not a reason to write to a Shelly's configuration."""
    wire = rig.wire({})
    dev = Dev(props=_managed(**FILLED))
    dev.states["deviceOnline"] = False
    p = rig.p
    p.fail_count, p.last_seen, p.webhook_repair_fails = {dev.id: 5}, {}, {}
    p._note_back_online = lambda *a, **k: None
    p._mark_online(dev)
    assert dev.written == {"deviceOnline": True}
    assert wire.sent() == []


# ── restart_required: said once, and the plugin restarts nothing ─────────────

def test_a_setconfig_that_needs_a_restart_says_so_and_restarts_nothing(rig):
    wire = rig.wire({"Switch.GetConfig": [Resp(dict(PULSE_RELAY))],
                     "Switch.SetConfig": [Resp({"restart_required": True})]})
    dev = Dev(name="Lamp Plug", props=_managed(initial_state="on"))
    assert rig.p._apply_switch_settings(dev) == {"initial_state": "on"}
    assert wire.sent() == ["Switch.GetConfig", "Switch.SetConfig"]   # no Shelly.Reboot
    assert [lvl for lvl, _m in rig.log] == ["INFO", "WARNING"]
    line = rig.log[1][1]
    assert dev.name in line and "restarted" in line
    assert "does not restart it" in line and line.isascii()


@pytest.mark.parametrize("reply", [{"restart_required": False}, {}, {"restart_required": "no"},
                                   {"restart_required": 1}], ids=repr)
def test_no_restart_line_unless_the_shelly_asks_for_one(rig, reply):
    rig.wire({"Switch.GetConfig": [Resp(dict(PULSE_RELAY))],
              "Switch.SetConfig": [Resp(reply)]})
    rig.p._apply_switch_settings(Dev(props=_managed(initial_state="on")))
    assert [lvl for lvl, _m in rig.log] == ["INFO"]


def test_a_refused_setconfig_is_one_warning_and_no_restart_line(rig):
    rig.wire({"Switch.GetConfig": [Resp(dict(PULSE_RELAY))],
              "Switch.SetConfig": [Resp({"code": -103, "message": "Invalid argument",
                                         "restart_required": True})]})
    assert rig.p._apply_switch_settings(Dev(props=_managed(initial_state="on"))) == {}
    assert [lvl for lvl, _m in rig.log] == ["WARNING"]
    assert "Invalid argument" in rig.log[0][1]


# ── what the dialog says ─────────────────────────────────────────────────────

def _help(field_id):
    relay = next(d for d in ET.parse(DEVICES_XML).getroot().iter("Device")
                 if d.get("id") == "shellyRelay")
    field = next(f for f in relay.iter("Field") if f.get("id") == field_id)
    return " ".join(field.findtext("Label").split())


def test_the_help_says_blank_leaves_the_shellys_own_timer_alone():
    text = _help("hlpAutoOff")
    assert "Blank leaves the Shelly's own timer alone" in text
    assert "0 means never" in text
    assert "Blank or 0" not in text


def test_the_help_says_unticking_manage_leaves_the_settings_on_the_shelly():
    text = _help("hlpManage")
    assert "Unticking" in text and "leaves" in text and "on the Shelly" in text
    assert "Only what you set here is changed" in text
