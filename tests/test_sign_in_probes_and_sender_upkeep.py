#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_sign_in_probes_and_sender_upkeep.py
# Description: A Shelly with a password, asked without its sign-in, is never
#              taken for a relay or a plug with no meter: its profile is read
#              from Shelly.GetDeviceInfo, a 401 or 403 is no answer, and the
#              log says to add it by its address. The sign-in's set of bound
#              addresses is kept a few seconds and dropped on every change. A
#              MAC read that nothing answered is not stamped. A device that
#              sends from another address with its own MAC is moved there. A
#              host is learnt as HTTPS-only only when it is ours. One poll per
#              relay while the live link waits for its full status. The
#              outcome of a stray-hook removal is logged after the attempt.
#              And tests for each mutation the audit of 4.5.10 left alive.
#              Every webhook case shows a healthy plug gets no write.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

# ruff: noqa: F811  (pytest fixtures imported from other test files)

from __future__ import annotations

import json
import time
import urllib.request

import pytest

from test_identity_records import LINK_IP, POWER_ONLY, _relay_host
from test_identity_records import scan  # noqa: F401  (the Discover fixture)
from test_mac_identity import FakeDev, make_plugin
from test_v400_live_link import FULL
from test_v400_live_link import FakeDev as LinkDev
from test_v440_discovered_devices import world  # noqa: F401  (the Discover world)
from test_webhook_identity import (IP, MINE, OTHER, STRANGER, Devices, Resp,
                                   _cred_rig, _live_rig, listener, own_hooks, plug, plugin_id,  # noqa: F401
                                   rig, warnings, writes)

HEALTHY_IP = "192.168.1.60"


def _healthy():
    return plug(dev_id=9, ip=HEALTHY_IP, mac="AABBCC000060")


# ── N1: a Shelly with a password, found by Discover ─────────────────────────

LOCKED = "192.168.1.45"
PLUS2PM = {"app": "Plus2PM", "model": "SNSW-102P16EU", "gen": 2, "name": "",
           "mac": "AABBCC000045", "auth_en": True}


def _locked_world(world, info, unknown_app=False):
    p, devices, created, logged = world
    asked = []

    def _rget(url, params=None, timeout=None, creds=None):
        asked.append(url.split("/rpc/", 1)[-1])
        host = url.split("//", 1)[1].split("/", 1)[0]
        if host != LOCKED:
            raise ConnectionError("no route")
        if "Shelly.GetDeviceInfo" in url:
            return Resp(200, info)            # always answered without a sign-in
        return Resp(401, {})                  # everything else wants the password
    p._rget = _rget
    p._existing_device_ips = lambda: set()
    p._existing_device_macs = lambda: {}
    return p, created, logged, asked


def _scan_one(p):
    p._discover_thread("192.168.1")


def test_a_locked_plus_2pm_with_no_profile_is_not_made_into_two_relays(world):
    p, created, logged, asked = _locked_world(world, dict(PLUS2PM))
    _scan_one(p)
    assert created == [], "nothing is created as the wrong type"
    lines = [m for _l, m in logged if LOCKED in m]
    assert any("has a password set" in m and "Add it by hand" in m for m in lines), lines


def test_a_locked_plus_2pm_in_cover_profile_is_one_cover(world):
    p, created, _logged, asked = _locked_world(world, {**PLUS2PM, "profile": "cover"})
    _scan_one(p)
    assert [c["type"] for c in created] == ["shellyCover"]
    assert "Cover.GetStatus?id=0" not in asked, "the profile settles it, no probe"


def test_a_profile_of_switch_is_relays_without_a_probe(plugin_mod):
    p = make_plugin(plugin_mod)
    p._rget = lambda *a, **k: pytest.fail("no probe when the profile is given")
    assert p._is_cover_mode(LOCKED, {"profile": "switch"}) is False
    assert p._is_cover_mode(LOCKED, {"profile": "cover"}) is True


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_cover_probe_is_unknown_not_no(plugin_mod, status):
    p = make_plugin(plugin_mod)
    p._rget = lambda *a, **k: Resp(status, {})
    why = []
    assert p._is_cover_mode(LOCKED, {}, why) is None and why == ["sign-in"]
    p._rget = lambda *a, **k: Resp(404, {})
    assert p._is_cover_mode(LOCKED, {}) is False, "a real 'no' is still a no"


