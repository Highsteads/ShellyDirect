#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_firmware.py
# Description: Firmware: whether an update is waiting (a stable version that
#              is strictly newer than the one the device runs, compared as
#              numbers), the notice that says so once for each device and
#              version, Hold Firmware for a whole Shelly, and the hand-started
#              update with its put-back of the outputs afterwards. The real
#              Plugin methods are driven, with requests.get replaced by a
#              recorder, and the tests assert on the requests actually sent.
#              Update Firmware on All Devices plans only versions newer than
#              the running one. The update uses the plan's offer and reads the
#              running version again itself, just before it is sent. A version
#              that cannot be compared is never installed.
# Author:      CliveS & Claude Fable 5.2
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import json
import threading
import types

import pytest

from command_wire import IP, Dev, Resp, Wire, build_rig, levels, read_timeout, refused

MAC = "AABBCC000011"

# What two Plus Plug UKs on 2.2.0 answered (07-12-2026): a beta is listed,
# no stable version at all.
BETA_ONLY = {"beta": {"version": "2.2.2-beta1"}}
INFO_220  = {"app": "PlusPlugUK", "ver": "2.2.0",
             "fw_id": "20261109-150348/2.2.0-g7968dca", "gen": 2, "model": "SNPL-00112UK"}

SEEN = "sysUptime:n,sysUpdateAvailable:b,sysUpdateVersion:s"


class FwDev(Dev):
    """command_wire.Dev plus what the firmware paths touch: batched state
    writes (recorded one list per call) and props writes."""

    def __init__(self, dev_id=101, name="Desk Lamp Plug", props=None, states=None, **kw):
        base = {"mac_address": MAC, "seenDynamicKeys": SEEN}
        base.update(props or {})
        super().__init__(dev_id=dev_id, name=name, props=base, **kw)
        self.states.update(states or {})
        self.batches = []
        self.singles = []

    def updateStatesOnServer(self, kv, **_k):
        # **_k: the plugin passes clearErrorState=False on the firmware
        # states, as Indigo's own call accepts.
        self.batches.append([dict(item) for item in kv])
        for item in kv:
            self.states[item["key"]] = item["value"]

    def updateStateOnServer(self, key, value, **k):
        self.singles.append((key, value))
        super().updateStateOnServer(key, value, **k)

    def replacePluginPropsOnServer(self, props):
        self.pluginProps = dict(props)

    def stateListOrDisplayStateIdChanged(self):
        pass


class Devices:
    """Stands in for indigo.devices."""

    def __init__(self, devs):
        self.devs = list(devs)

    def __getitem__(self, dev_id):
        for dev in self.devs:
            if dev.id == dev_id:
                return dev
        raise KeyError(dev_id)

    def iter(self, *_a, **_k):
        return list(self.devs)


class HookWire(Wire):
    """Wire that can run something when a method is called for the Nth time,
    so a test can make the house move while an update is under way."""

    def __init__(self, clock, script, takes=None):
        super().__init__(clock, script, takes)
        self.hooks = {}

    def on(self, method, nth, fn):
        self.hooks[(method, nth)] = fn

    def __call__(self, url, params=None, timeout=None, **kwargs):
        method = url.rsplit("/rpc/", 1)[-1]
        nth    = len(self.sent(method)) + 1
        hook   = self.hooks.get((method, nth))
        if hook:
            hook()
        return super().__call__(url, params=params, timeout=timeout, **kwargs)


class Pushover:
    def __init__(self):
        self.sent = []

    def isEnabled(self):
        return True

    def isRunning(self):
        return True

    def executeAction(self, action_id, props=None, **_k):
        self.sent.append((action_id, dict(props or {})))


