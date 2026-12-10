#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_energy_day_figures.py
# Description: The day and month energy figures: midnight banking (the stale
#              cap, no empty or doubled rows), the energy file (kept aside when
#              unreadable, saved during the day), unknown readings, a phantom
#              first 0, a held low reading after midnight, small steps back from
#              two threads, the midnight write of 0, a clock that steps back,
#              and the two UK clock-change nights. Every test pins the clock.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import json
import math
import os
import threading
from datetime import date

import pytest


# ── a real Plugin, with only what the energy code touches ───────────────────

class _Logger:
    def __init__(self):
        self.debug_lines = []

    def debug(self, msg, *a, **k):
        self.debug_lines.append(str(msg))

    def info(self, *a, **k):
        pass

    def warning(self, *a, **k):
        pass

    def error(self, *a, **k):
        pass


class _Dev:
    def __init__(self, dev_id=7, name="Test Plug", ip="192.168.1.5", online=True,
                 type_id="shellyRelay"):
        self.id, self.name, self.deviceTypeId = dev_id, name, type_id
        self.pluginProps = {"ip_address": ip, "has_pm": True, "channel_id": "0"}
        self.states      = {"deviceOnline": online}
        self.enabled     = True
        self.written     = []

    def updateStatesOnServer(self, kv, **_k):
        # **_k: the midnight write passes clearErrorState=False, as Indigo's
        # own call accepts.
        self.written.append([dict(x) for x in kv])


class _Resp:
    status_code = 200

    def __init__(self, total, on_read=None):
        self._total, self._on_read = total, on_read

    def json(self):
        if self._on_read:
            self._on_read()
        return {"aenergy": {"total": self._total}}


class Clock:
    """Pins plugin._today() to a settable date."""

    def __init__(self, monkeypatch, plugin_mod, iso):
        self.day = date.fromisoformat(iso)
        monkeypatch.setattr(plugin_mod, "_today", lambda: self.day)

    def set(self, iso):
        self.day = date.fromisoformat(iso)


@pytest.fixture
def lines(plugin_mod, monkeypatch):
    out = []
    monkeypatch.setattr(plugin_mod, "log",
                        lambda msg, level="INFO": out.append((str(level).upper(), str(msg))))
    return out


def make_plugin(plugin_mod, monkeypatch, devices=(), total=None, path=None):
    p = object.__new__(plugin_mod.Plugin)
    p.logger              = _Logger()
    p.log_activity        = False
    p.energy_data         = {}
    p._energy_lock        = threading.RLock()
    p._energy_save_lock   = threading.Lock()
    p._energy_dirty       = False
    p._energy_saved_at    = 0.0
    p._energy_save_blocked = False
    p._energy_save_failing = False
    p._clock_back_warned  = None
    p._stopping           = False
    p.pluginPrefs         = {}
    p.last_date           = ""
    p.total               = total
    p.on_read             = None
    p.saves               = 0
    p._target_ip = lambda dev: dev.pluginProps["ip_address"]
    p._rget      = lambda url, *a, **k: _Resp(p.total, p.on_read)
    if path is not None:
        p._energy_data_path = lambda: str(path)
    else:
        def _count_save():
            p.saves += 1
            p._energy_dirty = False
            return True
        p._save_energy_data = _count_save
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter",
                        lambda *a, **k: list(devices), raising=False)
    return p


def _warnings(lines):
    return [m for lvl, m in lines if lvl == "WARNING"]


def _errors(lines):
    return [m for lvl, m in lines if lvl == "ERROR"]


# ── 1. midnight applies the stale cap (findings 41, 108) ────────────────────

@pytest.mark.parametrize("days_old, banked", [(1, True), (2, True), (3, False), (9, False)])
def test_midnight_banks_only_a_plausible_gap(plugin_mod, monkeypatch, lines, days_old, banked):
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=150_000.0)
    stored = date.fromordinal(date(2026, 12, 10).toordinal() - days_old).isoformat()
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": stored,
                          "month_baseline_wh": 90_000.0, "month_date": "2026-12"}
    p._midnight_reset("2026-12-10")
    entry = p.energy_data["7"]
    assert entry["day_baseline_wh"] == 150_000.0, "re-baselined either way"
    assert entry["day_date"] == "2026-12-10"
    if banked:
        assert entry["history"] == [{"date": stored, "kwh": 50.0}]
        assert _warnings(lines) == []
    else:
        assert entry.get("history", []) == [], "a long gap is not one day's use"
        assert len(_warnings(lines)) == 1 and "Test Plug" in _warnings(lines)[0]


def test_several_stale_devices_give_one_warning(plugin_mod, monkeypatch, lines):
    devs = [_Dev(1, "Plug A"), _Dev(2, "Plug B"), _Dev(3, "Plug C")]
    p = make_plugin(plugin_mod, monkeypatch, devs, total=50_000.0)
    for d in devs:
        p.energy_data[str(d.id)] = {"day_baseline_wh": 10_000.0, "day_date": "2026-11-01"}
    p._midnight_reset("2026-12-10")
    warns = _warnings(lines)
    assert len(warns) == 1
    assert "Plug A, Plug B and Plug C" in warns[0]


