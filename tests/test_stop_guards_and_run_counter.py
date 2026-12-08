#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_stop_guards_and_run_counter.py
# Description: The items carried from AUDIT-P7: the websockets version check
#              at start and after a Configure save (run, not read as text,
#              and said once), the detail sweep and a poll for a device
#              stopped, or stopped and started again, while it was read, the
#              MAC and Hold Firmware lines only after a write, the energy file
#              line, a dropped link racing a stop, the props lock, every
#              per-device record dropped on delete (named here, not read from
#              the plugin's own list), the stopped guards in _mark_online,
#              _mark_offline, _capture_unhandled_fields and _poll_device, and
#              the far-ahead energy date warning. A device stopped while its
#              MAC was read gets no MAC, and no identity stamp, from the read.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import sys
import threading
import types

import pytest

from test_energy_day_figures import Clock, make_plugin
from test_live_link_lifecycle_and_props import IP, Dev, ServerDev, _plugin, _Resp


# ── N1 and the start check, run for real ────────────────────────────────────

@pytest.fixture
def old_websockets(plugin_mod, monkeypatch):
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    fake = types.ModuleType("websockets")
    fake.__version__ = "14.2"
    fake.__file__ = "/Library/Example/site-packages/websockets/__init__.py"
    monkeypatch.setitem(sys.modules, "websockets", fake)
    monkeypatch.setattr(plugin_mod, "_SECRETS_INDIGO_IP", "")
    monkeypatch.setattr(plugin_mod, "_SECRETS_SHELLY_USER", "")
    return lines


def _prefs_host(plugin_mod, live):
    p = object.__new__(plugin_mod.Plugin)
    p.logger = types.SimpleNamespace(debug=lambda *a, **k: None)
    p.live_connection, p.shelly_user, p.server_ip = live, "", "192.168.1.2"
    p._load_price_prefs = lambda values: None
    p.indigo_log_handler = types.SimpleNamespace(setLevel=lambda level: None)
    p._start_webhook_server = p._start_mdns = p._prune_energy_data = lambda: None
    return p


def _values(live):
    return {"live_connection": live, "indigo_server_ip": "192.168.1.2"}


def test_startup_checks_the_version(plugin_mod, old_websockets):
    p = _prefs_host(plugin_mod, live=True)
    p.startup()
    assert p._websockets_too_old == "14.2"
    assert [lvl for lvl, _m in old_websockets] == ["WARNING"]


def test_a_save_that_turns_the_live_connection_on_warns_once(plugin_mod, old_websockets):
    p = _prefs_host(plugin_mod, live=False)
    p.startup()
    assert old_websockets == [] and p._websockets_too_old is None
    p.closedPrefsConfigUi(_values(True), False)
    assert p._websockets_too_old == "14.2", "no link is tried that is bound to fail"
    assert len(old_websockets) == 1 and "version 14.2" in old_websockets[0][1]
    p.closedPrefsConfigUi(_values(True), False)
    assert len(old_websockets) == 1, "a second save says nothing more"
    p.closedPrefsConfigUi(_values(False), False)
    assert p._websockets_too_old is None


def test_a_cancelled_save_checks_nothing(plugin_mod, old_websockets):
    p = _prefs_host(plugin_mod, live=False)
    p.closedPrefsConfigUi(_values(True), True)
    assert old_websockets == [] and p.live_connection is False


# ── N2: the detail sweep ────────────────────────────────────────────────────

def _detail_host(plugin_mod, monkeypatch, dev):
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p.last_detail, p.captured, p.calls = {}, [], []
    p._target_ip = lambda d, **k: IP
    p._firmware_offered = lambda *a: None
    p._capture_unhandled_fields = lambda d, fields: p.captured.append(fields)
    return p


def test_the_sweep_asks_nothing_for_a_stopped_device(plugin_mod, monkeypatch):
    dev = Dev()
    p = _detail_host(plugin_mod, monkeypatch, dev)
    p._stopped_ids.add(dev.id)
    p._rget = lambda url, *a, **k: p.calls.append(url)
    p._poll_detail(dev)
    assert p.calls == [] and p.last_detail == {} and p.captured == []


