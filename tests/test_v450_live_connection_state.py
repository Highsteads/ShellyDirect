#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_v450_live_connection_state.py
# Description: Tests for the v4.5.0 liveConnection state: it says whether
#              Indigo's own websocket to the Shelly is up. Covers link up, link
#              down, a link gone quiet, start-up seeding, no write when nothing
#              changed, a disabled or stopped device, the live-connection
#              setting turned off, device types that cannot hold a link, two
#              channels sharing one link, the error state left alone, nothing
#              written while the plugin stops, and the honest labels for the
#              three states that describe the Shelly's own outbound links.
# Author:      CliveS & Claude Fable 5.2
# Date:        10-11-2026
# Version:     1.0

from __future__ import annotations

import re
import threading
import time
import types
from pathlib import Path

import pytest

REPO_ROOT   = Path(__file__).resolve().parent.parent
DEVICES_XML = (REPO_ROOT / "ShellyDirect.indigoPlugin" / "Contents"
               / "Server Plugin" / "Devices.xml")
IP = "192.168.1.13"


class FakeDev:
    def __init__(self, dev_id, name, type_id="shellyRelay", ip=IP, chan="0",
                 states=None, enabled=True):
        self.id, self.name, self.deviceTypeId = dev_id, name, type_id
        self.enabled, self.configured = enabled, True
        self.pluginProps = {"ip_address": ip, "channel_id": chan,
                            "mac_address": "AABBCC000001"}
        self.states = dict(states or {})
        self.writes = []
        self.refreshed = 0

    def updateStateOnServer(self, key, value, **kwargs):
        self.writes.append((key, value, kwargs))
        self.states[key] = value

    def stateListOrDisplayStateIdChanged(self):
        self.refreshed += 1


class _Devices:
    def __init__(self, devices):
        self._devices = list(devices)

    def iter(self, _filter=None):
        return iter(self._devices)

    def __getitem__(self, dev_id):
        for dev in self._devices:
            if dev.id == dev_id:
                return dev
        raise KeyError(dev_id)


def _host(plugin_mod, devices, monkeypatch, linked=(IP,), connected=True):
    """A stand-in plugin holding real ShellyLink objects (never started)."""
    monkeypatch.setattr(plugin_mod.indigo, "devices", _Devices(devices))
    monkeypatch.setattr(plugin_mod, "log", lambda *a, **k: None)
    host = types.SimpleNamespace(
        _links={}, _links_checked=99.0, _live_lock=threading.Lock(),
        _stopping=False, live_connection=True, shelly_user="",
        _https_hosts=set(), _link_warned=set(),
        last_polled={}, last_seen={}, _unconfirmed=set(),
        logger=types.SimpleNamespace(debug=lambda *a, **k: None,
                                     warning=lambda *a, **k: None))
    for name in ("_link_live_for", "_live_wanted", "_sync_live_state",
                 "_sync_live_states", "_live_report", "_manage_links",
                 "deviceStartComm", "deviceStopComm"):
        setattr(host, name, getattr(plugin_mod.Plugin, name).__get__(host))
    for ip in linked:
        link = plugin_mod.ShellyLink(host, ip)
        link.connected, link.last_msg = connected, 1000.0
        host._links[ip] = link
    return host


def _live_writes(dev):
    return [w for w in dev.writes if w[0] == "liveConnection"]


# ── link up, link down ───────────────────────────────────────────────────────

