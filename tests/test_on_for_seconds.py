#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_on_for_seconds.py
# Description: Turn On For N Seconds sends Switch.Set on with toggle_after, so
#              the Shelly switches the relay off again by itself. The action
#              must respect Lock Off and a disabled device, must refuse a
#              Seconds value that is not a number above zero, and must never
#              send the pulse a second time after a reply is lost. These tests
#              drive the real Plugin.actionOnForSeconds with requests.get
#              replaced by a recorder.
# Author:      CliveS & Claude Fable 5.2
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import types

import pytest

from command_wire import (
    IP, OFF, OK, ON, Dev, Resp, build_rig, connect_timeout, levels, read_timeout,
    refused, reset_after_send)

TIMED_ON = Resp({"id": 0, "output": True, "source": "HTTP_in", "tag": "indigo",
                 "timer_started_at": 1795875100.0, "timer_duration": 5.0})


@pytest.fixture
def rig(plugin_mod, monkeypatch):
    return build_rig(plugin_mod, monkeypatch)


def _run(rig, monkeypatch, dev, seconds="5", props=None):
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    action = types.SimpleNamespace(
        deviceId=dev.id, props={"seconds": seconds} if props is None else props)
    rig.mod.Plugin.actionOnForSeconds(rig.p, action)


# ── the Seconds value, as a pure decision ────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    ("5", 5), (5, 5), ("1", 1), (" 3 ", 3), ("2.5", 2.5), (2.5, 2.5), ("0.5", 0.5),
    ("5.0", 5), (5.0, 5), ("1e1", 10)])
def test_a_number_above_zero_is_accepted(plugin_mod, raw, expected):
    got = plugin_mod.on_for_seconds_value(raw)
    assert got == expected
    assert type(got) is type(expected)               # whole seconds stay whole


@pytest.mark.parametrize("raw", [
    "", "   ", "abc", "0", "0.0", "-3", "-0.5", None, "nan", "inf", "-inf",
    "5 seconds", "1,5", True, False, [], {}, float("nan"), float("inf"), 0, -1])
def test_anything_else_is_refused(plugin_mod, raw):
    assert plugin_mod.on_for_seconds_value(raw) is None


# ── what is sent ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("seconds, toggle_after", [("2.5", 2.5), (5, 5), ("5", 5)])
def test_one_request_with_that_toggle_after(rig, monkeypatch, seconds, toggle_after):
    wire = rig.wire({"Switch.Set": [OK]})
    dev = Dev(props={"channel_id": "1"})
    _run(rig, monkeypatch, dev, seconds)
    assert wire.sent() == ["Switch.Set"]
    assert wire.calls[0]["url"] == f"http://{IP}/rpc/Switch.Set"
    assert wire.calls[0]["params"] == {"id": 1, "on": "true",
                                       "toggle_after": toggle_after,
                                       "tag": rig.mod.COMMAND_TAG}
    assert dev.written == {"onOffState": True}
    assert levels(rig, "WARNING") == [] and levels(rig, "ERROR") == []
    assert any(dev.name in m and "on for" in m for _l, m in rig.p.logger.lines)


def test_a_missing_seconds_prop_uses_the_dialog_default_of_one(rig, monkeypatch):
    wire = rig.wire({"Switch.Set": [OK]})
    _run(rig, monkeypatch, Dev(), props={})
    assert wire.calls[0]["params"]["toggle_after"] == 1


# ── refusals: nothing is sent ────────────────────────────────────────────────

@pytest.mark.parametrize("lock", [True, "true"])
def test_lock_off_refuses_and_sends_nothing(rig, monkeypatch, lock):
    wire = rig.wire({"Switch.Set": [OK]})
    dev = Dev(name="Network Cupboard Plug", props={"lock_off": lock})
    _run(rig, monkeypatch, dev)
    assert wire.sent() == []
    assert dev.written == {}
    warned = levels(rig, "WARNING")
    assert len(warned) == 1 and dev.name in warned[0] and "locked" in warned[0]
    assert levels(rig, "ERROR") == []


def test_lock_off_unticked_sends_as_before(rig, monkeypatch):
    wire = rig.wire({"Switch.Set": [OK]})
    _run(rig, monkeypatch, Dev(props={"lock_off": False}))
    assert wire.sent() == ["Switch.Set"]


def test_a_disabled_device_gets_nothing_and_says_nothing(rig, monkeypatch):
    wire = rig.wire({"Switch.Set": [OK]})
    dev = Dev(enabled=False)
    _run(rig, monkeypatch, dev)
    assert wire.sent() == []
    assert dev.written == {}
    assert rig.log == []


