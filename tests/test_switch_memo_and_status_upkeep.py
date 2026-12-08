#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_switch_memo_and_status_upkeep.py
# Description: The memo of the last switch change records every state
#              applied, moved or not, so a stale poll cannot make the next real
#              change look like a repeat, and an Indigo command that crossed a
#              change by a moment still counts. A webhook's "it moved" flag gets
#              past the memo. A poll error is cleared only by a poll that
#              answered, not by the live link. A device restart drops the
#              device's poll error and memo, and its first change says "since
#              the device started". A non-bool output gets one debug line, and
#              an empty status writes nothing and does not mark the device
#              online. A command's reply that comes back after a newer change
#              was recorded does not overwrite it, for Turn On, Turn Off, Toggle
#              and On For Seconds alike. A status that moved nothing and crossed
#              the command (a poll or frame read before it) does not stop the
#              reply being recorded, so the next outside change is still news.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import time
import types

import pytest

from test_relay_status_readings import IP, Dev, _activity, _apply, _link_rig, _push
import test_relay_status_readings as _base

rig = _base.rig      # the shared fixture


# ── N1: every state applied is recorded ──────────────────────────────────────

def test_a_stale_poll_writing_the_old_state_does_not_swallow_the_next_change(rig):
    dev = Dev(on=False)
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})     # link: on
    stale = Dev(on=False)                                                # poll read before it
    stale.states["onOffState"] = False
    # The stale poll's reply says off and its copy says off: not a move, but
    # it does write off to the server.
    _apply(rig, stale, {"id": 0, "output": False, "source": "button"})
    dev.states["onOffState"] = False                                     # what the server holds
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})     # a real press, on
    assert [f[0] for f in rig.fired] == ["switchedOutsideIndigo"] * 2


def _command(rig, dev, word, sent=True):
    """Indigo's own on/off/toggle through actionControlDevice, with the
    Shelly's answer stood in for: True (done), False or REPLY_LOST."""
    kda = rig.mod.indigo.kDeviceAction
    rig.p._command_ip   = lambda d, *a, **k: IP
    rig.p._set_output   = lambda d, ip, on: (rig.p._switch_cmd_at.__setitem__(
        (IP, 0), time.monotonic()) or sent)
    rig.p._log_activity = lambda msg: None
    dev.enabled = True
    dev.onState = dev.states["onOffState"]
    rig.p.actionControlDevice(types.SimpleNamespace(deviceAction=getattr(kda, word)), dev)


def test_an_indigo_command_a_moment_before_the_record_still_counts(rig):
    """AUDIT-P4 N1 (b): Indigo's off is stamped just before the link records
    an outside "on"; the off then lands. The next outside "on" is new."""
    dev = Dev(on=False)
    rig.p._switch_cmd_at[(IP, 0)] = time.monotonic()                     # Indigo: off, stamped
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})     # recorded just after
    _command(rig, dev, "TurnOff")                                        # the off lands, shown done
    assert dev.states["onOffState"] is False
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})     # outside: on again
    assert len(rig.fired) == 2


@pytest.mark.parametrize("word,state", [("TurnOn", True), ("TurnOff", False),
                                        ("Toggle", True)])
def test_a_command_shown_done_records_its_state_in_the_memo(rig, word, state):
    dev = Dev(on=False)
    _command(rig, dev, word)
    assert rig.p._relay_changes[dev.id][0] is state


@pytest.mark.parametrize("answer", [False, "lost"], ids=["failed", "reply lost"])
def test_a_command_not_shown_done_records_nothing(rig, answer):
    dev = Dev(on=False)
    sent = rig.mod.REPLY_LOST if answer == "lost" else False
    _command(rig, dev, "TurnOn", sent=sent)
    assert dev.id not in rig.p._relay_changes


def test_on_for_seconds_records_its_state_in_the_memo(rig):
    dev = Dev(on=False)
    dev.enabled = True
    rig.p._command_ip   = lambda d, *a, **k: IP
    rig.p._switch_set   = lambda *a, **k: True
    rig.p._log_activity = lambda msg: None
    rig.monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.p.actionOnForSeconds(types.SimpleNamespace(deviceId=dev.id,
                                                       props={"seconds": "30"}))
    assert rig.p._relay_changes.get(dev.id, (None,))[0] is True


