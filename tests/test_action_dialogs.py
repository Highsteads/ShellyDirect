#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_action_dialogs.py
# Description: The plugin's own actions that take a number: Go To Position,
#              Set Tilt Angle, Set Brightness, Set RGBW Color and Turn On For
#              N Seconds. Each field is checked when the action's dialog is
#              saved, a value that is not a number is refused when the action
#              runs with one line naming the device, a device with no address
#              gets one line saying what was not sent, and Indigo's variable
#              markup is filled in only where the field holds markup. These
#              tests drive the real Plugin methods with requests.get replaced
#              by a recorder.
# Author:      CliveS & Claude Fable 5.2
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import types

import pytest

from command_wire import IP, OK, Dev, build_rig, levels

DONE = OK


@pytest.fixture
def rig(plugin_mod, monkeypatch):
    return build_rig(plugin_mod, monkeypatch)


def _save(rig, type_id, **values):
    return rig.p.validateActionConfigUi(dict(values), type_id, 101)


def _run(rig, monkeypatch, name, dev, **props):
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    getattr(rig.mod.Plugin, name)(rig.p, types.SimpleNamespace(deviceId=dev.id,
                                                              props=props))


def _substitute(variables):
    """Stands in for Indigo's substitute(): fills %%v:ID%% from `variables`,
    and with validateOnly answers (True, text) or (False, why)."""
    seen = []

    def substitute(text, validateOnly=False):
        seen.append((text, validateOnly))
        out, ok = text, True
        for key, value in variables.items():
            out = out.replace(f"%%v:{key}%%", value)
        if "%%" in out:
            ok = False
        if validateOnly:
            return (ok, out if ok else "no such variable")
        return out

    substitute.seen = seen
    return substitute


COVER  = dict(type_id="shellyCover", name="Study Blind")
DIMMER = dict(type_id="shellyDimmer", name="Hall Dimmer")
COLOUR = dict(type_id="shellyRGBW", name="Shelf Strip", props={"rgbw_profile": "rgbw"})

# action id, method, the field under test, its range, the device, the RPC it sends
LEVEL_ACTIONS = [
    ("actionCoverGoToPosition", "position",   100, COVER,  "Cover.GoToPosition"),
    ("actionCoverSetTilt",      "tilt",       100, COVER,  "Cover.GoToPosition"),
    ("actionSetBrightness",     "brightness", 100, DIMMER, "Light.Set"),
    ("actionSetColor",          "red",        255, COLOUR, "RGBW.Set"),
    ("actionSetColor",          "green",      255, COLOUR, "RGBW.Set"),
    ("actionSetColor",          "blue",       255, COLOUR, "RGBW.Set"),
    ("actionSetColor",          "white",      255, COLOUR, "RGBW.Set"),
    ("actionSetColor",          "brightness", 100, COLOUR, "RGBW.Set"),
]
IDS = [f"{a}-{f}" for a, f, *_rest in LEVEL_ACTIONS]


# ── saving the dialog ────────────────────────────────────────────────────────

@pytest.mark.parametrize("type_id, field, high, _dev, _rpc", LEVEL_ACTIONS, ids=IDS)
@pytest.mark.parametrize("good", ["0", "1", " 7 ", "top"])
def test_the_dialog_accepts_a_whole_number_in_range(rig, type_id, field, high, _dev,
                                                    _rpc, good):
    value = str(high) if good == "top" else good
    assert _save(rig, type_id, **{field: value}) == (True, {field: value})


@pytest.mark.parametrize("type_id, field, high, _dev, _rpc", LEVEL_ACTIONS, ids=IDS)
@pytest.mark.parametrize("bad", ["", "  ", "abc", "50.5", "-1", "over", "nan", "inf",
                                 "50%", "1e2"])
def test_the_dialog_refuses_anything_else_on_its_own_field(rig, type_id, field, high,
                                                           _dev, _rpc, bad):
    value = str(high + 1) if bad == "over" else bad
    ok, _values, errors = _save(rig, type_id, **{field: value})
    assert ok is False and list(errors) == [field]
    assert f"whole number from 0 to {high}" in errors[field]
    assert errors[field].isascii() and ";" not in errors[field]


def test_the_colour_dialog_names_every_field_that_is_wrong(rig):
    ok, _values, errors = _save(rig, "actionSetColor", red="300", green="x", blue="0",
                                white="0", brightness="101")
    assert ok is False and sorted(errors) == ["brightness", "green", "red"]


def test_a_field_the_dialog_did_not_send_is_not_judged_wrong(rig):
    assert _save(rig, "actionSetColor")[0] is True
    assert _save(rig, "actionCoverGoToPosition")[0] is True


