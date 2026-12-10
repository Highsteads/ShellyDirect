#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_energy_glitch_or_new_counter.py
# Description: Telling a counter glitch coming back from a new counter
#              climbing (v4.7.2). After a counter reset is believed, a reading
#              at or above the old day baseline used to be taken as the old
#              total coming back, and the reset was undone. A new counter
#              reaches that figure too, simply by climbing. The two are told
#              apart by the size of the step from the reading before: a
#              glitch comes back in ONE reading, far more than the device
#              could have drawn in the time since, and a new counter gets
#              there no faster than the device can draw. The undo record
#              holds the last reading taken and its time (seen_wh, seen_ts).
#
#              NOT PROVEN ON HARDWARE. Nobody has reset a real Shelly's
#              counter for this. Every reading below is arithmetic: a plug
#              2.2 kWh into its life whose counter starts again, in the
#              shapes the audit of 4.7.1 called Y1, Y2, Y5 and Y6.
#
#              Driven through the real _calc_energy, _midnight_reset,
#              _poll_relay and _poll_em. The plugin's `time` is a pinned
#              clock the test moves, never the real one.
# Author:      CliveS & Claude Fable 5.2
# Date:        08-12-2026
# Version:     1.0

from __future__ import annotations

import copy
import json
import types

import pytest

from test_energy_carries_after_reset import DAY, MONTH, NEXT, Wall
from test_energy_date_and_device_errors import Dev as PollDev
from test_energy_date_and_device_errors import _meter_answers
from test_energy_date_and_device_errors import make as make_poller
from test_energy_day_figures import Clock, _Dev, make_plugin

D2        = "2026-12-10"
D3        = "2026-12-11"
HALF_HOUR = 1800.0
EARLIER   = {"date": "2026-12-07", "kwh": 0.4}


@pytest.fixture
def lines(plugin_mod, monkeypatch):
    out = []
    monkeypatch.setattr(plugin_mod, "log",
                        lambda msg, level="INFO": out.append((str(level).upper(), str(msg))))
    return out


def _glitch_lines(lines):
    return [m for _lvl, m in lines if "glitch" in m]


def young(plugin_mod, monkeypatch, day=DAY, path=None):
    """A plug 2.2 kWh into its life: the day began at 2,000 Wh, the month at
    500 Wh, and the counter now reads 2,200 Wh, so 0.2 kWh today and 1.7 kWh
    this month. Its wall clock (r.wall) moves only when the test moves it."""
    clock = Clock(monkeypatch, plugin_mod, day)
    wall  = Wall(monkeypatch, plugin_mod)
    dev   = _Dev(dev_id=1)
    p     = make_plugin(plugin_mod, monkeypatch, [dev], path=path)
    p.energy_data["1"] = {"day_baseline_wh": 2000.0, "day_date": day,
                          "month_baseline_wh": 500.0, "month_date": day[:7],
                          "history": [dict(EARLIER)]}
    assert p._calc_energy(1, 2200.0) == (0.2, 1.7)
    return types.SimpleNamespace(p=p, clock=clock, wall=wall, dev=dev)


def play(r, steps, gap=HALF_HOUR, as_real_reset=False):
    """Run the steps, each `gap` seconds after the one before, and return
    the figures of every poll as (today, month, day).

    ("poll", Wh) is a reading through _calc_energy. ("midnight", day, Wh)
    turns the date and runs the timed reset, which reads Wh from the Shelly
    (None: the Shelly is offline at midnight and is not read).

    as_real_reset takes the undo record away after every step. That is the
    yardstick: with no record there is nothing to undo, so what is left is
    exactly what a real reset gives."""
    figures = []
    for step in steps:
        r.wall.now += gap
        if step[0] == "poll":
            got = r.p._calc_energy(1, step[1])
            figures.append((got[0], got[1], got.day))
        else:
            _kind, day, reading = step
            r.clock.set(day)
            r.dev.states["deviceOnline"] = reading is not None
            r.p.total = reading
            r.p._midnight_reset(day)
            r.dev.states["deviceOnline"] = True
        if as_real_reset:
            r.p.energy_data["1"].pop("reset_undo", None)
    return figures


def undo_of(r):
    return r.p.energy_data["1"]["reset_undo"]


# -- a new counter passing the old baseline (the audit's Y1, Y2, Y5, Y6) ------
#
# The counter really starts again and the plug carries on drawing about
# 1 to 2 kW, read every half hour. Somewhere along the way the new counter
# passes 2,000 Wh, where the old one stood when the day of the reset began.

