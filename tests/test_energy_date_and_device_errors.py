#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_energy_date_and_device_errors.py
# Description: Two states added beside the readings: energyDate, the local day
#              the energyKwhToday figure belongs to (written with a new day's
#              figure, once a day, and never for an offline device), and
#              deviceErrors, the Shelly's own errors list in words (written
#              only when it changes, from a poll's whole status). The real
#              poll and status methods are driven; no request is added. The
#              figures carry the day they were worked out for, on the relay
#              and the energy meter paths alike, and the cover, colour light
#              and meter polls report errors too.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import threading
import types
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parent.parent / "ShellyDirect.indigoPlugin" / "Contents" / "Server Plugin"
IP     = "192.168.1.31"


class Dev:
    def __init__(self, dev_id=7, name="Test Plug", type_id="shellyRelay", states=None, **props):
        self.id, self.name, self.deviceTypeId = dev_id, name, type_id
        self.enabled = self.configured = True
        self.pluginProps = {"ip_address": IP, "channel_id": "0", "has_pm": True}
        self.pluginProps.update(props)
        self.states = {"deviceOnline": True, "onOffState": False}
        self.states.update(states or {})
        self.batches = []

    def updateStatesOnServer(self, kv):
        self.batches.append([dict(x) for x in kv])
        for x in kv:
            self.states[x["key"]] = x["value"]

    def updateStateOnServer(self, key, value, **_k):
        self.batches.append([{"key": key, "value": value}])
        self.states[key] = value

    def written(self, key):
        return [x["value"] for batch in self.batches for x in batch if x["key"] == key]


class Resp:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class Clock:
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


def make(plugin_mod, monkeypatch, devs=()):
    """A real Plugin with what the poll and status paths touch. Side calls
    that read other things (inputs, variables, dynamic fields) are stubbed;
    every request goes through p.requests."""
    p = object.__new__(plugin_mod.Plugin)
    p.logger = types.SimpleNamespace(debug=lambda *a, **k: None, info=lambda *a, **k: None,
                                     warning=lambda *a, **k: None, error=lambda *a, **k: None)
    p.log_activity = False
    p._stopping = False
    p._stopped_ids = set()
    p._dev_runs = {}
    p.energy_data = {}
    p._energy_lock = threading.RLock()
    p._energy_dirty = False
    p._relay_change_lock = threading.Lock()
    p._relay_changes = {}
    p._switch_changed = {}
    p.power_alert_active = {}
    for name in ("last_polled", "last_seen", "fail_count", "webhook_repair_fails",
                 "_mac_verified", "_return_checked", "_poll_problem"):
        setattr(p, name, {})
    p._unconfirmed = set()
    p._went_offline = set()
    p.requests = []
    p.reply = {}

    def rget(url, *a, **k):
        p.requests.append(url)
        if isinstance(p.reply, Exception):
            raise p.reply
        return Resp(p.reply)
    p._rget = rget
    p._target_ip = lambda dev, **k: dev.pluginProps["ip_address"]
    p._poll_inputs = lambda dev, ip: None
    p._mirror_states = lambda dev, mirror: None
    p._capture_unhandled_fields = lambda dev, data, extra_handled=None: None
    p._fire_trigger = lambda *a, **k: None
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: list(devs))
    return p


# ── 1. energyDate (finding 43) ──────────────────────────────────────────────