@pytest.mark.parametrize("type_id", ["actionCoverOpen", "actionCoverClose",
                                     "actionCoverStop", "actionSetEffect",
                                     "actionUpdateFirmware", "somethingNew"])
def test_an_action_with_no_number_to_check_is_saved_as_it_is(rig, type_id):
    values = {"position": "abc", "seconds": "abc", "effect": "3"}
    assert rig.p.validateActionConfigUi(values, type_id, 101) == (True, values)


# ── variable markup in the dialog ────────────────────────────────────────────

@pytest.mark.parametrize("type_id, field", [("actionCoverGoToPosition", "position"),
                                            ("actionSetBrightness", "brightness"),
                                            ("actionOnForSeconds", "seconds")])
def test_the_dialog_accepts_markup_indigo_can_fill_in(rig, type_id, field):
    rig.p.substitute = _substitute({"123": "40"})
    assert _save(rig, type_id, **{field: "%%v:123%%"})[0] is True
    assert rig.p.substitute.seen == [("%%v:123%%", True)]      # checked, not filled in


@pytest.mark.parametrize("type_id, field", [("actionCoverGoToPosition", "position"),
                                            ("actionOnForSeconds", "seconds")])
def test_the_dialog_refuses_markup_indigo_cannot_fill_in(rig, type_id, field):
    rig.p.substitute = _substitute({})
    ok, _values, errors = _save(rig, type_id, **{field: "%%v:999%%"})
    assert ok is False and list(errors) == [field]


def test_the_dialog_refuses_markup_when_it_cannot_be_checked(rig):
    def broken(text, validateOnly=False):
        raise RuntimeError("no server")
    rig.p.substitute = broken
    assert _save(rig, "actionCoverGoToPosition", position="%%v:1%%")[0] is False
    del rig.p.substitute                                       # no such method at all
    assert _save(rig, "actionCoverGoToPosition", position="%%v:1%%")[0] is False


def test_a_plain_value_never_goes_near_substitute(rig, monkeypatch):
    rig.p.substitute = _substitute({})
    wire = rig.wire({"Cover.GoToPosition": [DONE], "Switch.Set": [DONE]})
    _save(rig, "actionCoverGoToPosition", position="40")
    _save(rig, "actionOnForSeconds", seconds="2.5")
    _run(rig, monkeypatch, "actionCoverGoToPosition", Dev(**COVER), position="40")
    _run(rig, monkeypatch, "actionOnForSeconds", Dev(), seconds="2.5")
    assert rig.p.substitute.seen == []
    assert wire.sent() == ["Cover.GoToPosition", "Switch.Set"]


# ── what a saved action sends is what it always sent ─────────────────────────

@pytest.mark.parametrize("stored, sent", [("40", 40), (40, 40), (" 40 ", 40), (40.9, 40),
                                          ("250", 100), ("-20", 0), (1000, 100)])
def test_go_to_position_sends_the_value_clamped_as_before(rig, monkeypatch, stored, sent):
    wire = rig.wire({"Cover.GoToPosition": [DONE]})
    dev = Dev(**COVER)
    _run(rig, monkeypatch, "actionCoverGoToPosition", dev, position=stored)
    assert [c["params"] for c in wire.calls] == [{"id": 0, "pos": sent}]
    assert dev.written == {"targetPosition": sent}


def test_tilt_and_brightness_and_colour_send_what_they_always_sent(rig, monkeypatch):
    wire = rig.wire({"Cover.GoToPosition": [DONE], "Light.Set": [DONE], "RGBW.Set": [DONE]})
    _run(rig, monkeypatch, "actionCoverSetTilt", Dev(**COVER), tilt="30")
    _run(rig, monkeypatch, "actionSetBrightness", Dev(**DIMMER), brightness="35")
    _run(rig, monkeypatch, "actionSetColor", Dev(**COLOUR), red="300", green="20",
         blue=-5, white="7", brightness="60")
    assert [c["params"] for c in wire.calls] == [
        {"id": 0, "slat_pos": 30},
        {"id": 0, "on": "true", "brightness": 35},
        {"id": 0, "on": "true", "rgb": "[255,20,0]", "white": 7, "brightness": 60}]


def test_an_action_saved_with_no_fields_uses_the_dialog_defaults(rig, monkeypatch):
    wire = rig.wire({"Cover.GoToPosition": [DONE], "RGBW.Set": [DONE]})
    _run(rig, monkeypatch, "actionCoverGoToPosition", Dev(**COVER))
    _run(rig, monkeypatch, "actionSetColor", Dev(**COLOUR))
    assert [c["params"] for c in wire.calls] == [
        {"id": 0, "pos": 50},
        {"id": 0, "on": "true", "rgb": "[255,255,255]", "white": 0, "brightness": 100}]


