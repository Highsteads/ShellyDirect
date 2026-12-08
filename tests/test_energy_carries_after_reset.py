#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_energy_carries_after_reset.py
# Description: Today's and this month's energy carry on after a Shelly's
#              lifetime counter really starts again (v4.7.0). On the second
#              strike of the two-strike rule the baselines move to the new
#              low total, and what the day and the month had reached is kept
#              beside them as day_carry_wh and month_carry_wh, so each figure
#              is carry + (total - baseline). A carry is dropped when its
#              period turns, is banked with the day's history row, and is put
#              back as it was when the "reset" turns out to be a glitch.
#
#              NOT PROVEN ON HARDWARE. Nobody has reset a real Shelly's
#              counter for this. Every reading below is arithmetic made up
#              from the design brief (a counter at 500 kWh that drops to a
#              few Wh), not a recording of a device. These tests show the
#              sums are right, not that a Shelly behaves this way.
#
#              v4.7.1: the undo record is kept at every believed reset
#              and lives one day past its own, so a glitch whose two low
#              readings, or whose return, fall either side of midnight is
#              undone as well, with the old day banked by the ordinary
#              rollover and never the lifetime total shown.
#
#              v4.7.2: the undo record also holds the last reading taken
#              and when (seen_wh, seen_ts), for telling a glitch coming back
#              from a new counter climbing. Those tests are in
#              test_energy_glitch_or_new_counter.py. Here the wall clock is
#              pinned and stands still, so every return is judged on the
#              shortest time the rule allows (RESET_CLIMB_MIN_S).
#
#              Driven through the real _calc_energy, _midnight_reset and
#              _restart_energy_count, with the clock pinned.
# Author:      CliveS & Claude Fable 5.2
# Date:        08-12-2026
# Version:     1.0

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from test_energy_day_figures import Clock, _Dev, make_plugin

DAY   = "2026-12-08"
MONTH = "2026-12"


@pytest.fixture
def lines(plugin_mod, monkeypatch):
    out = []
    monkeypatch.setattr(plugin_mod, "log",
                        lambda msg, level="INFO": out.append((str(level).upper(), str(msg))))
    return out


def _warnings(lines):
    return [m for lvl, m in lines if lvl == "WARNING"]


WALL = 1_800_000_000.0     # where every rig's wall clock starts


class Wall:
    """The plugin's `time` with time() pinned to a settable figure, so the
    time between two readings is the test's and never the real clock's. The
    real module is left alone, and everything else is read from it."""

    def __init__(self, monkeypatch, plugin_mod, now=WALL):
        self.now, self.reads = now, 0
        monkeypatch.setattr(plugin_mod, "time", self)

    def time(self):
        self.reads += 1
        return self.now

    def __getattr__(self, name):
        import time
        return getattr(time, name)


def rig(plugin_mod, monkeypatch, day=DAY, devices=()):
    """A plugin whose device 1 has used 3 kWh today and 43 kWh this month:
    the day began at 500,000 Wh, the month at 460,000 Wh, and the counter
    now reads 503,000 Wh. Its wall clock (p.wall) stands still at WALL."""
    clock = Clock(monkeypatch, plugin_mod, day)
    wall = Wall(monkeypatch, plugin_mod)
    p = make_plugin(plugin_mod, monkeypatch, devices)
    p.wall = wall
    p.energy_data["1"] = {"day_baseline_wh": 500_000.0, "day_date": day,
                          "month_baseline_wh": 460_000.0, "month_date": day[:7]}
    assert p._calc_energy(1, 503_000.0) == (3.0, 43.0)
    return p, clock


def real_reset(p, second=4.0):
    """The counter starts again: one low reading held, a second believed."""
    p._calc_energy(1, 0.0)
    return p._calc_energy(1, second)


# ── the figures carry on ─────────────────────────────────────────────────────

def test_today_and_the_month_carry_on_across_a_confirmed_reset(plugin_mod, monkeypatch, lines):
    p, _clock = rig(plugin_mod, monkeypatch)
    assert p._calc_energy(1, 0.0) == (3.0, 43.0), "strike one: the last good figures"
    assert p._calc_energy(1, 4.0) == (3.0, 43.0), "strike two: carried, not 0 and 0"
    entry = p.energy_data["1"]
    assert entry["day_baseline_wh"] == 4.0 and entry["month_baseline_wh"] == 4.0
    assert entry["day_carry_wh"] == 3000.0 and entry["month_carry_wh"] == 43000.0
    assert entry["last_today_kwh"] == 3.0 and entry["last_month_kwh"] == 43.0
    today, month = p._calc_energy(1, 254.0)
    assert today == pytest.approx(3.25) and month == pytest.approx(43.25)
    assert p._energy_dirty is True, "saved soon, so a crash does not lose the carry"


