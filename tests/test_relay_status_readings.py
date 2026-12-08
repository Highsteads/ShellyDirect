#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_relay_status_readings.py
# Description: What _apply_relay_status writes for a relay, from a poll or the
#              live link: a status with no "output" leaves onOffState alone
#              (a real false still writes off at once), a pushed switch change
#              writes only the power its own frame carries and lets the next
#              power reading through on the next tick, one change seen by two
#              threads is reported once, and a change found after a gap says so.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import threading
import time
import types

import pytest

IP = "192.168.1.60"


class Dev:
    def __init__(self, dev_id=301, name="Kettle Plug", on=True, states=None, props=None):
        self.id           = dev_id
        self.name         = name
        self.deviceTypeId = "shellyRelay"
        self.enabled      = True
        self.configured   = True
        self.pluginProps  = {"ip_address": IP, "channel_id": "0", "has_pm": True}
        if props:
            self.pluginProps.update(props)
        self.states = {"onOffState": on, "deviceOnline": True, "powerWatts": 0.0}
        if states:
            self.states.update(states)
        self.written = []

    def updateStateOnServer(self, key, value, **_k):
        self.states[key] = value
        self.written.append(key)

    def updateStatesOnServer(self, kv):
        for item in kv:
            self.states[item["key"]] = item["value"]
            self.written.append(item["key"])


class _Logger:
    def __init__(self):
        self.lines = []

    def debug(self, msg, *a, **k):
        self.lines.append(str(msg))

    info = warning = error = debug


@pytest.fixture
def rig(plugin_mod, monkeypatch):
    events = []
    monkeypatch.setattr(plugin_mod, "log",
                        lambda msg, level="INFO": events.append((level, str(msg))))
    p = object.__new__(plugin_mod.Plugin)
    p.logger               = _Logger()
    p.log_activity         = False
    p._switch_changed      = {}
    p._relay_change_lock   = threading.Lock()
    p._relay_changes       = {}
    p._switch_cmd_at       = {}
    p._unconfirmed         = set()
    p.last_seen            = {}
    p.last_polled          = {}
    p.fail_count           = {}
    p._mac_verified        = {}
    p.webhook_repair_fails = {}
    p._poll_problem        = {}
    p._presence_lock       = threading.Lock()
    p._offline_batch       = []
    p._online_batch        = []
    p._stopping            = False
    p._link_status         = {}
    p._link_dirty          = {}
    p._link_applied        = {}
    p._link_wrong          = {}
    fired = []
    p._fire_trigger             = lambda type_id, dev_id, props=None: fired.append((type_id, props))
    p._calc_energy              = lambda dev_id, wh, **_k: (0.5, 5.0)
    p._capture_unhandled_fields = lambda *a, **k: None
    p._check_power_alert        = lambda dev, watts: None
    p._mirror_states            = lambda *a, **k: None
    return types.SimpleNamespace(p=p, fired=fired, events=events, mod=plugin_mod,
                                 monkeypatch=monkeypatch)


def _apply(rig, dev, data):
    rig.p._apply_relay_status(dev, data)


def _activity(rig):
    return [line for line in rig.p.logger.lines if "turned" in line]


# ── a missing "output" is unknown, a real false is off ───────────────────────

def test_a_status_with_no_output_leaves_the_switch_alone_and_writes_the_rest(rig):
    dev = Dev(on=True)
    _apply(rig, dev, {"id": 0, "apower": 41.5, "voltage": 240.1})
    assert dev.states["onOffState"] is True
    assert "onOffState" not in dev.written and "lastChangedBy" not in dev.written
    assert dev.states["powerWatts"] == 41.5 and dev.states["voltage"] == 240.1
    assert rig.fired == []


@pytest.mark.parametrize("junk", [None, "false", 0, "off"], ids=repr)
def test_an_output_that_is_not_a_bool_is_not_written(rig, junk):
    dev = Dev(on=True)
    _apply(rig, dev, {"id": 0, "output": junk, "source": "button"})
    assert dev.states["onOffState"] is True and "onOffState" not in dev.written
    assert rig.fired == []


def test_a_real_false_still_writes_off_at_once_and_reports_who(rig):
    dev = Dev(on=True)
    _apply(rig, dev, {"id": 0, "output": False, "source": "button", "apower": 0.0})
    assert dev.states["onOffState"] is False
    assert dev.states["lastChangedBy"] == "the button on the device"
    assert rig.fired == [("switchedOutsideIndigo", {"who": "the button on the device"})]


def test_a_webhook_move_is_kept_for_a_status_that_carries_output(rig):
    """A power-only status must not use up the webhook's 'it moved' flag."""
    dev = Dev(on=True)
    rig.p._switch_changed[dev.id] = True
    _apply(rig, dev, {"id": 0, "apower": 3.0})
    assert rig.p._switch_changed == {dev.id: True}
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})
    assert [f[0] for f in rig.fired] == ["switchedOutsideIndigo"]


def test_the_add_on_probe_with_no_reading_writes_nothing(rig):
    class R:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    replies = [R({"id": 100}), R({"id": 100, "tC": 0.0})]
    rig.p._rget = lambda url, **k: replies.pop(0)
    dev = Dev()
    rig.p._apply_relay_status(dev, {"id": 0, "output": True}, ip=IP)
    assert "addonTempC" not in dev.written
    rig.p._apply_relay_status(dev, {"id": 0, "output": True}, ip=IP)
    assert dev.states["addonTempC"] == 0.0        # a real 0 C is written


# ── the live link: a switch change and the power that follows it ─────────────

def _link_rig(rig, dev):
    rig.p._link_devices      = lambda ip: [dev]
    rig.p._link_identity_ok  = lambda ip, msg, devs: True
    rig.monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})


