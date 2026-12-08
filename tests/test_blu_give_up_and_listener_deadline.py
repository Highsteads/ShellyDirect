#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_blu_give_up_and_listener_deadline.py
# Description: A BLU webhook the gateway refuses is not logged as created and
#              its repair gives up as the mains hooks do. A hook URL that
#              cannot be parsed is left alone. With the listener down the
#              health check still puts switch settings back and warns of
#              duplicates. A client that drips its request is dropped at an
#              overall deadline. A bind failure says why, and a changed
#              address with nothing sent does not say it re-points anything.
#              The re-point runs on its own thread, goes round again for a
#              second change, and stopping is honoured. Beside each webhook
#              change, a healthy, unchanged plug gets no Webhook.Create,
#              Webhook.Update or Webhook.Delete. The BLU give-up count starts
#              again once the set is whole, and a listener that starts late
#              sets up the hooks through the wrapper that cannot die loudly.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026 23:45 GMT
# Version:     1.0

from __future__ import annotations

import socket
import time
import types

import pytest

import test_webhook_identity as _wi
from test_webhook_listener_and_hook_upkeep import (GW, SERVER, PORT, IP, blu, errors,
                                                    healthy_rig, _blu_hooks, _prefs_rig,
                                                    NEW)

listener = _wi.listener
REFUSED  = {"code": -103, "message": "Resource exhausted"}


def _gateway_rig(plugin_mod, monkeypatch, gw_hooks, create=REFUSED, delete=None):
    """A healthy plug plus a BLU button on gateway GW. Creates (and, when
    `delete` is given, deletes) at GW get that reply."""
    button = blu(ip=GW)
    p, lines, good = healthy_rig(plugin_mod, monkeypatch, extra=[button],
                                 macs_at={GW: "AABBCC000060"}, hooks_at={GW: gw_hooks})
    real = p._rget

    def _rget(url, params=None, timeout=None, creds=None):
        if url.startswith(f"http://{GW}/rpc/Webhook.Create") and create is not None:
            p.requests.append((GW, "Webhook.Create", params, creds))
            return _wi.Resp(200, dict(create))
        if url.startswith(f"http://{GW}/rpc/Webhook.Delete") and delete is not None:
            p.requests.append((GW, "Webhook.Delete", params, creds))
            return _wi.Resp(200, dict(delete))
        return real(url, params=params, timeout=timeout, creds=creds)
    p._rget = _rget
    return p, lines, good, button


def _infos(lines):
    return [m for lvl, m in lines if lvl == "INFO"]


# ── N2: a refused BLU create ─────────────────────────────────────────────────

def test_a_refused_blu_create_is_not_logged_as_created(plugin_mod, monkeypatch):
    hooks = _blu_hooks(20, 200, ("single_push", "double_push"))
    p, lines, _good, _button = _gateway_rig(plugin_mod, monkeypatch, hooks)
    p._check_webhook_health()
    assert [r[1] for r in _wi.writes(p, GW)] == ["Webhook.Create"]
    assert not any("created" in m or "BLU webhooks OK" in m for m in _infos(lines))
    assert not any("repaired" in m for m in _infos(lines))
    warned = [m for m in _wi.warnings(lines) if "not all set up" in m]
    assert warned == ["[Test Button 20] BLU webhooks on gateway 192.168.1.60 are not all "
                      "set up: one webhook could not be created (the gateway may be at "
                      "its webhook limit)"]
    assert _wi.writes(p, IP) == []


def test_a_refused_blu_repair_gives_up_after_three_tries(plugin_mod, monkeypatch):
    hooks = _blu_hooks(20, 200, ("single_push", "double_push"))
    p, lines, _good, button = _gateway_rig(plugin_mod, monkeypatch, hooks)
    for _ in range(6):                         # a day and a half of six-hourly checks
        p._check_webhook_health()
    assert len(_wi.writes(p, GW)) == plugin_mod.MAX_WEBHOOK_REPAIR_FAILS
    assert len([m for m in _wi.warnings(lines) if "not all set up" in m]) == 1
    assert len([m for m in _wi.warnings(lines) if "has not held" in m]) == 1
    assert len([m for m in _infos(lines) if "need repair" in m]) == 3
    assert p.webhook_repair_fails[button.id] == plugin_mod.MAX_WEBHOOK_REPAIR_FAILS
    assert _wi.writes(p, IP) == []