@pytest.mark.parametrize("seconds", ["", "abc", "0", "-3", None, "nan", "inf"])
def test_a_bad_seconds_value_sends_nothing_and_logs_one_error(rig, monkeypatch, seconds):
    wire = rig.wire({"Switch.Set": [OK]})
    dev = Dev()
    _run(rig, monkeypatch, dev, seconds)
    assert wire.sent() == []
    assert dev.written == {}
    assert len(rig.log) == 1, rig.log
    level, line = rig.log[0]
    assert level == "ERROR"
    assert dev.name in line
    assert repr(seconds) in line                     # the value as it was given
    assert line.isascii()


def test_a_bad_seconds_value_is_refused_before_the_identity_gate_speaks(rig, monkeypatch):
    """One line for one refused action: the wrong-Shelly warning names the
    action by its seconds, so it must not run on a value that is no number."""
    wire = rig.wire({"Switch.Set": [OK]})
    dev = Dev()
    rig.p._identity_bad[dev.id]    = "AABBCC000002"
    rig.p._identity_bad_ip[dev.id] = IP
    _run(rig, monkeypatch, dev, "abc")
    assert wire.sent() == []
    assert [lvl for lvl, _m in rig.log] == ["ERROR"]


def test_no_address_is_an_error_that_names_the_device(rig, monkeypatch):
    wire = rig.wire({"Switch.Set": [OK]})
    dev = Dev(props={"ip_address": ""})
    _run(rig, monkeypatch, dev)
    assert wire.sent() == []
    assert len(levels(rig, "ERROR")) == 1 and dev.name in levels(rig, "ERROR")[0]


def test_an_unknown_device_id_is_one_error_and_no_crash(rig, monkeypatch):
    wire = rig.wire({"Switch.Set": [OK]})
    monkeypatch.setattr(rig.mod.indigo, "devices", {})
    rig.mod.Plugin.actionOnForSeconds(
        rig.p, types.SimpleNamespace(deviceId=999, props={"seconds": "5"}))
    assert wire.sent() == []
    assert len(levels(rig, "ERROR")) == 1 and "999" in levels(rig, "ERROR")[0]


# ── a lost reply: the pulse is never sent twice ──────────────────────────────

@pytest.mark.parametrize("lost", [read_timeout, reset_after_send],
                         ids=lambda f: f.__name__)
def test_a_lost_reply_sends_exactly_one_switch_set(rig, monkeypatch, lost):
    wire = rig.wire({"Switch.Set": [lost], "Switch.GetStatus": [OFF]})
    dev = Dev()
    _run(rig, monkeypatch, dev, "1")
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert dev.written == {}                         # not shown as done
    warned = levels(rig, "WARNING")
    assert len(warned) == 1, rig.log
    assert dev.name in warned[0]
    assert "not sent again" in warned[0].lower()
    assert "on for 1 second" in warned[0]
    assert levels(rig, "ERROR") == [], rig.log       # one clear line, no second


def test_lost_reply_confirmed_by_on_with_a_timer_running_counts_as_sent(
        rig, monkeypatch):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [TIMED_ON]})
    dev = Dev()
    _run(rig, monkeypatch, dev, "5")
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert dev.written == {"onOffState": True}
    assert levels(rig, "WARNING") == [] and levels(rig, "ERROR") == []
    told = levels(rig, "INFO")
    assert len(told) == 1 and "nothing was sent again" in told[0].lower()


def test_on_with_no_timer_running_does_not_prove_the_timed_command_arrived(
        rig, monkeypatch):
    """The relay may simply have been on already. Without a timer running on
    the Shelly, nothing shows that it will switch off again."""
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [ON]})
    dev = Dev(on=True)
    _run(rig, monkeypatch, dev, "5")
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert dev.written == {}
    assert len(levels(rig, "WARNING")) == 1 and levels(rig, "ERROR") == []


@pytest.mark.parametrize("never", [connect_timeout, refused], ids=lambda f: f.__name__)
def test_a_pulse_that_never_connected_is_sent_once_more(rig, monkeypatch, never):
    wire = rig.wire({"Switch.Set": [never, OK]})
    dev = Dev()
    _run(rig, monkeypatch, dev, "1")
    assert wire.sent() == ["Switch.Set", "Switch.Set"]
    assert wire.calls[1]["params"]["toggle_after"] == 1
    assert dev.written == {"onOffState": True}


def test_a_pulse_that_never_connected_twice_is_one_failure(rig, monkeypatch):
    wire = rig.wire({"Switch.Set": [refused]})
    dev = Dev()
    _run(rig, monkeypatch, dev, "1")
    assert wire.sent() == ["Switch.Set", "Switch.Set"]
    assert dev.written == {}
    assert levels(rig, "WARNING") == []
    errors = levels(rig, "ERROR")
    assert errors and all(dev.name in m for m in errors)