YOUNG_RESETS = {
    "Y1 passes the old baseline the next day": [
        ("poll", 0.0), ("poll", 4.0), ("poll", 1004.0), ("midnight", NEXT, 1004.0),
        ("poll", 1504.0), ("poll", 2104.0), ("poll", 2604.0), ("midnight", D2, 3004.0),
        ("poll", 3504.0), ("midnight", D3, 4004.0), ("poll", 4504.0)],
    "Y2 passes the old baseline the same day": [
        ("poll", 0.0), ("poll", 4.0), ("poll", 1004.0), ("poll", 2104.0), ("poll", 2604.0),
        ("midnight", NEXT, 3004.0), ("poll", 3504.0), ("midnight", D2, 4004.0),
        ("poll", 4504.0)],
    "Y5 offline at midnight, passes the next day": [
        ("poll", 0.0), ("poll", 4.0), ("poll", 1004.0), ("midnight", NEXT, None),
        ("poll", 2104.0), ("poll", 2604.0), ("midnight", D2, 3004.0), ("poll", 3504.0)],
    "Y6 one low reading each side of midnight, then passes": [
        ("poll", 0.0), ("midnight", NEXT, 2.0), ("poll", 4.0), ("poll", 1004.0),
        ("poll", 2104.0), ("poll", 2604.0), ("midnight", D2, 3004.0), ("poll", 3504.0)],
    # Not one of the audit's: the timed midnight reset is the first to read
    # the new counter above the old baseline, and a poll follows that day.
    "Y7 passes the old baseline at the next midnight read, then polled": [
        ("poll", 0.0), ("poll", 4.0), ("poll", 1004.0), ("midnight", NEXT, 2104.0),
        ("poll", 2604.0), ("midnight", D2, 3004.0), ("poll", 3504.0)],
    # These two were right in 4.7.1 as well, and stay so.
    "Y3 passes the old baseline two days later": [
        ("poll", 0.0), ("poll", 4.0), ("poll", 504.0), ("midnight", NEXT, 604.0),
        ("poll", 904.0), ("midnight", D2, 1504.0), ("poll", 2104.0), ("poll", 2604.0),
        ("midnight", D3, 3004.0), ("poll", 3504.0)],
    "Y4 passes the old baseline at a midnight read": [
        ("poll", 0.0), ("poll", 4.0), ("poll", 1004.0), ("midnight", NEXT, 1504.0),
        ("midnight", D2, 2104.0), ("poll", 2604.0), ("midnight", D3, 3004.0),
        ("poll", 3504.0)],
}


@pytest.mark.parametrize("name", sorted(YOUNG_RESETS))
def test_a_new_counter_passing_the_old_baseline_reads_as_the_real_reset_it_is(
        plugin_mod, monkeypatch, lines, name):
    """Every figure on the way, the stored baselines, the carries, the
    history rows and the log are the ones the same readings give with no
    undo record at all. Nothing says glitch, and the record is gone."""
    steps = YOUNG_RESETS[name]
    r = young(plugin_mod, monkeypatch)
    got = play(r, steps)
    entry, said = copy.deepcopy(r.p.energy_data["1"]), list(lines)
    del lines[:]
    twin = young(plugin_mod, monkeypatch)
    want = play(twin, steps, as_real_reset=True)
    assert got == want
    assert entry == twin.p.energy_data["1"]
    assert "reset_undo" not in entry
    assert said == list(lines)
    assert _glitch_lines(said) == []
    assert sum("counter has started again" in m for _lvl, m in said) == 1


def test_the_day_after_a_real_reset_the_new_counter_passes_the_old_baseline(
        plugin_mod, monkeypatch, lines):
    """Y1 in figures. 4.7.1 called the 2,104 Wh reading a glitch coming
    back: Energy Today fell to 0.0, the month lost 2.2 kWh for the rest of
    the month, and the reset day's row of 1.2 kWh became 0.104."""
    r = young(plugin_mod, monkeypatch)
    steps = YOUNG_RESETS["Y1 passes the old baseline the next day"]
    figures = play(r, steps[:5])
    assert figures[-1] == (pytest.approx(0.5), pytest.approx(3.2), NEXT)
    assert undo_of(r)["day_baseline_wh"] == 2000.0, "still looked for, the day after"
    today, month, day = play(r, steps[5:6])[0]                 # 2,104 Wh
    assert today == pytest.approx(1.1) and month == pytest.approx(3.8) and day == NEXT
    entry = r.p.energy_data["1"]
    assert "reset_undo" not in entry
    assert entry["day_baseline_wh"] == 1004.0 and entry["day_date"] == NEXT
    assert entry["month_baseline_wh"] == 4.0 and entry["month_date"] == MONTH
    assert entry["month_carry_wh"] == 1700.0 and "day_carry_wh" not in entry
    assert entry["history"] == [EARLIER, {"date": DAY, "kwh": 1.2}], "the row stays"
    today, month, _day = play(r, steps[6:7])[0]                # 2,604 Wh
    assert today == pytest.approx(1.6) and month == pytest.approx(4.3)
    assert _glitch_lines(lines) == []


# -- a glitch is still undone -------------------------------------------------

def test_a_glitch_on_a_young_counter_is_undone_when_the_total_is_back_at_the_next_poll(
        plugin_mod, monkeypatch, lines):
    """Two zeros a second apart, and the true total a minute later: 2,250 Wh
    in one reading is far more than a plug draws in a minute."""
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", 0.0), ("poll", 0.0)], gap=1.0)
    today, month, _day = play(r, [("poll", 2250.0)], gap=60.0)[0]
    assert today == pytest.approx(0.25) and month == pytest.approx(1.75)
    entry = r.p.energy_data["1"]
    assert entry["day_baseline_wh"] == 2000.0 and entry["month_baseline_wh"] == 500.0
    assert "reset_undo" not in entry
    assert len(_glitch_lines(lines)) == 1