# ── 2. no empty-dated row, no second row dated today (findings 114, 136) ─────

def test_midnight_never_writes_an_empty_dated_row(plugin_mod, monkeypatch, lines):
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=150_000.0)
    p._midnight_reset("2026-12-10")                       # no entry at all
    assert p.energy_data["7"].get("history", []) == []
    assert p.energy_data["7"]["day_baseline_wh"] == 150_000.0

    p.energy_data["7"] = {"day_baseline_wh": 100_000.0}   # a baseline with no date
    p._midnight_reset("2026-12-11")
    assert p.energy_data["7"].get("history", []) == []


def test_midnight_zero_with_no_baseline_is_left_for_the_poll(plugin_mod, monkeypatch, lines):
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=0.0)
    p._midnight_reset("2026-12-10")
    assert "day_baseline_wh" not in p.energy_data.get("7", {})
    assert dev.written == []


def test_a_poll_that_rolls_the_day_during_the_read_is_not_banked_again(
        plugin_mod, monkeypatch, lines):
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=120_000.0)
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-09",
                          "month_baseline_wh": 90_000.0, "month_date": "2026-12"}

    def _poll_rolls_over():
        # Another thread's poll banks yesterday and moves the baseline while
        # the midnight read is in flight.
        e = p.energy_data["7"]
        e["history"] = [{"date": "2026-12-09", "kwh": 20.0}]
        e["day_baseline_wh"], e["day_date"] = 120_000.0, "2026-12-10"
    p.on_read = _poll_rolls_over
    p._midnight_reset("2026-12-10")
    assert p.energy_data["7"]["history"] == [{"date": "2026-12-09", "kwh": 20.0}]
    assert "last_kwh_date" not in p.energy_data["7"], "the poll's entry is left alone"
    assert dev.written == [], "nothing written over the poll's own figure"


# ── 3. the energy file (findings 21, 138) ──────────────────────────────────

@pytest.mark.parametrize("content", ["{not json", "[1, 2, 3]", '"text"'])
def test_an_unreadable_file_is_kept_aside_and_said_once(
        plugin_mod, monkeypatch, lines, tmp_path, content):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    path = tmp_path / "energy_data.json"
    path.write_text(content, encoding="utf-8")
    p = make_plugin(plugin_mod, monkeypatch, path=path)
    p._load_energy_data()
    assert p.energy_data == {}
    aside = tmp_path / "energy_data.json.corrupt-2026-12-07"
    assert aside.read_text(encoding="utf-8") == content, "kept, byte for byte"
    assert len(_errors(lines)) == 1 and "energy_data.json.corrupt-2026-12-07" in _errors(lines)[0]
    p.energy_data["1"] = {"day_baseline_wh": 5.0}
    assert p._save_energy_data() is True
    assert json.loads(path.read_text(encoding="utf-8")) == {"1": {"day_baseline_wh": 5.0}}
    assert aside.read_text(encoding="utf-8") == content


def test_a_second_unreadable_file_the_same_day_does_not_replace_the_first(
        plugin_mod, monkeypatch, lines, tmp_path):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    first = tmp_path / "energy_data.json.corrupt-2026-12-07"
    first.write_text("first", encoding="utf-8")
    path = tmp_path / "energy_data.json"
    path.write_text("second", encoding="utf-8")
    make_plugin(plugin_mod, monkeypatch, path=path)._load_energy_data()
    assert first.read_text(encoding="utf-8") == "first"
    assert (tmp_path / "energy_data.json.corrupt-2026-12-07-2").read_text(
        encoding="utf-8") == "second"


def test_a_file_that_cannot_be_kept_aside_is_never_saved_over(
        plugin_mod, monkeypatch, lines, tmp_path):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    path = tmp_path / "energy_data.json"
    path.write_text("{broken", encoding="utf-8")

    real_replace = plugin_mod.os.replace

    def _no_rename(src, dst):
        raise OSError(13, "Permission denied")
    monkeypatch.setattr(plugin_mod.os, "replace", _no_rename)
    p = make_plugin(plugin_mod, monkeypatch, path=path)
    p._load_energy_data()
    assert len(_errors(lines)) == 1
    monkeypatch.setattr(plugin_mod.os, "replace", real_replace)   # saves could work now
    p.energy_data["1"] = {"day_baseline_wh": 5.0}
    assert p._save_energy_data() is False
    assert path.read_text(encoding="utf-8") == "{broken"


def test_a_good_file_loads_as_before(plugin_mod, monkeypatch, lines, tmp_path):
    path = tmp_path / "energy_data.json"
    data = {"__meta__": {"last_date": "2026-12-06"},
            "1": {"day_baseline_wh": 5.0, "day_date": "2026-12-06"}}
    path.write_text(json.dumps(data), encoding="utf-8")
    p = make_plugin(plugin_mod, monkeypatch, path=path)
    p._load_energy_data()
    assert p.energy_data == data and p.last_date == "2026-12-06"
    assert lines == []
    assert sorted(x.name for x in tmp_path.iterdir()) == ["energy_data.json"]


