#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_tick_work_generation_and_blu_poll.py
# Description: A tick whose own work is slow is not taken for a sleep (the gap
#              is measured from the end of the last tick's work), and a run of
#              gaps is logged once. A generation read from a different Shelly
#              is never returned, and the Gen 4 input read passes the device's
#              MAC. A BLU sensor whose gateway does not know it warns once, and
#              an unreadable report time does not mark it online.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

from test_poll_errors_generation_and_tick_gaps import IP, Dev, Resp, _gen_rig, _warnings
import test_poll_errors_generation_and_tick_gaps as _base

rig = _base.rig      # the shared fixture


# ── N2: slow work is not a sleep, and a run of gaps is said once ─────────────

def _ticks(p, starts_and_ends):
    for start, end in starts_and_ends:
        p._note_tick(start)
        p._note_tick_done(end)


def test_a_slow_tick_is_not_taken_for_a_sleep(rig):
    p, now = rig.p, rig.clock.now
    said = []
    p._log_activity = said.append
    # Every tick's own work takes 130 s, then it sleeps 10 s.
    _ticks(p, [(now + i * 140, now + i * 140 + 130) for i in range(5)])
    assert p._ticks_resumed_at == 0.0 and said == []
    dev = Dev()
    t = now + 5 * 140
    p.last_seen[dev.id], p.last_polled[dev.id] = t - 601, 0      # never polled (gated)
    p._note_tick(t)
    p._check_online(dev, t)
    assert rig.offline == [(dev.id, "no response for >10m")]


def test_a_run_of_gaps_is_logged_once_and_a_new_run_again(rig):
    p, now = rig.p, rig.clock.now
    said = []
    p._log_activity = said.append
    _ticks(p, [(now, now + 1),
               (now + 600, now + 601),            # a gap
               (now + 1200, now + 1201),          # still in it
               (now + 1211, now + 1212),          # normal again
               (now + 2000, now + 2001)])         # a new gap
    assert len(said) == 2 and all("had not run" in s for s in said)


def test_a_real_sleep_is_still_a_gap(rig):
    p, now = rig.p, rig.clock.now
    p._log_activity = lambda msg: None
    _ticks(p, [(now, now + 2)])
    p._note_tick(now + 3600)
    assert p._ticks_resumed_at == now + 3600


# ── N8: another Shelly's generation is never used ────────────────────────────

def test_a_fresh_answer_from_another_shelly_is_not_returned(rig):
    asked = _gen_rig(rig, [Resp({"gen": 4, "mac": "AABBCC000042"})])
    assert rig.p._device_gen(IP, mac="AABBCC000041") is None and len(asked) == 1


def test_the_input_read_passes_the_devices_mac(rig):
    """M18: _poll_inputs asks for this device's generation, not whatever the
    address answered last."""
    p = rig.p
    p._gen_cache[IP] = (rig.clock.now, 4, "AABBCC000042")      # another Shelly, Gen 4
    asked = _gen_rig(rig, [Resp({"gen": 4, "mac": "AABBCC000042"})])
    reads = []
    p._input_ids_for = lambda dev, ip: reads.append(ip) or [0]
    p._capture_unhandled_fields = lambda dev, fields: reads.append(fields)
    dev = Dev(props={"mac_address": "AABBCC000041"})
    p._poll_inputs(dev, IP)
    assert reads == [] and len(asked) == 1


# ── N10: the BLU sensor poll ─────────────────────────────────────────────────

def _blu_rig(rig, comps):
    p = rig.p
    p._gateway_components = lambda ip: comps
    p._obj_name_map = lambda ip, ids: {1: "temperature"}
    p._capture_unhandled_fields = lambda *a, **k: None
    p._try_relocate = lambda dev: None
    p.BLU_STALE_HOURS_DEFAULT = 24
    p._pref_int = rig.mod.Plugin._pref_int
    dev = Dev(type_id="shellyBluSensor", props={"bthome_id": "200"},
              states={"deviceOnline": False})
    return p, dev


def test_a_sensor_the_gateway_does_not_know_warns_once(rig):
    p, dev = _blu_rig(rig, {})
    p._blu_sensor_readings = lambda comps, bthome_id: (None, [])
    for _ in range(4):
        p._poll_blu_sensor(dev)
    assert len(_warnings(rig)) == 1 and "no BTHome device 200" in _warnings(rig)[0]
    assert p.fail_count[dev.id] == 4


def test_an_unreadable_report_time_does_not_mark_the_sensor_online(rig):
    p, dev = _blu_rig(rig, {})
    p._blu_sensor_readings = lambda comps, bthome_id: (
        {"last_updated_ts": "soon"}, [(1, 21.5, 0)])
    p._poll_blu_sensor(dev)
    assert dev.states["deviceOnline"] is False and dev.id not in p.last_seen
    assert dev.states["temperature"] == 21.5 and rig.offline == []


def test_a_readable_recent_report_time_marks_it_online(rig):
    p, dev = _blu_rig(rig, {})
    p._note_back_online = lambda name, how="": None
    p._blu_sensor_readings = lambda comps, bthome_id: (
        {"last_updated_ts": rig.clock.now - 60}, [(1, 21.5, 0)])
    p._poll_blu_sensor(dev)
    assert dev.states["deviceOnline"] is True