def test_the_figures_never_step_down_across_the_reset(plugin_mod, monkeypatch, lines):
    """Strike one, strike two, the readings after it, and a late older status
    a little under the new baseline: neither figure ever goes backwards."""
    p, _clock = rig(plugin_mod, monkeypatch)
    seen = [(3.0, 43.0)]
    for total in (0.0, 4.0, 4.0, 3.5, 60.0, 59.0, 1004.0):
        seen.append(tuple(p._calc_energy(1, total)))
    for before, after in zip(seen, seen[1:]):
        assert after[0] >= before[0] and after[1] >= before[1], seen
    assert seen[-1] == pytest.approx((4.0, 44.0))


def test_a_total_under_the_baseline_takes_nothing_from_the_carry(plugin_mod):
    """The figure is the carry plus what the counter ADDED: a total read
    below the baseline adds nothing, it does not eat into the carried use."""
    entry = {"day_baseline_wh": 100.0, "day_carry_wh": 3000.0}
    assert plugin_mod.energy_figure_kwh(entry, "day", 40.0) == 3.0
    assert plugin_mod.energy_figure_kwh(entry, "day", 600.0) == 3.5
    assert plugin_mod.energy_figure_kwh({"month_baseline_wh": 100.0}, "month", 600.0) == 0.5


def test_the_carry_survives_a_restart(plugin_mod, monkeypatch, lines):
    """The energy file is JSON: the carries go out and come back as numbers."""
    p, _clock = rig(plugin_mod, monkeypatch)
    real_reset(p)
    p.energy_data = json.loads(json.dumps(p.energy_data))
    today, month = p._calc_energy(1, 504.0)
    assert today == pytest.approx(3.5) and month == pytest.approx(43.5)


def test_the_second_strike_says_what_happened_in_plain_words(plugin_mod, monkeypatch, lines):
    p, _clock = rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    before = len(_warnings(lines))
    p._calc_energy(1, 4.0)
    said = _warnings(lines)[before:]
    assert len(said) == 1, "one line for the reset, not one a poll"
    line = said[0]
    assert "counter has started again" in line
    assert "carry on from 3.000 kWh and 43.000 kWh" in line
    assert line.isascii()
    for _ in range(5):
        p._calc_energy(1, 10.0)
    assert len(_warnings(lines)) == before + 1


# ── the date beside the figure ───────────────────────────────────────────────

def test_the_energy_date_still_matches_the_figure(plugin_mod, monkeypatch, lines):
    p, _clock = rig(plugin_mod, monkeypatch)
    for total in (0.0, 4.0, 254.0):
        figures = p._calc_energy(1, total)
        assert figures.day == DAY, "the carried figure is today's"
    assert plugin_mod.energy_figure_day(p, 1) == DAY


# ── dropped when the period turns ────────────────────────────────────────────

def test_the_timed_midnight_reset_banks_the_carry_and_drops_the_days(
        plugin_mod, monkeypatch, lines):
    dev = _Dev(dev_id=1)
    p, clock = rig(plugin_mod, monkeypatch, devices=[dev])
    real_reset(p)                                   # baseline 4 Wh, 3 kWh carried
    p.total = 1004.0                                # 1 kWh more by midnight
    clock.set("2026-12-09")
    p._midnight_reset("2026-12-09")
    entry = p.energy_data["1"]
    assert entry["history"] == [{"date": DAY, "kwh": 4.0}], "the day's whole figure"
    assert "day_carry_wh" not in entry, "the carry was yesterday's"
    assert entry["month_carry_wh"] == 43000.0, "the month has not turned"
    assert entry["last_today_kwh"] == 0.0
    assert entry["last_month_kwh"] == pytest.approx(44.0)
    today, month = p._calc_energy(1, 1504.0)
    assert today == pytest.approx(0.5) and month == pytest.approx(44.5)


def test_a_missed_midnight_banks_the_carry_and_drops_the_days(plugin_mod, monkeypatch, lines):
    """The plug was off at midnight, so the next reading rolls the day over
    in place: the row banked for yesterday includes what the reset carried."""
    p, clock = rig(plugin_mod, monkeypatch)
    real_reset(p)
    clock.set("2026-12-09")
    today, month = p._calc_energy(1, 1004.0)
    entry = p.energy_data["1"]
    assert entry["history"] == [{"date": DAY, "kwh": 4.0}]
    assert "day_carry_wh" not in entry and entry["month_carry_wh"] == 43000.0
    assert today == 0.0 and month == pytest.approx(44.0)


def test_the_timed_reset_at_the_months_turn_drops_the_month_carry(
        plugin_mod, monkeypatch, lines):
    dev = _Dev(dev_id=1)
    p, clock = rig(plugin_mod, monkeypatch, day="2026-12-31", devices=[dev])
    real_reset(p)
    p.total = 1004.0
    clock.set("2027-01-01")
    p._midnight_reset("2027-01-01")
    entry = p.energy_data["1"]
    assert entry["history"] == [{"date": "2026-12-31", "kwh": 4.0}]
    assert "day_carry_wh" not in entry and "month_carry_wh" not in entry
    assert entry["last_month_kwh"] == 0.0
    assert p._calc_energy(1, 1504.0) == (0.5, 0.5)