def test_a_prune_against_an_empty_device_list_removes_nothing(plugin_mod, monkeypatch, lines):
    p = make_plugin(plugin_mod, monkeypatch, devices=[])
    p.energy_data = {"__meta__": {}, "1": {"history": [{"date": "2026-12-01", "kwh": 1.0}]}}
    assert p._prune_energy_data() == []
    assert "1" in p.energy_data and p.saves == 0


def test_a_new_baseline_is_saved_soon_not_at_midnight(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(1, 5_000.0)                      # first baseline: unsaved
    assert p._energy_dirty is True
    assert p._save_energy_if_dirty(1_000.0) is True
    assert p.saves == 1
    p._calc_energy(1, 5_100.0)                      # no baseline change
    assert p._save_energy_if_dirty(2_000.0) is False
    p._calc_energy(2, 9_000.0)                      # another new baseline ...
    assert p._save_energy_if_dirty(1_100.0) is False, "... waits its turn"
    assert p._save_energy_if_dirty(1_000.0 + plugin_mod.ENERGY_SAVE_MIN_SECS) is True
    assert p.saves == 2


def test_a_failing_save_warns_once_and_tries_again_later(
        plugin_mod, monkeypatch, lines, tmp_path):
    p = make_plugin(plugin_mod, monkeypatch, path=tmp_path / "energy_data.json")
    p.energy_data = {"1": {"day_baseline_wh": 5.0}}

    def _full(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(plugin_mod.os, "fsync", _full)
    assert p._save_energy_data() is False
    assert p._save_energy_data() is False
    assert len(_warnings(lines)) == 1
    assert p._energy_dirty is True, "still unsaved, so the tick tries again"


# ── 4. unknown readings and a phantom first 0 (findings 40, 137) ────────────

@pytest.mark.parametrize("raw", [float("nan"), float("inf"), float("-inf"), True, False,
                                 "nan", [1], {"a": 1}])
def test_get_total_wh_refuses_what_is_not_a_reading(plugin_mod, raw):
    assert plugin_mod.Plugin._get_total_wh({"total": raw}, "total") is None


def test_negative_is_unknown_for_an_energy_counter_only(plugin_mod):
    assert plugin_mod.Plugin._energy_wh({"total": -5.0}, "total") is None
    assert plugin_mod.Plugin._energy_wh({"total": 12.5}, "total") == 12.5
    # Signal strength and temperature are rightly negative and still read.
    assert plugin_mod.Plugin._get_total_wh({"rssi": -61}, "rssi") == -61.0


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0, True, "100", None])
def test_an_unknown_never_sets_a_baseline(plugin_mod, monkeypatch, lines, bad):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    assert p._calc_energy(1, bad) == (None, None)
    assert p.energy_data == {}
    p.energy_data["2"] = {"day_baseline_wh": 5_000.0, "day_date": "2026-12-07"}
    assert p._calc_energy(2, bad) == (None, None)
    assert p.energy_data["2"] == {"day_baseline_wh": 5_000.0, "day_date": "2026-12-07"}


def test_a_phantom_first_zero_never_shows_the_lifetime_as_today(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    assert p._calc_energy(1, 0.0) == (0.0, 0.0)
    today, month = p._calc_energy(1, 3_446_590.0)
    assert today == 0.0 and month == 0.0
    assert p.energy_data["1"]["day_baseline_wh"] == 3_446_590.0
    today, _ = p._calc_energy(1, 3_447_590.0)
    assert today == pytest.approx(1.0)


def test_a_counter_that_really_starts_at_zero_counts_from_zero(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    today, month = p._calc_energy(1, 250.0)
    assert today == pytest.approx(0.25) and month == pytest.approx(0.25)
    assert "provisional_wh" not in p.energy_data["1"]


# ── 5. a held low reading after midnight (finding 42) ───────────────────────

def test_a_held_low_reading_after_midnight_is_not_yesterdays_total(
        plugin_mod, monkeypatch, lines):
    clock = Clock(monkeypatch, plugin_mod, "2026-12-09")
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=102_100.0)
    p._calc_energy(7, 100_000.0)
    assert p._calc_energy(7, 102_100.0)[0] == pytest.approx(2.1)
    clock.set("2026-12-10")
    p._midnight_reset("2026-12-10")
    today, _ = p._calc_energy(7, 0.0)                     # first strike
    assert today == 0.0, "today since midnight, not yesterday's 2.1"


def test_a_held_low_reading_after_a_missed_midnight_shows_nothing_for_today(
        plugin_mod, monkeypatch, lines):
    clock = Clock(monkeypatch, plugin_mod, "2026-12-09")
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(7, 100_000.0)
    p._calc_energy(7, 102_100.0)
    clock.set("2026-12-10")                               # offline at midnight
    today, month = p._calc_energy(7, 0.0)
    assert today is None, "no figure for today yet"
    assert month == pytest.approx(2.1), "this month's figure still stands"


def test_held_figures_from_a_file_without_dates_follow_the_baseline_date(
        plugin_mod, monkeypatch, lines):
    """A 4.5.3 file has no last_kwh_date."""
    Clock(monkeypatch, plugin_mod, "2026-12-10")
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-10",
                          "month_baseline_wh": 90_000.0, "month_date": "2026-12",
                          "last_today_kwh": 0.4, "last_month_kwh": 10.4}
    assert p._calc_energy(7, 0.0) == (0.4, 10.4)
    p.energy_data["8"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-09",
                          "month_baseline_wh": 90_000.0, "month_date": "2026-11",
                          "last_today_kwh": 2.1, "last_month_kwh": 10.4}
    assert p._calc_energy(8, 0.0) == (None, None)


