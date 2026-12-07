#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_poll_errors_generation_and_tick_gaps.py
# Description: A poll error that is not a network error warns once per device
#              and wording, and once more when it clears. The generation cache
#              keeps one failed answer for a minute, not six hours, and never
#              hands one Shelly's answer to another at the same address. After
#              the poll loop has not run for a while (the Mac asleep), every
#              device gets a fresh poll before its silence is judged, while a
#              real offline mark in normal running is not delayed at all.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import threading
import types

import pytest

IP = "192.168.1.80"


class Dev:
    def __init__(self, dev_id=501, type_id="shellyRelay", props=None, states=None):
        self.id           = dev_id
        self.name         = "Desk Lamp Plug"
        self.deviceTypeId = type_id
        self.enabled      = True
        self.configured   = True
        self.pluginProps  = {"ip_address": IP, "channel_id": "0", "poll_interval": 30}
        if props:
            self.pluginProps.update(props)
        self.states = {"deviceOnline": True, "onOffState": True}
        if states:
            self.states.update(states)

    def updateStateOnServer(self, key, value, **_k):
        self.states[key] = value

    def updateStatesOnServer(self, kv):
        for item in kv:
            self.states[item["key"]] = item["value"]


class Resp:
    def __init__(self, payload, status=200):
        self.payload     = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.exceptions.HTTPError(f"{self.status_code} Server Error")

    def json(self):
        return self.payload


class _Logger:
    def __init__(self):
        self.lines = []

    def debug(self, msg, *a, **k):
        self.lines.append(str(msg))

    info = warning = error = debug


class Clock:
    def __init__(self, now=1_790_000_000.0):
        self.now = now

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def __getattr__(self, name):
        import time
        return getattr(time, name)


@pytest.fixture
def rig(plugin_mod, monkeypatch):
    events = []
    monkeypatch.setattr(plugin_mod, "log",
                        lambda msg, level="INFO": events.append((level, str(msg))))
    clock = Clock()
    monkeypatch.setattr(plugin_mod, "time", clock)
    p = object.__new__(plugin_mod.Plugin)
    p.logger               = _Logger()
    p.log_activity         = False
    p.last_seen            = {}
    p.last_polled          = {}
    p.fail_count           = {}
    p._unconfirmed         = set()
    p._mac_verified        = {}
    p.webhook_repair_fails = {}
    p._poll_problem        = {}
    p._presence_lock       = threading.Lock()
    p._offline_batch       = []
    p._online_batch        = []
    p._gen_cache           = {}
    p.stale_minutes        = 10
    p.pluginPrefs          = {}
    p._tick_last           = 0.0
    p._ticks_resumed_at    = 0.0
    p._stopping            = False
    offline = []
    p._mark_offline = lambda dev, reason="": offline.append((dev.id, reason))
    return types.SimpleNamespace(p=p, events=events, clock=clock, offline=offline,
                                 mod=plugin_mod, monkeypatch=monkeypatch)


def _warnings(rig):
    return [m for lvl, m in rig.events if lvl == "WARNING"]


# ── poll errors that are not network errors ──────────────────────────────────

def _relay_poll_rig(rig, replies):
    p = rig.p
    p._target_ip           = lambda dev, poll=False: IP
    p._poll_inputs         = lambda *a, **k: None
    p._try_relocate        = lambda dev: None
    p._apply_relay_status  = lambda dev, data, ip=None: p._mark_online(dev)
    p._rget                = lambda url, **k: replies.pop(0)


def test_an_http_error_warns_once_then_once_more_when_it_clears(rig):
    replies = [Resp({}, 500)] * 4 + [Resp({"output": True})] + [Resp({}, 500)]
    _relay_poll_rig(rig, replies)
    dev = Dev()
    for _ in range(4):
        rig.p._poll_relay(dev)
    assert len(_warnings(rig)) == 1 and "500 Server Error" in _warnings(rig)[0]
    assert rig.p.fail_count[dev.id] == 4, "each one is still a failed poll"
    rig.p._poll_relay(dev)                          # answers again
    cleared = [m for lvl, m in rig.events if lvl == "INFO"]
    assert cleared == ["[Desk Lamp Plug] answering normally again"]
    rig.p._poll_relay(dev)                          # a new spell warns again
    assert len(_warnings(rig)) == 2


def test_a_different_error_text_is_its_own_warning(rig):
    replies = [Resp({}, 500), Resp({}, 401), Resp({}, 401)]
    _relay_poll_rig(rig, replies)
    dev = Dev()
    for _ in range(3):
        rig.p._poll_relay(dev)
    assert len(_warnings(rig)) == 2


def test_a_network_error_is_not_warned_on_its_own(rig):
    import requests

    def refuse(url, **k):
        raise requests.exceptions.ConnectionError("refused")
    _relay_poll_rig(rig, [])
    rig.p._rget = refuse
    rig.p._poll_relay(Dev())
    assert _warnings(rig) == []


# ── the generation cache ─────────────────────────────────────────────────────

def _gen_rig(rig, answers):
    asked = []

    def rget(url, timeout=None, **k):
        asked.append(url)
        return answers.pop(0)
    rig.p._rget = rget
    return asked


def test_one_error_answer_is_not_kept_for_six_hours(rig):
    asked = _gen_rig(rig, [Resp({}, 503), Resp({"gen": 4, "mac": "AABBCC000041"})])
    assert rig.p._device_gen(IP) is None
    rig.clock.now += 30
    assert rig.p._device_gen(IP) is None and len(asked) == 1, "asked again too soon"
    rig.clock.now += rig.mod.GEN_UNKNOWN_SECS
    assert rig.p._device_gen(IP) == 4 and len(asked) == 2