def test_a_sweep_that_ends_after_a_stop_records_nothing(plugin_mod, monkeypatch):
    dev = Dev()
    p = _detail_host(plugin_mod, monkeypatch, dev)
    stop = lambda: p._stopped_ids.add(dev.id)          # noqa: E731
    p._rget = lambda url, *a, **k: _Resp({"wifi": {"rssi": -60}}, on_read=stop)
    p._poll_detail(dev)
    assert p.last_detail == {} and p.captured == []
    p._stopped_ids.clear()
    p._rget = lambda url, *a, **k: _Resp({"wifi": {"rssi": -60}})
    p._poll_detail(dev)
    assert dev.id in p.last_detail and p.captured == [{"wifi_rssi": -60}], "the control"


def test_a_failed_sweep_after_a_stop_records_nothing(plugin_mod, monkeypatch):
    dev = Dev()
    p = _detail_host(plugin_mod, monkeypatch, dev)

    def fail(url, *a, **k):
        p._stopped_ids.add(dev.id)
        raise OSError("timed out")
    p._rget = fail
    p._poll_detail(dev)
    assert p.last_detail == {}


# ── N3: a stop and a start while the poll read ──────────────────────────────

def _poll_host(plugin_mod, monkeypatch, dev, restart):
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p._dev_runs = {dev.id: 1}
    p.last_polled[dev.id] = p.last_seen[dev.id] = 1.0
    p._target_ip = lambda d, **k: IP
    status = {"output": True, "apower": 12.0}

    def read():
        if restart:
            p._dev_runs[dev.id] += 1               # what deviceStartComm does
    p._rget = lambda url, *a, **k: _Resp(status, on_read=read)
    p._mark_online = plugin_mod.Plugin._mark_online.__get__(p)
    dev.written.clear()
    return p


def test_a_poll_begun_before_a_restart_writes_nothing(plugin_mod, monkeypatch):
    dev = Dev()
    p = _poll_host(plugin_mod, monkeypatch, dev, restart=True)
    p._poll_device(dev)
    assert dev.written == [] and p.last_polled[dev.id] == 1.0 and p.last_seen[dev.id] == 1.0
    assert not plugin_mod._dev_stopped(p, dev.id), "outside the poll the device is live"


def test_a_poll_with_no_restart_writes_as_before(plugin_mod, monkeypatch):
    dev = Dev()
    p = _poll_host(plugin_mod, monkeypatch, dev, restart=False)
    p._poll_device(dev)
    assert any(w["key"] == "onOffState" and w["value"] is True for w in dev.written)
    assert p.last_polled[dev.id] > 1.0


def test_a_start_moves_the_run_on(plugin_mod, monkeypatch):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p._dev_runs = {}
    p._sensor_display = lambda d: d
    p._keep_churn_out_of_sql_logger = lambda d: None
    p._sync_live_state = lambda d, now=None, stopped=False: None
    p._started_ip, p._restarted = {}, set()
    monkeypatch.setattr(plugin_mod.threading, "Thread",
                        lambda target=None, args=(), daemon=None:
                        types.SimpleNamespace(start=lambda: None))
    p.deviceStartComm(dev)
    p.deviceStartComm(dev)
    assert p._dev_runs[dev.id] == 2


# ── N5: a line only after a write ───────────────────────────────────────────

@pytest.fixture
def said(plugin_mod, monkeypatch):
    out = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": out.append(str(msg)))
    return out


@pytest.mark.parametrize("wrote", [True, False])
def test_the_mac_line_only_when_the_mac_was_written(plugin_mod, monkeypatch, said, wrote):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": said.append(str(msg)))
    p.mac_verify_secs = 3600
    p._read_device_mac = lambda ip: "AA:BB:CC:00:00:01"
    p._mac_held_elsewhere = lambda d, m: ""
    p._update_props = lambda d, changes: wrote
    p._learn_mac(dev, IP)
    assert any("recorded" in m for m in said) is wrote


@pytest.mark.parametrize("wrote", [True, False])
def test_the_hold_line_only_when_the_hold_was_written(plugin_mod, monkeypatch, said, wrote):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": said.append(str(msg)))
    p._update_props = lambda d, changes: wrote
    p.actionSetFirmwareHold(types.SimpleNamespace(deviceId=dev.id, props={"hold": True}))
    assert any("firmware is held" in m for m in said) is wrote


# ── N6: the energy file line ────────────────────────────────────────────────

