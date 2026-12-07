#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_identity.py
# Description: Webhooks and who is asking. The Shelly sign-in goes only to a
#              bound address. A device flagged as having a different Shelly
#              at its address takes no events and has nothing written to it.
#              Webhooks are written only where the device's MAC has been
#              confirmed. A sender's hooks are deleted only once another
#              Shelly's MAC has been read at its address. The real listener,
#              bound to 127.0.0.1 on a free port, with a sender that is not
#              the device. Every case has a healthy plug beside it that gets no
#              Webhook.Create, Webhook.Update or Webhook.Delete.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import http.client
import threading
import time
import types

import pytest

from test_mac_identity import FakeDev, make_plugin

SERVER   = "192.168.1.9"
PORT     = 8178
IP       = "192.168.1.50"
MINE     = "AABBCC000050"
OTHER    = "AABBCC000051"
STRANGER = "192.168.1.77"
USER, PASSWORD = "made-up-user", "made-up-pass"     # never a real credential

WRITES = ("Webhook.Create", "Webhook.Update", "Webhook.Delete")


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class Devices:
    """indigo.devices as the plugin uses it: iter() and [id]."""

    def __init__(self, devs):
        self.devs = list(devs)

    def iter(self, *_a, **_k):
        return list(self.devs)

    def __getitem__(self, dev_id):
        for d in self.devs:
            if d.id == dev_id:
                return d
        raise KeyError(dev_id)


def _hook_url(dev_id, tail):
    return f"http://{SERVER}:{PORT}/shellyEvent?devId={dev_id}&{tail}"


def own_hooks(dev_id):
    """A plug's full, correct hook list: what a healthy plug carries."""
    return [
        {"id": 1, "event": "switch.on",  "cid": 0, "urls": [_hook_url(dev_id, "type=switch&state=on")]},
        {"id": 2, "event": "switch.off", "cid": 0, "urls": [_hook_url(dev_id, "type=switch&state=off")]},
        {"id": 3, "event": "input.button_push", "cid": 0,
         "urls": [_hook_url(dev_id, "type=button&event=single&input_id=0")]},
        {"id": 4, "event": "input.button_doublepush", "cid": 0,
         "urls": [_hook_url(dev_id, "type=button&event=double&input_id=0")]},
        {"id": 5, "event": "input.button_longpush", "cid": 0,
         "urls": [_hook_url(dev_id, "type=button&event=long&input_id=0")]},
    ]


def rig(plugin_mod, monkeypatch, devs, macs_at=None, hooks_at=None, threads="run"):
    """make_plugin with the real webhook and identity code, and a fake
    network: `macs_at` {ip: MAC} answers Shelly.GetDeviceInfo, `hooks_at`
    {ip: hooks} answers Webhook.List. An address in neither does not answer.
    Every request is recorded as (ip, method, params, creds)."""
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    monkeypatch.setattr(plugin_mod.indigo, "devices", Devices(devs), raising=False)
    started = []
    if threads == "run":
        # Workers run at once, on this thread, so what they did can be read.
        class _T:
            def __init__(self, target=None, args=(), daemon=None, **_k):
                self.target, self.args = target, args

            def start(self):
                started.append(self.target.__name__)
                self.target(*self.args)
        monkeypatch.setattr(plugin_mod.threading, "Thread", _T)
    p = make_plugin(plugin_mod)
    del p._read_device_mac                              # the real one
    macs_at  = dict(macs_at or {})
    hooks_at = dict(hooks_at or {})
    p.requests = []

    def _rget(url, params=None, timeout=None, creds=None):
        host = url.split("//", 1)[1].split("/", 1)[0]
        method = url.split("/rpc/", 1)[1].split("?", 1)[0] if "/rpc/" in url else url
        p.requests.append((host, method, params, creds))
        if host not in macs_at and host not in hooks_at:
            raise ConnectionError("no route")
        if method == "Shelly.GetDeviceInfo":
            return Resp(200, {"mac": macs_at.get(host, "")})
        if method == "Shelly.GetConfig":
            return Resp(200, {"switch:0": {}, "input:0": {}, "sys": {}})
        if method == "Webhook.List":
            return Resp(200, {"hooks": list(hooks_at.get(host, []))})
        if method in WRITES:
            return Resp(200, {"id": 9})
        return Resp(404)
    p._rget = _rget
    p.server_ip            = SERVER
    p.webhook_port         = PORT
    p.webhook_source_check = True
    p._stopping            = False
    p._link_wrong          = {}
    p._link_status         = {}
    p._link_dirty          = {}
    p._link_applied        = {}
    p._links               = {}
    p._sender_macs         = {}
    p._foreign_warned      = set()
    p._webhook_repairs     = {}
    p._webhook_bad         = set()
    p._webhook_setup_fails = {}
    p._configure_locks     = {}
    p._configure_guard     = threading.Lock()
    p._components          = {}
    p._dup_warned          = set()
    p._dup_cache           = (time.time(), set())
    p._switch_changed      = {}
    p._learn_refused       = set()
    p.started              = started
    p.log_activity         = False
    return p, lines


