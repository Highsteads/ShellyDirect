#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_live_link_lifecycle_and_props.py
# Description: The live link's reconnect wait (back to 5 s after a working
#              session, longer for a flapping Shelly, spread at random), what a
#              dropped link leaves behind (its held status, a poll on the next
#              tick), the websockets version check at start, props writes that
#              never undo each other, and a device stopped or deleted while a
#              poll or start thread is still under way for it.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import ast
import inspect
import sys
import textwrap
import threading
import time
import types
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parent.parent / "ShellyDirect.indigoPlugin" / "Contents" / "Server Plugin"
IP     = "192.168.1.13"


def _quiet_logger():
    return types.SimpleNamespace(debug=lambda *a, **k: None, info=lambda *a, **k: None,
                                 warning=lambda *a, **k: None, error=lambda *a, **k: None)


# ── 1. the reconnect wait (findings 27, 109) ────────────────────────────────

def _run_sessions(plugin_mod, monkeypatch, lasted, jitter=0.0):
    """Drive ShellyLink._run through len(lasted) sessions. Each entry is how
    long that session was live (None: it never connected). Returns the waits."""
    monkeypatch.setattr(plugin_mod, "random", types.SimpleNamespace(random=lambda: jitter))
    plugin = types.SimpleNamespace(_link_up=lambda ip: None, _link_down=lambda ip: None,
                                   _on_link_message=lambda *a: None, logger=_quiet_logger())
    link = plugin_mod.ShellyLink(plugin, IP, connect=lambda *a, **k: None)
    plan, waits = list(lasted), []

    def session():
        up = plan.pop(0)
        if up is not None:
            link.connected, link.connected_at = True, time.time() - up
        raise OSError("connection dropped")

    def wait(seconds):
        waits.append(seconds)
        return not plan            # stop once every session has run
    link._session = session
    monkeypatch.setattr(link.stop_event, "wait", wait)
    link._run()
    return waits


def test_a_link_that_was_working_reconnects_promptly_after_every_drop(plugin_mod, monkeypatch):
    waits = _run_sessions(plugin_mod, monkeypatch, [3600, 86400, 600, 7200, 3600, 900, 3600])
    assert waits == [plugin_mod.LINK_BACKOFF[0]] * 7, "a day-long link is back in 5 s, every time"


def test_a_flapping_shelly_backs_off_to_the_ceiling(plugin_mod, monkeypatch):
    waits = _run_sessions(plugin_mod, monkeypatch, [2, 1, 3, 2, 1, 2, 1, 2])
    assert waits == [5, 10, 20, 40, 80, 120, 120, 120]


def test_one_long_session_resets_the_wait_after_flapping(plugin_mod, monkeypatch):
    waits = _run_sessions(plugin_mod, monkeypatch, [None, None, None, 3600, 1])
    assert waits == [5, 10, 20, 5, 10]


def test_a_session_just_under_the_steady_time_still_backs_off(plugin_mod, monkeypatch):
    steady = plugin_mod.LINK_STEADY_SECS
    waits = _run_sessions(plugin_mod, monkeypatch, [steady - 5, steady - 5, steady + 5])
    assert waits == [5, 10, 5]


def test_the_wait_is_spread_but_never_longer_than_the_step(plugin_mod):
    for step in (5, 120):
        waits = [plugin_mod.link_wait(step) for _ in range(24)]
        assert all(step * (1 - plugin_mod.LINK_JITTER) <= w <= step for w in waits)
        assert len({round(w, 3) for w in waits}) > 12, "24 links do not retry in step"


def test_a_session_records_when_it_was_first_accepted(plugin_mod):
    frames = ['{"id": 1, "src": "shellypluspluguk-aabbcc000001", "result": {}}']

    class Sock:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def send(self, text):
            pass

        def recv(self, timeout=None):
            if not frames:
                link.stop()
                raise TimeoutError
            return frames.pop(0)

    plugin = types.SimpleNamespace(_link_up=lambda ip: None, _link_down=lambda ip: None,
                                   _on_link_message=lambda *a: True, logger=_quiet_logger())
    link = plugin_mod.ShellyLink(plugin, IP, connect=lambda *a, **k: Sock())
    before = time.time()
    link._session()
    assert link.connected and before <= link.connected_at <= time.time()


# ── 2. what a dropped link leaves (findings 29, 133) ────────────────────────