# ── a value that is not a number: one line naming the device, nothing sent ───

@pytest.mark.parametrize("type_id, field, high, dev_kw, _rpc", LEVEL_ACTIONS, ids=IDS)
@pytest.mark.parametrize("bad", ["abc", "", "50.5", None, True, float("nan"),
                                 float("inf"), [], "%%v:999%%"], ids=repr)
def test_a_value_that_is_not_a_whole_number_sends_nothing(rig, monkeypatch, type_id,
                                                          field, high, dev_kw, _rpc, bad):
    wire = rig.wire({})
    rig.p.substitute = _substitute({})
    dev = Dev(**dev_kw)
    _run(rig, monkeypatch, type_id, dev, **{field: bad})
    assert wire.sent() == [] and dev.written == {}
    assert [lvl for lvl, _m in rig.log] == ["ERROR"]
    line = rig.log[0][1]
    assert line.startswith(f"[{dev.name}] ") and "not sent" in line
    assert f"whole number from 0 to {high}" in line and line.isascii()


@pytest.mark.parametrize("name, field, sends", [
    ("actionCoverGoToPosition", "position", {"id": 0, "pos": 40}),
    ("actionCoverSetTilt", "tilt", {"id": 0, "slat_pos": 40}),
    ("actionSetBrightness", "brightness", {"id": 0, "on": "true", "brightness": 40})])
def test_markup_is_filled_in_when_the_action_runs(rig, monkeypatch, name, field, sends):
    wire = rig.wire({"Cover.GoToPosition": [DONE], "Light.Set": [DONE]})
    rig.p.substitute = _substitute({"123": "40"})
    dev = Dev(**(COVER if "Cover" in name else DIMMER))
    _run(rig, monkeypatch, name, dev, **{field: "%%v:123%%"})
    assert [c["params"] for c in wire.calls] == [sends]
    assert rig.p.substitute.seen == [("%%v:123%%", False)]


def test_on_for_seconds_takes_its_length_from_a_variable(rig, monkeypatch):
    wire = rig.wire({"Switch.Set": [DONE]})
    rig.p.substitute = _substitute({"123": "2.5"})
    _run(rig, monkeypatch, "actionOnForSeconds", Dev(), seconds="%%v:123%%")
    assert wire.sent() == ["Switch.Set"]
    assert wire.calls[0]["params"]["toggle_after"] == 2.5


@pytest.mark.parametrize("variables", [{}, {"123": "soon"}, {"123": ""}, {"123": "-4"}],
                         ids=repr)
def test_a_variable_that_does_not_hold_a_length_sends_nothing(rig, monkeypatch, variables):
    wire = rig.wire({})
    rig.p.substitute = _substitute(variables)
    dev = Dev()
    _run(rig, monkeypatch, "actionOnForSeconds", dev, seconds="%%v:123%%")
    assert wire.sent() == [] and dev.written == {}
    assert len(levels(rig, "ERROR")) == 1 and dev.name in levels(rig, "ERROR")[0]


def test_markup_with_no_substitute_to_fill_it_sends_nothing(rig, monkeypatch):
    """Under a server that offers no substitute() the text stays as typed,
    which is not a number, so the action is refused, not guessed at."""
    wire = rig.wire({})
    _run(rig, monkeypatch, "actionCoverGoToPosition", Dev(**COVER), position="%%v:123%%")

    def broken(text, validateOnly=False):
        raise RuntimeError("no server")
    rig.p.substitute = broken
    _run(rig, monkeypatch, "actionOnForSeconds", Dev(), seconds="%%v:123%%")
    assert wire.sent() == [] and len(levels(rig, "ERROR")) == 2


# ── no address: one line saying what was not sent ────────────────────────────

NO_ADDRESS = [
    ("actionCoverOpen",         COVER,  {},                   "Cover.Open"),
    ("actionCoverClose",        COVER,  {},                   "Cover.Close"),
    ("actionCoverStop",         COVER,  {},                   "Cover.Stop"),
    ("actionCoverGoToPosition", COVER,  {"position": "40"},   "Go to position 40%"),
    ("actionCoverSetTilt",      COVER,  {"tilt": "30"},       "Set tilt 30%"),
    ("actionSetBrightness",     DIMMER, {"brightness": "35"}, "Set brightness 35%"),
    ("actionSetColor",          COLOUR, {},                   "Set colour"),
]


@pytest.mark.parametrize("name, dev_kw, props, what", NO_ADDRESS,
                         ids=[n for n, *_r in NO_ADDRESS])
