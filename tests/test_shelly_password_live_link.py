#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_shelly_password_live_link.py
# Description: v4.8.0, a Shelly's password. The live connection answers the
#              Shelly's own Digest challenge, so it stays on when a password is
#              set (it was switched off for every Shelly from 4.0.0 to 4.7.x),
#              and one Shelly can have a password of its own (the device's
#              Password field, or IndigoSecrets.SHELLY_DEVICE_PASSWORDS by MAC),
#              used for polling as well. A password goes only to a bound
#              address, a challenge naming another Shelly is not answered, and
#              a refused password stops the link until it changes or an hour
#              passes, said once.
#
#              Fixtures, and where they come from: the 401 reply and the "auth"
#              object follow Shelly's Authentication page
#              (shelly-api-docs.shelly.cloud/gen2/General/Authentication, read
#              10-12-2026): error code 401, the challenge as JSON text in the
#              message (auth_type, nonce, realm = the device id, algorithm),
#              and response = SHA256(ha1:nonce:nc:cnonce:auth:ha2) with
#              ha2 = SHA256("dummy_method:dummy_uri"). The fake Shelly below
#              checks the answer with its own copy of that sum. No Shelly here
#              has a password: built from the documents, not yet proven.
# Author:      CliveS & Claude Opus 5.5
# Date:        10-12-2026
# Version:     1.0

from __future__ import annotations

import hashlib
import json
import types
import xml.etree.ElementTree as ET

import pytest

IP       = "192.168.1.13"
STRANGER = "192.168.1.99"
MAC      = "AABBCC000001"
REALM    = "shellypluspluguk-aabbcc000001"
SRC      = REALM
FULL     = {"id": 1, "src": SRC, "result": {"switch:0": {"id": 0, "output": True}}}
NOTIFY   = {"src": SRC, "method": "NotifyStatus", "params": {"switch:0": {"apower": 3.0}}}


def _h(text):
    return hashlib.sha256(text.encode()).hexdigest()


def challenge_reply(req_id, realm=REALM, nonce="NONCE-1", stale=None, algorithm="SHA-256"):
    body = {"auth_type": "digest", "nonce": nonce, "realm": realm, "algorithm": algorithm}
    if stale is not None:
        body["stale"] = stale
    return {"id": req_id, "src": SRC, "dst": "indigo",
            "error": {"code": 401, "message": json.dumps(body)}}


class FakeShelly:
    """A websocket to a Shelly with a password: asks every request without
    an answer for one, checks the answer, replies with the status."""

    def __init__(self, link, password, realm=REALM, frames_after=(), stale_once=False):
        self.link, self.password, self.realm = link, password, realm
        self.sent, self.queue = [], []
        self.frames_after = list(frames_after)
        self.nonce = "NONCE-1"
        self.stale_once = stale_once

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def _good(self, auth):
        ha1 = _h(f"admin:{self.realm}:{self.password}")
        ha2 = _h("dummy_method:dummy_uri")
        want = _h(f"{ha1}:{auth['nonce']}:{auth['nc']}:{auth['cnonce']}:auth:{ha2}")
        return (auth["response"] == want and auth["realm"] == self.realm
                and auth["username"] == "admin" and auth["algorithm"] == "SHA-256"
                and auth["nonce"] == self.nonce)

    def send(self, text):
        frame = json.loads(text)
        self.sent.append(frame)
        auth = frame.get("auth")
        if auth is None:
            self.queue.append(json.dumps(challenge_reply(frame["id"], self.realm, self.nonce)))
        elif self.stale_once:
            self.stale_once = False
            self.nonce = "NONCE-2"
            self.queue.append(json.dumps(challenge_reply(frame["id"], self.realm, self.nonce,
                                                         stale=True)))
        elif self._good(auth):
            reply = dict(FULL, id=frame["id"])
            self.queue.append(json.dumps(reply))
            self.queue += [json.dumps(f) for f in self.frames_after]
            self.frames_after = []
        else:
            self.queue.append(json.dumps(challenge_reply(frame["id"], self.realm, self.nonce)))

    def recv(self, timeout=None):
        if not self.queue:
            self.link.stop()
            raise TimeoutError
        return self.queue.pop(0)


