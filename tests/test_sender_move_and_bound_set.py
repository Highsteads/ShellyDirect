#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_sender_move_and_bound_set.py
# Description: A device is moved to the address a webhook came from only when
#              the sender answers with its MAC on a read made for that move
#              and the device's stored address no longer answers as it: a
#              second host giving a healthy plug's MAC takes nothing over and
#              is never sent the sign-in. Its webhooks are still taken, on
#              purpose (a Shelly on two interfaces looks the same), at the
#              cost of one read at each address in five minutes. An answer
#              with no MAC at the stored address is not the device, so the
#              device is moved. A Shelly whose channels are moved
#              together loses no webhooks to its own restarts. A moved device
#              is marked verified. A Bluetooth child at the sender's address
#              does not hold a move back. The sign-in's bound set is never
#              kept from a walk that a change overtook or that failed, and a
#              device start or stop drops it. HTTPS is not learnt from a
#              request that was asked without the sign-in. Every webhook case
#              has a healthy plug beside it that gets no Webhook.Create,
#              Webhook.Update or Webhook.Delete.
# Author:      CliveS & Claude Opus 5.5
# Date:        08-12-2026
# Version:     1.0

# ruff: noqa: F811  (pytest fixtures imported from other test files)

from __future__ import annotations

import time

import pytest

from test_mac_identity import FakeDev
from test_webhook_identity import (IP, MINE, OTHER, STRANGER, Devices, _cred_rig, _live_rig,
                                   listener, own_hooks, plug, plugin_id, rig, writes)  # noqa: F401

HEALTHY_IP  = "192.168.1.60"
HEALTHY_MAC = "AABBCC000060"
NEW_IP      = "192.168.1.51"


def _healthy():
    return plug(dev_id=9, ip=HEALTHY_IP, mac=HEALTHY_MAC)


def _debug(p):
    return [m for lvl, m in p.logger.lines if lvl == "DEBUG"]


# ── N1: the MAC at the sender alone moves nothing ───────────────────────────

def test_a_second_host_with_a_healthy_plugs_mac_takes_nothing_over(plugin_mod, monkeypatch):
    dev, healthy = plug(), _healthy()
    p, fake = _cred_rig(plugin_mod, monkeypatch, [dev, healthy],
                        {IP: {"mac": MINE}, STRANGER: {"mac": MINE},
                         HEALTHY_IP: {"mac": HEALTHY_MAC}})
    for _ in range(3):
        p._webhook_repairs.clear()                  # past the one-a-minute limit
        p._refuse_foreign_webhook(dev, STRANGER)
    assert dev.pluginProps["ip_address"] == IP and dev.prop_writes == []
    assert healthy.pluginProps["ip_address"] == HEALTHY_IP and healthy.prop_writes == []
    to_stranger = [(u, a) for u, a in fake.calls if f"//{STRANGER}/" in u]
    assert to_stranger and all(a is None for _u, a in to_stranger), "no sign-in to it"
    assert all("Shelly.GetDeviceInfo" in u for u, _a in to_stranger), "only MAC reads"
    to_stored = [(u, a) for u, a in fake.calls if f"//{IP}/" in u]
    assert to_stored and all(a is None for _u, a in to_stored), "the stored read has no sign-in"
    assert not [u for u, _a in fake.calls if f"//{HEALTHY_IP}/" in u]
    # The address was not taken, so it is not bound: a poll-like request to
    # it carries no sign-in either.
    assert p._is_bound_address(STRANGER) is False
    p._rget(f"http://{STRANGER}/rpc/Switch.GetStatus?id=0")
    assert fake.calls[-1][1] is None
    said = [m for m in _debug(p) if "still answers there with its own MAC" in m]
    assert len(said) == 1 and STRANGER in said[0] and IP in said[0], "said once, at debug"