def test_a_live_link_writes_true(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": False})
    host = _host(plugin_mod, [plug], monkeypatch)
    host._sync_live_states(1001.0)
    assert _live_writes(plug) == [("liveConnection", True,
                                   {"uiValue": "connected", "clearErrorState": False})]


def test_a_dropped_link_writes_false(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": True})
    host = _host(plugin_mod, [plug], monkeypatch)
    host._links[IP].connected = False               # what ShellyLink._run does
    host._sync_live_states(1001.0)
    assert _live_writes(plug) == [("liveConnection", False,
                                   {"uiValue": "not connected", "clearErrorState": False})]


def test_a_link_gone_quiet_is_not_connected(plugin_mod, monkeypatch):
    """The state is the link's own live() answer, so a socket that is open but
    has said nothing for LINK_LIVE_WINDOW reads False, as Show Plugin Info does."""
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": True})
    host = _host(plugin_mod, [plug], monkeypatch)
    host._sync_live_states(1000.0 + plugin_mod.LINK_LIVE_WINDOW + 1)
    assert plug.states["liveConnection"] is False


def test_no_link_object_means_not_connected(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": True})
    host = _host(plugin_mod, [plug], monkeypatch, linked=())
    host._sync_live_states(1001.0)
    assert plug.states["liveConnection"] is False


# ── no write when nothing changed ────────────────────────────────────────────

def test_an_unchanged_state_is_not_written_again(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": False})
    host = _host(plugin_mod, [plug], monkeypatch)
    for tick in range(5):
        host._sync_live_states(1001.0 + tick)
    assert len(_live_writes(plug)) == 1, "one row in SQL Logger, not one a tick"


def test_a_drop_and_reconnect_between_ticks_writes_nothing(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": True})
    host = _host(plugin_mod, [plug], monkeypatch)
    host._links[IP].connected = False
    host._links[IP].connected = True                # back before the next tick
    host._sync_live_states(1001.0)
    assert _live_writes(plug) == []


# ── start-up seeding ─────────────────────────────────────────────────────────

def _start(host, dev):
    host._sensor_display = lambda d: d
    host._keep_churn_out_of_sql_logger = lambda d: None
    host._poll_device = host._configure_webhooks = host._apply_switch_settings = lambda d: None
    host.deviceStartComm(dev)


def test_a_stale_true_from_the_last_run_is_seeded_false(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": True})
    host = _host(plugin_mod, [plug], monkeypatch, linked=())      # no links yet
    _start(host, plug)
    assert _live_writes(plug) == [("liveConnection", False,
                                   {"uiValue": "not connected", "clearErrorState": False})]
    assert plug.refreshed == 1, "the state list is refreshed so the new state exists"


def test_a_device_made_before_the_state_existed_gets_it(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={})                      # no liveConnection yet
    host = _host(plugin_mod, [plug], monkeypatch, linked=())
    _start(host, plug)
    assert plug.states["liveConnection"] is False


def test_starting_a_device_asks_for_its_link_on_the_next_tick(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug")
    host = _host(plugin_mod, [plug], monkeypatch, linked=())
    _start(host, plug)
    assert host._links_checked == 0.0


# ── disabled, stopped, switched off ──────────────────────────────────────────

def test_a_disabled_device_is_not_connected(plugin_mod, monkeypatch):
    """Two channels share a link; disabling one must not leave it reading True
    because the other still holds the socket open."""
    off = FakeDev(1, "2PM Ch1", states={"liveConnection": True}, enabled=False)
    on  = FakeDev(2, "2PM Ch2", chan="1", states={"liveConnection": True})
    host = _host(plugin_mod, [off, on], monkeypatch)
    host._sync_live_states(1001.0)
    assert off.states["liveConnection"] is False
    assert _live_writes(on) == []


def test_stopping_a_device_writes_false(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": True})
    host = _host(plugin_mod, [plug], monkeypatch)
    host._links[IP].last_msg = time.time()                        # link still live
    assert host._live_wanted(plug) is True
    host.deviceStopComm(plug)
    assert _live_writes(plug) == [("liveConnection", False,
                                   {"uiValue": "not connected", "clearErrorState": False})]
    assert host._links_checked == 0.0, "the link is reviewed on the next tick"


def test_the_tick_writes_nothing_while_the_plugin_stops(plugin_mod, monkeypatch):
    """v4.3.5: a tick or a link frame that lands while the plugin stops must
    not call indigo.* -- Indigo may already be closing its connection."""
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": True})
    host = _host(plugin_mod, [plug], monkeypatch)
    host._stopping = True
    host._links[IP].connected = False
    host._sync_live_states(1001.0)
    assert host._sync_live_state(plug, 1001.0) is False
    assert plug.writes == []


def test_the_sweep_does_not_even_list_devices_while_stopping(plugin_mod, monkeypatch):
    host = _host(plugin_mod, [FakeDev(1, "Bench Plug")], monkeypatch)

    def _no_iter(_filter=None):
        raise AssertionError("indigo.devices was read while the plugin stops")
    plugin_mod.indigo.devices.iter = _no_iter
    host._stopping = True
    host._sync_live_states(1001.0)


def test_a_plugin_stop_leaves_no_device_reading_connected(plugin_mod, monkeypatch):
    """Indigo stops the thread, THEN calls deviceStopComm for every device over
    a connection it is still using (plugin_base._pre_shutdown), THEN shutdown().
    So the stop is where False is written: a plugin that is stopped or disabled
    must not leave its devices saying "connected" until it next starts."""
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": True})
    host = _host(plugin_mod, [plug], monkeypatch)
    host._links[IP].last_msg = time.time()
    host._stopping = True                                         # stop_concurrent_thread ran
    host.deviceStopComm(plug)
    assert _live_writes(plug) == [("liveConnection", False,
                                   {"uiValue": "not connected", "clearErrorState": False})]


def test_a_failed_write_at_stop_cannot_raise(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": True})

    def _boom(*a, **k):
        raise RuntimeError("CClientMgr not created")
    plug.updateStateOnServer = _boom
    host = _host(plugin_mod, [plug], monkeypatch)
    host._stopping = True
    host.deviceStopComm(plug)                                     # must not raise


# ── a device that has never been given the state ─────────────────────────────

def test_a_disabled_device_without_the_state_is_left_alone(plugin_mod, monkeypatch):
    """A device that was disabled before 4.5.0 has never been started since, so
    its state list was never refreshed and it has no liveConnection. Writing a
    state a device does not have is an Error line in the Event Log -- and the
    tick would write it every ten seconds."""
    spare = FakeDev(1, "Spare", states={"deviceOnline": False}, enabled=False)
    host = _host(plugin_mod, [spare], monkeypatch)
    for tick in range(3):
        host._sync_live_states(1001.0 + tick)
    host.deviceStopComm(spare)
    assert spare.writes == []


def test_an_enabled_device_whose_seed_failed_is_put_right_by_the_tick(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={})                      # started, seed write lost
    host = _host(plugin_mod, [plug], monkeypatch)
    host._sync_live_states(1001.0)
    assert plug.states["liveConnection"] is True


def test_every_tick_brings_the_states_into_line(plugin_mod):
    """The sweep must be CALLED from the polling loop, after the links have
    been started or stopped for this tick. Read from the syntax tree, so a
    comment that mentions the call cannot satisfy this."""
    import ast
    import inspect
    import textwrap
    tree = ast.parse(textwrap.dedent(inspect.getsource(plugin_mod.Plugin.runConcurrentThread)))
    calls = [(n.lineno, n.func.attr) for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    lines = {name: line for line, name in calls}
    assert "_sync_live_states" in lines
    assert lines["_sync_live_states"] > lines["_manage_links"]


def test_turning_the_setting_off_reads_not_connected(plugin_mod, monkeypatch):
    plug = FakeDev(1, "Bench Plug", states={"liveConnection": True})
    host = _host(plugin_mod, [plug], monkeypatch)
    host._link_capable = lambda: False
    host._link_warned_import = lambda: True
    host._dup_ids_cached = lambda: set()
    host.live_connection = False
    host._manage_links()
    assert host._links == {}
    host._sync_live_states(1001.0)
    assert plug.states["liveConnection"] is False


# ── types that cannot hold a link ────────────────────────────────────────────

@pytest.mark.parametrize("type_id", ["shellyHT", "shellySmoke", "shellyFlood",
                                     "shellyBluButton", "shellyBluRC4", "shellyBluSensor"])
def test_a_type_with_no_link_is_never_written(plugin_mod, monkeypatch, type_id):
    """A BLU device sits on its gateway's address, where a link IS live. It has
    no liveConnection state, so a write would be an error in the Event Log."""
    dev = FakeDev(1, "Sensor", type_id=type_id)
    host = _host(plugin_mod, [dev], monkeypatch)
    host._sync_live_states(1001.0)
    host.deviceStopComm(dev)
    assert _live_writes(dev) == []
    assert host._live_wanted(dev, 1001.0) is False


def _declared_types():
    text = DEVICES_XML.read_text(encoding="utf-8")
    out = set()
    for block in re.findall(r"<Device [^>]*>.*?</Device>", text, re.S):
        if '<State id="liveConnection">' in block:
            out.add(re.search(r'<Device [^>]*id="(\w+)"', block).group(1))
    return out


def test_the_state_is_declared_for_exactly_the_link_types(plugin_mod):
    assert _declared_types() == set(plugin_mod.LINK_COMPONENTS)


def test_the_state_is_a_boolean_with_plain_labels():
    text = DEVICES_XML.read_text(encoding="utf-8")
    blocks = re.findall(r'<State id="liveConnection">.*?</State>', text, re.S)
    assert blocks
    for block in blocks:
        assert "<ValueType>Boolean</ValueType>" in block
        assert "<TriggerLabel>Live Connection to Indigo</TriggerLabel>" in block


# ── channels share a link ────────────────────────────────────────────────────

def test_both_channels_of_one_shelly_follow_its_link(plugin_mod, monkeypatch):
    ch0 = FakeDev(1, "2PM Ch1", states={"liveConnection": False})
    ch1 = FakeDev(2, "2PM Ch2", chan="1", states={"liveConnection": False})
    host = _host(plugin_mod, [ch0, ch1], monkeypatch)
    host._sync_live_states(1001.0)
    assert ch0.states["liveConnection"] is True and ch1.states["liveConnection"] is True


# ── one bad device does not stop the rest ────────────────────────────────────

def test_a_failed_write_does_not_stop_the_sweep(plugin_mod, monkeypatch):
    bad  = FakeDev(1, "Bad",  states={"liveConnection": False})
    good = FakeDev(2, "Good", chan="1", states={"liveConnection": False})

    def _boom(*a, **k):
        raise RuntimeError("state key not defined")
    bad.updateStateOnServer = _boom
    host = _host(plugin_mod, [bad, good], monkeypatch)
    host._sync_live_states(1001.0)
    assert good.states["liveConnection"] is True


# ── the reports read the same source ─────────────────────────────────────────

def test_the_report_names_devices_by_their_link(plugin_mod, monkeypatch):
    up     = FakeDev(1, "Bench Plug")
    down   = FakeDev(2, "Toaster", ip="192.168.1.14")
    sensor = FakeDev(3, "Flood", type_id="shellyFlood", ip="192.168.1.15")
    spare  = FakeDev(4, "Spare", ip="192.168.1.16", enabled=False)
    host = _host(plugin_mod, [up, down, sensor, spare], monkeypatch)
    assert host._live_report(1001.0) == (["Bench Plug"], ["Toaster"])


def test_the_banner_names_the_devices_without_a_link(plugin_mod, monkeypatch):
    up   = FakeDev(1, "Bench Plug", states={"deviceOnline": True})
    down = FakeDev(2, "Toaster", ip="192.168.1.14", states={"deviceOnline": False})
    host = _host(plugin_mod, [up, down], monkeypatch)
    host.webhook_port, host.webhook_server, host.server_ip = 8178, object(), "192.168.1.2"
    host.subnets_raw, host._zc, host._mdns_map = "192.168.1", None, {}
    host.firmware_notify, host.timestamp_enabled = False, True
    host._links[IP].last_msg = time.time()          # the banner reads the clock
    host._banner_extras = plugin_mod.Plugin._banner_extras.__get__(host)
    extras = dict(host._banner_extras())
    assert extras["Live Connections:"] == "1 of 1 Shellys"
    assert extras["No Live Connection:"] == "Toaster"


def test_the_banner_has_no_missing_line_when_all_are_up(plugin_mod, monkeypatch):
    up = FakeDev(1, "Bench Plug", states={"deviceOnline": True})
    host = _host(plugin_mod, [up], monkeypatch)
    host.webhook_port, host.webhook_server, host.server_ip = 8178, object(), "192.168.1.2"
    host.subnets_raw, host._zc, host._mdns_map = "192.168.1", None, {}
    host.firmware_notify, host.timestamp_enabled = False, True
    host._links[IP].last_msg = time.time()          # the banner reads the clock
    host._banner_extras = plugin_mod.Plugin._banner_extras.__get__(host)
    assert "No Live Connection:" not in dict(host._banner_extras())


def test_a_long_list_of_names_is_cut_short(plugin_mod):
    names = [f"Plug {n}" for n in range(1, 9)]
    assert plugin_mod.short_name_list(names, 4) == "Plug 1, Plug 2, Plug 3, Plug 4 and four more"
    assert plugin_mod.short_name_list(names[:2], 4) == "Plug 1 and Plug 2"


# ── the Shelly's own outbound links say what they are ────────────────────────

@pytest.mark.parametrize("key,must", [("wsConnected", "Outbound Websocket"),
                                      ("cloudConnected", "Shelly Cloud"),
                                      ("mqttConnected", "MQTT Broker")])
def test_the_outbound_link_states_are_labelled_as_the_shellys_own(plugin_mod, key, must):
    label = plugin_mod.dynamic_state_label(key)
    assert must in label and label.startswith("Shelly's Own")


def test_other_dynamic_states_keep_their_plain_label(plugin_mod):
    assert plugin_mod.dynamic_state_label("wifiRssi") == "WifiRssi"


def test_the_state_list_uses_the_honest_label(plugin_mod, monkeypatch):
    dev = FakeDev(1, "Bench Plug", states={"wsConnected": False})
    dev.pluginProps["seenDynamicKeys"] = "wsConnected:b,wifiRssi:n"
    base = type("PluginBase", (), {"getDeviceStateList": lambda self, d: []})
    monkeypatch.setattr(plugin_mod.indigo, "PluginBase", base)
    host = types.SimpleNamespace()
    host._is_valid_state_id = plugin_mod.Plugin._is_valid_state_id.__get__(host)
    host.getDeviceStateDictForBoolTrueFalseType = lambda k, t, c: {"Key": k, "Trigger": t, "Page": c}
    host.getDeviceStateDictForNumberType = lambda k, t, c: {"Key": k, "Trigger": t, "Page": c}
    host.getDeviceStateDictForStringType = lambda k, t, c: {"Key": k, "Trigger": t, "Page": c}
    states = {s["Key"]: s for s in plugin_mod.Plugin.getDeviceStateList(host, dev)}
    assert states["wsConnected"]["Trigger"] == plugin_mod.dynamic_state_label("wsConnected")
    assert states["wifiRssi"]["Trigger"] == "WifiRssi"
