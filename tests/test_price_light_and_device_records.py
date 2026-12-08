#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_price_light_and_device_records.py
# Description: The price light passes over a rate that is not a finite number,
#              never puts a ring back on a plug shown offline, and starts its
#              ten minutes of grace again each time the price goes missing.
#              The Set Light Effect action says it is not supported. A device
#              stopped or deleted is no longer waiting for a full status from
#              the live link. Spaces around an address or channel are not a
#              change that restarts a device.
# Author:      CliveS & Claude Opus 5.5
# Date:        08-12-2026
# Version:     1.0

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest

from test_dialog_checks_and_price_light import (ORIGINAL, RING, SERVER, _changed, _plug,
                                                _price_rig, _to)


def _clock(plugin_mod, monkeypatch, start=100000.0):
    now = [start]
    monkeypatch.setattr(plugin_mod.time, "time", lambda: now[0])
    return now


def _sets(p, ip):
    return [r for r in _to(p, ip) if r[1] == "PLUGUK_UI.SetConfig"]


# ── P6: a rate that is not a finite number ───────────────────────────────────

@pytest.mark.parametrize("bad", ["nan", "inf", "-inf"])
def test_a_rate_that_is_not_a_finite_number_is_passed_over(plugin_mod, monkeypatch, bad):
    rows = json.dumps([
        {"valid_from": "2020-01-01T00:00:00Z", "valid_to": None, "value_inc_vat": bad},
        {"valid_from": "2020-01-01T00:00:00Z", "valid_to": None, "value_inc_vat": 14.6},
    ])
    ring = _plug(1, RING, price_light=True)
    p, _lines = _price_rig(plugin_mod, monkeypatch, [ring], price="", rates=rows)
    assert p._current_price() == (14.6, "the rate list")
    p.vars["rates"] = json.dumps(json.loads(rows)[:1])        # the bad row alone
    p.vars["now"] = "22"
    assert p._current_price() == (22.0, "the price variable"), "the variable is used instead"


# ── P8: the stale put-back waits for a plug that is offline ──────────────────

def test_the_stale_put_back_is_not_sent_to_a_plug_shown_offline(plugin_mod, monkeypatch):
    now = _clock(plugin_mod, monkeypatch)
    ring = _plug(1, RING, price_light=True, led_original=json.dumps(ORIGINAL))
    ring.states["deviceOnline"] = False
    p, lines = _price_rig(plugin_mod, monkeypatch, [ring], price="")
    p._led_applied[1], p._price_band = "cheap", "cheap"
    p._update_price_light()
    now[0] += plugin_mod.PRICE_STALE_SECS + 1
    p._update_price_light()
    assert _to(p, RING) == [] and lines == []
    assert ring.pluginProps.get("led_original"), "kept for when it is back"
    ring.states["deviceOnline"] = True
    p._update_price_light()
    sets = _sets(p, RING)
    assert len(sets) == 1 and json.loads(sets[0][2]["config"])["leds"] == ORIGINAL
    assert len([m for lvl, m in lines if lvl == "INFO" and "back as it was" in m]) == 1


# ── P11: each gap in the price gets its own ten minutes ─────────────────────

def test_a_price_known_again_starts_the_next_gap_afresh(plugin_mod, monkeypatch):
    now = _clock(plugin_mod, monkeypatch)
    ring = _plug(1, RING, price_light=True)
    p, lines = _price_rig(plugin_mod, monkeypatch, [ring], price="14.6")
    p._update_price_light()                             # coloured, cheap
    assert p._led_applied[1] == "cheap"
    p.requests.clear()
    now[0] += 60
    p.vars["now"] = ""
    p._update_price_light()                             # a first gap begins
    now[0] += 60
    p.vars["now"] = "14.6"
    p._update_price_light()                             # known again
    assert p._price_unknown_since is None
    now[0] += 380
    p.vars["now"] = ""
    p._update_price_light()                             # a second gap begins
    now[0] += 200                                       # 640 s after the first gap began
    p._update_price_light()
    assert _sets(p, RING) == [] and p._price_band == "cheap", "only 200 s into this gap"
    assert ring.pluginProps.get("led_original") and lines == []
    now[0] += plugin_mod.PRICE_STALE_SECS
    p._update_price_light()
    assert len(_sets(p, RING)) == 1, "uncoloured once this gap is ten minutes old"


# ── X3: the effect action's name ─────────────────────────────────────────────

def test_set_light_effect_is_named_as_not_supported():
    action = next(a for a in ET.parse(SERVER / "Actions.xml").getroot().iter("Action")
                  if a.get("id") == "actionSetEffect")
    assert action.find("Name").text == "Set Light Effect (not supported)"


# ── L5 and E3: the live link's wait for a full status ───────────────────────

def test_a_stopped_device_is_no_longer_waiting_for_a_full_status(plugin_mod):
    p = object.__new__(plugin_mod.Plugin)
    p._link_status, p._link_dirty, p._link_applied = {1: {}, 2: {}}, {1: True}, {1: 0.0}
    p._link_poll_waiting = {1, 2}
    p._forget_link_status(1)
    assert p._link_poll_waiting == {2} and 1 not in p._link_status


def test_a_deleted_device_is_no_longer_waiting_for_a_full_status(plugin_mod):
    p = object.__new__(plugin_mod.Plugin)
    p._link_poll_waiting = {1, 2}
    p._follow_kept = {(1, "192.168.1.51", "192.168.1.50"), (2, "192.168.1.52", "192.168.1.50")}
    p._forget_device_records(1)
    assert p._link_poll_waiting == {2}
    assert p._follow_kept == {(2, "192.168.1.52", "192.168.1.50")}


# ── E11: spaces are not a change ─────────────────────────────────────────────

@pytest.mark.parametrize("key,stored,saved", [
    ("ip_address", "192.168.1.20", " 192.168.1.20 "),
    ("ip_address", "192.168.1.20", "192.168.1.20\t"),
    ("channel_id", "1", " 1"),
])
def test_spaces_around_a_restart_value_do_not_restart_the_device(plugin_mod, key, stored, saved):
    base = {"ip_address": "192.168.1.20", "has_pm": True, "channel_id": "0"}
    assert _changed(plugin_mod, {**base, key: stored}, {**base, key: saved}) is False