def test_a_blu_hook_the_gateway_will_not_delete_also_gives_up(plugin_mod, monkeypatch):
    # The full set is present, plus a hook for a device that no longer exists.
    hooks = (_blu_hooks(20, 200, ("single_push", "double_push", "long_push"))
             + [{"id": 90, "event": "bthomedevice.single_push", "cid": 201,
                 "urls": [f"http://{SERVER}:{PORT}/shellyBluEvent?devId=999"]}])
    p, lines, _good, _button = _gateway_rig(plugin_mod, monkeypatch, hooks, create=None,
                                            delete={"code": -1, "message": "no"})
    for _ in range(5):
        p._check_webhook_health()
    deletes = [r for r in _wi.writes(p, GW) if r[1] == "Webhook.Delete"]
    assert len(deletes) == plugin_mod.MAX_WEBHOOK_REPAIR_FAILS
    assert not any("BLU webhooks OK" in m or "repaired" in m for m in _infos(lines))
    assert _wi.writes(p, IP) == []


def test_an_accepted_blu_create_is_logged_and_counted(plugin_mod, monkeypatch):
    hooks = _blu_hooks(20, 200, ("single_push", "double_push"))
    button = blu(ip=GW)
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch, extra=[button],
                                  macs_at={GW: "AABBCC000060"}, hooks_at={GW: hooks})
    real = p._rget

    def _rget(url, params=None, timeout=None, creds=None):
        reply = real(url, params=params, timeout=timeout, creds=creds)
        if url.startswith(f"http://{GW}/rpc/Webhook.Create"):
            hooks.append({"id": 40, "event": params["event"], "cid": 200,
                          "urls": [f"http://{SERVER}:{PORT}/shellyBluEvent?devId=20"]})
        return reply
    p._rget = _rget
    p._check_webhook_health()
    assert [r[2]["event"] for r in _wi.writes(p)] == ["bthomedevice.long_push"]
    assert any("(one created)" in m or "(1 created)" in m for m in _infos(lines))
    assert any("1 device(s) repaired" in m for m in _infos(lines))
    assert p.webhook_repair_fails == {}
    assert _wi.warnings(lines) == []


def test_the_blu_repair_waits_for_the_identity_gate(plugin_mod, monkeypatch):
    """M34b: the BLU repair goes through the same identity gate as the mains."""
    hooks = _blu_hooks(20, 200, ("single_push",))
    p, _lines, _good, _button = _gateway_rig(plugin_mod, monkeypatch, hooks, create=None)
    p._hooks_gate = lambda dev, ip: "flagged" if ip == GW else "ok"
    p._check_webhook_health()
    assert _wi.writes(p) == []


# ── N3: a hook URL that cannot be parsed ─────────────────────────────────────

def test_an_unparseable_plugin_url_is_left_alone(plugin_mod):
    url = "http://[bad/shellyEvent?devId=1001&type=switch"
    assert plugin_mod.stale_hook_reason(url, IP, {1001: ("shellyRelay", IP)},
                                        SERVER, PORT) == ""


def test_an_unparseable_hook_does_not_stop_the_configure(plugin_mod, monkeypatch):
    bad = {"id": 9, "event": "switch.on", "cid": 0,
           "urls": ["http://[bad/shellyEvent?devId=1&type=switch"]}
    p, lines, good = healthy_rig(plugin_mod, monkeypatch,
                                 hooks_at={IP: _wi.own_hooks(1) + [bad]})
    assert p._configure_webhooks(good) is True
    assert _wi.writes(p, IP) == []
    assert _wi.warnings(lines) == [] and errors(lines) == []


# ── N5: listener down skips only the webhook part ────────────────────────────

def test_with_the_listener_down_switch_settings_and_duplicates_still_run(plugin_mod,
                                                                         monkeypatch):
    managed = _wi.plug(dev_id=2, ip="192.168.1.52", mac="AABBCC000052")
    managed.pluginProps["manage_switch_settings"] = True
    managed.states["deviceOnline"] = True
    p, lines, good = healthy_rig(plugin_mod, monkeypatch, extra=[managed])
    applied = []
    p._apply_switch_settings = lambda dev: applied.append(dev.id)
    p._duplicate_device_ids = lambda: ({3}, [("AABBCC000052", managed, [good])])
    p._listener_down = True
    p._check_webhook_health()
    assert applied == [managed.id]
    assert len([m for m in _wi.warnings(lines) if "Duplicate device records" in m]) == 1
    assert p.requests == [], "no hook is read or written while the listener is down"