# ── AUDIT-P6b N4: a command a moment before an outside change ────────────────

def test_a_command_just_before_an_outside_change_seen_twice_gives_one_trigger(rig):
    """Indigo turns it on; half a second later someone turns it off at the
    plug. The link and a poll both report the off: one trigger, not two."""
    dev = Dev(on=False)
    _command(rig, dev, "TurnOn")                                         # Indigo: on
    stale = Dev(on=True)                                                 # the poll's copy
    _apply(rig, dev, {"id": 0, "output": False, "source": "button"})    # link: off, outside
    _apply(rig, stale, {"id": 0, "output": False, "source": "button"})  # poll: the same off
    assert [f[0] for f in rig.fired] == ["switchedOutsideIndigo"]


def test_six_real_alternating_changes_in_a_second_give_six_triggers(rig):
    dev = Dev(on=False)
    for i in range(6):
        on = (i % 2 == 0)
        _apply(rig, dev, {"id": 0, "output": on, "source": "button"})
    assert [f[0] for f in rig.fired] == ["switchedOutsideIndigo"] * 6


def test_a_command_whose_state_was_not_written_still_counts(rig):
    """A command shown as done records its state; one that was not (a lost
    reply, a firmware put-back) still makes the next same-state report new
    when it was sent after the record."""
    dev = Dev(on=False)
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})     # outside: on
    rig.p._switch_cmd_at[(IP, 0)] = time.monotonic() + 0.001            # put-back: off, after
    dev.states["onOffState"] = False                                     # the off lands
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})     # outside: on again
    assert len(rig.fired) == 2


def test_an_unmoved_state_is_recorded_and_nothing_else_changes(rig):
    dev = Dev(on=True)
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})
    assert rig.p._relay_changes[dev.id][0] is True
    assert rig.fired == [] and _activity(rig) == []
    assert dev.states["onOffState"] is True and "onOffState" in dev.written


def test_one_change_seen_twice_is_still_reported_once(rig):
    a, b = Dev(on=False), Dev(on=False)
    status = {"id": 0, "output": True, "source": "button"}
    _apply(rig, a, status)
    _apply(rig, b, status)
    assert len(rig.fired) == 1


# ── M09: a change a webhook saw gets past the memo ───────────────────────────

def test_a_webhook_forced_change_bypasses_the_memo(rig):
    dev = Dev(on=True)
    rig.p._relay_changes[dev.id] = (True, time.monotonic())            # just recorded "on"
    rig.p._switch_changed[dev.id] = True                                # the webhook saw it move
    _apply(rig, dev, {"id": 0, "output": True, "source": "button"})
    assert [f[0] for f in rig.fired] == ["switchedOutsideIndigo"]


# ── N4: only a poll that answered clears a poll error ────────────────────────

def test_the_live_link_does_not_clear_a_poll_error(rig):
    dev = Dev(on=True)
    _link_rig(rig, dev)
    rig.p._poll_problem[dev.id] = "poll error: 500 Server Error"
    rig.p._link_status[dev.id] = {"id": 0, "output": True, "apower": 5.0}
    _push(rig, {"id": 0, "output": False, "source": "button"})
    assert rig.p._poll_problem == {dev.id: "poll error: 500 Server Error"}
    assert not any("answering normally again" in m for _l, m in rig.events)
    assert rig.p.last_seen[dev.id] > 0                                   # still heard from
    _apply(rig, dev, {"id": 0, "output": False})                         # a poll that answered
    assert rig.p._poll_problem == {}
    assert [m for _l, m in rig.events if "answering normally again" in m] == [
        "[Kettle Plug] answering normally again"]


# ── N5 and N6: a device restart ──────────────────────────────────────────────

def _restart_rig(rig):
    p = rig.p
    p._started_ip = {}
    p._restarted  = set()
    p._links_checked = 0.0
    p._sync_live_state = lambda dev, stopped=False: None
    p._sensor_display = lambda dev: dev
    p._keep_churn_out_of_sql_logger = lambda dev: None
    p._backfill_mac = lambda dev: None
    started = []
    rig.monkeypatch.setattr(rig.mod.threading, "Thread",
                            lambda target=None, args=(), daemon=None, **_k:
                            type("T", (), {"start": lambda self: started.append(target)})())
    return p


