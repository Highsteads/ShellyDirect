#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_support_menus.py
# Description: What the support menus say: Test Shelly Connection reports
#              whether each Shelly's webhooks point at this Mac (read only,
#              one Webhook.List per Shelly), the support banner's extra lines
#              (packages, where settings came from by name, timing, log
#              level, held / locked / no-MAC counts), and the Device Health
#              Summary's Lock and Hold columns with no request to a device
#              already marked offline. A hook on another port is not this
#              Mac's, and an old remembered version is read again.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

from __future__ import annotations

import logging
import types

import pytest

SERVER_IP = "192.168.1.2"
PORT      = 8178


def hook(*urls):
    return {"id": 1, "event": "switch.on", "urls": list(urls)}


def here(dev_id=1):
    return f"http://{SERVER_IP}:{PORT}/shellyEvent?devId={dev_id}&type=switch_on"


# ── 1. the summary line (finding 125) ───────────────────────────────────────

def test_all_hooks_here(plugin_mod):
    line = plugin_mod.webhook_target_summary("Desk Plug (192.168.1.20)",
                                             [hook(here()), hook(here())], SERVER_IP, PORT)
    assert line == f"Desk Plug (192.168.1.20): all two webhooks point at this Mac ({SERVER_IP}:{PORT})."


def test_one_hook_here(plugin_mod):
    line = plugin_mod.webhook_target_summary("A", [hook(here())], SERVER_IP, PORT)
    assert line == f"A: its one webhook points at this Mac ({SERVER_IP}:{PORT})."


def test_hooks_to_another_address_are_said_plainly(plugin_mod):
    other = "http://192.168.1.99:8178/shellyEvent?devId=1&type=switch_on"
    line = plugin_mod.webhook_target_summary("A", [hook(other), hook(here())], SERVER_IP, PORT)
    assert line == (f"A: one webhook points at 192.168.1.99:8178, not this Mac "
                    f"({SERVER_IP}:{PORT}), and one webhook at this Mac ({SERVER_IP}:{PORT}).")


def test_no_hooks_and_foreign_hooks(plugin_mod):
    foreign = "http://192.168.1.77/some/other/system"
    assert plugin_mod.webhook_target_summary("A", [], SERVER_IP, PORT) == \
        "A has no webhooks from this plugin."
    assert plugin_mod.webhook_target_summary("A", [hook(foreign)], SERVER_IP, PORT) == \
        "A has no webhooks from this plugin."


def test_no_server_address_to_compare(plugin_mod):
    line = plugin_mod.webhook_target_summary("A", [hook(here())], "", PORT)
    assert "no Indigo server address is set" in line
    for text in (line, plugin_mod.webhook_target_summary("A", [hook(here())], SERVER_IP, PORT)):
        assert text.isascii() and ";" not in text and "|" not in text



def test_a_hook_to_this_mac_on_another_port_is_not_here(plugin_mod):
    """The port counts as well as the address: a hook to this Mac on an old
    port reaches no listener."""
    old_port = f"http://{SERVER_IP}:8080/shellyEvent?devId=1&type=switch_on"
    line = plugin_mod.webhook_target_summary("A", [hook(old_port)], SERVER_IP, PORT)
    assert line == (f"A: one webhook points at {SERVER_IP}:8080, not this Mac "
                    f"({SERVER_IP}:{PORT}).")

# ── 2. Test Shelly Connection (finding 125) ─────────────────────────────────

class Dev:
    def __init__(self, dev_id, name, ip, type_id="shellyRelay", online=True, **props):
        self.id, self.name, self.deviceTypeId = dev_id, name, type_id
        self.enabled = self.configured = True
        self.pluginProps = {"ip_address": ip, "mac_address": f"AABBCC0000{dev_id:02d}"}
        self.pluginProps.update(props)
        self.states = {"deviceOnline": online}


class Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        return self.payload


class Logger:
    def __init__(self):
        self.lines = []

    def __getattr__(self, level):
        return lambda msg, *a, **k: self.lines.append((level.upper(), str(msg)))


