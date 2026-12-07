#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_identity_gate.py
# Description: Which Shelly is at a device's address. The plugin refuses to
#              write or command only on a POSITIVE read of a different MAC at
#              the address stored now. Covers the first poll after an outage,
#              the live link hearing a different Shelly, a flag left from an
#              old address, an unreadable MAC, old mDNS entries in Accept
#              Replaced Shellys, the energy count after a swap, Discover and a
#              device learning a MAC another device holds. Every fault has a
#              healthy-device case beside it: no flag, no refusal, no extra
#              request.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import json
import threading
import time
import types

import pytest

from test_mac_identity import FakeDev, make_plugin

IP      = "192.168.1.218"
NEW_IP  = "192.168.1.219"
MINE    = "AABBCC000002"
OTHER   = "AABBCC000011"


# ── a rig with the real request path ────────────────────────────────────────

class Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def wired(plugin_mod, monkeypatch, macs_at=None, status=None):
    """make_plugin, but MAC reads go through the real _read_device_mac and a
    fake _rget that records every request. An address not in `macs_at` does
    not answer at all (a plug off at the wall)."""
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    p = make_plugin(plugin_mod)
    del p._read_device_mac                      # back to the real method
    p.requests = []
    macs_at = macs_at or {}

    def _rget(url, params=None, timeout=None):
        p.requests.append(url)
        host = url.split("//", 1)[1].split("/", 1)[0]
        if host not in macs_at:
            raise ConnectionError("no route")
        if "Shelly.GetDeviceInfo" in url:
            return Resp(200, {"mac": macs_at[host]})
        if "Switch.GetStatus" in url:
            return Resp(200, dict(status or {"output": True, "apower": 5.0}))
        return Resp(404)
    p._rget = _rget
    p.applied = []
    p._apply_relay_status = lambda dev, data, ip=None: (p.applied.append(dev.id),
                                                       p._mark_online(dev))
    p._poll_inputs = lambda dev, ip: None
    p._offline_batch = []
    p._fire_trigger = lambda *a, **k: None
    p._note_back_online = lambda name, how="": None
    p._link_wrong = {}
    p._return_checked = {}
    p._links = {}
    return p, lines


def warnings(lines):
    return [m for lvl, m in lines if lvl == "WARNING"]


# ── 1. the first poll after an outage (findings 7 and 107) ───────────────────

def test_a_different_shelly_answering_after_an_outage_writes_nothing(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={IP: OTHER})
    dev = FakeDev(mac=MINE, ip=IP, states={"deviceOnline": False})
    p.fail_count[dev.id] = 5
    p._mac_verified[dev.id] = time.time()       # verified before it went away
    p._poll_relay(dev)
    assert p.applied == [], "nothing from the other Shelly may be written"
    assert not any("Switch.GetStatus" in u for u in p.requests)
    assert p._identity_bad == {dev.id: OTHER}
    assert len(warnings(lines)) == 1


def test_a_returning_healthy_plug_is_checked_once_and_written(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={IP: MINE})
    dev = FakeDev(mac=MINE, ip=IP, states={"deviceOnline": False})
    p.fail_count[dev.id] = 5
    p._poll_relay(dev)
    assert p.applied == [dev.id]
    assert [u.rsplit("/", 1)[1] for u in p.requests] == ["Shelly.GetDeviceInfo",
                                                         "Switch.GetStatus?id=0"]
    assert p._identity_bad == {} and warnings(lines) == []
    # The check counted: the next poll does not ask for the MAC again.
    p.requests.clear()
    p._poll_relay(dev)
    assert p.requests == ["http://192.168.1.218/rpc/Switch.GetStatus?id=0"]


def test_an_absent_plug_still_costs_one_request_and_counts_as_a_failed_poll(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={})
    dev = FakeDev(mac=MINE, ip=IP, props={"suppress_offline_alerts": True},
                  states={"deviceOnline": False})
    p.fail_count[dev.id] = 3
    for n in range(4):
        before = len(p.requests)
        p._poll_relay(dev)
        assert len(p.requests) - before == 1, "one timeout per poll, as before"
        assert p.fail_count[dev.id] == 4 + n
        assert p.last_polled[dev.id] > 0
    assert p.applied == [] and lines == [] and p._identity_bad == {}