def test_a_webhook_from_a_second_host_through_the_listener_moves_nothing(
        plugin_mod, monkeypatch, listener):
    dev, healthy = plug(), _healthy()
    p, lines = _live_rig(plugin_mod, monkeypatch, [dev, healthy],
                         macs_at={"127.0.0.1": MINE, IP: MINE, HEALTHY_IP: HEALTHY_MAC},
                         hooks_at={"127.0.0.1": own_hooks(dev.id), IP: own_hooks(dev.id),
                                   HEALTHY_IP: own_hooks(healthy.id)})
    port = listener(p)
    from test_webhook_identity import _get
    assert _get(port, f"/shellyEvent?devId={dev.id}&type=switch&state=on") == 409
    assert p.done.wait(5)
    assert dev.pluginProps["ip_address"] == IP and dev.prop_writes == []
    assert writes(p) == [], "nothing is written to that host, or to any other"
    impostor = [r for r in p.requests if r[0] == "127.0.0.1"]
    assert impostor and all(r[3] is False for r in impostor), "asked without the sign-in"
    assert [m for lvl, m in lines if lvl in ("INFO", "WARNING") and "127.0.0.1" in m] == []


@pytest.mark.parametrize("at_old", ["no answer", "another Shelly"])
def test_a_device_gone_from_its_stored_address_is_still_moved(plugin_mod, monkeypatch, at_old):
    dev, healthy = plug(), _healthy()
    macs = {NEW_IP: MINE, HEALTHY_IP: HEALTHY_MAC}
    if at_old == "another Shelly":
        macs[IP] = OTHER
    p, lines = rig(plugin_mod, monkeypatch, [dev, healthy], macs_at=macs,
                   hooks_at={HEALTHY_IP: own_hooks(healthy.id)})
    p._check_foreign_sender(dev, NEW_IP)
    assert dev.pluginProps["ip_address"] == NEW_IP
    reads = [r for r in p.requests if r[1] == "Shelly.GetDeviceInfo"]
    assert [(r[0], r[3]) for r in reads][:2] == [(NEW_IP, False), (IP, False)]
    assert len([r for r in reads if r[0] == NEW_IP]) == 1, "a read made for the move is not made twice"
    assert writes(p) == [] and writes(p, HEALTHY_IP) == []
    assert len([m for lvl, m in lines if lvl == "INFO"]) == 1


def test_an_answer_with_no_mac_at_the_stored_address_is_not_the_device(plugin_mod, monkeypatch):
    """Something that is not a Shelly holds the old address now (a Shelly
    always gives its MAC): the device is not there, so it is moved."""
    dev, healthy = plug(), _healthy()
    p, lines = rig(plugin_mod, monkeypatch, [dev, healthy],
                   macs_at={NEW_IP: MINE, IP: "", HEALTHY_IP: HEALTHY_MAC},
                   hooks_at={HEALTHY_IP: own_hooks(healthy.id)})
    p._check_foreign_sender(dev, NEW_IP)
    assert dev.pluginProps["ip_address"] == NEW_IP
    assert [(r[0], r[3]) for r in p.requests if r[0] == IP] == \
        [(IP, False), (IP, False)], "asked once, both ways a Shelly answers, with no sign-in"
    assert len([m for lvl, m in lines if lvl == "INFO" and "updated from" in m]) == 1
    assert writes(p) == [] and healthy.prop_writes == []
    assert p._webhook_source_ok(dev, NEW_IP), "and its webhooks are taken from there"


def test_a_kept_sender_read_is_not_enough_for_a_move(plugin_mod, monkeypatch):
    """AUDIT-P8 N4: the sender answered with the MAC 200 s ago, but answers
    with another one now. The move is made only on a read made for it."""
    dev = plug()
    p, lines = rig(plugin_mod, monkeypatch, [dev, _healthy()],
                   macs_at={NEW_IP: OTHER, HEALTHY_IP: HEALTHY_MAC})
    p._sender_macs[NEW_IP] = (MINE, time.time() - 200)
    p._check_foreign_sender(dev, NEW_IP)
    assert dev.pluginProps["ip_address"] == IP and dev.prop_writes == []
    assert [r[0] for r in p.requests if r[1] == "Shelly.GetDeviceInfo"] == [NEW_IP]
    assert lines == [] and writes(p) == []