def _host(plugin_mod, monkeypatch, devs, answers):
    p = object.__new__(plugin_mod.Plugin)
    p.logger = Logger()
    p.server_ip, p.webhook_port = SERVER_IP, PORT
    p.webhook_server = object()
    p.subnets = ["192.168.1"]
    p.showPluginInfo = lambda *a, **k: None
    p.calls = []

    def rget(url, *a, **k):
        p.calls.append(url)
        ip, method = url.split("/")[2], url.rsplit("/", 1)[-1]
        answer = answers[(ip, method)]
        if isinstance(answer, Exception):
            raise answer
        return answer
    p._rget = rget
    monkeypatch.setattr(plugin_mod.indigo.devices, "iter", lambda *a, **k: list(devs))
    monkeypatch.setattr(plugin_mod.threading, "Thread",
                        lambda target=None, daemon=None, args=():
                        types.SimpleNamespace(start=lambda: target(*args)))
    return p


def test_the_connection_test_reports_each_shellys_webhooks(plugin_mod, monkeypatch):
    twin_a = Dev(1, "Twin Relay 0", "192.168.1.20")
    twin_b = Dev(2, "Twin Relay 1", "192.168.1.20", channel_id="1")
    elsewhere = Dev(3, "Lamp Plug", "192.168.1.21")
    away = Dev(4, "Shed Plug", "192.168.1.22")
    info = Resp({"mac": "AABBCC000001"})
    answers = {
        ("192.168.1.20", "Shelly.GetDeviceInfo"): info,
        ("192.168.1.20", "Webhook.List"): Resp({"hooks": [hook(here(1)), hook(here(2))]}),
        ("192.168.1.21", "Shelly.GetDeviceInfo"): info,
        ("192.168.1.21", "Webhook.List"): Resp({"hooks": []}),
        ("192.168.1.22", "Shelly.GetDeviceInfo"): plugin_mod.requests.exceptions.Timeout(),
    }
    p = _host(plugin_mod, monkeypatch, [twin_a, twin_b, elsewhere, away], answers)
    assert p.menuTestConnection() is True
    lists = [u for u in p.calls if u.endswith("Webhook.List")]
    assert lists == ["http://192.168.1.20/rpc/Webhook.List",
                     "http://192.168.1.21/rpc/Webhook.List"], "once per Shelly that answered"
    assert all(u.endswith(("Shelly.GetDeviceInfo", "Webhook.List")) for u in p.calls), \
        "reads only"
    said = [m for lvl, m in p.logger.lines if lvl == "INFO" and m.startswith("Webhooks: ")]
    assert said == [
        f"Webhooks: Twin Relay 0 (192.168.1.20): all two webhooks point at this Mac "
        f"({SERVER_IP}:{PORT}).",
        "Webhooks: Lamp Plug (192.168.1.21) has no webhooks from this plugin."]
    errors = [m for lvl, m in p.logger.lines if lvl == "ERROR"]
    assert len(errors) == 1 and "Shed Plug" in errors[0], "only the unreachable one fails"


def test_a_webhook_list_that_cannot_be_read_is_said(plugin_mod, monkeypatch):
    dev = Dev(1, "Desk Plug", "192.168.1.20")
    answers = {("192.168.1.20", "Shelly.GetDeviceInfo"): Resp({}),
               ("192.168.1.20", "Webhook.List"): Resp({}, status=401)}
    p = _host(plugin_mod, monkeypatch, [dev], answers)
    p.menuTestConnection()
    said = [m for lvl, m in p.logger.lines if m.startswith("Webhooks: ")]
    assert said == ["Webhooks: Desk Plug (192.168.1.20): its webhooks could not be read "
                    "(HTTP 401)."]
    assert any(m.startswith("Connection test PASSED") for _l, m in p.logger.lines)


# ── 3. the support banner (finding 162) ─────────────────────────────────────

def test_the_banner_names_where_settings_came_from_but_never_a_value(plugin_mod, monkeypatch):
    monkeypatch.setattr(plugin_mod, "_SECRETS_INDIGO_IP", "192.168.1.250")
    monkeypatch.setattr(plugin_mod, "_SECRETS_SHELLY_PASS", "not-a-real-password")
    devs = [Dev(1, "A", "192.168.1.20", lock_off=True, hold_firmware=True),
            Dev(2, "B", "192.168.1.21", mac_address=""),
            Dev(3, "C", "192.168.1.22", type_id="shellyBluButton", mac_address="")]
    host = types.SimpleNamespace(stale_minutes=10, mac_verify_secs=3600, timeout=3,
                                 indigo_log_handler=types.SimpleNamespace(level=logging.INFO),
                                 _websockets_too_old=None)
    lines = dict(plugin_mod.support_banner_lines(host, devs))
    text = " ".join(lines.values())
    assert "192.168.1.250" not in text and "not-a-real-password" not in text
    assert lines["Settings From:"] == ("IndigoSecrets.py for INDIGO_SERVER_IP and "
                                       "SHELLY_PASSWORD, the Configure dialog for the rest")
    assert lines["Device Flags:"] == "1 held, 1 with Lock Off, 1 with no MAC stored"
    assert lines["Log Level:"] == "INFO"
    assert lines["Timing:"] == ("offline after 10 min silent, identity checked every 60 min, "
                                "request timeout 3 s")
    assert lines["Packages:"].startswith("websockets ") and "zeroconf " in lines["Packages:"]
    assert all(v.isascii() and ";" not in v for v in lines.values())