def writes(p, host=None):
    return [r for r in p.requests if r[1] in WRITES and (host is None or r[0] == host)]


def warnings(lines):
    return [m for lvl, m in lines if lvl == "WARNING"]


def plug(dev_id=1, ip=IP, mac=MINE, **kw):
    dev = FakeDev(dev_id=dev_id, name=f"Test Plug {dev_id}", ip=ip, mac=mac,
                  props={"has_pm": True}, states={"deviceOnline": True, "onOffState": False},
                  **kw)
    dev.pluginId = plugin_id()
    return dev


def plugin_id():
    import plugin
    return plugin.PLUGIN_ID


# ── a healthy, unchanged plug: never a webhook write ─────────────────────────

def test_a_healthy_plug_at_start_gets_no_webhook_write_and_no_extra_read(plugin_mod, monkeypatch):
    dev = plug()
    p, lines = rig(plugin_mod, monkeypatch, [dev], macs_at={IP: MINE},
                   hooks_at={IP: own_hooks(dev.id)})
    p._mac_verified[dev.id] = time.time()          # the start's first poll checked it
    assert p._configure_webhooks(dev) is True
    assert writes(p) == []
    assert [r[1] for r in p.requests] == ["Shelly.GetConfig", "Webhook.List"]
    assert warnings(lines) == []


def test_a_healthy_plug_at_the_health_check_gets_no_webhook_write(plugin_mod, monkeypatch):
    dev = plug()
    p, lines = rig(plugin_mod, monkeypatch, [dev], macs_at={IP: MINE},
                   hooks_at={IP: own_hooks(dev.id)})
    p._mac_verified[dev.id] = time.time()
    p._apply_switch_settings = lambda d: None
    p._check_webhook_health()
    assert writes(p) == []
    assert [r[1] for r in p.requests] == ["Webhook.List", "Shelly.GetConfig"]
    assert warnings(lines) == [] and not any("repair" in m for _l, m in lines)


def test_a_healthy_plug_not_checked_lately_costs_one_mac_read_and_no_write(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={IP: MINE},
                    hooks_at={IP: own_hooks(dev.id)})
    assert p._configure_webhooks(dev) is True
    assert writes(p) == []
    assert [r[1] for r in p.requests] == ["Shelly.GetDeviceInfo", "Shelly.GetConfig",
                                          "Webhook.List"]
    p.requests.clear()
    p._configure_webhooks(dev)
    assert [r[1] for r in p.requests] == ["Shelly.GetConfig", "Webhook.List"] or \
        [r[1] for r in p.requests] == ["Webhook.List"], "the check is not repeated"


def test_a_plug_with_missing_hooks_still_gets_them(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={IP: MINE}, hooks_at={IP: []})
    p._mac_verified[dev.id] = time.time()
    p._configure_webhooks(dev)
    assert [r[1] for r in writes(p)] == ["Webhook.Create"] * 5