def _start(p, dev):
    dev.stateListOrDisplayStateIdChanged = lambda: None
    dev.pluginProps["mac_address"] = "AABBCC000061"
    p.deviceStartComm(dev)


def test_a_device_restart_drops_its_poll_error_and_memo(rig):
    p = _restart_rig(rig)
    dev = Dev(on=True)
    rig.monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    p._poll_problem[dev.id] = "poll error: 500 Server Error"
    p._relay_changes[dev.id] = (True, time.monotonic())
    p.deviceStopComm(dev)
    assert dev.id not in p._poll_problem and dev.id not in p._relay_changes


def test_the_first_change_after_a_device_restart_says_the_device_started(rig):
    p = _restart_rig(rig)
    dev = Dev(on=False)
    rig.monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    _start(p, dev)                                   # the plugin starting
    _apply(rig, dev, {"id": 0, "output": True, "source": "init"})
    assert "first reading since the plugin started" in _activity(rig)[-1]
    p.deviceStopComm(dev)                            # a props save
    _start(p, dev)
    dev.states["onOffState"] = False
    _apply(rig, dev, {"id": 0, "output": True, "source": "init"})
    assert "first reading since the device started" in _activity(rig)[-1]


# ── N7: an output that is not a bool, and an empty status ────────────────────

def test_an_output_that_is_not_a_bool_gets_one_debug_line(rig):
    dev = Dev(on=True)
    _apply(rig, dev, {"id": 0, "output": "on"})
    assert "onOffState" not in dev.written
    assert sum("is not true or false" in line for line in rig.p.logger.lines) == 1


def test_an_empty_status_writes_nothing_and_does_not_mark_the_device_online(rig):
    dev = Dev(on=True, states={"deviceOnline": False})
    calls = []
    dev.updateStatesOnServer = lambda kv: calls.append(list(kv))
    _apply(rig, dev, {})
    assert calls == []
    assert dev.states["deviceOnline"] is False and dev.id not in rig.p.last_seen


def test_a_status_with_nothing_writable_makes_no_empty_write(rig):
    dev = Dev(on=True, props={"has_pm": False})
    calls = []
    dev.updateStatesOnServer = lambda kv: calls.append(list(kv))
    _apply(rig, dev, {"id": 0, "output": None})
    assert calls == []


# ── a command's late reply does not overwrite a newer state ──────────────────

def _command_with_frames(rig, dev, word, frames):
    """Indigo's command, with the live link applying `frames` to the device
    while the request is in flight (before the reply comes back)."""
    kda = rig.mod.indigo.kDeviceAction

    def _set_output(d, ip, on):
        rig.p._switch_cmd_at[(IP, 0)] = time.monotonic()
        for frame in frames:
            _apply(rig, dev, frame)
        return True

    rig.p._command_ip   = lambda d, *a, **k: IP
    rig.p._set_output   = _set_output
    rig.p._log_activity = lambda msg: None
    dev.enabled = True
    dev.onState = dev.states["onOffState"]
    rig.p.actionControlDevice(types.SimpleNamespace(deviceAction=getattr(kda, word)), dev)


def test_a_turn_on_reply_after_the_auto_off_gives_one_trigger_not_two(rig):
    """Indigo turns on a relay that switches itself off. The link reports its
    own on and then the timer's off before the Turn On reply comes back; the
    reply writes on. The next poll reads off: that is the switch-off already
    reported, not a second one."""
    dev = Dev(on=False)
    _command_with_frames(rig, dev, "TurnOn", [
        {"id": 0, "output": True, "source": "WS_in", "tag": "indigo"},
        {"id": 0, "output": False, "source": "timer", "tag": "indigo"},
    ])
    assert dev.states["onOffState"] is True                              # the reply's write
    _apply(rig, dev, {"id": 0, "output": False, "source": "timer", "tag": "indigo"})
    assert rig.fired == [("switchedOutsideIndigo", {"who": "the device's own timer"})]


def test_a_command_reply_still_records_when_nothing_newer_came_in(rig):
    dev = Dev(on=False)
    rig.p._relay_changes[dev.id] = (False, time.monotonic() - 5)
    _command_with_frames(rig, dev, "TurnOn", [])
    assert rig.p._relay_changes[dev.id][0] is True


# ── the same for Turn Off, Toggle and On For Seconds ─────────────────────────