def test_a_glitch_that_reads_low_for_hours_is_undone_when_the_total_comes_back(
        plugin_mod, monkeypatch, lines):
    """The Shelly reads 0 at every poll for three hours. Each low reading
    is kept with its time, so the return is judged on the minute since the
    last of them, not on the three hours since the reset was believed (in
    which a plug could have drawn 30 kWh)."""
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", 0.0)] * 180, gap=60.0)
    today, month, _day = play(r, [("poll", 2250.0)], gap=60.0)[0]
    assert today == pytest.approx(0.25) and month == pytest.approx(1.75)
    assert r.p.energy_data["1"]["day_baseline_wh"] == 2000.0
    assert len(_glitch_lines(lines)) == 1


def test_a_true_total_that_first_comes_back_a_hair_under_the_old_baseline_is_undone_at_once(
        plugin_mod, monkeypatch, lines):
    """Nothing used yet today, so the true total IS the day baseline. After
    two phantom zeros it first comes back as an older status 0.3 Wh under
    it (the jitter ENERGY_JITTER_WH is for). That reading is judged, and is
    a glitch: 500 kWh in a minute. Left unjudged it would be kept as the
    reading before, the next one (10 Wh on) would look like a climb, and
    Energy Today would read 500 kWh for the rest of the day."""
    r = young(plugin_mod, monkeypatch)
    r.p.energy_data["1"] = {"day_baseline_wh": 500_000.0, "day_date": DAY,
                            "month_baseline_wh": 460_000.0, "month_date": MONTH,
                            "history": [dict(EARLIER)]}
    assert r.p._calc_energy(1, 500_000.0) == (0.0, 40.0)
    play(r, [("poll", 0.0), ("poll", 0.0)], gap=1.0)
    assert undo_of(r)["day_baseline_wh"] == 500_000.0
    today, month, _day = play(r, [("poll", 499_999.7)], gap=60.0)[0]
    assert today == 0.0 and month == pytest.approx(40.0, abs=0.001)
    entry = r.p.energy_data["1"]
    assert entry["day_baseline_wh"] == 500_000.0 and entry["month_baseline_wh"] == 460_000.0
    assert "reset_undo" not in entry and "day_carry_wh" not in entry
    assert len(_glitch_lines(lines)) == 1
    today, month, _day = play(r, [("poll", 500_010.0)], gap=60.0)[0]
    assert today == pytest.approx(0.01) and month == pytest.approx(40.01)
    assert len(_glitch_lines(lines)) == 1


@pytest.mark.parametrize("reading, judged", [
    (1949.0, False),        # 51 Wh short of the old baseline: still under it
    (1950.0, True),         # 50 Wh short (ENERGY_JITTER_WH): taken as at it
    (1970.0, True),
])
def test_a_new_counter_within_the_jitter_of_the_old_baseline_is_already_taken_as_past_it(
        plugin_mod, monkeypatch, lines, reading, judged):
    """The other side of the same margin. A new counter that arrives just
    short of the old baseline by an ordinary step is a climb there and
    then: the record goes, nothing is undone, and the figures are the ones
    a real reset gives."""
    steps = [("poll", 0.0), ("poll", 4.0), ("poll", 1004.0), ("poll", 1504.0),
             ("poll", reading)]
    r = young(plugin_mod, monkeypatch)
    got = play(r, steps)
    assert ("reset_undo" not in r.p.energy_data["1"]) is judged
    twin = young(plugin_mod, monkeypatch)
    assert got == play(twin, steps, as_real_reset=True)
    assert r.p.energy_data["1"]["day_baseline_wh"] == 4.0
    assert _glitch_lines(lines) == []


def test_each_reading_under_the_old_baseline_is_kept_in_the_record_with_its_time(
        plugin_mod, monkeypatch, lines):
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", 0.0), ("poll", 4.0)])
    assert undo_of(r)["seen_wh"] == 4.0 and undo_of(r)["seen_ts"] == r.wall.now
    r.p._energy_dirty = False
    play(r, [("poll", 504.0)])
    assert undo_of(r)["seen_wh"] == 504.0 and undo_of(r)["seen_ts"] == r.wall.now
    assert r.p._energy_dirty is True, "saved soon, so a restart knows the last reading"


def test_a_held_low_reading_is_not_taken_as_the_reading_before(
        plugin_mod, monkeypatch, lines):
    """A phantom 0 the day after a real reset is held, not believed. The
    step is still measured from the last reading that was taken: 604 Wh in
    half an hour and a second. Measured from the held 0 it would be
    2,104 Wh in one second, and the real reset would be undone."""
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", 0.0), ("poll", 4.0), ("poll", 1004.0), ("midnight", NEXT, 1004.0),
             ("poll", 1504.0)])
    taken_at = r.wall.now
    play(r, [("poll", 0.0)])
    assert "pending_reset_wh" in r.p.energy_data["1"]
    assert undo_of(r)["seen_wh"] == 1504.0 and undo_of(r)["seen_ts"] == taken_at
    today, month, _day = play(r, [("poll", 2104.0)], gap=1.0)[0]
    assert today == pytest.approx(1.1) and month == pytest.approx(3.8)
    assert "reset_undo" not in r.p.energy_data["1"] and _glitch_lines(lines) == []


# -- the boundary -------------------------------------------------------------