# ── 6. small steps back from two threads (finding 96) ───────────────────────

def test_a_small_step_back_holds_the_last_figure(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(1, 100_000.0)
    assert p._calc_energy(1, 100_500.0)[0] == pytest.approx(0.5)
    assert p._calc_energy(1, 100_480.0)[0] == pytest.approx(0.5), "an older status"
    assert p._calc_energy(1, 100_520.0)[0] == pytest.approx(0.52)
    assert "pending_reset_wh" not in p.energy_data["1"]


def test_a_real_fall_is_not_swallowed(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(1, 100_000.0)
    p._calc_energy(1, 100_500.0)
    j = plugin_mod.ENERGY_JITTER_WH
    assert p._calc_energy(1, 100_500.0 - j - 100.0)[0] == pytest.approx((400.0 - j) / 1000.0)
    p._calc_energy(1, 10.0)
    assert "pending_reset_wh" in p.energy_data["1"], "a big fall still gets two strikes"


# ── 7. midnight writes today's 0 (finding 102) ──────────────────────────────

def test_midnight_writes_zero_for_the_device_it_rebaselined(plugin_mod, monkeypatch, lines):
    on, off = _Dev(1, "Plug On"), _Dev(2, "Plug Off", online=False)
    p = make_plugin(plugin_mod, monkeypatch, [on, off], total=150_000.0)
    for d in (on, off):
        p.energy_data[str(d.id)] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-09",
                                    "month_baseline_wh": 90_000.0, "month_date": "2026-12"}
    p._midnight_reset("2026-12-10")
    assert on.written == [[{"key": "energyKwhToday", "value": 0.0, "uiValue": "0.000 kWh"},
                           {"key": "energyDate", "value": "2026-12-10"}]]
    assert off.written == [], "an offline device's baseline was not taken"


def test_midnight_writes_the_month_too_when_it_rolls(plugin_mod, monkeypatch, lines):
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=150_000.0)
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-11-30",
                          "month_baseline_wh": 90_000.0, "month_date": "2026-11"}
    p._midnight_reset("2026-12-01")
    keys = [x["key"] for x in dev.written[0]]
    assert keys == ["energyKwhToday", "energyKwhMonth", "energyDate"]
    assert all(x["value"] == 0.0 for x in dev.written[0][:2])
    assert dev.written[0][2]["value"] == "2026-12-01"


def test_midnight_writes_nothing_once_stopping(plugin_mod, monkeypatch, lines):
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=150_000.0)
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-09"}
    p._stopping = True
    p._midnight_reset("2026-12-10")
    assert dev.written == []


# ── 8. the clock steps back (finding 135) ───────────────────────────────────

def test_an_earlier_date_runs_no_reset_and_says_so_once(plugin_mod, monkeypatch, lines):
    p = make_plugin(plugin_mod, monkeypatch)
    runs = []
    p._midnight_reset = lambda today: runs.append(today)
    p.last_date = "2026-12-10"
    assert p._check_date_change("2026-12-09") is False
    assert p._check_date_change("2026-12-09") is False
    assert runs == [] and p.last_date == "2026-12-10"
    assert len(_warnings(lines)) == 1
    assert p._check_date_change("2026-12-10") is False
    assert p._check_date_change("2026-12-11") is True
    assert runs == ["2026-12-11"] and p.last_date == "2026-12-11"
    assert p.pluginPrefs["lastEnergyDate"] == "2026-12-11"
    assert p.energy_data["__meta__"]["last_date"] == "2026-12-11"


def test_calc_does_not_roll_back_to_an_earlier_day(plugin_mod, monkeypatch, lines):
    clock = Clock(monkeypatch, plugin_mod, "2026-12-10")
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(1, 100_000.0)
    clock.set("2026-12-09")                                # clock stepped back
    assert p._calc_energy(1, 100_300.0)[0] == pytest.approx(0.3)
    assert p.energy_data["1"]["day_date"] == "2026-12-10"
    assert "history" not in p.energy_data["1"]
    clock.set("2026-12-10")
    assert p._calc_energy(1, 100_400.0)[0] == pytest.approx(0.4)
    assert "history" not in p.energy_data["1"], "nothing banked twice"


# ── 9. midnight and the two UK clock-change nights (finding 77) ─────────────