def test_a_plug_not_yet_three_polls_deep_is_not_read_for_its_mac(plugin_mod, monkeypatch):
    p, _lines = wired(plugin_mod, monkeypatch, macs_at={IP: MINE})
    dev = FakeDev(mac=MINE, ip=IP)
    p.fail_count[dev.id] = 2
    p._mac_verified[dev.id] = time.time()
    p._poll_relay(dev)
    assert p.requests == ["http://192.168.1.218/rpc/Switch.GetStatus?id=0"]


def test_a_returning_plug_whose_mac_cannot_be_read_is_polled_as_before(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={IP: ""})
    dev = FakeDev(mac=MINE, ip=IP, states={"deviceOnline": False})
    p.fail_count[dev.id] = 4
    p._poll_relay(dev)
    assert p.applied == [dev.id] and p._identity_bad == {} and warnings(lines) == []


# ── 2. the live link hears a different Shelly (findings 15 and 30) ───────────

def _link_host(plugin_mod, monkeypatch, devs):
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    host = types.SimpleNamespace(
        _link_status={}, _link_dirty={}, _link_applied={}, _link_warned=set(),
        _link_wrong={}, _mac_verified={d.id: time.time() for d in devs}, _links={},
        applied=[], online=[], logger=types.SimpleNamespace(debug=lambda *a, **k: None))
    host._pref_int = plugin_mod.Plugin._pref_int
    host._link_devices = lambda ip: [d for d in devs if d.pluginProps["ip_address"] == ip]
    for name in ("_link_identity_ok", "_on_link_message", "_link_live_for"):
        setattr(host, name, getattr(plugin_mod.Plugin, name).__get__(host))
    host._apply_relay_status = lambda dev, data, ip=None, **_k: host.applied.append(dev.id)
    host._mark_online = lambda dev, **_k: host.online.append(dev.id)
    host._link_event = lambda *a, **k: None
    host._link_input_edge = lambda *a, **k: None
    return host, lines


def _frame(mac, output=False):
    return {"src": f"shellypluspluguk-{mac.lower()}", "method": "NotifyStatus",
            "params": {"switch:0": {"output": output}}}


class _LiveLink:
    def live(self, now=None):
        return True


def test_frames_from_a_different_shelly_are_not_counted_and_raise_no_warning(plugin_mod, monkeypatch):
    dev = FakeDev(mac=MINE, ip=IP)
    host, lines = _link_host(plugin_mod, monkeypatch, [dev])
    host._links[IP] = _LiveLink()
    assert host._on_link_message(IP, _frame(OTHER)) is False
    assert host.applied == []
    assert host._link_wrong == {dev.id: OTHER}
    assert dev.id not in host._mac_verified, "the poll gate reads the MAC itself next"
    assert host._link_live_for(dev) is False
    assert lines == [], "the poll gate says it, once"


def test_frames_from_the_right_shelly_change_nothing(plugin_mod, monkeypatch):
    dev = FakeDev(mac=MINE, ip=IP)
    host, lines = _link_host(plugin_mod, monkeypatch, [dev])
    host._links[IP] = _LiveLink()
    stamp = host._mac_verified[dev.id]
    assert host._on_link_message(IP, _frame(MINE)) is True
    assert host.applied == [dev.id] and host._link_wrong == {}
    assert host._mac_verified[dev.id] == stamp
    assert host._link_live_for(dev) is True and lines == []


def test_two_devices_at_one_address_are_judged_each_by_its_own_mac(plugin_mod, monkeypatch):
    right = FakeDev(dev_id=1, mac=MINE, ip=IP)
    wrong = FakeDev(dev_id=2, mac=OTHER, ip=IP)
    host, _lines = _link_host(plugin_mod, monkeypatch, [right, wrong])
    host._links[IP] = _LiveLink()
    assert host._on_link_message(IP, _frame(MINE)) is True
    assert host.applied == [1]
    assert host._link_live_for(right) is True and host._link_live_for(wrong) is False
    # The right Shelly coming back clears the mark.
    wrong.pluginProps["mac_address"] = MINE
    host._on_link_message(IP, _frame(MINE))
    assert host._link_wrong == {}