class Dev:
    def __init__(self, dev_id=1, name="Desk Plug", ip=IP, type_id="shellyRelay", **props):
        self.id, self.name, self.deviceTypeId = dev_id, name, type_id
        self.enabled = self.configured = True
        self.pluginProps = {"ip_address": ip, "channel_id": "0", "has_pm": True}
        self.pluginProps.update(props)
        self.states = {"deviceOnline": True, "liveConnection": True}
        self.written, self.prop_writes = [], []

    def updateStatesOnServer(self, kv):
        self.written += [dict(x) for x in kv]

    def updateStateOnServer(self, key, value, **_k):
        self.states[key] = value
        self.written.append({"key": key, "value": value})

    def replacePluginPropsOnServer(self, props):
        self.pluginProps = dict(props)
        self.prop_writes.append(dict(props))

    def stateListOrDisplayStateIdChanged(self):
        pass


def _plugin(plugin_mod, monkeypatch, devices):
    """A real Plugin with only what these paths touch."""
    p = object.__new__(plugin_mod.Plugin)
    p.logger = _quiet_logger()
    p.debug = False
    p.log_activity = False
    p._stopping = False
    p._stopped_ids = set()
    p._props_lock = threading.RLock()
    p._live_lock = threading.Lock()
    p._relay_change_lock = threading.Lock()
    p._relay_changes = {}
    p._links = {}
    p._links_checked = 1.0
    for name in ("last_polled", "last_seen", "fail_count", "_link_status", "_link_dirty",
                 "_link_applied", "_poll_problem", "_switch_changed", "webhook_repair_fails",
                 "_mac_verified", "_return_checked", "_link_wrong"):
        setattr(p, name, {})
    p._unconfirmed = set()
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: list(devices))
    monkeypatch.setattr(plugin_mod, "log", lambda *a, **k: None)
    return p


def test_a_dropped_link_forgets_what_it_held_and_polls_on_the_next_tick(plugin_mod, monkeypatch):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p.last_polled[dev.id] = time.time() - 20      # polled 20 s ago, while the link was live
    p._link_status[dev.id] = {"output": True, "apower": 40.0}
    p._link_dirty[dev.id] = 1.0
    p._link_applied[dev.id] = 2.0
    p._link_down(IP)
    assert p._link_status == {} and p._link_dirty == {} and p._link_applied == {}
    assert p.last_polled[dev.id] == 0, "polled on the next tick, not 30 s after the last poll"


def test_a_dropped_link_does_not_bring_back_a_stopped_devices_record(plugin_mod, monkeypatch):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p._link_down(IP)
    assert dev.id not in p.last_polled


def test_a_drop_while_the_plugin_stops_changes_nothing(plugin_mod, monkeypatch):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p.last_polled[dev.id] = 5.0
    p._link_status[dev.id] = {"output": True}
    p._stopping = True
    p._link_down(IP)
    assert p.last_polled[dev.id] == 5.0 and dev.id in p._link_status


def test_stopping_a_device_drops_what_the_link_held_for_it(plugin_mod, monkeypatch):
    """An address change restarts the device: what the old address's link
    held must not be laid under the new link's first frames."""
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p._link_status[dev.id] = {"output": True}
    p._link_dirty[dev.id] = 1.0
    p.deviceStopComm(dev)
    assert p._link_status == {} and p._link_dirty == {}


def test_the_how_it_works_page_gives_the_worst_case_age():
    page = (Path(__file__).resolve().parent.parent / "docs" / "how-it-works.md").read_text(
        encoding="utf-8")
    assert "worst case" in page.lower() and "deviceOnline" in page


# ── 3. the websockets version (findings 31, 68) ─────────────────────────────

def test_version_strings_are_read_as_numbers(plugin_mod):
    vt = plugin_mod.version_tuple
    assert vt("15.0.1") == (15, 0) and vt("17.1") == (17, 1) and vt("9.10") == (9, 10)
    assert vt("dev") is None and vt("") is None and vt(None) is None
    assert vt("14.2") < plugin_mod.WEBSOCKETS_MIN <= vt("15.0")


def _ws_host(plugin_mod, monkeypatch, version, live=True, user=""):
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    fake = types.ModuleType("websockets")
    fake.__version__ = version
    fake.__file__ = "/Library/Example/site-packages/websockets/__init__.py"
    monkeypatch.setitem(sys.modules, "websockets", fake)
    host = types.SimpleNamespace(live_connection=live, shelly_user=user)
    return host, lines