@pytest.mark.parametrize("before, night, after", [
    ("2026-03-28", "2026-03-29", "2026-03-30"),     # clocks go forward
    ("2026-10-24", "2026-10-25", "2026-10-26"),     # clocks go back
    ("2026-12-31", "2027-01-01", "2027-01-02"),     # a year and a month end
])
def test_days_roll_over_across_the_clock_change_nights(
        plugin_mod, monkeypatch, lines, before, night, after):
    clock = Clock(monkeypatch, plugin_mod, before)
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev])
    p.last_date = before
    p._calc_energy(7, 100_000.0)
    p._calc_energy(7, 101_000.0)
    for day, total in ((night, 101_000.0), (after, 103_500.0)):
        clock.set(day)
        p.total = total
        assert p._check_date_change(str(plugin_mod._today())) is True
        p._calc_energy(7, total + 200.0)
        assert p._calc_energy(7, total + 200.0)[0] == pytest.approx(0.2)
    assert p.energy_data["7"]["history"] == [
        {"date": before, "kwh": 1.0},
        {"date": night,  "kwh": 2.5},
    ]
    assert _warnings(lines) == []


def test_a_missed_clock_change_midnight_rolls_over_in_place(plugin_mod, monkeypatch, lines):
    clock = Clock(monkeypatch, plugin_mod, "2026-10-25")
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(7, 100_000.0)
    p._calc_energy(7, 104_000.0)
    clock.set("2026-10-26")
    assert p._calc_energy(7, 104_500.0)[0] == 0.0
    assert p.energy_data["7"]["history"] == [{"date": "2026-10-25", "kwh": 4.5}]


# ── a 4.5.3 plugin reads what this one writes ───────────────────────────────

def test_the_new_keys_are_plain_json_a_453_loader_accepts(plugin_mod, monkeypatch, lines,
                                                          tmp_path):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    path = tmp_path / "energy_data.json"
    p = make_plugin(plugin_mod, monkeypatch, path=path)
    p._calc_energy(1, 5_000.0)
    p._calc_energy(1, 5_400.0)
    p._calc_energy(2, 0.0)                                  # provisional
    assert p._save_energy_data() is True
    raw = path.read_text(encoding="utf-8")
    assert "NaN" not in raw and "Infinity" not in raw
    data = json.loads(raw)
    one = data["1"]
    assert one["last_kwh_date"] == "2026-12-07" and one["last_total_wh"] == 5_400.0
    assert data["2"] == {"provisional_wh": 0.0, "provisional_date": "2026-12-07"}
    for entry in data.values():
        assert isinstance(entry, dict)
        assert all(not (isinstance(v, float) and not math.isfinite(v)) for v in entry.values())
    assert os.path.exists(path)


# ── 10. a date written while the clock read wrong (audit N1) ────────────────

def test_a_reading_on_a_clock_months_ahead_does_not_freeze_the_day(plugin_mod, monkeypatch,
                                                                   lines):
    clock = Clock(monkeypatch, plugin_mod, "2027-03-01")      # the clock is wrong
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(7, 100_000.0)
    clock.set("2026-12-08")                                   # and is put right
    today, month = p._calc_energy(7, 101_100.0)
    assert today == 0.0 and month == 0.0, "counts afresh from now, not 1.1 kWh"
    entry = p.energy_data["7"]
    assert entry["day_date"] == "2026-12-08" and entry["month_date"] == "2026-12"
    assert "history" not in entry, "nothing banked for the days in between"
    warned = _warnings(lines)
    assert len(warned) == 1 and "2027-03-01" in warned[0] and "2026-12-08" in warned[0]
    assert p._calc_energy(7, 101_500.0)[0] == pytest.approx(0.4)
    clock.set("2026-12-09")
    assert p._calc_energy(7, 102_000.0)[0] == 0.0
    assert entry["history"] == [{"date": "2026-12-08", "kwh": 0.9}], "the next day rolls over"
    assert len(_warnings(lines)) == 1


def test_a_month_months_ahead_rolls_over(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-08")
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-08",
                          "month_baseline_wh": 90_000.0, "month_date": "2027-03"}
    today, month = p._calc_energy(7, 100_500.0)
    assert today == pytest.approx(0.5) and month == 0.0
    assert p.energy_data["7"]["month_date"] == "2026-12"


def test_the_tick_does_not_wait_for_a_date_months_ahead(plugin_mod, monkeypatch, lines):
    p = make_plugin(plugin_mod, monkeypatch)
    runs = []
    p._midnight_reset = lambda today: runs.append(today)
    p.last_date = "2027-03-01"
    assert p._check_date_change("2026-12-08") is True
    assert runs == ["2026-12-08"] and p.last_date == "2026-12-08"
    assert len(_warnings(lines)) == 1 and "2027-03-01" in _warnings(lines)[0]
    assert p._check_date_change("2026-12-08") is False


