#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_command_retry.py
# Description: A command is sent a second time only when the first provably
#              never reached the Shelly. A read timeout, or a reset after the
#              request went out, means the Shelly may already have obeyed, and
#              a relay that switches itself back (a door or gate pulse, On For
#              Seconds) would act twice if the command went again. These tests
#              drive the real Plugin methods with requests.get replaced by a
#              recorder, and assert on the requests actually sent.
# Author:      CliveS & Claude Fable 5.2
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import errno
import http.client
import socket
import struct
import threading
import time
import types

import pytest
import requests
import urllib3

from command_wire import (
    IP, OFF, OK, ON, Dev, Resp, bare_refused, broken_pipe, build_rig,
    closed_without_reply, connect_timeout, host_down, levels, name_not_resolved,
    network_unreachable, no_route, read_timeout, refused, reset_after_send,
    ssl_error, unreachable_after_connect)


@pytest.fixture
def rig(plugin_mod, monkeypatch):
    return build_rig(plugin_mod, monkeypatch)


NEVER_SENT = [connect_timeout, refused, no_route, host_down, network_unreachable,
              name_not_resolved, bare_refused]

MAYBE_DELIVERED = [read_timeout, reset_after_send, closed_without_reply,
                   unreachable_after_connect, broken_pipe, ssl_error,
                   lambda: requests.exceptions.ConnectionError("x"),
                   lambda: requests.exceptions.Timeout("x"),
                   lambda: requests.exceptions.ChunkedEncodingError("x"),
                   lambda: requests.exceptions.HTTPError("500 error"),
                   lambda: RuntimeError("boom"),
                   lambda: OSError("no errno at all"),
                   lambda: ValueError("x")]


# ── the pure decision ────────────────────────────────────────────────────────

@pytest.mark.parametrize("build", NEVER_SENT, ids=lambda f: f.__name__)
def test_a_request_that_never_connected_counts_as_never_sent(plugin_mod, build):
    assert plugin_mod.request_never_sent(build()) is True


@pytest.mark.parametrize("build", MAYBE_DELIVERED,
                         ids=lambda f: getattr(f, "__name__", "plain"))
def test_anything_else_may_have_been_delivered(plugin_mod, build):
    assert plugin_mod.request_never_sent(build()) is False


def test_the_message_text_alone_decides_nothing(plugin_mod):
    """A string that only talks about a refused connection is not evidence."""
    for text in ("Connection refused", "[Errno 61] Connection refused",
                 "NewConnectionError: Failed to establish a new connection",
                 "ConnectTimeoutError"):
        assert plugin_mod.request_never_sent(
            requests.exceptions.ConnectionError(text)) is False
        assert plugin_mod.request_never_sent(Exception(text)) is False


def test_a_read_timeout_raised_while_a_refusal_is_handled_is_not_never_sent(plugin_mod):
    """Python chains an exception raised inside an `except` block to the one
    being handled. The earlier refusal must not vouch for the later request."""
    try:
        try:
            raise refused()
        except Exception:
            raise read_timeout()
    except Exception as exc:
        chained = exc
    assert plugin_mod.request_never_sent(chained) is False


# requests reaches the socket's error through args, .reason, __cause__ and
# __context__, usually by more than one of them at once. Each link is tested
# by itself here, so that dropping any one of them from the walk is noticed.

def _linked(kind, inner):
    """A neutral exception whose ONLY connection to `inner` is `kind`."""
    if kind == "args":
        return requests.exceptions.ConnectionError(inner)
    if kind == "reason":
        outer = Exception("wrapper")
        outer.reason = inner
        return outer
    if kind == "cause":
        outer = Exception("wrapper")
        outer.__cause__ = inner
        return outer
    outer = Exception("wrapper")
    outer.__context__ = inner
    return outer


LINKS = ["args", "reason", "cause", "context"]


@pytest.mark.parametrize("kind", LINKS)
def test_a_refusal_is_found_through_each_link_by_itself(plugin_mod, kind):
    inner = ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
    assert plugin_mod.request_never_sent(_linked(kind, inner)) is True


@pytest.mark.parametrize("kind", LINKS)
def test_a_sign_the_connection_was_made_is_found_through_each_link(plugin_mod, kind):
    """A refusal on one side, "Connection aborted" reachable only by `kind` on
    the other: the request may have gone out, so it is not never-sent."""
    aborted = urllib3.exceptions.ProtocolError("Connection aborted.")
    outer = _linked(kind, aborted)
    refusal = ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
    if kind == "args":
        outer.__cause__ = refusal
    else:
        outer.args = (refusal,)
    assert plugin_mod.request_never_sent(outer) is False


@pytest.mark.parametrize("code", ["EHOSTUNREACH", "EHOSTDOWN", "ENETUNREACH"])
def test_a_bare_socket_error_that_only_connecting_gives_is_never_sent(plugin_mod, code):
    """No urllib3 wrapper at all: the errno itself is the evidence."""
    err = OSError(getattr(errno, code), code)
    assert plugin_mod.request_never_sent(err) is True
    assert plugin_mod.request_never_sent(requests.exceptions.ConnectionError(err)) is True