def test_the_session_counts_only_accepted_frames(plugin_mod):
    verdicts = [False, False]
    plugin = types.SimpleNamespace(_on_link_message=lambda ip, m: verdicts.pop(0),
                                   _link_up=lambda ip: None, _link_down=lambda ip: None,
                                   logger=types.SimpleNamespace(debug=lambda *a, **k: None))
    frames = [json.dumps(_frame(OTHER)), json.dumps(_frame(OTHER))]

    class Sock:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def send(self, text): pass

        def recv(self, timeout=None):
            if not frames:
                link.stop()
                raise TimeoutError
            return frames.pop(0)

    link = plugin_mod.ShellyLink(plugin, IP, connect=lambda url, **k: Sock())
    link._session()
    assert link.connected is False and link.last_msg == 0.0


def test_after_the_link_hears_another_shelly_the_poll_gate_flags_it_once(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={IP: OTHER})
    dev = FakeDev(mac=MINE, ip=IP)
    p._mac_verified[dev.id] = time.time()
    p._link_warned = set()
    plugin_mod.Plugin._link_identity_ok(p, IP, _frame(OTHER), [dev])
    assert p._target_ip(dev, poll=True) is None
    assert p._target_ip(dev, poll=True) is None
    assert p._identity_bad == {dev.id: OTHER}
    assert len(warnings(lines)) == 1
    assert p._command_ip(dev) is None           # point 7: positive read at the stored address


# ── 3. a flag left from an old address (finding 9) ───────────────────────────

def test_a_corrected_address_is_polled_despite_a_flag_for_the_old_one(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={NEW_IP: MINE, IP: OTHER})
    dev = FakeDev(mac=MINE, ip=NEW_IP)
    p._mac_verified[dev.id] = time.time()       # a check from before, at the old address
    p._flag_identity_bad(dev.id, IP, OTHER)
    assert p._target_ip(dev) == NEW_IP
    assert p._identity_bad == {} and p._identity_bad_ip == {}
    assert p.requests == [f"http://{NEW_IP}/rpc/Shelly.GetDeviceInfo"]   # checked there first
    assert warnings(lines) == []


def test_a_flag_for_the_stored_address_still_holds(plugin_mod, monkeypatch):
    p, _lines = wired(plugin_mod, monkeypatch, macs_at={IP: OTHER})
    dev = FakeDev(mac=MINE, ip=IP)
    p._flag_identity_bad(dev.id, IP, OTHER)
    assert p._target_ip(dev) is None
    assert p._identity_bad == {dev.id: OTHER}


def test_a_corrected_address_with_another_shelly_on_it_is_flagged_afresh(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={NEW_IP: "AABBCC000033"})
    dev = FakeDev(mac=MINE, ip=NEW_IP)
    p._flag_identity_bad(dev.id, IP, OTHER)
    assert p._target_ip(dev) is None
    assert p._identity_bad_ip == {dev.id: NEW_IP}
    assert len(warnings(lines)) == 1


# ── 4. an unreadable MAC (finding 56) ────────────────────────────────────────

def test_an_unreadable_mac_is_unknown_not_wrong(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={IP: "not a mac"})
    dev = FakeDev(mac=MINE, ip=IP)
    assert p._target_ip(dev) == IP
    assert p._identity_bad == {} and p._identity_bad_ip == {}
    assert dev.id not in p._mac_verified, "unknown is not a pass either"
    assert lines == []
    assert p._command_ip(dev) == IP


def test_the_flagging_helper_never_stores_an_empty_mac(plugin_mod):
    p = make_plugin(plugin_mod)
    assert p._flag_identity_bad(1, IP, "") is False
    assert p._flag_identity_bad(1, IP, "zz") is False
    assert p._identity_bad == {} and p._identity_bad_ip == {}
    assert p._flag_identity_bad(1, IP, "aa:bb:cc:00:00:11") is True
    assert p._identity_bad == {1: OTHER}


# ── 5 and 6. Accept Replaced Shellys (findings 8 and 44) ─────────────────────