def test_the_discovered_list_says_a_locked_shelly_needs_adding_by_address(world):
    p, _created, _logged, _asked = _locked_world(world, dict(PLUS2PM))
    entry = p._remember_shelly(LOCKED, dict(PLUS2PM), "Plus 2PM", True, "shellyRelay", 2)
    assert entry["needs_sign_in"] and entry["specs"] == []
    rows = p.getDiscoveredShellys()
    assert any("has a password" in label for _k, label in rows), rows


def test_an_unknown_locked_shelly_is_skipped_with_the_reason(world):
    p, _created, logged, _asked = _locked_world(world, {**PLUS2PM, "app": "NewThing"})
    assert p._classify_shelly(LOCKED, {**PLUS2PM, "app": "NewThing"}) is None
    assert any("has a password set" in m for _l, m in logged)


def test_a_locked_meter_probe_is_unknown_not_no_meter(world, plugin_mod, monkeypatch):
    p, _created, logged, _asked = _locked_world(world, {**PLUS2PM, "app": "NewThing"})

    def _rget(url, params=None, timeout=None, creds=None):
        if "Shelly.GetConfig" in url:
            return Resp(200, {"switch:0": {}, "sys": {}})
        return Resp(401, {})
    p._rget = _rget
    assert p._classify_shelly(LOCKED, {**PLUS2PM, "app": "NewThing"}) is None
    assert any("has a password set" in m for _l, m in logged)


# ── N2 and M03: the bound set ────────────────────────────────────────────────

class _CountingDevices(Devices):
    def __init__(self, devs):
        super().__init__(devs)
        self.walks = 0

    def iter(self, *a, **k):
        self.walks += 1
        return super().iter(*a, **k)


def _bound_rig(plugin_mod, monkeypatch, devs):
    p, _fake = _cred_rig(plugin_mod, monkeypatch, devs, {})
    counting = _CountingDevices(devs)
    monkeypatch.setattr(plugin_mod.indigo, "devices", counting, raising=False)
    return p, counting


def test_the_bound_set_is_walked_once_for_many_requests(plugin_mod, monkeypatch):
    p, devices = _bound_rig(plugin_mod, monkeypatch, [plug(), _healthy()])
    for _ in range(50):
        assert p._is_bound_address(IP) and not p._is_bound_address(STRANGER)
    assert devices.walks == 1


def test_the_bound_set_is_walked_again_after_its_time(plugin_mod, monkeypatch):
    p, devices = _bound_rig(plugin_mod, monkeypatch, [plug()])
    clock = [1000.0]
    monkeypatch.setattr(plugin_mod.time, "time", lambda: clock[0])
    p._is_bound_address(IP)
    clock[0] += plugin_mod.BOUND_SET_SECS + 0.1
    p._is_bound_address(IP)
    assert devices.walks == 2


def test_a_flag_counts_at_once(plugin_mod, monkeypatch):
    dev = plug()
    p, _devices = _bound_rig(plugin_mod, monkeypatch, [dev])
    assert p._is_bound_address(IP)
    p._flag_identity_bad(dev.id, IP, OTHER)
    assert not p._is_bound_address(IP)
    p._identity_cleared(dev)
    assert p._is_bound_address(IP)


def test_an_address_written_counts_at_once(plugin_mod, monkeypatch):
    dev = plug()
    p, _devices = _bound_rig(plugin_mod, monkeypatch, [dev])
    assert p._is_bound_address(IP)
    p._update_props(dev, {"ip_address": STRANGER})
    assert p._is_bound_address(STRANGER) and not p._is_bound_address(IP)