def test_a_missed_midnight_at_the_months_turn_drops_the_month_carry(
        plugin_mod, monkeypatch, lines):
    p, clock = rig(plugin_mod, monkeypatch, day="2026-12-31")
    real_reset(p)
    clock.set("2027-01-01")
    assert p._calc_energy(1, 1004.0) == (0.0, 0.0)
    entry = p.energy_data["1"]
    assert "day_carry_wh" not in entry and "month_carry_wh" not in entry
    assert p._calc_energy(1, 1504.0) == (0.5, 0.5)


def test_a_first_baseline_never_inherits_a_carry(plugin_mod, monkeypatch, lines):
    """An entry with carries and no baselines cannot be made by the plugin
    (a replaced Shelly drops both), but a hand-edited file could hold one:
    a new day's and a new month's baseline start with nothing carried."""
    Clock(monkeypatch, plugin_mod, DAY)
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data["1"] = {"day_carry_wh": 3000.0, "month_carry_wh": 43000.0}
    assert p._calc_energy(1, 1000.0) == (0.0, 0.0)
    assert not set(plugin_mod.ENERGY_CARRY_KEYS) & set(p.energy_data["1"])
    p.energy_data["2"] = {"day_carry_wh": 3000.0, "month_carry_wh": 43000.0}
    p._tick_last = 1.0
    assert p._calc_energy(2, 0.0) == (0.0, 0.0)             # a first 0 is held
    p._tick_last = 2.0
    assert p._calc_energy(2, 300.0) == (0.3, 0.3)           # and agreed with
    assert not set(plugin_mod.ENERGY_CARRY_KEYS) & set(p.energy_data["2"])


# ── figures from another day or month are not carried ────────────────────────

def test_a_reset_after_midnight_carries_nothing_for_today(plugin_mod, monkeypatch, lines):
    """The last figures are yesterday's (the plug was off at midnight, and
    its counter was cleared before it was next read): yesterday's 3 kWh is
    not today's, but the month's 43 kWh still belongs to this month."""
    p, clock = rig(plugin_mod, monkeypatch)
    clock.set("2026-12-09")
    assert p._calc_energy(1, 0.0) == (None, 43.0)
    figures = p._calc_energy(1, 4.0)
    assert figures == (0.0, 43.0) and figures.day == "2026-12-09"
    entry = p.energy_data["1"]
    assert "day_carry_wh" not in entry and entry["month_carry_wh"] == 43000.0
    # v4.7.1: the undo record is kept here too, with yesterday's baseline
    # under yesterday's date (it used to be kept only for a baseline dated
    # today, so a glitch at this hour could not be undone).
    # v4.7.2: with the reading it was believed on, and when.
    assert entry["reset_undo"] == {
        "date": "2026-12-09",
        "day_baseline_wh": 500_000.0, "day_date": DAY,
        "month_baseline_wh": 460_000.0, "month_date": MONTH,
        "day_carry_wh": 0.0, "month_carry_wh": 0.0,
        "seen_wh": 4.0, "seen_ts": WALL}
    today, month = p._calc_energy(1, 504.0)
    assert today == pytest.approx(0.5) and month == pytest.approx(43.5)


def test_a_reset_in_a_new_month_carries_nothing_at_all(plugin_mod, monkeypatch, lines):
    p, clock = rig(plugin_mod, monkeypatch, day="2026-12-31")
    clock.set("2027-01-01")
    assert p._calc_energy(1, 0.0) == (None, None)
    assert p._calc_energy(1, 4.0) == (0.0, 0.0)
    entry = p.energy_data["1"]
    assert "day_carry_wh" not in entry and "month_carry_wh" not in entry


def test_a_file_with_no_figure_date_goes_by_the_baselines_own_dates(
        plugin_mod, monkeypatch, lines):
    """An entry from before last_kwh_date was kept: the same fallback the
    first strike uses decides what the second strike may carry."""
    Clock(monkeypatch, plugin_mod, DAY)
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data["1"] = {"day_baseline_wh": 500_000.0, "day_date": "2026-12-07",
                          "month_baseline_wh": 460_000.0, "month_date": MONTH,
                          "last_today_kwh": 3.0, "last_month_kwh": 43.0}
    assert p._calc_energy(1, 0.0) == (None, 43.0)
    assert p._calc_energy(1, 4.0) == (0.0, 43.0)
    assert "day_carry_wh" not in p.energy_data["1"]


# ── the undo: a "reset" that was a glitch ────────────────────────────────────

def test_a_glitch_with_no_earlier_reset_puts_the_carries_back_to_nothing(
        plugin_mod, monkeypatch, lines):
    """Two phantom zeros commit a reset and carry 3 kWh. The real counter
    then comes back: the old baselines return, and the carry must go, or the
    3 kWh would be counted twice (6.1, not 3.1)."""
    p, _clock = rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    assert p._calc_energy(1, 0.0) == (3.0, 43.0)
    undo = p.energy_data["1"]["reset_undo"]
    assert undo["day_carry_wh"] == 0.0 and undo["month_carry_wh"] == 0.0
    today, month = p._calc_energy(1, 503_100.0)
    assert today == pytest.approx(3.1) and month == pytest.approx(43.1)
    entry = p.energy_data["1"]
    assert entry["day_baseline_wh"] == 500_000.0 and entry["month_baseline_wh"] == 460_000.0
    assert "day_carry_wh" not in entry and "month_carry_wh" not in entry
    assert "reset_undo" not in entry