def test_with_no_server_address_switch_settings_still_run(plugin_mod, monkeypatch):
    managed = _wi.plug(dev_id=2, ip="192.168.1.52", mac="AABBCC000052")
    managed.pluginProps["manage_switch_settings"] = True
    p, _lines, _good = healthy_rig(plugin_mod, monkeypatch, extra=[managed])
    applied = []
    p._apply_switch_settings = lambda dev: applied.append(dev.id)
    p.server_ip = ""
    p._check_webhook_health()
    assert applied == [managed.id] and p.requests == []


# ── N7: an overall deadline for each request ─────────────────────────────────

def test_a_client_that_drips_its_request_is_dropped_at_the_deadline(plugin_mod, monkeypatch,
                                                                    listener):
    monkeypatch.setattr(plugin_mod, "LISTENER_TIMEOUT_SECS", 0.5)
    monkeypatch.setattr(plugin_mod, "LISTENER_REQUEST_SECS", 1.0)
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch, threads="real")
    port = listener(p)
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.settimeout(0.05)
    started, closed_at = time.monotonic(), None
    try:
        sock.sendall(b"GET /shellyEvent?devId=1&type=switch")
        while time.monotonic() - started < 4:
            try:
                sock.sendall(b"x")              # one byte, well inside the per-read wait
                if sock.recv(100) == b"":
                    closed_at = time.monotonic()
                    break
            except socket.timeout:
                pass
            except OSError:
                closed_at = time.monotonic()
                break
            time.sleep(0.2)
    finally:
        sock.close()
    assert closed_at is not None, "the dripping client still held its thread after 4 s"
    assert closed_at - started < 3
    assert errors(lines) == [] and _wi.warnings(lines) == []


def test_a_normal_request_inside_the_deadline_is_answered(plugin_mod, monkeypatch, listener):
    p, _lines, _good = healthy_rig(plugin_mod, monkeypatch, threads="real")
    port = listener(p)
    assert _wi._get(port, "/shellyEvent?devId=0") == 400       # answered, not dropped


def test_the_per_read_wait_is_ten_seconds(plugin_mod, monkeypatch, listener):
    """M69, M70: the listener timeout is ten seconds, not a millisecond or an
    hour, both on the handler and on each read of a request."""
    assert plugin_mod.LISTENER_TIMEOUT_SECS == 10
    assert plugin_mod.LISTENER_REQUEST_SECS == 20
    p, _lines, _good = healthy_rig(plugin_mod, monkeypatch, threads="real")
    listener(p)
    assert p.webhook_server.RequestHandlerClass.timeout == 10


def test_each_read_waits_the_shorter_of_its_limit_and_the_time_left(plugin_mod):
    waits = []
    fake = types.SimpleNamespace(settimeout=waits.append,
                                 recv_into=lambda buf: (buf.__setitem__(0, 65), 1)[1])
    reader = plugin_mod.DeadlineReader(fake, time.monotonic() + 1000, 10)
    assert reader.readinto(bytearray(4)) == 1 and waits == [10]
    reader = plugin_mod.DeadlineReader(fake, time.monotonic() + 3, 10)
    reader.readinto(bytearray(4))
    assert 2 < waits[-1] <= 3
    reader = plugin_mod.DeadlineReader(fake, time.monotonic() - 1, 10)
    with pytest.raises(TimeoutError):
        reader.readinto(bytearray(4))


# ── N8: the wording of a bind failure and of a re-point that sends nothing ───

def test_a_port_not_in_use_but_not_bindable_is_not_called_in_use(plugin_mod, monkeypatch):
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch)
    p.webhook_port = 0
    # 192.0.2.1 (TEST-NET-1) is not an address of this machine: EADDRNOTAVAIL.
    assert p._start_webhook_server(host="192.0.2.1") is False
    assert "set a different port" not in errors(lines)[0]
    p._menu_reset_webhooks_body()
    menu = _wi.warnings(lines)[-1]
    assert "is in use" not in menu and "could not be opened" in menu