@pytest.mark.parametrize("address", ["", "   "], ids=repr)
def test_no_address_is_one_error_naming_the_device_and_the_command(
        rig, monkeypatch, name, dev_kw, props, what, address):
    wire = rig.wire({})
    dev = Dev(**dev_kw)
    dev.pluginProps["ip_address"] = address
    _run(rig, monkeypatch, name, dev, **props)
    assert wire.sent() == [] and dev.written == {}
    assert rig.log == [("ERROR", f"[{dev.name}] {what} not sent: no IP address configured")]


@pytest.mark.parametrize("deviceAction, what", [(4, "Cover.Open"), (5, "Cover.Close"),
                                                (6, "Cover.Open")])
def test_a_cover_with_no_address_says_so_for_the_standard_controls_too(
        rig, monkeypatch, deviceAction, what):
    wire = rig.wire({})
    dev = Dev(**COVER)
    dev.pluginProps["ip_address"] = ""
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.p.actionControlDevice(types.SimpleNamespace(deviceAction=deviceAction), dev)
    assert wire.sent() == []
    assert rig.log == [("ERROR", f"[{dev.name}] {what} not sent: no IP address configured")]


@pytest.mark.parametrize("name, dev_kw, props, _what", NO_ADDRESS,
                         ids=[n for n, *_r in NO_ADDRESS])
def test_with_an_address_the_command_goes_to_it_and_no_error_is_logged(
        rig, monkeypatch, name, dev_kw, props, _what):
    wire = rig.wire({"Cover.Open": [DONE], "Cover.Close": [DONE], "Cover.Stop": [DONE],
                     "Cover.GoToPosition": [DONE], "Light.Set": [DONE], "RGBW.Set": [DONE]})
    _run(rig, monkeypatch, name, Dev(**dev_kw), **props)
    assert len(wire.calls) == 1 and wire.calls[0]["url"].startswith(f"http://{IP}/rpc/")
    assert levels(rig, "ERROR") == [] and levels(rig, "WARNING") == []


@pytest.mark.parametrize("name, dev_kw, props, _what", NO_ADDRESS,
                         ids=[n for n, *_r in NO_ADDRESS])
def test_a_wrong_shelly_at_the_address_is_still_refused_with_its_own_warning(
        rig, monkeypatch, name, dev_kw, props, _what):
    wire = rig.wire({})
    dev = Dev(**dev_kw)
    rig.p._identity_bad    = {dev.id: "AABBCC000077"}
    rig.p._identity_bad_ip = {dev.id: IP}
    _run(rig, monkeypatch, name, dev, **props)
    assert wire.sent() == []
    assert [lvl for lvl, _m in rig.log] == ["WARNING"]
    assert "a different Shelly" in rig.log[0][1]


# ── the error quotes what the markup was filled in as (N3) ───────────────────

def test_markup_that_fills_in_as_junk_is_quoted_with_what_it_became(rig, monkeypatch):
    wire = rig.wire({})
    rig.p.substitute = _substitute({"123": "soon"})
    dev = Dev(**DIMMER)
    _run(rig, monkeypatch, "actionSetBrightness", dev, brightness="%%v:123%%")
    assert wire.sent() == []
    line = rig.log[0][1]
    assert "'%%v:123%%' (filled in as 'soon')" in line and line.isascii()


def test_on_for_seconds_quotes_what_the_markup_became(rig, monkeypatch):
    wire = rig.wire({})
    rig.p.substitute = _substitute({"123": "-4"})
    _run(rig, monkeypatch, "actionOnForSeconds", Dev(), seconds="%%v:123%%")
    assert wire.sent() == []
    assert "'%%v:123%%' (filled in as '-4')" in rig.log[0][1]


def test_a_plain_value_is_quoted_as_it_was(rig, monkeypatch):
    rig.wire({})
    _run(rig, monkeypatch, "actionSetBrightness", Dev(**DIMMER), brightness="abc")
    assert "Brightness is 'abc', and it must" in rig.log[0][1]


# ── the dialog fields and the table that reads them agree (N5) ───────────────

def test_every_numeric_action_field_in_actions_xml_is_in_the_table(plugin_mod):
    import xml.etree.ElementTree as ET
    from pathlib import Path
    xml = (Path(__file__).resolve().parent.parent / "ShellyDirect.indigoPlugin"
           / "Contents" / "Server Plugin" / "Actions.xml")
    actions = {a.get("id"): a for a in ET.parse(xml).getroot().iter("Action")}
    for action_id, fields in plugin_mod.ACTION_LEVEL_FIELDS.items():
        assert action_id in actions, f"{action_id} is not in Actions.xml"
        in_xml = {f.get("id"): f.get("defaultValue")
                  for f in actions[action_id].iter("Field") if f.get("type") == "textfield"}
        in_table = {field: str(default) for field, _l, _lo, _hi, default in fields}
        assert in_xml == in_table, action_id