def test_a_glitch_after_a_real_reset_the_same_day_brings_the_first_carries_back(
        plugin_mod, monkeypatch, lines):
    """A real reset in the morning (3 kWh carried, new baseline 200 Wh), a
    further 1 kWh used, then a glitch in the afternoon that commits a second
    "reset". When the counter comes back the morning's baseline AND the
    morning's carries return: 3 + (1300 - 200) / 1000 = 4.1 kWh."""
    p, _clock = rig(plugin_mod, monkeypatch)
    assert real_reset(p, second=200.0) == (3.0, 43.0)
    today, month = p._calc_energy(1, 1200.0)
    assert today == pytest.approx(4.0) and month == pytest.approx(44.0)
    p._calc_energy(1, 0.0)                                  # the glitch, strike one
    today, month = p._calc_energy(1, 0.0)                   # and strike two
    assert today == pytest.approx(4.0) and month == pytest.approx(44.0)
    entry = p.energy_data["1"]
    assert entry["day_carry_wh"] == pytest.approx(4000.0)
    assert entry["reset_undo"]["day_baseline_wh"] == 200.0
    assert entry["reset_undo"]["day_carry_wh"] == 3000.0
    assert entry["reset_undo"]["month_carry_wh"] == 43000.0
    today, month = p._calc_energy(1, 1300.0)                # the real counter again
    assert today == pytest.approx(4.1) and month == pytest.approx(44.1)
    entry = p.energy_data["1"]
    assert entry["day_baseline_wh"] == 200.0
    assert entry["day_carry_wh"] == 3000.0 and entry["month_carry_wh"] == 43000.0
    assert "reset_undo" not in entry


def test_an_undo_record_written_before_carries_existed_restores_none(
        plugin_mod, monkeypatch, lines):
    """A reset committed under 4.6.3 and undone after the update: its undo
    record has no carry keys, and absent means nothing was carried."""
    Clock(monkeypatch, plugin_mod, DAY)
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data["1"] = {
        "day_baseline_wh": 0.0, "day_date": DAY,
        "month_baseline_wh": 0.0, "month_date": MONTH,
        "last_today_kwh": 0.0, "last_month_kwh": 0.0, "last_kwh_date": DAY,
        "last_total_wh": 0.0,
        "reset_undo": {"date": DAY, "day_baseline_wh": 500_000.0,
                       "month_baseline_wh": 460_000.0}}
    today, month = p._calc_energy(1, 503_100.0)
    assert today == pytest.approx(3.1) and month == pytest.approx(43.1)
    assert not set(plugin_mod.ENERGY_CARRY_KEYS) & set(p.energy_data["1"])


def test_an_undo_record_lives_one_day_past_its_own_and_no_longer(
        plugin_mod, monkeypatch, lines):
    """v4.7.1: the record of a reset believed on the 8th is still there on
    the 9th (a glitch can straddle midnight) and is dropped by the first
    reading on the 10th. It used to go at the first reading on the 9th."""
    p, clock = rig(plugin_mod, monkeypatch)
    real_reset(p)
    assert p.energy_data["1"]["reset_undo"]["date"] == DAY
    clock.set("2026-12-09")
    p._calc_energy(1, 1004.0)
    assert p.energy_data["1"]["reset_undo"]["date"] == DAY, "kept, and not used"
    clock.set("2026-12-10")
    p._calc_energy(1, 2004.0)
    assert "reset_undo" not in p.energy_data["1"]
    assert plugin_mod.RESET_UNDO_EXTRA_DAYS == 1


def test_a_real_reset_is_not_undone_by_the_new_counter_passing_the_old_baseline_days_later(
        plugin_mod, monkeypatch, lines):
    """What the expiry is for. The new counter climbs past the old 500 kWh
    baseline two days after the reset: by then the record is gone, so the
    reading is an ordinary one and the old baselines stay gone."""
    p, clock = rig(plugin_mod, monkeypatch)
    real_reset(p)
    clock.set("2026-12-09")
    p._calc_energy(1, 1004.0)
    clock.set("2026-12-10")
    assert p._calc_energy(1, 2004.0) == (0.0, pytest.approx(45.0))
    today, month = p._calc_energy(1, 600_004.0)
    assert today == pytest.approx(598.0) and month == pytest.approx(643.0), \
        "the new counter's own sums: nothing was put back"
    entry = p.energy_data["1"]
    assert entry["day_baseline_wh"] == 2004.0 and entry["month_baseline_wh"] == 4.0
    assert entry["month_carry_wh"] == 43000.0
    assert not any("glitch" in w for w in _warnings(lines))