def test_the_rates_and_the_shortest_time(plugin_mod):
    assert plugin_mod.RESET_CLIMB_MAX_W == 10000.0
    assert plugin_mod.RESET_CLIMB_MAX_EM_W == 300000.0
    assert plugin_mod.RESET_CLIMB_MIN_S == 120.0


def climbing(plugin_mod, monkeypatch, upto=1004.0):
    """A real reset whose new counter has reached `upto` Wh."""
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", 0.0), ("poll", 4.0), ("poll", upto)])
    assert undo_of(r)["seen_wh"] == upto
    return r


def undone(r, lines):
    """True when the reset was undone, False when the reading was taken as
    the new counter's. Either way the record is used up."""
    entry = r.p.energy_data["1"]
    assert "reset_undo" not in entry
    back = entry["day_baseline_wh"] == 2000.0
    assert back == (entry["month_baseline_wh"] == 500.0)
    assert back == (len(_glitch_lines(lines)) == 1)
    assert back or (entry["day_baseline_wh"] == 4.0 and _glitch_lines(lines) == [])
    return back


@pytest.mark.parametrize("meter, seconds, step, glitch", [
    (False, 3600.0,  10_000.0, False),      # a relay or plug: 10 kW for an hour
    (False, 3600.0,  10_001.0, True),
    (False, 1800.0,   5_000.0, False),
    (False, 1800.0,   5_001.0, True),
    (True,  3600.0, 300_000.0, False),      # an energy meter: 300 kW for an hour
    (True,  3600.0, 300_001.0, True),
    (True,   600.0,  50_000.0, False),
    (True,   600.0,  50_001.0, True),
])
def test_a_step_the_device_could_have_drawn_is_a_climb_and_one_watt_hour_more_is_a_glitch(
        plugin_mod, monkeypatch, lines, meter, seconds, step, glitch):
    r = climbing(plugin_mod, monkeypatch)
    r.wall.now += seconds
    rate = {"max_w": plugin_mod.RESET_CLIMB_MAX_EM_W} if meter else {}
    r.p._calc_energy(1, 1004.0 + step, **rate)
    assert undone(r, lines) is glitch


@pytest.mark.parametrize("seconds, step, glitch", [
    (0.0,   333.0, False), (0.0,   334.0, True),     # the same status applied twice
    (1.0,   333.0, False), (1.0,   334.0, True),     # the poll and the live link
    (120.0, 333.0, False), (120.0, 334.0, True),
    (121.0, 336.0, False), (121.0, 337.0, True),     # past two minutes the time counts
])
def test_two_readings_close_together_are_judged_on_two_minutes(
        plugin_mod, monkeypatch, lines, seconds, step, glitch):
    """A Shelly adds its energy in lumps, and two readings can arrive a
    second apart. The time between them is never taken as under 120 s, in
    which a plug at 10 kW draws 333.3 Wh."""
    r = climbing(plugin_mod, monkeypatch, upto=1800.0)
    r.wall.now += seconds
    r.p._calc_energy(1, 1800.0 + step)
    assert undone(r, lines) is glitch


@pytest.mark.parametrize("stamp", ["absent", None, "1800000000", float("nan"), float("inf"),
                                   True, -5.0, [1.0]])
@pytest.mark.parametrize("step, glitch", [(333.0, False), (334.0, True)])
def test_a_record_with_no_usable_time_is_judged_on_two_minutes(
        plugin_mod, monkeypatch, lines, stamp, step, glitch):
    """An hour has passed, in which a plug could have drawn 10 kWh, but the
    record cannot say so: the step is allowed two minutes' worth."""
    r = climbing(plugin_mod, monkeypatch, upto=1800.0)
    if stamp == "absent":
        del undo_of(r)["seen_ts"]
    else:
        undo_of(r)["seen_ts"] = stamp
    r.wall.now += 3600.0
    r.p._calc_energy(1, 1800.0 + step)
    assert undone(r, lines) is glitch


@pytest.mark.parametrize("step, glitch", [(333.0, False), (334.0, True)])
def test_a_time_ahead_of_now_is_judged_on_two_minutes(
        plugin_mod, monkeypatch, lines, step, glitch):
    """The Mac's clock stepped back an hour after the last reading."""
    r = climbing(plugin_mod, monkeypatch, upto=1800.0)
    r.wall.now -= 3600.0
    r.p._calc_energy(1, 1800.0 + step)
    assert undone(r, lines) is glitch


@pytest.mark.parametrize("seen", ["absent", None, "1504", float("nan"), float("inf"), True,
                                  -1.0, 9_999_999.0])
def test_with_no_usable_reading_before_the_whole_reading_is_the_step(
        plugin_mod, monkeypatch, lines, seen):
    """The record's copy of the last reading is gone, is not a number, or is
    above this reading (a counter does not fall). Half an hour allows
    5,000 Wh: the true step of 3,596 Wh would pass, the whole reading of
    5,100 Wh does not, so the reset is undone as 4.7.1 did."""
    r = climbing(plugin_mod, monkeypatch, upto=1504.0)
    if seen == "absent":
        del undo_of(r)["seen_wh"]
    else:
        undo_of(r)["seen_wh"] = seen
    r.wall.now += HALF_HOUR
    r.p._calc_energy(1, 5100.0)
    assert undone(r, lines) is True


# -- a record written before the update ---------------------------------------