OWN_ON    = {"id": 0, "output": True,  "source": "WS_in", "tag": "indigo"}
OWN_OFF   = {"id": 0, "output": False, "source": "WS_in", "tag": "indigo"}
TIMER_ON  = {"id": 0, "output": True,  "source": "timer", "tag": "indigo"}
TIMER_OFF = {"id": 0, "output": False, "source": "timer", "tag": "indigo"}
BY_TIMER  = ("switchedOutsideIndigo", {"who": "the device's own timer"})
BY_BUTTON = ("switchedOutsideIndigo", {"who": "the button on the device"})


def _command_during(rig, dev, word, during):
    """Indigo's on, off or toggle, with `during` run while the request is in
    flight: after it is stamped as sent and before its reply comes back."""
    kda = rig.mod.indigo.kDeviceAction

    def _set_output(d, ip, on):
        rig.p._switch_cmd_at[(IP, 0)] = rig.mod.time.monotonic()
        during()
        return True

    rig.p._command_ip   = lambda d, *a, **k: IP
    rig.p._set_output   = _set_output
    rig.p._log_activity = lambda msg: None
    dev.enabled = True
    dev.onState = dev.states["onOffState"]
    rig.p.actionControlDevice(types.SimpleNamespace(deviceAction=getattr(kda, word)), dev)


def _on_for_seconds_during(rig, dev, during):
    """Turn On For N Seconds, with `during` run while the request is in flight."""
    def _switch_set(ip, chan, on, name, **_k):
        rig.p._switch_cmd_at[(IP, 0)] = rig.mod.time.monotonic()
        during()
        return True

    rig.p._command_ip   = lambda d, *a, **k: IP
    rig.p._switch_set   = _switch_set
    rig.p._log_activity = lambda msg: None
    dev.enabled = True
    rig.monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.p.actionOnForSeconds(types.SimpleNamespace(deviceId=dev.id, props={"seconds": "2"}))


def _frames(rig, dev, *frames):
    return lambda: [_apply(rig, dev, frame) for frame in frames]


def test_a_turn_off_reply_after_the_auto_on_gives_one_trigger_not_two(rig):
    """A relay set to switch itself back on. Indigo turns it off; the link
    reports the off and then the timer's on before the reply comes back, and
    the reply writes off. The next poll reads on: already reported."""
    dev = Dev(on=True)
    _command_during(rig, dev, "TurnOff", _frames(rig, dev, OWN_OFF, TIMER_ON))
    assert dev.states["onOffState"] is False                             # the reply's write
    _apply(rig, dev, TIMER_ON)
    assert rig.fired == [BY_TIMER]


def test_a_toggle_reply_after_the_auto_off_gives_one_trigger_not_two(rig):
    dev = Dev(on=False)
    _command_during(rig, dev, "Toggle", _frames(rig, dev, OWN_ON, TIMER_OFF))
    assert dev.states["onOffState"] is True
    _apply(rig, dev, TIMER_OFF)
    assert rig.fired == [BY_TIMER]


def test_an_on_for_seconds_reply_after_its_own_switch_off_gives_one_trigger_not_two(rig):
    dev = Dev(on=False)
    _on_for_seconds_during(rig, dev, _frames(rig, dev, OWN_ON, TIMER_OFF))
    assert dev.states["onOffState"] is True
    _apply(rig, dev, TIMER_OFF)
    assert rig.fired == [BY_TIMER]


def test_a_poll_between_the_auto_off_and_the_reply_still_gives_one_trigger(rig):
    """As the Turn On case above, with a poll that reads off and moves
    nothing applied after the timer's off and before the reply: it confirms
    the off, so the reply still does not overwrite it."""
    dev = Dev(on=False)

    def during():
        _apply(rig, dev, OWN_ON)
        _apply(rig, dev, TIMER_OFF)
        _apply(rig, Dev(on=False), TIMER_OFF)        # the poll's own copy already shows off
    _command_during(rig, dev, "TurnOn", during)
    assert dev.states["onOffState"] is True
    _apply(rig, dev, TIMER_OFF)
    assert rig.fired == [BY_TIMER]


# ── a status that moved nothing and crossed the command ─────────────────────
# A poll (or frame) read before the command took effect is applied while the
# command is in flight. It moves nothing, and must not stop the reply being
# recorded: the memo would keep the old state, and the next change back to
# it would be taken for a repeat.