@pytest.mark.parametrize("stamp", ["2026-12-10", "2026-12-06", "not a date", "", None, 20261208])
def test_an_undo_record_with_a_date_it_cannot_use_is_dropped(
        plugin_mod, monkeypatch, lines, stamp):
    """A record dated ahead of today (the clock stepped back), more than a
    day old, or with no readable date is never used: it goes at the next
    reading, and the reading is taken as it stands."""
    p, _clock = rig(plugin_mod, monkeypatch)
    real_reset(p)
    p.energy_data["1"]["reset_undo"]["date"] = stamp
    p.energy_data["1"]["history"] = [{"date": "2026-12-07", "kwh": 2.0}]
    today, month = p._calc_energy(1, 600_004.0)
    assert today == pytest.approx(603.0) and month == pytest.approx(643.0)
    entry = p.energy_data["1"]
    assert "reset_undo" not in entry and entry["day_baseline_wh"] == 4.0
    assert entry["history"] == [{"date": "2026-12-07", "kwh": 2.0}]


# ── a glitch either side of midnight (v4.7.1) ────────────────────────────────
#
# The counter stands at 503,000 Wh on the 8th: 3 kWh today, 43 kWh this
# month. It then reads 0 twice (a glitch, believed as a reset on the second
# reading) and comes back at 503,100 Wh on the 9th. Whichever side of
# midnight each low reading falls, the end is the one a plug that simply
# missed midnight would reach: the 8th banked as 3.1 kWh (the old day's own
# figure, with the little used before the true total came back), today
# starting from the returned reading, the month 43.1 kWh. Never 503 kWh.

NEXT = "2026-12-09"


def glitch_rig(plugin_mod, monkeypatch, day=DAY):
    dev = _Dev(dev_id=1)
    p, clock = rig(plugin_mod, monkeypatch, day=day, devices=[dev])
    p.energy_data["1"]["history"] = [{"date": "2026-12-07", "kwh": 2.0}]
    return p, clock, dev


def after_the_glitch(plugin_mod, p, figures, day=NEXT, month_kwh=43.1, old_day=DAY):
    """The settled end of every straddling glitch."""
    today, month = figures
    assert today == 0.0, "today starts from the returned reading, not at yesterday's use"
    assert month == pytest.approx(month_kwh)
    assert figures.day == day and plugin_mod.energy_figure_day(p, 1) == day
    entry = p.energy_data["1"]
    assert entry["history"] == [{"date": "2026-12-07", "kwh": 2.0},
                                {"date": old_day, "kwh": 3.1}], "one row for the old day"
    assert entry["day_baseline_wh"] == 503_100.0 and entry["day_date"] == day
    assert entry["month_date"] == day[:7]
    assert "reset_undo" not in entry and "pending_reset_wh" not in entry
    assert not set(plugin_mod.ENERGY_CARRY_KEYS) & set(entry)
    assert p._energy_dirty is True
    today, month = p._calc_energy(1, 503_600.0)
    assert today == pytest.approx(0.5) and month == pytest.approx(month_kwh + 0.5)


def test_a_glitch_with_one_low_reading_each_side_of_midnight_is_undone(
        plugin_mod, monkeypatch, lines):
    """The audit's case (N1). Strike one at 23:59. The midnight reset reads
    the same 0 and leaves it for the next poll. Strike two after 00:00 is
    believed, and 4.7.0 kept no undo record for it because the old baseline
    was dated yesterday: the true total then showed as 503.1 kWh today and
    546.1 kWh this month."""
    p, clock, dev = glitch_rig(plugin_mod, monkeypatch)
    assert p._calc_energy(1, 0.0) == (3.0, 43.0)             # strike one, 23:59
    clock.set(NEXT)
    p.total = 0.0
    p._midnight_reset(NEXT)                                  # reads 0: not trusted
    assert p.energy_data["1"]["day_date"] == DAY and dev.written == []
    figures = p._calc_energy(1, 0.0)                         # strike two, 00:01
    assert figures == (0.0, 43.0) and figures.day == NEXT
    assert p.energy_data["1"]["reset_undo"] == {
        "date": NEXT,
        "day_baseline_wh": 500_000.0, "day_date": DAY,
        "month_baseline_wh": 460_000.0, "month_date": MONTH,
        "day_carry_wh": 0.0, "month_carry_wh": 0.0,
        "seen_wh": 0.0, "seen_ts": WALL}
    figures = p._calc_energy(1, 503_100.0)                   # the real counter again
    after_the_glitch(plugin_mod, p, figures)
    assert p.energy_data["1"]["month_baseline_wh"] == 460_000.0
    assert sum("was a glitch" in w for w in _warnings(lines)) == 1