@pytest.mark.parametrize("code", ["ETIMEDOUT", "ECONNRESET", "EPIPE", "ECONNABORTED",
                                  "ENOENT", "EACCES"])
def test_any_other_socket_error_is_not_proof(plugin_mod, code):
    err = OSError(getattr(errno, code), code)
    assert plugin_mod.request_never_sent(err) is False
    assert plugin_mod.request_never_sent(requests.exceptions.ConnectionError(err)) is False


def test_a_chain_too_long_to_read_in_full_proves_nothing(plugin_mod):
    """The refusal is in plain sight, but the chain goes on past what the
    walk will read, and what lies beyond could be a sign the connection was
    made (here it is). Not seen in full means not proven."""
    tail = urllib3.exceptions.ProtocolError("Connection aborted.")
    for n in range(80):
        link = RuntimeError(f"link {n}")
        link.__context__ = tail
        tail = link
    outer = requests.exceptions.ConnectionError(
        ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"))
    outer.__context__ = tail
    assert plugin_mod.request_never_sent(outer) is False


def test_a_chain_that_loops_back_on_itself_ends(plugin_mod):
    a, b = RuntimeError("a"), RuntimeError("b")
    a.__context__, b.__context__ = b, a
    assert plugin_mod.request_never_sent(a) is False


@pytest.mark.parametrize("junk", [None, "Connection refused", 61, object()])
def test_something_that_is_not_an_exception_is_not_never_sent(plugin_mod, junk):
    assert plugin_mod.request_never_sent(junk) is False


# ── the same decision on exceptions requests really raised (loopback only) ───

def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _one_shot_server(after_request):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        try:
            conn, _ = srv.accept()
            conn.recv(4096)
            after_request(conn)
        except OSError:
            pass
        finally:
            srv.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv.getsockname()[1]


def _real_failure(port, timeout=2.0):
    session = requests.Session()
    session.trust_env = False                        # no proxy from the environment
    with pytest.raises(Exception) as caught:
        session.get(f"http://127.0.0.1:{port}/rpc/Switch.Set", timeout=timeout)
    session.close()
    return caught.value


def test_real_refused_connection_is_never_sent(plugin_mod):
    exc = _real_failure(_free_port())
    assert isinstance(exc, requests.exceptions.ConnectionError)
    assert plugin_mod.request_never_sent(exc) is True


def test_real_read_timeout_may_have_been_delivered(plugin_mod):
    def hold(conn):
        time.sleep(1.0)
        conn.close()
    exc = _real_failure(_one_shot_server(hold), timeout=(2.0, 0.3))
    assert isinstance(exc, requests.exceptions.ReadTimeout)
    assert plugin_mod.request_never_sent(exc) is False


def test_real_reset_after_the_request_may_have_been_delivered(plugin_mod):
    def reset(conn):
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        conn.close()
    exc = _real_failure(_one_shot_server(reset))
    assert isinstance(exc, requests.exceptions.ConnectionError)
    assert plugin_mod.request_never_sent(exc) is False


def test_real_close_without_a_reply_may_have_been_delivered(plugin_mod):
    exc = _real_failure(_one_shot_server(lambda conn: conn.close()))
    assert isinstance(exc, requests.exceptions.ConnectionError)
    assert plugin_mod.request_never_sent(exc) is False


def _turn(rig, dev, action=4):
    rig.mod.Plugin.actionControlDevice(
        rig.p, types.SimpleNamespace(deviceAction=action), dev)


# ── a lost reply: never sent again, read back once, said once ────────────────

def test_a_read_timeout_is_never_followed_by_a_second_switch_set(rig):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [ON]})
    _turn(rig, Dev())
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]


def test_lost_reply_and_the_shelly_shows_the_change_counts_as_sent(rig):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [ON]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent("Switch.Set") == ["Switch.Set"]
    assert dev.written == {"onOffState": True}
    assert ("DEBUG", f'sent "{dev.name}" on') in rig.p.logger.lines
    assert levels(rig, "WARNING") == [] and levels(rig, "ERROR") == []
    told = levels(rig, "INFO")
    assert len(told) == 1
    assert dev.name in told[0]
    assert "no reply came back to the on command" in told[0]
    assert told[0].isascii()
    assert "nothing was sent again" in told[0].lower()


def test_the_read_back_asks_for_the_right_switch_with_the_normal_timeout(rig):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [ON]},
                    takes={"Switch.Set": 3})
    _turn(rig, Dev(props={"channel_id": "2"}))
    read = wire.calls[1]
    assert read["url"] == f"http://{IP}/rpc/Switch.GetStatus"
    assert read["params"] == {"id": 2}
    assert read["timeout"] == 3
    assert rig.clock.slept == []                     # no sleep before the read


@pytest.mark.parametrize("read_back", [
    OFF, read_timeout, refused, Resp(status=500), Resp({"id": 0}),
    Resp({"output": "true"}), Resp({"output": 1}), Resp({"output": None}),
    Resp({"id": 0, "output": True}, status=401),
    Resp(ValueError("not json")), Resp([])],
    ids=["other-value", "read-times-out", "read-refused", "http-500",
         "no-output", "output-is-text", "output-is-a-number", "output-is-null",
         "http-401-with-a-body", "not-json", "not-a-dict"])
