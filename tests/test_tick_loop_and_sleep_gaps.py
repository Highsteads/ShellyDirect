#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_tick_loop_and_sleep_gaps.py
# Description: A Mac sleep that falls inside a tick's own work is still seen
#              as a gap (the wall clock runs ahead of the monotonic clock),
#              while a tick that is merely slow is not. The tick itself
#              passes the monotonic clock, tries the listener again and notes
#              when its work is done.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026 23:40 GMT
# Version:     1.0

from __future__ import annotations

import types

from test_poll_errors_generation_and_tick_gaps import Dev
import test_poll_errors_generation_and_tick_gaps as _base

rig = _base.rig      # the shared fixture


def _said(p):
    said = []
    p._log_activity = said.append
    return said


# ── a sleep inside a tick's own work ─────────────────────────────────────────

def test_a_sleep_inside_a_ticks_work_is_a_gap(rig):
    p, now = rig.p, rig.clock.now
    said = _said(p)
    mono = 5000.0
    p._note_tick(now, mono)
    # The tick's work: 5 s of running, with an hour asleep inside it. The
    # monotonic clock stops while the Mac sleeps; the wall clock does not.
    p._note_tick_done(now + 3605)
    p._note_tick(now + 3615, mono + 15)
    assert p._ticks_resumed_at == now + 3615
    assert len(said) == 1 and "60 minutes" in said[0]
    dev = Dev()
    p.last_seen[dev.id], p.last_polled[dev.id] = now - 30, now - 30
    p._check_online(dev, now + 3615)
    assert rig.offline == [], "its silence is the Mac's, not the plug's"


def test_a_slow_tick_with_both_clocks_moving_is_not_a_gap(rig):
    p, now = rig.p, rig.clock.now
    said = _said(p)
    mono = 5000.0
    for i in range(5):
        start = i * 140
        p._note_tick(now + start, mono + start)          # both clocks move alike
        p._note_tick_done(now + start + 130)
    assert p._ticks_resumed_at == 0.0 and said == []


def test_a_sleep_between_ticks_is_still_a_gap(rig):
    p, now = rig.p, rig.clock.now
    _said(p)
    p._note_tick(now, 5000.0)
    p._note_tick_done(now + 2)
    p._note_tick(now + 3600, 5012.0)
    assert p._ticks_resumed_at == now + 3600


def test_a_small_drift_between_the_clocks_is_not_a_gap(rig):
    p, now = rig.p, rig.clock.now
    said = _said(p)
    p._note_tick(now, 5000.0)
    p._note_tick_done(now + 2)
    p._note_tick(now + 12, 5011.0)       # one second of NTP slew
    assert p._ticks_resumed_at == 0.0 and said == []


# ── the tick itself (AUDIT-P6b M30, M47) ─────────────────────────────────────

class _Stop(Exception):
    pass


def _one_tick(plugin_mod, monkeypatch):
    """Run runConcurrentThread for exactly one tick, recording the calls."""
    calls = []
    p = object.__new__(plugin_mod.Plugin)
    p.StopThread = _Stop

    def _sleep(_secs):
        raise _Stop()
    p.sleep = _sleep
    p._check_date_change    = lambda today: None
    p._note_tick            = lambda now, mono=None: calls.append(("tick", now, mono))
    p._retry_listener       = lambda now: calls.append(("retry", now))
    p._save_energy_if_dirty = lambda now: None
    p._flush_presence       = lambda now=None: None
    p._apply_link_updates   = lambda now: None
    p._sync_live_states     = lambda now: None
    p._note_tick_done       = lambda now: calls.append(("done", now))
    for name in ("last_webhook_check", "_links_checked", "_price_checked",
                 "last_firmware_check"):
        setattr(p, name, 1e12)
    p.firmware_notify = False
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: [])
    clocks = types.SimpleNamespace(wall=1_790_000_000.0, mono=777.0)

    class _Time:
        """The plugin's `time`, with both clocks pinned (the real module is
        left alone)."""
        def time(self):
            return clocks.wall

        def monotonic(self):
            return clocks.mono

        def __getattr__(self, name):
            import time
            return getattr(time, name)
    monkeypatch.setattr(plugin_mod, "time", _Time())
    p.runConcurrentThread()
    return calls, clocks


def test_the_tick_passes_both_clocks_to_the_gap_check(plugin_mod, monkeypatch):
    calls, clocks = _one_tick(plugin_mod, monkeypatch)
    assert ("tick", clocks.wall, clocks.mono) in calls


def test_the_tick_tries_the_listener_again(plugin_mod, monkeypatch):
    calls, clocks = _one_tick(plugin_mod, monkeypatch)
    assert ("retry", clocks.wall) in calls


def test_the_tick_notes_when_its_work_is_done(plugin_mod, monkeypatch):
    calls, _clocks = _one_tick(plugin_mod, monkeypatch)
    assert [c[0] for c in calls] == ["tick", "retry", "done"]