def _plugin(sign_in, got=None, ups=None):
    got = [] if got is None else got
    ups = [] if ups is None else ups
    return types.SimpleNamespace(
        _on_link_message=lambda ip, m: got.append(m),
        _link_up=lambda ip: ups.append(ip), _link_down=lambda ip: None,
        _link_sign_in=lambda ip: sign_in,
        logger=types.SimpleNamespace(debug=lambda *a, **k: None))


def _session(plugin_mod, sign_in, password="right", realm=REALM, frames_after=(),
             stale_once=False):
    got, ups, holder = [], [], {}
    plugin = _plugin(sign_in, got, ups)

    def connect(url, **kwargs):
        holder["shelly"] = FakeShelly(link, password, realm, frames_after, stale_once)
        return holder["shelly"]

    link = plugin_mod.ShellyLink(plugin, IP, connect=connect)
    return link, holder, got, ups


# ── the live link answers the challenge ─────────────────────────────────────

def test_the_link_signs_in_and_hands_on_status_and_notifications(plugin_mod):
    link, holder, got, ups = _session(plugin_mod, ("admin", "right", [MAC]),
                                      frames_after=[NOTIFY])
    link._session()
    sent = holder["shelly"].sent
    assert "auth" not in sent[0]
    assert sent[1]["auth"]["nc"] == 1 and sent[1]["method"] == "Shelly.GetStatus"
    assert "right" not in json.dumps(sent), "the password itself never goes on the wire"
    assert [m.get("result") is not None or m.get("method") for m in got] == [True, "NotifyStatus"]
    assert all("error" not in m for m in got), "a 401 never reaches the plugin"
    assert ups == [IP] and link.connected


def test_the_answer_matches_shellys_sum(plugin_mod):
    frame = plugin_mod.digest_auth_frame("admin", "pw", {"realm": REALM, "nonce": "N"}, 7,
                                         cnonce="C")
    ha1 = _h(f"admin:{REALM}:pw")
    ha2 = _h("dummy_method:dummy_uri")
    assert frame == {"realm": REALM, "username": "admin", "nonce": "N", "cnonce": "C",
                     "nc": 7, "response": _h(f"{ha1}:N:7:C:auth:{ha2}"),
                     "algorithm": "SHA-256"}


def test_a_stale_nonce_is_answered_again_with_the_same_password(plugin_mod):
    link, holder, got, ups = _session(plugin_mod, ("admin", "right", [MAC]), stale_once=True)
    link._session()
    sent = holder["shelly"].sent
    assert [("auth" in f) for f in sent] == [False, True, True]
    assert sent[2]["auth"]["nonce"] == "NONCE-2"
    assert ups == [IP]


def test_a_wrong_password_ends_the_link_for_good(plugin_mod):
    link, holder, got, ups = _session(plugin_mod, ("admin", "wrong", [MAC]))
    with pytest.raises(plugin_mod.LinkAuthRefused, match="refused"):
        link._session()
    assert len(holder["shelly"].sent) == 2, "one answer, no guessing loop"
    assert got == [] and ups == [] and not link.connected


def test_no_password_set_for_a_shelly_that_wants_one(plugin_mod):
    link, holder, got, ups = _session(plugin_mod, None)
    with pytest.raises(plugin_mod.LinkAuthRefused, match="no password"):
        link._session()
    assert got == [] and not link.connected, "the 401 used to make the link look live"


def test_a_challenge_from_another_shelly_is_not_answered(plugin_mod):
    link, holder, got, ups = _session(plugin_mod, ("admin", "right", [MAC]),
                                      realm="shellypluspluguk-aabbcc000099")
    with pytest.raises(plugin_mod.LinkAuthRefused, match="another shelly"):
        link._session()
    assert all("auth" not in f for f in holder["shelly"].sent)


def test_a_challenge_with_no_mac_or_no_mac_stored_is_answered(plugin_mod):
    assert not plugin_mod.realm_names_another_shelly("shellypro4pm", [MAC])
    assert not plugin_mod.realm_names_another_shelly(REALM, [""])
    assert plugin_mod.realm_names_another_shelly(REALM, ["AABBCC000002"])
    assert not plugin_mod.realm_names_another_shelly(REALM, ["aa:bb:cc:00:00:01"])