@pytest.fixture
def accept(plugin_mod, monkeypatch):
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    monkeypatch.setattr(plugin_mod.threading, "Thread",
                        lambda target=None, args=(), daemon=None: types.SimpleNamespace(start=lambda: None))
    table = {}
    monkeypatch.setattr(type(plugin_mod.indigo.devices), "__getitem__",
                        lambda _self, dev_id: table[dev_id])
    answers = {IP: OTHER}
    p = make_plugin(plugin_mod, macs_at=answers)
    p._configure_webhooks = lambda d: None
    p._save_energy_data = lambda: None
    p._log_activity = lambda msg: None
    dev = FakeDev(dev_id=1, name="Kettle Plug", mac=MINE, ip=IP)
    table[1] = dev
    p._flag_identity_bad(1, IP, OTHER)
    return p, dev, answers, lines


def test_an_old_mdns_entry_does_not_refuse_a_genuine_swap(accept):
    p, dev, _answers, lines = accept
    p._mdns_map[MINE] = ("192.168.1.77", 0.0, time.time() - 2 * 3600)
    p._menu_accept_replaced_body()
    assert dev.pluginProps["mac_address"] == OTHER
    assert lines[0][0] == "INFO" and "Accepted" in lines[0][1]
    assert MINE in p._mdns_map, "nothing is deleted from the map"


def test_an_old_mdns_entry_confirmed_by_the_old_mac_still_means_moved(accept):
    p, dev, answers, lines = accept
    answers["192.168.1.77"] = MINE
    p._mdns_map[MINE] = ("192.168.1.77", 0.0, time.time() - 2 * 3600)
    p._menu_accept_replaced_body()
    assert dev.pluginProps["mac_address"] == MINE
    assert "has moved" in lines[0][1]


def test_a_recent_mdns_entry_elsewhere_means_moved(accept):
    p, dev, _answers, lines = accept
    p._mdns_map[MINE] = ("192.168.1.77", 0.0, time.time() - 60)
    p._menu_accept_replaced_body()
    assert dev.pluginProps["mac_address"] == MINE
    assert "has moved" in lines[0][1]


def test_an_mdns_entry_at_the_devices_own_address_is_not_evidence(accept):
    p, dev, _answers, _lines = accept
    p._mdns_map[MINE] = (IP, 0.0, time.time())
    p._menu_accept_replaced_body()
    assert dev.pluginProps["mac_address"] == OTHER


def test_accepting_a_swap_counts_energy_afresh_and_keeps_the_history(accept, plugin_mod):
    p, dev, _answers, _lines = accept
    today = str(plugin_mod._today())
    p.energy_data["1"] = {"day_baseline_wh": 900000.0, "day_date": today,
                          "month_baseline_wh": 850000.0, "month_date": today[:7],
                          "pending_reset_wh": 12.0, "last_today_kwh": 1.5,
                          "history": [{"date": "2026-12-06", "kwh": 2.0}]}
    p._menu_accept_replaced_body()
    entry = p.energy_data["1"]
    assert "day_baseline_wh" not in entry and "month_baseline_wh" not in entry
    assert "pending_reset_wh" not in entry
    assert entry["history"] == [{"date": "2026-12-06", "kwh": 2.0}]
    # The new Shelly's counter starts low: no warning, no negative, no jump.
    assert p._calc_energy(1, 20.0) == (0.0, 0.0)
    assert p._calc_energy(1, 520.0) == (0.5, 0.5)
    json.dumps(p.energy_data)


def test_a_device_not_accepted_keeps_its_energy_baselines(accept):
    p, dev, answers, _lines = accept
    answers[IP] = "AABBCC000099"           # yet another Shelly answers now
    p.energy_data["1"] = {"day_baseline_wh": 900000.0}
    p._menu_accept_replaced_body()
    assert p.energy_data["1"] == {"day_baseline_wh": 900000.0}


# ── 7. Discover Shelly Devices (findings 57 and 58) ──────────────────────────

class DiscDev(FakeDev):
    pass


@pytest.fixture
def scan(plugin_mod, monkeypatch):
    from test_v440_discovered_devices import fake_rget, _Logger   # noqa: F401
    devices = []
    lines = []
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: list(devices),
                        raising=False)
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    p = make_plugin(plugin_mod)
    p.subnets = ["192.168.1"]
    p._stopping = False
    p._create_lock = threading.Lock()
    p.requests = []

    def _rget(url, params=None, timeout=None):
        p.requests.append(url)
        return fake_rget(url, params, timeout)
    p._rget = _rget
    p._get_or_create_device_folder = lambda: 7
    p._remember_shelly = lambda *a, **k: None
    p._existing_device_ips = lambda: {d.pluginProps["ip_address"] for d in devices}
    p._existing_device_macs = lambda: {d.pluginProps["mac_address"]: d for d in devices
                                       if d.pluginProps.get("mac_address")}
    p._create_device = lambda *a, **k: None
    return p, devices, lines