def test_a_day_figure_is_dated_once_a_day(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-08")
    dev = Dev()
    p = make(plugin_mod, monkeypatch, [dev])
    p.reply = {"output": True, "apower": 50.0, "aenergy": {"total": 100_000.0}}
    p._poll_relay(dev)
    assert dev.written("energyDate") == ["2026-12-08"]
    p.reply = {"output": True, "apower": 50.0, "aenergy": {"total": 100_400.0}}
    p._poll_relay(dev)
    assert dev.states["energyKwhToday"] == pytest.approx(0.4)
    assert dev.written("energyDate") == ["2026-12-08"], "not written again the same day"
    assert len(p.requests) == 2, "one Switch.GetStatus a poll, nothing added"


def test_a_new_days_figure_carries_the_new_date(plugin_mod, monkeypatch, lines):
    clock = Clock(monkeypatch, plugin_mod, "2026-12-08")
    dev = Dev()
    p = make(plugin_mod, monkeypatch, [dev])
    p.reply = {"output": True, "aenergy": {"total": 100_000.0}}
    p._poll_relay(dev)
    clock.set("2026-12-09")
    p.reply = {"output": True, "aenergy": {"total": 101_000.0}}
    p._poll_relay(dev)
    assert dev.states["energyKwhToday"] == 0.0
    assert dev.written("energyDate") == ["2026-12-08", "2026-12-09"]


def test_midnight_dates_the_zero_it_writes(plugin_mod, monkeypatch, lines):
    dev = Dev(states={"energyDate": "2026-12-09"})
    p = make(plugin_mod, monkeypatch, [dev])
    p._save_energy_data = lambda: True
    p.reply = {"aenergy": {"total": 150_000.0}}
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-09"}
    p._midnight_reset("2026-12-10")
    assert dev.states["energyKwhToday"] == 0.0 and dev.states["energyDate"] == "2026-12-10"


def test_an_offline_device_keeps_its_figure_and_its_date(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-10")
    dev = Dev(states={"deviceOnline": False, "energyKwhToday": 2.02,
                      "energyDate": "2026-12-08"})
    p = make(plugin_mod, monkeypatch, [dev])
    p._save_energy_data = lambda: True
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2026-12-08"}
    p._midnight_reset("2026-12-10")                  # not asked: it is offline
    p.reply = plugin_mod.requests.exceptions.Timeout("timed out")
    p._poll_relay(dev)                               # and its poll fails
    assert dev.batches == [], "nothing at all is written for it"
    assert dev.states["energyKwhToday"] == 2.02 and dev.states["energyDate"] == "2026-12-08"


def test_a_status_with_no_energy_writes_no_date(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-08")
    dev = Dev()
    p = make(plugin_mod, monkeypatch, [dev])
    p.reply = {"output": True, "apower": 12.0}
    p._poll_relay(dev)
    assert dev.written("energyDate") == []


def test_a_figure_worked_out_before_midnight_keeps_its_day(plugin_mod, monkeypatch, lines):
    clock = Clock(monkeypatch, plugin_mod, "2026-12-08")
    p = make(plugin_mod, monkeypatch)
    p._calc_energy(7, 100_000.0)
    clock.set("2026-12-09")                          # midnight passes before the write
    assert plugin_mod.energy_figure_day(p, 7) == "2026-12-08"


def test_a_poll_crossing_midnight_dates_the_figure_by_its_own_day(plugin_mod, monkeypatch,
                                                                  lines):
    """The relay path: midnight passes between the figure and the write, so
    the figure is yesterday's and carries yesterday's date."""
    clock = Clock(monkeypatch, plugin_mod, "2026-12-08")
    dev = Dev()
    p = make(plugin_mod, monkeypatch, [dev])
    real = p._calc_energy

    def calc_then_midnight(*a, **k):
        out = real(*a, **k)
        clock.set("2026-12-09")
        return out
    p._calc_energy = calc_then_midnight
    p.reply = {"output": True, "aenergy": {"total": 100_000.0}}
    p._poll_relay(dev)
    assert dev.written("energyDate") == ["2026-12-08"]


def test_a_clock_stepping_back_never_dates_a_figure_tomorrow(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-08")
    p = make(plugin_mod, monkeypatch)
    p.energy_data["7"] = {"last_kwh_date": "2026-12-09"}
    assert plugin_mod.energy_figure_day(p, 7) == "2026-12-08"
    assert plugin_mod.energy_figure_day(p, 99) == "2026-12-08", "no record: today"


def test_the_em_poll_dates_its_figure_too(plugin_mod, monkeypatch, lines):
    Clock(monkeypatch, plugin_mod, "2026-12-08")
    dev = Dev(type_id="shellyEM")
    p = make(plugin_mod, monkeypatch, [dev])

    def rget(url, *a, **k):
        p.requests.append(url)
        if "EM1Data" in url:
            return Resp({"total_act_energy": 12_345.0})
        return Resp({"act_power": 100.0, "voltage": 240.0, "current": 0.4})
    p._rget = rget
    p._poll_em(dev)
    assert dev.written("energyDate") == ["2026-12-08"]
    assert len(p.requests) == 2



def test_a_roll_over_by_the_link_between_figure_and_date_keeps_the_figures_day(
        plugin_mod, monkeypatch, lines):
    """A poll works out the day's figure just before midnight, and the live
    link rolls the device over to the next day before the poll writes it:
    the figure is still dated by the day it was worked out for."""
    clock = Clock(monkeypatch, plugin_mod, "2026-12-08")
    dev = Dev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._calc_energy(7, 100_000.0)                     # the day's baseline
    real_list, rolled = plugin_mod.energy_state_list, []

    def state_list_then_link(today_kwh, month_kwh):
        if not rolled:
            rolled.append(True)
            clock.set("2026-12-09")
            p._calc_energy(7, 100_500.0)             # the link, after midnight
        return real_list(today_kwh, month_kwh)
    monkeypatch.setattr(plugin_mod, "energy_state_list", state_list_then_link)
    p.reply = {"output": True, "aenergy": {"total": 100_400.0}}
    p._poll_relay(dev)
    assert rolled and dev.written("energyKwhToday") == [pytest.approx(0.4)]
    assert dev.written("energyDate") == ["2026-12-08"]


def _meter_answers(p, total_wh):
    def rget(url, *a, **k):
        p.requests.append(url)
        if "EM1Data" in url:
            return Resp({"total_act_energy": total_wh})
        return Resp({"act_power": 100.0, "voltage": 240.0, "current": 0.4})
    p._rget = rget


def test_a_meter_poll_crossing_midnight_dates_the_figure_by_its_own_day(plugin_mod, monkeypatch,
                                                                        lines):
    """The energy meter path, as the relay path above: midnight passes
    between the figure and the write."""
    clock = Clock(monkeypatch, plugin_mod, "2026-12-08")
    dev = Dev(type_id="shellyEM")
    p = make(plugin_mod, monkeypatch, [dev])
    real = p._calc_energy

    def calc_then_midnight(*a, **k):
        out = real(*a, **k)
        clock.set("2026-12-09")
        return out
    p._calc_energy = calc_then_midnight
    _meter_answers(p, 100_000.0)
    p._poll_em(dev)
    assert dev.written("energyDate") == ["2026-12-08"]


def test_a_roll_over_between_a_meters_figure_and_its_date_keeps_the_figures_day(
        plugin_mod, monkeypatch, lines):
    """The energy meter path: the day's figure is worked out just before
    midnight, and the device is rolled over to the next day (by another
    reading of it) before the poll writes. The figure is still dated by the
    day it was worked out for, not by the day now on record."""
    clock = Clock(monkeypatch, plugin_mod, "2026-12-08")
    dev = Dev(type_id="shellyEM")
    p = make(plugin_mod, monkeypatch, [dev])
    p._calc_energy(7, 100_000.0)                     # the day's baseline
    real_list, rolled = plugin_mod.energy_state_list, []

    def state_list_then_roll_over(today_kwh, month_kwh):
        if not rolled:
            rolled.append(True)
            clock.set("2026-12-09")
            p._calc_energy(7, 100_500.0)             # another reading, after midnight
        return real_list(today_kwh, month_kwh)
    monkeypatch.setattr(plugin_mod, "energy_state_list", state_list_then_roll_over)
    _meter_answers(p, 100_400.0)
    p._poll_em(dev)
    assert rolled and dev.written("energyKwhToday") == [pytest.approx(0.4)]
    assert dev.written("energyDate") == ["2026-12-08"]


def test_the_figures_carry_the_day_they_were_worked_out_for(plugin_mod, monkeypatch):
    Clock(monkeypatch, plugin_mod, "2026-12-08")
    p = make(plugin_mod, monkeypatch)
    p._calc_energy(7, 100_000.0)
    figures = p._calc_energy(7, 100_250.0)
    assert tuple(figures) == (pytest.approx(0.25), pytest.approx(0.25))
    assert figures.day == "2026-12-08"
    assert plugin_mod.energy_figures_day(p, 7, (0.1, 0.1)) == "2026-12-08", \
        "figures with no day fall back to the recorded one"


def test_no_day_figure_means_no_date(plugin_mod):
    """A held reading whose last figure is another day's gives no day figure,
    and then no date is written beside it either."""
    assert plugin_mod.energy_date_list({}, None, "2026-12-08") == []
    assert plugin_mod.energy_date_list({}, 0.0, "2026-12-08") == \
        [{"key": "energyDate", "value": "2026-12-08"}]

# ── 2. deviceErrors (finding 156) ───────────────────────────────────────────

def _warnings(lines):
    return [m for lvl, m in lines if lvl == "WARNING"]


def test_a_healthy_plug_gains_nothing(plugin_mod, monkeypatch, lines):
    """No errors list: nothing written, nothing said, no request added."""
    dev = Dev()
    p = make(plugin_mod, monkeypatch, [dev])
    p.reply = {"output": True, "apower": 10.0}
    p._poll_relay(dev)
    assert dev.written("deviceErrors") == [] and lines == []
    assert len(p.requests) == 1


def test_an_error_is_written_in_words_and_said_once(plugin_mod, monkeypatch, lines):
    dev = Dev()
    p = make(plugin_mod, monkeypatch, [dev])
    p.reply = {"output": False, "apower": 0.0, "errors": ["overpower"]}
    p._poll_relay(dev)
    p._poll_relay(dev)
    assert dev.written("deviceErrors") == ["over its power limit"]
    warned = _warnings(lines)
    assert warned == ['[Test Plug] the Shelly reports a fault: over its power limit']
    assert dev.states["onOffState"] is False, "the switch state is as before"


def test_it_clears_with_one_line(plugin_mod, monkeypatch, lines):
    dev = Dev(states={"deviceErrors": "too hot"})
    p = make(plugin_mod, monkeypatch, [dev])
    p.reply = {"output": False, "apower": 0.0}
    p._poll_relay(dev)
    p._poll_relay(dev)
    assert dev.written("deviceErrors") == [""]
    assert lines == [("INFO", "[Test Plug] the Shelly reports no fault now "
                              "(it reported: too hot)")]


def test_several_errors_read_as_a_sentence_and_an_unknown_one_is_kept(plugin_mod):
    phrase = plugin_mod.device_errors_phrase
    assert phrase(["overtemp", "overpower", "undervoltage"]) == \
        "too hot, over its power limit and voltage too low"
    assert phrase(["overtemp", "overtemp"]) == "too hot"
    assert phrase(["new_fault"]) == '"new_fault"'
    assert phrase([]) == "" and phrase(None) is None and phrase("overtemp") is None
    for text in (phrase(["overtemp", "new_fault"]), phrase(["overcurrent"])):
        assert text.isascii() and ";" not in text and "|" not in text and "=" not in text


def test_a_pushed_update_neither_sets_nor_clears_it(plugin_mod, monkeypatch, lines):
    """A delta from the live link may leave `errors` out: only a poll's
    whole status counts."""
    dev = Dev(states={"deviceErrors": "too hot"})
    p = make(plugin_mod, monkeypatch, [dev])
    p._apply_relay_status(dev, {"output": False, "apower": 0.0}, polled=False)
    p._apply_relay_status(dev, {"apower": 0.0, "errors": ["overpower"]}, polled=False)
    assert dev.written("deviceErrors") == [] and dev.states["deviceErrors"] == "too hot"


def test_an_errors_field_that_is_not_a_list_changes_nothing(plugin_mod, monkeypatch, lines):
    dev = Dev(states={"deviceErrors": "too hot"})
    p = make(plugin_mod, monkeypatch, [dev])
    p.reply = {"output": False, "errors": "overpower"}
    p._poll_relay(dev)
    assert dev.written("deviceErrors") == [] and lines == []


def test_a_dimmer_reports_its_errors_too(plugin_mod, monkeypatch, lines):
    dev = Dev(type_id="shellyDimmer")
    p = make(plugin_mod, monkeypatch, [dev])
    p.reply = {"output": False, "brightness": 40, "errors": ["overtemp"]}
    p._poll_dimmer(dev)
    assert dev.written("deviceErrors") == ["too hot"] and len(p.requests) == 1


def test_a_stopped_device_gets_neither_state(plugin_mod, monkeypatch, lines):
    dev = Dev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._stopped_ids.add(dev.id)
    p.reply = {"output": True, "errors": ["overtemp"], "aenergy": {"total": 5.0}}
    p._poll_relay(dev)
    assert dev.batches == [] and lines == []



def test_a_cover_reports_its_errors_too(plugin_mod, monkeypatch, lines):
    dev = Dev(type_id="shellyCover")
    p = make(plugin_mod, monkeypatch, [dev])
    p.reply = {"state": "stopped", "current_pos": 40, "errors": ["obstruction"]}
    p._poll_cover(dev)
    assert dev.written("deviceErrors") == ["obstruction"] and len(p.requests) == 1


def test_a_colour_light_reports_its_errors_too(plugin_mod, monkeypatch, lines):
    dev = Dev(type_id="shellyRGBW")
    p = make(plugin_mod, monkeypatch, [dev])
    p._rgbw_set_component = lambda dev, ip: "RGBW"
    p.reply = {"output": True, "brightness": 50, "errors": ["overtemp"]}
    p._poll_rgbw(dev)
    assert dev.written("deviceErrors") == ["too hot"] and len(p.requests) == 1


def test_an_energy_meter_reports_its_errors_too(plugin_mod, monkeypatch, lines):
    dev = Dev(type_id="shellyEM")
    p = make(plugin_mod, monkeypatch, [dev])

    def rget(url, *a, **k):
        p.requests.append(url)
        if "EM1Data" in url:
            return Resp({"total_act_energy": 12_345.0})
        return Resp({"act_power": 100.0, "voltage": 240.0, "errors": ["ctype_not_set"]})
    p._rget = rget
    p._poll_em(dev)
    assert dev.written("deviceErrors") == ["clamp type not set"] and len(p.requests) == 2

# ── 3. the declarations ─────────────────────────────────────────────────────

def _states_by_type():
    root = ET.parse(SERVER / "Devices.xml").getroot()
    out = {}
    for dev in root.iter("Device"):
        out[dev.get("id")] = {s.get("id"): s.findtext("ValueType")
                              for s in dev.iter("State")}
    return out


def test_the_two_states_are_declared_where_they_are_written():
    states = _states_by_type()
    dated  = {t for t, s in states.items() if "energyDate" in s}
    errors = {t for t, s in states.items() if "deviceErrors" in s}
    assert dated == {t for t, s in states.items() if "energyKwhToday" in s} == \
        {"shellyRelay", "shellyEM", "shellyPM"}
    assert errors == {"shellyRelay", "shellyCover", "shellyDimmer", "shellyRGBW", "shellyEM",
                      "shellyPM"}
    for t in dated:
        assert states[t]["energyDate"] == "String"
    for t in errors:
        assert states[t]["deviceErrors"] == "String"


def test_neither_name_is_reserved_and_both_are_plain_ids(plugin_mod):
    for key in ("energyDate", "deviceErrors"):
        assert key not in plugin_mod._RESERVED_STATE_NAMES
        assert key.isascii() and key.isalnum() and key[0].islower()


def test_a_start_refreshes_the_state_list_before_any_write(plugin_mod, monkeypatch):
    """A device made under 4.5.x has neither state until Indigo re-reads
    Devices.xml for it: deviceStartComm asks for that before it writes."""
    order = []

    class Old(Dev):
        def stateListOrDisplayStateIdChanged(self):
            order.append("refresh")

        def updateStatesOnServer(self, kv):
            order.append("write")

        def updateStateOnServer(self, key, value, **_k):
            order.append("write")

    dev = Old(states={"liveConnection": True})
    p = make(plugin_mod, monkeypatch, [dev])
    p._sensor_display = lambda d: d
    p._keep_churn_out_of_sql_logger = lambda d: None
    p._started_ip, p._restarted = {}, set()
    p._live_lock = threading.Lock()
    p._links = {}
    p.live_connection = True
    p.shelly_user = ""
    monkeypatch.setattr(plugin_mod.indigo.devices, "__getitem__", lambda _i: dev, raising=False)
    monkeypatch.setattr(plugin_mod.threading, "Thread",
                        lambda target=None, args=(), daemon=None:
                        types.SimpleNamespace(start=lambda: None))
    p.deviceStartComm(dev)
    assert order and order[0] == "refresh"
