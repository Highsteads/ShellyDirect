#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_error_state_shown.py
# Description: Indigo's error state (the red text in a device's state column)
#              as the plugin sets it: "unreachable" for a device that has
#              stopped answering, unless Suppress Offline Alerts is ticked,
#              and "wrong device" while a different Shelly is known to answer
#              at its address, which wins. One owner, sync_error_state, is
#              the only caller of setErrorStateOnServer and writes only when
#              the error shown differs from the one wanted.
#
#              The fake device models Indigo's real rule, as measured: a state
#              write clears the error unless it passes clearErrorState=False.
#              So a test here fails if a write that runs while a device
#              should show an error forgets the argument. Driven through the
#              real _mark_offline, _mark_online, _poll_failed,
#              _flag_identity_bad, _identity_cleared, deviceStartComm,
#              actionControlDevice and the real webhook listener on 127.0.0.1.
#
#              v4.7.1: the Suppress Offline Alerts box is on every device
#              type that can be shown as unreachable (asked of the plugin
#              type by type, and driven through the real _check_online), the
#              box read as text agrees for the red, the log line and the
#              trigger, the count of error-clearing state writes is pinned
#              per function, and the owner's lock is shown to hold a second
#              caller until the first has written.
# Author:      CliveS & Claude Fable 5.2
# Date:        08-12-2026
# Version:     1.0

from __future__ import annotations

import ast
import copy
import http.client
import re
import threading
import types
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from test_v450_live_connection_state import _host as live_host
from test_v450_live_connection_state import _start as start_device
from test_webhook_identity import _live_rig

REPO_ROOT   = Path(__file__).resolve().parent.parent
SERVER      = REPO_ROOT / "ShellyDirect.indigoPlugin" / "Contents" / "Server Plugin"
PLUGIN_PY   = SERVER / "plugin.py"
DEVICES_XML = SERVER / "Devices.xml"
IP    = "192.168.1.21"
MINE  = "AABBCC000021"
OTHER = "AABBCC000022"

# Every device type in Devices.xml, and the two that are never shown as
# unreachable (a BLU button or remote sleeps between presses). The tests at
# the foot of this file check both lists against the plugin itself.
EVERY_TYPE = sorted(d.get("id") for d in ET.parse(DEVICES_XML).getroot().iter("Device"))
NEVER_RED  = ("shellyBluButton", "shellyBluRC4")
RED_TYPES  = [t for t in EVERY_TYPE if t not in NEVER_RED]


class Trigger:
    def __init__(self, type_id, dev_id="any"):
        self.pluginTypeId = type_id
        self.pluginProps = {"deviceId": dev_id}


def watch_triggers(plugin_mod, monkeypatch, p, *type_ids):
    """Give the plugin a trigger of each kind and list the ones that run."""
    ran = []
    p.triggers = [Trigger(t) for t in type_ids]
    monkeypatch.setattr(plugin_mod.indigo.trigger, "execute",
                        lambda t: ran.append(t.pluginTypeId), raising=False)
    return ran


class ErrDev:
    """A device that keeps Indigo's rule for the error state: any state write
    clears it unless the write passes clearErrorState=False, and
    setErrorStateOnServer(None) clears it. No error reads as "", as a
    server gives it. Every error write and every state write is recorded."""

    def __init__(self, dev_id=1, name="Bench Plug", type_id="shellyRelay", ip=IP,
                 online=True, error="", enabled=True, **props):
        self.id, self.name, self.deviceTypeId = dev_id, name, type_id
        self.enabled, self.configured = enabled, True
        self.onState = False
        self.pluginId = "com.clives.indigoplugin.shellydirect"
        self.pluginProps = {"ip_address": ip, "channel_id": "0", "mac_address": MINE}
        self.pluginProps.update(props)
        self.states = {"deviceOnline": online, "onOffState": False}
        self.errorState = error
        self.error_writes = []
        self.state_writes = []
        self.prop_writes = []

    def updateStateOnServer(self, key, value, uiValue=None, decimalPlaces=None,
                            clearErrorState=True, **_k):
        self.states[key] = value
        self.state_writes.append((key, value))
        if clearErrorState:
            self.errorState = ""

    def updateStatesOnServer(self, kv, clearErrorState=True, **_k):
        for item in kv:
            self.states[item["key"]] = item["value"]
            self.state_writes.append((item["key"], item["value"]))
        if clearErrorState:
            self.errorState = ""

    def setErrorStateOnServer(self, text):
        self.error_writes.append(text)
        self.errorState = text or ""

    def replacePluginPropsOnServer(self, new_props):
        self.pluginProps = dict(new_props)
        self.prop_writes.append(dict(new_props))

    def stateListOrDisplayStateIdChanged(self):
        pass


class Devices:
    def __init__(self, devs):
        self.devs = list(devs)

    def iter(self, *_a, **_k):
        return list(self.devs)

    def __getitem__(self, dev_id):
        for dev in self.devs:
            if dev.id == dev_id:
                return dev
        raise KeyError(dev_id)