class NowThread:
    """threading.Thread that runs its target at start(), on the caller's
    thread, so a test sees the whole update before the action returns."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


class _Threading:
    """Stands in for the `threading` module inside plugin.py only."""
    Thread = NowThread

    def __getattr__(self, name):
        return getattr(threading, name)


@pytest.fixture
def rig(plugin_mod, monkeypatch):
    r = build_rig(plugin_mod, monkeypatch)
    r.clock.time = r.clock.monotonic          # one clock for time() and monotonic()
    p = r.p
    p.pluginPrefs      = {}
    p.FIRMWARE_WAIT    = 60
    p.mac_verify_secs  = 3600
    p.fail_count       = {}
    p.last_detail      = {}
    p.last_seen        = {}
    p.webhook_repair_fails = {}
    p._mac_verified    = {}
    p._props_lock      = threading.RLock()
    p._firmware_busy   = threading.Lock()
    p._fw_running      = {}
    p._fw_announced    = None
    p._switch_cmd_at   = {}
    p._stopping        = False
    p._identity_warned = set()
    r.fired    = []
    p._fire_trigger = lambda *a, **k: r.fired.append(a)
    r.pushover = Pushover()
    monkeypatch.setattr(plugin_mod.indigo.server, "getPlugin", lambda _id: r.pushover,
                        raising=False)
    monkeypatch.setattr(plugin_mod, "threading", _Threading())

    def house(*devs):
        for dev in devs:
            p._mac_verified[dev.id] = r.clock.now      # identity checked a moment ago
        monkeypatch.setattr(plugin_mod.indigo, "devices", Devices(devs), raising=False)
        return devs[0] if len(devs) == 1 else devs

    def hook_wire(script, takes=None):
        w = HookWire(r.clock, script, takes)
        monkeypatch.setattr(plugin_mod.requests, "get", w)
        return w

    r.house, r.hook_wire = house, hook_wire
    return r


def status(output=None, sys=None, timer=False, **extra):
    """A Shelly.GetStatus answer: a `sys` block and, when `output` is given,
    one switch."""
    data = {"sys": {"uptime": 86400, "available_updates": {}}}
    data["sys"].update(sys or {})
    if output is not None:
        switch = {"id": 0, "output": output, "source": "init"}
        if timer:
            switch.update({"timer_started_at": 1765000000.0, "timer_duration": 2.0})
        data["switch:0"] = switch
    data.update(extra)
    return Resp(data)


PLAIN_CONFIG = Resp({"id": 0, "initial_state": "on", "auto_on": False, "auto_on_delay": 60.0,
                     "auto_off": False, "auto_off_delay": 60.0})


def _plain_english(text):
    assert text.isascii(), text
    assert "|" not in text and "=" not in text and ";" not in text, text


# ── the comparison ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("offered, running, newer", [
    ("2.10.0", "2.9.0",  True),      # numbers, not text: "2.10.0" < "2.9.0" as strings
    ("2.3.0",  "2.2.0",  True),
    ("2.2.1",  "2.2.0",  True),
    ("3.0",    "2.9.9",  True),
    ("2.2.0",  "2.2.0",  False),     # the same version is not an update
    ("2.2",    "2.2.0",  False),     # nor is the same version written shorter
    ("2.0.3",  "2.2.0",  False),     # an older step the device once listed
    ("2.9.0",  "2.10.0", False),
    ("2.2.2-beta1", "2.2.0", False), # a beta tag cannot be ranked, so it is not newer
    ("2.3.0",  "2.2.0-beta4", False),
    ("latest", "2.2.0",  False),
    ("",       "2.2.0",  False),
    (None,     "2.2.0",  False),
    ("2.3.0",  None,     False),
    (2.3,      "2.2.0",  False),
])
def test_newer_means_strictly_newer_compared_as_numbers(plugin_mod, offered, running, newer):
    assert plugin_mod.firmware_is_newer(offered, running) is newer


def test_a_version_is_only_ever_plain_dotted_numbers(plugin_mod):
    key = plugin_mod.firmware_version_key
    assert key("2.10.0") == (2, 10, 0) and key(" 2.2.0 ") == (2, 2, 0)
    for odd in ("2.2.2-beta1", "v2.2.0", "2..0", "2.2.", "", "two", None, 2, "9" * 5000):
        assert key(odd) is None, odd


@pytest.mark.parametrize("block, running, offered", [
    (BETA_ONLY,                                       "2.2.0", ""),   # the house today
    ({},                                              "2.2.0", ""),   # nothing offered
    ({},                                              None,    ""),   # known without the version
    (BETA_ONLY,                                       None,    ""),
    ({"beta": {"version": "2.3.0"}},                  "2.2.0", ""),   # a beta never counts
    ({"beta": {"version": "2.3.0"}, "stable": {"version": "2.2.0"}}, "2.2.0", ""),
    ({"stable": {"version": "2.2.0"}},                "2.2.0", ""),
    ({"stable": {"version": "2.0.3"}},                "2.2.0", ""),
    ({"stable": {"version": "2.3.0"}, **BETA_ONLY},   "2.2.0", "2.3.0"),
    ({"stable": {"version": "2.10.0"}},               "2.9.0", "2.10.0"),
    ({"stable": {"version": "2.3.0-rc1"}},            "2.2.0", ""),   # cannot be ranked
    ({"stable": {}},                                  "2.2.0", ""),
    ({"stable": {"version": "2.3.0"}},                None,    None), # running version unknown
    ({"stable": {"version": "2.3.0"}},                "beta",  None),
    (None,                                            "2.2.0", None), # no block at all
    ("{}",                                            "2.2.0", None),
])
def test_what_a_shelly_is_offered(plugin_mod, block, running, offered):
    assert plugin_mod.firmware_offer(block, running) == offered


# ── the two states, through the real detail sweep ────────────────────────────

def test_a_beta_only_list_clears_both_states_in_one_write(rig):
    """The live fault: every device read update available, with the last
    stable version it had ever listed, while running that version or newer."""
    dev  = rig.house(FwDev(states={"sysUpdateAvailable": True, "sysUpdateVersion": "2.0.3",
                                   "sysUptime": 86400}))
    wire = rig.wire({"Shelly.GetStatus": [status(sys={"available_updates": BETA_ONLY})]})

    rig.p._poll_detail(dev)

    assert dev.batches == [[{"key": "sysUpdateAvailable", "value": False},
                            {"key": "sysUpdateVersion",   "value": ""}]], "one batched write"
    assert [s for s in dev.singles if s[0].startswith("sysUpdate")] == []
    assert wire.sent() == ["Shelly.GetStatus"], "no version read, and nothing asked of the cloud"
    assert rig.log == [], "nothing is logged for it"
    assert rig.fired == [], "and no trigger of the plugin fires"

    rig.p._poll_detail(dev)
    assert len(dev.batches) == 1, "an unchanged answer writes nothing"


@pytest.mark.parametrize("block", [{}, {"beta": {"version": "2.3.0"}}],
                         ids=["empty", "a beta with a plain version"])
def test_a_list_with_no_stable_version_clears_both_states(rig, block):
    dev = rig.house(FwDev(states={"sysUpdateAvailable": True, "sysUpdateVersion": "2.2.0",
                                  "sysUptime": 86400}))
    rig.wire({"Shelly.GetStatus": [status(sys={"available_updates": block})],
              "Shelly.GetDeviceInfo": [Resp(INFO_220)]})
    rig.p._poll_detail(dev)
    assert dev.states["sysUpdateAvailable"] is False and dev.states["sysUpdateVersion"] == ""


@pytest.mark.parametrize("listed", ["2.2.0", "2.0.3"])
def test_a_stable_version_that_is_not_newer_is_not_an_update(rig, listed):
    dev  = rig.house(FwDev(states={"sysUpdateAvailable": True, "sysUpdateVersion": listed,
                                   "sysUptime": 86400}))
    wire = rig.wire({"Shelly.GetStatus": [status(sys={"available_updates":
                                                      {"stable": {"version": listed}}})],
                     "Shelly.GetDeviceInfo": [Resp(INFO_220)]})
    rig.p._poll_detail(dev)
    assert dev.states["sysUpdateAvailable"] is False and dev.states["sysUpdateVersion"] == ""
    assert "Shelly.CheckForUpdate" not in wire.sent()


def test_a_newer_stable_version_is_an_update_and_the_running_version_is_asked_once(rig):
    dev  = rig.house(FwDev(states={"sysUpdateAvailable": False, "sysUpdateVersion": "",
                                   "sysUptime": 86400}))
    wire = rig.wire({"Shelly.GetStatus": [status(sys={"available_updates":
                                                      {"stable": {"version": "2.10.0"}}})],
                     "Shelly.GetDeviceInfo": [Resp({**INFO_220, "ver": "2.9.0"})]})
    rig.p._poll_detail(dev)
    assert dev.batches == [[{"key": "sysUpdateAvailable", "value": True},
                            {"key": "sysUpdateVersion",   "value": "2.10.0"}]]
    rig.clock.now += 300
    rig.p._poll_detail(dev)
    assert wire.sent("Shelly.GetDeviceInfo") == ["Shelly.GetDeviceInfo"], "remembered"
    assert "Shelly.CheckForUpdate" not in wire.sent()


@pytest.mark.parametrize("info", [read_timeout, Resp({"gen": 2}), Resp({"ver": "2.2.2-beta1"}),
                                  Resp({}, status=500)],
                         ids=["no answer", "no version", "a beta", "an error"])
def test_an_unknown_running_version_writes_neither_state(rig, info):
    dev = rig.house(FwDev(states={"sysUpdateAvailable": True, "sysUpdateVersion": "2.0.3",
                                  "sysUptime": 86400}))
    rig.wire({"Shelly.GetStatus": [status(sys={"available_updates":
                                               {"stable": {"version": "2.3.0"}}})],
              "Shelly.GetDeviceInfo": [info]})
    rig.p._poll_detail(dev)
    assert dev.batches == []
    assert dev.states["sysUpdateAvailable"] is True and dev.states["sysUpdateVersion"] == "2.0.3"


def test_a_status_with_no_update_block_writes_neither_state(rig):
    dev = rig.house(FwDev(states={"sysUpdateAvailable": True, "sysUpdateVersion": "2.0.3",
                                  "sysUptime": 86400}))
    rig.wire({"Shelly.GetStatus": [Resp({"sys": {"uptime": 86400}})]})
    rig.p._poll_detail(dev)
    assert dev.batches == []
    assert dev.states["sysUpdateAvailable"] is True and dev.states["sysUpdateVersion"] == "2.0.3"


def test_a_restart_since_the_version_was_read_has_it_read_again(rig):
    """Updated from the Shelly app: the plugin was not told, but the uptime
    shows a restart, and firmware only changes across one."""
    dev  = rig.house(FwDev(states={"sysUpdateAvailable": False, "sysUpdateVersion": "",
                                   "sysUptime": 86400}))
    offer = {"available_updates": {"stable": {"version": "2.3.0"}}}
    wire = rig.wire({"Shelly.GetStatus": [status(sys=offer),
                                          status(sys={**offer, "uptime": 40})],
                     "Shelly.GetDeviceInfo": [Resp(INFO_220), Resp({**INFO_220, "ver": "2.3.0"})]})
    rig.p._poll_detail(dev)
    assert dev.states["sysUpdateAvailable"] is True
    rig.clock.now += 300
    rig.p._poll_detail(dev)
    assert len(wire.sent("Shelly.GetDeviceInfo")) == 2
    assert dev.states["sysUpdateAvailable"] is False and dev.states["sysUpdateVersion"] == ""


def test_a_remembered_version_is_dropped_when_the_device_comes_back(rig):
    dev = rig.house(FwDev(states={"deviceOnline": True}))
    rig.p._fw_running[IP] = (rig.clock.now, "2.2.0")
    rig.p.fail_count[dev.id] = 4
    rig.p._mark_online(dev)
    assert IP not in rig.p._fw_running


def test_a_device_without_the_states_gains_only_what_has_a_value(rig):
    dev = rig.house(FwDev(props={"seenDynamicKeys": "sysUptime:n"}))
    rig.wire({"Shelly.GetStatus": [status(sys={"available_updates": BETA_ONLY})]})
    rig.p._poll_detail(dev)
    assert dev.states.get("sysUpdateAvailable") is False
    assert "sysUpdateVersion" not in dev.states, "a blank creates no state"


# ── the notice ───────────────────────────────────────────────────────────────

def _offering(version):
    return status(sys={"available_updates": {"stable": {"version": version}}})


def _notice_script(version="2.3.0"):
    """A Shelly on 2.2.0 that lists `version`. Shelly.CheckForUpdate is
    scripted only so that code which still calls it is caught by what it
    says, not by the recorder: the plugin must not call it by itself."""
    return {"Shelly.GetStatus":      [_offering(version)],
            "Shelly.GetDeviceInfo":  [Resp(INFO_220)],
            "Shelly.CheckForUpdate": [Resp({"stable": {"version": version}})]}


def test_the_notice_says_which_device_and_which_versions(rig):
    rig.house(FwDev())
    rig.wire(_notice_script())
    rig.p._firmware_daily_check()
    assert len(rig.pushover.sent) == 1
    action, props = rig.pushover.sent[0]
    assert action == "send" and props["msgTitle"] == "New Shelly firmware for one device"
    assert props["msgBody"] == (
        "Firmware 2.3.0 is ready for Desk Lamp Plug, which is on 2.2.0. To install it, "
        "use Plugins, Shelly Direct, Update Firmware on All Devices. This notice is not "
        "repeated.")
    assert rig.log == [("INFO", f'{props["msgTitle"]}. {props["msgBody"]}')]
    _plain_english(props["msgTitle"])
    _plain_english(props["msgBody"])


def test_the_notice_is_not_repeated_the_next_day(rig):
    dev = rig.house(FwDev())
    rig.wire(_notice_script())
    rig.p._firmware_daily_check()
    rig.p._firmware_daily_check()
    rig.p._firmware_daily_check()
    assert len(rig.pushover.sent) == 1 and len(rig.log) == 1
    assert dev.batches == [] and dev.singles == [], "the notice writes no state"


def test_the_notice_is_not_repeated_after_a_plugin_restart(rig, plugin_mod):
    rig.house(FwDev())
    rig.wire(_notice_script())
    rig.p._firmware_daily_check()
    assert json.loads(rig.p.pluginPrefs["firmwareAnnounced"]) == {MAC: "2.3.0"}

    again = object.__new__(plugin_mod.Plugin)             # a new run, the same saved prefs
    again.__dict__.update(rig.p.__dict__)
    again._fw_announced = None
    again._fw_running   = {}
    again._firmware_daily_check()
    assert len(rig.pushover.sent) == 1 and len(rig.log) == 1


def test_a_newer_version_is_news_once(rig):
    rig.house(FwDev())
    wire = rig.wire(_notice_script())
    rig.p._firmware_daily_check()
    wire.script["Shelly.GetStatus"] = [_offering("2.3.1")]
    rig.p._firmware_daily_check()
    rig.p._firmware_daily_check()
    assert len(rig.pushover.sent) == 2
    assert "Firmware 2.3.1 is ready" in rig.pushover.sent[1][1]["msgBody"]
    assert json.loads(rig.p.pluginPrefs["firmwareAnnounced"]) == {MAC: "2.3.1"}


def test_a_device_that_turns_up_later_is_named_alone(rig):
    first  = FwDev(101, "Desk Lamp Plug")
    second = FwDev(102, "Kettle Plug", enabled=False,
                   props={"ip_address": "192.168.1.51", "mac_address": "AABBCC000012"})
    rig.house(first, second)
    rig.wire(_notice_script())
    rig.p._firmware_daily_check()
    second.enabled = True
    rig.p._firmware_daily_check()
    assert len(rig.pushover.sent) == 2
    body = rig.pushover.sent[1][1]["msgBody"]
    assert "Kettle Plug" in body and "Desk Lamp Plug" not in body


def test_the_check_never_makes_a_shelly_ask_the_cloud(rig):
    rig.house(FwDev())
    wire = rig.wire(_notice_script())
    rig.p._firmware_daily_check()
    assert "Shelly.CheckForUpdate" not in wire.sent()
    assert set(wire.sent()) == {"Shelly.GetStatus", "Shelly.GetDeviceInfo"}


@pytest.mark.parametrize("block", [BETA_ONLY, {}, {"stable": {"version": "2.2.0"}},
                                   {"stable": {"version": "2.0.3"}}],
                         ids=["a beta only", "empty", "the running version", "an older one"])
def test_nothing_is_said_when_nothing_newer_is_waiting(rig, block):
    rig.house(FwDev())
    rig.wire({"Shelly.GetStatus":      [status(sys={"available_updates": block})],
              "Shelly.GetDeviceInfo":  [Resp(INFO_220)],
              "Shelly.CheckForUpdate": [Resp(block)]})
    rig.p._firmware_daily_check()
    assert rig.pushover.sent == [] and rig.log == []
    assert "firmwareAnnounced" not in rig.p.pluginPrefs


def test_a_held_device_is_not_in_the_notice(rig):
    rig.house(FwDev(101, "Server Feed Plug", props={"hold_firmware": True}))
    wire = rig.wire(_notice_script())
    rig.p._firmware_daily_check()
    assert rig.pushover.sent == [] and rig.log == []
    assert wire.sent() == [], "a held Shelly is not even asked"


def test_only_the_devices_that_are_not_held_are_named(rig):
    held = FwDev(101, "Server Feed Plug", props={"hold_firmware": True,
                                                 "ip_address": "192.168.1.51",
                                                 "mac_address": "AABBCC000012"})
    free = FwDev(102, "Desk Lamp Plug")
    rig.house(held, free)
    rig.wire(_notice_script())
    rig.p._firmware_daily_check()
    assert len(rig.pushover.sent) == 1
    props = rig.pushover.sent[0][1]
    assert props["msgTitle"] == "New Shelly firmware for one device"
    assert "Desk Lamp Plug" in props["msgBody"]
    assert "Server Feed Plug" not in props["msgBody"] and "Hold" not in props["msgBody"]


def test_a_two_channel_shelly_is_held_when_either_channel_is(rig):
    ch1 = FwDev(101, "Twin Relay 1")
    ch2 = FwDev(102, "Twin Relay 2", props={"channel_id": "1", "hold_firmware": True})
    rig.house(ch1, ch2)
    wire = rig.wire({**_update_script(), **_notice_script()})
    rig.p._firmware_daily_check()
    assert rig.pushover.sent == [] and rig.log == []
    assert rig.p._update_firmware(ch1) == "Twin Relay 1 is held, so it was left alone"
    assert wire.sent() == [], "it is not asked, and not updated through its other channel"


def test_a_disabled_channel_that_is_held_still_holds_the_shelly(rig):
    ch1 = FwDev(101, "Twin Relay 1")
    ch2 = FwDev(102, "Twin Relay 2", enabled=False,
                props={"channel_id": "1", "hold_firmware": True})
    rig.house(ch1, ch2)
    wire = rig.wire(_update_script())
    assert rig.p._update_firmware(ch1) == "Twin Relay 1 is held, so it was left alone"
    assert wire.sent() == []


def test_a_shelly_with_a_wrong_device_at_its_address_is_not_named(rig):
    dev = rig.house(FwDev())
    rig.p._identity_bad[dev.id] = "AABBCC0000FF"
    wire = rig.wire(_notice_script())
    rig.p._firmware_daily_check()
    assert rig.pushover.sent == [] and wire.sent() == []


def test_the_check_does_nothing_once_the_plugin_is_stopping(rig):
    rig.house(FwDev())
    wire = rig.wire(_notice_script())
    rig.p._stopping = True
    rig.p._firmware_daily_check()
    assert rig.pushover.sent == [] and rig.log == [] and wire.sent() == []


def test_the_notice_for_three_devices(plugin_mod):
    title, body = plugin_mod.firmware_notice([("Porch Relay", "2.2.0", "2.3.0"),
                                              ("Desk Lamp Plug", "2.2.0", "2.3.0"),
                                              ("Kettle Plug", "2.2.0", "2.3.0")])
    assert title == "New Shelly firmware for three devices"
    assert body == ("Firmware 2.3.0 is ready for Desk Lamp Plug, Kettle Plug and Porch Relay, "
                    "which are on 2.2.0. To install it, use Plugins, Shelly Direct, Update "
                    "Firmware on All Devices. This notice is not repeated.")
    _plain_english(title)
    _plain_english(body)


def test_the_notice_with_two_versions_and_mixed_running_versions(plugin_mod):
    title, body = plugin_mod.firmware_notice([("Porch Relay", "2.0.3", "2.3.0"),
                                              ("Desk Lamp Plug", "2.2.0", "2.3.0"),
                                              ("Gate Relay", None, "1.7.1")])
    assert title == "New Shelly firmware for three devices"
    assert body == ("Firmware 1.7.1 is ready for Gate Relay, which is on an older version. "
                    "Firmware 2.3.0 is ready for Desk Lamp Plug and Porch Relay, which are on "
                    "older versions. To install them, use Plugins, Shelly Direct, Update "
                    "Firmware on All Devices. This notice is not repeated.")
    _plain_english(body)


def test_a_long_notice_is_cut_to_whole_names_and_stays_under_the_limit(plugin_mod):
    waiting = [(f"Outbuilding Socket Number {n:02d} By The Far Wall", "2.2.0", "2.3.0")
               for n in range(40)]
    title, body = plugin_mod.firmware_notice(waiting)
    assert title == "New Shelly firmware for 40 devices"
    assert len(body) <= 1024
    assert body.endswith("This notice is not repeated.") and " more, which are on 2.2.0." in body
    _plain_english(body)


# ── the hand-started update ──────────────────────────────────────────────────

def _action(dev):
    return types.SimpleNamespace(deviceId=dev.id, props={})


def _update_script(before=False, after=True, config=PLAIN_CONFIG, **extra):
    """A Shelly on 2.2.0 offered 2.3.0 that installs it and restarts. Its one
    output reads `before` at the snapshot and `after` once it is back."""
    script = {
        "Shelly.CheckForUpdate": [Resp({"stable": {"version": "2.3.0",
                                                   "build_id": "20270105-101500/2.3.0-g1a2b3c4"}})],
        "Shelly.GetDeviceInfo":  [Resp(INFO_220), Resp({**INFO_220, "ver": "2.3.0"})],
        "Shelly.GetStatus":      [status(output=before), status(output=after)],
        "Shelly.Update":         [Resp(None)],
        "Switch.GetConfig":      [config],
        "Switch.Set":            [Resp({"was_on": after})],
    }
    script.update(extra)
    return script


def _result(rig):
    lines = [m for m in levels(rig, "INFO") if m.startswith("Firmware: ")]
    assert len(lines) == 1, rig.log
    return lines[0]


def _sets(wire):
    return [(c["params"]["id"], c["params"]["on"]) for c in wire.calls
            if c["method"] == "Switch.Set"]


def test_an_update_puts_back_an_output_the_restart_changed(rig):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(before=False, after=True))

    rig.p.actionUpdateFirmware(_action(dev))

    assert _result(rig) == "Firmware: Desk Lamp Plug is now on 2.3.0."
    assert _sets(wire) == [(0, "false")], "switched back off, once"
    assert levels(rig, "WARNING") == [
        "[Desk Lamp Plug] The restart switched it on, and it was off before the update, "
        "so it was switched back off."]
    assert wire.sent("Shelly.Update") == ["Shelly.Update"]
    assert IP not in rig.p._fw_running, "the version it ran is forgotten"
    _plain_english(levels(rig, "WARNING")[0])


def test_an_update_that_changes_no_output_sends_nothing_more(rig):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(before=True, after=True))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == "Firmware: Desk Lamp Plug is now on 2.3.0."
    assert _sets(wire) == [] and wire.sent("Switch.GetConfig") == []
    assert levels(rig, "WARNING") == []


def test_a_second_update_while_one_runs_is_refused(rig):
    dev  = rig.house(FwDev())
    wire = rig.wire({})
    assert rig.p._firmware_busy.acquire(blocking=False)
    try:
        rig.p.actionUpdateFirmware(_action(dev))
    finally:
        rig.p._firmware_busy.release()
    assert levels(rig, "WARNING") == [
        "A firmware update is already running. Try again when it has finished."]
    assert wire.sent() == [], "nothing at all is sent to the Shelly"
    assert rig.p._firmware_busy.acquire(blocking=False), "and the lock was not taken or lost"


def test_an_update_that_is_accepted_and_not_installed_is_reported_as_such(rig):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(**{"Shelly.GetDeviceInfo": [Resp(INFO_220)]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == ("Firmware: Desk Lamp Plug is still on 2.2.0: the Shelly took the "
                            "request to update to 2.3.0 but had not installed it after one "
                            "minute.")
    assert len(wire.sent("Shelly.GetDeviceInfo")) == 1 + 6, "read back every 10 s for a minute"
    assert _sets(wire) == [] and wire.sent("Shelly.GetStatus") == ["Shelly.GetStatus"]


def test_a_device_that_does_not_come_back_is_reported_as_such(rig):
    dev = rig.house(FwDev())
    rig.wire(_update_script(**{"Shelly.GetDeviceInfo": [Resp(INFO_220), read_timeout]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == ("Firmware: Desk Lamp Plug did not come back on 2.3.0 within one "
                            "minute.")


@pytest.mark.parametrize("answer", [
    read_timeout,
    Resp({"code": -103, "message": "Resource unavailable"}),
    Resp({"code": 401, "message": "Unauthorized"}, status=401),
    Resp([]),
], ids=["no answer", "an error body", "an error status", "not an object"])
def test_a_failed_check_is_never_called_up_to_date(rig, answer):
    dev  = rig.house(FwDev())
    wire = rig.wire({"Shelly.CheckForUpdate": [answer]})
    rig.p.actionUpdateFirmware(_action(dev))
    result = _result(rig)
    assert result.startswith("Firmware: Desk Lamp Plug could not be checked for an update (")
    assert result.endswith("so nothing was installed.")
    assert "up to date" not in result
    assert wire.sent() == ["Shelly.CheckForUpdate"]


@pytest.mark.parametrize("answer", [Resp({}), Resp(BETA_ONLY)], ids=["empty", "a beta only"])
def test_no_stable_version_is_up_to_date(rig, answer):
    dev  = rig.house(FwDev())
    wire = rig.wire({"Shelly.CheckForUpdate": [answer]})
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == "Firmware: Desk Lamp Plug is already up to date."
    assert wire.sent() == ["Shelly.CheckForUpdate"]


@pytest.mark.parametrize("listed", ["2.2.0", "2.0.3"])
def test_a_listed_version_that_is_not_newer_is_not_installed(rig, listed):
    dev  = rig.house(FwDev())
    wire = rig.wire({"Shelly.CheckForUpdate": [Resp({"stable": {"version": listed}})],
                     "Shelly.GetDeviceInfo":  [Resp(INFO_220)]})
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == "Firmware: Desk Lamp Plug is already up to date."
    assert "Shelly.Update" not in wire.sent()


def test_no_update_when_the_running_version_cannot_be_read(rig):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(**{"Shelly.GetDeviceInfo": [read_timeout]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == ("Firmware: Desk Lamp Plug was not updated, because the version it "
                            "runs could not be read.")
    assert "Shelly.Update" not in wire.sent()


@pytest.mark.parametrize("answer", [
    read_timeout,
    Resp({"code": -103, "message": "Resource unavailable"}),
    Resp({}),
    Resp({"sys": {}, "switch:0": {"id": 0}}),
], ids=["no answer", "an error body", "an empty answer", "a switch that does not say"])
def test_no_snapshot_no_update(rig, answer):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(**{"Shelly.GetStatus": [answer]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == ("Firmware: Desk Lamp Plug was not updated, because its outputs "
                            "could not be read first and so could not have been put back "
                            "afterwards.")
    assert "Shelly.Update" not in wire.sent(), "the update was never started"


def test_a_shelly_with_no_switch_is_still_updated(rig):
    dev  = rig.house(FwDev(name="Hall Dimmer", type_id="shellyDimmer"))
    wire = rig.wire(_update_script(**{"Shelly.GetStatus": [status()]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == "Firmware: Hall Dimmer is now on 2.3.0."
    assert wire.sent("Shelly.GetStatus") == ["Shelly.GetStatus"], "nothing to read afterwards"


def test_an_update_the_shelly_refuses_is_not_waited_for(rig):
    dev  = rig.house(FwDev())
    rig.wire(_update_script(**{"Shelly.Update": [
        Resp({"code": -114, "message": "Not committed"})]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == "Firmware: Desk Lamp Plug could not be updated (Not committed)."
    assert rig.clock.slept == []


def test_an_update_that_never_reached_the_shelly_is_not_waited_for(rig):
    dev = rig.house(FwDev())
    rig.wire(_update_script(**{"Shelly.Update": [refused]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig).startswith("Firmware: Desk Lamp Plug could not be updated (")
    assert rig.clock.slept == []


def test_an_update_whose_reply_was_lost_is_judged_by_the_version_read_back(rig):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(before=False, after=True,
                                   **{"Shelly.Update": [read_timeout]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == "Firmware: Desk Lamp Plug is now on 2.3.0."
    assert wire.sent("Shelly.Update") == ["Shelly.Update"], "never asked twice"
    assert _sets(wire) == [(0, "false")]


def test_the_plugin_stopping_ends_the_wait_and_sends_nothing(rig):
    dev  = rig.house(FwDev())
    wire = rig.hook_wire(_update_script(before=False, after=True))
    wire.on("Shelly.Update", 1, lambda: setattr(rig.p, "_stopping", True))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == ("Firmware: Desk Lamp Plug was still updating when the plugin "
                            "stopped.")
    assert rig.clock.slept == [10] and _sets(wire) == []
    assert len(wire.sent("Shelly.GetDeviceInfo")) == 1, "not asked again once stopping"


# ── the put-back: each reason alone leaves the output as it is ───────────────

def _left_alone(rig, wire, because):
    assert _result(rig) == "Firmware: Desk Lamp Plug is now on 2.3.0."
    assert _sets(wire) == [], "no command was sent"
    warnings = levels(rig, "WARNING")
    assert len(warnings) == 1, warnings
    assert warnings[0].endswith(f"It was not switched back, because {because}."), warnings[0]
    _plain_english(warnings[0])
    return warnings[0]


def test_a_relay_caught_with_its_timer_running_is_never_switched_again(rig):
    """A door or gate pulse: on for two seconds at the snapshot, off again
    by itself. Sending the snapshot back would open the door."""
    dev  = rig.house(FwDev(name="Desk Lamp Plug"))
    wire = rig.wire(_update_script(**{"Shelly.GetStatus": [status(output=True, timer=True),
                                                         status(output=False)]}))
    rig.p.actionUpdateFirmware(_action(dev))
    line = _left_alone(rig, wire, "one of its own timers was running when the update started")
    assert line.startswith("[Desk Lamp Plug] The restart left it off, and it was on before "
                           "the update.")
    assert wire.sent("Switch.GetConfig") == []


@pytest.mark.parametrize("config", [
    {"auto_off": True,  "auto_off_delay": 2.0, "auto_on": False},
    {"auto_off": False, "auto_on": True, "auto_on_delay": 5.0},
], ids=["auto_off", "auto_on"])
def test_a_relay_set_to_switch_itself_back_is_left_alone(rig, config):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(before=True, after=False, config=Resp({"id": 0, **config})))
    rig.p.actionUpdateFirmware(_action(dev))
    _left_alone(rig, wire, "it is set on the device to switch itself back after a time")


@pytest.mark.parametrize("config", [
    read_timeout,
    Resp({"code": -105, "message": "Argument 'id', value 0 not found!"}),
    Resp({}, status=500),
    Resp({"id": 0, "auto_off": False}),
    Resp({"id": 0, "auto_off": "false", "auto_on": "false"}),
], ids=["no answer", "an error body", "an error status", "half an answer", "text not booleans"])
def test_no_put_back_when_the_switch_settings_cannot_be_read(rig, config):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(before=False, after=True, config=config))
    rig.p.actionUpdateFirmware(_action(dev))
    _left_alone(rig, wire, "its settings could not be read, so it may be a relay that "
                           "switches itself back")


def test_a_command_from_indigo_during_the_update_is_not_undone(rig, plugin_mod):
    dev  = rig.house(FwDev())
    wire = rig.hook_wire(_update_script(before=False, after=True))
    turn_on = types.SimpleNamespace(deviceAction=plugin_mod.indigo.kDeviceAction.TurnOn)
    wire.on("Shelly.GetDeviceInfo", 2, lambda: rig.p.actionControlDevice(turn_on, dev))

    rig.p.actionUpdateFirmware(_action(dev))

    assert _sets(wire) == [(0, "true")], "Indigo's own command, and no put-back after it"
    warnings = levels(rig, "WARNING")
    assert len(warnings) == 1
    assert warnings[0].endswith("It was not switched back, because Indigo sent it a command "
                                "while it was updating.")


def test_a_command_from_before_the_snapshot_does_not_stop_the_put_back(rig):
    dev  = rig.house(FwDev())
    rig.p._switch_cmd_at[(IP, 0)] = rig.clock.now - 1
    wire = rig.wire(_update_script(before=False, after=True))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _sets(wire) == [(0, "false")]


def test_nothing_is_put_back_once_the_plugin_is_stopping(rig):
    dev  = rig.house(FwDev())
    wire = rig.hook_wire(_update_script(before=False, after=True))
    wire.on("Shelly.GetStatus", 2, lambda: setattr(rig.p, "_stopping", True))
    rig.p.actionUpdateFirmware(_action(dev))
    _left_alone(rig, wire, "the plugin is stopping")


def test_a_lock_off_device_is_never_put_back_to_off(rig):
    dev  = rig.house(FwDev(props={"lock_off": True}))
    wire = rig.wire(_update_script(before=False, after=True))
    rig.p.actionUpdateFirmware(_action(dev))
    _left_alone(rig, wire, "Lock Off is ticked, so Indigo never switches it off")
    assert wire.sent("Switch.GetConfig") == []


def test_a_lock_off_device_the_restart_switched_off_is_put_back_on(rig):
    dev  = rig.house(FwDev(props={"lock_off": True}))
    wire = rig.wire(_update_script(before=True, after=False))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _sets(wire) == [(0, "true")]
    assert levels(rig, "WARNING") == [
        "[Desk Lamp Plug] The restart switched it off, and it was on before the update, "
        "so it was switched back on."]


def test_the_put_back_is_sent_once_even_when_its_reply_is_lost(rig):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(before=False, after=True, **{
        "Switch.Set":       [read_timeout],
        "Switch.GetStatus": [Resp({"id": 0, "output": True, "source": "init"})]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _sets(wire) == [(0, "false")], "read back, never sent again"
    assert wire.sent("Switch.GetStatus") == ["Switch.GetStatus"]
    warnings = levels(rig, "WARNING")
    assert len(warnings) == 2 and "was not sent again" in warnings[0]
    assert warnings[1] == ("[Desk Lamp Plug] The restart switched it on, and no reply came "
                           "back to the command to switch it back off, so it may still be on.")


def test_outputs_that_cannot_be_read_afterwards_are_left_alone(rig):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(**{"Shelly.GetStatus": [status(output=False), read_timeout]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == "Firmware: Desk Lamp Plug is now on 2.3.0."
    assert _sets(wire) == []
    assert levels(rig, "WARNING") == [
        "[Desk Lamp Plug] Its outputs could not be read after the update, so nothing was "
        "switched back."]


def test_each_output_of_a_two_channel_shelly_is_judged_by_itself(rig):
    ch1 = FwDev(101, "Twin Relay 1")
    ch2 = FwDev(102, "Twin Relay 2", props={"channel_id": "1", "lock_off": True})
    rig.house(ch1, ch2)

    def two(first, second):
        return Resp({"sys": {"uptime": 9}, "switch:0": {"id": 0, "output": first},
                     "switch:1": {"id": 1, "output": second}})

    wire = rig.wire(_update_script(**{"Shelly.GetStatus": [two(False, False), two(True, True)]}))
    rig.p.actionUpdateFirmware(_action(ch1))
    assert _sets(wire) == [(0, "false")], "channel 1 is locked on, so only channel 0 goes back"
    assert levels(rig, "WARNING") == [
        "[Twin Relay 1] The restart switched output 0 on, and it was off before the update, "
        "so it was switched back off. The restart left output 1 on, and it was off before "
        "the update. It was not switched back, because Lock Off is ticked, so Indigo never "
        "switches it off."]


# ── Set Firmware Hold ────────────────────────────────────────────────────────

@pytest.mark.parametrize("type_id", ["shellyBluButton", "shellyBluSensor", "shellyHT"])
def test_firmware_hold_is_not_set_on_a_device_with_no_firmware_to_hold(rig, type_id):
    dev = rig.house(FwDev(name="Hall Button", type_id=type_id))
    before = dict(dev.pluginProps)
    rig.p.actionSetFirmwareHold(types.SimpleNamespace(deviceId=dev.id, props={"hold": True}))
    assert dev.pluginProps == before, "no prop is written"
    assert levels(rig, "WARNING") == [
        "[Hall Button] has no firmware that is updated from here, so there is nothing to hold"]


# ── Check Firmware Versions (hand-started) ───────────────────────────────────

def test_the_menu_check_does_not_call_a_refusal_up_to_date(rig):
    rig.house(FwDev())
    rig.wire({"Shelly.CheckForUpdate": [Resp({"code": -103, "message": "Resource unavailable"})]})
    rig.p._menu_check_firmware_body()
    assert not any("up to date" in line for _level, line in rig.log)
    assert levels(rig, "WARNING") == [
        f"[Desk Lamp Plug] ({IP}) firmware check failed: Resource unavailable"]


@pytest.mark.parametrize("listed, said", [
    ("2.3.0", "update available: 2.3.0 (it runs 2.2.0)"),
    ("2.2.0", "up to date"),
    ("2.0.3", "up to date"),
    ("",      "up to date"),
])
def test_the_menu_check_compares_the_offer_with_the_running_version(rig, listed, said):
    """A Shelly on 2.2.0 that still lists 2.2.0 or 2.0.3 has no update."""
    rig.house(FwDev())
    stable = {"stable": {"version": listed}} if listed else {}
    rig.wire({"Shelly.CheckForUpdate": [Resp(stable)],
              "Shelly.GetDeviceInfo":  [Resp(INFO_220)]})
    rig.p._menu_check_firmware_body()
    assert f"[Desk Lamp Plug] ({IP}) firmware {said}" in levels(rig, "INFO")


def test_the_menu_check_does_not_call_an_offer_it_cannot_compare_an_update(rig):
    rig.house(FwDev())
    rig.wire({"Shelly.CheckForUpdate": [Resp({"stable": {"version": "2.3.0"}})],
              "Shelly.GetDeviceInfo":  [read_timeout]})
    rig.p._menu_check_firmware_body()
    lines = levels(rig, "INFO")
    assert not any("update available" in m or "up to date" in m for m in lines)
    assert (f"[Desk Lamp Plug] ({IP}) firmware is offered 2.3.0, but the version it runs "
            f"could not be read, so it may not be newer") in lines


def test_the_menu_check_says_when_two_versions_cannot_be_compared(rig):
    rig.house(FwDev())
    rig.wire({"Shelly.CheckForUpdate": [Resp({"stable": {"version": "2.2.0-rc1"}})],
              "Shelly.GetDeviceInfo":  [Resp(dict(INFO_220, ver="2.2.0-beta1"))]})
    rig.p._menu_check_firmware_body()
    assert (f"[Desk Lamp Plug] ({IP}) firmware is offered 2.2.0-rc1, which could not be "
            f"compared with the version it runs, so it may not be newer") in levels(rig, "INFO")


def test_the_menu_check_asks_a_shelly_with_no_offer_only_once(rig):
    rig.house(FwDev())
    wire = rig.wire({"Shelly.CheckForUpdate": [Resp({})]})
    rig.p._menu_check_firmware_body()
    assert wire.sent() == ["Shelly.CheckForUpdate"], "no offer, so no version read"
    assert f"[Desk Lamp Plug] ({IP}) firmware up to date" in levels(rig, "INFO")


def test_the_menu_check_shows_an_odd_offer_short_and_in_ascii(rig):
    rig.house(FwDev())
    odd = "2.3.0-\u00e9t\u00e9\n" + "x" * 80
    rig.wire({"Shelly.CheckForUpdate": [Resp({"stable": {"version": odd}})],
              "Shelly.GetDeviceInfo":  [Resp({**INFO_220, "mac": MAC})]})
    rig.p._menu_check_firmware_body()
    line = next(m for m in levels(rig, "INFO") if "is offered" in m)
    assert line.isascii() and "\n" not in line
    assert "x" * 30 not in line, "the offered text is cut short"


def test_the_menu_check_does_not_quote_another_shellys_version(rig):
    """Another Shelly at the address answers with an older version: the check
    must not call the offer an update on the strength of it."""
    rig.house(FwDev())
    rig.wire({"Shelly.CheckForUpdate": [Resp({"stable": {"version": "2.2.0"}})],
              "Shelly.GetDeviceInfo":  [Resp(dict(OTHER_INFO, ver="2.0.3"))]})
    rig.p._menu_check_firmware_body()
    lines = levels(rig, "INFO")
    assert not any("update available" in m or "2.0.3" in m for m in lines)
    assert any("the version it runs could not be read" in m for m in lines)


def test_the_menu_check_reads_the_running_version_afresh(rig):
    """A version remembered from before an update made elsewhere is not used."""
    rig.house(FwDev())
    rig.p._fw_running[IP] = (rig.clock.now, "2.2.0", MAC)
    rig.wire({"Shelly.CheckForUpdate": [Resp({"stable": {"version": "2.3.0"}})],
              "Shelly.GetDeviceInfo":  [Resp(dict(INFO_220, ver="2.3.0"))]})
    rig.p._menu_check_firmware_body()
    assert f"[Desk Lamp Plug] ({IP}) firmware up to date" in levels(rig, "INFO")


# ── carried from the audit of 4.5.5 ─────────────────────────────────────────
# N1: a notice is recorded as said only once it has been sent (or there is no
# Pushover to send it through).

def test_a_notice_whose_push_fails_is_sent_again_at_the_next_check(rig):
    rig.house(FwDev())
    rig.wire(_notice_script())
    calls = []

    def flaky(action_id, props=None, **_k):
        calls.append(action_id)
        if len(calls) == 1:
            raise RuntimeError("Pushover is restarting")
        rig.pushover.sent.append((action_id, dict(props or {})))
    rig.pushover.executeAction = flaky
    rig.p._firmware_daily_check()
    assert rig.pushover.sent == [] and "firmwareAnnounced" not in rig.p.pluginPrefs
    rig.p._firmware_daily_check()
    assert len(rig.pushover.sent) == 1
    assert json.loads(rig.p.pluginPrefs["firmwareAnnounced"]) == {MAC: "2.3.0"}
    rig.p._firmware_daily_check()
    assert len(rig.pushover.sent) == 1, "said once it went"


def test_a_notice_waits_for_a_pushover_that_is_not_running_yet(rig):
    rig.house(FwDev())
    rig.wire(_notice_script())
    rig.pushover.isRunning = lambda: False
    rig.p._firmware_daily_check()
    assert rig.pushover.sent == [] and "firmwareAnnounced" not in rig.p.pluginPrefs
    rig.pushover.isRunning = lambda: True
    rig.p._firmware_daily_check()
    assert len(rig.pushover.sent) == 1


@pytest.mark.parametrize("installed", [False, True], ids=["no Pushover", "Pushover disabled"])
def test_without_pushover_the_event_log_line_is_the_notice(rig, monkeypatch, installed):
    rig.house(FwDev())
    rig.wire(_notice_script())
    if installed:
        rig.pushover.isEnabled = lambda: False
    else:
        monkeypatch.setattr(rig.mod.indigo.server, "getPlugin", lambda _id: None, raising=False)
    rig.p._firmware_daily_check()
    rig.p._firmware_daily_check()
    assert len(rig.log) == 1 and rig.pushover.sent == []
    assert json.loads(rig.p.pluginPrefs["firmwareAnnounced"]) == {MAC: "2.3.0"}


# N2: the detail sweep is stamped before the update states are written.

def test_a_refused_state_write_does_not_make_the_sweep_run_every_tick(rig):
    dev = rig.house(FwDev(states={"sysUpdateAvailable": True, "sysUpdateVersion": "2.0.3",
                                  "sysUptime": 86400}))
    rig.wire({"Shelly.GetStatus": [status(sys={"available_updates": BETA_ONLY})]})

    def refuse(kv, **_k):
        raise RuntimeError("state write refused")
    dev.updateStatesOnServer = refuse
    rig.p._poll_detail(dev)
    rig.p._poll_detail(dev)
    assert rig.p.last_detail[dev.id] == rig.clock.now
    said = [m for lvl, m in rig.p.logger.lines if "firmware states not written" in m]
    assert len(said) == 1, "said once, not every sweep"
    assert rig.log == []


# N4: a remembered running version belongs to the Shelly it was read from.

def test_a_version_remembered_from_another_shelly_is_not_used(rig):
    dev = rig.house(FwDev(states={"sysUpdateAvailable": False, "sysUpdateVersion": "",
                                  "sysUptime": 86400}))
    rig.p._fw_running[IP] = (rig.clock.now, "1.0.0", "AABBCC0000FF")
    wire = rig.wire({"Shelly.GetStatus": [_offering("2.3.0")],
                     "Shelly.GetDeviceInfo": [Resp({**INFO_220, "mac": MAC})]})
    rig.p._poll_detail(dev)
    assert wire.sent("Shelly.GetDeviceInfo") == ["Shelly.GetDeviceInfo"], "read again"
    assert dev.states["sysUpdateAvailable"] is True and dev.states["sysUpdateVersion"] == "2.3.0"
    assert rig.p._fw_running[IP][1:] == ("2.2.0", MAC)


def test_a_version_read_from_another_shelly_is_unknown(rig):
    dev = rig.house(FwDev(states={"sysUpdateAvailable": False, "sysUpdateVersion": "",
                                  "sysUptime": 86400}))
    rig.wire({"Shelly.GetStatus": [_offering("2.3.0")],
              "Shelly.GetDeviceInfo": [Resp({**INFO_220, "ver": "1.0.0", "mac": "AABBCC0000FF"})]})
    rig.p._poll_detail(dev)
    assert dev.batches == [], "never read as update available"
    assert IP not in rig.p._fw_running


# N6: the Shelly's own reason for a refusal sent with an error status.

def test_an_update_refused_with_an_error_status_gives_the_shellys_reason(rig):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(**{"Shelly.Update": [
        Resp({"code": -1, "message": "Not committed"}, status=500)]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == "Firmware: Desk Lamp Plug could not be updated (Not committed)."
    assert _sets(wire) == [] and wire.sent("Shelly.Update") == ["Shelly.Update"]


def test_a_check_refused_with_an_error_status_gives_the_shellys_reason(rig):
    rig.house(FwDev())
    rig.wire({"Shelly.CheckForUpdate": [Resp({"code": -103, "message": "Not committed"},
                                             status=500)]})
    rig.p._menu_check_firmware_body()
    assert levels(rig, "WARNING") == [
        f"[Desk Lamp Plug] ({IP}) firmware check failed: Not committed"]


def test_an_error_status_without_a_reason_still_fails(rig):
    dev  = rig.house(FwDev())
    rig.wire(_update_script(**{"Shelly.Update": [Resp("busy", status=503)]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert "could not be updated (503 error)" in _result(rig)


# N7: plain ASCII digits, and a notice cut at a whole sentence.

def test_a_version_is_ascii_digits_only(plugin_mod):
    arabic_indic = "٢.٣.٠"          # 2.3.0 in another script's digits
    assert plugin_mod.firmware_version_key(arabic_indic) is None
    assert plugin_mod.firmware_is_newer(arabic_indic, "2.2.0") is False


def test_a_notice_with_many_versions_ends_with_whole_sentences(plugin_mod):
    waiting = [(f"Outbuilding Socket Number {n:02d} By The Far Wall", "2.2.0", f"2.3.{n}")
               for n in range(30)]
    title, body = plugin_mod.firmware_notice(waiting)
    assert len(body) <= 1024
    assert body.endswith("This notice is not repeated.")
    assert "more versions as well." in body
    for sentence in body.split(". ")[:-1]:
        assert sentence.startswith(("Firmware ", "There ", "To install")), sentence
    _plain_english(body)


# N9: the gaps the audit's mutations went through.

def test_channel_1_alone_is_put_back_by_its_own_id(rig):
    ch1 = FwDev(101, "Twin Relay 1")
    ch2 = FwDev(102, "Twin Relay 2", props={"channel_id": "1"})
    rig.house(ch1, ch2)

    def two(first, second):
        return Resp({"sys": {"uptime": 9}, "switch:0": {"id": 0, "output": first},
                     "switch:1": {"id": 1, "output": second}})

    wire = rig.hook_wire(_update_script(**{"Shelly.GetStatus": [two(True, False),
                                                                 two(True, True)]}))
    # Indigo commands channel 0 while the Shelly updates: that must not stop
    # channel 1 from going back.
    wire.on("Shelly.Update", 1,
            lambda: rig.p._switch_cmd_at.__setitem__((IP, 0), rig.clock.now + 1))
    rig.p.actionUpdateFirmware(_action(ch1))
    assert _sets(wire) == [(1, "false")]
    assert [c["params"].get("id") for c in wire.calls if c["method"] == "Switch.GetConfig"] == [1]


def test_a_command_to_channel_1_during_the_update_stops_its_put_back(rig):
    ch1 = FwDev(101, "Twin Relay 1")
    ch2 = FwDev(102, "Twin Relay 2", props={"channel_id": "1"})
    rig.house(ch1, ch2)

    def two(first, second):
        return Resp({"sys": {"uptime": 9}, "switch:0": {"id": 0, "output": first},
                     "switch:1": {"id": 1, "output": second}})

    wire = rig.hook_wire(_update_script(**{"Shelly.GetStatus": [two(True, False),
                                                                 two(True, True)]}))
    wire.on("Shelly.Update", 1,
            lambda: rig.p._switch_cmd_at.__setitem__((IP, 1), rig.clock.now + 1))
    rig.p.actionUpdateFirmware(_action(ch1))
    assert _sets(wire) == []


def test_the_busy_lock_is_free_after_an_update(rig):
    dev = rig.house(FwDev())
    rig.wire(_update_script(before=True, after=True))
    rig.p.actionUpdateFirmware(_action(dev))
    rig.wire(_update_script(before=True, after=True))
    rig.p.actionUpdateFirmware(_action(dev))
    results = [m for m in levels(rig, "INFO") if m.startswith("Firmware: ")]
    assert results == ["Firmware: Desk Lamp Plug is now on 2.3.0."] * 2
    assert rig.p._firmware_busy.acquire(blocking=False)


def test_an_update_is_not_started_once_the_plugin_is_stopping(rig):
    dev = rig.house(FwDev())
    wire = rig.wire(_update_script())
    rig.p._stopping = True
    assert "because the plugin is stopping" in rig.p._update_firmware(dev)
    assert wire.sent() == []


def test_update_all_stops_with_the_plugin(rig):
    rig.house(FwDev(101, "Desk Lamp Plug"),
              FwDev(102, "Kettle Plug", props={"ip_address": "192.168.1.51",
                                               "mac_address": "AABBCC000012"}))
    wire = rig.wire(_update_script())
    rig.p._stopping = True
    rig.p.menuUpdateFirmwareAll()
    assert wire.sent() == []
    assert not any("finished" in m for _lvl, m in rig.log)
    assert rig.p._firmware_busy.acquire(blocking=False)


def test_the_daily_check_says_nothing_if_the_plugin_stops_during_it(rig):
    rig.house(FwDev())
    wire = rig.hook_wire(_notice_script())
    wire.on("Shelly.GetStatus", 1, lambda: setattr(rig.p, "_stopping", True))
    rig.p._firmware_daily_check()
    assert rig.pushover.sent == [] and rig.log == []


def test_a_running_version_is_read_again_once_it_is_old(rig):
    dev  = rig.house(FwDev(states={"sysUpdateAvailable": False, "sysUpdateVersion": "",
                                   "sysUptime": 86400}))
    age   = rig.p.FIRMWARE_VERSION_AGE
    offer = {"available_updates": {"stable": {"version": "2.3.0"}}}
    wire  = rig.wire({"Shelly.GetStatus": [status(sys={**offer, "uptime": 86400}),
                                           status(sys={**offer, "uptime": 86400 + age - 60}),
                                           status(sys={**offer, "uptime": 86400 + age + 60})],
                      "Shelly.GetDeviceInfo": [Resp(INFO_220)]})
    rig.p._poll_detail(dev)
    rig.clock.now += age - 60
    rig.p._mac_verified[dev.id] = rig.clock.now      # no identity read in the count
    rig.p._poll_detail(dev)
    assert len(wire.sent("Shelly.GetDeviceInfo")) == 1
    rig.clock.now += 120
    rig.p._mac_verified[dev.id] = rig.clock.now
    rig.p._poll_detail(dev)
    assert len(wire.sent("Shelly.GetDeviceInfo")) == 2


def test_a_failed_version_read_is_not_remembered(rig):
    dev  = rig.house(FwDev(states={"sysUpdateAvailable": False, "sysUpdateVersion": "",
                                   "sysUptime": 86400}))
    wire = rig.wire({"Shelly.GetStatus": [_offering("2.3.0")],
                     "Shelly.GetDeviceInfo": [read_timeout, Resp(INFO_220)]})
    rig.p._poll_detail(dev)
    assert dev.batches == [] and IP not in rig.p._fw_running
    rig.clock.now += 300
    rig.p._poll_detail(dev)
    assert len(wire.sent("Shelly.GetDeviceInfo")) == 2
    assert dev.states["sysUpdateAvailable"] is True


def test_update_all_skips_held_offline_and_current_shellys(rig):
    current = FwDev(101, "Desk Lamp Plug")
    offline = FwDev(102, "Kettle Plug", props={"ip_address": "192.168.1.51",
                                               "mac_address": "AABBCC000012"})
    held    = FwDev(103, "Porch Relay", props={"ip_address": "192.168.1.52",
                                               "mac_address": "AABBCC000013",
                                               "hold_firmware": True})
    rig.house(current, offline, held)
    rig.p.fail_count[offline.id] = 3
    wire = rig.wire({"Shelly.CheckForUpdate": [Resp({})],
                     "Shelly.GetDeviceInfo":  [read_timeout]})
    rig.p.menuUpdateFirmwareAll()
    assert "Shelly.Update" not in wire.sent()
    assert [c["url"].split("/")[2] for c in wire.calls] == [IP, "192.168.1.51"]
    finished = [m for m in levels(rig, "INFO") if m.startswith("Firmware update finished")]
    assert len(finished) == 1
    assert "no devices updated" in finished[0]
    assert "Desk Lamp Plug is already up to date" in finished[0]
    assert "Kettle Plug could not be reached" in finished[0]
    assert "Porch Relay is held" in finished[0]


# ── carried from the audit of 4.5.7 ─────────────────────────────────────────
# N3: the Event Log line is written once, however often the push is retried.

def test_a_notice_whose_push_keeps_failing_is_logged_once(rig):
    rig.house(FwDev())
    rig.wire(_notice_script())
    rig.pushover.executeAction = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
    rig.p._firmware_daily_check()
    rig.p._firmware_daily_check()
    rig.p._fw_logged = rig.p._fw_announced = None          # a plugin start
    rig.p._firmware_daily_check()
    notices = [m for _lvl, m in rig.log if m.startswith("New Shelly firmware")]
    assert len(notices) == 1
    assert "firmwareAnnounced" not in rig.p.pluginPrefs, "the push is still owed"
    assert json.loads(rig.p.pluginPrefs["firmwareLogged"]) == {MAC: "2.3.0"}


def test_a_newer_version_is_logged_again(rig):
    rig.house(FwDev())
    rig.wire(_notice_script("2.3.0"))
    rig.pushover.executeAction = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
    rig.p._firmware_daily_check()
    rig.wire(_notice_script("2.4.0"))
    rig.p._firmware_daily_check()
    assert len([m for _l, m in rig.log if m.startswith("New Shelly firmware")]) == 2


# N9 (M49 and M51): the stored MAC reaches the version read, so a version
# read from another Shelly that has taken the address is never used.

OTHER_INFO = {**INFO_220, "mac": "AABBCC0000EE"}

# What one Shelly answers to Shelly.GetDeviceInfo through Update Firmware on
# All Devices: 2.2.0 for the plan, 2.2.0 again just before the update is
# sent, and 2.3.0 once it has restarted.
_PLAN_THEN_UPDATE = [Resp(INFO_220), Resp(INFO_220), Resp({**INFO_220, "ver": "2.3.0"})]


def test_the_daily_check_does_not_use_another_shellys_version(rig):
    rig.house(FwDev())
    rig.wire({"Shelly.GetStatus":     [_offering("2.3.0")],
              "Shelly.GetDeviceInfo": [Resp(OTHER_INFO)]})
    rig.p._firmware_daily_check()
    assert rig.pushover.sent == []
    assert not any(m.startswith("New Shelly firmware") for _l, m in rig.log)


def test_an_update_does_not_use_another_shellys_version(rig):
    dev = rig.house(FwDev())
    wire = rig.wire(_update_script(**{"Shelly.GetDeviceInfo": [Resp(OTHER_INFO)]}))
    said = rig.p._update_firmware(dev)
    assert "could not be read" in said
    assert "Shelly.Update" not in wire.sent()


# ── finding 123: Update Firmware on All Devices says what it will do first ──

def test_update_all_names_what_it_updates_and_leaves_before_sending(rig):
    update  = FwDev(101, "Desk Lamp Plug")
    current = FwDev(102, "Hall Plug", props={"ip_address": "192.168.1.53",
                                             "mac_address": "AABBCC000014"})
    offline = FwDev(103, "Kettle Plug", props={"ip_address": "192.168.1.51",
                                               "mac_address": "AABBCC000012"},
                    states={"deviceOnline": False})
    held    = FwDev(104, "Porch Relay", props={"ip_address": "192.168.1.52",
                                               "mac_address": "AABBCC000013",
                                               "hold_firmware": True})
    rig.house(update, current, offline, held)
    offer = Resp({"stable": {"version": "2.3.0"}})
    wire = rig.wire(_update_script(**{"Shelly.CheckForUpdate": [offer, Resp({}), offer],
                                      "Shelly.GetDeviceInfo": _PLAN_THEN_UPDATE}))
    rig.p.menuUpdateFirmwareAll()
    hosts = {c["url"].split("/")[2] for c in wire.calls}
    assert hosts == {IP, "192.168.1.53"}, "nothing at all is sent to a held or offline Shelly"
    plan = [m for m in levels(rig, "INFO") if m.startswith("Updating firmware on")]
    assert plan == ["Updating firmware on one Shelly, one at a time, each restarting as it "
                    "updates: Desk Lamp Plug. Left alone, held: Porch Relay. Left alone, "
                    "offline or not answering: Kettle Plug. Left alone, already up to date: "
                    "Hall Plug."]
    _plain_english(plan[0])
    said = [m for _lvl, m in rig.log]
    first_install = next(i for i, m in enumerate(said) if "installing firmware" in m)
    assert said.index(plan[0]) < first_install, "the plan is logged before anything is sent"
    assert wire.sent("Shelly.Update") == ["Shelly.Update"]
    finished = [m for m in levels(rig, "INFO") if m.startswith("Firmware update finished")]
    assert "Desk Lamp Plug is now on 2.3.0" in finished[0]
    assert "Kettle Plug is offline, so it was left alone" in finished[0]
    assert "Porch Relay is held" in finished[0] and "Hall Plug is already up to date" in finished[0]


def test_update_all_with_nothing_offered_sends_no_update(rig):
    rig.house(FwDev())
    wire = rig.wire({"Shelly.CheckForUpdate": [Resp({})]})
    rig.p.menuUpdateFirmwareAll()
    assert wire.sent() == ["Shelly.CheckForUpdate"]
    assert "No Shelly is offered newer firmware, so nothing will be updated." in \
        " ".join(levels(rig, "INFO"))


def test_update_all_has_a_confirm_step():
    """Cancel in the dialog never calls the method, so nothing is sent."""
    import xml.etree.ElementTree as ET
    from pathlib import Path
    root = ET.parse(Path(__file__).resolve().parent.parent / "ShellyDirect.indigoPlugin"
                    / "Contents" / "Server Plugin" / "MenuItems.xml").getroot()
    item = next(m for m in root.iter("MenuItem") if m.get("id") == "menuUpdateFirmwareAll")
    assert item.findtext("ButtonTitle") == "Update Firmware"
    assert item.find("ConfigUI") is not None and item.find("ConfirmMessage") is None
    text = " ".join(f.findtext("Label") or "" for f in item.iter("Field"))
    assert "restarts" in text and "Cancel" in text and "Hold Firmware" in text


# ── the plan compares the offered version with the running one ──────────────

@pytest.mark.parametrize("listed", ["2.2.0", "2.0.3"])
def test_update_all_does_not_plan_an_update_that_is_not_newer(rig, listed):
    """A Shelly on 2.2.0 that CheckForUpdate still offers 2.2.0 (or 2.0.3) is
    named as up to date in the plan, not as one about to restart."""
    rig.house(FwDev())
    wire = rig.wire({"Shelly.CheckForUpdate": [Resp({"stable": {"version": listed}})],
                     "Shelly.GetDeviceInfo":  [Resp(INFO_220)]})
    rig.p.menuUpdateFirmwareAll()
    infos = levels(rig, "INFO")
    plan = [m for m in infos if m.startswith(("Updating firmware", "No Shelly"))]
    assert plan == ["No Shelly is offered newer firmware, so nothing will be updated. "
                    "Left alone, already up to date: Desk Lamp Plug."]
    assert wire.sent() == ["Shelly.CheckForUpdate", "Shelly.GetDeviceInfo"]
    finished = [m for m in infos if m.startswith("Firmware update finished")]
    assert "Desk Lamp Plug is already up to date" in finished[0]


def test_update_all_does_not_ask_again_what_its_plan_has_read(rig):
    """The offer is asked for once. The running version is read for the plan
    and again just before the update is sent, and then read back."""
    rig.house(FwDev())
    wire = rig.wire(_update_script(before=True, after=True,
                                   **{"Shelly.GetDeviceInfo": _PLAN_THEN_UPDATE}))
    rig.p.menuUpdateFirmwareAll()
    assert wire.sent() == ["Shelly.CheckForUpdate", "Shelly.GetDeviceInfo",      # the plan
                           "Shelly.GetDeviceInfo", "Shelly.GetStatus",           # just before
                           "Shelly.Update", "Shelly.GetDeviceInfo",              # and the read-back
                           "Shelly.GetStatus"]
    assert any("Desk Lamp Plug is now on 2.3.0" in m for m in levels(rig, "INFO"))


@pytest.mark.parametrize("after_plan, said", [
    (Resp(OTHER_INFO), "Desk Lamp Plug was not updated, because the version it runs could "
                       "not be read"),
    (read_timeout,     "Desk Lamp Plug was not updated, because the version it runs could "
                       "not be read"),
    (Resp({**INFO_220, "ver": "2.3.0"}), "Desk Lamp Plug is already up to date"),
], ids=["another Shelly at the address", "no answer", "updated meanwhile"])
def test_update_all_reads_the_running_version_again_just_before_the_update(rig, after_plan,
                                                                           said):
    """The plan may be minutes old when a Shelly's turn comes. If another
    Shelly answers at the address by then, or none does, or the offer is no
    longer newer, no update is sent."""
    rig.house(FwDev())
    wire = rig.wire(_update_script(**{"Shelly.GetDeviceInfo": [Resp(INFO_220), after_plan]}))
    rig.p.menuUpdateFirmwareAll()
    assert wire.sent() == ["Shelly.CheckForUpdate", "Shelly.GetDeviceInfo",
                           "Shelly.GetDeviceInfo"], "nothing after the read: no Shelly.Update"
    infos = levels(rig, "INFO")
    assert any(m.startswith("Updating firmware on one Shelly") for m in infos), "it was planned"
    finished = [m for m in infos if m.startswith("Firmware update finished")]
    assert finished == [f"Firmware update finished: no devices updated. {said}."]


def test_update_all_leaves_a_shelly_whose_running_version_cannot_be_read(rig):
    rig.house(FwDev())
    wire = rig.wire({"Shelly.CheckForUpdate": [Resp({"stable": {"version": "2.3.0"}})],
                     "Shelly.GetDeviceInfo":  [read_timeout]})
    rig.p.menuUpdateFirmwareAll()
    assert "Shelly.Update" not in wire.sent()
    infos = levels(rig, "INFO")
    plan = [m for m in infos if m.startswith(("Updating firmware", "No Shelly", "Nothing will"))]
    assert plan == ["Nothing will be updated. "
                    "Left alone, could not be checked: Desk Lamp Plug."]
    assert not any("No Shelly is offered" in m for m in infos), \
        "a Shelly that could not be checked may be offered newer firmware"


def test_an_update_whose_shelly_moved_since_the_plan_reads_again(rig):
    """The plan's offer is used only at the address it was read at."""
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script())
    said = rig.p._update_firmware(dev, ("192.168.1.99", "2.3.0"))
    assert said == "Desk Lamp Plug is now on 2.3.0"
    assert len(wire.sent("Shelly.CheckForUpdate")) == 1