def as_4_7_1_wrote_it(r):
    del undo_of(r)["seen_wh"], undo_of(r)["seen_ts"]


def test_a_record_written_by_4_7_1_is_undone_as_4_7_1_did(plugin_mod, monkeypatch, lines):
    """The update lands in the middle of a glitch. The record holds neither
    the last reading nor a time, so the whole reading is the step and two
    minutes the time, whatever the wall clock says."""
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", 0.0), ("poll", 0.0)], gap=1.0)
    as_4_7_1_wrote_it(r)
    today, month, _day = play(r, [("poll", 2250.0)], gap=6 * 3600.0)[0]
    assert undone(r, lines) is True
    assert today == pytest.approx(0.25) and month == pytest.approx(1.75)


def test_a_record_written_by_4_7_1_gains_a_time_at_its_first_reading(
        plugin_mod, monkeypatch, lines):
    """The update lands in the middle of a real reset. The first reading
    under the old baseline is kept with its time, and the new counter
    passing the baseline after that is told from a glitch."""
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", 0.0), ("poll", 4.0), ("poll", 1004.0)])
    as_4_7_1_wrote_it(r)
    play(r, [("poll", 1504.0)])
    assert undo_of(r)["seen_wh"] == 1504.0 and undo_of(r)["seen_ts"] == r.wall.now
    play(r, [("poll", 2104.0)])
    assert undone(r, lines) is False


# -- a restart (the energy file reloaded) -------------------------------------

def restarted(plugin_mod, monkeypatch, r, path):
    """A new plugin object that knows only what the energy file holds."""
    p = make_plugin(plugin_mod, monkeypatch, [r.dev], path=path)
    p._load_energy_data()
    return types.SimpleNamespace(p=p, clock=r.clock, wall=r.wall, dev=r.dev)


def test_a_glitch_is_undone_after_a_restart_between_the_low_reading_and_the_return(
        plugin_mod, monkeypatch, lines, tmp_path):
    """The last low reading and its time reach the file through the tick's
    own save, and the plugin that starts next judges the return by them:
    2,250 Wh a minute and a half after a reading of 0."""
    path = tmp_path / "energy_data.json"
    r = young(plugin_mod, monkeypatch, path=path)
    play(r, [("poll", 0.0), ("poll", 0.0)], gap=1.0)
    assert r.p._save_energy_data() is True
    play(r, [("poll", 0.0)], gap=600.0)
    assert r.p._save_energy_if_dirty(r.wall.now) is True, "the low reading made it dirty"
    kept = json.loads(path.read_text(encoding="utf-8"))["1"]["reset_undo"]
    assert kept["seen_wh"] == 0.0 and kept["seen_ts"] == r.wall.now
    r2 = restarted(plugin_mod, monkeypatch, r, path)
    today, month, _day = play(r2, [("poll", 2250.0)], gap=90.0)[0]
    assert undone(r2, lines) is True
    assert today == pytest.approx(0.25) and month == pytest.approx(1.75)


def test_a_new_counter_is_told_from_a_glitch_after_a_restart(
        plugin_mod, monkeypatch, lines, tmp_path):
    """With the time lost at the restart the 600 Wh step would be judged on
    two minutes (333 Wh) and the real reset undone."""
    path = tmp_path / "energy_data.json"
    r = young(plugin_mod, monkeypatch, path=path)
    play(r, [("poll", 0.0), ("poll", 4.0), ("poll", 1004.0), ("poll", 1504.0)])
    assert r.p._save_energy_if_dirty(r.wall.now) is True
    r2 = restarted(plugin_mod, monkeypatch, r, path)
    today, month, _day = play(r2, [("poll", 2104.0)])[0]
    assert undone(r2, lines) is False
    assert today == pytest.approx(2.3) and month == pytest.approx(3.8)


# -- which baseline "the old total" is measured against -----------------------

@pytest.mark.parametrize("gap", [1.0, HALF_HOUR])
def test_a_reading_between_the_old_month_and_day_baselines_is_under_the_old_total(
        plugin_mod, monkeypatch, lines, gap):
    """The month began at 500 Wh and the day of the reset at 2,000 Wh. A
    reading of 1,004 Wh is above the first and under the second: the old
    counter never read that on the day of the reset, so it is neither a
    glitch coming back (a second later) nor the end of the watch (half an
    hour later). The record stays, with the reading in it."""
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", 0.0), ("poll", 4.0)])
    today, month, _day = play(r, [("poll", 1004.0)], gap=gap)[0]
    assert today == pytest.approx(1.2) and month == pytest.approx(2.7)
    assert undo_of(r)["day_baseline_wh"] == 2000.0 and undo_of(r)["seen_wh"] == 1004.0
    assert r.p.energy_data["1"]["day_baseline_wh"] == 4.0
    assert _glitch_lines(lines) == []


# -- a climb leaves nothing behind --------------------------------------------