def make(plugin_mod, monkeypatch, devs):
    """A real Plugin object with only what the presence and identity code
    reads. Nothing here touches the network."""
    p = object.__new__(plugin_mod.Plugin)
    p.logger = types.SimpleNamespace(debug=lambda *a, **k: None,
                                     warning=lambda *a, **k: None)
    p.log_activity = False
    p._stopping = False
    p._stopped_ids = set()
    p._went_offline = set()
    p._unconfirmed = set()
    p._offline_batch, p._online_batch = [], []
    p._identity_bad, p._identity_bad_ip, p._identity_warned = {}, {}, set()
    for name in ("last_seen", "last_polled", "fail_count", "webhook_repair_fails",
                 "_mac_verified"):
        setattr(p, name, {})
    p.triggers = []
    p._try_relocate = lambda dev: None
    monkeypatch.setattr(plugin_mod.indigo, "devices", Devices(devs), raising=False)
    monkeypatch.setattr(plugin_mod, "log", lambda *a, **k: None)
    return p


# ── unreachable ──────────────────────────────────────────────────────────────

def test_going_offline_shows_unreachable_once(plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    assert dev.states["deviceOnline"] is False
    assert dev.errorState == "unreachable"
    assert dev.error_writes == ["unreachable"]
    p._mark_offline(dev, "timed out")
    assert dev.error_writes == ["unreachable"], "said once, not once a call"


def test_the_texts_are_the_two_the_brief_names(plugin_mod):
    assert plugin_mod.ERROR_UNREACHABLE == "unreachable"
    assert plugin_mod.ERROR_WRONG_DEVICE == "wrong device"
    assert set(plugin_mod.OWN_ERROR_TEXTS) == {"unreachable", "wrong device"}


def test_the_third_failed_poll_sets_it_and_fifty_more_cost_no_error_write(plugin_mod, monkeypatch):
    """A plug off at the wall for a day: three failed polls take it offline,
    and every failed poll and every tick after that reads the error and
    writes nothing."""
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._poll_failed(dev, "timed out")
    p._poll_failed(dev, "timed out")
    assert dev.error_writes == [] and dev.errorState == ""
    p._poll_failed(dev, "timed out")
    assert dev.error_writes == ["unreachable"]
    states_then = list(dev.state_writes)
    for _ in range(50):
        p._poll_failed(dev, "timed out")
        plugin_mod.sync_error_states(p)
    assert dev.error_writes == ["unreachable"]
    assert dev.state_writes == states_then, "and no state write either"


def test_a_device_that_never_answered_since_start_is_unreachable_on_the_first_failure(
        plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._unconfirmed.add(dev.id)
    p._poll_failed(dev, "timed out")
    assert dev.errorState == "unreachable"


def test_answering_again_clears_it(plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    p._mark_online(dev)
    assert dev.states["deviceOnline"] is True
    assert dev.errorState == ""
    assert dev.error_writes == ["unreachable", None], "cleared with None, by the owner"
    p._mark_online(dev)
    assert dev.error_writes == ["unreachable", None]


def test_a_message_on_the_live_link_clears_it_too(plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    p._mark_online(dev, polled=False)
    assert dev.errorState == "" and dev.error_writes[-1] is None


# ── Suppress Offline Alerts ──────────────────────────────────────────────────

def test_a_suppressed_device_goes_offline_with_no_error(plugin_mod, monkeypatch):
    dev = ErrDev(suppress_offline_alerts=True)
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    assert dev.states["deviceOnline"] is False
    assert dev.errorState == "" and dev.error_writes == []
    plugin_mod.sync_error_states(p)
    assert dev.error_writes == []


def test_the_box_saved_as_text_counts(plugin_mod, monkeypatch):
    """A props value written by a script can be the text "true"."""
    dev = ErrDev(suppress_offline_alerts="true")
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    assert dev.error_writes == []


@pytest.mark.parametrize("stored", ["false", "False", "0", "no", "off", ""])
def test_the_box_stored_as_the_text_false_is_not_ticked(plugin_mod, monkeypatch, stored):
    """A script can store the text "false". Read bare, any text but "" counts
    as ticked. The red, the log line and the trigger must agree: all three
    happen, as for a device with the box unticked."""
    dev = ErrDev(suppress_offline_alerts=stored)
    p = make(plugin_mod, monkeypatch, [dev])
    ran = watch_triggers(plugin_mod, monkeypatch, p, "deviceWentOffline")
    said = []
    monkeypatch.setattr(plugin_mod, "log",
                        lambda msg, level="INFO": said.append((str(level).upper(), str(msg))))
    p._mark_offline(dev, "timed out")
    assert dev.errorState == "unreachable" and dev.error_writes == ["unreachable"]
    assert ran == ["deviceWentOffline"]
    assert dev.id in p._went_offline, "so Device Came Back Online runs for it later"
    assert [name for _ts, name, _reason in p._offline_batch] == [dev.name]
    p._flush_presence(p._offline_batch[0][0] + p.OUTAGE_WINDOW + 1)
    assert said == [("WARNING", "[Bench Plug] offline - timed out")]


@pytest.mark.parametrize("stored", [True, "true", "True", "1", "yes", "on"])
def test_the_box_ticked_in_any_spelling_silences_all_three(plugin_mod, monkeypatch, stored):
    dev = ErrDev(suppress_offline_alerts=stored)
    p = make(plugin_mod, monkeypatch, [dev])
    ran = watch_triggers(plugin_mod, monkeypatch, p, "deviceWentOffline")
    p._mark_offline(dev, "timed out")
    assert dev.states["deviceOnline"] is False
    assert dev.error_writes == [] and ran == [] and p._offline_batch == []
    assert dev.id not in p._went_offline


def test_ticking_the_box_while_unreachable_clears_it_on_the_next_tick(plugin_mod, monkeypatch):
    """The box is not one of the settings that restart the device, so the
    tick's pass is what takes the red away."""
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    assert "suppress_offline_alerts" not in plugin_mod.Plugin.RESTART_PROPS
    dev.pluginProps["suppress_offline_alerts"] = True
    plugin_mod.sync_error_states(p)
    assert dev.errorState == "" and dev.error_writes == ["unreachable", None]


def test_unticking_the_box_while_offline_shows_it_on_the_next_tick(plugin_mod, monkeypatch):
    dev = ErrDev(suppress_offline_alerts=True)
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    dev.pluginProps["suppress_offline_alerts"] = False
    plugin_mod.sync_error_states(p)
    assert dev.errorState == "unreachable"


# ── wrong device ─────────────────────────────────────────────────────────────

def test_a_different_shelly_at_the_address_shows_wrong_device(plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    assert p._flag_identity_bad(dev.id, IP, OTHER) is True
    assert dev.errorState == "wrong device"
    assert dev.error_writes == ["wrong device"]


def test_a_mac_that_could_not_be_read_sets_nothing(plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    assert p._flag_identity_bad(dev.id, IP, "") is False
    assert dev.error_writes == []


def test_wrong_device_wins_over_unreachable(plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    p._flag_identity_bad(dev.id, IP, OTHER)
    assert dev.errorState == "wrong device"
    assert dev.error_writes == ["unreachable", "wrong device"]


def test_wrong_device_wins_even_when_alerts_are_suppressed(plugin_mod, monkeypatch):
    dev = ErrDev(suppress_offline_alerts=True)
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    p._flag_identity_bad(dev.id, IP, OTHER)
    assert dev.errorState == "wrong device"


def test_going_offline_and_online_does_not_clear_wrong_device(plugin_mod, monkeypatch):
    """The two deviceOnline writes pass clearErrorState=False, so the flag's
    text is still there after each, with no second error write."""
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._flag_identity_bad(dev.id, IP, OTHER)
    p._mark_offline(dev, "timed out")
    assert dev.states["deviceOnline"] is False and dev.errorState == "wrong device"
    p._mark_online(dev)
    assert dev.states["deviceOnline"] is True and dev.errorState == "wrong device"
    assert dev.error_writes == ["wrong device"]


def test_found_again_clears_wrong_device(plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._flag_identity_bad(dev.id, IP, OTHER)
    p._identity_cleared(dev)
    assert dev.errorState == "" and dev.error_writes == ["wrong device", None]


def test_found_again_while_offline_falls_back_to_unreachable(plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    p._flag_identity_bad(dev.id, IP, OTHER)
    p._identity_cleared(dev)
    assert dev.errorState == "unreachable"


def test_clearing_a_flag_that_was_never_raised_reads_nothing_and_writes_nothing(
        plugin_mod, monkeypatch):
    """_identity_cleared runs on every good identity check: it must not cost
    a device read each time."""
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    reads = []
    real = plugin_mod.indigo.devices

    class Counting(Devices):
        def __getitem__(self, dev_id):
            reads.append(dev_id)
            return real[dev_id]
    monkeypatch.setattr(plugin_mod.indigo, "devices", Counting([dev]), raising=False)
    p._identity_cleared(dev)
    assert reads == [] and dev.error_writes == []


def test_a_flag_for_an_address_the_device_no_longer_has_does_not_count(plugin_mod, monkeypatch):
    """The same test the command gate makes: nothing is known to be wrong at
    the new address, so the tick takes the text away."""
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._flag_identity_bad(dev.id, IP, OTHER)
    dev.pluginProps["ip_address"] = "192.168.1.99"
    plugin_mod.sync_error_states(p)
    assert dev.errorState == ""


# ── somebody else's error is left alone ──────────────────────────────────────

@pytest.mark.parametrize("foreign", ["no ack", "Unreachable", "wrong device ", "error"])
def test_an_error_the_plugin_did_not_set_is_neither_replaced_nor_cleared(
        plugin_mod, monkeypatch, foreign):
    dev = ErrDev(error=foreign)
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    assert dev.errorState == foreign
    p._flag_identity_bad(dev.id, IP, OTHER)
    assert dev.errorState == foreign
    p._identity_cleared(dev)
    p._mark_online(dev)
    plugin_mod.sync_error_states(p)
    assert dev.errorState == foreign and dev.error_writes == []


def test_an_error_state_that_cannot_be_read_as_text_is_not_written(plugin_mod, monkeypatch):
    """A device object with no readable errorState (a test double, or a
    server that hands back something else): nothing is done on a guess."""
    dev = ErrDev(online=False)
    dev.errorState = MagicMock()
    p = make(plugin_mod, monkeypatch, [dev])
    assert plugin_mod.sync_error_state(p, dev) is False
    assert dev.error_writes == []


def test_a_device_with_no_error_state_to_read_is_not_written(plugin_mod, monkeypatch):
    """The owner reads errorState with a default of False for an object that
    has none. False is not text, so nothing is known of what is shown and
    nothing is written. Without that rule the False would pass for "no
    error shown" and "unreachable" would be written on a guess, by the
    owner and by the tick's pass alike."""
    dev = ErrDev(online=False)
    del dev.errorState
    assert not hasattr(dev, "errorState")
    p = make(plugin_mod, monkeypatch, [dev])
    assert plugin_mod.error_write_needed(p, dev) is None
    assert plugin_mod.sync_error_state(p, dev) is False
    plugin_mod.sync_error_states(p)
    assert dev.error_writes == []


@pytest.mark.parametrize("odd", [False, 0, 0.0, [], {}, True, 7])
def test_an_error_state_that_is_not_text_is_not_written_over(plugin_mod, monkeypatch, odd):
    dev = ErrDev(online=False)
    dev.errorState = odd
    p = make(plugin_mod, monkeypatch, [dev])
    assert plugin_mod.sync_error_state(p, dev) is False
    assert dev.error_writes == []


def test_no_error_read_as_none_is_no_error(plugin_mod, monkeypatch):
    dev = ErrDev(online=False, error=None)
    p = make(plugin_mod, monkeypatch, [dev])
    assert plugin_mod.sync_error_state(p, dev) is True
    assert dev.error_writes == ["unreachable"]


# ── nothing for a stopped device or a stopping plugin ────────────────────────

def test_nothing_is_written_for_a_stopped_device(plugin_mod, monkeypatch):
    dev = ErrDev(online=False)
    p = make(plugin_mod, monkeypatch, [dev])
    p._stopped_ids.add(dev.id)
    assert plugin_mod.sync_error_state(p, dev) is False
    p._flag_identity_bad(dev.id, IP, OTHER)
    plugin_mod.sync_error_states(p)
    assert dev.error_writes == []


def test_nothing_is_written_for_a_deleted_device(plugin_mod, monkeypatch):
    dev = ErrDev(online=False)
    p = make(plugin_mod, monkeypatch, [])           # indigo.devices[id] raises KeyError
    assert plugin_mod.sync_error_state(p, dev) is False
    assert plugin_mod.sync_error_state(p, dev.id) is False
    assert dev.error_writes == []


def test_nothing_is_written_for_a_disabled_device(plugin_mod, monkeypatch):
    dev = ErrDev(online=False, enabled=False)
    p = make(plugin_mod, monkeypatch, [dev])
    plugin_mod.sync_error_state(p, dev)
    plugin_mod.sync_error_states(p)
    assert dev.error_writes == []


def test_nothing_is_written_once_the_plugin_is_stopping(plugin_mod, monkeypatch):
    dev = ErrDev(online=False)
    p = make(plugin_mod, monkeypatch, [dev])
    walked = []

    class Watching(Devices):
        def iter(self, *_a, **_k):
            walked.append(1)
            return list(self.devs)
    monkeypatch.setattr(plugin_mod.indigo, "devices", Watching([dev]), raising=False)
    p._stopping = True
    assert plugin_mod.sync_error_state(p, dev) is False
    plugin_mod.sync_error_states(p)
    p._flag_identity_bad(dev.id, IP, OTHER)
    assert dev.error_writes == []
    assert walked == [], "and the devices are not even walked"


class _Watched(Devices):
    """indigo.devices that counts each read by id, and can run something as
    the read happens (a stop that begins while the owner is at work)."""

    def __init__(self, devs, on_read=None):
        super().__init__(devs)
        self.reads, self.on_read = [], on_read

    def __getitem__(self, dev_id):
        self.reads.append(dev_id)
        if self.on_read:
            self.on_read()
        return super().__getitem__(dev_id)


def test_a_stopped_device_or_a_stopping_plugin_is_not_even_read(plugin_mod, monkeypatch):
    """Once Indigo is stopping the plugin nothing may call indigo.* at all
    (v4.3.5), so the owner turns back before it reads the device."""
    dev = ErrDev(online=False)
    p = make(plugin_mod, monkeypatch, [dev])
    watched = _Watched([dev])
    monkeypatch.setattr(plugin_mod.indigo, "devices", watched, raising=False)
    p._stopped_ids.add(dev.id)
    assert plugin_mod.sync_error_state(p, dev) is False
    p._stopped_ids.clear()
    p._stopping = True
    assert plugin_mod.sync_error_state(p, dev) is False
    assert watched.reads == [] and dev.error_writes == []


def test_a_device_stopped_while_the_owner_reads_it_is_not_written(plugin_mod, monkeypatch):
    """The stop lands between the owner's first look and its write (it may
    have waited for another thread's turn): the write is not made."""
    dev = ErrDev(online=False)
    p = make(plugin_mod, monkeypatch, [dev])
    monkeypatch.setattr(plugin_mod.indigo, "devices",
                        _Watched([dev], on_read=lambda: p._stopped_ids.add(dev.id)),
                        raising=False)
    assert plugin_mod.sync_error_state(p, dev) is False
    assert dev.error_writes == []


def test_a_plugin_that_starts_stopping_while_the_owner_reads_writes_nothing(
        plugin_mod, monkeypatch):
    dev = ErrDev(online=False)
    p = make(plugin_mod, monkeypatch, [dev])
    monkeypatch.setattr(plugin_mod.indigo, "devices",
                        _Watched([dev], on_read=lambda: setattr(p, "_stopping", True)),
                        raising=False)
    assert plugin_mod.sync_error_state(p, dev) is False
    assert dev.error_writes == []


# ── the owner's lock: read, decide and write are one step ────────────────────

class _HandingOver(Devices):
    """indigo.devices as the real one behaves: each read hands out a COPY of
    the device as it is at that moment, and the copy's error write goes to
    the server's record. The first read, once the copy is taken, hands
    control to a second caller and waits until that caller either is held at
    the owner's lock or has finished. No sleeps: both waits are on events
    that are always set."""

    def __init__(self, server, second_caller):
        super().__init__([server])
        self.server, self.second_caller = server, second_caller
        self.seen    = []                       # the error each read saw
        self.handoff = threading.Event()        # the second caller is held, or done
        self.thread  = None

    def __getitem__(self, dev_id):
        server = super().__getitem__(dev_id)
        snap = copy.copy(server)
        snap.states, snap.pluginProps = dict(server.states), dict(server.pluginProps)
        snap.setErrorStateOnServer = server.setErrorStateOnServer
        self.seen.append(snap.errorState)
        if self.thread is None:
            def run():
                try:
                    self.second_caller()
                finally:
                    self.handoff.set()
            self.thread = threading.Thread(target=run, daemon=True)
            self.thread.start()
            assert self.handoff.wait(10), "the second caller neither waited nor finished"
        return snap


class _TellingLock:
    """A real lock that says when a caller finds it held, before waiting,
    and knows which thread holds it."""

    def __init__(self, on_wait):
        self._lock, self._on_wait = threading.Lock(), on_wait
        self.waited = 0
        self.holder = None

    def __enter__(self):
        if not self._lock.acquire(blocking=False):
            self.waited += 1
            self._on_wait()
            self._lock.acquire()
        self.holder = threading.get_ident()
        return self

    def __exit__(self, *_exc):
        self.holder = None
        self._lock.release()


def test_two_callers_at_once_make_one_error_write_between_them(plugin_mod, monkeypatch):
    """The poll thread and the tick both find a device just gone offline.
    The first reads it (no error shown) and, before it can write, the second
    arrives. With the owner's lock the second waits, reads the device only
    after the first has written, sees "unreachable" there and writes nothing.
    Without the lock the second reads the same stale "no error", both write,
    and each acts on a view the other has already changed. The write is
    part of the step: it is made by the thread that holds the lock, not
    after letting go of it."""
    server = ErrDev(online=False)
    p = make(plugin_mod, monkeypatch, [server])
    second = []
    store = _HandingOver(
        server, lambda: second.append(plugin_mod.sync_error_state(p, server.id)))
    lock = _TellingLock(store.handoff.set)
    held_at_write = []
    plain_write = server.setErrorStateOnServer

    def write(text):
        held_at_write.append(lock.holder == threading.get_ident())
        plain_write(text)
    server.setErrorStateOnServer = write
    assert isinstance(plugin_mod._ERROR_STATE_LOCK, type(threading.Lock()))
    monkeypatch.setattr(plugin_mod, "_ERROR_STATE_LOCK", lock)
    monkeypatch.setattr(plugin_mod.indigo, "devices", store, raising=False)

    first = plugin_mod.sync_error_state(p, server.id)
    store.thread.join(10)
    assert not store.thread.is_alive()

    assert server.error_writes == ["unreachable"], "one write, not one each"
    assert first is True and second == [False]
    assert store.seen == ["", "unreachable"], "the second read came after the first's write"
    assert lock.waited == 1, "the second caller was held at the lock"
    assert held_at_write == [True], "written by the thread holding the lock"


def test_a_server_that_refuses_the_write_does_not_break_the_caller(plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])

    def refuse(_text):
        raise RuntimeError("server gone")
    dev.setErrorStateOnServer = refuse
    p._mark_offline(dev, "timed out")               # must not raise
    assert dev.states["deviceOnline"] is False
    assert plugin_mod.sync_error_state(p, dev) is False


# ── the tick's backstop ──────────────────────────────────────────────────────

def test_the_tick_puts_back_an_error_something_else_cleared(plugin_mod, monkeypatch):
    dev = ErrDev()
    p = make(plugin_mod, monkeypatch, [dev])
    p._mark_offline(dev, "timed out")
    dev.updateStateOnServer("someState", 1)         # a default write clears it
    assert dev.errorState == ""
    plugin_mod.sync_error_states(p)
    assert dev.errorState == "unreachable"


def test_the_tick_writes_nothing_when_every_device_is_settled(plugin_mod, monkeypatch):
    devs = [ErrDev(1), ErrDev(2, "Off At The Wall", online=False, error="unreachable"),
            ErrDev(3, "Quiet Plug", online=False, suppress_offline_alerts=True),
            ErrDev(4, "Other", error="no ack")]
    p = make(plugin_mod, monkeypatch, devs)
    for _ in range(100):
        plugin_mod.sync_error_states(p)
    assert [d.error_writes for d in devs] == [[], [], [], []]


def test_the_tick_reads_a_settled_device_once_and_an_odd_one_again(plugin_mod, monkeypatch):
    """The walk hands each device over already read. A settled one is judged
    as it stands, with no second read. One that looks out of line is read
    again by the owner before anything is written, because the walk's copy
    may be a moment old."""
    settled = ErrDev(1, online=False, error="unreachable")
    odd     = ErrDev(2, "Just Dropped", online=False)
    p = make(plugin_mod, monkeypatch, [settled, odd])
    fetched = []

    class Counting(Devices):
        def __getitem__(self, dev_id):
            fetched.append(dev_id)
            return super().__getitem__(dev_id)
    monkeypatch.setattr(plugin_mod.indigo, "devices", Counting([settled, odd]), raising=False)
    plugin_mod.sync_error_states(p)
    assert fetched == [2] and odd.errorState == "unreachable"
    plugin_mod.sync_error_states(p)
    assert fetched == [2], "both settled now: no read beyond the walk"


def test_the_owner_goes_by_the_device_as_it_is_now_not_the_copy_it_was_handed(
        plugin_mod, monkeypatch):
    """A caller's device object can be a moment old. The copy here says the
    device is offline with no error. The server's says it is back online, so
    nothing is written."""
    live  = ErrDev(1, online=True)
    stale = ErrDev(1, online=False)
    p = make(plugin_mod, monkeypatch, [live])
    assert plugin_mod.sync_error_state(p, stale) is False
    assert live.error_writes == [] and stale.error_writes == []


def test_the_tick_calls_the_backstop(plugin_mod):
    """runConcurrentThread cannot be run in a test, so this reads it: the
    pass over every device sits in the tick's body."""
    tree = ast.parse(PLUGIN_PY.read_text(encoding="utf-8"))
    tick = next(n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == "runConcurrentThread")
    called = {c.func.id for c in ast.walk(tick)
              if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
    assert "sync_error_states" in called


# ── a device with no offline rule ────────────────────────────────────────────

@pytest.mark.parametrize("type_id", ["shellyBluButton", "shellyBluRC4"])
def test_a_bluetooth_button_is_never_unreachable(plugin_mod, monkeypatch, type_id):
    """Nothing in the plugin judges a button or remote offline (it sleeps
    between presses), so a deviceOnline that still reads False from the day
    it was added is not a fault."""
    dev = ErrDev(type_id=type_id, online=False)
    p = make(plugin_mod, monkeypatch, [dev])
    plugin_mod.sync_error_states(p)
    assert dev.error_writes == []


def test_a_device_with_no_online_state_is_never_unreachable(plugin_mod, monkeypatch):
    dev = ErrDev()
    del dev.states["deviceOnline"]
    p = make(plugin_mod, monkeypatch, [dev])
    plugin_mod.sync_error_states(p)
    assert dev.error_writes == []


# ── device start ─────────────────────────────────────────────────────────────

def test_a_device_offline_from_the_last_run_shows_unreachable_at_start(plugin_mod, monkeypatch):
    """_mark_offline's body runs only on the change, so a device that was
    already offline when the plugin started is shown by deviceStartComm.
    The host here is a bare stand-in with no identity records and no stopped
    set: the owner must cope with that too."""
    dev = ErrDev(online=False)
    host = live_host(plugin_mod, [dev], monkeypatch, linked=())
    start_device(host, dev)
    assert dev.errorState == "unreachable"
    assert dev.error_writes == ["unreachable"], "after the start's own state write"


def test_a_device_online_from_the_last_run_shows_nothing_at_start(plugin_mod, monkeypatch):
    dev = ErrDev(online=True)
    host = live_host(plugin_mod, [dev], monkeypatch, linked=())
    start_device(host, dev)
    assert dev.error_writes == []


# ── state writes that run while a device shows an error ──────────────────────

def test_the_live_connection_write_keeps_the_error(plugin_mod, monkeypatch):
    dev = ErrDev(online=False, error="unreachable")
    dev.states["liveConnection"] = True
    host = live_host(plugin_mod, [dev], monkeypatch, linked=())
    host._sync_live_states(1001.0)
    assert dev.states["liveConnection"] is False
    assert dev.errorState == "unreachable" and dev.error_writes == []


def test_a_command_that_was_taken_keeps_the_error(plugin_mod, monkeypatch):
    """A plug that reads offline can still take a command (it was switched
    on at the wall a moment ago). The reply's state write must not make it
    look healthy: only an answered poll or a pushed message does that."""
    dev = ErrDev(online=False, error="unreachable")
    p = make(plugin_mod, monkeypatch, [dev])
    p._relay_change_lock, p._relay_changes = threading.Lock(), {}
    p._set_output = lambda d, ip, on: True
    action = types.SimpleNamespace(deviceAction=plugin_mod.indigo.kDeviceAction.TurnOn)
    p.actionControlDevice(action, dev)
    assert dev.states["onOffState"] is True
    assert dev.errorState == "unreachable" and dev.error_writes == []


def test_a_batch_write_keeps_the_error(plugin_mod):
    dev = ErrDev(online=False, error="wrong device")
    plugin_mod.write_states_keeping_error(dev, [{"key": "energyKwhToday", "value": 0.0}])
    assert dev.states["energyKwhToday"] == 0.0
    assert dev.errorState == "wrong device"


def test_a_server_whose_batch_call_refuses_the_argument_gets_single_writes(plugin_mod):
    """clearErrorState is documented on the single write only. Should a
    server's batch call refuse it, the same states go one at a time, with
    their uiValue and decimalPlaces, and the error is still kept."""
    singles = []

    class OldServerDev(ErrDev):
        def updateStatesOnServer(self, kv):         # no keyword accepted
            raise AssertionError("must not be reached without the keyword")

        def updateStateOnServer(self, key, value, **kwargs):
            singles.append((key, value, kwargs))
            super().updateStateOnServer(key, value, **kwargs)
    dev = OldServerDev(online=False, error="unreachable")
    plugin_mod.write_states_keeping_error(dev, [
        {"key": "energyKwhToday", "value": 0.0, "uiValue": "0.000 kWh", "decimalPlaces": 3},
        {"key": "fwVersion", "value": "2.2.0"}])
    assert singles == [
        ("energyKwhToday", 0.0, {"clearErrorState": False, "uiValue": "0.000 kWh",
                                 "decimalPlaces": 3}),
        ("fwVersion", "2.2.0", {"clearErrorState": False})]
    assert dev.errorState == "unreachable"


# ── the real listener: a webhook from a device that read offline ─────────────

@pytest.fixture
def listener():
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


def test_a_webhook_from_an_unreachable_device_clears_the_error(plugin_mod, monkeypatch, listener):
    dev = ErrDev(ip="127.0.0.1", online=False, error="unreachable", has_pm=True)
    p, _lines = _live_rig(plugin_mod, monkeypatch, [dev])
    p._offline_batch, p._online_batch = [], []
    port = listener(p)
    assert _get(port, f"/shellyEvent?devId={dev.id}&type=switch&state=on") == 200
    assert dev.states["deviceOnline"] is True and dev.states["onOffState"] is True
    assert dev.errorState == ""
    assert dev.error_writes == [None], "cleared by the owner, not by a side effect"


def test_a_webhook_for_a_flagged_device_leaves_wrong_device_showing(
        plugin_mod, monkeypatch, listener):
    dev = ErrDev(ip="127.0.0.1", online=False)
    p, _lines = _live_rig(plugin_mod, monkeypatch, [dev])
    p._flag_identity_bad(dev.id, "127.0.0.1", OTHER)
    port = listener(p)
    assert _get(port, f"/shellyEvent?devId={dev.id}&type=switch&state=on") == 200
    assert dev.state_writes == []
    assert dev.errorState == "wrong device" and dev.error_writes == ["wrong device"]


# ── the source: one owner, and every state write classified ──────────────────

def _writes_by_function(src=None):
    """{function name: [line]} for every state write in plugin.py (or in the
    source given) that does NOT pass clearErrorState=False, and the functions
    that call setErrorStateOnServer."""
    tree = ast.parse(PLUGIN_PY.read_text(encoding="utf-8") if src is None else src)
    clearing, setters = {}, []

    def walk(node, fn):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                if child.func.attr in ("updateStateOnServer", "updateStatesOnServer"):
                    kept = any(k.arg == "clearErrorState"
                               and isinstance(k.value, ast.Constant) and k.value.value is False
                               for k in child.keywords)
                    if not kept:
                        clearing.setdefault(fn, []).append(child.lineno)
                if child.func.attr == "setErrorStateOnServer":
                    setters.append(fn)
            inner = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            walk(child, inner)
    walk(tree, "<module>")
    return clearing, setters


# State writes left on Indigo's default (they clear the error), each with the
# reason it is safe. A write added anywhere else must either pass
# clearErrorState=False or be added here with its reason.
# Each with HOW MANY such writes it holds: a second one added inside a listed
# function is a new write to reason about, and it must not ride in on the
# name already being here.
LEFT_ON_DEFAULT = {
    # Runs only after the listener has dropped the event of a flagged device
    # and flipped deviceOnline to True (followed by sync_error_state).
    "_apply_webhook_event": 6,
    # Bluetooth buttons and remotes are never given "unreachable", and a
    # gateway flagged as the wrong device has its events dropped first.
    "_process_blu_event": 2,
    # Written only from an answer that came through the identity gate (or a
    # live link that is not marked wrong), and _mark_online follows.
    "_apply_relay_status": 1, "_poll_uni": 1, "_poll_cover": 1, "_poll_dimmer": 1,
    "_poll_i4": 1, "_poll_em": 1, "_poll_rgbw": 1,
}


def test_only_the_owner_calls_set_error_state():
    _clearing, setters = _writes_by_function()
    assert setters == ["sync_error_state"]


def test_every_state_write_either_keeps_the_error_or_is_on_the_reasoned_list():
    clearing, _setters = _writes_by_function()
    counts = {fn: len(lines) for fn, lines in clearing.items()}
    assert set(counts) == set(LEFT_ON_DEFAULT), (
        "a state write that clears the error state was added or removed: "
        f"{sorted(set(counts) ^ set(LEFT_ON_DEFAULT))}")
    assert counts == LEFT_ON_DEFAULT, (
        "the number of state writes that clear the error state changed in: "
        f"{sorted(fn for fn in counts if counts[fn] != LEFT_ON_DEFAULT[fn])} "
        f"(lines {({fn: clearing[fn] for fn in counts if counts[fn] != LEFT_ON_DEFAULT[fn]})})")


def test_the_count_of_clearing_writes_is_taken_per_function():
    """The scan itself: two writes in one function count as two, a write
    that keeps the error counts as none, and a nested function is its own."""
    src = (
        "def outer(dev):\n"
        "    dev.updateStateOnServer('a', 1)\n"
        "    dev.updateStatesOnServer([])\n"
        "    dev.updateStateOnServer('b', 2, clearErrorState=False)\n"
        "    def inner():\n"
        "        dev.updateStateOnServer('c', 3)\n"
    )
    clearing, _setters = _writes_by_function(src)
    assert {fn: len(lines) for fn, lines in clearing.items()} == {"outer": 2, "inner": 1}


# ── the dialog says so ───────────────────────────────────────────────────────

def test_the_suppress_box_says_the_device_is_not_shown_in_red():
    text = DEVICES_XML.read_text(encoding="utf-8")
    label = re.search(r'<Field id="hlpSuppress".*?<Label>(.*?)</Label>', text, re.S).group(1)
    assert "in red" in label and "offline triggers" in label
    assert label.isascii()


# ── the box on every type that can be shown as unreachable (v4.7.1) ──────────

def _dialogs():
    root = ET.parse(DEVICES_XML).getroot()
    return {d.get("id"): d.find("ConfigUI") for d in root.iter("Device")}


def test_the_types_never_shown_red_are_the_bluetooth_buttons_and_remotes(plugin_mod):
    assert set(NEVER_RED) == set(plugin_mod.BLU_TYPES)
    assert set(NEVER_RED) < set(EVERY_TYPE) and len(RED_TYPES) == 12


def test_every_type_that_can_show_unreachable_has_the_box_and_no_other_has(
        plugin_mod, monkeypatch):
    """Asked of the plugin itself, type by type: would an offline device of
    this type be given "unreachable"? If so its dialog must offer the box
    that switches the red off, so a new device type cannot ship without it.
    A type that is never shown red must not offer a box that does nothing."""
    dialogs = _dialogs()
    assert sorted(dialogs) == EVERY_TYPE and len(dialogs) >= 13
    goes_red = []
    for type_id, ui in dialogs.items():
        dev = ErrDev(type_id=type_id, online=False)
        p = make(plugin_mod, monkeypatch, [dev])
        fields = list(ui.findall("Field"))
        ids    = [f.get("id") for f in fields]
        if plugin_mod.error_text_wanted(p, dev) != "unreachable":
            assert "suppress_offline_alerts" not in ids, type_id
            assert "hlpSuppress" not in ids, type_id
            continue
        goes_red.append(type_id)
        assert ids.count("suppress_offline_alerts") == 1, f"{type_id} has no Suppress box"
        at  = ids.index("suppress_offline_alerts")
        box = fields[at]
        assert box.get("type") == "checkbox" and box.get("defaultValue") == "false", type_id
        assert box.findtext("Label") == "Suppress Offline Alerts:", type_id
        assert fields[at - 1].get("type") == "separator", f"{type_id}: no line above the box"
        note = fields[at + 1]
        assert note.get("id") == "hlpSuppress" and note.get("type") == "label", type_id
        text = note.findtext("Label")
        assert text.startswith("Do not log warnings, fire offline triggers or show this "
                               "device in red when it goes offline. Useful for "), type_id
        assert text.isascii() and text.endswith("."), type_id
    assert sorted(goes_red) == RED_TYPES


@pytest.mark.parametrize("type_id", RED_TYPES)
def test_the_box_keeps_a_device_of_every_type_out_of_the_red(plugin_mod, monkeypatch, type_id):
    """Through the tick's own judge of silence (_check_online), which every
    type but the BLU buttons and remotes goes through. Two devices of the
    type fall silent. The one with the box ticked goes offline with no red,
    no trigger and no log line. The one made before the box existed has no
    such setting at all, and behaves exactly as it did: red, trigger, line."""
    quiet = ErrDev(1, "Cut Off On Purpose", type_id=type_id, suppress_offline_alerts=True)
    plain = ErrDev(2, "Made Before The Box", type_id=type_id)
    p = make(plugin_mod, monkeypatch, [quiet, plain])
    ran = watch_triggers(plugin_mod, monkeypatch, p, "deviceWentOffline")
    p.stale_minutes, p.pluginPrefs = 10, {}
    now = 1_000_000.0
    p.last_seen = {quiet.id: now - 100 * 3600, plain.id: now - 100 * 3600}
    p._check_online(quiet, now)
    assert quiet.states["deviceOnline"] is False
    assert quiet.errorState == "" and quiet.error_writes == []
    assert ran == [] and p._offline_batch == []
    p._check_online(plain, now)
    assert plain.states["deviceOnline"] is False
    assert plain.errorState == "unreachable" and plain.error_writes == ["unreachable"]
    assert ran == ["deviceWentOffline"]
    assert [name for _ts, name, _reason in p._offline_batch] == ["Made Before The Box"]
    plugin_mod.sync_error_states(p)
    assert quiet.error_writes == [] and plain.error_writes == ["unreachable"]
    assert "suppress_offline_alerts" not in plain.pluginProps, "nothing writes the setting in"
    assert quiet.prop_writes == [] and plain.prop_writes == []


@pytest.mark.parametrize("type_id", RED_TYPES)
def test_unticking_the_box_shows_a_device_of_every_type_within_one_tick(
        plugin_mod, monkeypatch, type_id):
    dev = ErrDev(type_id=type_id, online=False, suppress_offline_alerts=True)
    p = make(plugin_mod, monkeypatch, [dev])
    plugin_mod.sync_error_states(p)
    assert dev.error_writes == []
    dev.pluginProps["suppress_offline_alerts"] = False
    plugin_mod.sync_error_states(p)
    assert dev.error_writes == ["unreachable"]
    dev.pluginProps["suppress_offline_alerts"] = True
    plugin_mod.sync_error_states(p)
    assert dev.error_writes == ["unreachable", None] and dev.errorState == ""


@pytest.mark.parametrize("type_id", RED_TYPES)
@pytest.mark.parametrize("saved", [False, True])
def test_saving_a_dialog_that_now_has_the_box_does_not_restart_the_device(
        plugin_mod, monkeypatch, type_id, saved):
    """The first save of an existing device's dialog adds the setting to its
    stored settings. That is not a change the plugin restarts a device for,
    ticked or not, so nothing is re-sent to the Shelly because of it."""
    before = ErrDev(type_id=type_id)
    after  = ErrDev(type_id=type_id, suppress_offline_alerts=saved)
    p = make(plugin_mod, monkeypatch, [after])
    assert "suppress_offline_alerts" not in before.pluginProps
    assert p.didDeviceCommPropertyChange(before, after) is False