def test_discover_moves_every_channel_of_a_moved_shelly(scan):
    p, devices, lines = scan
    ch1 = DiscDev(dev_id=1, name="Porch Relay Ch1", mac="AABBCC000041", ip="192.168.1.141",
                  channel="0", states={"deviceOnline": True})
    ch2 = DiscDev(dev_id=2, name="Porch Relay Ch2", mac="AABBCC000041", ip="192.168.1.141",
                  channel="1", states={"deviceOnline": True})
    devices += [ch1, ch2]
    p._flag_identity_bad(2, "192.168.1.141", "AABBCC000099")
    p._discover_thread("192.168.1")
    assert ch1.pluginProps["ip_address"] == "192.168.1.41"
    assert ch2.pluginProps["ip_address"] == "192.168.1.41"
    assert p._identity_bad == {}
    assert warnings(lines) == []


def test_discover_stops_when_the_plugin_stops(scan):
    p, _devices, _lines = scan
    p._stopping = True
    p._discover_thread("192.168.1")
    assert p.requests == []


def test_discover_says_once_why_a_shelly_was_not_completed(scan):
    p, _devices, lines = scan

    def broken(ip, data, say=None):
        raise KeyError("model")
    p._classify_shelly = broken
    p._discover_thread("192.168.1")
    said = warnings(lines)
    assert len(said) == 1 and "not completed" in said[0]


def test_discover_cannot_run_twice_at_once(plugin_mod, monkeypatch):
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    started = []
    monkeypatch.setattr(plugin_mod.threading, "Thread",
                        lambda target=None, args=(), daemon=None, **k:
                        types.SimpleNamespace(start=lambda: started.append(target),
                                              join=lambda *a: None))
    p = make_plugin(plugin_mod)
    p.subnets = ["192.168.1"]
    p._stopping = False
    p._discover_busy = threading.Lock()
    p.menuDiscoverDevices()
    p.menuDiscoverDevices()
    assert len(started) == 1
    assert any("already running" in m for _lvl, m in lines)
    started[0]()                                 # the run ends: the lock is free again
    assert not p._discover_busy.locked()


# ── 8. a device with no stored MAC (finding 141) ─────────────────────────────

def test_a_mac_another_device_holds_is_not_learned(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={IP: OTHER})
    holder = FakeDev(dev_id=9, name="Desk Lamp Plug", mac=OTHER, ip="192.168.1.30")
    dev = FakeDev(dev_id=1, ip=IP)
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: [holder, dev],
                        raising=False)
    p.mac_verify_secs = 0
    for _ in range(3):
        assert p._target_ip(dev) == IP          # still polled as before
    assert "mac_address" not in dev.pluginProps
    assert len(warnings(lines)) == 1 and "Desk Lamp Plug" in warnings(lines)[0]


def test_a_channel_of_the_same_shelly_does_not_block_learning(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={IP: OTHER})
    ch0 = FakeDev(dev_id=9, name="Porch Relay Ch1", mac=OTHER, ip=IP, channel="0")
    ch1 = FakeDev(dev_id=1, ip=IP, channel="1")
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: [ch0, ch1],
                        raising=False)
    assert p._target_ip(ch1) == IP
    assert ch1.pluginProps["mac_address"] == OTHER
    assert warnings(lines) == []


def test_the_start_up_backfill_does_not_take_another_devices_mac(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={IP: OTHER})
    holder = FakeDev(dev_id=9, name="Desk Lamp Plug", mac=OTHER, ip="192.168.1.30")
    dev = FakeDev(dev_id=1, ip=IP)
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: [holder, dev],
                        raising=False)
    p._backfill_mac(dev)
    assert "mac_address" not in dev.pluginProps and len(warnings(lines)) == 1
    p._learn_mac(dev, IP)
    assert len(warnings(lines)) == 1, "said once"