def test_an_energy_file_that_cannot_be_opened_says_what_counts_from_now(
        plugin_mod, monkeypatch, said, tmp_path):
    Clock(monkeypatch, plugin_mod, "2026-12-07")
    path = tmp_path / "energy_data.json"
    path.write_text("{}", encoding="utf-8")

    def refused(*a, **k):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(plugin_mod, "open", refused, raising=False)
    p = make_plugin(plugin_mod, monkeypatch, path=path)
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": said.append(str(msg)))
    p._load_energy_data()
    monkeypatch.delattr(plugin_mod, "open")
    assert len(said) == 1
    assert "Today's and this month's energy count from this restart" in said[0]


# ── N9: a dropped link racing a stop ────────────────────────────────────────

def test_a_drop_racing_a_stop_leaves_no_record(plugin_mod, monkeypatch):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])

    class Racing(dict):
        def __setitem__(self, key, value):
            super().__setitem__(key, value)
            p._stopped_ids.add(key)       # the stop lands, its drop already made

    p.last_polled = Racing({dev.id: 5.0})
    p._link_down(IP)
    assert dev.id not in p.last_polled


def test_a_drop_after_a_stop_puts_nothing_back(plugin_mod, monkeypatch):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p.last_polled[dev.id] = 5.0
    p._stopped_ids.add(dev.id)
    p._link_down(IP)
    assert p.last_polled[dev.id] == 5.0


# ── M13: the props lock is held across the write ────────────────────────────

class RecordingLock:
    def __init__(self):
        self.held = 0

    def __enter__(self):
        self.held += 1
        return self

    def __exit__(self, *a):
        self.held -= 1
        return False


def test_the_props_write_is_made_under_the_lock(plugin_mod, monkeypatch):
    server = ServerDev()
    p = _plugin(plugin_mod, monkeypatch, [server])
    p._props_lock = lock = RecordingLock()
    under = []
    real = server.replacePluginPropsOnServer
    server.replacePluginPropsOnServer = lambda props: (under.append(lock.held), real(props))
    assert p._update_props(server, {"price_light": True}) is True
    assert under == [1]


# ── M20: every record dropped on delete, named here ─────────────────────────

class _Base:
    def deviceDeleted(self, dev):
        pass


def test_a_deleted_device_leaves_none_of_these_records(plugin_mod):
    host_cls = type("Host", (plugin_mod.Plugin, _Base), {})
    p = object.__new__(host_cls)
    p.pluginId = "x"
    p._stopped_ids = set()
    dicts = ("last_polled", "last_detail", "last_seen", "fail_count", "power_alert_active",
             "webhook_repair_fails", "_mac_verified", "_poll_problem", "_dev_runs",
             "_link_status", "_started_ip")
    sets = ("_unconfirmed", "_restarted", "_went_offline", "_webhook_bad")
    for name in dicts:
        setattr(p, name, {1: "gone", 2: "kept"})
    for name in sets:
        setattr(p, name, {1, 2})
    p._prov_tick = {"1": 3, "2": 4}
    p.deviceDeleted(types.SimpleNamespace(id=1, name="Gone", pluginId="other"))
    for name in dicts:
        assert getattr(p, name) == {2: "kept"}, name
    for name in sets:
        assert getattr(p, name) == {2}, name
    assert p._prov_tick == {"2": 4}


# ── M22, M24, M25, M26: the stopped guards ──────────────────────────────────

@pytest.fixture
def stopped(plugin_mod, monkeypatch):
    dev = ServerDev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p._stopped_ids.add(dev.id)
    p.fired = []
    p._fire_trigger = lambda event, dev_id: p.fired.append(event)
    p._offline_batch, p._went_offline = [], set()
    dev.written.clear()
    return p, dev


def test_mark_online_does_nothing_for_a_stopped_device(stopped):
    p, dev = stopped
    p._mark_online(dev)
    assert dev.written == [] and p.last_seen == {} and p.fail_count == {} and p.fired == []


def test_mark_offline_does_nothing_for_a_stopped_device(stopped):
    p, dev = stopped
    p._mark_offline(dev, "timed out")
    assert dev.written == [] and p.fired == [] and p._went_offline == set()


def test_capture_writes_no_props_for_a_stopped_device(stopped):
    p, dev = stopped
    p._capture_unhandled_fields(dev, {"new_field": 3})
    assert dev.prop_writes == []