def test_a_real_generation_is_kept_for_six_hours(rig):
    asked = _gen_rig(rig, [Resp({"gen": 4, "mac": "AABBCC000041"})])
    rig.p._device_gen(IP)
    rig.clock.now += 6 * 3600 - 1
    assert rig.p._device_gen(IP, mac="AABBCC000041") == 4 and len(asked) == 1


def test_another_shelly_at_the_address_does_not_inherit_the_generation(rig):
    asked = _gen_rig(rig, [Resp({"gen": 4, "mac": "AABBCC000041"}),
                           Resp({"gen": 2, "mac": "AABBCC000042"})])
    assert rig.p._device_gen(IP, mac="aa:bb:cc:00:00:41") == 4
    assert rig.p._device_gen(IP, mac="AABBCC000042") == 2 and len(asked) == 2


def test_a_live_input_edge_is_not_written_from_another_shellys_generation(rig):
    rig.p._gen_cache[IP] = (rig.clock.now, 4, "AABBCC000041")
    rig.p._pref_int = rig.mod.Plugin._pref_int
    written = []
    rig.p._capture_unhandled_fields = lambda dev, fields: written.append(dev.id)
    mine  = Dev(601, props={"mac_address": "AABBCC000041"})
    other = Dev(602, props={"mac_address": "AABBCC000042"})
    rig.p._link_input_edge([mine, other], IP, 0, True)
    assert written == [601]


# ── after a gap in the poll loop ─────────────────────────────────────────────

def test_normal_running_marks_a_silent_device_offline_on_the_same_tick(rig):
    p, now = rig.p, rig.clock.now
    p._note_tick(now - 10)
    p._note_tick(now)
    dev = Dev()
    p.last_seen[dev.id], p.last_polled[dev.id] = now - 601, now - 20
    p._check_online(dev, now)
    assert rig.offline == [(dev.id, "no response for >10m")]


def test_after_a_gap_a_device_is_not_judged_before_its_next_poll(rig):
    p, now = rig.p, rig.clock.now
    p._note_tick(now - 3600)                        # the Mac slept for an hour
    p._log_activity = lambda msg: None
    p._note_tick(now)
    dev = Dev()
    p.last_seen[dev.id], p.last_polled[dev.id] = now - 3600, now - 3600
    p._check_online(dev, now)
    assert rig.offline == []
    p.last_polled[dev.id] = now + 1                 # its fresh poll failed
    p._check_online(dev, now + 10)
    assert rig.offline == [(dev.id, "no response for >10m")]


def test_a_device_that_answers_its_fresh_poll_stays_online(rig):
    p, now = rig.p, rig.clock.now
    p._note_tick(now - 3600)
    p._log_activity = lambda msg: None
    p._note_tick(now)
    dev = Dev()
    p.last_seen[dev.id], p.last_polled[dev.id] = now + 1, now + 1
    p._check_online(dev, now + 10)
    assert rig.offline == []


def test_a_device_never_polled_after_a_gap_is_judged_once_the_limit_has_passed(rig):
    p, now = rig.p, rig.clock.now
    p._note_tick(now - 3600)
    p._log_activity = lambda msg: None
    p._note_tick(now)
    dev = Dev()
    p.last_seen[dev.id], p.last_polled[dev.id] = now - 3600, now - 3600
    p._check_online(dev, now + 601)
    assert rig.offline == [(dev.id, "no response for >10m")]


def test_a_pushing_sensor_counts_its_silence_from_the_end_of_the_gap(rig):
    p, now = rig.p, rig.clock.now
    p._note_tick(now - 20 * 3600)
    p._log_activity = lambda msg: None
    p._note_tick(now)
    dev = Dev(type_id="shellyHT")
    p.last_seen[dev.id] = now - 20 * 3600
    p._check_online(dev, now + 60)
    assert rig.offline == []
    p._check_online(dev, now + 12 * 3600 + 1)
    assert rig.offline and rig.offline[0][0] == dev.id


def test_the_real_tick_does_not_mark_devices_offline_after_a_sleep(rig, monkeypatch):
    """Two passes of runConcurrentThread an hour apart. The device's poll in
    the second pass fails (it is off at the wall), so it is judged by that,
    not by the hour the plugin itself was asleep."""
    p, mod = rig.p, rig.mod
    dev = Dev()

    class Stop(Exception):
        pass

    ticks = [3600, None]

    def sleep(_s):
        step = ticks.pop(0)
        if step is None:
            raise Stop()
        rig.clock.now += step

    p.StopThread          = Stop
    p.sleep               = sleep
    p.last_date           = str(mod.date.today())
    p.last_webhook_check  = rig.clock.now + 1e9
    p._price_checked      = rig.clock.now + 1e9
    p._links_checked      = rig.clock.now + 1e9
    p.firmware_notify     = False
    p._flush_presence     = lambda now=None: None
    p._apply_link_updates = lambda now: None
    p._sync_live_states   = lambda now: None
    p._link_live_for      = lambda d, now=None: False
    p._log_activity       = lambda msg: None
    polled = []
    p._poll_device = lambda d: (polled.append(rig.clock.now),
                                p.last_polled.__setitem__(d.id, rig.clock.now))
    p._poll_detail = lambda d: None
    monkeypatch.setattr(mod.indigo, "devices", types.SimpleNamespace(iter=lambda *a: [dev]))
    p.last_seen[dev.id] = rig.clock.now
    p.last_polled[dev.id] = rig.clock.now
    p.runConcurrentThread()
    assert len(polled) == 1, "the device was polled after the gap"
    assert rig.offline == [], "an hour of the plugin's own sleep marked it offline"
