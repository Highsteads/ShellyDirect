#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_back_online_and_power_back_events.py
# Description: The two events added as pairs of existing ones: Device Came
#              Back Online (once, only for a device whose Device Went Offline
#              fired in this run) and Power Back Within Limit (once per return
#              below the High Power Alert threshold). Driven through the real
#              _mark_offline, _mark_online, _check_power_alert and
#              _fire_trigger.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import threading
import types
import xml.etree.ElementTree as ET
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent / "ShellyDirect.indigoPlugin" / "Contents" / "Server Plugin"


class Dev:
    def __init__(self, dev_id=5, name="Spare Plug", online=True, **props):
        self.id, self.name, self.deviceTypeId = dev_id, name, "shellyRelay"
        self.pluginProps = {"ip_address": "192.168.1.40"}
        self.pluginProps.update(props)
        self.states = {"deviceOnline": online}

    def updateStateOnServer(self, key, value, **_k):
        self.states[key] = value


class Trigger:
    def __init__(self, type_id, dev_id="any"):
        self.pluginTypeId = type_id
        self.pluginProps = {"deviceId": dev_id}


def make(plugin_mod, monkeypatch, triggers=()):
    p = object.__new__(plugin_mod.Plugin)
    p.logger = types.SimpleNamespace(debug=lambda *a, **k: None)
    p.log_activity = False
    p._stopping = False
    p._stopped_ids = set()
    p._went_offline = set()
    p._offline_batch, p._online_batch = [], []
    for name in ("last_seen", "fail_count", "webhook_repair_fails", "_mac_verified",
                 "power_alert_active"):
        setattr(p, name, {})
    p.triggers = list(triggers)
    p.ran = []
    monkeypatch.setattr(plugin_mod.indigo.trigger, "execute",
                        lambda t: p.ran.append(t.pluginTypeId), raising=False)
    monkeypatch.setattr(plugin_mod, "log", lambda *a, **k: None)
    return p


def test_back_online_fires_once_after_went_offline(plugin_mod, monkeypatch):
    p = make(plugin_mod, monkeypatch, [Trigger("deviceWentOffline"),
                                       Trigger("deviceBackOnline")])
    dev = Dev()
    p._mark_offline(dev, "timed out")
    p._mark_online(dev)
    p._mark_online(dev)
    assert p.ran == ["deviceWentOffline", "deviceBackOnline"]
    assert dev.states["deviceOnline"] is True


def test_not_at_start_for_a_device_that_was_offline_before(plugin_mod, monkeypatch):
    """deviceOnline False from the last run: it reads online again, but
    nothing in this run saw it go, so the event does not fire."""
    p = make(plugin_mod, monkeypatch, [Trigger("deviceBackOnline")])
    dev = Dev(online=False)
    p._mark_online(dev)
    assert dev.states["deviceOnline"] is True and p.ran == []


def test_not_for_a_device_whose_offline_alerts_are_suppressed(plugin_mod, monkeypatch):
    p = make(plugin_mod, monkeypatch, [Trigger("deviceWentOffline"),
                                       Trigger("deviceBackOnline")])
    dev = Dev(suppress_offline_alerts=True)
    p._mark_offline(dev, "timed out")
    p._mark_online(dev)
    assert p.ran == []


def test_the_device_filter_applies(plugin_mod, monkeypatch):
    p = make(plugin_mod, monkeypatch, [Trigger("deviceBackOnline", "6")])
    for dev in (Dev(5), Dev(6, "Other Plug")):
        p._mark_offline(dev)
        p._mark_online(dev)
    assert p.ran == ["deviceBackOnline"]


def test_a_pushed_message_counts_as_an_answer(plugin_mod, monkeypatch):
    p = make(plugin_mod, monkeypatch, [Trigger("deviceBackOnline")])
    dev = Dev()
    p._mark_offline(dev)
    p._mark_online(dev, polled=False)
    assert p.ran == ["deviceBackOnline"]


def test_nothing_fires_while_the_plugin_stops(plugin_mod, monkeypatch):
    p = make(plugin_mod, monkeypatch, [Trigger("deviceBackOnline")])
    dev = Dev()
    p._mark_offline(dev)
    p._stopping = True
    p._mark_online(dev)
    assert p.ran == []


def test_a_deleted_device_is_forgotten(plugin_mod, monkeypatch):
    p = make(plugin_mod, monkeypatch, [Trigger("deviceBackOnline")])
    p._relay_change_lock, p._relay_changes = threading.Lock(), {}
    dev = Dev()
    p._mark_offline(dev)
    p._forget_device_records(dev.id)
    assert dev.id not in p._went_offline


# ── Power Back Within Limit (finding 164) ───────────────────────────────────

def test_power_back_fires_once_per_return(plugin_mod, monkeypatch):
    p = make(plugin_mod, monkeypatch, [Trigger("highPowerAlert"),
                                       Trigger("powerBackWithinLimit")])
    dev = Dev(power_alert_enabled=True, power_alert_watts="2000")
    for watts in (100.0, 2500.0, 2600.0, 1500.0, 1400.0, None, 2100.0, 900.0):
        p._check_power_alert(dev, watts)
    assert p.ran == ["highPowerAlert", "powerBackWithinLimit",
                     "highPowerAlert", "powerBackWithinLimit"]


def test_power_back_never_fires_without_an_alert_first(plugin_mod, monkeypatch):
    p = make(plugin_mod, monkeypatch, [Trigger("powerBackWithinLimit")])
    dev = Dev(power_alert_enabled=True, power_alert_watts="2000")
    p._check_power_alert(dev, 100.0)
    off = Dev(6, power_alert_enabled=False, power_alert_watts="2000")
    p.power_alert_active[off.id] = True
    p._check_power_alert(off, 100.0)
    assert p.ran == []


def test_both_events_are_declared_with_a_device_menu():
    root = ET.parse(SERVER / "Events.xml").getroot()
    events = {e.get("id"): e for e in root.iter("Event")}
    for event_id, method in (("deviceBackOnline", "getAllShellyDevices"),
                             ("powerBackWithinLimit", "getPMDevices")):
        field = events[event_id].find("ConfigUI/Field[@id='deviceId']")
        assert field is not None and field.find("List").get("method") == method
    assert events["deviceBackOnline"].findtext("Name") == "Device Came Back Online"
    assert events["powerBackWithinLimit"].findtext("Name") == "Power Back Within Limit"