def test_a_glitch_believed_before_midnight_and_gone_after_it_is_undone(
        plugin_mod, monkeypatch, lines):
    """Both low readings before midnight, and the 0 still there when the
    midnight reset reads the plug: the reset banks the 8th at the 3 kWh it
    had reached and starts the 9th from 0 Wh. With the record gone at
    midnight (4.7.0) the true total then showed as 503.1 kWh today. The
    record now lives one more day: the row banked on the glitch's baseline
    is replaced, not doubled."""
    p, clock, dev = glitch_rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    assert p._calc_energy(1, 0.0) == (3.0, 43.0)             # believed at 23:59
    clock.set(NEXT)
    p.total = 0.0
    p._midnight_reset(NEXT)
    entry = p.energy_data["1"]
    assert entry["history"][-1] == {"date": DAY, "kwh": 3.0}
    assert entry["day_baseline_wh"] == 0.0 and entry["day_date"] == NEXT
    assert p._calc_energy(1, 0.0) == (0.0, 43.0)             # still 0 at 00:01
    figures = p._calc_energy(1, 503_100.0)
    after_the_glitch(plugin_mod, p, figures)
    assert p.energy_data["1"]["month_baseline_wh"] == 460_000.0


def test_a_glitch_believed_before_midnight_with_the_true_total_back_at_midnight_is_undone(
        plugin_mod, monkeypatch, lines):
    """Both low readings before midnight, and the midnight reset reads the
    true total. It banks the 8th from the glitch's baseline of 0 Wh (506 kWh,
    the lifetime total) and the month reads the same. The next poll finds the
    record, takes that row out and banks the 8th afresh."""
    p, clock, dev = glitch_rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    p._calc_energy(1, 0.0)
    clock.set(NEXT)
    p.total = 503_050.0
    p._midnight_reset(NEXT)
    assert p.energy_data["1"]["history"][-1]["kwh"] == pytest.approx(506.05), \
        "the fault as it stands until the next poll"
    figures = p._calc_energy(1, 503_100.0)
    after_the_glitch(plugin_mod, p, figures)


def test_a_glitch_believed_before_midnight_and_gone_at_the_first_poll_after_is_undone(
        plugin_mod, monkeypatch, lines):
    """The same with no midnight reset in between (the poll comes first):
    nothing was banked yet, and the one rollover banks the 8th once."""
    p, clock, _dev = glitch_rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    p._calc_energy(1, 0.0)
    clock.set(NEXT)
    after_the_glitch(plugin_mod, p, p._calc_energy(1, 503_100.0))


def test_a_glitch_either_side_of_the_months_turn_starts_the_new_month_from_nothing(
        plugin_mod, monkeypatch, lines):
    """Strike one on the 31st, strike two on the 1st. The old month baseline
    goes back under the OLD month, so the rollover starts January's from the
    returned reading. Put back under January it would show December's
    43.1 kWh as January's."""
    p, clock, _dev = glitch_rig(plugin_mod, monkeypatch, day="2026-12-31")
    assert p._calc_energy(1, 0.0) == (3.0, 43.0)
    clock.set("2027-01-01")
    assert p._calc_energy(1, 0.0) == (0.0, 0.0), "nothing of December's is carried"
    undo = p.energy_data["1"]["reset_undo"]
    assert undo["day_date"] == "2026-12-31" and undo["month_date"] == "2026-12"
    figures = p._calc_energy(1, 503_100.0)
    after_the_glitch(plugin_mod, p, figures, day="2027-01-01", month_kwh=0.0,
                     old_day="2026-12-31")
    assert p.energy_data["1"]["month_baseline_wh"] == 503_100.0


def test_a_glitch_believed_on_the_31st_and_gone_on_the_1st_starts_the_new_month_from_nothing(
        plugin_mod, monkeypatch, lines):
    p, clock, _dev = glitch_rig(plugin_mod, monkeypatch, day="2026-12-31")
    p._calc_energy(1, 0.0)
    p._calc_energy(1, 0.0)
    clock.set("2027-01-01")
    p.total = 0.0
    p._midnight_reset("2027-01-01")
    figures = p._calc_energy(1, 503_100.0)
    after_the_glitch(plugin_mod, p, figures, day="2027-01-01", month_kwh=0.0,
                     old_day="2026-12-31")


def test_an_undo_record_from_4_7_0_is_read_by_the_date_it_was_kept_on(
        plugin_mod, monkeypatch, lines):
    """4.7.0 kept a record only when the old baseline was dated the day of
    the reset, and wrote no dates into it. Such a record met the day after
    the update is read as dated its own day, so the same rollover follows."""
    p, clock, _dev = glitch_rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    p._calc_energy(1, 0.0)
    undo = p.energy_data["1"]["reset_undo"]
    del undo["day_date"], undo["month_date"]
    clock.set(NEXT)
    p.total = 0.0
    p._midnight_reset(NEXT)
    after_the_glitch(plugin_mod, p, p._calc_energy(1, 503_100.0))


def test_a_same_day_undo_leaves_the_history_alone(plugin_mod, monkeypatch, lines):
    """Nothing was banked since a reset believed and undone the same day, so
    no row goes, and the old baseline keeps today's date: 3.1 kWh today."""
    p, _clock, _dev = glitch_rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    p._calc_energy(1, 0.0)
    today, month = p._calc_energy(1, 503_100.0)
    assert today == pytest.approx(3.1) and month == pytest.approx(43.1)
    assert p.energy_data["1"]["history"] == [{"date": "2026-12-07", "kwh": 2.0}]
    assert p.energy_data["1"]["day_date"] == DAY


