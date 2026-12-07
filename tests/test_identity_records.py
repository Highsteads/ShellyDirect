#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_identity_records.py
# Description: What the plugin keeps about which Shelly a device is, and when
#              it lets go of it. The live link's held status after a swap, a
#              wrong-Shelly mark or a dropped link. Accept Replaced Shellys
#              with two Shellys that swapped addresses. Discover stopping
#              between finding a Shelly and writing to Indigo. A Shelly's
#              refusal reason in a log sentence. Records of deleted devices.
#              And the edges of the identity rules that no test held yet.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import threading
import time
import types

import pytest

import test_identity_gate
from test_identity_gate import IP, MINE, OTHER, _frame, _link_host, warnings, wired
from test_mac_identity import FakeDev, make_plugin
from test_v400_live_link import FULL, POWER_ONLY, SRC, _host
from test_v400_live_link import FakeDev as LinkDev

LINK_IP = "192.168.1.13"
scan = test_identity_gate.scan          # the Discover fixture, shared


# ── N1: the live link's held status ──────────────────────────────────────────

def _relay_host(plugin_mod, monkeypatch, dev):
    host = _host(plugin_mod, [dev], monkeypatch)
    host._link_wrong = {}
    host._mac_verified = {}
    host._forget_link_status = plugin_mod.Plugin._forget_link_status.__get__(host)
    host._link_down = plugin_mod.Plugin._link_down.__get__(host)
    host._stopping = False
    return host


OLD_TOTAL = {"src": SRC, "id": 1, "result": {"switch:0": {
    "id": 0, "output": True, "apower": 5.0, "aenergy": {"total": 900000.0}}}}


def test_a_power_change_with_no_full_status_held_is_not_laid_over_anything(plugin_mod, monkeypatch):
    dev = LinkDev(1, "Test Plug")
    host = _relay_host(plugin_mod, monkeypatch, dev)
    host._on_link_message(LINK_IP, POWER_ONLY)
    assert host._link_status == {}, "a part is never kept as the status"
    host._apply_link_updates(1000.0)
    assert host.applied == [] and host.polled == [1], "a poll is asked for instead"


def test_a_switch_change_with_no_full_status_held_writes_only_its_own_fields(plugin_mod, monkeypatch):
    dev = LinkDev(1, "Test Plug")
    host = _relay_host(plugin_mod, monkeypatch, dev)
    msg = {"src": SRC, "method": "NotifyStatus",
           "params": {"switch:0": {"output": False, "source": "button"}}}
    host._on_link_message(LINK_IP, msg)
    assert host.applied == [(1, {"output": False, "source": "button"})]
    assert host._link_status == {}


def test_a_dropped_link_forgets_what_it_held(plugin_mod, monkeypatch):
    dev = LinkDev(1, "Test Plug")
    host = _relay_host(plugin_mod, monkeypatch, dev)
    host._on_link_message(LINK_IP, OLD_TOTAL)
    assert 1 in host._link_status and 1 in host._link_dirty
    host._link_down(LINK_IP)
    assert host._link_status == {} and host._link_dirty == {}
    host._on_link_message(LINK_IP, POWER_ONLY)
    host._apply_link_updates(1000.0)
    assert host.applied == [], "the old total never reaches the energy figures"


def test_a_healthy_link_still_lays_a_delta_over_its_status(plugin_mod, monkeypatch):
    dev = LinkDev(1, "Test Plug")
    host = _relay_host(plugin_mod, monkeypatch, dev)
    host._on_link_message(LINK_IP, FULL)
    host._apply_link_updates(1000.0)
    host.applied.clear()
    host._on_link_message(LINK_IP, POWER_ONLY)
    host._apply_link_updates(1000.0 + plugin_mod.LINK_APPLY_INTERVAL + 1)
    assert host.applied[0][1]["apower"] == 34.8 and host.polled == []


