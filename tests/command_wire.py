#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    command_wire.py
# Description: Shared harness for the command-path tests (not a test file).
#              Builds requests exceptions the way requests itself builds them,
#              and a real Plugin object whose requests.get is a recorder, so a
#              test can assert on the requests actually sent to a Shelly.
# Author:      CliveS & Claude Fable 5.2
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import errno
import http.client
import socket
import time
import types

import requests
import urllib3

IP = "192.168.1.50"

LIVE_DEVICE_ACTION = types.SimpleNamespace(
    TurnOn=4, TurnOff=5, Toggle=6, SetBrightness=7, BrightenBy=8, DimBy=9,
    SetColorLevels=10, RequestStatus=11)


# ── exceptions built the way requests builds them (requests/adapters.py) ─────

def _wrap(outer_cls, inner):
    """requests raises its own exception from inside the `except` block that
    caught urllib3's, so the urllib3 error is args[0] and __context__."""
    try:
        try:
            raise inner
        except Exception as err:
            raise outer_cls(err, request=None)
    except Exception as exc:
        return exc


def _from(exc, cause):
    """`raise exc from cause`, handed back as an object."""
    try:
        raise exc from cause
    except Exception as built:
        return built


def _max_retry(reason):
    return _from(urllib3.exceptions.MaxRetryError(None, "/rpc/Switch.Set", reason), reason)


def _new_connection(os_error):
    return _from(urllib3.exceptions.NewConnectionError(
        None, f"Failed to establish a new connection: {os_error}"), os_error)


def connect_timeout():
    inner = _from(urllib3.exceptions.ConnectTimeoutError(
        None, f"Connection to {IP} timed out. (connect timeout=3)"),
        TimeoutError("timed out"))
    return _wrap(requests.exceptions.ConnectTimeout, _max_retry(inner))