@pytest.mark.parametrize("rows", ["a text", {"date": DAY}, None])
def test_an_undo_with_a_history_that_is_not_a_list_leaves_it_as_it_is(
        plugin_mod, monkeypatch, lines, rows):
    p, _clock, _dev = glitch_rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    p._calc_energy(1, 0.0)
    p.energy_data["1"]["history"] = rows
    today, _month = p._calc_energy(1, 503_100.0)
    assert today == pytest.approx(3.1)
    assert p.energy_data["1"]["history"] == rows


def test_an_undo_whose_old_day_cannot_be_read_takes_no_row_out(
        plugin_mod, monkeypatch, lines):
    """A damaged record with no usable old date: every row would compare as
    "that day or later" against an empty date, so none is touched."""
    p, _clock, _dev = glitch_rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    p._calc_energy(1, 0.0)
    p.energy_data["1"]["reset_undo"]["day_date"] = ""
    p._calc_energy(1, 503_100.0)
    assert {"date": "2026-12-07", "kwh": 2.0} in p.energy_data["1"]["history"]


# ── a real reset either side of midnight (v4.7.1 pins it) ────────────────────

def test_a_real_reset_either_side_of_midnight_reads_today_nothing_and_the_month_carried(
        plugin_mod, monkeypatch, lines):
    """The counter really starts again at 23:59. The midnight reset does not
    trust the low reading, and the second strike comes after 00:00: today
    is 0 (yesterday's 3 kWh is not today's) and the month carries its
    43 kWh. The record now kept is never used, because the new counter does
    not reach the old 500 kWh baseline, and it goes two days on."""
    p, clock, dev = glitch_rig(plugin_mod, monkeypatch)
    assert p._calc_energy(1, 0.0) == (3.0, 43.0)             # strike one, 23:59
    clock.set(NEXT)
    p.total = 2.0
    p._midnight_reset(NEXT)
    assert dev.written == []
    figures = p._calc_energy(1, 4.0)                         # strike two, 00:01
    assert figures == (0.0, 43.0) and figures.day == NEXT
    entry = p.energy_data["1"]
    assert "day_carry_wh" not in entry and entry["month_carry_wh"] == 43000.0
    assert entry["day_baseline_wh"] == 4.0 and entry["day_date"] == NEXT
    for total, today_kwh in ((504.0, 0.5), (1504.0, 1.5), (2504.0, 2.5)):
        today, month = p._calc_energy(1, total)
        assert today == pytest.approx(today_kwh) and month == pytest.approx(43.0 + today_kwh)
    assert not any("glitch" in w for w in _warnings(lines))
    assert p.energy_data["1"]["reset_undo"]["day_date"] == DAY
    clock.set("2026-12-10")
    p.total = 3004.0
    p._midnight_reset("2026-12-10")
    assert p.energy_data["1"]["history"][-1] == {"date": NEXT, "kwh": 3.0}
    assert p._calc_energy(1, 3504.0) == (0.5, pytest.approx(46.5))
    clock.set("2026-12-11")
    p._calc_energy(1, 4004.0)
    assert "reset_undo" not in p.energy_data["1"]


# ── a second real reset the same day ─────────────────────────────────────────

def test_a_second_real_reset_the_same_day_does_not_add_the_carry_twice(
        plugin_mod, monkeypatch, lines):
    """After the first reset today reads 3 kWh carried plus 1 kWh new. The
    second reset carries the 4 kWh then shown: it SETS the carry to the
    figure, which already holds the first carry. Added instead, it would
    read 7 kWh."""
    p, _clock = rig(plugin_mod, monkeypatch)
    real_reset(p, second=200.0)
    p._calc_energy(1, 1200.0)                               # 4.0 and 44.0
    today, month = p._calc_energy(1, 0.0)                   # strike one
    assert today == pytest.approx(4.0) and month == pytest.approx(44.0)
    today, month = p._calc_energy(1, 5.0)                   # strike two
    assert today == pytest.approx(4.0) and month == pytest.approx(44.0)
    entry = p.energy_data["1"]
    assert entry["day_carry_wh"] == pytest.approx(4000.0)
    assert entry["month_carry_wh"] == pytest.approx(44000.0)
    today, month = p._calc_energy(1, 55.0)
    assert today == pytest.approx(4.05) and month == pytest.approx(44.05)


# ── old files, and damaged ones ──────────────────────────────────────────────