def test_a_shelly_holding_off_sign_ins_ends_only_this_session(plugin_mod):
    plugin = _plugin(("admin", "right", [MAC]))

    class Busy(FakeShelly):
        def send(self, text):
            self.sent.append(json.loads(text))
            self.queue.append(json.dumps({"id": 1, "src": SRC, "error": {"code": 429,
                                                                         "message": "wait"}}))

    link = plugin_mod.ShellyLink(plugin, IP, connect=lambda url, **k: Busy(link, "x"))
    with pytest.raises(ConnectionError):
        link._session()


@pytest.mark.parametrize("code", [500, -103, 404, "401", None])
def test_an_error_that_is_not_a_401_leaves_the_link_up(plugin_mod, code):
    """Only an exact 401 may start the password path. Any other error on a
    Shelly with no password is ignored and the link carries on."""
    got, ups = [], []
    plugin = _plugin(None, got, ups)

    class Grumpy(FakeShelly):
        def send(self, text):
            frame = json.loads(text)
            self.sent.append(frame)
            self.queue.append(json.dumps({"id": frame["id"], "src": SRC,
                                          "error": {"code": code, "message": "no"}}))
            self.queue.append(json.dumps(NOTIFY))

    link = plugin_mod.ShellyLink(plugin, IP, connect=lambda url, **k: Grumpy(link, "x"))
    link._session()   # must not raise LinkAuthRefused
    assert [m.get("method") for m in got] == ["NotifyStatus"]
    assert all("error" not in m for m in got)


@pytest.mark.parametrize("error", [
    {"code": 500, "message": "boom"},
    {"code": 401, "message": "not json"},
    {"code": 401, "message": json.dumps({"nonce": "n", "realm": REALM, "algorithm": "MD5"})},
    {"code": 401, "message": json.dumps({"realm": REALM})},
    {"code": 401, "message": json.dumps(["list"])},
    "text",
])
def test_challenges_that_cannot_be_answered(plugin_mod, error):
    assert plugin_mod.link_auth_challenge(error) is None


def test_the_documented_challenge_is_read(plugin_mod):
    found = plugin_mod.link_auth_challenge(challenge_reply(1)["error"])
    assert found["realm"] == REALM and found["nonce"] == "NONCE-1"
    assert plugin_mod.link_auth_nc(found) == 1
    assert plugin_mod.link_auth_nc({"nc": "3"}) == 3 and plugin_mod.link_auth_nc({"nc": "x"}) == 1


def test_run_reports_a_refusal_once_and_stops(plugin_mod, monkeypatch):
    reported = []
    plugin = _plugin(("admin", "wrong", [MAC]))
    plugin._link_auth_refused = lambda ip, reason: reported.append((ip, reason))
    attempts = []

    def connect(url, **kwargs):
        attempts.append(url)
        return FakeShelly(link, "right")

    link = plugin_mod.ShellyLink(plugin, IP, connect=connect)
    monkeypatch.setattr(link.stop_event, "wait", lambda t: link.stop_event.is_set())
    link._run()
    assert reported == [(IP, "refused")] and len(attempts) == 1


# ── which password, and where it may go ─────────────────────────────────────

def _host(own=None, shared="", user="", bound=(IP,)):
    own = own or {}
    return types.SimpleNamespace(shelly_user=user, shelly_pass=shared,
                                 _device_password=lambda h: own.get(h, ""),
                                 _is_bound_address=lambda h: h in bound)


def test_a_shellys_own_password_comes_before_the_plugins(plugin_mod):
    host = _host(own={IP: "mine"}, shared="ours")
    assert plugin_mod.sign_in_for(host, IP) == ("admin", "mine")
    assert plugin_mod.sign_in_for(host, "192.168.1.14") is None    # not bound: nothing
    assert plugin_mod.sign_in_for(_host(shared="ours"), IP) == ("admin", "ours")
    assert plugin_mod.sign_in_for(_host(shared="ours"), STRANGER) is None
    assert plugin_mod.sign_in_for(_host(shared="ours"), STRANGER, creds=True) == ("admin", "ours")
    assert plugin_mod.sign_in_for(host, IP, creds=False) is None
    assert plugin_mod.sign_in_for(_host(), IP) is None
    assert plugin_mod.sign_in_for(_host(shared="ours", user="me"), IP) == ("me", "ours")