def test_a_climb_drops_the_record_whole_and_a_later_big_step_is_not_undone(
        plugin_mod, monkeypatch, lines):
    r = young(plugin_mod, monkeypatch)
    steps = YOUNG_RESETS["Y2 passes the old baseline the same day"]
    play(r, steps[:3])
    r.p._energy_dirty = False
    play(r, steps[3:4])                                        # 2,104 Wh: the climb
    entry = r.p.energy_data["1"]
    assert "reset_undo" not in entry and "seen" not in json.dumps(entry)
    assert r.p._energy_dirty is True, "the file loses the record soon as well"
    reads = r.wall.reads
    today, month, _day = play(r, [("poll", 52_104.0)], gap=1.0)[0]   # 50 kWh in a second
    assert today == pytest.approx(52.3) and month == pytest.approx(53.8)
    assert entry["day_baseline_wh"] == 4.0 and "reset_undo" not in entry
    assert _glitch_lines(lines) == []
    assert r.wall.reads == reads, "no record, so the clock is not read"


def test_a_device_with_no_undo_record_never_reads_the_clock_or_gains_a_key(
        plugin_mod, monkeypatch, lines):
    """A plain day, midnight, and a low reading that is held and then gone:
    the energy sums read no clock and the entry holds the keys it always
    did."""
    r = young(plugin_mod, monkeypatch)
    reads = r.wall.reads
    for total in (2300.0, 2400.0):
        r.p._calc_energy(1, total)
    assert r.wall.reads == reads, "no clock read in the energy sums"
    r.clock.set(NEXT)
    r.p.total = 2500.0
    r.p._midnight_reset(NEXT)
    reads = r.wall.reads
    for total in (2600.0, 0.0, 2700.0):
        r.p._calc_energy(1, total)
    assert r.wall.reads == reads, "nor after midnight, nor for a held low reading"
    assert set(r.p.energy_data["1"]) == {
        "day_baseline_wh", "day_date", "month_baseline_wh", "month_date", "history",
        "last_today_kwh", "last_month_kwh", "last_kwh_date", "last_total_wh"}


# -- a record damaged by hand -------------------------------------------------

BAD_NUMBERS = ["2000", None, True, float("nan"), float("inf"), -5.0, [2000.0], {"wh": 2000.0}]


def believed(plugin_mod, monkeypatch):
    """Two zeros a second apart, believed as a reset: the shape whose true
    total coming back a minute later is undone when the record is whole."""
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", 0.0), ("poll", 0.0)], gap=1.0)
    return r


@pytest.mark.parametrize("record", ["a text", [1, 2], 7, None, {}, True])
def test_an_undo_record_that_is_not_a_record_is_dropped_and_nothing_is_undone(
        plugin_mod, monkeypatch, lines, record):
    r = believed(plugin_mod, monkeypatch)
    r.p.energy_data["1"]["reset_undo"] = record
    today, month, _day = play(r, [("poll", 2250.0)], gap=60.0)[0]
    entry = r.p.energy_data["1"]
    assert "reset_undo" not in entry and entry["day_baseline_wh"] == 0.0
    assert today == pytest.approx(2.45) and month == pytest.approx(3.95)
    assert _glitch_lines(lines) == []


@pytest.mark.parametrize("bad", BAD_NUMBERS + ["absent"])
def test_an_undo_record_whose_day_baseline_is_not_a_number_is_dropped(
        plugin_mod, monkeypatch, lines, bad):
    r = believed(plugin_mod, monkeypatch)
    if bad == "absent":
        del undo_of(r)["day_baseline_wh"]
    else:
        undo_of(r)["day_baseline_wh"] = bad
    today, month, _day = play(r, [("poll", 2250.0)], gap=60.0)[0]
    entry = r.p.energy_data["1"]
    assert "reset_undo" not in entry and entry["day_baseline_wh"] == 0.0
    assert today == pytest.approx(2.45) and month == pytest.approx(3.95)
    assert _glitch_lines(lines) == []


@pytest.mark.parametrize("bad", BAD_NUMBERS + ["absent"])
def test_a_month_baseline_that_is_not_a_number_falls_back_to_the_day_baseline(
        plugin_mod, monkeypatch, lines, bad):
    """As an absent one always has. Text put back as the month baseline
    raised at the next sum."""
    r = believed(plugin_mod, monkeypatch)
    if bad == "absent":
        del undo_of(r)["month_baseline_wh"]
    else:
        undo_of(r)["month_baseline_wh"] = bad
    today, month, _day = play(r, [("poll", 2250.0)], gap=60.0)[0]
    entry = r.p.energy_data["1"]
    assert entry["day_baseline_wh"] == 2000.0 and entry["month_baseline_wh"] == 2000.0
    assert today == pytest.approx(0.25) and month == pytest.approx(0.25)
    assert len(_glitch_lines(lines)) == 1
    today, month, _day = play(r, [("poll", 2350.0)])[0]
    assert today == pytest.approx(0.35) and month == pytest.approx(0.35)


@pytest.mark.parametrize("rows", ["a text", {"date": DAY}, None, 7])
def test_an_undo_that_turns_the_day_over_a_history_that_is_not_a_list_raises_nothing(
        plugin_mod, monkeypatch, lines, rows):
    """The undo puts the old day back, and the rollover that follows would
    bank its row. A history that is not a list is left as it is and no row
    is banked: the day still turns and the figures still come."""
    r = believed(plugin_mod, monkeypatch)
    r.p.energy_data["1"]["history"] = rows
    r.clock.set(NEXT)
    today, month, day = play(r, [("poll", 2250.0)], gap=60.0)[0]
    entry = r.p.energy_data["1"]
    assert entry["history"] == rows
    assert entry["day_baseline_wh"] == 2250.0 and entry["day_date"] == NEXT
    assert today == 0.0 and month == pytest.approx(1.75) and day == NEXT
    assert len(_glitch_lines(lines)) == 1