def test_an_old_websockets_is_named_once_and_the_plugin_polls(plugin_mod, monkeypatch):
    host, lines = _ws_host(plugin_mod, monkeypatch, "14.2")
    assert plugin_mod.Plugin._check_websockets_version(host) == "14.2"
    assert len(lines) == 1 and lines[0][0] == "WARNING"
    text = lines[0][1]
    assert "15.0 or newer" in text and "version 14.2" in text and "polled" in text
    assert "-pip-install-log-success.txt" in text and "restart the plugin" in text
    assert text.isascii() and ";" not in text
    assert plugin_mod.Plugin._link_capable(host) is False, "no connect that is bound to fail"


@pytest.mark.parametrize("version", ["15.0", "15.0.1", "17.1", "not a version"])
def test_a_new_enough_websockets_says_nothing(plugin_mod, monkeypatch, version):
    host, lines = _ws_host(plugin_mod, monkeypatch, version)
    assert plugin_mod.Plugin._check_websockets_version(host) is None
    assert lines == [] and host._websockets_too_old is None


def test_no_warning_when_the_live_connection_is_not_used(plugin_mod, monkeypatch):
    host, lines = _ws_host(plugin_mod, monkeypatch, "13.0", live=False)
    assert plugin_mod.Plugin._check_websockets_version(host) is None and lines == []


def test_a_shelly_password_no_longer_hides_an_old_websockets(plugin_mod, monkeypatch):
    # v4.8.0: links run with a password set, so an old websockets matters then too.
    host, lines = _ws_host(plugin_mod, monkeypatch, "13.0", live=True, user="admin")
    assert plugin_mod.Plugin._check_websockets_version(host) == "13.0" and len(lines) == 1


def test_an_old_websockets_is_not_also_called_missing(plugin_mod, monkeypatch):
    host, lines = _ws_host(plugin_mod, monkeypatch, "14.2")
    plugin_mod.Plugin._check_websockets_version(host)
    host._links, host._link_warned = {}, set()
    host._link_capable = plugin_mod.Plugin._link_capable.__get__(host)
    host._link_warned_import = plugin_mod.Plugin._link_warned_import.__get__(host)
    host._dup_ids_cached = lambda: set()
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: [Dev()])
    plugin_mod.Plugin._manage_links(host)
    assert len(lines) == 1 and host._links == {}


def test_requirements_ask_for_the_version_the_code_needs(plugin_mod):
    text = (SERVER / "requirements.txt").read_text(encoding="utf-8")
    pins = [ln.strip() for ln in text.splitlines() if ln.startswith("websockets")]
    need = ".".join(str(n) for n in plugin_mod.WEBSOCKETS_MIN)
    assert pins == [f"websockets>={need}"]


# The start check is run, not read: test_stop_guards_and_run_counter.py.


# ── 4. props writes (findings 37, 66, 117) ──────────────────────────────────

class ServerDev(Dev):
    """The device as Indigo holds it. snapshot() is what a caller fetched
    earlier: its own copy of the props, which a later write does not refresh."""

    def snapshot(self):
        copy = Dev(self.id, self.name, type_id=self.deviceTypeId)
        copy.pluginProps = dict(self.pluginProps)
        copy.states = self.states
        copy.replacePluginPropsOnServer = self.replacePluginPropsOnServer
        copy.stateListOrDisplayStateIdChanged = self.stateListOrDisplayStateIdChanged
        return copy


def test_two_writers_changing_different_keys_both_survive(plugin_mod, monkeypatch):
    """A relocation stores a new address while the poll thread, holding the
    device it fetched at the top of the tick, records a newly seen field."""
    server = ServerDev(mac_address="AABBCC000001")
    p = _plugin(plugin_mod, monkeypatch, [server])
    poll_copy = server.snapshot()                    # the tick's copy
    p._store_ip(server.snapshot(), "192.168.1.77")   # relocation
    p._capture_unhandled_fields(poll_copy, {"new_field": 3})
    assert server.pluginProps["ip_address"] == "192.168.1.77", "the address was not undone"
    assert "newField" in server.pluginProps["seenDynamicKeys"]
    assert server.pluginProps["mac_address"] == "AABBCC000001"


def test_two_captures_from_old_copies_keep_each_others_fields(plugin_mod, monkeypatch):
    server = ServerDev()
    p = _plugin(plugin_mod, monkeypatch, [server])
    first, second = server.snapshot(), server.snapshot()
    p._capture_unhandled_fields(first, {"alpha": 1})
    p._capture_unhandled_fields(second, {"beta": "x"})
    seen = plugin_mod.parse_seen_keys(server.pluginProps["seenDynamicKeys"],
                                      p._is_valid_state_id)
    assert set(seen) == {"alpha", "beta"}