def _push(rig, delta):
    return rig.p._on_link_message(IP, {"method": "NotifyStatus",
                                       "params": {"switch:0": delta}})


def test_a_pushed_switch_change_does_not_rewrite_the_old_power(rig):
    dev = Dev(on=True, states={"powerWatts": 1800.0})
    _link_rig(rig, dev)
    rig.p._link_status[dev.id] = {"id": 0, "output": True, "apower": 1800.0}
    _push(rig, {"id": 0, "output": False, "source": "button"})
    assert dev.states["onOffState"] is False
    assert "powerWatts" not in dev.written, "the merged copy's 1800 W was written again"


def test_a_pushed_off_that_says_0_w_writes_0_w(rig):
    dev = Dev(on=True, states={"powerWatts": 1800.0})
    _link_rig(rig, dev)
    rig.p._link_status[dev.id] = {"id": 0, "output": True, "apower": 1800.0}
    _push(rig, {"id": 0, "output": False, "apower": 0.0, "source": "button"})
    assert dev.states["onOffState"] is False and dev.states["powerWatts"] == 0.0


def test_the_power_after_a_switch_change_is_written_on_the_next_tick(rig):
    dev = Dev(on=False, states={"powerWatts": 0.0})
    _link_rig(rig, dev)
    now = time.time()
    rig.p._link_status[dev.id] = {"id": 0, "output": False, "apower": 0.0}
    rig.p._link_applied[dev.id] = now - 5          # a power write five seconds ago
    _push(rig, {"id": 0, "output": True, "source": "button"})
    _push(rig, {"id": 0, "apower": 1500.0})
    rig.p._apply_link_updates(time.time() + 10)    # the next tick
    assert dev.states["powerWatts"] == 1500.0
    assert dev.states["onOffState"] is True


def test_power_alone_still_waits_for_the_apply_interval(rig):
    dev = Dev(on=True, states={"powerWatts": 10.0})
    _link_rig(rig, dev)
    now = time.time()
    rig.p._link_status[dev.id] = {"id": 0, "output": True, "apower": 10.0}
    rig.p._link_applied[dev.id] = now
    _push(rig, {"id": 0, "apower": 20.0})
    rig.p._apply_link_updates(now + 10)
    assert dev.states["powerWatts"] == 10.0


# ── one change, two threads: reported once ───────────────────────────────────

def test_one_change_seen_by_the_link_and_a_stale_poll_is_reported_once(rig):
    link_copy = Dev(on=False)
    poll_copy = Dev(on=False)              # read before the link wrote "on"
    status = {"id": 0, "output": True, "source": "button"}
    _apply(rig, link_copy, status)
    _apply(rig, poll_copy, status)
    assert [f[0] for f in rig.fired] == ["switchedOutsideIndigo"]
    assert len(_activity(rig)) == 1
    assert poll_copy.states["onOffState"] is True       # the write itself still happens


def test_a_real_second_change_is_reported(rig):
    dev = Dev(on=False)
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})
    _apply(rig, dev, {"id": 0, "output": False, "source": "button"})
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})
    assert len(rig.fired) == 3


def test_a_change_back_after_an_indigo_command_is_reported(rig):
    first = Dev(on=False)
    _apply(rig, first, {"id": 0, "output": True, "source": "button"})
    # Indigo turned it off (its command stamps _switch_cmd_at) ...
    rig.p._switch_cmd_at[(IP, 0)] = time.monotonic()
    later = Dev(on=False)
    # ... and the button turned it on again.
    _apply(rig, later, {"id": 0, "output": True, "source": "button"})
    assert len(rig.fired) == 2


def test_the_same_state_long_after_is_a_new_change(rig):
    dev = Dev(on=False)
    rig.p._relay_changes[dev.id] = (True, time.monotonic()
                                    - rig.mod.RELAY_REPORT_WINDOW - 1)
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})
    assert len(rig.fired) == 1


def test_the_presence_batches_lose_nothing_across_threads(rig):
    names = [f"Porch Relay {i}" for i in range(400)]
    rig.p._log_activity = lambda msg: None

    def add(chunk):
        for name in chunk:
            rig.p._note_back_online(name)

    threads = [threading.Thread(target=add, args=(names[i::4],)) for i in range(4)]
    for t in threads:
        t.start()
    for _ in range(50):
        rig.p._flush_presence(time.time() + 10_000)
    for t in threads:
        t.join()
    rig.p._flush_presence(time.time() + 10_000)
    said = " ".join(m for _lvl, m in rig.events)
    assert all(name in said for name in names)


# ── a change found after a gap says so ───────────────────────────────────────

def test_a_change_on_the_first_reading_after_a_start_says_so(rig):
    dev = Dev(on=False)
    rig.p._unconfirmed.add(dev.id)
    _apply(rig, dev, {"id": 0, "output": True, "source": "init"})
    assert rig.fired, "the trigger is kept: it may be a plug back after a power cut"
    assert "first reading since the plugin started" in _activity(rig)[0]


def test_a_change_after_a_long_silence_says_how_long(rig):
    dev = Dev(on=False)
    rig.p.last_seen[dev.id] = time.time() - 20 * 60
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})
    assert rig.fired
    assert "first reading for 20 minutes" in _activity(rig)[0]


def test_a_change_after_an_offline_spell_says_so(rig):
    dev = Dev(on=False, states={"deviceOnline": False})
    rig.p.last_seen[dev.id] = time.time() - 120
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})
    assert "first reading for two minutes" in _activity(rig)[0]


def test_a_change_at_the_normal_pace_has_no_note(rig):
    dev = Dev(on=False)
    rig.p.last_seen[dev.id] = time.time() - 30
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})
    assert _activity(rig) == ['"Kettle Plug" turned on by the button on the device']
