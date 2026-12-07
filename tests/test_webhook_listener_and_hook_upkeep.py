#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_listener_and_hook_upkeep.py
# Description: The webhook listener and the upkeep of the hooks it serves. A
#              quiet or broken client is dropped without an Error; rubbish
#              sent to the port gets a 400 and one warning an hour; nan and
#              inf are not readings. A delete the Shelly refuses is not logged
#              as done. Covers carry one URL per event. A port that cannot be
#              bound is retried slowly and no hook is written until it is up.
#              A partly missing BLU set is repaired. A changed server address
#              re-points the hooks at once. Beside each, a healthy, unchanged
#              plug gets no Webhook.Create, Webhook.Update or Webhook.Delete.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import http.client
import socket
import time

import pytest

import test_webhook_identity as _wi
from test_mac_identity import FakeDev

IP, MINE, SERVER, PORT = _wi.IP, _wi.MINE, _wi.SERVER, _wi.PORT
GW = "192.168.1.60"
listener = _wi.listener


class Dev(FakeDev):
    def updateStatesOnServer(self, kv):
        for item in kv:
            self.updateStateOnServer(item["key"], item["value"])


def errors(lines):
    return [m for lvl, m in lines if lvl == "ERROR"]


def healthy_rig(plugin_mod, monkeypatch, extra=(), threads="run", **kw):
    """A rig with a healthy plug in it (all hooks present, MAC confirmed),
    plus any extra devices."""
    good = _wi.plug(dev_id=1)
    devs = [good, *extra]
    macs = {IP: MINE, **kw.pop("macs_at", {})}
    hooks = {IP: _wi.own_hooks(good.id), **kw.pop("hooks_at", {})}
    p, lines = _wi.rig(plugin_mod, monkeypatch, devs, macs_at=macs, hooks_at=hooks,
                       threads=threads)
    p._mac_verified[good.id] = time.time()
    p._apply_switch_settings = lambda d: None
    return p, lines, good


# ── the listener: timeouts and rubbish (findings 49, 50, 51) ─────────────────

def test_a_client_that_sends_nothing_is_dropped(plugin_mod, monkeypatch, listener):
    monkeypatch.setattr(plugin_mod, "LISTENER_TIMEOUT_SECS", 0.5)
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch, threads="real")
    port = listener(p)
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        started = time.time()
        assert sock.recv(100) == b""               # the server hung up
        assert time.time() - started < 4
    finally:
        sock.close()
    assert errors(lines) == [] and _wi.warnings(lines) == []


def test_a_post_whose_body_never_arrives_is_dropped_quietly(plugin_mod, monkeypatch, listener):
    monkeypatch.setattr(plugin_mod, "LISTENER_TIMEOUT_SECS", 0.5)
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch, threads="real")
    port = listener(p)
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        sock.sendall(b"POST /shellyBluEvent?devId=7 HTTP/1.1\r\nHost: x\r\n"
                     b"Content-Length: 100\r\n\r\n{\"event\"")
        assert sock.recv(100) == b""
    finally:
        sock.close()
    assert errors(lines) == [] and _wi.warnings(lines) == []
    assert _wi.writes(p) == []


def _post(port, path, body):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
        return conn.getresponse().status
    finally:
        conn.close()


def blu(dev_id=20, ip="127.0.0.1", type_id="shellyBluButton", bthome_id=200):
    dev = Dev(dev_id=dev_id, name=f"Test Button {dev_id}", type_id=type_id, ip=ip,
              props={"bthome_id": bthome_id},
              states={"deviceOnline": True, "pressCount": 0})
    dev.pluginId = _wi.plugin_id()
    return dev


def test_a_body_that_is_not_an_object_is_a_400_warned_once_an_hour(plugin_mod, monkeypatch, listener):
    button = blu()
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch, extra=[button], threads="real")
    port = listener(p)
    for body in ("[1, 2]", "not json", "[]"):
        assert _post(port, f"/shellyBluEvent?devId={button.id}", body) == 400
    assert len(_wi.warnings(lines)) == 1 and errors(lines) == []
    assert "at most once an hour" in _wi.warnings(lines)[0]
    assert button.state_writes == [] and _wi.writes(p) == []