def test_a_wrong_shelly_mark_forgets_what_the_link_held(plugin_mod, monkeypatch):
    dev = FakeDev(mac=MINE, ip=IP)
    host, _lines = _link_host(plugin_mod, monkeypatch, [dev])
    host._link_status[dev.id] = {"output": True, "aenergy": {"total": 900000.0}}
    host._link_dirty[dev.id] = 1.0
    host._on_link_message(IP, _frame(OTHER))
    assert host._link_status == {} and host._link_dirty == {}


def _accept_rig(plugin_mod, monkeypatch, devs, answering):
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    monkeypatch.setattr(plugin_mod.threading, "Thread",
                        lambda *a, **k: types.SimpleNamespace(start=lambda: None))

    class _Devs:
        def iter(self, *_a, **_k):
            return list(devs)

        def __getitem__(self, dev_id):
            return next(d for d in devs if d.id == dev_id)
    monkeypatch.setattr(plugin_mod.indigo, "devices", _Devs(), raising=False)
    p = make_plugin(plugin_mod, macs_at=answering)
    p._mdns_refresh = lambda: None
    p._save_energy_data = lambda: None
    p.log_activity = False
    p._link_status, p._link_dirty = {}, {}
    return p, lines


def test_accepting_a_replacement_forgets_the_old_shellys_link_status(plugin_mod, monkeypatch):
    dev = FakeDev(dev_id=1, name="Test Plug", mac=MINE, ip=IP)
    p, _lines = _accept_rig(plugin_mod, monkeypatch, [dev], {IP: OTHER})
    p._flag_identity_bad(dev.id, IP, OTHER)
    p._link_status[dev.id] = {"output": True, "aenergy": {"total": 900000.0}}
    p._link_dirty[dev.id] = 1.0
    p._menu_accept_replaced_body()
    assert dev.pluginProps["mac_address"] == OTHER
    assert p._link_status == {} and p._link_dirty == {}


# ── N2: two Shellys that swapped addresses ───────────────────────────────────

def test_a_shelly_another_device_already_is_is_not_accepted(plugin_mod, monkeypatch):
    a = FakeDev(dev_id=1, name="Kettle Plug", mac=MINE, ip=IP)
    b = FakeDev(dev_id=2, name="Lamp Plug", mac=OTHER, ip="192.168.1.219")
    p, lines = _accept_rig(plugin_mod, monkeypatch, [a, b],
                           {IP: OTHER, "192.168.1.219": MINE})
    p._flag_identity_bad(a.id, IP, OTHER)
    p._flag_identity_bad(b.id, "192.168.1.219", MINE)
    p._menu_accept_replaced_body()
    assert a.pluginProps["mac_address"] == MINE and b.pluginProps["mac_address"] == OTHER
    said = warnings(lines)
    assert len(said) == 2
    assert "Kettle Plug" in said[0] and "Lamp Plug" in said[0]
    assert "Lamp Plug" in said[1] and "Kettle Plug" in said[1]
    assert all(";" not in m for m in said)


def test_a_disabled_device_with_that_mac_does_not_block_an_accept(plugin_mod, monkeypatch):
    a = FakeDev(dev_id=1, name="Kettle Plug", mac=MINE, ip=IP)
    old = FakeDev(dev_id=2, name="Old Plug", mac=OTHER, ip="192.168.1.219")
    old.enabled = False
    p, _lines = _accept_rig(plugin_mod, monkeypatch, [a, old], {IP: OTHER})
    p._flag_identity_bad(a.id, IP, OTHER)
    p._menu_accept_replaced_body()
    assert a.pluginProps["mac_address"] == OTHER


# ── N4: Discover stops between finding a Shelly and writing ──────────────────

def test_discover_writes_nothing_once_stopped_after_a_shelly_answered(scan):
    p, devices, _lines = scan
    old = FakeDev(dev_id=1, name="Porch Relay Ch1", mac="AABBCC000041", ip="192.168.1.141",
                  states={"deviceOnline": True})
    devices.append(old)
    created = []
    p._create_device = lambda *a, **k: created.append(a)
    asked = p._rget

    def _rget(url, params=None, timeout=None):
        resp = asked(url, params, timeout)
        p._stopping = True                       # the plugin stops meanwhile
        return resp
    p._rget = _rget
    p._discover_thread("192.168.1")
    assert old.prop_writes == [] and created == []