BEFORE_OFF = {"id": 0, "output": False, "source": "init"}
BEFORE_ON  = {"id": 0, "output": True,  "source": "init"}
PRESS_OFF  = {"id": 0, "output": False, "source": "button"}
PRESS_ON   = {"id": 0, "output": True,  "source": "button"}


def test_a_poll_that_crossed_a_turn_on_does_not_hide_the_next_switch_off(rig):
    dev = Dev(on=False)
    _command_during(rig, dev, "TurnOn", _frames(rig, Dev(on=False), BEFORE_OFF))
    assert dev.states["onOffState"] is True and rig.p._relay_changes[dev.id][0] is True
    _apply(rig, dev, PRESS_OFF)                                          # at the plug, later
    assert rig.fired == [BY_BUTTON]


def test_a_frame_that_crossed_a_turn_off_does_not_hide_the_next_switch_on(rig):
    dev = Dev(on=True)
    _command_during(rig, dev, "TurnOff", _frames(rig, Dev(on=True), BEFORE_ON))
    assert dev.states["onOffState"] is False and rig.p._relay_changes[dev.id][0] is False
    _apply(rig, dev, PRESS_ON)
    assert rig.fired == [BY_BUTTON]


def test_a_poll_that_crossed_on_for_seconds_does_not_hide_the_timers_switch_off(rig):
    dev = Dev(on=False)
    _on_for_seconds_during(rig, dev, _frames(rig, Dev(on=False), BEFORE_OFF))
    assert dev.states["onOffState"] is True
    _apply(rig, dev, TIMER_OFF)                                          # two seconds later
    assert rig.fired == [BY_TIMER]


def test_indigos_own_turn_on_seen_late_through_an_old_copy_is_not_another_app(rig):
    """A poll crossed the Turn On. Then the on itself is applied through a
    copy read before the reply was written, on firmware that does not echo
    the tag: it is Indigo's own command, already recorded, not news."""
    dev = Dev(on=False)
    _command_during(rig, dev, "TurnOn", _frames(rig, Dev(on=False), BEFORE_OFF))
    _apply(rig, Dev(on=False), {"id": 0, "output": True, "source": "HTTP_in"})
    assert rig.fired == []


def test_an_old_reading_after_the_commands_own_frame_does_not_hide_the_next_change(rig):
    """The link reports Indigo's own on, and then a poll read before the
    command writes off through a copy that shows off. That is not a change
    after the command, so the reply is recorded over it."""
    dev = Dev(on=False)

    def during():
        _apply(rig, dev, OWN_ON)
        _apply(rig, Dev(on=False), BEFORE_OFF)
    _command_during(rig, dev, "TurnOn", during)
    assert rig.p._relay_changes[dev.id][0] is True
    _apply(rig, dev, PRESS_OFF)
    assert rig.fired == [BY_BUTTON]


def test_a_change_from_before_the_command_does_not_stop_the_reply_being_recorded(rig):
    """Someone switches it off; Indigo then turns it on, and a poll that read
    off crosses the command. The switch-off was before the command, however
    lately the memo was touched, so the reply is recorded."""
    dev = Dev(on=True)
    _apply(rig, dev, PRESS_OFF)
    _command_during(rig, dev, "TurnOn", _frames(rig, Dev(on=False), BEFORE_OFF))
    assert rig.p._relay_changes[dev.id][0] is True
    _apply(rig, dev, PRESS_OFF)
    assert rig.fired == [BY_BUTTON, BY_BUTTON]


def test_a_change_recorded_at_the_instant_a_command_is_sent_does_not_stop_its_reply(rig):
    """The guard is "after", not "at or after": a change recorded on the same
    clock reading as the send was recorded before it. (No trigger can tell
    the two apart, because a command stamped at or after the memo's time
    makes the next change news either way, so the memo itself is read.)"""
    from command_wire import Clock
    rig.monkeypatch.setattr(rig.mod, "time", Clock())                    # a clock that stands still
    dev = Dev(on=True)
    _apply(rig, dev, PRESS_OFF)                                          # recorded at this reading
    _command_during(rig, dev, "TurnOn", lambda: None)                    # sent at the same one
    assert rig.p._relay_changes[dev.id][0] is True