class Dev:
    def __init__(self, dev_id, ip=IP, mac=MAC, pw="", type_id="shellyRelay", enabled=True):
        self.id, self.deviceTypeId, self.enabled = dev_id, type_id, enabled
        self.name = f"Dev {dev_id}"
        self.pluginProps = {"ip_address": ip, "mac_address": mac, "device_password": pw}


def _walker(plugin_mod, monkeypatch, devices, flagged=()):
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: list(devices),
                        raising=False)
    p = object.__new__(plugin_mod.Plugin)
    p.logger = types.SimpleNamespace(debug=lambda *a, **k: None)
    p._identity_flagged = lambda d: d.id in flagged
    p.shelly_user, p.shelly_pass = "", ""
    return p


def test_the_walk_finds_each_addresss_own_password(plugin_mod, monkeypatch):
    devs = [Dev(3, pw="ch0"), Dev(5, pw="ch1"), Dev(2, pw=""), Dev(7, ip="192.168.1.20", pw="  "),
            Dev(8, ip="192.168.1.21", pw="blu", type_id="shellyBluSensor"),
            Dev(9, ip="192.168.1.22", pw="off", enabled=False),
            Dev(10, ip="192.168.1.23", pw="flagged")]
    p = _walker(plugin_mod, monkeypatch, devs, flagged={10})
    assert p._device_password(IP) == "ch0", "the lowest device id's"
    assert p._device_password("192.168.1.20") == ""
    assert p._device_password("192.168.1.21") == "", "a BLU child's field is not its gateway's"
    assert p._device_password("192.168.1.22") == ""
    assert p._device_password("192.168.1.23") == ""
    assert p._device_password(STRANGER) == "" and p._device_password("") == ""


def test_indigosecrets_by_mac_comes_first(plugin_mod, monkeypatch):
    monkeypatch.setattr(plugin_mod, "_SECRETS_SHELLY_DEVICE_PASSWORDS",
                        {"aa:bb:cc:00:00:01": "from-secrets", "junk": "x", "AABBCC000002": 5})
    p = _walker(plugin_mod, monkeypatch, [Dev(3, pw="typed"),
                                          Dev(4, ip="192.168.1.30", mac="AABBCC000002",
                                              pw="typed2")])
    assert p._device_password(IP) == "from-secrets"
    assert p._device_password("192.168.1.30") == "typed2", "a non-text entry is ignored"
    assert plugin_mod.secrets_device_password("", {"": "x"}) == ""


def test_the_http_poll_signs_in_with_the_shellys_own_password(plugin_mod, monkeypatch):
    seen = []

    class Resp:
        status_code = 200
        headers = {}

    def fake_get(url, **kw):
        seen.append(kw.get("auth"))
        return Resp()

    monkeypatch.setattr(plugin_mod.requests, "get", fake_get)
    host = _host(own={IP: "mine"})
    host.timeout, host._https_hosts = 3, set()
    plugin_mod.Plugin._rget(host, f"http://{IP}/rpc/Switch.GetStatus?id=0")
    plugin_mod.Plugin._rget(host, f"http://{STRANGER}/rpc/Shelly.GetDeviceInfo")
    assert (seen[0].username, seen[0].password) == ("admin", "mine")
    assert seen[1] is None


def test_the_link_asks_for_the_password_of_its_own_address(plugin_mod, monkeypatch):
    p = _walker(plugin_mod, monkeypatch, [Dev(3, pw="ch0")])
    p._is_bound_address = lambda h: h == IP
    p._link_devices = lambda ip: [Dev(3)] if ip == IP else []
    assert p._link_sign_in(IP) == ("admin", "ch0", [MAC])
    assert p._link_sign_in(STRANGER) is None