def test_a_press_with_an_unreadable_button_number_is_a_400_and_writes_nothing(
        plugin_mod, monkeypatch, listener):
    button = blu(type_id="shellyBluRC4")
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch, extra=[button], threads="real")
    fired = []
    p._fire_trigger = lambda *a: fired.append(a)
    port = listener(p)
    for body in ('{"event": "single_push", "idx": "x"}',
                 '{"event": "single_push", "idx": NaN}',
                 '{"event": "single_push", "idx": 1.5}',
                 '{"event": 5, "idx": 1}'):
        assert _post(port, f"/shellyBluEvent?devId={button.id}", body) == 400
    assert button.state_writes == [] and fired == []
    assert len(_wi.warnings(lines)) == 1 and errors(lines) == []
    assert _post(port, f"/shellyBluEvent?devId={button.id}",
                 '{"event": "single_push", "idx": 2, "batteryPct": Infinity, "rssi": NaN}') == 200
    assert ("lastButton", 2) in button.state_writes and len(fired) == 1
    assert not any(k in ("batteryPct", "rssi") for k, _v in button.state_writes)


def test_a_fault_handling_a_get_is_a_warning_not_an_error(plugin_mod, monkeypatch, listener):
    dev = _wi.plug(dev_id=3, ip="127.0.0.1")
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch, extra=[dev], threads="real")

    def broken(*_a):
        raise ValueError("made-up fault")
    p._apply_webhook_event = broken
    port = listener(p)
    for _ in range(3):
        assert _wi._get(port, f"/shellyEvent?devId={dev.id}&type=switch&state=on") == 500
    assert errors(lines) == [] and len(_wi.warnings(lines)) == 1


@pytest.mark.parametrize("raw", ["nan", "NaN", "inf", "-inf", "Infinity"])
def test_nan_and_inf_are_not_readings(plugin_mod, raw):
    assert plugin_mod.Plugin._qp_float({"tC": [raw]}, "tC") is None
    assert plugin_mod.Plugin._qp_float({"tC": ["21.5"]}, "tC") == 21.5


def test_an_ht_event_with_nan_writes_only_the_good_values(plugin_mod, monkeypatch):
    sensor = Dev(dev_id=4, name="Test HT", type_id="shellyHT", ip="192.168.1.70")
    p, _lines, _good = healthy_rig(plugin_mod, monkeypatch, extra=[sensor])
    p._mirror_states = lambda *a: None
    p._apply_webhook_event(sensor, {"type": ["ht"], "tC": ["nan"], "humidity": ["inf"],
                                    "battery": ["150"]})
    assert sensor.state_writes == [("batteryPct", 100)]


@pytest.mark.parametrize("raw,want", [(55, 55), (55.7, 55), (-3, 0), (250, 100),
                                      (float("nan"), None), (float("inf"), None),
                                      (True, None), (None, None), ("x", None)])
def test_battery_percent(plugin_mod, raw, want):
    assert plugin_mod.battery_percent(raw) == want


# ── a refused delete is not "Removed" (finding 52) ───────────────────────────

def _refuse_deletes(p, body=None, status=200):
    real = p._rget

    def _rget(url, params=None, timeout=None, creds=None):
        if url.endswith("/rpc/Webhook.Delete"):
            host = url.split("//", 1)[1].split("/", 1)[0]
            p.requests.append((host, "Webhook.Delete", params, creds))
            return _wi.Resp(status, body if body is not None
                            else {"code": -105, "message": "made-up refusal"})
        return real(url, params=params, timeout=timeout, creds=creds)
    p._rget = _rget


def test_a_refused_delete_is_warned_once_and_not_logged_as_removed(plugin_mod, monkeypatch):
    stale = _wi.own_hooks(1) + [{"id": 9, "event": "switch.on", "cid": 0,
                                 "urls": [_wi._hook_url(999, "type=switch&state=on")]}]
    p, lines, good = healthy_rig(plugin_mod, monkeypatch, hooks_at={IP: stale})
    _refuse_deletes(p)
    for _ in range(2):
        p._configure_webhooks(good)
    assert [r[2]["id"] for r in _wi.writes(p)] == [9, 9]
    assert not any("Removed" in m for _l, m in lines)
    assert len([m for m in _wi.warnings(lines) if "did not remove" in m]) == 1