def test_a_write_that_changes_nothing_is_not_made(plugin_mod, monkeypatch):
    server = ServerDev()
    p = _plugin(plugin_mod, monkeypatch, [server])
    assert p._update_props(server, {"ip_address": IP}) is False
    assert p._update_props(server, drop=("not_there",)) is False
    assert server.prop_writes == [], "Indigo counts any props write as a change"
    assert p._update_props(server, {"price_light": True}) is True
    assert len(server.prop_writes) == 1


def test_no_write_for_a_deleted_device_or_once_stopping(plugin_mod, monkeypatch):
    server = ServerDev()
    p = _plugin(plugin_mod, monkeypatch, [])
    monkeypatch.setattr(plugin_mod.indigo.devices.__getitem__, "side_effect", KeyError)
    assert p._update_props(server, {"price_light": True}) is False
    monkeypatch.undo()
    p = _plugin(plugin_mod, monkeypatch, [server])
    p._stopping = True
    assert p._update_props(server, {"price_light": True}) is False
    assert server.prop_writes == []


def test_the_ring_is_read_outside_the_props_lock(plugin_mod, monkeypatch):
    """The lock covers the fetch, merge and write only, never a network call."""
    server = ServerDev(price_light=True)
    p = _plugin(plugin_mod, monkeypatch, [server])
    held_during_network = []

    class Lock:
        depth = 0

        def __enter__(self):
            Lock.depth += 1

        def __exit__(self, *a):
            Lock.depth -= 1

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"leds": {"mode": "switch", "colors": {"switch:0": {}}}}

    def rget(url, *a, **k):
        held_during_network.append(Lock.depth)
        return Resp()
    p._props_lock = Lock()
    p._rget = rget
    p._led_component = lambda d: "pluguk_ui"
    p._target_ip = lambda d, **k: IP
    p._led_set = lambda ip, comp, leds: held_during_network.append(Lock.depth) or Resp()
    p._led_applied = {}
    p._show_price_band(server.snapshot(), "cheap")
    assert held_during_network == [0, 0]
    assert "led_original" in server.pluginProps


def test_a_ring_kept_meanwhile_is_not_replaced(plugin_mod, monkeypatch):
    server = ServerDev(price_light=True)
    p = _plugin(plugin_mod, monkeypatch, [server])
    old = server.snapshot()                                 # no led_original yet
    server.pluginProps["led_original"] = '{"mode": "first"}'   # another thread kept it

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"leds": {"mode": "second"}}
    p._rget = lambda *a, **k: Resp()
    p._led_component = lambda d: "pluguk_ui"
    p._target_ip = lambda d, **k: IP
    p._led_set = lambda ip, comp, leds: Resp()
    p._led_applied = {}
    p._show_price_band(old, "cheap")
    assert server.pluginProps["led_original"] == '{"mode": "first"}'


def test_every_props_write_goes_through_the_helper():
    tree = ast.parse((SERVER / "plugin.py").read_text(encoding="utf-8"))
    owners = []
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "replacePluginPropsOnServer"):
                    owners.append(fn.name)
    assert owners == ["_update_props"]


# ── 5. a device stopped or deleted while a thread works for it (finding 129) ─

class _Resp:
    status_code = 200

    def __init__(self, payload, on_read=None):
        self._payload, self._on_read = payload, on_read

    def raise_for_status(self):
        pass

    def json(self):
        if self._on_read:
            self._on_read()
        return self._payload


def test_a_poll_that_ends_after_the_device_stopped_writes_nothing(plugin_mod, monkeypatch):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p.last_polled[dev.id] = p.last_seen[dev.id] = 1.0
    p._target_ip = lambda d, **k: IP
    p._mark_online = plugin_mod.Plugin._mark_online.__get__(p)
    status = {"output": True, "apower": 12.0, "aenergy": {"total": 5000.0}}
    p._rget = lambda url, *a, **k: _Resp(status, on_read=lambda: p.deviceStopComm(dev))
    dev.written.clear()
    p._poll_relay(dev)
    states = [w["key"] for w in dev.written]
    assert states == ["liveConnection"], "only deviceStopComm's own write"
    assert dev.id not in p.last_polled and dev.id not in p.last_seen
    assert dev.id not in p.fail_count