# -- each poll path gives its own kind of device's rate -----------------------

def poller(plugin_mod, monkeypatch, type_id):
    """The real poll of a relay or an energy meter, with device 7's counter
    2.2 kWh into its life, really reset and climbed to 1,004 Wh."""
    Clock(monkeypatch, plugin_mod, DAY)
    wall = Wall(monkeypatch, plugin_mod)
    dev  = PollDev(type_id=type_id)
    p    = make_poller(plugin_mod, monkeypatch, [dev])
    p.energy_data["7"] = {"day_baseline_wh": 2000.0, "day_date": DAY,
                          "month_baseline_wh": 500.0, "month_date": MONTH}

    def read(total, after=HALF_HOUR):
        wall.now += after
        if type_id == "shellyEM":
            _meter_answers(p, total)
            p._poll_em(dev)
        else:
            p.reply = {"output": True, "aenergy": {"total": total}}
            p._poll_relay(dev)

    for total in (2200.0, 0.0, 4.0, 1004.0):
        read(total)
    assert p.energy_data["7"]["reset_undo"]["seen_wh"] == 1004.0
    assert dev.states["energyKwhToday"] == pytest.approx(1.2)
    return p, read


@pytest.mark.parametrize("type_id, step, glitch", [
    ("shellyRelay",  10_000.0, False),
    ("shellyRelay",  10_001.0, True),
    ("shellyEM",    300_000.0, False),
    ("shellyEM",    300_001.0, True),
])
def test_each_poll_judges_the_step_by_what_its_kind_of_device_can_draw(
        plugin_mod, monkeypatch, lines, type_id, step, glitch):
    """A relay's poll allows 10 kW and an energy meter's 300 kW: an hour
    after the last reading, 10,000 Wh and 300,000 Wh are climbs and one
    watt-hour more is a glitch coming back."""
    p, read = poller(plugin_mod, monkeypatch, type_id)
    read(1004.0 + step, after=3600.0)
    entry = p.energy_data["7"]
    assert "reset_undo" not in entry
    assert (entry["day_baseline_wh"] == 2000.0) is glitch
    assert (len(_glitch_lines(lines)) == 1) is glitch


# -- a low reading close under the old total (audit of 4.7.2, N1) -------------
#
# The step is measured up from the last low reading, not from nought. A
# glitch whose low readings sit within the allowance of the total that
# comes back (333 Wh for a plug on two minutes) is taken for a climb, on a
# counter of any size, and the guide says so. One reading cannot tell that
# from a counter that really stepped back a little and carried on, where
# taking it for a climb is the right answer.

@pytest.mark.parametrize("low, glitch, today, month", [
    (1900.0, False, 0.5, 2.0),      # back up 300 Wh: could have been drawn, a climb
    (1850.0, True,  0.2, 1.7),      # back up 350 Wh: more than a plug draws, undone
])
def test_low_readings_just_under_the_old_total_are_a_climb_inside_the_allowance(
        plugin_mod, monkeypatch, lines, low, glitch, today, month):
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", low), ("poll", low)], gap=30.0)
    got = play(r, [("poll", 2200.0)], gap=30.0)[0]
    assert got[0] == pytest.approx(today) and got[1] == pytest.approx(month)
    entry = r.p.energy_data["1"]
    assert "reset_undo" not in entry
    assert entry["day_baseline_wh"] == (2000.0 if glitch else low)
    assert len(_glitch_lines(lines)) == (1 if glitch else 0)


def test_a_counter_that_really_stepped_back_a_little_carries_on_from_there(
        plugin_mod, monkeypatch, lines):
    """The mirror image of the case above, and the reason the rule is left
    as it is: the counter drops 300 Wh for good and climbs on. Nothing is
    undone, and the figures are what was reached plus what is drawn since."""
    r = young(plugin_mod, monkeypatch)
    play(r, [("poll", 1900.0), ("poll", 1900.0)], gap=30.0)
    figures = play(r, [("poll", 1950.0), ("poll", 2100.0), ("poll", 2300.0)], gap=600.0)
    assert [f[0] for f in figures] == pytest.approx([0.25, 0.4, 0.6])
    assert [f[1] for f in figures] == pytest.approx([1.75, 1.9, 2.1])
    entry = r.p.energy_data["1"]
    assert "reset_undo" not in entry and entry["day_baseline_wh"] == 1900.0
    assert _glitch_lines(lines) == []


# -- a number too long for a float (audit of 4.7.2, N2) -----------------------

HUGE = 10 ** 400        # math.isfinite raises OverflowError on it


def test_an_integer_too_long_for_a_float_is_not_a_number(plugin_mod):
    assert plugin_mod.stored_energy_number(HUGE) is None
    assert plugin_mod.stored_energy_number(-HUGE) is None
    assert plugin_mod.stored_energy_number(10 ** 300) == 1e300


