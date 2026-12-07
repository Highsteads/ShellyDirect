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


@pytest.mark.parametrize("odd", [lambda: RuntimeError("boom"),
                                 lambda: requests.exceptions.ConnectionError("x"),
                                 lambda: requests.exceptions.Timeout("x"),
                                 ssl_error],
                         ids=["RuntimeError", "bare-ConnectionError", "bare-Timeout",
                              "SSLError"])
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