def _stop_during_the_stored_read(p):
    real = p._read_device_mac

    def read(ip, creds=None):
        if ip == IP:
            p._stopping = True
        return real(ip, creds=creds)
    p._read_device_mac = read


def test_nothing_moves_when_the_plugin_stops_during_the_stored_read(plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev], macs_at={NEW_IP: MINE})
    _stop_during_the_stored_read(p)
    p._check_foreign_sender(dev, NEW_IP)
    assert dev.pluginProps["ip_address"] == IP and dev.prop_writes == []


def test_a_stop_during_the_stored_read_ends_the_check_there(plugin_mod, monkeypatch):
    """The stored address answers as the device, but the plugin began to stop
    while it was asked: nothing more is done with the answer, not even the
    note that the address was left alone."""
    dev = plug()
    p, lines = rig(plugin_mod, monkeypatch, [dev], macs_at={NEW_IP: MINE, IP: MINE})
    _stop_during_the_stored_read(p)
    p._check_foreign_sender(dev, NEW_IP)
    assert not getattr(p, "_follow_kept", None)
    assert not [m for m in _debug(p) if "address left alone" in m] and lines == []
    assert dev.prop_writes == []


# ── a sender whose device stays where it is stored is still believed ────────

def _webhook(p, dev, src):
    """One webhook as the listener treats it: taken, or refused and its
    sender looked into. True when it was taken."""
    if p._webhook_source_ok(dev, src):
        return True
    p._refuse_foreign_webhook(dev, src)
    return False


def test_a_kept_senders_webhooks_are_still_taken_for_two_reads_in_five_minutes(
        plugin_mod, monkeypatch):
    """Left as it is on purpose. A Shelly on Ethernet and Wi-Fi answers with
    its own MAC at both addresses and may send from the one that is not
    stored, and the MAC cannot tell that from a second host giving the same
    MAC. So the address is kept, the sender's webhooks are taken, and each
    address is asked for its MAC once in five minutes: a webhook a second
    for half an hour costs twelve requests, and only the one that prompts
    each fresh read is refused."""
    now = [1_000_000.0]
    monkeypatch.setattr(plugin_mod.time, "time", lambda: now[0])
    dev, healthy = plug(), _healthy()
    p, lines = rig(plugin_mod, monkeypatch, [dev, healthy],
                   macs_at={IP: MINE, STRANGER: MINE, HEALTHY_IP: HEALTHY_MAC},
                   hooks_at={IP: own_hooks(dev.id), HEALTHY_IP: own_hooks(healthy.id)})
    taken = 0
    for _second in range(1800):
        taken += _webhook(p, dev, STRANGER)
        assert _webhook(p, dev, IP), "webhooks from the stored address are taken throughout"
        now[0] += 1
    assert taken == 1794
    asked = [(r[0], r[1], r[3]) for r in p.requests]
    assert asked.count((STRANGER, "Shelly.GetDeviceInfo", False)) == 6
    assert asked.count((IP, "Shelly.GetDeviceInfo", False)) == 6
    assert len(asked) == 12, "and nothing else is asked of anything"
    assert dev.pluginProps["ip_address"] == IP, "the address is kept"
    assert dev.prop_writes == [] and healthy.prop_writes == [] and writes(p) == []
    assert [m for lvl, m in lines if lvl in ("INFO", "WARNING")] == []
    assert len([m for m in _debug(p) if "still answers there with its own MAC" in m]) == 1


# ── N4: a two-channel move costs no webhook writes ──────────────────────────

def _restart_on_move(p, dev):
    """Indigo restarts a device whose address changed, and the restart
    configures its webhooks. Run here at once, as the audit's sim did, so a
    channel moved first configures before its sibling is moved."""
    real = dev.replacePluginPropsOnServer

    def replace(new):
        before = dev.pluginProps.get("ip_address")
        real(new)
        if new.get("ip_address") != before:
            p._configure_webhooks(dev)
    dev.replacePluginPropsOnServer = replace