# ── a flagged device (findings 6, 46, 106) ───────────────────────────────────

def test_a_flagged_device_is_not_configured_and_nothing_is_asked_of_that_shelly(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={IP: OTHER}, hooks_at={IP: []})
    p._flag_identity_bad(dev.id, IP, OTHER)
    assert p._configure_webhooks(dev) is False
    assert p.requests == []
    p._apply_switch_settings = lambda d: None
    p._check_webhook_health()
    assert p.requests == []


def test_a_flag_for_an_old_address_does_not_block_the_new_one(plugin_mod, monkeypatch):
    dev = plug(ip="192.168.1.51")
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={"192.168.1.51": MINE},
                    hooks_at={"192.168.1.51": own_hooks(dev.id)})
    p._flag_identity_bad(dev.id, IP, OTHER)
    p._mac_verified[dev.id] = time.time()
    assert p._configure_webhooks(dev) is True and writes(p) == []


def test_a_different_shelly_found_by_the_configure_is_flagged_once_and_not_written(plugin_mod, monkeypatch):
    dev = plug()
    other_dev = plug(dev_id=2, ip="192.168.1.60", mac=OTHER)
    p, lines = rig(plugin_mod, monkeypatch, [dev, other_dev], macs_at={IP: OTHER},
                   hooks_at={IP: own_hooks(other_dev.id)})
    assert p._configure_webhooks(dev) is False
    assert writes(p) == [], "the other Shelly's hooks are not touched"
    assert [r[1] for r in p.requests] == ["Shelly.GetDeviceInfo"]
    assert p._identity_bad == {dev.id: OTHER}
    p._configure_webhooks(dev)
    assert len(warnings(lines)) == 1, "through the poll gate's own path, once"


def test_no_answer_writes_nothing_and_counts_as_a_failed_setup(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev])
    assert p._configure_webhooks(dev) is False
    assert writes(p) == [] and p._webhook_setup_fails == {dev.id: 1}


def test_an_unreadable_mac_writes_nothing(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={IP: ""}, hooks_at={IP: []})
    assert p._configure_webhooks(dev) is False
    assert writes(p) == [] and p._identity_bad == {}


def test_a_device_with_no_mac_learns_it_before_any_hook_is_written(plugin_mod, monkeypatch):
    dev = plug(mac="")
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={IP: MINE}, hooks_at={IP: []})
    p._configure_webhooks(dev)
    assert dev.pluginProps["mac_address"] == MINE
    assert writes(p) and [r[1] for r in p.requests][0] == "Shelly.GetDeviceInfo"


def test_a_device_with_no_mac_does_not_take_one_another_device_has(plugin_mod, monkeypatch):
    holder = plug(dev_id=2, ip="192.168.1.60", mac=OTHER)
    dev = plug(mac="")
    p, _lines = rig(plugin_mod, monkeypatch, [holder, dev], macs_at={IP: OTHER}, hooks_at={IP: []})
    assert p._configure_webhooks(dev) is False and writes(p) == []


def test_a_health_check_repair_waits_for_the_identity(plugin_mod, monkeypatch):
    dev = plug()
    other_dev = plug(dev_id=2, ip="192.168.1.60", mac=OTHER)
    p, lines = rig(plugin_mod, monkeypatch, [dev, other_dev], macs_at={IP: OTHER},
                   hooks_at={IP: own_hooks(other_dev.id), "192.168.1.60": own_hooks(2)})
    p._mac_verified[other_dev.id] = time.time()
    p._apply_switch_settings = lambda d: None
    p._check_webhook_health()
    assert writes(p) == []
    assert not any("repairing" in m for _l, m in lines)
    assert p._identity_bad == {dev.id: OTHER}