# ── a version that cannot be compared is never installed ────────────────────

@pytest.mark.parametrize("offered, running, newer", [
    # plain versions, number by number
    ("2.3.0", "2.2.0", True), ("2.2.0", "2.2.0", False), ("2.0.3", "2.2.0", False),
    ("2.10.0", "2.9.0", True), ("2.3", "2.3.0", False), (" 2.3.0 ", "2.2.0\n", True),
    # the leading numbers decide first, whatever the tags
    ("2.3.0", "2.2.2-beta1", True), ("2.3.0-rc1", "2.2.0", True),
    ("2.3.0-rc1", "2.2.9-beta4", True), ("2.10.0-beta1", "2.9.0", True),
    ("2.2.0", "2.3.0-beta1", False), ("2.2.0-rc2", "2.3.0", False),
    ("2.2.9-rc2", "2.3.0-beta1", False),
    # the same numbers: a plain version is newer than a pre-release of it
    ("2.3.0", "2.3.0-beta1", True), ("2.3.0", "2.3.0-rc2", True), ("2.3", "2.3.0-beta1", True),
    ("2.3.0-beta1", "2.3.0", False), ("2.3.0-rc2", "2.3.0", False),
    # two pre-releases of the same numbers: the same text, or not known
    ("2.3.0-beta1", "2.3.0-beta1", False),
    ("2.3.0-rc2", "2.3.0-beta1", None), ("2.3.0-beta1", "2.3.0-rc2", None),
    ("2.3.0-beta2", "2.3.0-beta1", None), ("2.3.0-beta1", "2.3.0-Beta1", None),
    # nothing to compare: no leading numbers, or a tail that is not a tag
    ("2.3.0", "", None), ("", "2.2.0", None), ("2.3.0", None, None), (None, "2.2.0", None),
    ("latest", "2.2.0", None), ("2.3.0", "latest", None), ("v2.3.0", "2.2.0", None),
    ("beta-2.3.0", "2.2.0", None), ("2.3.0", "-beta1", None),
    ("20260101-101010/2.3.0-g1a2b3c4", "2.2.0", None), ("2.3.0-", "2.2.0", None),
    ("2.3.0 beta", "2.2.0", None), ("2.3.0-1", "2.2.0", None),
    ("2.3.0-beta1/x", "2.2.0", None), ("2.3.0", "2.2.0-" + "b" * 40, None),
    ("\u0662.\u0663.\u0660", "2.2.0", None), ("2.3.0-b\u00eata", "2.2.0", None),
])
def test_an_offer_is_newer_not_newer_or_cannot_be_compared(plugin_mod, offered, running, newer):
    assert plugin_mod.offer_is_newer(offered, running) is newer