@pytest.mark.parametrize("status,body", [(500, {}), (200, {"code": -1})])
def test_remove_hooks_for_counts_only_confirmed_deletes(plugin_mod, monkeypatch, status, body):
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch,
                                  macs_at={_wi.STRANGER: _wi.OTHER},
                                  hooks_at={_wi.STRANGER: _wi.own_hooks(1)})
    _refuse_deletes(p, body=body, status=status)
    p._remove_hooks_for(_wi.STRANGER, 1)
    assert len(_wi.writes(p, _wi.STRANGER)) == 5
    assert not any("Removed" in m for _l, m in lines)


def test_a_confirmed_delete_is_still_logged_as_removed(plugin_mod, monkeypatch):
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch,
                                  macs_at={_wi.STRANGER: _wi.OTHER},
                                  hooks_at={_wi.STRANGER: _wi.own_hooks(1)})
    p._remove_hooks_for(_wi.STRANGER, 1)
    assert any("Removed 5 stray" in m for _l, m in lines)
    assert _wi.writes(p, IP) == []


# ── covers: one URL per event (findings 53, 121) ─────────────────────────────

def cover(dev_id=5, ip="192.168.1.55", mac="AABBCC000055"):
    dev = FakeDev(dev_id=dev_id, name="Test Cover", type_id="shellyCover", ip=ip, mac=mac,
                  states={"deviceOnline": True})
    dev.pluginId = _wi.plugin_id()
    return dev


def _cover_hooks(dev_id, events=("open", "close", "stopped")):
    return [{"id": 10 + i, "event": f"cover.{e}", "cid": 0,
             "urls": [_wi._hook_url(dev_id, f"type=cover_change&event={e}")]}
            for i, e in enumerate(events)]


def _cover_rig(plugin_mod, monkeypatch, hooks):
    c = cover()
    p, lines, good = healthy_rig(plugin_mod, monkeypatch, extra=[c],
                                 macs_at={c.pluginProps["ip_address"]: "AABBCC000055"},
                                 hooks_at={c.pluginProps["ip_address"]: hooks})
    p._mac_verified[c.id] = time.time()
    return p, lines, good, c


def test_a_cover_with_all_three_hooks_gets_no_write(plugin_mod, monkeypatch):
    p, _lines, good, c = _cover_rig(plugin_mod, monkeypatch, _cover_hooks(5))
    assert p._configure_webhooks(c) is True
    p._configure_webhooks(good)
    p._check_webhook_health()
    assert _wi.writes(p) == []


def test_a_cover_missing_one_hook_gets_just_that_one(plugin_mod, monkeypatch):
    p, _lines, good, c = _cover_rig(plugin_mod, monkeypatch, _cover_hooks(5, ("open", "close")))
    p._configure_webhooks(c)
    p._configure_webhooks(good)
    made = _wi.writes(p)
    assert [(r[1], r[2]["event"]) for r in made] == [("Webhook.Create", "cover.stopped")]
    assert "event=stopped" in made[0][2]["urls"]


def test_an_old_single_url_cover_set_is_replaced(plugin_mod, monkeypatch):
    old = [{"id": 10 + i, "event": f"cover.{e}", "cid": 0,
            "urls": [_wi._hook_url(5, "type=cover_change")]}
           for i, e in enumerate(("open", "close", "stopped"))]
    p, _lines, good, c = _cover_rig(plugin_mod, monkeypatch, old)
    p._configure_webhooks(c)
    p._configure_webhooks(good)
    made = _wi.writes(p)
    assert sorted(r[2]["id"] for r in made if r[1] == "Webhook.Delete") == [10, 11, 12]
    assert sorted(r[2]["event"] for r in made if r[1] == "Webhook.Create") == \
        ["cover.close", "cover.open", "cover.stopped"]
    assert _wi.writes(p, IP) == []


# ── a port that cannot be bound (finding 54) ─────────────────────────────────

@pytest.fixture
def blocked_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    yield sock
    sock.close()