def test_create_device_creates_nothing_once_stopping(plugin_mod, monkeypatch):
    created = []
    monkeypatch.setattr(plugin_mod.indigo, "device",
                        types.SimpleNamespace(create=lambda **k: created.append(k)), raising=False)
    p = make_plugin(plugin_mod)
    p._stopping = True
    assert p._create_device("192.168.1.40", "shellyRelay", True, "Kettle", 7) is None
    assert created == []


# ── N6: a Shelly's reason in a sentence ──────────────────────────────────────

class _Refused:
    status_code = 500

    def __init__(self, message):
        self.message = message

    def json(self):
        return {"code": -1, "message": self.message}

    def raise_for_status(self):
        raise RuntimeError("500 Server Error")


def test_a_long_reason_is_cut_to_one_short_line(plugin_mod):
    with pytest.raises(RuntimeError) as err:
        plugin_mod.raise_with_reason(_Refused("Not committed\n" + "x" * 5000))
    text = str(err.value)
    assert "\n" not in text and len(text) <= plugin_mod.RAISE_REASON_MAX
    assert text.startswith("Not committed x") and text.endswith("...")


def test_a_short_reason_is_kept_as_it_is(plugin_mod):
    with pytest.raises(RuntimeError, match="^Not committed$"):
        plugin_mod.raise_with_reason(_Refused("Not committed"))


# ── N10: a deleted device's records go with it ───────────────────────────────

def test_a_deleted_devices_identity_records_are_dropped(plugin_mod):
    class _Base:
        def deviceDeleted(self, dev):
            pass
    host_cls = type("Host", (plugin_mod.Plugin, _Base), {})
    p = object.__new__(host_cls)
    p.pluginId = "x"
    p._link_wrong     = {1: OTHER, 2: OTHER}
    p._return_checked = {1: 1.0, 2: 1.0}
    p._learn_refused  = {(1, OTHER), (2, OTHER)}
    p._started_ip     = {1: IP}
    p._link_status, p._link_dirty, p._link_applied = {1: {}}, {1: 0.0}, {1: 0.0}
    dev = types.SimpleNamespace(id=1, name="Gone", pluginId="other")
    p.deviceDeleted(dev)
    assert p._link_wrong == {2: OTHER} and p._return_checked == {2: 1.0}
    assert p._learn_refused == {(2, OTHER)} and p._started_ip == {}
    assert p._link_status == {} and p._link_dirty == {} and p._link_applied == {}


def test_the_running_lines_have_no_semicolon(plugin_mod, monkeypatch):
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append(msg))
    p = make_plugin(plugin_mod)
    p.subnets = ["192.168.1"]
    busy = p._discover_busy = threading.Lock()
    busy.acquire()
    p.menuDiscoverDevices()
    assert lines == ["Discovery is already running. Wait for it to finish."]


# ── N9: the edges no test held (AUDIT-P3 section 4) ──────────────────────────

def test_m19_a_disabled_device_does_not_block_learning(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch, macs_at={IP: OTHER})
    holder = FakeDev(dev_id=9, name="Old Plug", mac=OTHER, ip="192.168.1.30")
    holder.enabled = False
    dev = FakeDev(dev_id=1, ip=IP)
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: [holder, dev],
                        raising=False)
    assert p._target_ip(dev) == IP
    assert dev.pluginProps["mac_address"] == OTHER and warnings(lines) == []


def test_m40_a_device_with_no_mac_is_never_marked_wrong_by_the_link(plugin_mod, monkeypatch):
    dev = FakeDev(ip=IP)
    host, _lines = _link_host(plugin_mod, monkeypatch, [dev])
    assert host._on_link_message(IP, _frame(OTHER)) is True
    assert host._link_wrong == {} and host.applied == [dev.id]