def test_a_carry_too_long_for_a_float_adds_nothing(plugin_mod):
    assert plugin_mod.energy_carry_wh({"day_carry_wh": HUGE}, "day_carry_wh") == 0.0
    assert plugin_mod.energy_carry_wh({"day_carry_wh": -HUGE}, "day_carry_wh") == 0.0
    assert plugin_mod.energy_carry_wh({"day_carry_wh": 5}, "day_carry_wh") == 5.0


@pytest.mark.parametrize("key, today, month, day_base, glitches", [
    ("day_baseline_wh",   2.45, 3.95, 0.0,    0),    # the record is dropped
    ("month_baseline_wh", 0.25, 0.25, 2000.0, 1),    # falls back to the day's
    ("seen_wh",           0.25, 1.75, 2000.0, 1),    # the whole reading is the step
    ("seen_ts",           0.25, 1.75, 2000.0, 1),    # judged on two minutes
    ("day_carry_wh",      0.25, 1.75, 2000.0, 1),    # a carry that cannot be read adds nothing
    ("month_carry_wh",    0.25, 1.75, 2000.0, 1),
])
def test_an_integer_too_long_for_a_float_in_the_record_raises_nothing(
        plugin_mod, monkeypatch, lines, key, today, month, day_base, glitches):
    """Typed into the energy file by hand. It raised in the guard, and the
    poll that carried the reading then wrote nothing at all for the device."""
    r = believed(plugin_mod, monkeypatch)
    undo_of(r)[key] = HUGE
    got = play(r, [("poll", 2250.0)], gap=60.0)[0]
    assert got[0] == pytest.approx(today) and got[1] == pytest.approx(month)
    entry = r.p.energy_data["1"]
    assert "reset_undo" not in entry and entry["day_baseline_wh"] == day_base
    assert len(_glitch_lines(lines)) == glitches


# -- the same in the device's own entry (v4.7.5) ------------------------------
#
# The entry's numbers are the record's neighbours in the energy file. One that
# cannot be read is treated as one that is not there.

@pytest.mark.parametrize("bad", [HUGE, -HUGE, "text", None, float("nan"), -1.0, True])
@pytest.mark.parametrize("key, today, month", [
    ("day_baseline_wh",   0.0,  1.75),     # today starts from this reading
    ("month_baseline_wh", 0.25, 0.0),      # and so does the month
    ("last_total_wh",     0.25, 1.75),
    ("last_today_kwh",    0.25, 1.75),
    ("last_month_kwh",    0.25, 1.75),
])
def test_an_unreadable_number_in_the_entry_counts_as_absent(
        plugin_mod, monkeypatch, key, bad, today, month):
    r = young(plugin_mod, monkeypatch)
    r.p.energy_data["1"][key] = bad
    got = play(r, [("poll", 2250.0)], gap=60.0)[0]
    assert got[0] == pytest.approx(today) and got[1] == pytest.approx(month)
    entry = r.p.energy_data["1"]
    assert plugin_mod.stored_energy_number(entry[key]) is not None
    assert r.p._energy_dirty


@pytest.mark.parametrize("key", ["last_today_kwh", "last_month_kwh"])
def test_a_held_low_reading_shows_zero_for_an_unreadable_last_figure(
        plugin_mod, monkeypatch, lines, key):
    r = young(plugin_mod, monkeypatch)
    r.p.energy_data["1"][key] = HUGE
    got = r.p._calc_energy(1, 10.0)
    want = (0.0, 1.7) if key == "last_today_kwh" else (0.2, 0.0)
    assert (got[0], got[1]) == want
    assert key not in r.p.energy_data["1"]


@pytest.mark.parametrize("bad", [HUGE, "text"])
def test_an_unreadable_held_first_zero_counts_from_the_reading(
        plugin_mod, monkeypatch, bad):
    r = young(plugin_mod, monkeypatch)
    r.p.energy_data["1"] = {"provisional_wh": bad, "provisional_date": DAY}
    got = r.p._calc_energy(1, 50.0)
    assert (got[0], got[1]) == (0.0, 0.0)
    assert r.p.energy_data["1"]["day_baseline_wh"] == 50.0


@pytest.mark.parametrize("key", ["day_baseline_wh", "month_baseline_wh",
                                 "last_total_wh", "last_today_kwh",
                                 "last_month_kwh"])
def test_the_midnight_reset_rolls_over_past_an_unreadable_number(
        plugin_mod, monkeypatch, lines, key):
    r = young(plugin_mod, monkeypatch)
    r.p.energy_data["1"][key] = HUGE
    play(r, [("midnight", NEXT, 2250.0)])
    entry = r.p.energy_data["1"]
    assert entry["day_date"] == NEXT and entry["day_baseline_wh"] == 2250.0
    assert plugin_mod.stored_energy_number(entry["month_baseline_wh"]) is not None
    assert not [m for _lvl, m in lines if "failed" in m]


@pytest.mark.parametrize("key", ["day_carry_wh", "month_carry_wh"])
def test_an_unreadable_carry_in_the_entry_adds_nothing_to_a_reading(
        plugin_mod, monkeypatch, key):
    """A carry is not dropped from the entry, so only the figures are looked at."""
    r = young(plugin_mod, monkeypatch)
    r.p.energy_data["1"][key] = HUGE
    got = play(r, [("poll", 2250.0)], gap=60.0)[0]
    assert got[0] == pytest.approx(0.25) and got[1] == pytest.approx(1.75)