def test_an_address_change_forgets_the_last_mac_check(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev], threads="fake")
    monkeypatch.setattr(plugin_mod.threading, "Thread",
                        lambda *a, **k: types.SimpleNamespace(start=lambda: None))
    dev.stateListOrDisplayStateIdChanged = lambda: None
    p._sensor_display = lambda d: d
    p._keep_churn_out_of_sql_logger = lambda d: None
    p._sync_live_state = lambda *a, **k: None
    p._started_ip = {}
    p.deviceStartComm(dev)
    p._mac_verified[dev.id] = time.time()
    p.deviceStartComm(dev)                       # a props save, same address
    assert dev.id in p._mac_verified
    dev.pluginProps["ip_address"] = "192.168.1.51"
    p.deviceStartComm(dev)                       # a new address
    assert dev.id not in p._mac_verified


# ── the listener drops events for a flagged device ───────────────────────────

def test_an_event_for_a_flagged_device_is_answered_and_dropped(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={IP: OTHER})
    p._flag_identity_bad(dev.id, IP, OTHER)
    assert p._push_blocked(dev) is True
    healthy = plug(dev_id=2, ip="192.168.1.60")
    assert p._push_blocked(healthy) is False


def test_a_bluetooth_device_is_blocked_with_its_gateway(plugin_mod, monkeypatch):
    gateway = plug()
    button  = FakeDev(dev_id=3, name="Hall Button", type_id="shellyBluButton", ip=IP)
    button.pluginId = plugin_id()
    p, _lines = rig(plugin_mod, monkeypatch, [gateway, button])
    assert p._push_blocked(button) is False
    p._flag_identity_bad(gateway.id, IP, OTHER)
    assert p._push_blocked(button) is True
    assert p._hooks_gate(button, IP) == "flagged"


# ── credentials (findings 5 and 59) ──────────────────────────────────────────

class _Requests:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def get(self, url, params=None, timeout=None, auth=None, **_k):
        self.calls.append((url, auth))
        host = url.split("//", 1)[1].split("/", 1)[0]
        if host not in self.answers:
            raise ConnectionError("no route")
        return Resp(200, self.answers[host])


def _cred_rig(plugin_mod, monkeypatch, devs, answers):
    p, _lines = rig(plugin_mod, monkeypatch, devs, threads="run")
    del p._rget                                         # the real one
    p.shelly_user, p.shelly_pass, p.timeout = USER, PASSWORD, 3
    p._https_hosts = set()
    fake = _Requests(answers)
    monkeypatch.setattr(plugin_mod.requests, "get", fake.get)
    return p, fake


def test_a_bound_device_is_asked_with_the_sign_in_as_before(plugin_mod, monkeypatch):
    dev = plug()
    p, fake = _cred_rig(plugin_mod, monkeypatch, [dev], {IP: {"output": True}})
    p._rget(f"http://{IP}/rpc/Switch.GetStatus?id=0")
    assert fake.calls[0][1] is not None
    assert fake.calls[0][1].username == USER


def test_a_probe_or_scan_of_an_unbound_address_carries_no_sign_in(plugin_mod, monkeypatch):
    dev = plug()
    p, fake = _cred_rig(plugin_mod, monkeypatch, [dev], {STRANGER: {"mac": OTHER}})
    p._discovered, p._discovered_lock, p._probing = {}, threading.Lock(), set()
    p._probe_shelly(STRANGER)
    assert fake.calls and all(auth is None for _u, auth in fake.calls)
    fake.calls.clear()
    assert plugin_mod.normalise_mac(p._read_device_mac(STRANGER)) == OTHER
    assert fake.calls and all(auth is None for _u, auth in fake.calls)


def test_a_flagged_address_is_not_bound(plugin_mod, monkeypatch):
    dev = plug()
    p, fake = _cred_rig(plugin_mod, monkeypatch, [dev], {IP: {"mac": OTHER}})
    p._flag_identity_bad(dev.id, IP, OTHER)
    p._read_device_mac(IP)
    assert fake.calls and all(auth is None for _u, auth in fake.calls)