def test_a_device_start_or_stop_drops_the_set(plugin_mod, monkeypatch):
    dev = plug()
    p, devices = _bound_rig(plugin_mod, monkeypatch, [dev])
    dev.stateListOrDisplayStateIdChanged = lambda: None
    p._sensor_display = lambda d: d
    p._keep_churn_out_of_sql_logger = lambda d: None
    p._sync_live_state = lambda d, now=None, stopped=False: None
    p._started_ip, p._restarted = {}, set()
    monkeypatch.setattr(plugin_mod.threading, "Thread",
                        lambda target=None, args=(), daemon=None:
                        type("T", (), {"start": lambda self: None})())
    assert p._is_bound_address(IP) and not p._is_bound_address(STRANGER)
    dev.pluginProps["ip_address"] = STRANGER          # Indigo saved the dialog
    p.deviceStartComm(dev)
    assert p._is_bound_address(STRANGER) and not p._is_bound_address(IP), "at once"
    dev.enabled = False
    p.deviceStopComm(dev)
    assert not p._is_bound_address(STRANGER), "at once"
    assert devices.walks == 3


def test_a_disabled_devices_address_is_not_bound(plugin_mod, monkeypatch):
    dev = plug()
    dev.enabled = False
    p, fake = _cred_rig(plugin_mod, monkeypatch, [dev], {IP: {"output": True}})
    assert p._is_bound_address(IP) is False
    p._rget(f"http://{IP}/rpc/Switch.GetStatus?id=0")
    assert fake.calls[-1][1] is None, "no sign-in to a disabled device's address"


def test_a_bound_device_still_gets_the_sign_in_and_the_same_request(plugin_mod, monkeypatch):
    dev = plug()
    p, fake = _cred_rig(plugin_mod, monkeypatch, [dev], {IP: {"output": True}})
    p._rget(f"http://{IP}/rpc/Switch.GetStatus?id=0")
    url, auth = fake.calls[0]
    assert url == f"http://{IP}/rpc/Switch.GetStatus?id=0" and auth.username == "made-up-user"


# ── N5: HTTPS learnt only for a host that is ours ────────────────────────────

class _Redirect:
    def __init__(self, url):
        self.status_code = 308
        self.headers = {"Location": url.replace("http://", "https://")}


@pytest.mark.parametrize("signed_in", [True, False])
def test_a_probe_redirect_from_a_host_that_is_not_ours_is_not_remembered(
        plugin_mod, monkeypatch, signed_in):
    dev = plug()
    p, _fake = _cred_rig(plugin_mod, monkeypatch, [dev], {})
    if not signed_in:
        p.shelly_user = p.shelly_pass = ""
    monkeypatch.setattr(plugin_mod, "log", lambda *a, **k: None)

    def get(url, **_k):
        return _Redirect(url) if url.startswith("http://") else Resp(200, {"mac": OTHER})
    monkeypatch.setattr(plugin_mod.requests, "get", get)
    p._rget(f"http://{STRANGER}/rpc/Shelly.GetDeviceInfo")
    assert p._https_hosts == set()
    p._rget(f"http://{IP}/rpc/Shelly.GetDeviceInfo")
    assert p._https_hosts == {IP}, "our own device is still remembered"


# ── N3: a MAC read that nothing answered is not stamped ──────────────────────

def test_a_device_with_no_mac_learns_it_the_first_time_it_answers(plugin_mod, monkeypatch):
    monkeypatch.setattr(plugin_mod, "log", lambda *a, **k: None)
    dev = plug(mac="")
    monkeypatch.setattr(plugin_mod.indigo, "devices", Devices([dev]), raising=False)
    p = make_plugin(plugin_mod)
    p._stopping = False
    answers = [None, MINE]
    p._read_device_mac = lambda ip, creds=None: answers.pop(0)
    assert p._learn_mac(dev, IP) == ""
    assert dev.id not in p._mac_verified, "no answer, no stamp"
    assert p._learn_mac(dev, IP) == MINE
    assert dev.pluginProps["mac_address"] == MINE and dev.id in p._mac_verified


def test_an_answer_without_a_mac_is_still_stamped(plugin_mod, monkeypatch):
    dev = plug(mac="")
    monkeypatch.setattr(plugin_mod.indigo, "devices", Devices([dev]), raising=False)
    p = make_plugin(plugin_mod)
    reads = []
    p._read_device_mac = lambda ip, creds=None: reads.append(ip) or ""
    p._learn_mac(dev, IP)
    p._learn_mac(dev, IP)
    assert reads == [IP], "an answer is throttled as before"