def test_a_file_from_before_carries_reads_exactly_as_it_did(plugin_mod, monkeypatch, lines):
    """An entry as 4.6.3 wrote it has no carry keys: the figures are the old
    sums, and nothing is added to the entry until a reset happens."""
    Clock(monkeypatch, plugin_mod, DAY)
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data["1"] = {
        "day_baseline_wh": 500_000.0, "day_date": DAY,
        "month_baseline_wh": 460_000.0, "month_date": MONTH,
        "last_today_kwh": 2.9, "last_month_kwh": 42.9, "last_kwh_date": DAY,
        "last_total_wh": 502_900.0, "history": [{"date": "2026-12-07", "kwh": 2.0}]}
    assert p._calc_energy(1, 503_000.0) == (3.0, 43.0)
    assert not set(plugin_mod.ENERGY_CARRY_KEYS) & set(p.energy_data["1"])
    assert plugin_mod.energy_carry_wh(p.energy_data["1"], "day_carry_wh") == 0.0


@pytest.mark.parametrize("bad", ["3000", "abc", float("nan"), float("inf"), -5.0, True,
                                 None, [3000.0], {"wh": 3000.0}])
def test_a_carry_that_is_not_a_finite_number_counts_as_nothing(
        plugin_mod, monkeypatch, lines, bad):
    """A damaged or hand-edited file: text, NaN, infinity, a negative, a bool
    or a list where a carry should be adds nothing to either figure, to the
    banked row, or to what an undo puts back."""
    assert plugin_mod.energy_carry_wh({"day_carry_wh": bad}, "day_carry_wh") == 0.0
    p, clock = rig(plugin_mod, monkeypatch)
    p.energy_data["1"]["day_carry_wh"] = bad
    p.energy_data["1"]["month_carry_wh"] = bad
    assert p._calc_energy(1, 503_500.0) == (3.5, 43.5)
    clock.set("2026-12-09")
    p._calc_energy(1, 504_000.0)
    assert p.energy_data["1"]["history"] == [{"date": DAY, "kwh": 4.0}]


@pytest.mark.parametrize("bad", ["3000", float("nan"), float("inf"), -5.0, True])
def test_a_bad_carry_in_the_undo_record_is_put_back_as_nothing(
        plugin_mod, monkeypatch, lines, bad):
    p, _clock = rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    p._calc_energy(1, 0.0)
    p.energy_data["1"]["reset_undo"]["day_carry_wh"] = bad
    p.energy_data["1"]["reset_undo"]["month_carry_wh"] = bad
    today, month = p._calc_energy(1, 503_100.0)
    assert today == pytest.approx(3.1) and month == pytest.approx(43.1)
    assert not set(plugin_mod.ENERGY_CARRY_KEYS) & set(p.energy_data["1"])


@pytest.mark.parametrize("bad", ["3.0", float("nan"), float("inf"), -1.0, None])
def test_a_last_figure_that_is_not_a_number_is_not_carried(
        plugin_mod, monkeypatch, lines, bad):
    p, _clock = rig(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    p.energy_data["1"]["last_today_kwh"] = bad
    today, month = p._calc_energy(1, 4.0)
    assert today == 0.0 and month == 43.0
    assert "day_carry_wh" not in p.energy_data["1"]


def test_a_carry_of_nothing_is_not_stored(plugin_mod, monkeypatch, lines):
    """A reset before anything was used today leaves the entry as 4.6.3
    would: no key holding 0."""
    Clock(monkeypatch, plugin_mod, DAY)
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(1, 500_000.0)
    p._calc_energy(1, 0.0)
    assert p._calc_energy(1, 4.0) == (0.0, 0.0)
    assert not set(plugin_mod.ENERGY_CARRY_KEYS) & set(p.energy_data["1"])


# ── a replaced Shelly ────────────────────────────────────────────────────────

def test_a_replaced_shelly_drops_the_carries_with_the_baselines(plugin_mod, monkeypatch, lines):
    p, _clock = rig(plugin_mod, monkeypatch)
    real_reset(p)
    p.energy_data["1"]["history"] = [{"date": "2026-12-07", "kwh": 2.0}]
    dev = _Dev(dev_id=1)
    assert p._restart_energy_count(dev) is True
    entry = p.energy_data["1"]
    for gone in ("day_baseline_wh", "month_baseline_wh", "reset_undo",
                 "day_carry_wh", "month_carry_wh"):
        assert gone not in entry
    assert entry["history"] == [{"date": "2026-12-07", "kwh": 2.0}]
    assert p._calc_energy(1, 20.0) == (0.0, 0.0), "counted afresh from the new Shelly"
    assert p._calc_energy(1, 520.0) == (0.5, 0.5)


# ── the source: every reader of a baseline goes through the one sum ──────────

def test_no_figure_is_worked_out_from_a_baseline_without_its_carry():
    """Every subtraction from a baseline lives in energy_figure_kwh. A new
    line that takes `total - ...baseline_wh...` anywhere else would show a
    figure without the carry."""
    src = (Path(__file__).resolve().parent.parent / "ShellyDirect.indigoPlugin"
           / "Contents" / "Server Plugin" / "plugin.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    offenders = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or fn.name == "energy_figure_kwh":
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
                right = ast.get_source_segment(src, node.right) or ""
                if "baseline" in right or right == "base":
                    offenders.append((fn.name, node.lineno))
    assert offenders == []