def test_the_banner_without_secrets_says_the_dialog(plugin_mod):
    host = types.SimpleNamespace(stale_minutes=10, timeout=3)
    lines = dict(plugin_mod.support_banner_lines(host, []))
    assert lines["Settings From:"] == "the Configure dialog"
    assert lines["Log Level:"] == "unknown"


def test_a_missing_package_is_said(plugin_mod, monkeypatch):
    import builtins
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "zeroconf":
            raise ImportError("no zeroconf")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)
    assert plugin_mod._package_version("zeroconf") == "not installed"


# ── 4. the health summary (finding 163) ─────────────────────────────────────

@pytest.fixture
def summary(plugin_mod, monkeypatch):
    out = []
    monkeypatch.setattr(plugin_mod, "log", lambda msg, level="INFO": out.append(str(msg)))
    return out


def test_the_summary_never_asks_an_offline_device_and_shows_lock_and_hold(
        plugin_mod, monkeypatch, summary):
    off   = Dev(1, "Appliance Plug", "192.168.1.20", online=False, lock_off=True)
    known = Dev(2, "Desk Plug", "192.168.1.21", hold_firmware=True)
    fresh = Dev(3, "Lamp Plug", "192.168.1.22")
    p = _host(plugin_mod, monkeypatch, [off, known, fresh],
              {("192.168.1.22", "Shelly.GetDeviceInfo"): Resp({"ver": "2.2.0"})})
    p.last_seen = {}
    p._live_wanted = lambda dev, now=None: False
    monkeypatch.setattr(plugin_mod.time, "time", lambda: 10_000.0)
    p._fw_running = {"192.168.1.21": (9_000.0, "2.2.0", "AABBCC000002")}
    p._menu_health_summary_body()
    assert p.calls == ["http://192.168.1.22/rpc/Shelly.GetDeviceInfo"], \
        "offline: not asked; a version read a moment ago: not asked again"
    header = summary[1]
    assert "Lock" in header and "Hold" in header
    rows = {line.split()[0]: line for line in summary if line.startswith(("Appliance", "Desk",
                                                                          "Lamp"))}
    assert rows["Appliance"].split()[-4:] == ["Yes", "No", "offline", "never"]
    assert "OFFLINE" in rows["Appliance"]
    assert rows["Desk"].split()[-4:-1] == ["No", "Yes", "2.2.0"], \
        "Lock No, Hold Yes, firmware from memory"
    assert rows["Lamp"].split()[-4:-1] == ["No", "No", "2.2.0"]



def test_the_summary_asks_again_for_a_version_read_long_ago(plugin_mod, monkeypatch, summary):
    """A remembered version is used only while it is younger than
    FIRMWARE_VERSION_AGE; an older one is read again."""
    stale = Dev(2, "Desk Plug", "192.168.1.21")
    p = _host(plugin_mod, monkeypatch, [stale],
              {("192.168.1.21", "Shelly.GetDeviceInfo"): Resp({"ver": "2.3.0"})})
    p.last_seen = {}
    p._live_wanted = lambda dev, now=None: False
    now = 100_000.0
    monkeypatch.setattr(plugin_mod.time, "time", lambda: now)
    p._fw_running = {"192.168.1.21": (now - p.FIRMWARE_VERSION_AGE - 1, "2.2.0",
                                      "AABBCC000002")}
    p._menu_health_summary_body()
    assert p.calls == ["http://192.168.1.21/rpc/Shelly.GetDeviceInfo"]
    row = next(line for line in summary if line.startswith("Desk"))
    assert "2.3.0" in row and "2.2.0" not in row