def test_hooks_at_start_wait_for_the_first_answer_not_an_interval(plugin_mod, monkeypatch):
    dev = plug(mac="")
    p, _lines = rig(plugin_mod, monkeypatch, [dev, _healthy()],
                    hooks_at={HEALTHY_IP: own_hooks(9)})
    assert p._hooks_gate(dev, IP) == "unverified"       # off at start: nothing answered
    p._read_device_mac = lambda ip, creds=None: MINE     # back a moment later
    assert p._hooks_gate(dev, IP) == "ok"
    assert writes(p, HEALTHY_IP) == []


# ── N4: a device that sends from another address with its own MAC ────────────

NEW_IP = "192.168.1.51"


def test_a_device_at_another_address_is_moved_there_with_its_channels(plugin_mod, monkeypatch):
    ch1 = plug(dev_id=1)
    ch2 = plug(dev_id=2)
    ch2.pluginProps["channel_id"] = "1"
    healthy = _healthy()
    p, lines = rig(plugin_mod, monkeypatch, [ch1, ch2, healthy],
                   macs_at={NEW_IP: MINE, HEALTHY_IP: "AABBCC000060"},
                   hooks_at={NEW_IP: own_hooks(1), HEALTHY_IP: own_hooks(9)})
    p._check_foreign_sender(ch1, NEW_IP)
    assert ch1.pluginProps["ip_address"] == NEW_IP and ch2.pluginProps["ip_address"] == NEW_IP
    assert writes(p) == [], "nothing is deleted from the device's own Shelly"
    info = [m for lvl, m in lines if lvl == "INFO"]
    assert len(info) == 1 and NEW_IP in info[0] and "updated from" in info[0]
    assert p._webhook_source_ok(ch1, NEW_IP), "its events are accepted from now on"
    p._check_foreign_sender(ch1, NEW_IP)
    assert len([m for lvl, m in lines if lvl == "INFO"]) == 1, "said once"
    assert healthy.pluginProps["ip_address"] == HEALTHY_IP and writes(p, HEALTHY_IP) == []


def test_an_address_another_shelly_holds_is_not_taken(plugin_mod, monkeypatch):
    dev = plug(dev_id=1)
    other = plug(dev_id=2, ip=NEW_IP, mac="AABBCC000077")
    p, lines = rig(plugin_mod, monkeypatch, [dev, other], macs_at={NEW_IP: MINE})
    p._check_foreign_sender(dev, NEW_IP)
    assert dev.pluginProps["ip_address"] == IP and writes(p) == [] and lines == []


def test_nothing_is_moved_once_stopping(plugin_mod, monkeypatch):
    dev = plug(dev_id=1)
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={NEW_IP: MINE})
    p._sender_macs[NEW_IP] = (MINE, time.time())
    p._stopping = True
    asked = []
    p._update_props = lambda *a, **k: asked.append(a)
    p._follow_sender(dev, NEW_IP, MINE)
    assert asked == [] and dev.pluginProps["ip_address"] == IP and dev.prop_writes == []


# ── N7: the removal's outcome is logged after the attempt ────────────────────

def test_a_removal_that_failed_is_not_said_to_be_happening(plugin_mod, monkeypatch):
    dev = plug()
    healthy = _healthy()
    p, lines = rig(plugin_mod, monkeypatch, [dev, healthy, plug(dev_id=3, ip=STRANGER, mac=OTHER)],
                   macs_at={STRANGER: OTHER}, hooks_at={HEALTHY_IP: own_hooks(9)})
    real = p._rget

    def _rget(url, **k):
        if STRANGER in url and "Webhook.List" in url:
            raise ConnectionError("dropped")
        return real(url, **k)
    p._rget = _rget
    p._check_foreign_sender(dev, STRANGER)
    said = warnings(lines)
    assert len(said) == 1 and "being removed" not in said[0] and "could not be removed" in said[0]
    assert writes(p, HEALTHY_IP) == []