def test_an_error_answer_is_a_failure_and_nothing_more_is_sent(rig, monkeypatch):
    wire = rig.wire({"Switch.Set": [Resp({"code": -105}, status=500)]})
    dev = Dev()
    _run(rig, monkeypatch, dev, "5")
    assert wire.sent() == ["Switch.Set"]
    assert dev.written == {}
    assert levels(rig, "ERROR")


# ── the action dialog ────────────────────────────────────────────────────────

@pytest.mark.parametrize("seconds", ["", "abc", "0", "-3"])
def test_the_dialog_refuses_a_bad_seconds_value(rig, seconds):
    result = rig.p.validateActionConfigUi({"seconds": seconds}, "actionOnForSeconds", 101)
    assert result[0] is False
    assert "seconds" in result[2]


@pytest.mark.parametrize("seconds", ["1", "2.5", "30"])
def test_the_dialog_accepts_a_number_above_zero(rig, seconds):
    values = {"seconds": seconds}
    assert rig.p.validateActionConfigUi(values, "actionOnForSeconds", 101) == (True, values)


def test_the_dialog_leaves_an_action_with_no_numbers_alone(rig):
    """Every numeric action field is checked now (test_action_dialogs.py), so
    this is an action that has none."""
    values = {"position": "abc", "seconds": ""}
    for type_id in ("actionCoverOpen", "actionSetFirmwareHold", "actionUpdateFirmware"):
        assert rig.p.validateActionConfigUi(values, type_id, 101) == (True, values)


# ── a lost reply: any timer is not proof, it must be this command's timer ────

def _timed(duration, started=1795875100.0):
    return Resp({"id": 0, "output": True, "source": "HTTP_in", "tag": "indigo",
                 "timer_started_at": started, "timer_duration": duration})


@pytest.mark.parametrize("seconds, duration", [("5", 5.0), ("5", 5), ("5", 5.04),
                                               ("2.5", 2.5), ("2.5", 2.46),
                                               ("1", "1.0")])
def test_a_timer_of_the_length_that_was_sent_confirms_the_command(
        rig, monkeypatch, seconds, duration):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [_timed(duration)]})
    dev = Dev()
    _run(rig, monkeypatch, dev, seconds)
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert dev.written == {"onOffState": True}
    assert levels(rig, "WARNING") == [] and levels(rig, "ERROR") == []
    told = levels(rig, "INFO")
    assert len(told) == 1 and "nothing was sent again" in told[0].lower()
    assert "arrived" not in told[0] and told[0].isascii()


@pytest.mark.parametrize("seconds, duration", [
    ("5", 1800.0),          # the device's own auto-off still counting down
    ("5", 30),              # an earlier On For 30 Seconds
    ("5", 5.2), ("5", 4.8), ("2.5", 2), ("1", 0),
    ("5", None), ("5", "soon"), ("5", True), ("5", float("nan")), ("5", [5])],
    ids=["auto-off", "earlier-pulse", "over", "under", "shorter", "zero", "missing",
         "text", "bool", "nan", "list"])
def test_some_other_timer_does_not_confirm_the_command(rig, monkeypatch, seconds, duration):
    """The relay was already on with another timer running. If this command
    was lost, the relay follows that timer, not the seconds asked for."""
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [_timed(duration)]})
    dev = Dev(on=True)
    _run(rig, monkeypatch, dev, seconds)
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]   # and nothing more
    assert dev.written == {}                                   # not shown as done
    warned = levels(rig, "WARNING")
    assert len(warned) == 1, rig.log
    assert "not sent again" in warned[0].lower() and "timer" in warned[0]
    assert warned[0].isascii()
    assert levels(rig, "ERROR") == [] and levels(rig, "INFO") == []


def test_the_warning_names_the_timer_it_found(rig, monkeypatch):
    rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [_timed(1800.0)]})
    _run(rig, monkeypatch, Dev(on=True), "5")
    assert "a timer of 1800 seconds running, not the 5 asked for" in levels(rig, "WARNING")[0]


def test_a_matching_timer_on_a_relay_that_reads_off_confirms_nothing(rig, monkeypatch):
    off = Resp({"id": 0, "output": False, "timer_started_at": 1795875100.0,
                "timer_duration": 5.0})
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [off]})
    dev = Dev()
    _run(rig, monkeypatch, dev, "5")
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert dev.written == {} and len(levels(rig, "WARNING")) == 1


def test_a_timer_length_of_json_true_is_not_one_second(rig, monkeypatch):
    """JSON true is a bool, and float(True) is 1.0: without the bool guard a
    lost On For 1 Second would be confirmed by a timer length nobody sent."""
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [_timed(True)]})
    dev = Dev(on=True)
    _run(rig, monkeypatch, dev, "1")
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert dev.written == {}
    warned = levels(rig, "WARNING")
    assert len(warned) == 1 and "length could not be read" in warned[0]