def test_while_the_listener_is_down_no_hook_is_written(plugin_mod, monkeypatch, blocked_port):
    missing = _wi.plug(dev_id=2, ip="192.168.1.52", mac="AABBCC000052")
    p, lines, good = healthy_rig(plugin_mod, monkeypatch, extra=[missing],
                                 macs_at={"192.168.1.52": "AABBCC000052"},
                                 hooks_at={"192.168.1.52": []})
    p._mac_verified[missing.id] = time.time()
    p.webhook_port = blocked_port.getsockname()[1]
    assert p._start_webhook_server(host="127.0.0.1") is False
    assert len(errors(lines)) == 1
    assert "Could not start webhook listener on port" in errors(lines)[0]
    assert p._configure_webhooks(missing) is False and p._configure_webhooks(good) is False
    p._check_webhook_health()
    assert p.requests == []
    # Not tried again before its wait, then tried and said only once.
    p._retry_listener(time.time())
    assert p._listener_tries == 1
    p._retry_listener(time.time() + 301)
    assert p._listener_tries == 2 and len(errors(lines)) == 1
    assert p.requests == []


def test_the_retry_wait_grows_after_a_dozen_tries(plugin_mod, monkeypatch, blocked_port):
    p, _lines, _good = healthy_rig(plugin_mod, monkeypatch)
    p.webhook_port = blocked_port.getsockname()[1]
    p._start_webhook_server(host="127.0.0.1")
    assert 290 < p._listener_retry_at - time.time() <= 300
    p._listener_tries = 11
    p._start_webhook_server(host="127.0.0.1")
    assert 1790 < p._listener_retry_at - time.time() <= 1800


def test_once_the_port_frees_the_hooks_are_set_up_and_a_healthy_plug_is_only_read(
        plugin_mod, monkeypatch, blocked_port):
    missing = _wi.plug(dev_id=2, ip="192.168.1.52", mac="AABBCC000052")
    port = blocked_port.getsockname()[1]
    # The healthy plug's hooks already name the port the listener will get.
    good_hooks = [dict(h, urls=[u.replace(f":{PORT}/", f":{port}/") for u in h["urls"]])
                  for h in _wi.own_hooks(1)]
    p, lines, good = healthy_rig(plugin_mod, monkeypatch, extra=[missing], threads="real",
                                 macs_at={"192.168.1.52": "AABBCC000052"},
                                 hooks_at={"192.168.1.52": [], IP: good_hooks})
    p._mac_verified[missing.id] = time.time()
    p.webhook_port = port
    p._start_webhook_server(host="127.0.0.1")
    blocked_port.close()
    try:
        p._retry_listener(time.time() + 301)
        assert p.webhook_server is not None and p._listener_down is False
        deadline = time.time() + 5
        while time.time() < deadline and len(_wi.writes(p)) < 5:
            time.sleep(0.05)
        time.sleep(0.2)
        assert [r[1] for r in _wi.writes(p, "192.168.1.52")] == ["Webhook.Create"] * 5
        assert _wi.writes(p, IP) == []
        assert any("at last" in m for _l, m in lines)
    finally:
        if p.webhook_server is not None:
            p.webhook_server.shutdown()
            p.webhook_server.server_close()


def test_the_reset_webhooks_menu_says_why_it_did_nothing(plugin_mod, monkeypatch):
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch)
    p._listener_down = True
    p._menu_reset_webhooks_body()
    assert p.requests == [] and len(_wi.warnings(lines)) == 1


# ── BLU: the whole set is judged (finding 55) ────────────────────────────────

def _blu_hooks(dev_id, bthome_id, events):
    url = f"http://{SERVER}:{PORT}/shellyBluEvent?devId={dev_id}"
    return [{"id": 30 + i, "event": f"bthomedevice.{e}", "cid": bthome_id, "urls": [url]}
            for i, e in enumerate(events)]


@pytest.mark.parametrize("events,created", [
    (("single_push", "double_push", "long_push"), []),
    (("single_push", "double_push"), ["bthomedevice.long_push"]),
])
def test_the_health_check_repairs_a_partly_missing_blu_set(plugin_mod, monkeypatch,
                                                            events, created):
    button = blu(ip=GW)
    gw_hooks = _blu_hooks(button.id, 200, events)
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch, extra=[button],
                                  macs_at={GW: "AABBCC000060"}, hooks_at={GW: gw_hooks})
    p._check_webhook_health()
    assert [r[2]["event"] for r in _wi.writes(p)] == created
    assert _wi.writes(p, IP) == []
    assert any("need repair" in m for _l, m in lines) == bool(created)