def test_a_removal_that_worked_is_said_once_with_its_count(plugin_mod, monkeypatch):
    dev = plug()
    p, lines = rig(plugin_mod, monkeypatch, [dev, plug(dev_id=3, ip=STRANGER, mac=OTHER), _healthy()],
                   macs_at={STRANGER: OTHER}, hooks_at={STRANGER: own_hooks(dev.id),
                                                        HEALTHY_IP: own_hooks(9)})
    p._check_foreign_sender(dev, STRANGER)
    said = warnings(lines)
    assert len(said) == 1 and "five webhooks" in said[0] and "now removed" in said[0]
    assert "being removed" not in said[0]
    assert [lvl for lvl, _m in lines] == ["WARNING"], "no second line for the same removal"
    assert writes(p, HEALTHY_IP) == []


# ── N6: one poll per relay until the full status arrives ─────────────────────

def test_power_deltas_with_no_full_status_ask_for_one_poll(plugin_mod, monkeypatch):
    dev = LinkDev(1, "Test Plug")
    host = _relay_host(plugin_mod, monkeypatch, dev)
    host._link_poll_waiting = set()
    t = 1000.0
    for _ in range(20):
        host._on_link_message(LINK_IP, POWER_ONLY)
        host._apply_link_updates(t)
        t += 31
    assert host.polled == [1], "one poll, not one per delta window"
    host._on_link_message(LINK_IP, FULL)             # the full status arrives
    assert 1 not in host._link_poll_waiting
    host._link_down(LINK_IP)
    host._on_link_message(LINK_IP, POWER_ONLY)       # a new link, nothing held
    host._apply_link_updates(t + 100)
    assert host.polled == [1, 1], "a new wait asks for its own one poll"


# ── N8: the mutations the audit left alive ───────────────────────────────────