# ── a refusal is said once and holds the link off ───────────────────────────

def _refusal_host(plugin_mod, monkeypatch, password="right"):
    lines = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": lines.append((level, msg)))
    p = object.__new__(plugin_mod.Plugin)
    p._stopping = False
    p.shelly_user, p.shelly_pass = "", password
    p._device_password = lambda h: ""
    p._is_bound_address = lambda h: h == IP
    p._link_devices = lambda ip: [Dev(3)]
    return p, lines


@pytest.mark.parametrize("reason, words", [
    ("refused", "refused the password"),
    ("no password", "has a password set, and none is set for it"),
    ("another shelly", "in the name of a different Shelly"),
])
def test_a_refusal_is_said_once_in_plain_words(plugin_mod, monkeypatch, reason, words):
    p, lines = _refusal_host(plugin_mod, monkeypatch)
    p._link_auth_refused(IP, reason)
    p._link_auth_refused(IP, reason)
    assert len(lines) == 1 and lines[0][0] == "WARNING"
    text = lines[0][1]
    assert words in text and "Dev 3" in text
    assert "right" not in text and text.isascii() and "|" not in text and "=" not in text


def test_the_link_is_held_off_until_the_password_changes_or_an_hour_passes(plugin_mod,
                                                                            monkeypatch):
    p, _ = _refusal_host(plugin_mod, monkeypatch)
    p._link_auth_refused(IP, "refused")
    t0 = p._link_refused[IP][0]
    assert p._link_held_off(IP, t0 + 10)
    assert p._link_held_off(IP, t0 + plugin_mod.LINK_AUTH_RETRY_SECS - 1)
    assert not p._link_held_off(IP, t0 + plugin_mod.LINK_AUTH_RETRY_SECS)
    p._link_auth_refused(IP, "refused")
    p.shelly_pass = "changed"
    assert not p._link_held_off(IP), "a new password is tried at once"
    assert not p._link_held_off(STRANGER)


def test_links_are_not_started_for_a_held_off_address(plugin_mod, monkeypatch):
    class D(Dev):
        configured = True

    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: [D(1)],
                        raising=False)
    started = []

    class StubLink:
        def __init__(self, plugin, ip, secure=False, connect=None):
            self.ip = ip

        def start(self):
            started.append(self.ip)

        def stop(self):
            pass

    monkeypatch.setattr(plugin_mod, "ShellyLink", StubLink)
    host = types.SimpleNamespace(_links={}, _https_hosts=set(), live_connection=True,
                                 _dup_ids_cached=lambda: set(), _link_warned=set(),
                                 _link_capable=lambda: True,
                                 _link_held_off=lambda ip: True)
    plugin_mod.Plugin._manage_links(host)
    assert started == []
    host._link_held_off = lambda ip: False
    plugin_mod.Plugin._manage_links(host)
    assert started == [IP]


# ── the dialog field and Show Plugin Info ───────────────────────────────────

def test_every_type_with_its_own_address_has_a_masked_password_field(plugin_mod):
    from conftest import SERVER_DIR
    root = ET.parse(SERVER_DIR / "Devices.xml").getroot()
    for dev in root.iter("Device"):
        fields = {f.get("id"): f for f in dev.iter("Field")}
        if dev.get("id") in plugin_mod.GATEWAY_CHILD_TYPES:
            assert "device_password" not in fields
            continue
        assert fields["device_password"].get("secure") == "true", dev.get("id")
        assert fields["device_password"].get("defaultValue") == ""


def test_show_plugin_info_counts_passwords_and_never_shows_one(plugin_mod):
    host = types.SimpleNamespace(shelly_pass="")
    assert plugin_mod.password_summary(host, [Dev(1)]) == "none"
    host.shelly_pass = "ours"
    assert plugin_mod.password_summary(host, [Dev(1, pw="x"), Dev(2, pw="y"),
                                              Dev(3, pw="z", type_id="shellyBluButton")]) == \
        "one for all and two devices with their own"
    assert plugin_mod.password_summary(types.SimpleNamespace(shelly_pass=""),
                                       [Dev(1, pw="secretword")]) == "one device with its own"