def test_a_failed_poll_after_the_device_stopped_changes_nothing(plugin_mod, monkeypatch):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p._unconfirmed.add(dev.id)
    p.deviceStopComm(dev)
    dev.written.clear()
    p._poll_failed(dev, "timed out")
    assert dev.written == [] and p.fail_count == {} and dev.id not in p.last_polled


def test_the_start_thread_stops_at_the_next_step_once_the_device_stops(plugin_mod, monkeypatch):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    calls, threads = [], []
    p._sensor_display = lambda d: d
    p._keep_churn_out_of_sql_logger = lambda d: None
    p._sync_live_state = lambda d, now=None, stopped=False: None
    p._started_ip, p._restarted = {}, set()
    p._poll_device = lambda d: (calls.append("poll"), p.deviceStopComm(d))
    p._configure_webhooks = lambda d: calls.append("webhooks")
    p._apply_switch_settings = lambda d: calls.append("switch settings")
    monkeypatch.setattr(plugin_mod.threading, "Thread",
                        lambda target=None, args=(), daemon=None:
                        types.SimpleNamespace(start=lambda: threads.append((target, args))))
    p._stopped_ids.add(dev.id)                         # stopped before: a restart
    p.deviceStartComm(dev)
    assert not plugin_mod._dev_stopped(p, dev.id), "a start clears the stop"
    threads[0][0](*threads[0][1])                      # the start thread runs
    assert calls == ["poll"], "no webhooks or switch settings for a stopped device"


def test_a_pushed_switch_change_for_a_stopped_device_writes_nothing(plugin_mod, monkeypatch):
    dev = Dev()
    p = _plugin(plugin_mod, monkeypatch, [dev])
    p._stopped_ids.add(dev.id)
    dev.written.clear()
    p._apply_relay_status(dev, {"output": False, "apower": 0.0}, polled=False)
    assert dev.written == []


class _Base:
    def deviceDeleted(self, dev):
        pass


def test_a_deleted_device_leaves_no_record_behind(plugin_mod, monkeypatch):
    host_cls = type("Host", (plugin_mod.Plugin, _Base), {})
    p = object.__new__(host_cls)
    p.pluginId = "x"
    p._stopped_ids = set()
    p._relay_change_lock = threading.Lock()
    p._relay_changes = {1: (True, 0.0), 2: (True, 0.0)}
    for name in plugin_mod.Plugin._DEVICE_DICTS:
        setattr(p, name, {1: "gone", 2: "kept"})
    for name in plugin_mod.Plugin._DEVICE_SETS:
        setattr(p, name, {1, 2})
    for name in plugin_mod.Plugin._DEVICE_KEYED:
        setattr(p, name, {(1, "a"), (2, "a")})
    p.deviceDeleted(types.SimpleNamespace(id=1, name="Gone", pluginId="other"))
    for name in plugin_mod.Plugin._DEVICE_DICTS:
        assert getattr(p, name) == {2: "kept"}, name
    for name in plugin_mod.Plugin._DEVICE_SETS:
        assert getattr(p, name) == {2}, name
    for name in plugin_mod.Plugin._DEVICE_KEYED:
        assert getattr(p, name) == {(2, "a")}, name
    assert p._relay_changes == {2: (True, 0.0)}
    assert plugin_mod._dev_stopped(p, 1), "a poll still under way writes nothing for it"


def test_every_record_named_for_deletion_exists(plugin_mod):
    """A misspelt name would leave that record behind without a word."""
    mod = plugin_mod
    src = textwrap.dedent(inspect.getsource(mod.Plugin.__init__))
    assigned = {t.attr for node in ast.walk(ast.parse(src)) if isinstance(node, ast.Assign)
                for t in node.targets if isinstance(t, ast.Attribute)}
    for name in (mod.Plugin._DEVICE_DICTS + mod.Plugin._DEVICE_SETS
                 + mod.Plugin._DEVICE_KEYED + mod.Plugin._DEVICE_TEXT_KEYED):
        assert name in assigned, name


def test_link_capable_refuses_when_too_old_even_if_the_import_works(plugin_mod, monkeypatch):
    """The gate itself: an importable websockets.sync.client that is too old
    still gets no link, so no connect is tried that is bound to fail."""
    for name in ("websockets", "websockets.sync", "websockets.sync.client"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    host = types.SimpleNamespace(live_connection=True, shelly_user="",
                                 _websockets_too_old="14.2")
    assert plugin_mod.Plugin._link_capable(host) is False
    host._websockets_too_old = None
    assert plugin_mod.Plugin._link_capable(host) is True