def test_m14_a_bluetooth_post_for_a_flagged_gateway_is_dropped(plugin_mod, monkeypatch, listener):
    gateway = plug(ip="127.0.0.1")
    button = FakeDev(dev_id=3, name="Test Button", type_id="shellyBluButton", ip="127.0.0.1")
    button.pluginId = plugin_id()
    p, _lines = _live_rig(plugin_mod, monkeypatch, [gateway, button])
    applied = []
    p._process_blu_event = lambda dev, payload: applied.append(dev.id)
    port = listener(p)

    def post():
        req = urllib.request.Request(f"http://127.0.0.1:{port}/shellyBluEvent?devId=3",
                                     data=json.dumps({"event": "single_push", "idx": 1}).encode(),
                                     method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status
    assert post() == 200 and applied == [3], "unflagged: applied"
    p._flag_identity_bad(gateway.id, "127.0.0.1", OTHER)
    assert post() == 200 and applied == [3], "flagged gateway: answered, not applied"
    assert p.requests == []


def test_m33_discover_moves_no_sibling_once_stopping(scan):  # noqa: F811
    p, devices, _lines = scan
    ch1 = FakeDev(dev_id=1, name="Porch Relay Ch1", mac="AABBCC000041", ip="192.168.1.141",
                  states={"deviceOnline": True})
    ch2 = FakeDev(dev_id=2, name="Porch Relay Ch2", mac="AABBCC000041", ip="192.168.1.141",
                  channel="1", states={"deviceOnline": True})
    devices += [ch1, ch2]
    _stop_after_the_lock(p)
    p._existing_device_macs = lambda: {"AABBCC000041": ch1}
    real = p._devices_with_mac

    def siblings(*a, **k):
        p._stopping = True                    # stops as the move begins
        return real(*a, **k)
    p._devices_with_mac = siblings
    p._discover_thread("192.168.1")
    assert p.props_calls == [] and ch1.prop_writes == [] and ch2.prop_writes == []


def test_m34_discover_backfills_no_mac_once_stopping(scan):  # noqa: F811
    p, devices, _lines = scan
    dev = FakeDev(dev_id=1, name="Kettle", ip="192.168.1.40", states={"deviceOnline": True})
    devices.append(dev)
    _stop_after_the_lock(p)
    p._discover_thread("192.168.1")
    assert p.props_calls == [] and "mac_address" not in dev.pluginProps


def _stop_after_the_lock(p):
    """The plugin stops after Discover took the create lock and checked,
    while it re-reads the device lists: the next write must not be asked."""
    real_macs = p._existing_device_macs
    calls = {"n": 0}

    def macs():
        calls["n"] += 1
        if calls["n"] > 1:
            p._stopping = True
        return real_macs()
    p._existing_device_macs = macs
    p.props_calls = []
    real_update = p._update_props

    def spy(*a, **k):
        p.props_calls.append(a)
        return real_update(*a, **k)
    p._update_props = spy


def test_m39_the_sender_mac_is_read_again_once_its_time_is_up(plugin_mod, monkeypatch):
    p, _lines = rig(plugin_mod, monkeypatch, [plug()], macs_at={STRANGER: OTHER})
    clock = [5000.0]
    monkeypatch.setattr(plugin_mod.time, "time", lambda: clock[0])
    assert p._sender_mac(STRANGER) == OTHER
    assert p._sender_mac(STRANGER) == OTHER
    reads = [r for r in p.requests if r[1] == "Shelly.GetDeviceInfo"]
    assert len(reads) == 1, "kept"
    clock[0] += plugin_mod.SENDER_MAC_TTL + 1
    p._sender_mac(STRANGER)
    reads = [r for r in p.requests if r[1] == "Shelly.GetDeviceInfo"]
    assert len(reads) == 2, "read again once its time is up"


@pytest.mark.parametrize("gate,lines_wanted", [("noanswer", True), ("unverified", True),
                                               ("flagged", False)])
def test_m40_an_asleep_sensor_is_told_what_to_set_by_hand(plugin_mod, monkeypatch, gate, lines_wanted):
    sensor = FakeDev(dev_id=5, name="Test Sensor", type_id="shellyHT", ip=IP, mac=MINE)
    sensor.pluginId = plugin_id()
    p, lines = rig(plugin_mod, monkeypatch, [sensor, _healthy()],
                   hooks_at={HEALTHY_IP: own_hooks(9)})
    p._hooks_gate = lambda dev, ip: gate
    p._listener_down = False
    p._configure_webhooks_locked(sensor) if hasattr(p, "_configure_webhooks_locked") else \
        p._configure_webhooks(sensor)
    by_hand = [m for _l, m in lines if "Manually configure the device to POST to" in m]
    assert bool(by_hand) is lines_wanted
    assert writes(p) == []


def test_m41_a_bluetooth_repair_waits_for_the_gate(plugin_mod, monkeypatch):
    gateway = plug()
    button = FakeDev(dev_id=3, name="Test Button", type_id="shellyBluButton", ip=IP,
                     props={"bthome_id": "200"})
    button.pluginId = plugin_id()
    healthy = _healthy()
    # The button first, so its own check meets the gate before the
    # gateway's check could flag the address.
    p, _lines = rig(plugin_mod, monkeypatch, [button, gateway, healthy],
                    macs_at={IP: OTHER, HEALTHY_IP: "AABBCC000060"},
                    hooks_at={IP: [], HEALTHY_IP: own_hooks(9)})
    p.webhook_repair_fails = {}
    repaired = []
    p._configure_blu_webhooks = lambda ip, dev: repaired.append(dev.id)
    p._check_webhook_health()
    assert repaired == [], "a different Shelly answers at the gateway: no repair is started"
    assert writes(p) == []


def test_m48_a_link_dropping_while_stopping_changes_nothing(plugin_mod, monkeypatch):
    dev = LinkDev(1, "Test Plug")
    host = _relay_host(plugin_mod, monkeypatch, dev)
    host._on_link_message(LINK_IP, FULL)
    held = dict(host._link_status)
    host.last_polled = {1: 1234.0}
    host._stopping = True
    host._link_down(LINK_IP)
    assert host._link_status == held and host.last_polled == {1: 1234.0}



def test_m41_a_bluetooth_repair_still_runs_for_a_confirmed_gateway(plugin_mod, monkeypatch):
    gateway = plug()
    button = FakeDev(dev_id=3, name="Test Button", type_id="shellyBluButton", ip=IP,
                     props={"bthome_id": "200"})
    button.pluginId = plugin_id()
    p, _lines = rig(plugin_mod, monkeypatch, [gateway, button], macs_at={IP: MINE},
                    hooks_at={IP: []})
    p.webhook_repair_fails = {}
    repaired = []
    p._configure_blu_webhooks = lambda ip, dev: repaired.append(dev.id)
    p._check_webhook_health()
    assert repaired == [3], "the same path, with the gateway confirmed, repairs"