def refused():
    return _wrap(requests.exceptions.ConnectionError, _max_retry(_new_connection(
        ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"))))


def no_route():
    return _wrap(requests.exceptions.ConnectionError, _max_retry(_new_connection(
        OSError(errno.EHOSTUNREACH, "No route to host"))))


def host_down():
    return _wrap(requests.exceptions.ConnectionError, _max_retry(_new_connection(
        OSError(errno.EHOSTDOWN, "Host is down"))))


def network_unreachable():
    return _wrap(requests.exceptions.ConnectionError, _max_retry(_new_connection(
        OSError(errno.ENETUNREACH, "Network is unreachable"))))


def name_not_resolved():
    gai = socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided")
    cls = getattr(urllib3.exceptions, "NameResolutionError", None)
    inner = (_from(cls("plug.invalid", None, gai), gai) if cls is not None
             else _new_connection(gai))
    return _wrap(requests.exceptions.ConnectionError, _max_retry(inner))


def bare_refused():
    return _wrap(requests.exceptions.ConnectionError,
                 ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"))


def read_timeout():
    inner = _from(urllib3.exceptions.ReadTimeoutError(
        None, "/rpc/Switch.Set", "Read timed out. (read timeout=3)"),
        TimeoutError("timed out"))
    return _wrap(requests.exceptions.ReadTimeout, inner)


def _aborted(os_error):
    try:
        try:
            raise os_error
        except Exception as err:
            raise urllib3.exceptions.ProtocolError("Connection aborted.", err)
    except Exception as exc:
        return _wrap(requests.exceptions.ConnectionError, exc)


def reset_after_send():
    return _aborted(ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"))


def closed_without_reply():
    return _aborted(http.client.RemoteDisconnected(
        "Remote end closed connection without response"))


def unreachable_after_connect():
    """The route went away AFTER the connection was made: the request may
    already have been delivered, so this is not proof it was never sent."""
    return _aborted(OSError(errno.EHOSTUNREACH, "No route to host"))


def broken_pipe():
    return _aborted(BrokenPipeError(errno.EPIPE, "Broken pipe"))


def ssl_error():
    inner = urllib3.exceptions.SSLError("bad handshake")
    return _wrap(requests.exceptions.SSLError, _max_retry(inner))


# ── the harness: a real Plugin, requests.get replaced by a recorder ──────────

class _Logger:
    def __init__(self):
        self.lines = []

    def debug(self, msg, *a, **k):   self.lines.append(("DEBUG", str(msg)))
    def info(self, msg, *a, **k):    self.lines.append(("INFO", str(msg)))
    def warning(self, msg, *a, **k): self.lines.append(("WARNING", str(msg)))
    def error(self, msg, *a, **k):   self.lines.append(("ERROR", str(msg)))


class Dev:
    def __init__(self, dev_id=101, name="Side Gate Relay", type_id="shellyRelay",
                 on=False, enabled=True, props=None):
        self.id           = dev_id
        self.name         = name
        self.deviceTypeId = type_id
        self.enabled      = enabled
        self.configured   = True
        self.onState      = on
        self.states       = {"onOffState": on, "brightnessLevel": 50}
        self.pluginProps  = {"ip_address": IP, "channel_id": "0"}
        if props:
            self.pluginProps.update(props)
        self.written      = {}

    def updateStateOnServer(self, key, value, **k):
        self.written[key] = value
        self.states[key]  = value


class Resp:
    def __init__(self, payload=None, status=200):
        self._payload    = {} if payload is None else payload
        self.status_code = status
        self.headers     = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code} error")

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class Clock:
    """Stands in for the `time` module inside plugin.py: a clock the test
    moves, and a sleep that is recorded instead of slept."""

    def __init__(self):
        self.now   = 5000.0
        self.slept = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def __getattr__(self, name):
        return getattr(time, name)


class Wire:
    """Replaces requests.get. `script` maps an RPC method to the outcomes of
    successive calls: an exception (object or zero-argument builder) to raise,
    or a Resp to hand back. The last outcome repeats, so an unexpected extra
    request is recorded rather than crashing the recorder. `takes` maps a
    method to how long each call takes on the test clock (one number, or a
    list with one entry per call)."""

    def __init__(self, clock, script, takes=None):
        self.clock  = clock
        self.script = {k: list(v) for k, v in script.items()}
        self.takes  = takes or {}
        self.calls  = []

    def __call__(self, url, params=None, timeout=None, **kwargs):
        method = url.rsplit("/rpc/", 1)[-1]
        self.calls.append({"method": method, "url": url,
                           "params": dict(params or {}), "timeout": timeout})
        took = self.takes.get(method, 0)
        if isinstance(took, list):
            took = took.pop(0) if len(took) > 1 else took[0]
        self.clock.now += took
        outcomes = self.script.get(method)
        assert outcomes is not None, f"the test did not expect {method}"
        outcome = outcomes.pop(0) if len(outcomes) > 1 else outcomes[0]
        if isinstance(outcome, Resp):
            return outcome
        raise outcome() if callable(outcome) else outcome

    def sent(self, method=None):
        return [c["method"] for c in self.calls if method in (None, c["method"])]


def build_rig(plugin_mod, monkeypatch):
    """A real Plugin object with only the attributes the command path touches,
    its event log, a wire factory and the test clock."""
    monkeypatch.setattr(plugin_mod.indigo, "kDeviceAction", LIVE_DEVICE_ACTION,
                        raising=False)
    event_log = []
    monkeypatch.setattr(plugin_mod, "log",
                        lambda msg, level="INFO": event_log.append((level, str(msg))))
    clock = Clock()
    monkeypatch.setattr(plugin_mod, "time", clock)

    p = object.__new__(plugin_mod.Plugin)
    p.logger           = _Logger()
    p.log_activity     = False
    p.timeout          = 3
    p.shelly_user      = ""
    p.shelly_pass      = ""
    p._https_hosts     = set()
    p._identity_bad    = {}
    p._identity_bad_ip = {}
    p.last_polled      = {}

    def wire(script, takes=None):
        w = Wire(clock, script, takes)
        monkeypatch.setattr(plugin_mod.requests, "get", w)
        return w

    return types.SimpleNamespace(p=p, log=event_log, wire=wire, clock=clock,
                                 mod=plugin_mod)


def levels(rig, level):
    """The event-log lines at one level."""
    return [m for lvl, m in rig.log if lvl == level]


ON  = Resp({"id": 0, "output": True,  "source": "HTTP_in", "tag": "indigo"})
OFF = Resp({"id": 0, "output": False, "source": "timer",   "tag": "indigo"})
OK  = Resp({"was_on": False})