def test_midnight_takes_a_device_dated_months_ahead_and_banks_nothing(plugin_mod, monkeypatch,
                                                                      lines):
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=150_000.0)
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2027-03-01",
                          "month_baseline_wh": 90_000.0, "month_date": "2027-03"}
    p._midnight_reset("2026-12-08")
    entry = p.energy_data["7"]
    assert entry["day_baseline_wh"] == 150_000.0 and entry["day_date"] == "2026-12-08"
    assert entry["month_date"] == "2026-12" and "history" not in entry
    warned = _warnings(lines)
    assert len(warned) == 1 and "2027-03-01" in warned[0], "no stale-gap warning as well"
    assert [x["key"] for x in dev.written[0]] == ["energyKwhToday", "energyKwhMonth",
                                                  "energyDate"]


def test_one_day_ahead_is_still_the_clock_stepping_back(plugin_mod, monkeypatch, lines):
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=150_000.0)
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-09"}
    p._midnight_reset("2026-12-08")
    assert p.energy_data["7"]["day_date"] == "2026-12-09", "already counts as today"
    assert plugin_mod._too_far_ahead("2026-12-09", "2026-12-08") is False
    assert plugin_mod._too_far_ahead("2026-12-10", "2026-12-08") is True
    assert plugin_mod._too_far_ahead("2027-01", "2026-12-31") is False
    assert plugin_mod._too_far_ahead("2027-01", "2026-12-30") is True
    assert plugin_mod._too_far_ahead("", "2026-12-08") is False


# ── 11. the held first 0 (audit N2, N5) ─────────────────────────────────────

def test_a_held_first_zero_from_an_earlier_day_counts_from_the_next_reading(
        plugin_mod, monkeypatch, lines):
    clock = Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(1, 0.0)
    assert p.energy_data["1"]["provisional_date"] == "2026-12-07"
    clock.set("2026-12-08")
    today, month = p._calc_energy(1, 820.0)
    assert today == 0.0 and month == 0.0, "yesterday's use is not today's"
    assert p.energy_data["1"]["day_baseline_wh"] == 820.0
    assert "provisional_date" not in p.energy_data["1"]


def test_a_held_first_zero_with_no_date_counts_from_the_next_reading(plugin_mod, monkeypatch,
                                                                     lines):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data["1"] = {"provisional_wh": 0.0}             # as 4.5.9 to 4.5.11 kept it
    assert p._calc_energy(1, 300.0) == (0.0, 0.0)
    assert p.energy_data["1"]["day_baseline_wh"] == 300.0