def test_m41_the_wrong_shelly_warning_is_said_once_by_itself(plugin_mod, monkeypatch):
    p, lines = wired(plugin_mod, monkeypatch)
    dev = FakeDev(mac=MINE, ip=IP)
    p._identity_mismatch(dev, IP, OTHER)
    p._identity_mismatch(dev, IP, OTHER)
    assert len(warnings(lines)) == 1


def test_m43_a_frame_with_no_device_at_the_address_is_not_counted(plugin_mod, monkeypatch):
    host, _lines = _link_host(plugin_mod, monkeypatch, [])
    assert host._on_link_message(IP, _frame(MINE)) is False


def test_m46_a_sibling_already_at_the_new_address_is_not_rewritten(scan):
    p, devices, _lines = scan
    ch1 = FakeDev(dev_id=1, name="Porch Relay Ch1", mac="AABBCC000041", ip="192.168.1.141",
                  channel="0", states={"deviceOnline": True})
    ch2 = FakeDev(dev_id=2, name="Porch Relay Ch2", mac="AABBCC000041", ip="192.168.1.41",
                  channel="1", states={"deviceOnline": True})
    devices += [ch1, ch2]
    p._existing_device_macs = lambda: {"AABBCC000041": ch1}
    p._discover_thread("192.168.1")
    assert ch1.pluginProps["ip_address"] == "192.168.1.41"
    assert ch2.prop_writes == []


def test_m47_a_bluetooth_device_is_not_moved_with_its_gateway(scan):
    p, devices, _lines = scan
    relay = FakeDev(dev_id=1, name="Porch Relay", mac="AABBCC000041", ip="192.168.1.141",
                    states={"deviceOnline": True})
    button = FakeDev(dev_id=2, name="Hall Button", type_id="shellyBluButton",
                     mac="AABBCC000041", ip="192.168.1.141")
    devices += [relay, button]
    p._existing_device_macs = lambda: {"AABBCC000041": relay}   # as the real one keys it
    p._discover_thread("192.168.1")
    assert relay.pluginProps["ip_address"] == "192.168.1.41"
    assert button.prop_writes == [] and button.pluginProps["ip_address"] == "192.168.1.141"


def test_m56_discover_knows_a_mac_written_another_way(scan):
    p, devices, _lines = scan
    relay = FakeDev(dev_id=1, name="Porch Relay", mac="AABBCC000041", ip="192.168.1.141",
                    states={"deviceOnline": True})
    devices.append(relay)
    asked = p._rget

    class _Lower:
        def __init__(self, resp):
            self.resp, self.status_code = resp, resp.status_code

        def json(self):
            body = dict(self.resp.json())
            body["mac"] = "aa:bb:cc:00:00:41" if body.get("mac") == "AABBCC000041" else body["mac"]
            return body

    def _rget(url, params=None, timeout=None):
        resp = asked(url, params, timeout)
        return _Lower(resp) if "Shelly.GetDeviceInfo" in url else resp
    p._rget = _rget
    created = []
    p._create_device = lambda *a, **k: created.append(a)
    p._discover_thread("192.168.1")
    assert relay.pluginProps["ip_address"] == "192.168.1.41"
    assert not any(a[0] == "192.168.1.41" for a in created)


def test_a_mac_check_stamp_is_kept_for_a_device_found_again(plugin_mod, monkeypatch):
    """Not a mutation survivor, but the counterpart of the gate: a device found
    again at its stored address has its flag cleared and is verified now."""
    p, _lines = wired(plugin_mod, monkeypatch, macs_at={IP: MINE})
    dev = FakeDev(mac=MINE, ip=IP)
    p._flag_identity_bad(dev.id, "192.168.1.200", OTHER)
    assert p._target_ip(dev) == IP
    assert p._identity_bad == {} and time.time() - p._mac_verified[dev.id] < 5