def test_poll_device_reads_nothing_for_a_stopped_device(stopped):
    p, dev = stopped
    p.calls = []
    p._poll_relay = lambda d: p.calls.append(d.id)
    p._poll_device(dev)
    assert p.calls == []


# ── E08, E09: a stored date far ahead ───────────────────────────────────────

def test_a_device_dated_far_ahead_gets_the_future_date_warning(plugin_mod, monkeypatch, said):
    Clock(monkeypatch, plugin_mod, "2026-12-08")
    p = make_plugin(plugin_mod, monkeypatch)
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": said.append(str(msg)))
    p.energy_data["7"] = {"day_baseline_wh": 100_000.0, "day_date": "2027-03-01",
                          "month_baseline_wh": 100_000.0, "month_date": "2026-12"}
    p._calc_energy(7, 101_100.0)
    assert len(said) == 1
    assert "more than a day after today's date 2026-12-08" in said[0]
    assert "days stale" not in said[0]


def test_one_wrong_date_on_two_devices_is_said_once(plugin_mod, monkeypatch, said):
    Clock(monkeypatch, plugin_mod, "2026-12-08")
    p = make_plugin(plugin_mod, monkeypatch)
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": said.append(str(msg)))
    for key in ("7", "8"):
        p.energy_data[key] = {"day_baseline_wh": 100_000.0, "day_date": "2027-03-01",
                              "month_baseline_wh": 100_000.0, "month_date": "2026-12"}
    p._calc_energy(7, 101_100.0)
    p._calc_energy(8, 101_100.0)
    assert len(said) == 1


def test_a_poll_on_another_thread_is_not_refused(plugin_mod):
    """The run a poll began under is held per thread: one poll's old run
    does not make another thread's write for the same device refused."""
    host = types.SimpleNamespace(_stopped_ids=set(), _dev_runs={1: 2})
    plugin_mod._POLL_RUN.runs = {(id(host), 1): 1}
    try:
        assert plugin_mod._dev_stopped(host, 1)
        seen = []
        t = threading.Thread(target=lambda: seen.append(plugin_mod._dev_stopped(host, 1)))
        t.start()
        t.join()
        assert seen == [False]
    finally:
        plugin_mod._POLL_RUN.runs = {}


# ── a device stopped while its MAC was being read gets no identity record ───

MINE = "AABBCC000001"


def _mac_host(plugin_mod, monkeypatch, dev):
    """A plugin whose MAC read stops the device before it answers."""
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p.mac_verify_secs  = 3600
    p._identity_bad    = {}
    p._identity_bad_ip = {}
    p._confirm_attempt = {}
    p._identity_cleared = lambda d: None
    p._mac_held_elsewhere = lambda d, m: ""
    p.props = []
    p._update_props = lambda d, changes: p.props.append(changes) or True

    def read_then_stop(ip, **_k):
        p._stopped_ids.add(dev.id)
        return MINE
    p._read_device_mac = read_then_stop
    return p


def test_learning_a_mac_for_a_device_stopped_meanwhile_records_nothing(plugin_mod,
                                                                       monkeypatch):
    dev = Dev()
    p = _mac_host(plugin_mod, monkeypatch, dev)
    assert p._learn_mac(dev, IP) == ""
    assert p.props == [] and dev.id not in p._mac_verified


def test_an_identity_check_for_a_device_stopped_meanwhile_stamps_nothing(plugin_mod,
                                                                         monkeypatch):
    dev = Dev(mac_address=MINE)
    p = _mac_host(plugin_mod, monkeypatch, dev)
    assert p._target_ip(dev) == IP
    assert dev.id not in p._mac_verified


def test_finding_a_device_by_mac_after_it_stopped_stamps_nothing(plugin_mod, monkeypatch):
    dev = Dev(mac_address=MINE)
    p = _mac_host(plugin_mod, monkeypatch, dev)
    p._mdns_lookup = lambda mac: "192.168.1.88"
    p._store_ip = lambda d, ip: None
    assert p._resolve_by_mac(dev) == "192.168.1.88"
    assert dev.id not in p._mac_verified


def test_a_device_still_running_is_stamped(plugin_mod, monkeypatch):
    """The other side: with no stop, the identity check records itself."""
    dev = Dev(mac_address=MINE)
    p = _mac_host(plugin_mod, monkeypatch, dev)
    p._read_device_mac = lambda ip, **_k: MINE
    assert p._target_ip(dev) == IP and dev.id in p._mac_verified