def test_a_port_in_use_is_called_in_use(plugin_mod, monkeypatch):
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    try:
        p, lines, _good = healthy_rig(plugin_mod, monkeypatch)
        p.webhook_port = blocker.getsockname()[1]
        assert p._start_webhook_server(host="127.0.0.1") is False
        assert "set a different port" in errors(lines)[0]
        p._menu_reset_webhooks_body()
        assert f"port {p.webhook_port} is in use" in _wi.warnings(lines)[-1]
    finally:
        blocker.close()


def test_a_new_address_with_the_listener_down_says_nothing_is_sent_yet(plugin_mod,
                                                                       monkeypatch):
    p, lines, _good = _prefs_rig(plugin_mod, monkeypatch)
    p._listener_down = True
    p.closedPrefsConfigUi({"indigo_server_ip": NEW}, False)
    said = [m for _l, m in lines if "address changed" in m]
    assert len(said) == 1 and "pointing the Shellys' webhooks at it" not in said[0]
    assert "once it starts" in said[0]
    assert p.requests == [] and "_run" not in p.started


def test_a_new_address_while_stopping_says_and_sends_nothing(plugin_mod, monkeypatch):
    p, lines, _good = _prefs_rig(plugin_mod, monkeypatch)
    p._stopping = True
    p.closedPrefsConfigUi({"indigo_server_ip": NEW}, False)
    assert not any("address changed" in m for _l, m in lines)
    assert p.requests == [] and "_run" not in p.started


def test_a_confirmed_delete_forgets_an_earlier_refusal(plugin_mod, monkeypatch):
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch, macs_at={GW: "AABBCC000060"},
                                  hooks_at={GW: []})
    replies = [_wi.Resp(200, {"code": -1}), _wi.Resp(200, {}), _wi.Resp(200, {"code": -1})]
    p._rget = lambda url, params=None, timeout=None, creds=None: replies.pop(0)
    assert p._delete_hook(GW, 7, "Test Plug") is False
    assert p._delete_hook(GW, 7, "Test Plug") is True
    assert p._delete_hook(GW, 7, "Test Plug") is False
    assert len([m for m in _wi.warnings(lines) if "did not remove" in m]) == 2


def test_the_recovery_set_up_survives_a_fault(plugin_mod, monkeypatch):
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch)

    def _boom():
        raise RuntimeError("made-up fault")
    p._configure_all_webhooks = _boom
    p._configure_all_webhooks_quietly()
    assert any("made-up fault" in m for _l, m in p.logger.lines)
    assert errors(lines) == []



def test_a_listener_that_starts_at_last_sets_up_hooks_through_the_quiet_wrapper(
        plugin_mod, monkeypatch):
    """The set-up after a late start runs on its own thread, and that thread
    runs the wrapper that turns a fault into a debug line."""
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch)
    targets = []

    class _Thread:
        def __init__(self, target=None, daemon=None, **_k):
            targets.append(target)

        def start(self):
            pass
    monkeypatch.setattr(plugin_mod.threading, "Thread", _Thread)
    p._listener_down = True
    p.webhook_port   = 0                       # any free port
    try:
        assert p._start_webhook_server(host="127.0.0.1") is True
    finally:
        if p.webhook_server is not None:
            p.webhook_server.server_close()
    assert p._listener_down is False
    assert targets[-1] == p._configure_all_webhooks_quietly
    assert any("at last" in m for _l, m in lines)

# ── N9: the re-point's thread, a second change, and stopping ─────────────────

def test_the_re_point_runs_on_its_own_thread(plugin_mod, monkeypatch):
    """M42: the dialog's thread only starts the work."""
    p, _lines, _good = _prefs_rig(plugin_mod, monkeypatch)
    started = []

    class _Held:
        def __init__(self, target=None, args=(), daemon=None, **_k):
            self.target = target

        def start(self):
            started.append(self.target)
    monkeypatch.setattr(plugin_mod.threading, "Thread", _Held)
    p.closedPrefsConfigUi({"indigo_server_ip": NEW}, False)
    assert p.requests == [], "nothing is sent on the dialog's thread"
    assert [t.__name__ for t in started] == ["_run"]
    started[0]()
    assert len([r for r in _wi.writes(p) if r[1] == "Webhook.Create"]) == 5