def test_a_two_channel_move_deletes_and_creates_no_webhook(plugin_mod, monkeypatch):
    ch1, ch2, healthy = plug(dev_id=1), plug(dev_id=2), _healthy()
    ch2.pluginProps["channel_id"] = "1"
    on_shelly = []                                   # the moved Shelly's hooks
    p, lines = rig(plugin_mod, monkeypatch, [ch1, ch2, healthy],
                   macs_at={NEW_IP: MINE, HEALTHY_IP: HEALTHY_MAC},
                   hooks_at={NEW_IP: on_shelly, HEALTHY_IP: own_hooks(healthy.id)})
    p._listener_down = False
    for dev in (ch1, ch2):                           # every hook each channel wants, in place
        dev.pluginProps["ip_address"] = NEW_IP
        wanted, _ok = p._wanted_webhooks(dev, NEW_IP)
        dev.pluginProps["ip_address"] = IP
        for event, url, cid in wanted:
            on_shelly.append({"id": len(on_shelly) + 1, "event": event, "cid": cid, "urls": [url]})
    assert {h["cid"] for h in on_shelly} == {0, 1}
    _restart_on_move(p, ch1)
    _restart_on_move(p, ch2)
    p._check_foreign_sender(ch1, NEW_IP)
    assert ch1.pluginProps["ip_address"] == NEW_IP and ch2.pluginProps["ip_address"] == NEW_IP
    assert writes(p) == [], "no Webhook.Delete or Webhook.Create on the moved Shelly"
    assert writes(p, HEALTHY_IP) == []
    assert p._moving_to == {}, "the move's record is let go"
    assert len([m for lvl, m in lines if lvl == "INFO" and "updated from" in m]) == 1


def test_a_hook_of_a_channel_not_being_moved_is_still_stale(plugin_mod, monkeypatch):
    """The move's record covers only the channels being moved: a device of
    another Shelly still has its stray hooks removed as before."""
    dev, other = plug(dev_id=1, ip=NEW_IP), plug(dev_id=2, ip=STRANGER, mac=OTHER)
    p, _lines = rig(plugin_mod, monkeypatch, [dev, other])
    p._moving_to = {1: NEW_IP}
    by_id = plugin_mod.live_devices_by_id(p)
    assert by_id[1][1] == NEW_IP and by_id[2][1] == STRANGER
    url = "http://192.168.1.9:8178/shellyEvent?devId=2&type=switch&state=on"
    assert plugin_mod.stale_hook_reason(url, NEW_IP, by_id)


# ── F6: a moved device is marked verified ───────────────────────────────────

def test_a_moved_device_is_verified_and_cleared_so_its_next_poll_asks_nothing(
        plugin_mod, monkeypatch):
    dev = plug()
    p, _lines = rig(plugin_mod, monkeypatch, [dev, _healthy()],
                    macs_at={IP: OTHER, NEW_IP: MINE, HEALTHY_IP: HEALTHY_MAC})
    p._flag_identity_bad(dev.id, IP, OTHER)          # another Shelly holds the old address
    p._check_foreign_sender(dev, NEW_IP)
    assert dev.pluginProps["ip_address"] == NEW_IP
    assert dev.id not in p._identity_bad and dev.id in p._mac_verified
    p.requests.clear()
    assert p._target_ip(dev, poll=True) == NEW_IP
    assert p.requests == [], "just confirmed there: no MAC read on the next poll"


# ── E10: a Bluetooth child at the sender's address ──────────────────────────

def test_a_bluetooth_child_at_the_senders_address_does_not_hold_the_move(plugin_mod, monkeypatch):
    dev = plug()
    child = FakeDev(dev_id=5, name="Test Button", type_id="shellyBluButton", ip=NEW_IP,
                    props={"bthome_id": "200"})
    child.pluginId = plugin_id()
    p, _lines = rig(plugin_mod, monkeypatch, [child, dev, _healthy()],
                    macs_at={NEW_IP: MINE, HEALTHY_IP: HEALTHY_MAC})
    p._check_foreign_sender(dev, NEW_IP)
    assert dev.pluginProps["ip_address"] == NEW_IP
    assert child.prop_writes == [] and writes(p) == []