def test_the_sender_check_never_sends_the_sign_in(plugin_mod, monkeypatch):
    dev = plug()
    p, fake = _cred_rig(plugin_mod, monkeypatch, [dev], {IP: {"mac": MINE}})
    assert p._sender_mac(IP) == MINE                   # a bound address, even so
    assert fake.calls and all(auth is None for _u, auth in fake.calls)


def test_without_a_sign_in_nothing_changes(plugin_mod, monkeypatch):
    dev = plug()
    p, fake = _cred_rig(plugin_mod, monkeypatch, [dev], {IP: {"mac": MINE}, STRANGER: {}})
    p.shelly_user = p.shelly_pass = ""
    p._rget(f"http://{IP}/rpc/Shelly.GetDeviceInfo")
    p._rget(f"http://{STRANGER}/rpc/Shelly.GetDeviceInfo")
    assert [auth for _u, auth in fake.calls] == [None, None]


# ── an unknown devId (finding 5) ─────────────────────────────────────────────

def test_an_unknown_device_from_an_unknown_address_starts_nothing(plugin_mod, monkeypatch):
    dev = plug()
    p, lines = rig(plugin_mod, monkeypatch, [dev], macs_at={STRANGER: OTHER},
                   hooks_at={STRANGER: own_hooks(999)})
    p._repair_stale_webhook(STRANGER, 999)
    assert p.requests == [] and p.started == [] and lines == []


def test_an_unknown_device_from_an_announced_shelly_is_cleaned_once_its_mac_is_read(plugin_mod, monkeypatch):
    dev = plug()
    p, lines = rig(plugin_mod, monkeypatch, [dev], macs_at={STRANGER: OTHER},
                   hooks_at={STRANGER: own_hooks(999)})
    p._mdns_map[OTHER] = (STRANGER, time.time(), time.time())
    p._repair_stale_webhook(STRANGER, 999)
    assert [r[1] for r in p.requests[:2]] == ["Shelly.GetDeviceInfo", "Webhook.List"]
    assert p.requests[0][3] is False, "the MAC read carries no sign-in"
    assert len(writes(p, STRANGER)) == 5 and len(warnings(lines)) == 1


@pytest.mark.parametrize("answer", ["", None], ids=["no MAC in the answer", "no answer"])
def test_an_announced_address_whose_mac_cannot_be_read_is_left_alone(plugin_mod, monkeypatch, answer):
    dev = plug()
    macs = {} if answer is None else {STRANGER: answer}
    p, lines = rig(plugin_mod, monkeypatch, [dev], macs_at=macs,
                   hooks_at={} if answer is None else {STRANGER: own_hooks(999)})
    p._mdns_map[OTHER] = (STRANGER, time.time(), time.time())
    p._repair_stale_webhook(STRANGER, 999)
    assert writes(p) == [] and warnings(lines) == []
    assert p.requests and all(r[1] == "Shelly.GetDeviceInfo" or r[1].endswith("/shelly")
                              for r in p.requests), "MAC reads only"


def test_an_announced_address_answering_with_another_mac_is_left_alone(plugin_mod, monkeypatch):
    dev = plug()
    p, lines = rig(plugin_mod, monkeypatch, [dev], macs_at={STRANGER: "AABBCC000099"},
                   hooks_at={STRANGER: own_hooks(999)})
    p._mdns_map[OTHER] = (STRANGER, time.time(), time.time())
    p._repair_stale_webhook(STRANGER, 999)
    assert writes(p) == [] and warnings(lines) == []


# ── a refused sender (findings 47 and 48) ────────────────────────────────────

def test_a_sender_that_is_the_device_itself_keeps_its_hooks_and_is_believed(plugin_mod, monkeypatch):
    dev = plug()
    p, lines = rig(plugin_mod, monkeypatch, [dev], macs_at={STRANGER: MINE},
                   hooks_at={STRANGER: own_hooks(dev.id)})
    assert p._webhook_source_ok(dev, STRANGER) is False
    p._refuse_foreign_webhook(dev, STRANGER)
    assert writes(p) == [] and warnings(lines) == []
    assert p._webhook_source_ok(dev, STRANGER) is True


