#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_v452_timer_faults.py
# Description: Two faults found while testing firmware 2.2.0 (v4.5.2). A relay
#              its own timer switched off was put down to Indigo, because the
#              Shelly keeps the tag of the last command; and the three timer
#              states kept the last timer's values after it ended, because the
#              Shelly reports them as null and a null was never written.
# Author:      CliveS & Claude Fable 5.2
# Date:        28-11-2026
# Version:     1.0

from __future__ import annotations

import types

import pytest


class FakeDev:
    def __init__(self, dev_id, name, states=None):
        self.id, self.name, self.deviceTypeId = dev_id, name, "shellyRelay"
        self.enabled = True
        self.pluginProps = {"ip_address": "192.168.1.5", "channel_id": "0", "has_pm": False}
        self.states = dict(states or {})
        self.written = []

    def updateStatesOnServer(self, kv):
        for item in kv:
            self.states[item["key"]] = item["value"]
        self.written += kv

    def updateStateOnServer(self, key, value, **_k):
        self.states[key] = value


def _host(plugin_mod):
    host = types.SimpleNamespace(
        log_activity=False, _switch_changed={}, fired=[], said=[],
        _get_total_wh=plugin_mod.Plugin._get_total_wh,
        _mirror_states=lambda dev, m: None,
        _capture_unhandled_fields=lambda dev, data, extra_handled=None: None,
        _mark_online=lambda dev: None,
    )
    host._log_activity = lambda text: host.said.append(text)
    host._fire_trigger = lambda t, d, p=None: host.fired.append((t, d, p))
    return host


# ── a timer's switch-off is the timer's, whatever tag the last command left ──

@pytest.mark.parametrize("source,tag,expect", [
    ("timer", "indigo", "the device's own timer"),
    ("button", "indigo", "the button on the device"),
    ("init", "indigo", "the device starting up"),
    ("schedule", "indigo", "a schedule on the device"),
    ("SHC", "indigo", "the Shelly app"),
    # Indigo's own commands arrive over the network, and still read as Indigo.
    ("HTTP_in", "indigo", "Indigo"),
    ("WS_in", "indigo", "Indigo"),
    ("", "indigo", "Indigo"),
    ("brand_new_source", "indigo", "Indigo"),
    ("timer", None, "the device's own timer"),
])
def test_the_devices_own_doing_outranks_a_left_over_tag(plugin_mod, source, tag, expect):
    assert plugin_mod.switch_source_label(source, tag) == expect


def test_a_timer_switch_off_after_an_indigo_on_is_reported(plugin_mod):
    dev = FakeDev(1, "Lamp", states={"onOffState": True, "lastChangedBy": "Indigo"})
    host = _host(plugin_mod)
    plugin_mod.Plugin._apply_relay_status(
        host, dev, {"output": False, "source": "timer", "tag": "indigo"})
    assert dev.states["lastChangedBy"] == "the device's own timer"
    assert host.fired == [("switchedOutsideIndigo", 1, {"who": "the device's own timer"})]


# ── the timer states are cleared when the timer is over ──────────────────────

RUNNING = {"onOffState": True, "timerDuration": 5.0,
           "timerStartedAt": 1795875000.5, "timerType": "auto_off"}


def test_null_timer_fields_clear_the_three_states(plugin_mod):
    dev = FakeDev(1, "Lamp", states=RUNNING)
    plugin_mod.Plugin._apply_relay_status(
        _host(plugin_mod), dev,
        {"output": False, "source": "timer", "timer_started_at": None,
         "timer_duration": None, "timer_type": None})
    assert dev.states["timerDuration"] == 0
    assert dev.states["timerStartedAt"] == 0
    assert dev.states["timerType"] == ""


def test_a_full_status_with_no_timer_fields_clears_them_too(plugin_mod):
    """A poll of a relay with no timer running leaves the fields out."""
    dev = FakeDev(1, "Lamp", states=RUNNING)
    plugin_mod.Plugin._apply_relay_status(
        _host(plugin_mod), dev, {"output": True, "source": "HTTP_in", "tag": "indigo"})
    assert (dev.states["timerDuration"], dev.states["timerStartedAt"],
            dev.states["timerType"]) == (0, 0, "")


def test_a_running_timer_is_left_alone(plugin_mod):
    dev = FakeDev(1, "Lamp", states=RUNNING)
    plugin_mod.Plugin._apply_relay_status(
        _host(plugin_mod), dev,
        {"output": True, "source": "HTTP_in", "timer_started_at": 1795875100.0,
         "timer_duration": 9.0, "timer_type": "auto_off"})
    assert not any(k["key"].startswith("timer") for k in dev.written)
    assert dev.states["timerType"] == "auto_off"


def test_a_message_that_says_nothing_about_the_switch_clears_nothing(plugin_mod):
    """A power-only push has no 'output', so it cannot say the timer ended."""
    dev = FakeDev(1, "Lamp", states=RUNNING)
    plugin_mod.Plugin._apply_relay_status(_host(plugin_mod), dev, {"apower": 3.2})
    assert dev.states["timerDuration"] == 5.0
    assert dev.states["timerType"] == "auto_off"


def test_a_device_that_never_ran_a_timer_gains_no_states(plugin_mod):
    dev = FakeDev(1, "Lamp", states={"onOffState": True})
    plugin_mod.Plugin._apply_relay_status(
        _host(plugin_mod), dev, {"output": False, "source": "button"})
    assert not any(k.startswith("timer") for k in dev.states)


def test_cleared_states_are_not_written_again(plugin_mod):
    dev = FakeDev(1, "Lamp", states={"onOffState": False, "timerDuration": 0,
                                     "timerStartedAt": 0, "timerType": ""})
    plugin_mod.Plugin._apply_relay_status(
        _host(plugin_mod), dev, {"output": False, "source": "button"})
    assert not any(k["key"].startswith("timer") for k in dev.written)