def test_the_blu_check_writes_nothing_when_the_list_is_not_read(plugin_mod, monkeypatch):
    button = blu(ip=GW)
    p, _lines, _good = healthy_rig(plugin_mod, monkeypatch, extra=[button],
                                   macs_at={GW: "AABBCC000060"}, hooks_at={GW: []})
    real, lists = p._rget, []

    def _rget(url, params=None, timeout=None, creds=None):
        # The check's read fails; a later read (a repair's) would succeed.
        if url.startswith(f"http://{GW}/rpc/Webhook.List") and not lists:
            lists.append(1)
            p.requests.append((GW, "Webhook.List", params, creds))
            return _wi.Resp(503)
        return real(url, params=params, timeout=timeout, creds=creds)
    p._rget = _rget
    p._check_webhook_health()
    assert _wi.writes(p) == []


# ── the server address changes in Configure (findings 115, 139) ──────────────

NEW = "192.168.1.10"


def _prefs_rig(plugin_mod, monkeypatch, secrets_ip=""):
    monkeypatch.setattr(plugin_mod, "_SECRETS_INDIGO_IP", secrets_ip)
    p, lines, good = healthy_rig(plugin_mod, monkeypatch)
    p.indigo_log_handler = type("H", (), {"setLevel": lambda self, lvl: None})()
    p._load_price_prefs  = lambda v: None
    p.server_ip = secrets_ip or SERVER
    return p, lines, good


def test_a_new_server_address_re_points_the_hooks_at_once(plugin_mod, monkeypatch):
    p, lines, _good = _prefs_rig(plugin_mod, monkeypatch)
    p.closedPrefsConfigUi({"indigo_server_ip": NEW}, False)
    made = _wi.writes(p)
    assert sorted(r[2]["id"] for r in made if r[1] == "Webhook.Delete") == [1, 2, 3, 4, 5]
    created = [r for r in made if r[1] == "Webhook.Create"]
    assert len(created) == 5 and all(NEW in r[2]["urls"] for r in created)
    assert len([m for _l, m in lines if "address changed" in m]) == 1


@pytest.mark.parametrize("field", [SERVER, f"  {SERVER}"])
def test_the_same_address_saved_again_writes_and_reads_nothing(plugin_mod, monkeypatch, field):
    p, lines, _good = _prefs_rig(plugin_mod, monkeypatch)
    p.closedPrefsConfigUi({"indigo_server_ip": field}, False)
    assert p.requests == []
    assert not any("address changed" in m for _l, m in lines)


def test_a_field_edit_under_a_secrets_address_changes_nothing(plugin_mod, monkeypatch):
    p, _lines, _good = _prefs_rig(plugin_mod, monkeypatch, secrets_ip=SERVER)
    p.closedPrefsConfigUi({"indigo_server_ip": NEW}, False)
    assert p.server_ip == SERVER and p.requests == []


def test_a_cancelled_dialog_and_a_blanked_address_write_nothing(plugin_mod, monkeypatch):
    p, _lines, _good = _prefs_rig(plugin_mod, monkeypatch)
    p.closedPrefsConfigUi({"indigo_server_ip": NEW}, True)
    p.closedPrefsConfigUi({"indigo_server_ip": ""}, False)
    assert p.requests == []


def test_a_second_change_during_a_run_goes_round_once_more_not_in_parallel(
        plugin_mod, monkeypatch):
    p, _lines, _good = _prefs_rig(plugin_mod, monkeypatch)
    runs = []
    p._configure_all_webhooks = lambda: runs.append(p.server_ip) or 0
    p._repoint_running = True
    p._start_repoint_webhooks(SERVER)
    assert runs == [] and p._repoint_again is True
    p._repoint_running = False
    p._start_repoint_webhooks(SERVER)
    assert runs == [SERVER] and p._repoint_running is False