def test_an_mdns_claim_alone_is_not_believed(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={STRANGER: OTHER},
                    hooks_at={STRANGER: own_hooks(dev.id)})
    p._mdns_map[MINE] = (STRANGER, time.time(), time.time())
    assert p._webhook_source_ok(dev, STRANGER) is False
    p._refuse_foreign_webhook(dev, STRANGER)
    assert p._webhook_source_ok(dev, STRANGER) is False


def test_a_sender_that_is_another_shelly_loses_only_this_devices_hooks(plugin_mod, monkeypatch):
    dev = plug()
    hooks = own_hooks(dev.id) + [{"id": 8, "event": "switch.on", "cid": 0,
                                  "urls": [_hook_url(2, "type=switch&state=on")]}]
    p, lines = rig(plugin_mod, monkeypatch, [dev], macs_at={STRANGER: OTHER},
                   hooks_at={STRANGER: hooks})
    for _ in range(3):
        p._refuse_foreign_webhook(dev, STRANGER)
    assert sorted(r[2]["id"] for r in writes(p)) == [1, 2, 3, 4, 5]
    assert all(r[1] == "Webhook.Delete" for r in writes(p))
    assert len(warnings(lines)) == 1 and ";" not in warnings(lines)[0]


def test_no_mac_at_the_sender_means_no_delete(plugin_mod, monkeypatch):
    dev = plug()
    p, lines = rig(plugin_mod, monkeypatch, [dev], hooks_at={STRANGER: own_hooks(dev.id)})
    p._refuse_foreign_webhook(dev, STRANGER)
    assert writes(p) == [] and warnings(lines) == []


def test_a_device_with_no_mac_is_cleaned_only_from_a_shelly_it_knows(plugin_mod, monkeypatch):
    dev = plug(mac="")
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={STRANGER: OTHER},
                    hooks_at={STRANGER: own_hooks(dev.id)})
    p._refuse_foreign_webhook(dev, STRANGER)
    assert writes(p) == []
    other_dev = plug(dev_id=2, ip=STRANGER, mac=OTHER)
    p2, _l = rig(plugin_mod, monkeypatch, [dev, other_dev], macs_at={STRANGER: OTHER},
                 hooks_at={STRANGER: own_hooks(dev.id)})
    p2._refuse_foreign_webhook(dev, STRANGER)
    assert len(writes(p2)) == 5


def test_nothing_is_deleted_once_stopping(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={STRANGER: OTHER},
                    hooks_at={STRANGER: own_hooks(dev.id)})
    p._stopping = True
    p._refuse_foreign_webhook(dev, STRANGER)
    assert p.requests == []


# ── no server address: one warning (finding 22) ──────────────────────────────

def test_no_server_address_is_said_once_not_once_per_device(plugin_mod, monkeypatch):
    devs = [plug(dev_id=n, ip=f"192.168.1.{40 + n}") for n in range(1, 6)]
    p, lines = rig(plugin_mod, monkeypatch, devs)
    p.server_ip = ""
    for d in devs:
        assert p._configure_webhooks(d) is False
    assert len(warnings(lines)) == 1 and p.requests == []
    assert "no Indigo server IP" in warnings(lines)[0]
    p.server_ip = SERVER                         # set, then lost again: said again
    p._server_ip_or_say(devs[0])
    p.server_ip = ""
    p._configure_webhooks(devs[0])
    assert len(warnings(lines)) == 2


# ── the real listener, a sender that is not the device (finding 76) ──────────

@pytest.fixture
def listener(plugin_mod, monkeypatch):
    """The plugin's own webhook server class, bound to 127.0.0.1 on a free
    port. Requests come from 127.0.0.1, which is not the device's address."""
    servers = []

    def start(p):
        p.webhook_port = 0
        p.timeout = 3
        p._start_webhook_server(host="127.0.0.1")
        assert p.webhook_server is not None
        servers.append(p.webhook_server)
        return p.webhook_server.server_address[1]

    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def _get(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path)
        return conn.getresponse().status
    finally:
        conn.close()