def test_a_second_zero_in_the_same_tick_is_not_agreement(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    p._tick_last = 1000.0
    assert p._calc_energy(1, 0.0) == (0.0, 0.0)               # the poll thread
    assert p._calc_energy(1, 0.0) == (0.0, 0.0)               # the link, same status
    assert "day_baseline_wh" not in p.energy_data["1"]
    p._tick_last = 1010.0
    assert p._calc_energy(1, 3_446_590.0) == (0.0, 0.0), "the lifetime is not today's"
    assert p.energy_data["1"]["day_baseline_wh"] == 3_446_590.0


def test_a_second_zero_on_a_later_tick_agrees(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    p._tick_last = 1000.0
    p._calc_energy(1, 0.0)
    p._tick_last = 1010.0
    assert p._calc_energy(1, 0.0) == (0.0, 0.0)
    assert p.energy_data["1"]["day_baseline_wh"] == 0.0
    assert p._calc_energy(1, 250.0)[0] == pytest.approx(0.25)


# ── 12. midnight leaves a disabled device alone (audit N3) ──────────────────

def test_midnight_writes_nothing_to_a_disabled_device(plugin_mod, monkeypatch, lines):
    dev = _Dev()
    dev.enabled = False
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=150_000.0)
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-09"}
    p._midnight_reset("2026-12-10")
    assert dev.written == [], "nothing polls it, so a 0 would stand all day"
    assert p.energy_data["7"]["history"] == [{"date": "2026-12-09", "kwh": 50.0}]


# ── 13. the energy file (audit N4, N6, N8, N7b) ─────────────────────────────

def test_a_file_that_cannot_be_opened_is_left_where_it_is(plugin_mod, monkeypatch, lines,
                                                         tmp_path):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    path = tmp_path / "energy_data.json"
    path.write_text('{"1": {"day_baseline_wh": 5.0}}', encoding="utf-8")

    def _refused(*a, **k):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(plugin_mod, "open", _refused, raising=False)
    p = make_plugin(plugin_mod, monkeypatch, path=path)
    p._load_energy_data()
    monkeypatch.delattr(plugin_mod, "open")
    assert sorted(x.name for x in tmp_path.iterdir()) == ["energy_data.json"], "not renamed"
    assert len(_errors(lines)) == 1 and "could not be opened" in _errors(lines)[0]
    p.energy_data["1"] = {"day_baseline_wh": 9.0}
    assert p._save_energy_data() is False
    assert json.loads(path.read_text(encoding="utf-8")) == {"1": {"day_baseline_wh": 5.0}}


def test_the_new_file_keeps_the_permissions_of_the_one_kept_aside(plugin_mod, monkeypatch,
                                                                  lines, tmp_path):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    path = tmp_path / "energy_data.json"
    path.write_text("{broken", encoding="utf-8")
    os.chmod(path, 0o600)
    p = make_plugin(plugin_mod, monkeypatch, path=path)
    p._load_energy_data()
    p.energy_data["1"] = {"day_baseline_wh": 5.0}
    assert p._save_energy_data() is True
    assert (os.stat(path).st_mode & 0o777) == 0o600


def test_the_real_save_clears_the_unsaved_flag(plugin_mod, monkeypatch, lines, tmp_path):
    p = make_plugin(plugin_mod, monkeypatch, path=tmp_path / "energy_data.json")
    p.energy_data = {"1": {"day_baseline_wh": 5.0}}
    p._energy_dirty = True
    assert p._save_energy_data() is True
    assert p._energy_dirty is False, "else the file is rewritten every five minutes for ever"


def test_the_stale_gap_warning_says_today_counts_from_now(plugin_mod, monkeypatch, lines):
    dev = _Dev()
    p = make_plugin(plugin_mod, monkeypatch, [dev], total=150_000.0)
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-01"}
    p._midnight_reset("2026-12-10")
    warned = _warnings(lines)
    assert len(warned) == 1 and "counts from now" in warned[0]
    assert "from midnight as usual" not in warned[0], "a late reset does not start at midnight"


# ── 14. what the unsaved flag and the step-back rule cover (audit N7) ───────

def test_an_in_place_rollover_and_a_second_strike_are_unsaved(plugin_mod, monkeypatch, lines):
    clock = Clock(monkeypatch, plugin_mod, "2026-12-07")
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(1, 100_000.0)
    p._calc_energy(1, 100_500.0)
    p._energy_dirty = False
    clock.set("2026-12-08")
    p._calc_energy(1, 101_000.0)                       # rolled over in place
    assert p._energy_dirty is True
    p._energy_dirty = False
    p._calc_energy(1, 10.0)                            # first strike
    p._calc_energy(1, 12.0)                            # second strike: re-baselined
    assert p.energy_data["1"]["day_baseline_wh"] == 12.0
    assert p._energy_dirty is True


def test_the_month_holds_when_the_clock_steps_back_across_a_month_end(
        plugin_mod, monkeypatch, lines):
    clock = Clock(monkeypatch, plugin_mod, "2027-01-01")
    p = make_plugin(plugin_mod, monkeypatch)
    p._calc_energy(1, 100_000.0)
    clock.set("2026-12-31")                            # stepped back over midnight
    _today, month = p._calc_energy(1, 100_300.0)
    assert month == pytest.approx(0.3)
    assert p.energy_data["1"]["month_date"] == "2027-01"


def test_a_small_step_back_counts_only_within_the_same_day(plugin_mod, monkeypatch, lines):
    """last_total_wh from yesterday does not hold today's figure up."""
    Clock(monkeypatch, plugin_mod, "2026-12-08")
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data["1"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-08",
                          "month_baseline_wh": 90_000.0, "month_date": "2026-12",
                          "last_total_wh": 100_040.0, "last_kwh_date": "2026-12-07"}
    assert p._calc_energy(1, 100_010.0)[0] == pytest.approx(0.01)


def test_the_tick_checks_the_date_and_saves(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-08")
    p = make_plugin(plugin_mod, monkeypatch)

    class Stop(Exception):
        pass

    def _sleep(_s):
        raise Stop()
    dates, saves = [], []
    p.StopThread          = Stop
    p.sleep               = _sleep
    p._check_date_change  = lambda today: dates.append(today)
    p._save_energy_if_dirty = lambda now: saves.append(now)
    p._note_tick          = lambda now, mono=None: None
    p._note_tick_done     = lambda now: None
    p._retry_listener     = lambda now: None
    p._flush_presence     = lambda now=None: None
    p._apply_link_updates = lambda now: None
    p._sync_live_states   = lambda now: None
    for name in ("last_webhook_check", "_links_checked", "_price_checked", "last_firmware_check"):
        setattr(p, name, 1e12)
    p.firmware_notify = False
    p.runConcurrentThread()
    assert dates == ["2026-12-08"], "the pinned date, not the host's"
    assert len(saves) == 1


def test_a_first_strike_does_not_trust_a_month_far_ahead(plugin_mod, monkeypatch, lines):
    """N1: the held month figure is not this month's when its month_date was
    written with the clock months ahead."""
    Clock(monkeypatch, plugin_mod, "2026-12-10")
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data["9"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-10",
                          "month_baseline_wh": 90_000.0, "month_date": "2027-03",
                          "last_today_kwh": 0.4, "last_month_kwh": 10.4}
    assert p._calc_energy(9, 0.0) == (0.4, None)


# -- an entry that is not a table (v4.7.6) ------------------------------------

@pytest.mark.parametrize("bad", [None, 5, 1.5, True, [], [1], "text", ""])
def test_an_entry_that_is_not_a_table_loads_as_an_empty_one(
        plugin_mod, monkeypatch, lines, tmp_path, bad):
    path = tmp_path / "energy_data.json"
    path.write_text(json.dumps({"1": bad, "2": {"day_baseline_wh": 5.0},
                                "__meta__": {"last_date": "2026-01-02"}}),
                    encoding="utf-8")
    p = make_plugin(plugin_mod, monkeypatch, [_Dev(dev_id=1)], total=100.0, path=path)
    p._load_energy_data()
    assert p.energy_data["1"] == {}
    assert p.energy_data["2"] == {"day_baseline_wh": 5.0}
    assert p.last_date == "2026-01-02"
    assert p._energy_dirty
    assert tuple(p._calc_energy(1, 100.0)) == (0.0, 0.0)


@pytest.mark.parametrize("bad", [None, 5, [1], "text"])
def test_the_midnight_reset_and_a_meta_that_is_not_a_table(
        plugin_mod, monkeypatch, lines, tmp_path, bad):
    path = tmp_path / "energy_data.json"
    path.write_text(json.dumps({"1": bad, "__meta__": bad}), encoding="utf-8")
    p = make_plugin(plugin_mod, monkeypatch, [_Dev(dev_id=1)], total=100.0, path=path)
    p._load_energy_data()
    assert p.last_date == ""
    p._midnight_reset("2026-12-09")
    p.energy_data.setdefault("__meta__", {})["last_date"] = "2026-12-09"
    assert p.energy_data["1"]["day_baseline_wh"] == 100.0


@pytest.mark.parametrize("bad", [None, 5, [1], "text"])
def test_a_damaged_meta_entry_leaves_the_good_entries_loaded(
        plugin_mod, monkeypatch, lines, tmp_path, bad):
    path = tmp_path / "energy_data.json"
    path.write_text(json.dumps({"1": {"day_baseline_wh": 5.0}, "__meta__": bad}),
                    encoding="utf-8")
    p = make_plugin(plugin_mod, monkeypatch, path=path)
    p._load_energy_data()
    assert p.energy_data["1"] == {"day_baseline_wh": 5.0}
    assert p.energy_data["__meta__"] == {}
    assert path.exists()                      # not moved aside as unreadable


# -- a history that is not a list (v4.7.7) -------------------------------------

BAD_HISTORIES = [None, 5, True, "text", {"date": "2026-12-09"}]


@pytest.mark.parametrize("bad", BAD_HISTORIES)
def test_the_midnight_reset_leaves_a_history_that_is_not_a_list(
        plugin_mod, monkeypatch, lines, bad):
    p = make_plugin(plugin_mod, monkeypatch, [_Dev(dev_id=1)], total=100.0)
    p.energy_data = {"1": {"day_baseline_wh": 40.0, "day_date": "2026-12-09",
                           "history": bad}}
    p._midnight_reset("2026-12-10")
    assert p.energy_data["1"]["history"] == bad
    assert p.energy_data["1"]["day_baseline_wh"] == 100.0
    assert p.energy_data["1"]["day_date"] == "2026-12-10"
    assert not any("failed" in str(line) for line in lines)


@pytest.mark.parametrize("bad", BAD_HISTORIES)
def test_the_export_skips_a_history_that_is_not_a_list(
        plugin_mod, monkeypatch, lines, tmp_path, bad):
    monkeypatch.setenv("HOME", str(tmp_path))
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data = {"1": {"history": bad},
                     "2": {"history": [{"date": "2026-12-09", "kwh": 1.5}]}}
    p.menuExportEnergyHistory()
    (out,) = (tmp_path / "Documents" / "Indigo" / "ShellyDirect").iterdir()
    rows = out.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 2 and rows[1].startswith("2026-12-09,") and rows[1].endswith(",1.5")


def test_a_good_file_is_not_marked_unsaved_on_load(plugin_mod, monkeypatch, tmp_path):
    path = tmp_path / "energy_data.json"
    path.write_text(json.dumps({"1": {}, "__meta__": {}}), encoding="utf-8")
    p = make_plugin(plugin_mod, monkeypatch, path=path)
    p._load_energy_data()
    assert not p._energy_dirty


# -- a history list holding a row that is not a table (v4.7.8) -----------------

BAD_ROWS = [None, 5, True, "text", [1, 2], {"date": "2026-12-08", "kwh": "lots"},
            {"date": "2026-12-08", "kwh": float("nan")},
            {"date": "2026-12-08", "kwh": True},
            {"date": "2026-12-08", "kwh": 10 ** 400}]


@pytest.mark.parametrize("bad", BAD_ROWS)
def test_the_export_skips_a_history_row_that_cannot_be_read(
        plugin_mod, monkeypatch, lines, tmp_path, bad):
    monkeypatch.setenv("HOME", str(tmp_path))
    p = make_plugin(plugin_mod, monkeypatch)
    p.energy_data = {"1": {"history": [bad, {"date": "2026-12-09", "kwh": 2.25}]},
                     "2": {"history": [{"date": "2026-12-09", "kwh": 1.5}]}}
    p.menuExportEnergyHistory()
    (out,) = (tmp_path / "Documents" / "Indigo" / "ShellyDirect").iterdir()
    rows = out.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 3
    assert rows[1].endswith(",2.25") and rows[2].endswith(",1.5")
    text = " ".join(str(line) for line in lines)
    assert "failed" not in text
    assert "one row could not be read" in text