def test_lost_reply_that_cannot_be_confirmed_fails_with_one_warning(rig, read_back):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [read_back]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]   # read once, not retried
    assert dev.written == {}                                   # not shown as done
    assert not any(m.startswith("sent ") for _l, m in rig.p.logger.lines)
    warned = levels(rig, "WARNING")
    assert len(warned) == 1, rig.log
    assert dev.name in warned[0]
    assert "no reply came back to the on command" in warned[0]
    assert "not sent again" in warned[0].lower()
    assert "switches itself back" in warned[0]
    assert "may or may not have" in warned[0]
    assert warned[0].isascii()
    # one clear line: nothing generic contradicts it
    assert levels(rig, "ERROR") == [], rig.log
    assert not any("Timed out" in m or "No route" in m or "failed to send" in m
                   for _l, m in rig.log)


def test_turn_off_with_a_lost_reply_is_confirmed_by_reading_off(rig):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [OFF]})
    dev = Dev(on=True)
    _turn(rig, dev, action=5)
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert wire.calls[0]["params"]["on"] == "false"
    assert dev.written == {"onOffState": False}
    assert levels(rig, "WARNING") == [] and levels(rig, "ERROR") == []


def test_turn_off_with_a_lost_reply_unconfirmed_is_one_warning(rig):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [ON]})
    dev = Dev(on=True)
    _turn(rig, dev, action=5)
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert dev.written == {}
    warned = levels(rig, "WARNING")
    assert len(warned) == 1
    assert "no reply came back to the off command" in warned[0]
    assert "shows it is on" in warned[0]
    assert levels(rig, "ERROR") == [], rig.log


def test_toggle_with_a_lost_reply_is_sent_once_and_fails_quietly(rig):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [OFF]})
    dev = Dev(on=False)
    _turn(rig, dev, action=6)                        # toggle -> on, Shelly reads off
    assert wire.sent("Switch.Set") == ["Switch.Set"]
    assert dev.written == {}
    assert len(levels(rig, "WARNING")) == 1 and levels(rig, "ERROR") == []


@pytest.mark.parametrize("lost", [reset_after_send, closed_without_reply,
                                  unreachable_after_connect, broken_pipe],
                         ids=lambda f: f.__name__)