_NOT_COMPARED = pytest.mark.parametrize("offered, running", [
    ("2.3.0-rc2", "2.3.0-beta1"), ("latest", "2.2.0"), ("2.3.0", "dev-build")],
    ids=["two pre-releases of one version", "the offer has no numbers",
         "the running version has no numbers"])


@_NOT_COMPARED
def test_the_update_action_installs_nothing_it_cannot_compare(rig, offered, running):
    """A Shelly lists versions that are not newer than the one it runs, so an
    offer that cannot be compared with the running version is not believed."""
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(**{
        "Shelly.CheckForUpdate": [Resp({"stable": {"version": offered}})],
        "Shelly.GetDeviceInfo":  [Resp({**INFO_220, "ver": running})]}))
    rig.p.actionUpdateFirmware(_action(dev))
    result = _result(rig)
    assert result == (f"Firmware: Desk Lamp Plug was not updated, because the version on "
                      f"offer ({offered}) cannot be compared with the version it runs "
                      f"({running}).")
    assert wire.sent() == ["Shelly.CheckForUpdate", "Shelly.GetDeviceInfo"]
    assert "up to date" not in result
    _plain_english(result)


@_NOT_COMPARED
def test_update_all_installs_nothing_it_cannot_compare(rig, offered, running):
    rig.house(FwDev())
    wire = rig.wire(_update_script(**{
        "Shelly.CheckForUpdate": [Resp({"stable": {"version": offered}})],
        "Shelly.GetDeviceInfo":  [Resp({**INFO_220, "ver": running})]}))
    rig.p.menuUpdateFirmwareAll()
    assert wire.sent() == ["Shelly.CheckForUpdate", "Shelly.GetDeviceInfo"]
    infos = levels(rig, "INFO")
    plan = [m for m in infos if m.startswith(("Updating firmware", "No Shelly", "Nothing will"))]
    assert plan == ["Nothing will be updated. "
                    "Left alone, could not be checked: Desk Lamp Plug."]
    finished = [m for m in infos if m.startswith("Firmware update finished")]
    assert finished == [f"Firmware update finished: no devices updated. Desk Lamp Plug was "
                        f"not updated, because the version on offer ({offered}) cannot be "
                        f"compared with the version it runs ({running})."]