def test_a_second_change_during_a_run_is_not_lost(plugin_mod, monkeypatch):
    """M40: a change saved while a pass is running makes it go round again,
    with the newer address."""
    p, _lines, _good = _prefs_rig(plugin_mod, monkeypatch)
    runs = []

    def _configure_all():
        runs.append(p.server_ip)
        if len(runs) == 1:                     # the user saves again mid-run
            p.server_ip = "192.168.1.11"
            p._start_repoint_webhooks(NEW)
        return 0
    p._configure_all_webhooks = _configure_all
    p.server_ip = NEW
    p._start_repoint_webhooks(SERVER)
    assert runs == [NEW, "192.168.1.11"] and p._repoint_running is False


def test_the_listener_is_not_bound_again_while_stopping(plugin_mod, monkeypatch):
    """M26."""
    p, _lines, _good = healthy_rig(plugin_mod, monkeypatch)
    tried = []
    p._start_webhook_server = lambda host="": tried.append(host)
    p._listener_down, p._listener_retry_at = True, 0.0
    p._stopping = True
    p._retry_listener(time.time() + 10_000)
    assert tried == []
    p._stopping = False
    p._retry_listener(time.time() + 10_000)
    assert len(tried) == 1


def test_configure_all_stops_when_the_plugin_is_stopping(plugin_mod, monkeypatch):
    """M41."""
    missing = _wi.plug(dev_id=2, ip="192.168.1.52", mac="AABBCC000052")
    p, _lines, _good = healthy_rig(plugin_mod, monkeypatch, extra=[missing],
                                   macs_at={"192.168.1.52": "AABBCC000052"},
                                   hooks_at={"192.168.1.52": []})
    p._stopping = True
    assert p._configure_all_webhooks() == 0
    assert p.requests == []


# ── the BLU give-up count starts again once the set is whole ────────────────

def _switching_gateway(plugin_mod, monkeypatch):
    """A BLU button whose long_push hook is missing. mode["accept"] says
    whether the gateway takes a Create (and so completes the set)."""
    hooks  = _blu_hooks(20, 200, ("single_push", "double_push"))
    button = blu(ip=GW)
    p, lines, _good = healthy_rig(plugin_mod, monkeypatch, extra=[button],
                                  macs_at={GW: "AABBCC000060"}, hooks_at={GW: hooks})
    real, mode = p._rget, {"accept": False}

    def _rget(url, params=None, timeout=None, creds=None):
        if url.startswith(f"http://{GW}/rpc/Webhook.Create"):
            if not mode["accept"]:
                p.requests.append((GW, "Webhook.Create", params, creds))
                return _wi.Resp(200, dict(REFUSED))
            reply = real(url, params=params, timeout=timeout, creds=creds)
            hooks.append(_long_push())
            return reply
        return real(url, params=params, timeout=timeout, creds=creds)
    p._rget = _rget
    return p, hooks, mode


def _long_push():
    return _blu_hooks(20, 200, ("single_push", "double_push", "long_push"))[2]


def _tries(p, checks):
    """How many Creates `checks` health checks send to the gateway."""
    before = len(_wi.writes(p, GW))
    for _ in range(checks):
        p._check_webhook_health()
    return len(_wi.writes(p, GW)) - before


def test_a_blu_repair_that_held_resets_the_give_up_count(plugin_mod, monkeypatch):
    p, hooks, mode = _switching_gateway(plugin_mod, monkeypatch)
    assert _tries(p, 2) == 2                       # refused twice
    mode["accept"] = True
    assert _tries(p, 1) == 1                       # taken, and the set is whole
    hooks.pop()                                    # lost again (a gateway reset)
    mode["accept"] = False
    assert _tries(p, 2) == 2                       # both still tried
    assert _wi.writes(p, IP) == [], "the healthy plug is only read"


def test_a_whole_blu_set_found_by_a_check_resets_the_give_up_count(plugin_mod, monkeypatch):
    p, hooks, _mode = _switching_gateway(plugin_mod, monkeypatch)
    assert _tries(p, 2) == 2                       # refused twice
    hooks.append(_long_push())                     # put right from elsewhere
    assert _tries(p, 1) == 0                       # all good: nothing sent
    hooks.pop()
    assert _tries(p, 2) == 2                       # both still tried
    assert _wi.writes(p, IP) == [], "the healthy plug is only read"