def test_a_connection_lost_after_the_request_went_out_is_not_sent_again(rig, lost):
    wire = rig.wire({"Switch.Set": [lost], "Switch.GetStatus": [ON]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent("Switch.Set") == ["Switch.Set"]
    assert dev.written == {"onOffState": True}       # the read-back confirmed it


# A fault in the plugin itself (RuntimeError) used to be in this list. It is
# not a lost reply: nothing went out, so it is a plain failure with no
# read-back (test_a_fault_that_sent_nothing_is_a_plain_failure, below).
@pytest.mark.parametrize("odd", [lambda: requests.exceptions.ConnectionError("x"),
                                 lambda: requests.exceptions.Timeout("x"),
                                 ssl_error],
                         ids=["bare-ConnectionError", "bare-Timeout", "SSLError"])
def test_an_unrecognised_failure_is_not_sent_again(rig, odd):
    wire = rig.wire({"Switch.Set": [odd], "Switch.GetStatus": [OFF]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent("Switch.Set") == ["Switch.Set"]
    assert dev.written == {}
    assert len(levels(rig, "WARNING")) == 1


def test_an_error_answer_from_the_shelly_is_a_plain_failure(rig):
    """The Shelly replied, so nothing is in doubt: no resend, no read-back."""
    wire = rig.wire({"Switch.Set": [Resp({"code": -103}, status=500)]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set"]
    assert dev.written == {}
    assert levels(rig, "WARNING") == []
    assert any("Command failed" in m for m in levels(rig, "ERROR"))
    assert f'failed to send on to "{dev.name}"' in levels(rig, "ERROR")


# ── never sent: the one retry survives ───────────────────────────────────────

@pytest.mark.parametrize("never", [connect_timeout, refused, no_route, host_down,
                                   network_unreachable, name_not_resolved],
                         ids=lambda f: f.__name__)
def test_a_command_that_never_connected_is_sent_once_more(rig, never):
    wire = rig.wire({"Switch.Set": [never, OK]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.Set"]          # and no read-back
    assert wire.calls[0]["url"] == wire.calls[1]["url"]
    assert wire.calls[0]["params"] == wire.calls[1]["params"]
    assert rig.clock.slept == [rig.mod.Plugin.COMMAND_RETRY_DELAY]
    assert dev.written == {"onOffState": True}
    assert levels(rig, "WARNING") == [] and levels(rig, "ERROR") == []
    assert levels(rig, "INFO") == []


@pytest.mark.parametrize("never, line", [(refused, "No route to"),
                                         (connect_timeout, "No route to")],
                         ids=["refused", "connect-timeout"])
def test_never_connected_twice_fails_with_the_usual_lines_and_no_read_back(
        rig, never, line):
    wire = rig.wire({"Switch.Set": [never]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.Set"]
    assert dev.written == {}
    errors = levels(rig, "ERROR")
    assert len(errors) == 2
    assert line in errors[0] and IP in errors[0]
    assert errors[1] == f'failed to send on to "{dev.name}"'
    assert levels(rig, "WARNING") == []


def test_never_connected_then_a_lost_reply_stops_there(rig):
    """The second send may have been delivered: it is not sent a third time,
    and the refusal of the first attempt does not make it look unsent."""
    wire = rig.wire({"Switch.Set": [refused, read_timeout],
                     "Switch.GetStatus": [ON]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.Set", "Switch.GetStatus"]
    assert dev.written == {"onOffState": True}
    assert levels(rig, "ERROR") == [] and levels(rig, "WARNING") == []


def test_never_connected_then_a_lost_reply_unconfirmed_warns_once(rig):
    wire = rig.wire({"Switch.Set": [refused, read_timeout],
                     "Switch.GetStatus": [OFF]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.Set", "Switch.GetStatus"]
    assert dev.written == {}
    assert len(levels(rig, "WARNING")) == 1 and levels(rig, "ERROR") == []


# ── the callback thread is held no longer than before ────────────────────────

def test_a_lost_reply_costs_one_timeout_and_one_read_back(rig):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [read_timeout]},
                    takes={"Switch.Set": 3, "Switch.GetStatus": 3})
    start = rig.clock.now
    _turn(rig, Dev())
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert rig.clock.now - start == 6                # under 2 x timeout + 1
    assert rig.clock.slept == []


def test_the_read_back_is_skipped_when_the_two_attempts_used_the_time(rig):
    """Connect timeout, the 1 s wait, then a read timeout is already the old
    worst case of 2 x timeout + 1 s. A read-back on top would hold Indigo's
    callback thread longer than before, so it is not made."""
    wire = rig.wire({"Switch.Set": [connect_timeout, read_timeout],
                     "Switch.GetStatus": [ON]},
                    takes={"Switch.Set": 3})
    dev = Dev()
    start = rig.clock.now
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.Set"]
    assert rig.clock.now - start == 7
    assert dev.written == {}
    warned = levels(rig, "WARNING")
    assert len(warned) == 1 and "not sent again" in warned[0].lower()
    assert levels(rig, "ERROR") == []


def test_the_read_back_is_cut_to_the_time_that_is_left(rig):
    """A refusal after half a second, the wait, then a read timeout leaves
    2.5 s of the old worst case, so the read-back is given 2.5 s, not 3."""
    wire = rig.wire({"Switch.Set": [refused, read_timeout],
                     "Switch.GetStatus": [ON]},
                    takes={"Switch.Set": [0.5, 3]})
    start = rig.clock.now
    _turn(rig, Dev())
    assert wire.sent() == ["Switch.Set", "Switch.Set", "Switch.GetStatus"]
    assert wire.calls[2]["timeout"] == 2.5           # 7 s allowed, 4.5 s used
    assert rig.clock.now - start <= 7


# ── the other commands: no resend, the caller reports failure as before ──────

def test_light_set_with_a_lost_reply_is_sent_once_and_reports_failure(rig):
    wire = rig.wire({"Light.Set": [read_timeout]})
    dev = Dev(type_id="shellyDimmer", name="Hall Dimmer")
    rig.mod.Plugin.actionControlDimmer(
        rig.p, types.SimpleNamespace(deviceAction=7, actionValue=40), dev)
    assert wire.sent() == ["Light.Set"]              # once, and no read-back
    assert dev.written == {}
    errors = levels(rig, "ERROR")
    assert len(errors) == 1 and "Light.Set failed" in errors[0]
    assert rig.clock.slept == []


def test_light_on_through_the_standard_action_is_sent_once(rig):
    wire = rig.wire({"Light.Set": [reset_after_send]})
    dev = Dev(type_id="shellyDimmer", name="Hall Dimmer")
    _turn(rig, dev)
    assert wire.sent() == ["Light.Set"]
    assert dev.written == {}
    assert f'failed to send on to "{dev.name}"' in levels(rig, "ERROR")


def test_light_set_that_never_connected_is_still_sent_once_more(rig):
    wire = rig.wire({"Light.Set": [refused, OK]})
    dev = Dev(type_id="shellyDimmer", name="Hall Dimmer")
    rig.mod.Plugin.actionControlDimmer(
        rig.p, types.SimpleNamespace(deviceAction=7, actionValue=40), dev)
    assert wire.sent() == ["Light.Set", "Light.Set"]
    assert dev.written == {"brightnessLevel": 40, "onOffState": True}


@pytest.mark.parametrize("lost", [read_timeout, reset_after_send],
                         ids=lambda f: f.__name__)
def test_cover_command_with_a_lost_reply_is_sent_once_and_reports_failure(
        rig, monkeypatch, lost):
    wire = rig.wire({"Cover.Open": [lost]})
    dev = Dev(type_id="shellyCover", name="Study Blind")
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.mod.Plugin.actionCoverOpen(rig.p, types.SimpleNamespace(deviceId=dev.id))
    assert wire.sent() == ["Cover.Open"]
    errors = levels(rig, "ERROR")
    assert len(errors) == 1 and "Cover.Open failed" in errors[0]
    assert not any("Cover.Open" in m for m in levels(rig, "INFO"))


def test_cover_position_with_a_lost_reply_is_sent_once(rig, monkeypatch):
    wire = rig.wire({"Cover.GoToPosition": [read_timeout]})
    dev = Dev(type_id="shellyCover", name="Study Blind")
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.mod.Plugin.actionCoverGoToPosition(
        rig.p, types.SimpleNamespace(deviceId=dev.id, props={"position": "40"}))
    assert wire.sent() == ["Cover.GoToPosition"]
    assert dev.written == {}
    assert len(levels(rig, "ERROR")) == 1


def test_led_config_with_a_lost_reply_is_sent_once(rig):
    wire = rig.wire({"PLUGUK_UI.SetConfig": [read_timeout]})
    with pytest.raises(requests.exceptions.ReadTimeout):
        rig.p._led_set(IP, "pluguk_ui", {"mode": "switch"})
    assert wire.sent() == ["PLUGUK_UI.SetConfig"]


# ── _rcommand itself ─────────────────────────────────────────────────────────

def test_rcommand_hands_the_first_error_to_the_caller_when_it_may_have_arrived(rig):
    first = read_timeout()
    wire = rig.wire({"Switch.Set": [first, OK]})
    with pytest.raises(requests.exceptions.ReadTimeout) as caught:
        rig.p._rcommand(f"http://{IP}/rpc/Switch.Set", params={"id": 0, "on": "true"})
    assert caught.value is first
    assert wire.sent() == ["Switch.Set"]


def test_rcommand_retry_error_does_not_carry_the_first_attempt(rig, plugin_mod):
    """The second attempt is made outside the `except` block, so its error is
    judged by itself and not by the refusal that came before it."""
    rig.wire({"Switch.Set": [refused, read_timeout]})
    with pytest.raises(requests.exceptions.ReadTimeout) as caught:
        rig.p._rcommand(f"http://{IP}/rpc/Switch.Set", params={"id": 0, "on": "true"})
    seen, todo = [], [caught.value]
    while todo:
        err = todo.pop()
        if err is None or any(err is s for s in seen):
            continue
        seen.append(err)
        todo += [err.__cause__, err.__context__]
        todo += [a for a in err.args if isinstance(a, BaseException)]
    assert not any(isinstance(e, urllib3.exceptions.NewConnectionError) for e in seen)
    assert plugin_mod.request_never_sent(caught.value) is False


# ── a device that already reads offline: one try, not two ────────────────────
#
# Every callback Indigo makes into the plugin shares one thread. A plug that is
# off at the wall used to hold it for timeout + 1 s + timeout (7 s at the
# default 3 s). It now costs one timeout: the command is still sent, once.

def _offline(**kw):
    dev = Dev(**kw)
    dev.states["deviceOnline"] = False
    return dev


@pytest.mark.parametrize("never", [connect_timeout, refused, no_route, host_down],
                         ids=lambda f: f.__name__)
def test_a_device_that_reads_offline_is_sent_the_command_once(rig, never):
    wire = rig.wire({"Switch.Set": [never, OK]}, takes={"Switch.Set": 3})
    dev = _offline()
    start = rig.clock.now
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set"]              # sent, and not sent again
    assert wire.calls[0]["timeout"] == 3              # at the full timeout
    assert rig.clock.slept == []                      # no wait for a second try
    assert rig.clock.now - start == 3                 # one timeout, where it was 7 s
    assert dev.written == {}
    errors = levels(rig, "ERROR")
    assert len(errors) == 2 and IP in errors[0]
    assert errors[1] == f'failed to send on to "{dev.name}"'
    assert levels(rig, "WARNING") == []


def test_a_device_that_reads_online_still_gets_the_second_try(rig):
    wire = rig.wire({"Switch.Set": [connect_timeout, OK]}, takes={"Switch.Set": 3})
    dev = Dev()
    dev.states["deviceOnline"] = True
    start = rig.clock.now
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.Set"]
    assert rig.clock.now - start == 7                 # 3 s + 1 s + 3 s, as before
    assert dev.written == {"onOffState": True}


@pytest.mark.parametrize("state", [None, "", "unknown"], ids=repr)
def test_an_online_state_that_cannot_be_read_is_not_offline(rig, state):
    """Only a state that reads False drops the second try."""
    wire = rig.wire({"Switch.Set": [refused, OK]})
    dev = Dev()
    dev.states["deviceOnline"] = state
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.Set"]


@pytest.mark.parametrize("state, offline", [
    (False, True), ("false", True), ("False", True), (0, True),
    (True, False), ("true", False), (None, False), ("", False)])
def test_reads_offline_only_for_a_state_that_reads_false(plugin_mod, state, offline):
    dev = Dev()
    dev.states["deviceOnline"] = state
    assert plugin_mod.reads_offline(dev) is offline
    assert plugin_mod.once_if_offline(dev) == ({"retry": False} if offline else {})


def test_a_device_with_no_online_state_or_no_states_is_not_offline(plugin_mod):
    assert plugin_mod.reads_offline(Dev()) is False              # no such state
    assert plugin_mod.reads_offline(types.SimpleNamespace()) is False
    assert plugin_mod.reads_offline(types.SimpleNamespace(states=None)) is False


def test_a_plug_just_switched_on_at_the_wall_is_reached_on_the_one_try(rig):
    """It still reads offline until its next poll, and must answer the command."""
    wire = rig.wire({"Switch.Set": [OK]})
    dev = _offline()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set"]
    assert wire.calls[0]["timeout"] == 3
    assert dev.written == {"onOffState": True}
    assert rig.log == []


def test_offline_and_a_lost_reply_is_still_read_back_and_never_sent_again(rig):
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [OFF]},
                    takes={"Switch.Set": 3, "Switch.GetStatus": 3})
    dev = _offline()
    start = rig.clock.now
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert rig.clock.now - start == 6                 # as for an online device
    assert dev.written == {}
    assert len(levels(rig, "WARNING")) == 1 and levels(rig, "ERROR") == []


def test_turn_off_and_toggle_to_an_offline_device_are_sent_once(rig):
    for action, on in ((5, True), (6, False)):
        wire = rig.wire({"Switch.Set": [refused]})
        _turn(rig, _offline(on=on), action=action)
        assert wire.sent() == ["Switch.Set"]
    assert rig.clock.slept == []


def test_on_for_seconds_to_an_offline_device_is_sent_once(rig, monkeypatch):
    wire = rig.wire({"Switch.Set": [connect_timeout, OK]})
    dev = _offline()
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.mod.Plugin.actionOnForSeconds(
        rig.p, types.SimpleNamespace(deviceId=dev.id, props={"seconds": "1"}))
    assert wire.sent() == ["Switch.Set"]
    assert wire.calls[0]["params"]["toggle_after"] == 1
    assert rig.clock.slept == [] and dev.written == {}


def test_a_light_that_reads_offline_is_sent_the_command_once(rig):
    wire = rig.wire({"Light.Set": [refused]})
    dev = _offline(type_id="shellyDimmer", name="Hall Dimmer")
    rig.mod.Plugin.actionControlDimmer(
        rig.p, types.SimpleNamespace(deviceAction=7, actionValue=40), dev)
    assert wire.sent() == ["Light.Set"]
    assert rig.clock.slept == [] and dev.written == {}
    _turn(rig, dev)                                   # the standard Turn On as well
    assert wire.sent() == ["Light.Set", "Light.Set"]  # one more, not two
    assert rig.clock.slept == []


def test_cover_commands_to_an_offline_cover_are_sent_once(rig, monkeypatch):
    dev = _offline(type_id="shellyCover", name="Study Blind")
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    wire = rig.wire({"Cover.Open": [refused], "Cover.GoToPosition": [refused]})
    rig.mod.Plugin.actionCoverOpen(rig.p, types.SimpleNamespace(deviceId=dev.id))
    rig.mod.Plugin.actionCoverGoToPosition(
        rig.p, types.SimpleNamespace(deviceId=dev.id, props={"position": "40"}))
    rig.mod.Plugin.actionCoverSetTilt(
        rig.p, types.SimpleNamespace(deviceId=dev.id, props={"tilt": "20"}))
    assert wire.sent() == ["Cover.Open", "Cover.GoToPosition", "Cover.GoToPosition"]
    assert rig.clock.slept == [] and dev.written == {}


def test_brightness_and_colour_actions_to_an_offline_light_are_sent_once(rig, monkeypatch):
    dev = _offline(type_id="shellyRGBW", name="Shelf Strip")
    monkeypatch.setattr(rig.mod.indigo, "devices", {dev.id: dev})
    rig.p._rgbw_set_component = lambda d, ip: "RGBW"
    rig.p._rgbw_component     = lambda d, ip: "rgbw"
    wire = rig.wire({"RGBW.Set": [refused]})
    rig.mod.Plugin.actionSetBrightness(
        rig.p, types.SimpleNamespace(deviceId=dev.id, props={"brightness": "40"}))
    rig.mod.Plugin.actionSetColor(
        rig.p, types.SimpleNamespace(deviceId=dev.id, props={}))
    assert wire.sent() == ["RGBW.Set", "RGBW.Set"]
    assert rig.clock.slept == [] and dev.written == {}


def test_rcommand_told_not_to_retry_hands_back_the_first_error(rig):
    first = refused()
    wire = rig.wire({"Switch.Set": [first, OK]})
    with pytest.raises(requests.exceptions.ConnectionError) as caught:
        rig.p._rcommand(f"http://{IP}/rpc/Switch.Set", params={"id": 0}, retry=False)
    assert caught.value is first
    assert wire.sent() == ["Switch.Set"] and rig.clock.slept == []


# ── what the line after a lost reply may claim ───────────────────────────────

@pytest.mark.parametrize("action, was_on, read", [(4, True, ON), (4, False, ON),
                                                  (5, False, OFF), (5, True, OFF)],
                         ids=["on-already-on", "on-was-off", "off-already-off",
                              "off-was-on"])
def test_the_line_says_what_the_read_shows_and_no_more(rig, action, was_on, read):
    """The relay may have been that way already, so "the command arrived" is
    more than one read can show. The outcome is what was asked for."""
    wire = rig.wire({"Switch.Set": [read_timeout], "Switch.GetStatus": [read]})
    dev = Dev(on=was_on)
    _turn(rig, dev, action=action)
    word = "on" if action == 4 else "off"
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert dev.written == {"onOffState": action == 4}         # still counts as done
    told = levels(rig, "INFO")
    assert len(told) == 1 and levels(rig, "WARNING") == [] and levels(rig, "ERROR") == []
    assert "arrived" not in told[0]
    assert f"the Shelly reads {word}" in told[0]
    assert "nothing was sent again" in told[0].lower()
    assert told[0].isascii()


# ── a failure that sent nothing is not a lost reply ──────────────────────────

@pytest.mark.parametrize("fault", [
    lambda: RuntimeError("boom"),
    lambda: TypeError("bad argument"),
    lambda: requests.exceptions.InvalidURL("Invalid URL 'http://[bad/rpc'"),
    lambda: requests.exceptions.MissingSchema("No scheme supplied"),
    lambda: requests.exceptions.InvalidSchema("No connection adapters were found"),
    lambda: requests.exceptions.URLRequired("A valid URL is required")],
    ids=["RuntimeError", "TypeError", "InvalidURL", "MissingSchema", "InvalidSchema",
         "URLRequired"])
def test_a_fault_that_sent_nothing_is_a_plain_failure(rig, fault):
    wire = rig.wire({"Switch.Set": [fault], "Switch.GetStatus": [ON]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set"]              # once, and no read-back
    assert rig.clock.slept == []
    assert dev.written == {}
    assert levels(rig, "WARNING") == [] and levels(rig, "INFO") == []
    errors = levels(rig, "ERROR")
    assert len(errors) == 2
    assert errors[0].startswith(f"[{dev.name}] Command failed:")
    assert errors[1] == f'failed to send on to "{dev.name}"'
    assert not any("no reply came back" in m for _l, m in rig.log)


@pytest.mark.parametrize("lost", [
    read_timeout, reset_after_send, closed_without_reply, ssl_error,
    lambda: requests.exceptions.ChunkedEncodingError("cut short"),
    lambda: requests.exceptions.InvalidHeader("bad Retry-After in the reply"),
    lambda: OSError(errno.ECONNRESET, "Connection reset by peer"),
    lambda: urllib3.exceptions.ProtocolError("Connection aborted."),
    lambda: http.client.BadStatusLine("garbage")],
    ids=["read_timeout", "reset", "closed", "ssl", "chunked", "InvalidHeader",
         "bare-OSError", "bare-urllib3", "bare-http.client"])
def test_a_network_failure_still_gets_the_read_back(rig, lost):
    wire = rig.wire({"Switch.Set": [lost], "Switch.GetStatus": [OFF]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.GetStatus"]
    assert len(levels(rig, "WARNING")) == 1 and levels(rig, "ERROR") == []


@pytest.mark.parametrize("build, expected", [
    (lambda: RuntimeError("boom"), False),
    (lambda: ValueError("x"), False),
    (lambda: requests.exceptions.InvalidURL("x"), False),
    (lambda: requests.exceptions.InvalidProxyURL("x"), False),
    (lambda: requests.exceptions.InvalidHeader("x"), True),
    (lambda: requests.exceptions.ConnectionError("x"), True),
    (lambda: OSError("x"), True),
    (read_timeout, True), (refused, True)])
def test_request_may_have_left(plugin_mod, build, expected):
    assert plugin_mod.request_may_have_left(build()) is expected


# ── each sign by itself (closes the gaps a mutation sweep of this file found) ─

AFTER_CONNECT = [
    lambda: requests.exceptions.ReadTimeout("read timed out"),
    lambda: urllib3.exceptions.ReadTimeoutError(None, "/rpc/Switch.Set", "read timed out"),
    lambda: urllib3.exceptions.ProtocolError("Connection aborted."),
    lambda: http.client.BadStatusLine("garbage"),
    lambda: ConnectionResetError("reset"),            # no errno: the type is the sign
    lambda: ConnectionAbortedError("aborted"),
    lambda: BrokenPipeError("broken pipe")]


@pytest.mark.parametrize("build", AFTER_CONNECT,
                         ids=["ReadTimeout", "ReadTimeoutError", "ProtocolError",
                              "HTTPException", "ConnectionResetError",
                              "ConnectionAbortedError", "BrokenPipeError"])
def test_each_sign_that_a_connection_was_made_outranks_a_refusal_by_itself(
        plugin_mod, build):
    """A refusal in plain sight, and one thing that is only ever raised once a
    connection exists: the request may have gone out."""
    outer = requests.exceptions.ConnectionError(
        ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"))
    outer.__context__ = build()
    assert plugin_mod.request_never_sent(outer) is False


def _never_connected_signs():
    signs = [
        ("ConnectTimeout", lambda: requests.exceptions.ConnectTimeout("timed out")),
        ("ConnectTimeoutError", lambda: urllib3.exceptions.ConnectTimeoutError(
            None, "Connection timed out. (connect timeout=3)")),
        # No socket error under it, and one whose errno is not on the list:
        # the type alone says no connection was made.
        ("NewConnectionError", lambda: urllib3.exceptions.NewConnectionError(
            None, "Failed to establish a new connection")),
        ("NewConnectionError-EADDRNOTAVAIL", lambda: _address_not_available()),
        ("gaierror", lambda: socket.gaierror(socket.EAI_NONAME, "not known")),
        ("ConnectionRefusedError", lambda: ConnectionRefusedError("refused"))]
    return signs


def _address_not_available():
    inner = OSError(errno.EADDRNOTAVAIL, "Can't assign requested address")
    err = urllib3.exceptions.NewConnectionError(
        None, f"Failed to establish a new connection: {inner}")
    err.__cause__ = inner
    return err


@pytest.mark.parametrize("build", [b for _n, b in _never_connected_signs()],
                         ids=[n for n, _b in _never_connected_signs()])
def test_each_sign_that_no_connection_was_made_is_enough_by_itself(plugin_mod, build):
    sign = build()
    assert plugin_mod.request_never_sent(sign) is True
    assert plugin_mod.request_never_sent(
        requests.exceptions.ConnectionError(sign)) is True


def test_every_type_that_means_no_connection_is_named_for_itself(plugin_mod):
    """urllib3 (1.26 to 2.5) makes NewConnectionError a kind of
    ConnectTimeoutError, and NameResolutionError a kind of NewConnectionError,
    so today one entry would catch all three and no exception can tell the
    entries apart. Each is still named for itself, so a urllib3 that parts
    them cannot quietly turn "never connected" into "may have been sent"."""
    named = plugin_mod._NEVER_CONNECTED_TYPES
    wanted = [requests.exceptions.ConnectTimeout, urllib3.exceptions.ConnectTimeoutError,
              urllib3.exceptions.NewConnectionError, socket.gaierror,
              ConnectionRefusedError]
    newer = getattr(urllib3.exceptions, "NameResolutionError", None)
    if newer is not None:
        wanted.append(newer)
    assert [t.__name__ for t in wanted if t not in named] == []
    assert len(named) == len(wanted)


class _Unreadable(Exception):
    """An exception that cannot be examined: reading it raises."""

    def __init__(self, raises):
        super().__init__("unreadable")
        self._raises = raises

    @property
    def reason(self):
        raise self._raises


@pytest.mark.parametrize("raises", [RuntimeError("no"), KeyError("no"), ValueError("no"),
                                    TypeError("no"), OSError("no"), LookupError("no")],
                         ids=lambda e: type(e).__name__)
def test_an_exception_that_cannot_be_examined_is_not_never_sent(plugin_mod, raises):
    """When in doubt the answer is "may have been delivered", whatever went
    wrong while looking."""
    assert plugin_mod.request_never_sent(_Unreadable(raises)) is False
    outer = requests.exceptions.ConnectionError(
        ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"))
    outer.__context__ = _Unreadable(raises)
    assert plugin_mod.request_never_sent(outer) is False


def test_a_command_whose_failure_cannot_be_examined_is_not_sent_again(rig):
    wire = rig.wire({"Switch.Set": [lambda: _Unreadable(RuntimeError("no")), OK]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set"]
    assert dev.written == {} and rig.clock.slept == []


# ── the least time worth giving the read-back ────────────────────────────────

def test_no_read_back_with_less_than_half_a_second_left(rig):
    """2.7 s to be refused, the 1 s wait and a 3 s read timeout leave 0.3 s of
    the old worst case: too little to be worth a read, so none is made."""
    wire = rig.wire({"Switch.Set": [refused, read_timeout], "Switch.GetStatus": [ON]},
                    takes={"Switch.Set": [2.7, 3]})
    dev = Dev()
    start = rig.clock.now
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.Set"]
    assert rig.clock.now - start < 7
    assert dev.written == {}
    assert len(levels(rig, "WARNING")) == 1 and levels(rig, "ERROR") == []


def test_a_read_back_is_made_with_exactly_half_a_second_left(rig):
    wire = rig.wire({"Switch.Set": [refused, read_timeout], "Switch.GetStatus": [ON]},
                    takes={"Switch.Set": [2.5, 3]})
    dev = Dev()
    _turn(rig, dev)
    assert wire.sent() == ["Switch.Set", "Switch.Set", "Switch.GetStatus"]
    assert wire.calls[2]["timeout"] == rig.mod.Plugin.COMMAND_READBACK_MIN == 0.5
    assert dev.written == {"onOffState": True}