# ── a pre-release is compared by its numbers first ──────────────────────────

@pytest.mark.parametrize("running", ["2.2.2-beta1", "2.3.0-beta1"],
                         ids=["a beta of an older version", "a beta of the version on offer"])
def test_a_plain_version_is_installed_over_a_beta(rig, running):
    """A Shelly that runs a beta is offered the stable release: it is planned
    and installed, by the action and by Update Firmware on All Devices."""
    beta = Resp({**INFO_220, "ver": running})
    done = Resp({**INFO_220, "ver": "2.3.0"})
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(**{"Shelly.GetDeviceInfo": [beta, done]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == "Firmware: Desk Lamp Plug is now on 2.3.0."
    assert len(wire.sent("Shelly.Update")) == 1
    wire = rig.wire(_update_script(**{"Shelly.GetDeviceInfo": [beta, beta, done]}))
    rig.p.menuUpdateFirmwareAll()
    assert len(wire.sent("Shelly.Update")) == 1
    assert any(m.startswith("Updating firmware on one Shelly") for m in levels(rig, "INFO"))


@pytest.mark.parametrize("offered, running", [("2.3.0-beta1", "2.3.0"), ("2.2.0", "2.3.0-beta1")],
                         ids=["a beta of the version it runs", "older than the beta it runs"])
def test_an_offer_that_is_not_newer_than_a_tagged_version_counts_as_up_to_date(
        rig, offered, running):
    dev  = rig.house(FwDev())
    wire = rig.wire(_update_script(**{
        "Shelly.CheckForUpdate": [Resp({"stable": {"version": offered}})],
        "Shelly.GetDeviceInfo":  [Resp({**INFO_220, "ver": running})]}))
    rig.p.actionUpdateFirmware(_action(dev))
    assert _result(rig) == "Firmware: Desk Lamp Plug is already up to date."
    assert wire.sent() == ["Shelly.CheckForUpdate", "Shelly.GetDeviceInfo"]


def test_a_version_that_is_not_ascii_is_shown_in_ascii(plugin_mod):
    said = plugin_mod.not_compared_sentence("Desk Lamp Plug", "\u0662.\u0663.\u0660", "2.2.0")
    assert said.isascii() and "2.2.0" in said
    assert len(plugin_mod.not_compared_sentence("Desk Lamp Plug", "9" * 400, "2.2.0")) < 160