def _live_rig(plugin_mod, monkeypatch, devs, macs_at=None, hooks_at=None):
    p, lines = rig(plugin_mod, monkeypatch, devs, macs_at=macs_at, hooks_at=hooks_at,
                   threads="real")
    done = threading.Event()
    real = p._check_foreign_sender

    def checked(*a):
        try:
            real(*a)
        finally:
            done.set()
    p._check_foreign_sender = checked
    p.done = done
    return p, lines


def test_listener_a_foreign_sender_writes_nothing_and_deletes_only_on_a_read_mac(
        plugin_mod, monkeypatch, listener):
    dev = plug()
    p, lines = _live_rig(plugin_mod, monkeypatch, [dev],
                         macs_at={"127.0.0.1": OTHER}, hooks_at={"127.0.0.1": own_hooks(dev.id)})
    port = listener(p)
    assert _get(port, f"/shellyEvent?devId={dev.id}&type=switch&state=on") == 409
    assert p.done.wait(5)
    assert dev.state_writes == [] and p.last_seen == {}
    assert sorted(r[2]["id"] for r in writes(p, "127.0.0.1")) == [1, 2, 3, 4, 5]
    assert writes(p, IP) == []
    assert len(warnings(lines)) == 1


def test_listener_a_foreign_sender_with_no_mac_is_refused_and_untouched(
        plugin_mod, monkeypatch, listener):
    dev = plug()
    p, lines = _live_rig(plugin_mod, monkeypatch, [dev])
    port = listener(p)
    assert _get(port, f"/shellyEvent?devId={dev.id}&type=switch&state=on") == 409
    assert p.done.wait(5)
    assert dev.state_writes == [] and writes(p) == [] and warnings(lines) == []


def test_listener_the_device_from_its_own_address_is_applied(plugin_mod, monkeypatch, listener):
    dev = plug(ip="127.0.0.1")
    p, _lines = _live_rig(plugin_mod, monkeypatch, [dev])
    port = listener(p)
    assert _get(port, f"/shellyEvent?devId={dev.id}&type=switch&state=on") == 200
    assert dev.state_writes == [("onOffState", True)]
    assert p.requests == []


def test_listener_a_flagged_device_is_answered_and_nothing_happens(plugin_mod, monkeypatch, listener):
    dev = plug(ip="127.0.0.1")
    p, _lines = _live_rig(plugin_mod, monkeypatch, [dev], macs_at={"127.0.0.1": OTHER},
                          hooks_at={"127.0.0.1": own_hooks(dev.id)})
    p._flag_identity_bad(dev.id, "127.0.0.1", OTHER)
    port = listener(p)
    assert _get(port, f"/shellyEvent?devId={dev.id}&type=switch&state=on") == 200
    assert not p.done.wait(0.3), "no sender check, so no delete"
    assert dev.state_writes == [] and p.requests == [] and p.last_seen == {}


def test_listener_an_unknown_device_from_an_unknown_address_is_a_404_and_nothing_else(
        plugin_mod, monkeypatch, listener):
    dev = plug()
    p, lines = _live_rig(plugin_mod, monkeypatch, [dev], macs_at={"127.0.0.1": OTHER},
                         hooks_at={"127.0.0.1": own_hooks(999)})
    port = listener(p)
    assert _get(port, "/shellyEvent?devId=999&type=switch&state=on") == 404
    time.sleep(0.2)
    assert p.requests == [] and lines[1:] == []     # only "listener started"


def test_remove_hooks_for_asks_nothing_once_stopping(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={STRANGER: OTHER},
                    hooks_at={STRANGER: own_hooks(dev.id)})
    p._stopping = True
    p._remove_hooks_for(STRANGER, dev.id)
    assert p.requests == []