# ── N3 and S16: the bound set ────────────────────────────────────────────────

class _WalkDevices(Devices):
    """indigo.devices whose walk can be overtaken by a change, or fail."""

    def __init__(self, devs):
        super().__init__(devs)
        self.walks, self.during, self.fail = 0, None, 0

    def iter(self, *_a, **_k):
        self.walks += 1
        if self.fail:
            self.fail -= 1
            raise RuntimeError("the walk failed")
        return self._gen()

    def _gen(self):
        for dev in list(self.devs):
            yield dev
        if self.during:
            hook, self.during = self.during, None
            hook()


def _walk_rig(plugin_mod, monkeypatch, devs):
    p, _fake = _cred_rig(plugin_mod, monkeypatch, devs, {})
    walk = _WalkDevices(devs)
    monkeypatch.setattr(plugin_mod.indigo, "devices", walk, raising=False)
    monkeypatch.setattr(plugin_mod.time, "time", lambda: 1000.0)   # the set never ages out
    return p, walk


def test_a_walk_overtaken_by_a_flag_is_not_kept(plugin_mod, monkeypatch):
    dev = plug()
    p, walk = _walk_rig(plugin_mod, monkeypatch, [dev])
    walk.during = lambda: p._flag_identity_bad(dev.id, IP, OTHER)
    p._is_bound_address(IP)                          # this request: either answer
    assert p._is_bound_address(IP) is False, "the flag counts on the next request"
    assert walk.walks == 2


def test_a_walk_overtaken_by_an_address_change_is_not_kept(plugin_mod, monkeypatch):
    dev = plug()
    p, walk = _walk_rig(plugin_mod, monkeypatch, [dev])
    walk.during = lambda: p._update_props(dev, {"ip_address": STRANGER})
    p._is_bound_address(IP)
    assert p._is_bound_address(IP) is False and p._is_bound_address(STRANGER) is True


def test_a_walk_with_nothing_changing_is_kept(plugin_mod, monkeypatch):
    p, walk = _walk_rig(plugin_mod, monkeypatch, [plug()])
    for _ in range(5):
        assert p._is_bound_address(IP)
    assert walk.walks == 1


def test_a_failed_walk_is_never_kept_as_the_bound_set(plugin_mod, monkeypatch):
    p, walk = _walk_rig(plugin_mod, monkeypatch, [plug()])
    walk.fail = 1
    assert p._is_bound_address(IP) is False, "a failed walk binds nothing"
    assert p._is_bound_address(IP) is True, "and the next request walks again"
    assert walk.walks == 2


# ── E4: HTTPS is not learnt from a request asked without the sign-in ────────

class _Redirect:
    def __init__(self, url):
        self.status_code = 308
        self.headers = {"Location": url.replace("http://", "https://")}


@pytest.mark.parametrize("signed_in", [True, False])
def test_https_is_not_learnt_from_a_request_asked_without_the_sign_in(
        plugin_mod, monkeypatch, signed_in):
    dev = plug()
    p, _fake = _cred_rig(plugin_mod, monkeypatch, [dev], {})
    if not signed_in:
        p.shelly_user = p.shelly_pass = ""
    monkeypatch.setattr(plugin_mod, "log", lambda *a, **k: None)
    from test_webhook_identity import Resp

    def get(url, **_k):
        return _Redirect(url) if url.startswith("http://") else Resp(200, {"mac": MINE})
    monkeypatch.setattr(plugin_mod.requests, "get", get)
    assert p._is_bound_address(IP), "our own device's address"
    p._rget(f"http://{IP}/rpc/Shelly.GetDeviceInfo", creds=False)
    assert p._https_hosts == set()
    p._rget(f"http://{IP}/rpc/Shelly.GetDeviceInfo")
    assert p._https_hosts == {IP}, "a request that may carry the sign-in still learns it"
