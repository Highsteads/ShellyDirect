#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin.py
# Description: Shelly Gen 2/3/4 direct-to-Indigo control plugin
#              Relay, Cover, Dimmer, RGBW, Energy Meter, Power Meter, Sensors
# Author:      CliveS & Claude Opus 5; Claude Opus 5.5 (3.18.4 - 4.3.2, 4.3.4, 4.3.6, 4.6.0, 4.6.1, 4.8.0); Claude Sonnet 5.5 (4.3.3, 4.3.5, 4.4.1, 4.7.4, 4.7.5, 4.7.7, 4.8.1); Claude Fable 5.2 (4.5.0 - 4.5.2, 4.5.4, 4.5.5, 4.5.6, 4.5.7, 4.5.8, 4.5.9, 4.5.10, 4.5.11, 4.5.12, 4.5.13, 4.5.14, 4.6.1, 4.6.2, 4.6.3, 4.7.0, 4.7.1, 4.7.2, 4.7.3)
# Date:        18-12-2026 18:10
# Version:     4.8.1
#
# Release history: docs/changelog.md in the repository.

import base64
import concurrent.futures
import contextlib
import csv
import errno
import hashlib
import http.client
import http.server
import indigo
import io
import json
import logging
import math
import os
import random
import re
import socket
import socketserver
import stat
import struct
import sys as _sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, date, timezone
from requests.auth import HTTPDigestAuth

import requests
import urllib3

# Shelly's "enhanced security" certificates come from Shelly's own authority,
# which no system trust store holds, so an HTTPS call to one cannot be
# verified. The plugin has always spoken plain HTTP to these devices on the
# LAN; unverified HTTPS is no weaker than that, and the warning urllib3 raises
# for every such call would otherwise fill the log.
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

_sys.path.insert(0, os.getcwd())
try:
    from plugin_utils import log_startup_banner
except ImportError:
    log_startup_banner = None
try:
    from plugin_utils import install_timestamp_filter
except ImportError:
    install_timestamp_filter = None
try:
    from plugin_utils import as_bool
except ImportError:
    def as_bool(value, default=False):
        """Fallback only -- plugin_utils ships in the bundle and owns the real one."""
        if isinstance(value, bool):
            return value
        if value is None or value == "":
            return default
        s = str(value).strip().lower()
        if s in ("true", "1", "yes", "on", "t"):
            return True
        if s in ("false", "0", "no", "off", "f"):
            return False
        return default

_sys.path.insert(0, "/Library/Application Support/Perceptive Automation")
# Per-key try/except so a missing single key does not blank the others.
try:
    from IndigoSecrets import INDIGO_SERVER_IP as _SECRETS_INDIGO_IP
except ImportError:
    _SECRETS_INDIGO_IP = ""
try:
    from IndigoSecrets import SHELLY_USERNAME as _SECRETS_SHELLY_USER
except ImportError:
    _SECRETS_SHELLY_USER = ""
try:
    from IndigoSecrets import SHELLY_PASSWORD as _SECRETS_SHELLY_PASS
except ImportError:
    _SECRETS_SHELLY_PASS = ""
try:
    from IndigoSecrets import SHELLY_DISCOVERY_SUBNETS as _SECRETS_SHELLY_SUBNETS
except ImportError:
    _SECRETS_SHELLY_SUBNETS = ""
try:
    # v4.8.0: a password for one Shelly, keyed by its MAC, for a house where
    # not every Shelly shares the plugin's password.
    from IndigoSecrets import SHELLY_DEVICE_PASSWORDS as _SECRETS_SHELLY_DEVICE_PASSWORDS
except ImportError:
    _SECRETS_SHELLY_DEVICE_PASSWORDS = {}


_LOG_LEVELS = {
    "DEBUG":   logging.DEBUG,
    "INFO":    logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR":   logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def _lvl(level):
    """Map a level NAME to a Python logging int.

    indigo.server.log(level=...) wants an int. A STRING is silently ignored
    and the line logs as plain Info, which hid every WARNING and ERROR raised
    through log() until this was corrected (21-07-2026).
    """
    if isinstance(level, int):
        return level
    return _LOG_LEVELS.get(str(level).upper(), logging.INFO)


def qjson(value):
    """JSON for a Shelly RPC query-string argument: compact, no spaces.

    requests encodes a space in a query value as "+", and Shelly's parser
    does not turn it back, so json.dumps' default ", " separator made every
    such argument "Missing or bad argument" (found 26-09-2026 when the price
    light's PLUGUK_UI.SetConfig was refused by all 17 plugs; RGB.Set and
    Switch.SetConfig carried the same fault).
    """
    return json.dumps(value, separators=(",", ":"))


def _days_between(from_str, to_str):
    """Whole days between two YYYY-MM-DD strings, or None if either is unusable.

    Module-level and pure on purpose: it needs no plugin state, and keeping it off
    the class means _calc_energy can be exercised against a bare stub.
    """
    try:
        d0 = date.fromisoformat(from_str)
        d1 = date.fromisoformat(to_str)
    except (ValueError, TypeError):
        return None
    return (d1 - d0).days


def _too_far_ahead(stored, today_str):
    """True when a stored energy date ("YYYY-MM-DD", or "YYYY-MM" for a month,
    read as its first day) is more than one day after today. One day ahead is
    the Mac's clock stepping back across midnight, and still counts as today.
    Further ahead, the date was written while the clock read wrong, and it is
    not trusted. An unusable date is not "ahead"."""
    stored = str(stored or "")
    if len(stored) == 7:
        stored += "-01"
    days = _days_between(today_str, stored)
    return days is not None and days > 1


def energy_state_list(today_kwh, month_kwh):
    """The energyKwhToday / energyKwhMonth state writes for a pair of figures.
    A figure that is None (no figure for that period this time) is left out,
    so the state keeps what it showed rather than taking a made-up value."""
    kv = []
    if today_kwh is not None:
        kv.append({"key": "energyKwhToday", "value": round(today_kwh, 4),
                   "uiValue": f"{today_kwh:.3f} kWh"})
    if month_kwh is not None:
        kv.append({"key": "energyKwhMonth", "value": round(month_kwh, 4),
                   "uiValue": f"{month_kwh:.3f} kWh"})
    return kv


def energy_date_list(states, today_kwh, day):
    """The energyDate write that goes with a day figure (finding 43): the
    local day (ISO "YYYY-MM-DD") that energyKwhToday belongs to. Nothing when
    no day figure is written this time (an offline device keeps its old date
    beside its old figure, so a reader can tell), and nothing when the state
    already shows that day: it is written once a day, not on every poll."""
    if today_kwh is None or not day:
        return []
    if str(states.get("energyDate") or "") == day:
        return []
    return [{"key": "energyDate", "value": day}]


# The Shelly's own error words (the `errors` list of a switch, cover, light or
# meter status), as a person says them. A word not listed is shown in quotes,
# so one added by a later firmware is seen rather than dropped.
DEVICE_ERROR_WORDS = {
    "overtemp":           "too hot",
    "overpower":          "over its power limit",
    "overvoltage":        "voltage too high",
    "undervoltage":       "voltage too low",
    "overcurrent":        "over its current limit",
    "power_meter_failure": "power meter fault",
    "phase_sequence":     "phases in the wrong order",
    "no_load":            "no load",
    "ctype_not_set":      "clamp type not set",
    "cal_abort":          "calibration stopped",
    "obstruction":        "obstruction",
    "safety_switch":      "safety switch",
    # A PM1 power meter's own words (Shelly PM1 docs, Status "errors").
    "out_of_range:voltage":   "voltage beyond what it can measure",
    "out_of_range:current":   "current beyond what it can measure",
    "out_of_range:apower":    "power beyond what it can measure",
    "out_of_range:aprtpower": "apparent power beyond what it can measure",
}

# A PM1 power meter's alarm flags (Shelly PM1 docs, Status "flags"): set when a
# reading passes a limit the user set on the Shelly (PM1 config "alarms").
METER_FLAG_WORDS = {
    "undervoltage": "voltage below its alarm level",
    "overvoltage":  "voltage above its alarm level",
    "undercurrent": "current below its alarm level",
    "overcurrent":  "current above its alarm level",
    "underpower":   "power below its alarm level",
    "overpower":    "power above its alarm level",
}

# v4.8.0: device types built from Shelly's documents and not yet seen working
# on real hardware. Creating one logs a line asking for a report.
UNPROVEN_TYPES = {
    "shellyPM": "Shelly Power Meter (Plus PM Mini, PM Mini Gen 3, Plug PM Gen 3)",
}


def unproven_type_note(type_id, name):
    """The one INFO line for a newly created device of a type not yet proven
    on real hardware, or None for any other type."""
    label = UNPROVEN_TYPES.get(type_id)
    if not label:
        return None
    return (f'"{name}" is a {label}. This device type was built from Shelly\'s '
            f"documents and has not yet been proven on a real one. If it works for "
            f"you, or does not, please say so on the plugin's GitHub page "
            f"(github.com/Highsteads/ShellyDirect/issues), so it can be marked as proven.")


def device_errors_phrase(errors, table=None):
    """The deviceErrors text for the `errors` list of a status (finding 156):
    the words joined with commas and "and", "" when the list is empty. None
    when `errors` is not a list at all, which says nothing either way.
    `table` is the word map (DEVICE_ERROR_WORDS unless given)."""
    if not isinstance(errors, list):
        return None
    table = DEVICE_ERROR_WORDS if table is None else table
    words = []
    for raw in errors:
        word = str(raw).strip()
        if not word:
            continue
        shown = table.get(word.lower(), f'"{word}"')
        if shown not in words:
            words.append(shown)
    if len(words) <= 1:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"


class EnergyFigures(tuple):
    """(today_kwh, month_kwh) from _calc_energy, with .day: the local day
    those figures belong to, read under the same take of the energy lock."""

    def __new__(cls, today_kwh, month_kwh, day):
        figures = super().__new__(cls, (today_kwh, month_kwh))
        figures.day = day
        return figures


def energy_figures_day(host, dev_id, figures):
    """The day to write as energyDate beside `figures`: the day _calc_energy
    returned with them, or, for figures that carry none, the recorded day."""
    day = getattr(figures, "day", None)
    return day if day else energy_figure_day(host, dev_id)


def energy_figure_day(host, dev_id):
    """The local day the energy figures just worked out for this device
    belong to (energyDate, finding 43): the day _calc_energy recorded with
    them, so a figure read just before midnight is not dated the next day.
    Never a day after today (a clock stepping back), and today when no day
    is recorded yet."""
    today = str(_today())
    data  = getattr(host, "energy_data", None)
    lock  = getattr(host, "_energy_lock", None) or contextlib.nullcontext()
    with lock:
        entry = data.get(str(dev_id)) if isinstance(data, dict) else None
        day = str(entry.get("last_kwh_date") or "") if isinstance(entry, dict) else ""
    if len(day) != 10 or day > today:
        return today
    return day


# ---------------------------------------------------------------------------
# Energy carried across a counter reset (v4.7.0).
#
# A Shelly's lifetime counter can start again from zero (why is not known
# to the plugin, and none has been seen doing it here). The two-strike rule
# confirms it, and the baselines then move to the new low total. What today
# and this month had reached before the reset is kept beside them, in Wh,
# as day_carry_wh and month_carry_wh in the device's energy entry, so each
# figure is
#     carry + (total - baseline)
# and carries on instead of starting again at 0. A carry is dropped wherever
# its period starts a new baseline: the day's at the day's turn, the month's
# at the month's.
#
# Built from arithmetic, not yet proven on a real counter reset.
# ---------------------------------------------------------------------------
ENERGY_CARRY_KEYS = ("day_carry_wh", "month_carry_wh")


def energy_carry_wh(entry, key):
    """A carry from an energy entry, in Wh. 0.0 when the key is absent (every
    file written before v4.7.0), and 0.0 for anything that is not a finite
    number above zero: text, a bool, NaN, infinity or an integer above the
    largest float, from a damaged file. A
    carry is only ever added to a figure, so an unreadable one adds nothing."""
    value = entry.get(key) if isinstance(entry, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        if not math.isfinite(value) or value <= 0:
            return 0.0
        return float(value)
    except OverflowError:
        # v4.7.4: an integer above the largest float, typed in by hand.
        return 0.0


def set_energy_carry(entry, key, wh):
    """Keep a carry in the entry, or drop the key when there is nothing to
    carry, so an entry that never saw a reset stays exactly as it was."""
    if (isinstance(wh, (int, float)) and not isinstance(wh, bool)
            and math.isfinite(wh) and wh > 0):
        entry[key] = float(wh)
    else:
        entry.pop(key, None)


def stored_energy_number(value):
    """A number read back from the energy file (a baseline, a reading, a
    time), as a float. None for anything that is not a finite number at or
    above zero: text, null, a bool, a list, NaN or infinity, a negative, or
    an integer too long for a float, from a damaged or hand-edited file. The carries' own test, without
    turning the unreadable into 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        if not math.isfinite(value) or value < 0:
            return None
        return float(value)
    except OverflowError:
        # v4.7.3: an integer above the largest float (about 1.8e308, typed
        # into the file by hand). math.isfinite raises on it, and that stopped
        # the whole poll for the device, on/off and power included.
        return None


# The numbers an energy entry is worked out from. pending_reset_wh is only
# tested for being there, provisional_wh is read through stored_energy_number
# where it is used, and the carries go through energy_carry_wh.
ENERGY_NUMBER_KEYS = ("day_baseline_wh", "month_baseline_wh", "last_total_wh",
                      "last_today_kwh", "last_month_kwh")


def drop_unreadable_energy_numbers(entry):
    """Take out of an energy entry each number that stored_energy_number
    cannot read (v4.7.5), so that it is then treated as one that was never
    there. True when anything was taken out."""
    bad = [key for key in ENERGY_NUMBER_KEYS
           if key in entry and stored_energy_number(entry[key]) is None]
    for key in bad:
        del entry[key]
    return bool(bad)


def reset_step_is_a_climb(undo, total_wh, max_w, now):
    """True when a reading at or above a believed reset's old day baseline
    is a new counter climbing there, False when it is the old total coming
    back (v4.7.2). `undo` is the reset's undo record, `max_w` the most the
    device can draw and `now` the wall clock.

    The step is measured from the record's own copy of the last reading
    taken (seen_wh) over the time since it (seen_ts). It is a glitch when it
    is MORE than the device could have drawn in that time, and the time is
    never taken as under RESET_CLIMB_MIN_S.

    With no usable time (a record written by 4.7.0 or 4.7.1, or a damaged
    one) the time is RESET_CLIMB_MIN_S, and a time ahead of now (the clock
    stepped back) comes to the same through the floor. With no usable last
    reading, or one above this reading (a counter does not fall), the step
    is the whole reading. So a record from before this rule is still undone
    as 4.7.1 undid it."""
    seen_wh = stored_energy_number(undo.get("seen_wh"))
    step_wh = total_wh if seen_wh is None or seen_wh > total_wh else total_wh - seen_wh
    seen_ts = stored_energy_number(undo.get("seen_ts"))
    since_s = RESET_CLIMB_MIN_S if seen_ts is None else max(now - seen_ts, RESET_CLIMB_MIN_S)
    return step_wh <= max_w * since_s / 3600.0


def energy_figure_kwh(entry, period, total_wh):
    """One period's figure in kWh ("day" or "month") from a lifetime total:
    what the counter has added since the period's baseline, plus the
    period's carry. Never below the carry: a total read a little under the
    baseline adds nothing, it does not take the carried use away."""
    baseline = entry.get(f"{period}_baseline_wh", total_wh)
    return (energy_carry_wh(entry, f"{period}_carry_wh")
            + max(0.0, total_wh - baseline)) / 1000.0


def device_errors_list(host, dev, data):
    """The deviceErrors write for a whole status reply (finding 156), or []
    when it reads the same as now. The Shelly's own `errors` list (a plug cut
    by its own protection) as plain words, blank when there are none. One
    line when an error appears, and one when it clears. A status that is not
    a table, or whose `errors` is not a list, says nothing and changes
    nothing."""
    if not isinstance(data, dict):
        return []
    phrase = device_errors_phrase(data.get("errors", []))
    if phrase is None:
        return []
    shown = str(dev.states.get("deviceErrors") or "")
    if phrase == shown:
        return []
    if phrase:
        log(f'[{dev.name}] the Shelly reports a fault: {phrase}', level="WARNING")
    else:
        log(f'[{dev.name}] the Shelly reports no fault now (it reported: {shown})')
    return [{"key": "deviceErrors", "value": phrase}]


def _today():
    """Today's local date. The one place the energy code reads the clock, so a
    test can pin it (midnight, the clock-change nights, a far time zone)."""
    return date.today()


def _corrupt_copy_path(path, today_str):
    """A free name beside `path` for keeping an unreadable file aside."""
    candidate = f"{path}.corrupt-{today_str}"
    n = 2
    while os.path.exists(candidate):
        candidate = f"{path}.corrupt-{today_str}-{n}"
        n += 1
    return candidate


def log(message, level="INFO"):
    indigo.server.log(f"[{datetime.now().strftime('%H:%M:%S.%f')[:-3]}] {message}", level=_lvl(level))


PLUGIN_ID    = "com.clives.indigoplugin.shellydirect"

# v3.18.4: states that change on nearly every poll and carry no history worth
# keeping. SQL Logger reads the comma-separated `sqlLoggerIgnoreStates` shared
# prop, case-insensitively.
SQL_LOGGER_CHURN_STATES = ("countsOnTime", "sysUptime", "wifiRssi")
# v4.8.0: and per type, the readings that move on nearly every poll and say
# nothing worth a history row. Mains frequency wanders by a hundredth of a
# hertz all day.
SQL_LOGGER_CHURN_BY_TYPE = {"shellyPM": ("frequencyHz",)}


def sql_logger_churn_states(type_id):
    """The states a device of this type keeps out of SQL Logger's history."""
    return SQL_LOGGER_CHURN_STATES + SQL_LOGGER_CHURN_BY_TYPE.get(type_id, ())


def merge_sql_logger_ignore(existing, extra=SQL_LOGGER_CHURN_STATES):
    """Return the new sqlLoggerIgnoreStates value, or None when nothing changes.

    Keeps every entry the user already listed, in their order, and appends the
    missing churn states. "*" (ignore the whole device) is left as it is.
    """
    current = [t.strip() for t in str(existing or "").split(",") if t.strip()]
    if len(current) == 1 and current[0] == "*":
        return None
    have = {t.lower() for t in current}
    missing = [t for t in extra if t.lower() not in have]
    if not missing:
        return None
    return ", ".join(current + missing)
WEBHOOK_PORT = 8178   # Plugin-owned HTTP listener
VAR_FOLDER   = "ShellyDirect"
HISTORY_DAYS = 30     # Rolling daily energy history retained per device
STALE_BANK_MAX_DAYS = 2   # Don't bank an in-place day rollover as history if the
                          # baseline is older than this — a device offline for weeks
                          # would otherwise write months of kWh as one day's row.
ENERGY_JITTER_WH = 50.0   # v4.3.2: a reading this close BELOW the day baseline is
                          # an older status, not a counter reset. The midnight reset
                          # reads the plug directly; the next poll can use a status
                          # a little older than that, so it lands a few tenths of a
                          # Wh below (measured 27-29 Sep: 0.0-0.5 Wh on 5-6 plugs a
                          # night). 50 Wh is a minute of a 3 kW load. A real reset
                          # or a phantom zero falls much further and still gets two
                          # strikes.
ENERGY_FIRST_AGREE_WH = 1000.0   # a second reading this close above a first-ever
                                 # reading of 0 agrees with it (a new counter that
                                 # really started at 0: 1 kWh is 20 minutes of a
                                 # 3 kW load). Further above, the 0 was a phantom
                                 # and the lifetime total becomes the baseline.
RESET_UNDO_EXTRA_DAYS = 1   # v4.7.1: the undo record of a believed counter reset
                            # lives through the day the reset was believed and this
                            # many days after it. One, so a glitch that straddles
                            # midnight (believed at 23:59, the true total back at
                            # 00:01) is still undone. No more, so a real reset is
                            # never undone by the new counter climbing past the old
                            # baseline days later.
# v4.7.2: telling a glitch coming back from a new counter climbing. A reading
# at or above the old day baseline in the undo record used to undo the reset
# whatever it was, and after a REAL reset a new counter reaches that figure
# simply by climbing. A glitch comes back in ONE reading. A new counter gets
# there no faster than the device can draw. So the step from the reading
# before is set against the most the device could have drawn in the time
# between the two: a bigger step is a glitch (undo), anything else is a climb
# (the reset was real, and the record is dropped).
RESET_CLIMB_MAX_W = 10000.0      # the most a relay or plug channel is taken to
                                 # draw. A 16 A channel is under 4 kW, so this is
                                 # headroom, not a rating.
RESET_CLIMB_MAX_EM_W = 300000.0  # and an energy meter: three 400 A clamps at
                                 # 230 V are 276 kW.
RESET_CLIMB_MIN_S = 120.0        # the time between two readings is never taken
                                 # as less than this. A Shelly can add its energy
                                 # in lumps, and two readings can arrive a second
                                 # apart (the poll thread and the link thread).
ENERGY_SAVE_MIN_SECS = 300   # energy_data.json is saved at most this often when
                             # a baseline changes during the day, as well as at
                             # midnight and shutdown, so a crash loses minutes of
                             # baseline changes, not a day.

# Webhook repair backoff: after this many consecutive health-check repairs that
# fail to "stick" (device unreachable mid-write, or a duplicate record clobbering
# them), stop the noisy delete/create/fail dance and stay quietly poll-only until
# the device next polls successfully (which resets the counter via _mark_online).
MAX_WEBHOOK_REPAIR_FAILS = 3

# A device that is unreachable at the MOMENT webhooks are configured is not a
# fault — it is the ordinary race of a plug that has just appeared, or one that
# blinks out between the health check's reachability probe and the configure
# that follows it. _check_webhook_health already backs off exactly this way
# before it complains that a repair has not held; this is the same rule applied
# to the transport failure underneath, which used to shout on the very first
# try. Below the threshold the failure is a debug line and the health check
# simply tries again; at it, the device really has not come back and is worth
# saying so once.
MAX_WEBHOOK_SETUP_FAILS = 3

# ---------------------------------------------------------------------------
# Identity (v3.16.0)
#
# The MAC is the identity; the IP is only the transport. The Indigo Mac sits on
# a different subnet from the Shellys, so a MAC can never be used to REACH one —
# but mDNS crosses the VLAN here (proven by ESPHomeBridge), which is enough to
# turn a MAC back into a current address.
#
# Both service types must be browsed. Gen2+ devices advertise _shelly._tcp with
# an instance name like "shellypluspluguk-aabbcc000013"; Gen1 devices advertise
# _http._tcp with names like "shelly1-AABBCC000014" and "shellyuni-AABBCC000015".
# Browsing only one of them leaves half the fleet unfindable.
# ---------------------------------------------------------------------------
MDNS_SERVICE_TYPES        = ["_shelly._tcp.local.", "_http._tcp.local."]
MDNS_REFRESH_INTERVAL     = 300    # seconds between forced re-browses
MAC_VERIFY_MINUTES        = 60     # default gap between identity re-checks
IDENTITY_RELOCATE_THROTTLE = 600   # seconds between relocation attempts (offline device)
IDENTITY_CONFIRM_THROTTLE = 60     # seconds between confirm requests at a new address
# An mDNS entry is refreshed only when the browser starts or is restarted (at
# most every MDNS_REFRESH_INTERVAL, and only after a lookup misses), not on
# every re-announcement, so a healthy Shelly's entry can be hours old. Accept
# Replaced Shellys trusts an entry younger than this as proof that the old
# Shelly is still on the network; an older one is checked by reading the MAC
# at its address first.
MDNS_TRUST_SECS           = 1800
SENDER_MAC_TTL            = 300     # a MAC read at a webhook sender's address is kept 5 min
BOUND_SET_SECS            = 5       # the sign-in's set of bound addresses is kept 5 s
# Said when a Shelly with a password cannot be identified without its sign-in
# (AUDIT-P6a N1). The sign-in goes only to the address of a device, so adding
# it by hand is how it gets one.
SIGN_IN_NEEDED = ("has a password set, so it cannot be identified without its "
                  "sign-in, and the sign-in is sent only to the address of a "
                  "device. Add it by hand with its address (New Device, Shelly "
                  "Direct) -- skipped")
# How long after the identity check on a returning device's first poll that
# check still counts, so _mark_online does not ask for the MAC again.
IDENTITY_RETURN_FRESH     = 120


def normalise_mac(value):
    """Reduce a MAC to bare upper-case hex, or "" if it is not one.

    Shelly reports "AABBCC000011" over RPC and "aabbcc000013" in its mDNS name,
    and a user may have typed "aa:bb:cc:00:00:11" into the device dialog. All
    three must compare equal.
    """
    if not value:
        return ""
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", str(value)).upper()
    return cleaned if len(cleaned) == 12 else ""


def mac_from_instance(instance):
    """Pull the MAC out of an mDNS instance name, or "" if there isn't one.

    Shelly names its advertisements "<model>-<mac>", e.g.
    "shellypluspluguk-aabbcc000013" or "shelly1-AABBCC000014". Anything that is
    not a Shelly is ignored, which matters for _http._tcp — every printer and
    web server on the LAN advertises there too.
    """
    if not instance:
        return ""
    name = str(instance).split(".")[0].strip()
    if not name.lower().startswith("shelly"):
        return ""
    if "-" not in name:
        return ""
    return normalise_mac(name.rsplit("-", 1)[1])


def _txt_value(properties, key):
    """One TXT record value as text, whichever way zeroconf hands it over."""
    if not properties:
        return ""
    raw = properties.get(key)
    if raw is None:
        raw = properties.get(key.encode("utf-8"))
    if raw is None:
        return ""
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8", "ignore")
        except Exception:
            return ""
    return str(raw)


def mac_from_mdns(name, properties=None):
    """The MAC of a Shelly advertisement, or "" if it is not one.

    Live survey of this estate (21-07-2026) — what the records actually contain:
      * Gen1 (_http._tcp) carries TXT id=shelly1-AABBCC000014, matching its name.
      * Gen2+ (_shelly._tcp and _http._tcp) carries only gen/app/ver, so the MAC
        comes from the default instance name shellypluspluguk-aabbcc000013.
      * Gen2+ ALSO advertises a second _shelly._tcp record under the user's own
        name ("Desk Lamp Plug") with no MAC anywhere. That one yields nothing,
        which costs nothing: the same device's default-named record carries it.
      * Cameras and other kit on _http._tcp publish a TXT 'mac' of their own, so
        a TXT MAC is only trusted on a record that is already named like a Shelly.
    """
    ident = mac_from_instance(_txt_value(properties, "id"))
    if ident:
        return ident
    name_mac = mac_from_instance(name)
    if not name_mac:
        return ""
    return normalise_mac(_txt_value(properties, "mac")) or name_mac


# ---------------------------------------------------------------------------
# Webhook ownership (v3.19.0)
#
# Every webhook this plugin installs points at its own listener and carries the
# Indigo device id it reports for. A hook on a Shelly is ours to remove when it
# no longer belongs there: its device is gone, it points at an old server
# address or port, or its device lives on a DIFFERENT Shelly. The last case was
# live on 26-09-2026 — one plug still carried another plug's hooks from
# the July address clash, because the old rule only
# removed a hook whose device no longer existed at all.
# ---------------------------------------------------------------------------
_HOOK_DEVID_RE = re.compile(r"[?&]devId=(\d+)(?:&|$)")


def hook_dev_id(url):
    """The Indigo device id a plugin webhook URL carries, or None."""
    m = _HOOK_DEVID_RE.search(str(url or ""))
    return int(m.group(1)) if m else None


def is_plugin_hook_url(url):
    """True for a URL this plugin installs (switch/input/cover/light or BLU)."""
    u = str(url or "")
    return "/shellyEvent?" in u or "/shellyBluEvent?" in u


def _hook_host_port(url):
    try:
        parts = urllib.parse.urlsplit(str(url))
        return (parts.hostname or ""), (parts.port or 80)
    except ValueError:
        return "", 0


def stale_hook_reason(url, this_ip, devices_by_id, server_ip="", port=0):
    """Why a plugin webhook URL on the Shelly at `this_ip` no longer belongs
    there, or "" when it does (or when it is not one of ours at all).

    devices_by_id maps each live device of this plugin to (type_id, ip).
    Pure, so every rule is tested without a network.
    """
    if not is_plugin_hook_url(url):
        return ""                                   # never touch a foreign hook
    dev_id = hook_dev_id(url)
    if dev_id is None:
        return "carries no device id"
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(str(url)).query)
    except ValueError:
        # A URL that cannot be parsed (a broken IPv6 host, say) is left alone,
        # as before 4.5.11: judging it would raise out of the whole configure.
        return ""
    if query.get("type") == ["cover_change"] and "event" not in query:
        # Earlier versions gave all three cover events this one URL. Only a
        # cover ever had it.
        return "an old cover webhook, now one for each cover event"
    if server_ip and port:
        host, hport = _hook_host_port(url)
        if host and (host != server_ip or hport != int(port)):
            return f"points at {host}:{hport}, not {server_ip}:{port}"
    owner = devices_by_id.get(dev_id)
    if owner is None:
        return f"device {dev_id} no longer exists"
    owner_type, owner_ip = owner
    if ("/shellyBluEvent?" in str(url)) != (owner_type in BLU_TYPES):
        return f"device {dev_id} is not that kind of device"
    if owner_ip and this_ip and owner_ip != this_ip:
        return f"belongs to device {dev_id}, which is at {owner_ip}"
    return ""


def live_devices_by_id(host):
    """{device id: (type id, address)} for the stale-hook rule. A channel
    being moved by _follow_sender counts as at its new address already
    (AUDIT-P8 N4), so a sibling's restart there does not remove its hooks in
    the moment before its own address is written."""
    moving = getattr(host, "_moving_to", None) or {}
    return {d.id: (d.deviceTypeId,
                   moving.get(d.id) or d.pluginProps.get("ip_address", "").strip())
            for d in indigo.devices.iter("self")}


def classify_hooks(hooks, this_ip, wanted_urls, devices_by_id, server_ip="", port=0):
    """Sort a Webhook.List into what to delete and which wanted URLs exist.

    Returns (delete, have_urls): delete is [(hook_id, reason)], have_urls the
    wanted URLs already present. A hook carrying a wanted URL is kept, unless
    it is an exact copy (same event, component and URLs) of one already kept.
    A hook is removed as stale only when EVERY URL in it is a plugin URL that
    no longer belongs on this Shelly. Pure, so it is tested without a network.
    """
    delete, have_urls, seen = [], set(), set()
    for hook in hooks or []:
        urls = list(hook.get("urls", []) or [])
        key  = (hook.get("event"), hook.get("cid"), tuple(urls))
        ours = bool(urls) and all(is_plugin_hook_url(u) for u in urls)
        wanted_here = [u for u in urls if u in wanted_urls]
        if not wanted_here and ours:
            reasons = [stale_hook_reason(u, this_ip, devices_by_id, server_ip, port)
                       for u in urls]
            if all(reasons):
                delete.append((hook.get("id"), reasons[0]))
                continue
        if ours and key in seen:
            delete.append((hook.get("id"), "duplicate of another webhook"))
            continue
        seen.add(key)
        have_urls.update(wanted_here)
    return delete, have_urls


def webhook_target_summary(label, hooks, server_ip, port):
    """One plain line for Test Shelly Connection (finding 125): whether this
    plugin's webhooks on a Shelly point at this Mac. `hooks` is the Shelly's
    Webhook.List. A Shelly with none, or with hooks to another address, is
    said plainly: it is information, not a failure. Hooks that are not this
    plugin's are not counted. Pure, so it is tested without a network."""
    here, away = 0, {}
    for hook in hooks or []:
        if not isinstance(hook, dict):
            continue
        for url in hook.get("urls", []) or []:
            if not is_plugin_hook_url(url):
                continue
            host, hport = _hook_host_port(url)
            if server_ip and host == server_ip and hport == int(port or 0):
                here += 1
            else:
                where = f"{host}:{hport}" if host else "an address that cannot be read"
                away[where] = away.get(where, 0) + 1
    total = here + sum(away.values())
    if not total:
        return f"{label} has no webhooks from this plugin."
    if not server_ip:
        return (f"{label} has {count_words(total, 'webhook')} from this plugin, but no "
                f"Indigo server address is set to compare them with.")
    mac = f"this Mac ({server_ip}:{port})"
    if not away:
        verb = "points" if here == 1 else "point"
        return f"{label}: {'its' if here == 1 else 'all'} {count_words(here, 'webhook')} {verb} at {mac}."
    n_away = sum(away.values())
    verb = "points" if n_away == 1 else "point"
    line = (f"{label}: {count_words(n_away, 'webhook')} {verb} at "
            f"{join_names(sorted(away))}, not {mac}")
    if here:
        line += f", and {count_words(here, 'webhook')} at {mac}"
    return line + "."


def state_type_code(value):
    """One-letter type for a dynamic state: b(ool), n(umber) or s(tring)."""
    if isinstance(value, bool):
        return "b"
    if isinstance(value, (int, float)):
        return "n"
    return "s"


def parse_seen_keys(csv_text, is_valid=None):
    """{key: type code or None} from the seenDynamicKeys prop.

    Entries are "key:t" from v3.19.0 and a bare "key" before it.
    """
    out = {}
    for item in str(csv_text or "").split(","):
        item = item.strip()
        if not item:
            continue
        key, _sep, code = item.partition(":")
        key = key.strip()
        if not key or (is_valid and not is_valid(key)):
            continue
        out[key] = code if code in ("b", "n", "s") else None
    return out


def format_seen_keys(seen):
    """The seenDynamicKeys prop text for {key: type code or None}."""
    return ",".join(k if not seen[k] else f"{k}:{seen[k]}" for k in sorted(seen))


# ---------------------------------------------------------------------------
# Plain-English helpers (v3.20.0) — log lines and notifications are written
# for people: counts in words, lists joined with "and".
# ---------------------------------------------------------------------------
_NUMBER_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven",
                 "eight", "nine", "ten", "eleven", "twelve")


def count_words(n, noun, plural=None):
    """'one device', 'four devices', '23 devices'."""
    word = _NUMBER_WORDS[n] if 0 <= n < len(_NUMBER_WORDS) else str(n)
    return f"{word} {noun if n == 1 else (plural or noun + 's')}"


def sentence_start(text):
    """Capital first letter only -- str.capitalize() lower-cases the rest,
    which turns "four Shelly devices" into "Four shelly devices"."""
    return text[:1].upper() + text[1:]


def join_names(names):
    """'a', 'a and b', 'a, b and c'."""
    names = [str(n) for n in names]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def short_name_list(names, limit=4):
    """join_names, cut to `limit` names: 'a, b, c, d and four more'."""
    names = [str(n) for n in names]
    if len(names) <= limit:
        return join_names(names)
    rest = len(names) - limit
    word = _NUMBER_WORDS[rest] if rest < len(_NUMBER_WORDS) else str(rest)
    return ", ".join(names[:limit]) + f" and {word} more"


# ---------------------------------------------------------------------------
# Firmware versions
#
# A Shelly keeps what its own daily look at Shelly's servers found in
# sys.available_updates: {} when nothing is offered, {"beta": {...}} when only
# a beta is, {"stable": {"version": "2.3.0"}} for a release. The block alone
# does not mean an update is waiting. Only a stable version strictly newer
# than the one the device runs counts, and the two are compared as numbers.
# ---------------------------------------------------------------------------
_PLAIN_VERSION = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,9}){0,7}")


def firmware_version_key(text):
    """'2.10.0' -> (2, 10, 0). None for anything that is not plain dotted
    numbers (a beta tag, text, nothing at all), so that such a version is
    never ranked by guesswork."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not _PLAIN_VERSION.fullmatch(text):
        return None
    return tuple(int(part) for part in text.split("."))


def firmware_is_newer(offered, running):
    """True only when both are plain versions and `offered` is the greater,
    number by number: 2.10.0 is newer than 2.9.0, 2.2.0 is not newer than
    2.2.0, and 2.0.3 is not newer than 2.2.0."""
    new, old = firmware_version_key(offered), firmware_version_key(running)
    if new is None or old is None:
        return False
    width = max(len(new), len(old))
    return (new + (0,) * (width - len(new))) > (old + (0,) * (width - len(old)))


_TAGGED_VERSION = re.compile(r"([0-9]{1,9}(?:\.[0-9]{1,9}){0,7})"
                             r"([-+._~]?[A-Za-z][A-Za-z0-9.+_~-]{0,31})?")


def firmware_version_parts(text):
    """'2.3.0-beta1' -> ((2, 3, 0), '-beta1') and '2.3.0' -> ((2, 3, 0), '').
    None for anything that does not start with dotted numbers, or whose tail
    is not one short tag that starts with a letter (a build id, a path)."""
    if not isinstance(text, str):
        return None
    found = _TAGGED_VERSION.fullmatch(text.strip())
    if not found:
        return None
    return tuple(int(part) for part in found.group(1).split(".")), found.group(2) or ""


def offer_is_newer(offered, running):
    """Whether an update offered by Shelly.CheckForUpdate is newer than
    `running`: True, False, or None when the two cannot be compared.

    The leading numbers decide first: 2.3.0-rc1 is newer than 2.2.0 and
    than 2.2.2-beta1, and 2.2.0 is not newer than 2.3.0-beta1. With the same
    numbers, a plain version is newer than one with a tag (2.3.0 over
    2.3.0-beta1, a pre-release of it) and a tagged one is not newer than the
    plain one. The same text is not newer. Two different tags on the same
    numbers cannot be ranked (rc2 and beta1 are words, not numbers), and nor
    can a version that does not start with numbers: both are None. None is
    not a yes: a Shelly lists versions that are not newer than the one it
    runs, so its offer alone is not believed and nothing is installed."""
    new, old = firmware_version_parts(offered), firmware_version_parts(running)
    if new is None or old is None:
        return None
    width = max(len(new[0]), len(old[0]))
    ours   = new[0] + (0,) * (width - len(new[0]))
    theirs = old[0] + (0,) * (width - len(old[0]))
    if ours != theirs:
        return ours > theirs
    if new[1] == old[1]:
        return False
    if new[1] and old[1]:
        return None
    return not new[1]


def not_compared_sentence(name, offered, running):
    """Why a hand-started update left a Shelly alone when the version on
    offer and the one it runs cannot be compared. Shown as text, cut short
    and in ASCII, because either may be anything at all."""
    return (f"{name} was not updated, because the version on offer "
            f"({ascii(str(offered))[1:-1][:24]}) cannot be compared with the version "
            f"it runs ({ascii(str(running))[1:-1][:24]})")


def firmware_offer(available_updates, running):
    """What sys.available_updates offers a device that runs `running`.

    The stable version, when it is strictly newer. "" when nothing newer is
    offered: no stable entry (an empty block, or a beta alone), a stable
    version that is not newer, or one that is not plain numbers. None when
    it cannot be decided: the block is missing, or a stable version is
    listed and the running version is not known. A beta never counts."""
    if not isinstance(available_updates, dict):
        return None
    stable  = available_updates.get("stable")
    version = stable.get("version") if isinstance(stable, dict) else None
    if firmware_version_key(version) is None:
        return ""
    if firmware_version_key(running) is None:
        return None
    return version.strip() if firmware_is_newer(version, running) else ""


def rpc_refusal(body):
    """The message of a Shelly RPC error body ({"code": ..., "message": ...}),
    or "" when the body is not one. A refusal can arrive with HTTP 200."""
    if isinstance(body, dict) and "code" in body:
        return str(body.get("message") or f"error {body.get('code')}")
    return ""


RAISE_REASON_MAX = 200


def raise_with_reason(resp):
    """resp.raise_for_status(), but a Shelly that refuses with an error status
    usually says why in the body ({"code": ..., "message": "Not committed"}):
    raise with its own words when there are any, so the log sentence names
    the reason rather than "500 Server Error ... for url ..."."""
    status = getattr(resp, "status_code", 200)
    if isinstance(status, int) and status >= 400:
        try:
            reason = rpc_refusal(resp.json())
        except Exception:
            reason = ""
        if reason:
            # The Shelly's own words, on one line and cut to about 200
            # characters: they go into a log sentence.
            reason = " ".join(reason.split())
            if len(reason) > RAISE_REASON_MAX:
                reason = reason[:RAISE_REASON_MAX - 3].rstrip() + "..."
            raise RuntimeError(reason)
    resp.raise_for_status()


def firmware_box_key(props):
    """A stable name for one physical Shelly: its MAC, or its address when
    no MAC is stored yet."""
    mac = normalise_mac(props.get("mac_address", ""))
    return mac or f"ip:{str(props.get('ip_address', '') or '').strip()}"


def parse_announced_firmware(raw):
    """{box key: version} from the saved text, or {} when it is not that."""
    try:
        data = json.loads(raw) if isinstance(raw, str) and raw else {}
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, str)}


FIRMWARE_NOTICE_MAX = 1024     # Pushover cuts a longer message without saying so


def firmware_notice(waiting, limit=FIRMWARE_NOTICE_MAX):
    """(title, body) of the new-firmware notice, written for a person.

    `waiting` is a list of (device name, running version, offered version).
    Devices are grouped by the version offered. When the names would take
    the body past `limit`, each list is cut to its first few names and a
    count of the rest."""
    groups = {}
    for name, running, offered in waiting:
        groups.setdefault(offered, []).append((str(name), running))
    ordered = sorted(groups, key=lambda v: (firmware_version_key(v) or (), v))
    total   = sum(len(members) for members in groups.values())
    title   = f"New Shelly firmware for {count_words(total, 'device')}"
    several = len(ordered) > 1
    ending  = (f" To install {'them' if several else 'it'}, use Plugins, Shelly Direct, "
               f"Update Firmware on All Devices. This notice is not repeated.")

    def _body(cut):
        lines = []
        for offered in ordered:
            members = sorted(groups[offered], key=lambda member: member[0])
            names   = [name for name, _run in members]
            runs    = {str(run or "") for _name, run in members}
            verb    = "is" if len(names) == 1 else "are"
            on      = (f"on {next(iter(runs))}" if len(runs) == 1 and "" not in runs
                       else "on an older version" if len(names) == 1
                       else "on older versions")
            listed  = join_names(names) if cut is None else short_name_list(names, cut)
            lines.append(f"Firmware {offered} is ready for {listed}, which {verb} {on}.")
        return lines

    lines = _body(None)
    for cut in (12, 8, 6, 4, 3, 2, 1):
        if len(" ".join(lines) + ending) <= limit:
            break
        lines = _body(cut)
    body = " ".join(lines) + ending
    if len(body) <= limit:
        return title, body
    # Still too long (many versions on offer at once): keep whole sentences,
    # say how many versions are left out, and keep the ending.
    for keep in range(len(lines) - 1, 0, -1):
        rest = len(lines) - keep
        more = (f" There {'is' if rest == 1 else 'are'} "
                f"{count_words(rest, 'more version')} as well.")
        body = " ".join(lines[:keep]) + more + ending
        if len(body) <= limit:
            return title, body
    # One sentence alone is longer than the limit: end at its last whole name.
    first = lines[0][:max(0, limit - len(ending) - 1)]
    first = first[:first.rfind(",")] if "," in first else first
    return title, (first.rstrip(" ,") + "." + ending)[:limit]


# ---------------------------------------------------------------------------
# Who switched it (v3.20.0)
#
# Switch.GetStatus reports `source` (what last changed the output) and, from
# firmware 2.0.0, the `tag` the last command carried. The plugin tags its own
# commands "indigo", so a change can be put down to Indigo, the device's own
# button, the Shelly app, a timer, a power cut and so on.
# ---------------------------------------------------------------------------
COMMAND_TAG = "indigo"

_SOURCE_LABELS = {
    "button":   "the button on the device",
    "switch":   "the switch wired to the device",
    "input":    "the switch wired to the device",
    "shc":      "the Shelly app",
    "cloud":    "the Shelly app",
    "timer":    "the device's own timer",
    "init":     "the device starting up",
    "loopback": "a script on the device",
    "script":   "a script on the device",
    "schedule": "a schedule on the device",
    "limit_switch": "a safety limit on the device",
}


def switch_source_label(source, tag=""):
    """Who changed a switch, in words. An unknown source is shown in quotes
    rather than dropped, so a new one surfaces instead of vanishing."""
    src = str(source or "").strip()
    key = src.lower()
    # v4.5.2: the Shelly keeps the tag of the last command, so a relay that
    # Indigo turned on and its own timer turned off still carries "indigo".
    # A source that names the device itself (or the Shelly app) is believed
    # before the tag (measured 28-11-2026 on a Plus Plug UK, firmware 2.2.0).
    if key in _SOURCE_LABELS:
        return _SOURCE_LABELS[key]
    if str(tag or "") == COMMAND_TAG:
        return "Indigo"
    if not src:
        return ""
    if key in ("http_in", "ws_in", "http", "rpc", "mqtt", "udp"):
        return "another app on the network"
    return f'"{src}"'


# v4.5.2: what the three timer states read once the timer is over. The Shelly
# reports timer_started_at, timer_duration and timer_type only while a timer
# runs; when it ends they arrive as null (live link) or are left out (poll),
# and neither was ever written, so the states kept the last timer's values.
TIMER_STATE_CLEARS = {"timerDuration": 0, "timerStartedAt": 0, "timerType": ""}


def ended_timer_clears(data, states):
    """State writes that clear a finished timer, or [] when there is nothing
    to clear. Only a message that reports the switch itself ('output') can
    say no timer is running; a power-only push says nothing either way. A
    device that never ran a timer has no such states and gains none."""
    if not isinstance(data, dict) or "output" not in data:
        return []
    if data.get("timer_started_at") is not None:
        return []
    return [{"key": key, "value": blank}
            for key, blank in TIMER_STATE_CLEARS.items()
            if key in states and states[key] not in (blank, None, "")]


# ---------------------------------------------------------------------------
# Did a command reach the Shelly?
#
# A command is sent a second time only when the first provably never reached
# the device. A read timeout, or a connection lost after the request went out,
# means the Shelly may already have obeyed, and the plugin cannot know which
# relays switch themselves back (an auto-off set on the device, a door or gate
# pulse, On For Seconds): sent again, such a relay acts twice.
# ---------------------------------------------------------------------------
_NEVER_CONNECTED_ERRNOS = frozenset(
    getattr(errno, name)
    for name in ("ECONNREFUSED", "EHOSTDOWN", "EHOSTUNREACH", "ENETUNREACH")
    if hasattr(errno, name))

# Raised only while connecting: no connection, so no request.
_NEVER_CONNECTED_TYPES = tuple(t for t in (
    requests.exceptions.ConnectTimeout,
    urllib3.exceptions.ConnectTimeoutError,
    urllib3.exceptions.NewConnectionError,
    getattr(urllib3.exceptions, "NameResolutionError", None),   # urllib3 2.x
    socket.gaierror,
    ConnectionRefusedError) if t is not None)

# Raised only once a connection exists, so the request may have gone out. Any
# of these anywhere in the chain outranks everything else: "No route to host"
# inside urllib3's "Connection aborted" happened after the connection was made.
_AFTER_CONNECT_TYPES = (
    requests.exceptions.ReadTimeout,
    urllib3.exceptions.ReadTimeoutError,
    urllib3.exceptions.ProtocolError,
    http.client.HTTPException,
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError)

_EXCEPTION_CHAIN_LIMIT = 40


def _exception_chain(exc):
    """(every exception reachable from exc, whether that is all of them).

    requests wraps urllib3's error, which wraps the socket's, through a mix of
    args, .reason, __cause__ and __context__, so all four are followed."""
    seen, todo, chain = set(), [exc], []
    while todo:
        err = todo.pop()
        if not isinstance(err, BaseException) or id(err) in seen:
            continue
        if len(chain) >= _EXCEPTION_CHAIN_LIMIT:
            return chain, False
        seen.add(id(err))
        chain.append(err)
        todo.append(err.__cause__)
        todo.append(err.__context__)
        todo.append(getattr(err, "reason", None))
        todo.extend(a for a in (getattr(err, "args", None) or ())
                    if isinstance(a, BaseException))
    return chain, True


def request_never_sent(exc):
    """True only when the request provably never reached the Shelly, so that
    sending it again cannot make the device act twice.

    Decided from the exception objects, never from message text: a connect
    timeout, urllib3's "failed to establish a new connection" (name resolution
    included), or a socket error of connection refused, host down, no route to
    host or network unreachable -- and nothing in the chain that is only raised
    once a connection exists. Anything not recognised counts as "may have been
    delivered"."""
    try:
        chain, complete = _exception_chain(exc)
        if not complete:
            return False
        if any(isinstance(err, _AFTER_CONNECT_TYPES) for err in chain):
            return False
        return any(isinstance(err, _NEVER_CONNECTED_TYPES)
                   or (isinstance(err, OSError)
                       and err.errno in _NEVER_CONNECTED_ERRNOS)
                   for err in chain)
    except Exception:
        return False


class _ReplyLost:
    """What _switch_set returns when the reply to a command was lost and a
    read-back could not show that it arrived. Falsy, so the command is never
    shown as done, and distinct from False, so the caller knows the one
    warning has been logged and adds no "failed to send" line of its own."""

    def __bool__(self):
        return False

    def __repr__(self):
        return "REPLY_LOST"


REPLY_LOST = _ReplyLost()


# requests refused to build the request at all (a malformed address): no
# connection was tried, so nothing can have been sent.
_NOT_BUILT_TYPES = (
    requests.exceptions.InvalidURL,
    requests.exceptions.MissingSchema,
    requests.exceptions.InvalidSchema,
    requests.exceptions.URLRequired)

# Errors from requests or from the network layers below it.
_TRANSPORT_TYPES = (
    requests.exceptions.RequestException,
    OSError,
    urllib3.exceptions.HTTPError,
    http.client.HTTPException)


def request_may_have_left(exc):
    """True when a failed request may have gone out on the network: an error
    from requests or the layers below it, other than requests refusing to
    build the request. Anything else (a programming error) happened on this
    Mac, so it is a plain failure and there is nothing to read back.

    This decides only how a failure is reported. It never allows a resend:
    that is request_never_sent's decision alone."""
    return (isinstance(exc, _TRANSPORT_TYPES)
            and not isinstance(exc, _NOT_BUILT_TYPES))


def reads_offline(dev):
    """True only when the device's deviceOnline state reads False now. A
    state that is missing or cannot be read is not "offline"."""
    try:
        online = dev.states.get("deviceOnline")
    except Exception:
        return False
    return online is not None and as_bool(online, True) is False


# ---------------------------------------------------------------------------
# Indigo's error state: the red text in a device's state column.
#
# Two texts, both the plugin's own. A device that has stopped answering shows
# "unreachable", unless Suppress Offline Alerts is ticked for it. A device
# whose address is answered by a different Shelly (a confirmed identity
# mismatch) shows "wrong device", and that one wins. Any other text on a
# device is somebody else's: the plugin never sets over it and never clears it.
#
# One owner: sync_error_state is the only caller of setErrorStateOnServer.
# It keeps no copy of anything. It works the wanted text out from facts held
# elsewhere (the identity flag and the device's own deviceOnline state) and
# writes only when a freshly read errorState differs, so a settled device
# costs a read and no write.
#
# An ordinary state write clears the error (Indigo's default,
# clearErrorState=True). So every state write that can run while a device
# should show an error passes clearErrorState=False, and the writes that flip
# deviceOnline are followed by sync_error_state.
# ---------------------------------------------------------------------------
ERROR_UNREACHABLE  = "unreachable"
ERROR_WRONG_DEVICE = "wrong device"
OWN_ERROR_TEXTS    = (ERROR_UNREACHABLE, ERROR_WRONG_DEVICE)

# The fetch, the decision and the write of sync_error_state are one step, so
# two threads (the tick, a poll, the live link, the webhook listener) cannot
# act on each other's stale view. Never held across a network call.
_ERROR_STATE_LOCK = threading.Lock()


def error_text_wanted(plugin, dev):
    """The error text this device should show now, or None for no error.

    "wrong device" while a different Shelly is known to answer at the address
    the device has stored now (Plugin._identity_flagged: the same test the
    command gate makes, so an identity that could not be read sets nothing).
    Else "unreachable" while its deviceOnline state reads False and Suppress
    Offline Alerts is not ticked. A device with no deviceOnline state is
    never unreachable. Nor is a BLU button or remote: nothing in the plugin
    ever judges one offline (it sleeps between presses), so a False there
    only means it has not been heard since it was added."""
    if Plugin._identity_flagged(plugin, dev):
        return ERROR_WRONG_DEVICE
    if dev.deviceTypeId in BLU_TYPES:
        return None
    if reads_offline(dev) and not as_bool(
            dev.pluginProps.get("suppress_offline_alerts"), False):
        return ERROR_UNREACHABLE
    return None


def error_write_needed(plugin, dev):
    """What to write as this device's error state, going by the device object
    given: the text, "" to clear it, or None when nothing is to be written.

    Nothing is written:
    - for a device that is disabled or not configured: nothing polls it, so
      nothing is known;
    - when the error shown already is the one wanted;
    - when the error shown is not one of the plugin's own two texts: it is
      left exactly as it is, neither replaced nor cleared;
    - when the error shown cannot be read as text: nothing on a guess."""
    if not (getattr(dev, "enabled", True) and getattr(dev, "configured", True)):
        return None
    shown = getattr(dev, "errorState", False)
    if shown is None:
        shown = ""
    if not isinstance(shown, str):
        return None
    wanted = error_text_wanted(plugin, dev) or ""
    if shown == wanted:
        return None
    if shown and shown not in OWN_ERROR_TEXTS:
        return None
    return wanted


def sync_error_state(plugin, dev):
    """Bring one device's error state into line with what the plugin knows
    of it. `dev` is a device or its id. Returns True when it wrote.

    The device is read afresh (a device object's errorState is a snapshot,
    and the caller may just have written a state), and the error is written
    only when what is shown differs from what is wanted (error_write_needed
    has the rules). None clears it.

    Nothing is written once the plugin is stopping (v4.3.5), or for a device
    that was stopped or deleted and not started since (_dev_stopped).
    Cannot raise."""
    dev_id = dev if isinstance(dev, int) else dev.id
    if _is_stopping(plugin) or _dev_stopped(plugin, dev_id):
        return False
    try:
        with _ERROR_STATE_LOCK:
            try:
                fresh = indigo.devices[dev_id]
            except KeyError:
                return False
            wanted = error_write_needed(plugin, fresh)
            if wanted is None:
                return False
            if _is_stopping(plugin) or _dev_stopped(plugin, dev_id):
                return False
            fresh.setErrorStateOnServer(wanted or None)
            return True
    except Exception as exc:
        try:
            plugin.logger.debug(f"[device {dev_id}] error state not written: {exc}")
        except Exception:
            pass
        return False


def sync_error_states(plugin):
    """The tick's backstop: every enabled, configured device once. It puts
    back an error that something else cleared, clears one whose cause went
    without a state change (Suppress Offline Alerts ticked), and costs no
    write when nothing differs. The devices just handed over by the walk are
    looked at as they are, so a settled device costs no second read. Only
    one that looks out of line is read again, by the owner, before anything
    is written. Cannot raise."""
    if _is_stopping(plugin):
        return
    try:
        for dev in indigo.devices.iter("self"):
            if error_write_needed(plugin, dev) is not None:
                sync_error_state(plugin, dev)
    except Exception as exc:
        try:
            plugin.logger.debug(f"error states not checked: {exc}")
        except Exception:
            pass


def write_states_keeping_error(dev, kv):
    """A batch state write that leaves the device's error state as it is.

    Indigo documents clearErrorState on updateStateOnServer only. The batch
    call takes it too on Indigo 2025.2, but should a server refuse the
    argument (TypeError) the same states are written one at a time, where it
    is documented, so the error is kept either way."""
    try:
        dev.updateStatesOnServer(kv, clearErrorState=False)
        return
    except TypeError:
        pass
    for item in kv:
        extra = {k: item[k] for k in ("uiValue", "decimalPlaces") if k in item}
        dev.updateStateOnServer(item["key"], item["value"],
                                clearErrorState=False, **extra)


# Lock Off (lock_off) reads as NOT locked only when it is plainly off: missing,
# None, blank, False, 0, or one of these words. Anything else locks, so a value
# the plugin does not recognise fails safe (no switch-off) rather than open.
_LOCK_OFF_FALSE_WORDS = frozenset(("false", "0", "no", "off", "f"))


def is_locked(dev):
    """Whether Lock Off is set on this device: True unless the stored value is
    plainly false (see _LOCK_OFF_FALSE_WORDS)."""
    try:
        value = dev.pluginProps.get("lock_off")
    except Exception:
        return True                 # props unreadable: fail safe
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        return not (text == "" or text in _LOCK_OFF_FALSE_WORDS)
    return True


def device_action_words(device_action):
    """An Indigo device action's name as the user sees it, for log lines."""
    kinds = indigo.kDeviceAction
    for attr, words in (("TurnOn", "Turn On"), ("TurnOff", "Turn Off"),
                        ("Toggle", "Toggle"), ("SetBrightness", "Set Brightness"),
                        ("BrightenBy", "Brighten By"), ("DimBy", "Dim By")):
        if device_action == getattr(kinds, attr, object()):
            return words
    return "The command"


def field_shown(plugin, raw):
    """An action field as quoted in an error: the text as saved and, when it
    held %%...%% markup, what that markup was filled in as."""
    shown = ascii(raw)[:40]
    if isinstance(raw, str) and "%%" in raw:
        filled = action_field_text(plugin, raw)
        if filled is not raw:
            shown += f" (filled in as {ascii(filled)[:40]})"
    return shown


def relay_change_is_new(plugin, dev, on_state, forced=False):
    """Record a switch change about to be applied, and say whether it is
    news. The live link and a poll can both apply one change: the poll's
    copy of the device was read before the link wrote the new state, so
    both see it move. The second sees that the same change was applied
    less than RELAY_REPORT_WINDOW ago, with no Indigo command sent since,
    and its log line and trigger are skipped. The lock covers the dict
    only, never an Indigo or network call."""
    lock = getattr(plugin, "_relay_change_lock", None)
    if lock is None:
        return True
    now = time.monotonic()
    with lock:
        last = plugin._relay_changes.get(dev.id)
        plugin._relay_changes[dev.id] = (on_state, now, now)
    if forced or last is None or last[0] != on_state:
        return True
    if (now - last[1]) >= RELAY_REPORT_WINDOW:
        return True
    # An Indigo command since then may have moved it back, so a change to
    # the same state is a new one. A command shown as done records its own
    # state in the memo (note_relay_state), so this matters only for one
    # whose state was not written (a lost reply, a firmware put-back).
    ip   = dev.pluginProps.get("ip_address", "").strip()
    chan = Plugin._pref_int(dev.pluginProps, "channel_id", 0)
    sent = (getattr(plugin, "_switch_cmd_at", None) or {}).get((ip, chan))
    return sent is not None and sent >= last[1] - RELAY_CMD_MARGIN


def finite_number(raw):
    """A reading as a float, or None when it is missing, text, a bool, or not
    a finite number ("nan" and "inf" parse, but are not readings)."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def battery_percent(raw):
    """A battery reading as a whole percentage held to 0 to 100, or None (see
    finite_number)."""
    value = finite_number(raw)
    return None if value is None else max(0, min(100, int(value)))


def dimmer_number(raw):
    """A brightness or a brightness step as a whole number, or None when it is
    missing, text, or not a finite number."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return int(value) if math.isfinite(value) else None


def note_relay_state(plugin, dev, on_state, since=None):
    """Record a switch state applied that did not move the device as its
    copy saw it. Every state applied is recorded, so a stale poll writing an
    old state, unseen by the memo, cannot make the next real change look like
    a repeat of the one before.

    since: for an Indigo command, the monotonic time just before it was sent.
    A change the memo recorded after that (the live link reporting a relay's
    own auto-off before the command's reply came back) is newer than the
    reply, so it is kept: overwriting it would make the next poll report the
    same switch-off a second time. Only a change counts, one that moved the
    device, and the memo keeps when the last one was as its third field. A
    status that moved nothing carries that time on while it shows the same
    state, and drops it when it shows another: that one is a reading from
    before the command (a poll or frame that crossed it), and the reply is
    recorded over it. Otherwise the memo would keep the old state, and the
    next change back to it would be taken for a repeat.

    Also not covered, for the same reason as below: a real change applied
    after a command was sent that reports a state from before it. It counts
    as newer than the reply, so the reply is not recorded, and the next
    outside change back within RELAY_REPORT_WINDOW is taken for a repeat.

    Not covered, on purpose: a command the Shelly accepts but whose state it
    does not reach or keep, followed within RELAY_REPORT_WINDOW by an outside
    change to that same state, applied through a device copy read before
    Indigo wrote the command's state. That change is taken for a repeat and
    gets no trigger. Telling it apart needs to know which frames the command
    itself caused, which older firmware does not say, and guessing wrong
    would fire Switched Outside Indigo for Indigo's own command."""
    lock = getattr(plugin, "_relay_change_lock", None)
    if lock is None:
        return
    with lock:
        last  = plugin._relay_changes.get(dev.id)
        moved = last[2] if last is not None and len(last) > 2 else None
        if since is not None:
            if moved is not None and moved > since:
                return
        elif last is not None and last[0] != on_state:
            moved = None
        plugin._relay_changes[dev.id] = (on_state, time.monotonic(), moved)


def reading_gap_note(plugin, dev):
    """' (...)' when this reading is the first for a while, so a change it
    shows may have happened at any time since: the first reading since the
    plugin started, or one after the device was away or the tick stalled.
    '' for a reading at the device's normal pace."""
    if dev.id in getattr(plugin, "_unconfirmed", ()):
        if dev.id in (getattr(plugin, "_restarted", None) or ()):
            return " (found on the first reading since the device started)"
        return " (found on the first reading since the plugin started)"
    last = getattr(plugin, "last_seen", {}).get(dev.id)
    if last is None:
        return ""
    pace = max(Plugin._pref_int(dev.pluginProps, "poll_interval", 30), LINK_POLL_INTERVAL)
    age  = time.time() - last
    if age <= pace + READING_GAP_SECS and dev.states.get("deviceOnline", True):
        return ""
    minutes = max(1, int(round(age / 60)))
    return (f" (found on the first reading for {count_words(minutes, 'minute')},"
            f" so it may have happened at any time in that gap)")


def poll_error(plugin, dev, label, exc):
    """A poll that failed for a reason other than the network (an HTTP
    error answer, a reply that is not JSON, a plugin fault). Warned once
    per device and wording, then quiet (debug) until it clears or changes;
    _mark_online says once that it has cleared. It used to warn on every
    poll for as long as it lasted. Counted as a failed poll either way."""
    text     = f"{label}: {exc}"
    problems = getattr(plugin, "_poll_problem", None)
    if problems is None or problems.get(dev.id) != text:
        if problems is not None:
            problems[dev.id] = text
        log(f'[{dev.name}] {text}', level="WARNING")
    else:
        plugin.logger.debug(f'[{dev.name}] {text} (still)')
    plugin._poll_failed(dev, text)


def presence_guard(plugin):
    """The lock for the two presence batches (a plain no-op when a test
    host has none). Held for list work only, never an Indigo call."""
    lock = getattr(plugin, "_presence_lock", None)
    return lock if lock is not None else contextlib.nullcontext()


def once_if_offline(dev):
    """Extra arguments for a command to this device: none for a device that
    reads online, so a healthy command is sent exactly as before, and
    retry=False for one that already reads offline. A plug that is off at the
    wall then holds Indigo's callback thread for one timeout, not for two and
    the wait between them. The one try is still made, at the full timeout: a
    plug just switched on at the wall reads offline until its next poll."""
    return {"retry": False} if reads_offline(dev) else {}


def on_for_seconds_value(raw):
    """The Seconds of Turn On For N Seconds as a number above zero (whole
    seconds stay an int), or None when it is blank, text, zero, negative or
    not a finite number."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw) if isinstance(raw, (int, float)) else float(str(raw).strip())
    except (ValueError, TypeError, OverflowError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return int(value) if value == int(value) else value


# How far the timer length a Shelly reports may sit from the seconds that were
# sent and still count as the same timer.
TIMER_MATCH_TOLERANCE = 0.05


def timer_seen(status, toggle_after):
    """"" when a Switch.GetStatus shows a timer running whose length is the
    toggle_after that was sent. Otherwise what it shows instead, in words for
    a warning. Any running timer is not enough: an earlier On For Seconds, or
    the device's own auto-off, may still be counting down."""
    if status.get("timer_started_at") is None:
        return "with no timer running"
    unread = "with a timer running whose length could not be read"
    duration = status.get("timer_duration")
    if isinstance(duration, bool) or isinstance(toggle_after, bool):
        return unread
    try:
        length, asked = float(duration), float(toggle_after)
    except (TypeError, ValueError):
        return unread
    if not math.isfinite(length):
        return unread
    if abs(length - asked) <= TIMER_MATCH_TOLERANCE:
        return ""
    return f"with a timer of {length:g} seconds running, not the {asked:g} asked for"


# The whole-number fields of the plugin's own actions:
# action id -> ((field id, label, lowest, highest, value when not set), ...).
ACTION_LEVEL_FIELDS = {
    "actionCoverGoToPosition": (("position",   "Position",   0, 100,  50),),
    "actionCoverSetTilt":      (("tilt",       "Tilt",       0, 100,  50),),
    "actionSetBrightness":     (("brightness", "Brightness", 0, 100, 100),),
    "actionSetColor":          (("red",        "Red",        0, 255, 255),
                                ("green",      "Green",      0, 255, 255),
                                ("blue",       "Blue",       0, 255, 255),
                                ("white",      "White",      0, 255,   0),
                                ("brightness", "Brightness", 0, 100, 100)),
}


def action_level_value(raw):
    """A whole-number action field as an int, or None when it is blank, text,
    a decimal or not a finite number. The caller clamps it to the field's
    range, as these actions always have."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw) if isinstance(raw, (int, float)) else int(str(raw).strip())
    except (ValueError, TypeError, OverflowError):
        return None


def action_field_text(plugin, raw):
    """An action field with Indigo's %%v:id%% (variable) and %%d:id:state%%
    (device state) markup filled in. A value with no markup is handed back
    untouched, so a saved action sends what it always sent. When the markup
    cannot be filled in, the text is handed back as it is, which no numeric
    field accepts, so nothing is sent."""
    if not isinstance(raw, str) or "%%" not in raw:
        return raw
    substitute = getattr(plugin, "substitute", None)
    if substitute is None:
        return raw
    try:
        filled = substitute(raw)
    except Exception:
        return raw
    return filled if isinstance(filled, str) else raw


def action_field_error(plugin, raw, parse, message):
    """What is wrong with one action field when its dialog is saved ("" when
    nothing is). Markup is checked for its form only, because the value it
    stands for is not known until the action runs."""
    if isinstance(raw, str) and "%%" in raw:
        substitute = getattr(plugin, "substitute", None)
        if substitute is None:
            return message
        try:
            result = substitute(raw, validateOnly=True)
            valid  = result[0] if isinstance(result, (tuple, list)) else result
        except Exception:
            return message
        return "" if valid is True else message
    return "" if parse(raw) is not None else message


def action_levels(plugin, action, type_id):
    """({field: value clamped to its range}, "") for one of the whole-number
    actions, or (None, why) when a field is not a whole number."""
    levels = {}
    for field, label, low, high, default in ACTION_LEVEL_FIELDS[type_id]:
        raw   = action.props.get(field, default)
        value = action_level_value(action_field_text(plugin, raw))
        if value is None:
            return None, (f"{label} is {field_shown(plugin, raw)}, and it must be a whole "
                          f"number from {low} to {high}")
        levels[field] = max(low, min(high, value))
    return levels, ""


# ---------------------------------------------------------------------------
# Switch settings held on the device (v3.20.0)
#
# A limit the Shelly enforces itself keeps working when Indigo is down, the
# network is down or the plugin is stopped. Only fields the user has set in
# Indigo are managed; everything else on the device is left as it is.
# ---------------------------------------------------------------------------
INITIAL_STATES = ("off", "on", "restore_last", "match_input")

# The widest values the dialog accepts. They are a guard against a slip of the
# keyboard, not any one model's rating: the Shelly refuses what it cannot do,
# and the plugin then says so.
AUTO_OFF_MAX_MINUTES = 10080      # a week
POWER_LIMIT_MAX_W    = 10000
CURRENT_LIMIT_MAX_A  = 100

# prop -> (label as the dialog shows it, what the dialog says about a bad value)
SWITCH_SETTING_FIELDS = {
    "auto_off_minutes": (
        "Turn Off After (minutes)",
        f"Enter the minutes as a number up to {AUTO_OFF_MAX_MINUTES}, such as 30, "
        f"or 0.5 for 30 seconds. Use 0 for never, or leave it blank to leave the "
        f"Shelly's own timer alone."),
    "power_limit_w": (
        "Cut Power Above (W)",
        f"Enter the watts as a number from 1 to {POWER_LIMIT_MAX_W}, or leave it "
        f"blank (or 0) to leave the Shelly's own limit alone."),
    "current_limit_a": (
        "Cut Power Above (A)",
        f"Enter the amps as a number from 0.1 to {CURRENT_LIMIT_MAX_A}, or leave it "
        f"blank (or 0) to leave the Shelly's own limit alone."),
}


def switch_setting(prop, raw):
    """What one Manage Switch Settings field asks for, as (kind, value):

    ("blank", None)  nothing typed, or a limit of 0 (which has always meant
                     no limit from Indigo): the Shelly's own setting is left alone
    ("never", None)  Turn Off After of 0: no automatic turn-off
    ("set", value)   the value to hold on the Shelly (seconds, W or A)
    ("bad", None)    not a usable number: nothing is written for it

    It never raises, whatever reached the props."""
    try:
        if raw is None:
            return ("blank", None)
        text = str(raw).strip()
        if not text:
            return ("blank", None)
        if isinstance(raw, bool):
            return ("bad", None)
        number = float(text)
        if not math.isfinite(number) or number < 0:
            return ("bad", None)
        if prop == "auto_off_minutes":
            if number == 0:
                return ("never", None)
            delay = round(number * 60, 1)
            if delay <= 0 or number > AUTO_OFF_MAX_MINUTES:
                return ("bad", None)     # under a twentieth of a second rounds to none
            return ("set", delay)
        if number == 0:
            return ("blank", None)
        if prop == "power_limit_w":
            if number < 1 or number > POWER_LIMIT_MAX_W:
                return ("bad", None)     # under 1 W would be sent as 0
            return ("set", int(number))
        if prop == "current_limit_a":
            amps = round(number, 1)
            if amps <= 0 or number > CURRENT_LIMIT_MAX_A:
                return ("bad", None)
            return ("set", amps)
    except Exception:
        pass
    return ("bad", None)


def switch_setting_problems(props):
    """[(prop, value as stored)] for each Manage Switch Settings field that
    holds something unusable, [] when Manage is unticked."""
    try:
        if not as_bool(props.get("manage_switch_settings"), False):
            return []
        return [(prop, props.get(prop)) for prop in SWITCH_SETTING_FIELDS
                if switch_setting(prop, props.get(prop))[0] == "bad"]
    except Exception:
        return []


def wanted_switch_config(props):
    """The Switch.SetConfig fields this device's Indigo settings ask for.

    Only what is set in Indigo is in it. A blank field is left out, so the
    Shelly's own value is neither compared nor written: a relay that pulses a
    door keeps the auto-off set on the device itself. So is a field holding
    something unusable (switch_setting_problems names those)."""
    if not as_bool(props.get("manage_switch_settings"), False):
        return {}
    want = {}
    kind, value = switch_setting("auto_off_minutes", props.get("auto_off_minutes"))
    if kind == "set":
        want["auto_off"]       = True
        want["auto_off_delay"] = value
    elif kind == "never":
        want["auto_off"] = False
    for key, prop in (("power_limit", "power_limit_w"), ("current_limit", "current_limit_a")):
        kind, value = switch_setting(prop, props.get(prop))
        if kind == "set":
            want[key] = value
    state = str(props.get("initial_state", "") or "").strip()
    if state in INITIAL_STATES:
        want["initial_state"] = state
    return want


def switch_config_changes(current, wanted):
    """The subset of `wanted` that differs from the device's current config."""
    changes = {}
    for key, val in wanted.items():
        have = (current or {}).get(key)
        if isinstance(val, float) or isinstance(have, float):
            try:
                if have is not None and abs(float(have) - float(val)) < 0.05:
                    continue
            except (TypeError, ValueError):
                pass
        elif have == val:
            continue
        changes[key] = val
    return changes


def describe_switch_config(changes):
    """Switch settings in words, for the log."""
    parts = []
    if "auto_off" in changes:
        if changes["auto_off"]:
            mins = changes.get("auto_off_delay", 0) / 60.0
            parts.append(f"turn itself off {mins:g} minutes after being turned on")
        else:
            parts.append("no automatic turn-off")
    if "power_limit" in changes:
        parts.append(f"cut the power above {changes['power_limit']} W")
    if "current_limit" in changes:
        parts.append(f"cut the power above {changes['current_limit']:g} A")
    if "initial_state" in changes:
        parts.append({"off": "stay off after a power cut",
                      "on": "come on after a power cut",
                      "restore_last": "go back to how it was after a power cut",
                      "match_input": "follow its switch after a power cut",
                      }.get(changes["initial_state"], changes["initial_state"]))
    return join_names(parts)


# ---------------------------------------------------------------------------
# Electricity price on the plug's LED ring (v3.20.0)
# ---------------------------------------------------------------------------
PRICE_BANDS = ("cheap", "standard", "peak")
PRICE_COLOURS = {                       # Shelly LED colours are 0-100 per channel
    "cheap":    [0, 100, 0],            # green
    "standard": [100, 55, 0],           # amber
    "peak":     [100, 0, 0],            # red
}
LED_UI_COMPONENTS = ("pluguk_ui", "plugs_ui")
PRICE_NONE = "none"                     # the "- none -" choice in the source menus
PRICE_STALE_SECS = 600                  # an unknown price for this long uncolours the rings


def parse_rate_spans(text, unusable=None):
    """[(start, end, pence)] from an Octopus-style rates list (JSON text).

    Each entry needs valid_from, valid_to and value_inc_vat. valid_to may be
    null for an open-ended rate. Anything unreadable is skipped.

    A time with no zone (2026-12-07T16:00:00, finding 45) cannot be compared
    with the clock, so its row is skipped too, as is a price that is not a
    finite number. When `unusable` is a list, the first such time is added to
    it, so the caller can say once why the list is short.
    """
    try:
        data = json.loads(text) if isinstance(text, str) else text
    except (TypeError, ValueError):
        return []
    spans = []
    for row in data if isinstance(data, list) else []:
        try:
            start = datetime.fromisoformat(str(row["valid_from"]).replace("Z", "+00:00"))
            raw_end = row.get("valid_to")
            end = (datetime.fromisoformat(str(raw_end).replace("Z", "+00:00"))
                   if raw_end else None)
            pence = float(row["value_inc_vat"])
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        if start.tzinfo is None or (end is not None and end.tzinfo is None):
            if unusable is not None and not unusable:
                unusable.append(str(row.get("valid_from")))
            continue
        if not math.isfinite(pence):
            continue
        spans.append((start, end, pence))
    return spans


def price_now(spans, now_utc):
    """The price of the span covering `now_utc`, or None. A span whose times
    cannot be compared with `now_utc` is passed over, never raised on."""
    for start, end, pence in spans:
        try:
            if start <= now_utc and (end is None or now_utc < end):
                return pence
        except TypeError:
            continue
    return None


# ── Shelly sign-in (v4.8.0) ──────────────────────────────────────────────────
# A Shelly with a password set wants a SHA-256 digest on every request, on the
# websocket as well as over HTTP (Shelly docs, "Authentication"): the device
# answers a request without one with error 401 and a challenge (realm = the
# device id, nonce, algorithm). The answer goes in the request as an "auth"
# object: realm, username (always "admin" on a Shelly), nonce, cnonce, nc,
# response and algorithm, where
#   ha1 = SHA256(user:realm:password), ha2 = SHA256("dummy_method:dummy_uri"),
#   response = SHA256(ha1:nonce:nc:cnonce:auth:ha2).
# nc as a plain number, from the challenge's own nc (1 when it has none) and
# one up per request, as home-assistant-libs/aioshelly (Apache-2.0) does in
# rpc_device/wsrpc.py, AuthData. A nonce lasts an hour; a later 401 marked
# "stale" asks for the same password on a new nonce.

SHELLY_ADMIN_USER = "admin"
LINK_AUTH_HA2_TEXT = "dummy_method:dummy_uri"
LINK_AUTH_RETRY_SECS = 3600   # a refused password is tried again after this
LINK_AUTH_MAX_TRIES  = 4      # challenges answered in one session with no success


class LinkAuthRefused(Exception):
    """The live link stops for good (until the password changes or an hour
    passes): the Shelly refused the password, wants one and none is set, or
    its challenge names a different Shelly. Polling carries on."""


def _sha256_hex(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def link_auth_challenge(error):
    """The challenge in a websocket error reply, or None when the reply is
    not a 401 or its challenge cannot be read or uses another algorithm.
    `error` is the reply's "error" object; its message is the challenge as
    JSON text."""
    if not isinstance(error, dict) or error.get("code") != 401:
        return None
    raw = error.get("message")
    try:
        found = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None
    if not isinstance(found, dict):
        return None
    if not isinstance(found.get("nonce"), (str, int)) or isinstance(found.get("nonce"), bool):
        return None
    if not isinstance(found.get("realm"), str) or not found["realm"]:
        return None
    if str(found.get("algorithm") or "SHA-256") != "SHA-256":
        return None
    return found


def link_auth_nc(challenge):
    """The first nc to use on a challenge: its own, else 1."""
    try:
        nc = int(challenge.get("nc", 1))
    except (TypeError, ValueError):
        return 1
    return nc if nc >= 1 else 1


def digest_auth_frame(user, password, challenge, nc, cnonce=None):
    """The "auth" object for one websocket request (see above)."""
    realm = str(challenge.get("realm") or "")
    nonce = str(challenge.get("nonce") or "")
    if cnonce is None:
        cnonce = base64.b64encode(os.urandom(16)).decode("ascii")
    ha1 = _sha256_hex(f"{user}:{realm}:{password}")
    ha2 = _sha256_hex(LINK_AUTH_HA2_TEXT)
    return {"realm": realm, "username": user, "nonce": challenge.get("nonce"),
            "cnonce": cnonce, "nc": nc,
            "response": _sha256_hex(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}"),
            "algorithm": "SHA-256"}


def realm_names_another_shelly(realm, macs):
    """True when the challenge's realm (the device id, "<model>-<mac>") names
    a MAC and none of `macs` (the stored MACs of this plugin's devices at the
    address) is it. A realm with no MAC in it, or no MAC stored, cannot say,
    so it is False: the HTTP sign-in has the same rule for an unchecked
    address (_is_bound_address)."""
    found = mac_from_instance(realm)
    known = {normalise_mac(m) for m in (macs or ()) if normalise_mac(m)}
    return bool(found and known and found not in known)


def secrets_device_password(mac, table=None):
    """The password IndigoSecrets.SHELLY_DEVICE_PASSWORDS gives this MAC, or
    "". Keys are matched however the MAC is written (colons, case)."""
    table = _SECRETS_SHELLY_DEVICE_PASSWORDS if table is None else table
    want = normalise_mac(mac)
    if not want or not isinstance(table, dict):
        return ""
    for key, value in table.items():
        if normalise_mac(key) == want and isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def sign_in_fingerprint(user, password):
    """A stand-in for a user name and password that says only whether they
    changed. Never logged."""
    return _sha256_hex(f"{user}\x00{password}")


def sign_in_for(host, address, creds=None):
    """(user, password) to answer a Shelly's Digest challenge at `address`
    with, or None to send nothing.

    The password is the device's own (IndigoSecrets.SHELLY_DEVICE_PASSWORDS
    by MAC, else the device's Password field), else the plugin's. Either goes
    only to an address that is bound (_is_bound_address): the stored address
    of an enabled device of this plugin that no check has found another
    Shelly at. A device's own password is only ever looked up for such an
    address. `creds` False sends nothing, True sends whatever is set, None
    decides by the address. The user is the plugin's Shelly Username, else
    "admin", the only user a Shelly has."""
    if creds is False:
        return None
    user   = str(getattr(host, "shelly_user", "") or "").strip() or SHELLY_ADMIN_USER
    shared = str(getattr(host, "shelly_pass", "") or "")
    lookup = getattr(host, "_device_password", None)
    own    = lookup(address) if callable(lookup) else ""
    if own:
        return user, own
    if not shared:
        return None
    if creds is None:
        creds = host._is_bound_address(address)
    return (user, shared) if creds else None


def password_summary(host, devs):
    """Show Plugin Info (v4.8.0): which Shelly passwords are set, never what
    they are."""
    own = 0
    for d in devs:
        if getattr(d, "deviceTypeId", "") in GATEWAY_CHILD_TYPES:
            continue
        props = getattr(d, "pluginProps", {}) or {}
        if (secrets_device_password(props.get("mac_address", ""))
                or str(props.get("device_password", "") or "").strip()):
            own += 1
    parts = []
    if str(getattr(host, "shelly_pass", "") or ""):
        parts.append("one for all")
    if own:
        parts.append(f"{count_words(own, 'device')} with {'its' if own == 1 else 'their'} own")
    return " and ".join(parts) if parts else "none"


def drop_bound_set(host):
    """Forget the sign-in's bound set, so the next request walks the devices
    again. The count lets a walk that was under way when this happened see
    that what it found may be out of date, so it does not keep it (AUDIT-P8
    N3)."""
    host._bound_cache = None
    host._bound_drops = getattr(host, "_bound_drops", 0) + 1


def price_lock(host):
    """The lock that keeps the price light to one pass at a time."""
    lock = getattr(host, "_price_busy", None)
    if lock is None:
        lock = host._price_busy = threading.Lock()
    return lock


def say_price_problems(host, wanted_any):
    """One WARNING when the rates list holds times with no zone, and one
    line when they are fixed, said only while a plug shows the price."""
    bad = getattr(host, "_price_rates_unusable", "") if wanted_any else ""
    said = getattr(host, "_price_rates_said", "")
    if bad and not said:
        log(f"The electricity rates list has times with no time zone, such as "
            f"{bad}, so those rates are not used and the LED rings show no price "
            f"for them. Add Z or +00:00 to each time.", level="WARNING")
    elif said and not bad and wanted_any:
        log("The electricity rates list can be read again.")
    host._price_rates_said = bad if wanted_any else said


def price_band(pence, cheap_below, peak_above):
    """'cheap', 'standard' or 'peak' for a price in pence, or None."""
    if pence is None:
        return None
    if pence < cheap_below:
        return "cheap"
    if pence > peak_above:
        return "peak"
    return "standard"


# ---------------------------------------------------------------------------
# Dialog checks (findings 19, 69, 124)
#
# A dialog hands a value back as text after a save, and as the plugin's own
# type (an int, a float) when it was never saved, so every check takes either.
# A blank optional field is always accepted: the plugin falls back to its
# default for it, exactly as before.
# ---------------------------------------------------------------------------

_HOSTNAME_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                          r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*")


def octets_ok(parts):
    """True when every part is a plain ASCII number from 0 to 255. str.isdigit
    alone lets through digits int() cannot read (a superscript two)."""
    return bool(parts) and all(
        p.isascii() and p.isdigit() and len(p) <= 3 and int(p) <= 255 for p in parts)


def dialog_text(value):
    """A dialog value as stripped text, None and a missing key as ""."""
    return "" if value is None else str(value).strip()


def dialog_whole(value, low, high=None):
    """("blank", None), ("ok", n) or ("bad", None) for a whole number field.
    A real bool is never a number here. `high` None means no upper limit."""
    def _in_range(number):
        return low <= number and (high is None or number <= high)
    if isinstance(value, bool):
        return "bad", None
    if isinstance(value, int):
        return ("ok", value) if _in_range(value) else ("bad", None)
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer() and _in_range(value):
            return "ok", int(value)
        return "bad", None
    text = dialog_text(value)
    if not text:
        return "blank", None
    if not (text.isascii() and text.isdigit()):
        return "bad", None
    try:
        number = int(text)
    except ValueError:                  # more digits than int() will read
        return "bad", None
    return ("ok", number) if _in_range(number) else ("bad", None)


def dialog_price(value):
    """("blank", None), ("ok", pence) or ("bad", None): a finite number
    (below nought too: some tariffs pay you to use power)."""
    if isinstance(value, bool):
        return "bad", None
    text = dialog_text(value)
    if not text:
        return "blank", None
    try:
        number = float(text)
    except ValueError:
        return "bad", None
    if not math.isfinite(number):
        return "bad", None
    return "ok", number


def server_address_ok(text):
    """A dotted IPv4 address, or a plain host name. Text of digits and dots
    must be a whole IPv4 address (four numbers, each 0 to 255), and so must
    text that starts with a number and a dot (192.168.1.x is a typing slip,
    not a host name)."""
    if not text or not text.isascii():
        return False
    if all(c.isdigit() or c == "." for c in text) or text.split(".")[0].isdigit():
        return len(text.split(".")) == 4 and octets_ok(text.split("."))
    return len(text) <= 253 and _HOSTNAME_RE.fullmatch(text) is not None


# What a restart prop means when it is missing from the props (finding 116):
# a device made before the field existed, or by discovery, has no key, and its
# first dialog save supplies the field's default. Read the same way, so an
# unchanged save does not restart the device.
RESTART_BOOLS    = ("manage_switch_settings",)
RESTART_DEFAULTS = {"channel_id": "0", "display_kind": "value"}


def restart_prop_value(props, key):
    value = props.get(key)
    if key in RESTART_BOOLS:
        return as_bool(value, False)
    return dialog_text(value) or RESTART_DEFAULTS.get(key, "")


def validate_other_prefs(values_dict, errors):
    """The rest of Configure (findings 19, 69, 124). Each blank field is
    accepted (the plugin uses its default, as it always has), so a dialog
    saved before these checks existed still saves unchanged."""
    # The server address is ignored while IndigoSecrets supplies one, so
    # it is not checked then: an ignored field must never stop a save.
    server = dialog_text(values_dict.get("indigo_server_ip"))
    if server and not _SECRETS_INDIGO_IP and not server_address_ok(server):
        errors["indigo_server_ip"] = ("Enter the Indigo Mac's address as four numbers "
                                      "from 0 to 255, such as 192.168.1.5, or leave it "
                                      "blank.")
    # Any real port (AUDIT-P8 N2): one below 1024 worked before 4.5.13, so it
    # must still save. The hours have no upper limit: more is only slower.
    if dialog_whole(values_dict.get("webhook_port"), 1, 65535)[0] == "bad":
        errors["webhook_port"] = ("Enter a whole number from 1 to 65535, or leave it "
                                  "blank for 8178.")
    if dialog_whole(values_dict.get("battery_stale_hours"), 1)[0] == "bad":
        errors["battery_stale_hours"] = ("Enter a whole number of hours, 1 or more, or "
                                         "leave it blank for 12.")
    # The thresholds are shown only while the price light is ticked, and
    # a field the user cannot see must not stop a save.
    if as_bool(values_dict.get("price_light_enabled"), False):
        cheap_state, cheap = dialog_price(values_dict.get("price_cheap_below"))
        peak_state, peak   = dialog_price(values_dict.get("price_peak_above"))
        if cheap_state == "bad":
            errors["price_cheap_below"] = ("Enter a price in pence, such as 20, or leave "
                                           "it blank for 20.")
        if peak_state == "bad":
            errors["price_peak_above"] = ("Enter a price in pence, such as 30, or leave "
                                          "it blank for 30.")
        if cheap_state != "bad" and peak_state != "bad":
            cheap = 20.0 if cheap is None else cheap
            peak  = 30.0 if peak is None else peak
            if cheap > peak:
                errors["price_peak_above"] = (f"Peak Above ({peak:g}p) must not be lower "
                                              f"than Cheap Below ({cheap:g}p).")


# ---------------------------------------------------------------------------
# Live connection (v4.0.0)
#
# One websocket per Shelly (per box, not per channel). Asking Shelly.GetStatus
# with a `src` on the socket subscribes it: from then on the device pushes a
# NotifyStatus delta for every change and a NotifyEvent for every button press,
# the moment it happens. Polling drops to a slow backstop while the link is up.
#
# Measured live 26-09-2026 on a Plus Plug UK (2.0.1): a delta names only what
# changed ({"switch:0": {"apower": 34.8}}), power changes about once a second
# on a live load, and every message carries the device's MAC in `src`
# ("shellypluspluguk-aabbcc000001"). A leftover Home Assistant Bluetooth
# script on a plug streams several ble.scan_result events a second, which are
# dropped before they are even parsed.
# ---------------------------------------------------------------------------
LINK_KEEPALIVE        = 60     # seconds between full-status requests on a quiet link
LINK_LIVE_WINDOW      = 150    # a link with nothing heard for this long is not live
LINK_POLL_INTERVAL    = 300    # backstop poll while the link is live
LINK_APPLY_INTERVAL   = 30     # pushed power readings are written at most this often --
                               # the old poll pace, so SQL Logger gets no more rows than before
LINK_BACKOFF          = (5, 120)
# A session that was live this long was a working link, so the wait after it
# drops starts again from LINK_BACKOFF[0]. A shorter one (a Shelly that accepts
# and drops at once) keeps doubling. One keepalive round: the link has answered
# a GetStatus of its own asking by then.
LINK_STEADY_SECS      = 60
# Each wait is cut by up to this fraction at random, so links that dropped
# together (a Wi-Fi outage) do not all reconnect in the same second. Only ever
# shorter, so LINK_BACKOFF[1] stays the longest wait.
LINK_JITTER           = 0.2
LINK_SRC              = "indigo-shellydirect"
# The oldest websockets the live link works with: _session passes `proxy=` and
# relies on the client's own keepalive ping, both from 15.0. requirements.txt
# asks for the same. An older copy already on the path is not replaced by
# Indigo (it installs requirements.txt only once), so the plugin says so.
WEBSOCKETS_MIN        = (15, 0)
# One switch change can reach _apply_relay_status from the live link and from
# a poll that read the device a moment earlier. A second report of the same
# change inside this window, with no Indigo command in between, is the same
# change seen twice: its log line and trigger are not repeated.
RELAY_REPORT_WINDOW   = 60
# An Indigo command sent this little before a change was recorded still counts
# as "since then". It was 1.0 s, to cover a command stamped a moment before an
# outside change was recorded; but then a command within a second BEFORE an
# outside change seen by both the link and a poll gave two triggers. A command
# shown as done now records its own state in the memo, which covers that
# crossing, so no margin is needed: only a command sent after the record counts.
RELAY_CMD_MARGIN      = 0.0
# Instantaneous readings written with a pushed switch change only when that
# frame itself carries them (the merged copy holds the reading from before).
LINK_FRAME_ONLY       = ("apower", "voltage", "current")
# The tick runs every 10 s. When it has not run for this long (the Mac slept,
# or the plugin thread stalled) nothing has been heard from any device in the
# meantime because nothing was listening: each device gets a fresh poll before
# its silence is judged.
TICK_GAP_SECS         = 120
# A reading this much older than the device's poll pace is "after a gap".
READING_GAP_SECS      = 300
# Shelly.GetDeviceInfo: a generation that could not be read is asked again
# after this long, not after the six hours a real answer is kept.
GEN_UNKNOWN_SECS      = 60
# The webhook listener. A connection that sends nothing for this long is
# closed: a Shelly's request is a few hundred bytes and arrives at once, so
# ten seconds is generous, and a slow or half-open client can no longer hold
# a thread for ever. A malformed request is warned about at most once per
# kind in this long. A port that could not be bound at start is tried again,
# first after the shorter wait, then at the longer one.
LISTENER_TIMEOUT_SECS = 10
# The timeout above is per read, so a client sending one byte every few
# seconds could still hold a thread for ever. Each request also has this long
# in all, from connecting to the last byte of its body.
LISTENER_REQUEST_SECS = 20
LISTENER_WARN_SECS    = 3600
LISTENER_RETRY_SECS   = (300, 1800)
_LINK_NOISE           = ('"ble.scan_result"', '"ble.scan_result_raw"')

# Which status components belong to which device type (channel formatted in).
LINK_COMPONENTS = {
    "shellyRelay":  ("switch:{chan}",),
    "shellyUni":    ("switch:0", "input:0", "input:1", "voltmeter:100", "voltmeter:101"),
    "shellyCover":  ("cover:{chan}",),
    "shellyDimmer": ("light:{chan}",),
    "shellyRGBW":   ("rgb:{chan}", "rgbw:{chan}", "light:{chan}"),
    "shellyI4":     ("input:0", "input:1", "input:2", "input:3"),
    "shellyEM":     ("em:{chan}", "em1:{chan}", "emdata:{chan}", "em1data:{chan}"),
    "shellyPM":     ("pm1:{chan}",),
}

# v4.5.0: the device state that says whether INDIGO'S link to the Shelly is up.
# One owner: it is only ever written from ShellyLink.live(), by
# Plugin._sync_live_state. Declared in Devices.xml for the LINK_COMPONENTS types
# and no others (tests/test_v450_live_connection_state.py holds the two together).
LIVE_STATE = "liveConnection"
LIVE_UI    = {True: "connected", False: "not connected"}

# The detail sweep copies cloud / mqtt / ws `.connected` from Shelly.GetStatus.
# Those are the SHELLY'S OWN outbound links (to Shelly's cloud, to an MQTT
# broker, to a websocket server it was told to dial), not Indigo's link to it:
# wsConnected reads False on a plug Indigo holds a live websocket to, because
# Indigo dials the plug and a Shelly does not report inbound connections. The
# state ids stay (other people's triggers may use them); the labels say so.
DYNAMIC_STATE_LABELS = {
    "wsConnected":    "Shelly's Own Outbound Websocket Connected (not Indigo's link)",
    "cloudConnected": "Shelly's Own Link to Shelly Cloud Connected",
    "mqttConnected":  "Shelly's Own Link to an MQTT Broker Connected",
}


def dynamic_state_label(key):
    """The label shown for a dynamic state in triggers and control pages."""
    return DYNAMIC_STATE_LABELS.get(key) or (key[:1].upper() + key[1:])


_PRESS_WORDS = {"single_push": "single", "double_push": "double",
                "long_push": "long", "triple_push": "triple"}


def link_components(type_id, chan):
    return tuple(c.format(chan=chan) for c in LINK_COMPONENTS.get(type_id, ()))


def merge_status(cached, delta):
    """A component status with a NotifyStatus delta laid over it. Nested
    blocks (aenergy, temperature) are merged, not replaced."""
    out = dict(cached or {})
    for key, val in (delta or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            merged = dict(out[key])
            merged.update(val)
            out[key] = merged
        else:
            out[key] = val
    return out


def version_tuple(text):
    """(major, minor) from a version string such as "15.0.1" or "17.1", or
    None when it does not start with two numbers."""
    m = re.match(r"\s*(\d+)\.(\d+)", str(text or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def link_wait(backoff):
    """The wait before the next connection attempt: `backoff` less up to
    LINK_JITTER of it, at random."""
    return backoff * (1.0 - LINK_JITTER * random.random())


# The run of each device a poll on this thread began under (AUDIT-P7 N3):
# {(id(plugin), dev_id): run number}. Set only by Plugin._poll_device for the
# length of one poll, so the live link's thread and every other caller are
# untouched.
_POLL_RUN = threading.local()


def _dev_stopped(obj, dev_id):
    """True when the device was stopped or deleted and not started since: a
    poll or start thread already under way for it must then write no state
    and put back no record that stopping dropped. A plain set read.

    Also True inside a poll that began before the device was stopped and
    started again (an address change): that poll read the old address, so
    it writes nothing; the new run's own poll follows within moments."""
    stopped = getattr(obj, "_stopped_ids", None)
    if stopped is not None and dev_id in stopped:
        return True
    taken = (getattr(_POLL_RUN, "runs", None) or {}).get((id(obj), dev_id))
    if taken is None:
        return False
    runs = getattr(obj, "_dev_runs", None)
    return runs is not None and runs.get(dev_id, 0) != taken


def _note_polled(obj, dev_id):
    """Stamp a finished poll, unless the device was stopped meanwhile."""
    if not _dev_stopped(obj, dev_id):
        obj.last_polled[dev_id] = time.time()


def _is_stopping(obj):
    """True once the plugin has begun to stop (v4.3.5). Indigo stops the
    concurrent thread BEFORE shutdown() and, on a whole-server stop, may already
    be closing the connection to the plugin, so nothing may call indigo.* after
    this goes True. A plain bool read: safe from any thread."""
    return getattr(obj, "_stopping", False) is True


class ShellyLink:
    """One live websocket to one Shelly, reconnecting with back-off until stopped.

    `connect` is injectable so the session loop is tested without a network.
    """

    def __init__(self, plugin, ip, secure=False, connect=None):
        self.plugin       = plugin
        self.ip           = ip
        self.secure       = secure
        self.connected    = False
        self.connected_at = 0.0   # when the current session was first accepted
        self.last_msg     = 0.0
        self.stop_event   = threading.Event()
        self._connect     = connect
        self.thread       = threading.Thread(target=self._run, daemon=True,
                                           name=f"shelly-link-{ip}")

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def join(self, timeout=None):
        """Wait (bounded) for the session thread to leave. Never from itself."""
        if self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(timeout)

    def live(self, now=None):
        now = time.time() if now is None else now
        return self.connected and (now - self.last_msg) < LINK_LIVE_WINDOW

    def _connect_fn(self):
        if self._connect is not None:
            return self._connect
        from websockets.sync.client import connect
        return connect

    def _run(self):
        """Reconnect until stopped. The wait doubles after each failed or
        short session, up to LINK_BACKOFF[1], and starts again from
        LINK_BACKOFF[0] after a session that was live for LINK_STEADY_SECS:
        a _session only ever returns or raises when the link has ended, so
        the time it was live is what tells a working link from a flapping one."""
        backoff = LINK_BACKOFF[0]
        while not self.stop_event.is_set():
            self.connected_at = 0.0
            try:
                self._session()
            except LinkAuthRefused as exc:
                # v4.8.0: no password that works. Not tried again from here:
                # the plugin holds the address off and polls it meanwhile.
                self.stop_event.set()
                refused = getattr(self.plugin, "_link_auth_refused", None)
                if callable(refused):
                    try:
                        refused(self.ip, str(exc))
                    except Exception as inner:
                        self.plugin.logger.debug(f"live link {self.ip}: {inner}")
            except Exception as exc:
                self.plugin.logger.debug(f"live link {self.ip}: {type(exc).__name__}: {exc}")
            was = self.connected
            lasted = (time.time() - self.connected_at) if was and self.connected_at else 0.0
            self.connected = False
            if was:
                self.plugin._link_down(self.ip)
            if lasted >= LINK_STEADY_SECS:
                backoff = LINK_BACKOFF[0]
            if self.stop_event.wait(link_wait(backoff)):
                break
            backoff = min(backoff * 2, LINK_BACKOFF[1])

    def _session(self):
        import ssl as _ssl
        scheme = "wss" if self.secure else "ws"
        kwargs = {"open_timeout": 5, "close_timeout": 2, "compression": None,
                  "max_size": 2 ** 20}
        if self._connect is None:
            kwargs["proxy"] = None
        if self.secure:
            ctx = _ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = _ssl.CERT_NONE
            kwargs["ssl"] = ctx
        # v4.8.0: the password for this Shelly, read afresh for each session.
        sign_in_fn = getattr(self.plugin, "_link_sign_in", None)
        sign_in = sign_in_fn(self.ip) if callable(sign_in_fn) else None
        auth = {"challenge": None, "nc": 1, "ok": False, "tries": 0}
        with self._connect_fn()(f"{scheme}://{self.ip}/rpc", **kwargs) as ws:
            req = 0

            def ask():
                nonlocal req
                req += 1
                frame = {"id": req, "src": LINK_SRC, "method": "Shelly.GetStatus"}
                if auth["challenge"] is not None:
                    frame["auth"] = digest_auth_frame(sign_in[0], sign_in[1],
                                                      auth["challenge"], auth["nc"])
                    auth["nc"] += 1
                ws.send(json.dumps(frame))

            def answer(error):
                """A reply carrying an error. A 401 is answered with the
                password (and asked once more) or ends the link for good; a
                429 (the Shelly holding off sign-ins) ends this session, so
                the usual back-off applies. Nothing else is done with it."""
                code = error.get("code") if isinstance(error, dict) else None
                if code == 429:
                    raise ConnectionError("the Shelly asked to wait before signing in")
                if code != 401:
                    return
                challenge = link_auth_challenge(error)
                if sign_in is None:
                    raise LinkAuthRefused("no password")
                if challenge is None:
                    raise LinkAuthRefused("refused")
                if realm_names_another_shelly(challenge.get("realm"), sign_in[2]):
                    raise LinkAuthRefused("another shelly")
                # A second challenge after one was answered and nothing came
                # back right is the password refused, unless the Shelly says
                # only the nonce ran out ("stale").
                if (auth["challenge"] is not None and not auth["ok"]
                        and challenge.get("stale") is not True):
                    raise LinkAuthRefused("refused")
                auth["tries"] += 1
                if auth["tries"] > LINK_AUTH_MAX_TRIES:
                    raise LinkAuthRefused("refused")
                auth.update(challenge=challenge, nc=link_auth_nc(challenge), ok=False)
                ask()

            ask()
            last_ask = time.time()
            while not self.stop_event.is_set():
                if time.time() - last_ask >= LINK_KEEPALIVE:
                    ask()
                    last_ask = time.time()
                try:
                    raw = ws.recv(timeout=1.0)
                except TimeoutError:
                    continue
                # v4.3.5: a frame read after the plugin began stopping is dropped.
                if self.stop_event.is_set() or _is_stopping(self.plugin):
                    break
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", "replace")
                if any(noise in raw for noise in _LINK_NOISE):
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                # v4.8.0: a reply carrying an error (a 401 asking for the
                # password, most of all) says nothing about the Shelly's
                # state and never makes the link live.
                if "error" in msg and "method" not in msg:
                    answer(msg.get("error"))
                    continue
                if "result" in msg and auth["challenge"] is not None:
                    auth["ok"], auth["tries"] = True, 0
                # Only a frame the plugin accepted (from the Shelly its devices
                # are) makes the link live. A different Shelly at the address
                # must not hold liveConnection True or slow the poll that finds
                # the real one by MAC.
                if self.plugin._on_link_message(self.ip, msg) is False:
                    continue
                self.last_msg = time.time()
                if not self.connected:
                    self.connected    = True
                    self.connected_at = self.last_msg
                    self.plugin._link_up(self.ip)


# ---------------------------------------------------------------------------
# APP_INFO  {app_field: (display_label, has_pm, device_type_id, num_channels)}
# device_type_id matches Devices.xml <Device id="...">
# num_channels > 1 triggers multi-device creation in discovery
#
# v3.19.0: app strings checked against aioshelly const.py and usnasoft/
# shellyscanner (both updated Sep-2026). An app that is not listed still works:
# discovery classifies it from its live components (detect_shelly_devices).
# Only apps whose type AND channel count follow from the app name are listed —
# the Pro Dimmer reports one app ("ProDimmerx") for both its 1- and 2-channel
# models, so it is left to the component count. "PlugUK" ("Plug UK Gen 4") was
# removed: no such product exists; the Plus Plug UK is still the UK plug.
# Zigbee/Matter firmware builds append "ZB", and Pro devices with the add-on
# append "ProAddon" — app_info_for() strips both.
# ---------------------------------------------------------------------------
APP_INFO = {
    # Single relay ---------------------------------------------------------
    "PlusPlugUK":    ("Plus Plug UK",          True,  "shellyRelay",  1),
    "PlugSG3":       ("Plug S Gen 3",          True,  "shellyRelay",  1),
    "OutdoorPlugSG3": ("Outdoor Plug S Gen 3", True,  "shellyRelay",  1),
    "PlusPlugS":     ("Plus Plug S",           True,  "shellyRelay",  1),
    "PlusPlugIT":    ("Plus Plug IT",          True,  "shellyRelay",  1),
    "PlusPlugUS":    ("Plus Plug US",          True,  "shellyRelay",  1),
    "Plus1":         ("Plus 1",               False,  "shellyRelay",  1),
    "Plus1PM":       ("Plus 1PM",              True,  "shellyRelay",  1),
    "Pro1":          ("Pro 1",                False,  "shellyRelay",  1),
    "Pro1PM":        ("Pro 1PM",               True,  "shellyRelay",  1),
    "Pro1G3":        ("Pro 1 Gen 3",          False,  "shellyRelay",  1),
    "Pro1PMG3":      ("Pro 1PM Gen 3",         True,  "shellyRelay",  1),
    "Mini1G3":       ("1 Mini Gen 3",         False,  "shellyRelay",  1),
    "Mini1PMG3":     ("1PM Mini Gen 3",        True,  "shellyRelay",  1),
    "Mini1G3DC":     ("1 Mini Gen 3 DC",      False,  "shellyRelay",  1),
    "Mini1PMG3DC":   ("1PM Mini Gen 3 DC",     True,  "shellyRelay",  1),
    "S1G4":          ("Shelly 1 Gen 4",       False,  "shellyRelay",  1),
    "S1PMG4":        ("1PM Gen 4",             True,  "shellyRelay",  1),
    "Mini1G4":       ("1 Mini Gen 4",         False,  "shellyRelay",  1),
    "Mini1PMG4":     ("1PM Mini Gen 4",        True,  "shellyRelay",  1),
    "S1LG4":         ("1L Gen 4",             False,  "shellyRelay",  1),
    "S1G3":          ("1 Gen 3",              False,  "shellyRelay",  1),
    "S1PMG3":        ("1PM Gen 3",             True,  "shellyRelay",  1),
    "S1LG3":         ("1L Gen 3",             False,  "shellyRelay",  1),
    "Plus1Mini":     ("Plus 1 Mini",          False,  "shellyRelay",  1),
    "Plus1PMMini":   ("Plus 1PM Mini",         True,  "shellyRelay",  1),
    # Multi-channel relay (discovery creates N devices, probes cover mode)
    "Plus2PM":       ("Plus 2PM",              True,  "shellyRelay",  2),
    "Pro2":          ("Pro 2",                False,  "shellyRelay",  2),
    "Pro2PM":        ("Pro 2PM",               True,  "shellyRelay",  2),
    "Pro3":          ("Pro 3",                False,  "shellyRelay",  3),
    "Pro4PM":        ("Pro 4PM",               True,  "shellyRelay",  4),
    "S2PMG3":        ("2PM Gen 3",             True,  "shellyRelay",  2),
    "S2LG3":         ("2L Gen 3",             False,  "shellyRelay",  2),
    "S2PMG4":        ("2PM Gen 4",             True,  "shellyRelay",  2),
    "S2LG4":         ("2L Gen 4",             False,  "shellyRelay",  2),
    "PowerStrip":    ("Power Strip Gen 4",     True,  "shellyRelay",  4),
    # Universal ------------------------------------------------------------
    "PlusUni":       ("Plus Uni",             False,  "shellyUni",    1),
    # Dimmer ---------------------------------------------------------------
    "Plus10V":       ("Plus 0-10V Dimmer",    False,  "shellyDimmer", 1),
    "PlusWallDimmer": ("Plus Wall Dimmer",    False,  "shellyDimmer", 1),
    "DimmerG3":      ("Dimmer Gen 3",          True,  "shellyDimmer", 1),
    "Dimmer0110VPMG3": ("Dimmer 0/1-10V PM Gen 3", True, "shellyDimmer", 1),
    "DimmerG4":      ("Dimmer Gen 4",          True,  "shellyDimmer", 1),
    "Dimmer0110VPMG4": ("Dimmer 0/1-10V PM Gen 4", True, "shellyDimmer", 1),
    # Sensors (battery / push model) --------------------------------------
    "PlusHT":        ("Plus H&T",             False,  "shellyHT",     1),
    "HTG3":          ("H&T Gen 3",            False,  "shellyHT",     1),
    "PlusSmoke":     ("Plus Smoke",           False,  "shellySmoke",  1),
    "FloodSensorG4": ("Flood Gen 4",          False,  "shellyFlood",  1),
    # Input ----------------------------------------------------------------
    "PlusI4":        ("Plus i4",              False,  "shellyI4",     1),
    "PlusI4DC":      ("Plus i4 DC",           False,  "shellyI4",     1),
    "I4G3":          ("i4 Gen 3",             False,  "shellyI4",     1),
    # Energy meter ---------------------------------------------------------
    "ProEM":         ("Pro EM",               False,  "shellyEM",     2),   # 2x EM1 clamps (v3.12)
    "EMG3":          ("EM Gen 3",             False,  "shellyEM",     2),   # 2x EM1 clamps
    "Pro3EM":        ("Pro 3EM",              False,  "shellyEM",     3),
    "Pro3EM400":     ("Pro 3EM-400",          False,  "shellyEM",     3),
    "S3EMG3":        ("3EM Gen 3",            False,  "shellyEM",     3),
    # RGBW -----------------------------------------------------------------
    "PlusRGBWPM":    ("Plus RGBW PM",          True,  "shellyRGBW",   1),
    # Power meter, no relay: one PM1 component, pm1:0 (v4.8.0). App strings
    # from usnasoft/shellyscanner's device classes, and MiniPMG3 also from a
    # recorded Shelly.GetDeviceInfo (Luligu/matterbridge-shelly mock files);
    # the components from Shelly's device pages (PM1, no Switch).
    "PlusPMMini":    ("Plus PM Mini",          True,  "shellyPM",     1),
    "MiniPMG3":      ("PM Mini Gen 3",         True,  "shellyPM",     1),
    "PlugPMG3":      ("Plug PM Gen 3",         True,  "shellyPM",     1),
}

# Suffixes a firmware build or an add-on appends to the base app name.
_APP_SUFFIXES = ("ProAddon", "ZB")


def app_info_for(app):
    """APP_INFO entry for an app string, allowing for the build suffixes."""
    app = str(app or "")
    if app in APP_INFO:
        return APP_INFO[app]
    for suffix in _APP_SUFFIXES:
        if app.endswith(suffix) and app[:-len(suffix)] in APP_INFO:
            return APP_INFO[app[:-len(suffix)]]
    return None

# Device types that run on battery and cannot be polled on demand
PUSH_ONLY_TYPES = {"shellyHT", "shellySmoke", "shellyFlood"}

# Bluetooth devices — no IP of their own; reach Indigo via gateway POST webhooks
BLU_TYPES       = {"shellyBluButton", "shellyBluRC4"}

# Devices that live on ANOTHER Shelly's address: BLU buttons (event only) and
# BLU sensors read through a gateway's BTHome component (v3.20.0, polled). Any
# selection that asks "which device owns this address" must skip all of them.
GATEWAY_CHILD_TYPES = BLU_TYPES | {"shellyBluSensor"}

# Device types that use Light.Set / Light.GetStatus instead of Switch.*
LIGHT_TYPES     = {"shellyDimmer", "shellyRGBW"}

# Device types that have physical button inputs
INPUT_TYPES     = {"shellyRelay", "shellyUni", "shellyI4"}

# v4.3.0: the native state each plugin sensor type reports through. Indigo only
# gives a sensor device `sensorValue` when its SupportsSensorValue prop is True,
# and `onOffState` when SupportsOnState is True. These types set neither, so the
# smoke and flood alarms, the i4's first input and the energy meter's total
# power were written to states the devices did not have, and never appeared.
# (shellyBluSensor sets its own pair from the user's display choice.)
SENSOR_NATIVE_KIND = {
    "shellyHT":    "value",   # temperature
    "shellyEM":    "value",   # total power
    "shellyPM":    "value",   # power (v4.8.0)
    "shellySmoke": "onoff",   # smoke alarm
    "shellyFlood": "onoff",   # flood alarm
    "shellyI4":    "onoff",   # input 1
}


def sensor_supports_props(type_id):
    """The Supports* props a sensor type needs, or None for any other type."""
    kind = SENSOR_NATIVE_KIND.get(type_id)
    if kind is None:
        return None
    onoff = kind == "onoff"
    return {"SupportsOnState": onoff, "SupportsSensorValue": not onoff}


# v4.3.0: battery sensors report their charge only through the DevicePower
# component, which no sensor event carries. A webhook URL may read any status
# field in a ${...} token (Shelly Webhook docs, "URL token replacement"), so
# every sensor hook carries the battery too. A token the device cannot
# evaluate is sent verbatim, and _qp_float ignores it.
BATTERY_TOKEN = '${status["devicepower:0"].battery.percent}'


def sensor_hook_urls(type_id, base):
    """The (event, url) webhooks a battery sensor needs, [] for other types.

    No Gen 2+ flood sensor has a thermometer (Shelly's device pages list only
    DevicePower and Flood), so the flood hooks carry no temperature."""
    bat = f"&battery={BATTERY_TOKEN}"
    if type_id == "shellyHT":
        return [("temperature.change", f"{base}&type=ht&tC=${{ev.tC}}{bat}"),
                ("humidity.change",    f"{base}&type=ht&humidity=${{ev.rh}}{bat}")]
    if type_id == "shellySmoke":
        return [("smoke.alarm",     f"{base}&type=smoke&alarm=true{bat}"),
                ("smoke.alarm_off", f"{base}&type=smoke&alarm=false{bat}")]
    if type_id == "shellyFlood":
        return [("flood.alarm",     f"{base}&type=flood&flood=true{bat}"),
                ("flood.alarm_off", f"{base}&type=flood&flood=false{bat}")]
    return []


def detect_shelly_devices(device_info, config_keys):
    """Classify a Shelly Gen2+ device into the Indigo device(s) it maps to —
    one per channel. Pure function: the testable core Discover Shelly Devices
    calls for any app not in APP_INFO.

    Inputs:
      device_info  — dict from Shelly.GetDeviceInfo (we use ``app``; ``gen``,
                     ``model`` etc. are available but not required).
      config_keys  — the component-key list from Shelly.GetConfig /
                     Shelly.GetComponents, e.g. ['switch:0', 'input:0', 'sys'].

    Returns a list of dicts (one per channel), each:
      {device_type_id, channel, has_pm, app, source}
    where source is 'app' (matched the curated APP_INFO table) or 'components'
    (fallback classification for an app not yet in the table). Empty list = not
    a recognisable controllable Shelly (discovery would skip it / ask the user).

    Primary path is APP_INFO[app] — authoritative, and carries num_channels +
    has_pm. The component fallback means a brand-new Shelly model still maps
    sensibly instead of failing (a model missing from the table classifies
    from its components, e.g. a single relay from its 'switch:0').

    NB: this is IP/RPC discovery, so it never yields a BLU (Bluetooth) device —
    those have no IP of their own and are reached via a gateway, so they stay
    manual. Gen-1 devices have no RPC at all and are out of scope (the separate
    ShellyGen1 plugin owns them).
    """
    info = device_info or {}
    app  = info.get("app", "") or ""
    keys = list(config_keys or [])

    # Primary: the curated app -> (label, has_pm, type, channels) table.
    entry = app_info_for(app)
    if entry:
        _label, has_pm, type_id, n = entry
        n = max(1, int(n))
        return [{"device_type_id": type_id, "channel": i, "has_pm": bool(has_pm),
                 "app": app, "source": "app"} for i in range(n)]

    # Fallback: classify from the component keys (unknown / new app).
    def _ids(prefix):
        out = []
        for k in keys:
            if k.startswith(prefix + ":"):
                try:
                    out.append(int(k.split(":", 1)[1]))
                except (ValueError, IndexError):
                    pass
        return sorted(out)

    covers   = _ids("cover")
    rgbs     = _ids("rgb") + _ids("rgbw")
    lights   = _ids("light")
    ems      = _ids("em") + _ids("em1")
    switches = _ids("switch")
    inputs   = _ids("input")
    meters   = _ids("pm1")
    has_pm   = bool(meters) or bool(ems)

    def _mk(type_id, channels, pm):
        return [{"device_type_id": type_id, "channel": c, "has_pm": pm,
                 "app": app, "source": "components"} for c in channels]

    # Priority mirrors the natural Shelly hierarchy (a cover/light/rgb device
    # is never "just a switch" even though it has an underlying relay).
    if covers:
        return _mk("shellyCover", covers, has_pm)
    if rgbs:
        return _mk("shellyRGBW", [0], has_pm)
    if lights:
        return _mk("shellyDimmer", lights, has_pm)
    if ems:
        return _mk("shellyEM", ems, True)
    if switches:
        return _mk("shellyRelay", switches, has_pm)
    if meters:
        # v4.8.0: a power meter with no relay (PM Mini, Plug PM). It used to
        # map to nothing, so discovery refused it.
        return _mk("shellyPM", meters, True)
    if inputs:
        return _mk("shellyI4", [0], False)
    return []


# ── Discovered Shellys (v4.4.0) ──────────────────────────────────────────────
# Shellys found on the network are remembered here WITHOUT creating anything.
# The device dialogs' "Discovered Shelly" menu and Plugins -> ShellyDirect ->
# Create Indigo Devices... both read from this list. The older Discover Shelly
# Devices menu still creates every device it finds, exactly as before.

NO_PICK      = "_none_"   # Indigo menus need a non-empty id for every row
ALL_SHELLYS  = "_all_"

# How long a probe result is trusted before mDNS may trigger another probe.
DISCOVERED_REPROBE_SECS = 6 * 3600

# Worker threads for the probe-only subnet scan (each probe is one HTTP GET).
SCAN_WORKERS = 16

# Create Indigo Devices... checkboxes -> the device types each one covers.
CREATE_FAMILIES = {
    "inc_relays":  ("shellyRelay", "shellyUni"),
    "inc_covers":  ("shellyCover",),
    "inc_lights":  ("shellyDimmer", "shellyRGBW"),
    "inc_meters":  ("shellyEM", "shellyPM"),
    "inc_sensors": ("shellyHT", "shellyI4", "shellySmoke", "shellyFlood"),
}


def channel_specs(label, has_pm, base_type, num_ch, cover_mode=False):
    """The Indigo devices one classified Shelly maps to, one dict per device.

    Mirrors the creation rules in _discover_thread (v3.12-v3.14):
      * shellyEM with 3 channels is ONE 3-phase meter, not three devices;
      * any other multi-channel type is one device per channel, " Ch1".. names;
      * a multi-relay Shelly in cover profile is ONE cover device;
      * covers poll every 10 s.
    cover_mode is True / False, or None when the cover probe was inconclusive,
    in which case nothing is offered (a guess could create the wrong type).

    Each dict: {type_id, channel (int), has_pm, label, suffix, extra (props)}.
    """
    try:
        num_ch = max(1, int(num_ch))
    except (TypeError, ValueError):
        num_ch = 1
    has_pm    = bool(has_pm)
    em_3phase = (base_type == "shellyEM" and num_ch == 3)

    if num_ch > 1 and not em_3phase:
        if base_type == "shellyRelay" and cover_mode is None:
            return []
        if base_type == "shellyRelay" and cover_mode:
            return [{"type_id": "shellyCover", "channel": 0, "has_pm": False,
                     "label": f"{label} Cover", "suffix": "",
                     "extra": {"poll_interval": "10"}}]
        specs = []
        for ch in range(num_ch):
            extra = {"channel_id": str(ch)}
            if base_type == "shellyEM":
                extra["is_3phase"] = False      # multi-channel EM = EM1 components
            if base_type == "shellyCover":
                extra["poll_interval"] = "10"
            specs.append({"type_id": base_type, "channel": ch, "has_pm": has_pm,
                          "label": label, "suffix": f" Ch{ch + 1}", "extra": extra})
        return specs

    extra = {}
    if base_type == "shellyEM":
        extra["is_3phase"] = em_3phase
    if base_type == "shellyCover":
        extra["poll_interval"] = "10"
    return [{"type_id": base_type, "channel": 0, "has_pm": has_pm,
             "label": label, "suffix": "", "extra": extra}]


def pick_key(mac, type_id, channel):
    """Menu id for one discovered channel: 'MAC|typeId|channel'."""
    return f"{normalise_mac(mac)}|{type_id}|{int(channel)}"


def parse_pick_key(key):
    """(MAC, typeId, channel) from pick_key(), or None for anything else."""
    parts = str(key or "").split("|")
    if len(parts) != 3 or not parts[0] or not parts[1]:
        return None
    try:
        return parts[0], parts[1], int(parts[2])
    except ValueError:
        return None


def shelly_display_name(entry):
    """What a person calls a discovered Shelly: its own name, else its model."""
    name = str(entry.get("name", "") or "").strip()
    if name and not re.fullmatch(r".+-[0-9A-Fa-f]{6}", name):
        return name     # a name the user set, not the MAC-based default
    return str(entry.get("label", "") or entry.get("model", "") or "Shelly")


def channel_owner(entry, spec, assigned):
    """(dev_id, dev_name) of the Indigo device already bound to this channel,
    or None. assigned is {(identity, channel_str): (dev_id, dev_name)} with the
    identity being a device's stored MAC, or its stored IP when it has no MAC
    stored (the rule _duplicate_device_ids uses). A MAC never looks like an IP,
    so the two kinds of key cannot collide."""
    chan = str(spec.get("channel", 0))
    for ident in (normalise_mac(entry.get("mac", "")), str(entry.get("ip", "") or "")):
        if ident and (ident, chan) in assigned:
            return assigned[(ident, chan)]
    return None


# ── Gen 4 input reading over Modbus TCP (v4.4.0) ─────────────────────────────
# A Shelly input set to "button" reports state null over RPC (Shelly Input API:
# "null if the input instance is stateless, i.e. for type button"), so whether
# the button is held down cannot be read that way. Gen 4 firmware also exposes
# each input as a Modbus discrete input ("Currently available only on Gen4
# devices"), readable once the user has enabled Modbus on the Shelly.
#
# Everything here is READ-ONLY: function 4 (read input registers) and function
# 2 (read discrete inputs). The plugin never enables Modbus and never writes.
#
# From Shelly's Modbus and Input API pages (checked 02-11-2026):
#   * TCP port 502;
#   * input registers 30000-30005: device MAC, 12 ASCII bytes -> protocol
#     address 0, 6 registers;
#   * discrete input address = 100 + input_id * 10.
# NOT documented by Shelly: the unit id, and the byte order of the ASCII
# characters inside each 16-bit register. Unit 1 and "either order" follow
# berkinet/shelly-indigo, whose hardware test on a Gen 4 read the MAC this way
# (their docs/hardware-validation.md, 2 November 2026). Worth verifying on
# your own Gen 4 before relying on it.

MODBUS_PORT          = 502
MODBUS_UNIT_ID       = 1
MODBUS_TIMEOUT       = 1.5    # whole exchange, seconds
MODBUS_FN_DISCRETE   = 2      # read discrete inputs
MODBUS_FN_INPUT_REGS = 4      # read input registers
MODBUS_MAC_ADDRESS   = 0      # documented as register 30000
MODBUS_MAC_REGISTERS = 6      # 12 ASCII bytes
MODBUS_INPUT_OFFSET  = 100
MODBUS_INPUT_SIZE    = 10
MODBUS_RETRY_SECS    = 600    # after a failed read, leave Modbus alone this long
MODBUS_CONFIG_SECS   = 600    # how long a Modbus.GetConfig answer is trusted

# Device types whose Gen 4 models get input0/input1... states (v4.4.0).
INPUT_TRACK_TYPES = ("shellyRelay", "shellyDimmer")


class ModbusError(Exception):
    """A Modbus reply that cannot be trusted. Never turned into a reading."""


def modbus_input_address(input_id):
    """Discrete-input address of Shelly input `input_id` (Shelly Input API)."""
    i = int(input_id)
    if i < 0:
        raise ValueError(f"input id {input_id} is negative")
    address = MODBUS_INPUT_OFFSET + i * MODBUS_INPUT_SIZE
    if address > 0xFFFF:
        raise ValueError(f"input id {input_id} is beyond the Modbus address range")
    return address


def modbus_request(transaction, function, address, count, unit=MODBUS_UNIT_ID):
    """One Modbus TCP read request: MBAP header + PDU (12 bytes)."""
    return struct.pack(">HHHBBHH", transaction & 0xFFFF, 0, 6, unit,
                       function, address, count)


def modbus_check_reply(transaction, function, count, header, body):
    """The data bytes of a read reply, or ModbusError for anything unexpected:
    another transaction, an exception reply, or a size that does not match
    what was asked for."""
    if len(header) != 7:
        raise ModbusError("short Modbus header")
    tid, proto, length, _unit = struct.unpack(">HHHB", header)
    if tid != (transaction & 0xFFFF) or proto != 0:
        raise ModbusError("Modbus reply is for another request")
    if len(body) != length - 1 or len(body) < 2:
        raise ModbusError("Modbus reply length does not match its header")
    if body[0] == (function | 0x80):
        raise ModbusError(f"Shelly refused the Modbus read (exception code {body[1]})")
    if body[0] != function:
        raise ModbusError("Modbus reply is for another function")
    want = count * 2 if function == MODBUS_FN_INPUT_REGS else (count + 7) // 8
    if body[1] != want or len(body) != want + 2:
        raise ModbusError("Modbus reply carries the wrong amount of data")
    return bytes(body[2:])


def modbus_mac_candidates(data):
    """The MAC the MAC registers spell, in both byte orders within a register."""
    data    = bytes(data)
    swapped = b"".join(data[i:i + 2][::-1] for i in range(0, len(data), 2))
    found   = {normalise_mac(raw.decode("ascii", errors="replace")) for raw in (data, swapped)}
    found.discard("")
    return found


def modbus_read_inputs(host, expected_mac, input_ids, timeout=MODBUS_TIMEOUT, connect=None):
    """{input_id: bool} read from the Shelly at host, read-only.

    The Shelly's MAC is read first and must be expected_mac, so a reading is
    never taken from a different box that now holds this address. Raises
    ValueError, OSError (including timeouts) or ModbusError on any problem;
    the caller then writes nothing.
    """
    expected = normalise_mac(expected_mac)
    if not expected:
        raise ValueError("no MAC stored for this device, so its Modbus reply cannot be checked")
    ids = sorted({int(i) for i in input_ids})
    if not ids:
        return {}
    addresses = {i: modbus_input_address(i) for i in ids}
    connect   = connect or socket.create_connection
    deadline  = time.monotonic() + float(timeout)

    with connect((host, MODBUS_PORT), timeout=timeout) as sock:
        def _time_left():
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("Modbus read timed out")
            sock.settimeout(left)

        def _recv_exact(size):
            got = b""
            while len(got) < size:
                _time_left()
                part = sock.recv(size - len(got))
                if not part:
                    raise ConnectionError("Shelly closed the Modbus connection")
                got += part
            return got

        def _ask(transaction, function, address, count):
            _time_left()
            sock.sendall(modbus_request(transaction, function, address, count))
            header = _recv_exact(7)
            length = struct.unpack(">H", header[4:6])[0]
            if not 3 <= length <= 254:
                raise ModbusError("Modbus reply length is out of range")
            body = _recv_exact(length - 1)
            return modbus_check_reply(transaction, function, count, header, body)

        mac_data = _ask(1, MODBUS_FN_INPUT_REGS, MODBUS_MAC_ADDRESS, MODBUS_MAC_REGISTERS)
        if expected not in modbus_mac_candidates(mac_data):
            raise ModbusError(f"the Shelly answering Modbus at {host} is not {expected}")
        return {i: bool(_ask(2 + n, MODBUS_FN_DISCRETE, addresses[i], 1)[0] & 1)
                for n, i in enumerate(ids)}

# Shelly RPC payload keys handled directly by the per-type _poll_* methods.
# Anything NOT in this set is captured as a dynamic state by
# _capture_unhandled_fields().  This is a UNION across all device types;
# each individual poll passes its own subset so its native states aren't
# duplicated as dynamics.
_RPC_HANDLED_KEYS = {
    # Switch / Light common
    "id", "output", "apower", "voltage", "current", "temperature", "aenergy",
    "ret_aenergy", "errors", "tag",
    # Light specific
    "brightness", "rgb", "white", "mode", "transition", "effect",
    # Cover specific
    "state", "current_pos", "target_pos", "slat", "pos_control",
    "last_direction", "move_started_at", "move_timeout",
    # EM specific
    "act_power", "aprt_power", "pf", "freq",
    "a_voltage", "a_current", "a_act_power", "a_aprt_power", "a_pf", "a_freq",
    "b_voltage", "b_current", "b_act_power", "b_aprt_power", "b_pf", "b_freq",
    "c_voltage", "c_current", "c_act_power", "c_aprt_power", "c_pf", "c_freq",
    "n_current", "total_current", "total_act_power", "total_aprt_power",
    "user_calibrated_phase",
}

# Indigo-reserved native device-property names.  Never use these as custom
# state IDs — Indigo silently routes writes to the native slot.  See the
# Z2M v1.7 + Ecowitt v2.1 work and feedback_indigo_state_visibility.md.
_RESERVED_STATE_NAMES = {
    "batteryLevel", "brightnessLevel", "onOffState", "sensorValue",
    "whiteTemperature", "redLevel", "greenLevel", "blueLevel", "whiteLevel",
    "coolerIsOn", "heaterIsOn", "hvacOperationMode", "temperatureInput1",
    "setpointHeat", "setpointCool", "colorMode",
}

# RGBW built-in effects
RGBW_EFFECTS = {
    "0": "Static (no effect)",
    "1": "Meteor shower",
    "2": "Gradual change",
    "3": "Flash / blink",
    "4": "Gradual on/off",
    "5": "Random flicker",
}


class DeadlineReader(io.RawIOBase):
    """What the webhook listener reads a request through: each read waits at
    most `per_read` seconds, and none starts once `deadline` (a
    time.monotonic() value) has passed, so a whole request is bounded too,
    not only each read. A read past the deadline raises TimeoutError, which
    the handler already treats as a client that went quiet."""

    def __init__(self, sock, deadline, per_read):
        super().__init__()
        self._sock     = sock
        self._deadline = deadline
        self._per_read = per_read

    def readable(self):
        return True

    def readinto(self, buf):
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the request took too long")
        self._sock.settimeout(min(self._per_read, left))
        return self._sock.recv_into(buf)


def _package_version(name):
    """'17.1' for an importable package, 'not installed' when it cannot be
    imported. For the support banner only: nothing is installed or changed."""
    try:
        module = __import__(name)
    except Exception:
        return "not installed"
    return str(getattr(module, "__version__", "") or "installed, version unknown")


def support_banner_lines(host, devs):
    """The extra support-banner lines a forum reply asks for (finding 162):
    the two packages, where the settings came from (names only, never a
    value), the timing settings, the log level, and how many devices are
    held, locked or have no MAC stored. Reads only what the plugin holds:
    nothing is sent to any Shelly."""
    ws = _package_version("websockets")
    too_old = getattr(host, "_websockets_too_old", None)
    if too_old:
        ws += " (too old for the live connection)"
    from_secrets = [key for key, value in (
        ("INDIGO_SERVER_IP",         _SECRETS_INDIGO_IP),
        ("SHELLY_DISCOVERY_SUBNETS", _SECRETS_SHELLY_SUBNETS),
        ("SHELLY_USERNAME",          _SECRETS_SHELLY_USER),
        ("SHELLY_PASSWORD",          _SECRETS_SHELLY_PASS),
        ("SHELLY_DEVICE_PASSWORDS",  _SECRETS_SHELLY_DEVICE_PASSWORDS)) if value]
    source = (f"IndigoSecrets.py for {join_names(from_secrets)}, the Configure dialog "
              f"for the rest" if from_secrets else "the Configure dialog")
    offline_min = getattr(host, "stale_minutes", None)
    verify_min  = int(getattr(host, "mac_verify_secs", MAC_VERIFY_MINUTES * 60) // 60)
    timing = (f"offline after {offline_min} min silent, identity checked every "
              f"{verify_min} min, request timeout {getattr(host, 'timeout', '?')} s")
    handler = getattr(host, "indigo_log_handler", None)
    level = getattr(handler, "level", None)
    level_name = logging.getLevelName(level) if isinstance(level, int) else "unknown"
    mains = [d for d in devs if d.deviceTypeId not in GATEWAY_CHILD_TYPES]
    held   = sum(1 for d in mains if as_bool(d.pluginProps.get("hold_firmware"), False))
    locked = sum(1 for d in mains if d.deviceTypeId == "shellyRelay" and is_locked(d))
    no_mac = sum(1 for d in mains
                 if not normalise_mac(d.pluginProps.get("mac_address", "")))
    return [
        ("Packages:",       f"websockets {ws}, zeroconf {_package_version('zeroconf')}"),
        ("Settings From:",  source),
        ("Timing:",         timing),
        ("Log Level:",      level_name),
        ("Device Flags:",   f"{held} held, {locked} with Lock Off, {no_mac} with no MAC stored"),
    ]


class Plugin(indigo.PluginBase):

    # ---------------------------------------------------------------------------
    # Lifecycle
    # ---------------------------------------------------------------------------

    def __init__(self, plugin_id, display_name, version, prefs):
        super().__init__(plugin_id, display_name, version, prefs)

        self.timestamp_enabled = bool(prefs.get("timestampEnabled", True))
        if install_timestamp_filter:
            self._ts_filter = install_timestamp_filter(self, enabled=self.timestamp_enabled)
        else:
            self._ts_filter = None

        self.timeout         = self._pref_int(prefs, "timeout_secs",   3)
        self.server_ip       = str(_SECRETS_INDIGO_IP or prefs.get("indigo_server_ip", "") or "").strip()
        if not self.server_ip:
            log(
                "No Indigo server IP configured. Set INDIGO_SERVER_IP in IndigoSecrets.py "
                "OR fill Indigo Server IP in Plugins -> ShellyDirect -> Configure.", level="ERROR"
            )
        # discovery_subnets / shelly auth: IndigoSecrets first, PluginConfig fallback.
        # No hardcoded default subnet — it depended on the developer's LAN.
        self.subnets_raw     = (_SECRETS_SHELLY_SUBNETS or prefs.get("discovery_subnets", "")).strip()
        self.subnets         = [s.strip() for s in self.subnets_raw.split(",") if s.strip()]
        if not self.subnets:
            log(
                "No discovery subnets configured. Set SHELLY_DISCOVERY_SUBNETS in "
                "IndigoSecrets.py OR fill Discovery Subnets in Plugins -> ShellyDirect "
                "-> Configure (e.g. '192.168.1' for a 192.168.1.0/24 LAN).",
                level="ERROR",
            )
        self.stale_minutes   = self._pref_int(prefs, "stale_minutes",  10)
        # v3.15: webhook listener port is configurable — a port collision used
        # to leave the plugin permanently webhook-dead with no user remedy.
        self.webhook_port    = self._pref_int(prefs, "webhook_port", WEBHOOK_PORT)
        self.shelly_user     = (_SECRETS_SHELLY_USER or prefs.get("shelly_username", "")).strip()
        self.shelly_pass     = (_SECRETS_SHELLY_PASS or prefs.get("shelly_password", "")).strip()
        self.firmware_notify = prefs.get("firmware_notify_enabled", False)
        # Routine per-command narration ('sent "X" on', a sensor report, a
        # daily baseline reset) goes to this plugin's OWN log unless the user
        # asks for it. It used to go straight to the shared Indigo event log:
        # measured 31-Aug to 05-Sep-2026, the on/off echo alone was 36 lines a
        # day there, and it grows with every device added. Faults are NOT
        # covered by this switch and always reach the event log.
        self.log_activity    = as_bool(prefs.get("logActivityToEventLog"), False)

        self.last_polled          = {}   # {dev_id: float}
        self.last_detail          = {}   # {dev_id: float}  slow self-description sweep
        self.last_seen            = {}   # {dev_id: float}
        self.fail_count           = {}   # {dev_id: int}  consecutive poll failures
        self._webhook_repairs     = {}   # {shelly_ip: ts} stale-devId repair rate limit (v3.13)
        # Serialises pluginProps read-modify-write cycles between the MAC
        # backfill thread and the poll thread's dynamic-state capture —
        # deliberately held across replacePluginPropsOnServer: an
        # interleaved RMW silently drops one side's changes (v3.14).
        self._props_lock          = threading.RLock()
        self.webhook_server       = None
        self._listener_down       = False  # the port could not be bound: no hook is written
        self._listener_tries      = 0      # failed binds in a row
        self._listener_retry_at   = 0.0    # when the tick tries the port again
        self._listener_host       = ""
        self._listener_warned     = {}     # {kind: ts} malformed-request warning, once an hour
        self.energy_data          = {}   # {str(dev_id): {...baselines + history...}}
        self._energy_lock         = threading.RLock()  # guards energy_data RMW across threads
        self._energy_save_lock    = threading.Lock()   # one writer of energy_data.json at a time
        # last_date persisted across restarts so a restart spanning midnight still
        # triggers the daily reset on the first tick (network available), instead of
        # silently skipping it because __init__ seeded today.
        # v3.14: the energy JSON's __meta__.last_date is authoritative — it is
        # written atomically with the baselines it describes, and survives a
        # CRASH (pluginPrefs only flush to disk on a graceful shutdown).
        self.last_date            = prefs.get("lastEnergyDate") or str(_today())
        self._energy_dirty        = False  # a baseline changed since the last save
        self._energy_saved_at     = 0.0    # time.time() of the last good save
        self._energy_save_blocked = False  # True: the file could not be loaded or kept aside
        self._energy_save_failing = False  # a save failed and was reported; quiet until one works
        self._clock_back_warned   = None   # last_date the clock-back warning was given for
        self.power_alert_active   = {}   # {dev_id: bool}
        self.triggers             = []   # active Indigo trigger objects
        self.var_folder_id        = None # lazy-created ShellyDirect variable folder
        self.last_webhook_check   = 0.0  # timestamp of last webhook health check
        self.last_firmware_check  = 0.0  # timestamp of last firmware notify check
        self.webhook_repair_fails = {}   # {dev_id: int}  consecutive repairs that didn't stick
        self._dup_warned          = set()# MAC/IP+channel keys already warned about as duplicates

        # ── Identity by MAC (v3.16.0) ────────────────────────────────────────
        self.mac_verify_secs   = max(60, self._pref_int(prefs, "mac_verify_minutes",
                                                        MAC_VERIFY_MINUTES) * 60)
        self._mdns_map         = {}   # {MAC: (ip, first_seen_ts, last_seen_ts)}
        self._mdns_lock        = threading.RLock()
        self._zc               = None
        self._zc_browser       = None
        self._mdns_refreshed   = 0.0  # last forced re-browse
        self._mac_verified     = {}   # {dev_id: ts of last good identity check}
        self._identity_bad     = {}   # {dev_id: MAC found instead} - writes refused
        self._identity_bad_ip  = {}   # {dev_id: address that MAC answered at} - commands refused there
        self._identity_warned  = set()# (dev_id, ip, found_mac) already logged once
        self._relocate_attempt = {}   # {dev_id: ts} throttles offline relocation
        self._webhook_bad      = set() # dev_ids whose webhook trouble was announced
        self._blu_hook_bad     = set() # BLU dev_ids whose hook trouble was announced
        self._webhook_setup_fails = {}  # {dev_id: consecutive transport failures configuring hooks}
        self._confirm_attempt  = {}   # {dev_id: ts} throttles confirm-at-new-address
        self._return_checked   = {}   # {dev_id: ts} identity checked on its first poll back
        self._learn_refused    = set()# (dev_id, MAC) not learned because another device holds it
        self._link_wrong       = {}   # {dev_id: MAC} the live link heard a different Shelly
        self._started_ip       = {}   # {dev_id: address} at the device's last start
        self._restarted        = set()# dev_ids started more than once in this run
        self._sender_macs      = {}   # {ip: (MAC, ts)} read at a webhook sender's address
        self._discover_busy    = threading.Lock()   # one Discover Shelly Devices run at a time

        # ── Webhook ownership (v3.19.0) ──────────────────────────────────────
        # One configure at a time per device. A props save restarts the device
        # and a caller could start a second configure at the same moment; both
        # listed, both found nothing, both created, and two plugs here ended up
        # with every hook registered twice.
        self._configure_locks  = {}   # {dev_id: Lock}
        self._configure_guard  = threading.Lock()
        self._components       = {}   # {ip: (ts, set of component keys)}
        self._foreign_warned   = set()# (dev_id, source ip) already reported once
        self._follow_kept      = set()# (dev_id, sender, stored ip) not moved: still answers there
        self._moving_to        = {}   # {dev_id: new ip} while _follow_sender moves a Shelly
        # Refuse a webhook whose sender is not the device it names. Off only for
        # a network where a router rewrites the sender's address (NAT).
        self.webhook_source_check = as_bool(prefs.get("webhook_source_check"), True)
        # ── HTTPS (v3.19.0) ──────────────────────────────────────────────────
        # Shellys that leave the factory on 2.0.0+ firmware run "enhanced
        # security": plain HTTP is redirected to HTTPS with a certificate from
        # Shelly's own authority. Hosts that redirected once are remembered.
        self._https_hosts      = set()

        # ── v3.20.0 ──────────────────────────────────────────────────────────
        self._offline_batch    = []   # [(ts, name, reason)] waiting to be reported
        self._online_batch     = []   # [(ts, name, how)]
        self._switch_changed   = {}   # {dev_id: True} a webhook saw the switch move
        self._presence_lock    = threading.Lock()   # the two batches above, nothing else
        self._relay_change_lock = threading.Lock()  # _relay_changes only, never an Indigo call
        self._relay_changes    = {}   # {dev_id: (on, monotonic ts, ts of the last change or None)}
        self._poll_problem     = {}   # {dev_id: text} poll error already warned about
        self._tick_last        = 0.0  # time of the last tick (gap detection)
        self._tick_done        = 0.0  # time the last tick's work ended
        self._tick_mono        = None # time.monotonic() at the last tick's start
        self._tick_gap_said    = False# the current run of gaps has been logged
        self._ticks_resumed_at = 0.0  # time the tick came back after a gap
        self._led_applied      = {}   # {dev_id: price band shown on its ring}
        self._price_checked    = 0.0
        self._price_band       = None
        self._price_pence      = None
        self._firmware_busy    = threading.Lock()
        self._price_busy       = threading.Lock()   # one price-light pass at a time
        self._fw_running       = {}   # {ip: (ts asked, version)} the firmware each Shelly runs
        self._fw_announced     = None # {box key: version} already announced; read on first use
        self._switch_cmd_at    = {}   # {(ip, switch id): time.monotonic() of the last Switch.Set}
        self._switch_setting_warned = set()   # (dev_id, prop, value) of unusable switch settings named once
        self._obj_names        = {}   # {gateway ip: {obj_id: name}} BTHome object names

        # ── v4.0.0 live connection ──────────────────────────────────────────
        self.live_connection   = as_bool(prefs.get("live_connection"), True)
        self._links            = {}   # {ip: ShellyLink}
        self._stopping         = False   # v4.3.5: True once Indigo starts stopping us
        self._unconfirmed      = set()   # v4.3.6: started, no successful read yet
        self._stopped_ids      = set()   # stopped or deleted, not started since
        self._dev_runs         = {}      # {dev_id: starts this run} (AUDIT-P7 N3)
        self._went_offline     = set()   # marked offline, Device Went Offline fired (165)
        self._prov_tick        = {}      # {str(dev_id): tick a first 0 was held in}
        self._links_checked    = 0.0
        self._live_lock        = threading.Lock()   # v4.5.0: one liveConnection write at a time
        self._link_status      = {}   # {dev_id: merged component status}
        self._link_dirty       = {}   # {dev_id: ts of the first unapplied delta}
        self._link_poll_waiting = set()  # relays with one poll asked until a full status (N6)
        self._link_applied     = {}   # {dev_id: ts of the last pushed write}
        self._link_warned      = set()# ips whose identity refusal was reported

        # ── v4.4.0 discovered Shellys (nothing is created from these) ───────
        self._discovered       = {}   # {MAC: entry} see _remember_shelly
        self._discovered_lock  = threading.RLock()
        self._probing          = set()# ips with a probe in flight
        self._scan_running     = False
        self._create_lock      = threading.Lock()   # one Create Indigo Devices run at a time

        # ── v4.4.0 Gen 4 input states (Modbus read-only) ────────────────────
        self._gen_cache        = {}   # {ip: (ts, gen int or None, MAC that answered)}
        self._input_cfg        = {}   # {(ip, input_id): (ts, Input.GetConfig dict)}
        self._modbus_cfg       = {}   # {ip: (ts, Modbus enabled bool)}
        self._modbus_backoff   = {}   # {ip: ts of the last failed Modbus read}
        self._modbus_warned    = set()# ips whose Modbus identity refusal was reported
        self._load_price_prefs(prefs)

        log_level = self._pref_int(prefs, "logLevel", logging.INFO)
        self.indigo_log_handler.setLevel(log_level)
        self._load_energy_data()

        # Startup banner moved to showPluginInfo on demand (revised 25-May-2026 per Jay).

    def _log_activity(self, message):
        """Routine narration: this plugin's own log, or the event log on request.

        The Indigo event log is shared by every plugin, so a line emitted once
        per command, per sensor report or per day belongs in the plugin's own
        file. self.logger.debug() reaches that file (its handler runs at
        THREADDEBUG) and does not reach the event log; self.logger.info() does
        both. Nothing is lost either way -- only the default audience changes.

        Never route a WARNING or an ERROR through here. Log_Error_Watch.py reads
        the EVENT log and nothing else, so a fault that lands only in the
        plugin's own file is a fault nobody is watching.

        Nor a genuine action on the house. A cover opening, closing or moving to
        a position keeps its plain log() line, because the event log is the only
        record that the plugin moved something physical.
        """
        if self.log_activity:
            self.logger.info(message)
        else:
            self.logger.debug(message)

    def startup(self):
        self._start_webhook_server()
        self._start_mdns()
        try:
            self._check_websockets_version()
        except Exception as exc:
            self.logger.debug(f"websockets version not checked: {exc}")
        try:
            self._prune_energy_data()
        except Exception as exc:
            self.logger.debug(f"energy data prune: {exc}")

    def _begin_stopping(self):
        """Raise the stopping flag and tell every live link to leave (v4.3.5).

        Called from stopConcurrentThread (Indigo stops the thread BEFORE it calls
        shutdown) and again at the very start of shutdown. Every handler that
        would touch indigo.* checks the flag first, so a websocket frame or a
        webhook that arrives while Indigo closes its connection to us does
        nothing, instead of logging "CClientMgr not created". Cannot raise."""
        self._stopping = True
        try:
            for link in list(self._links.values()):
                try:
                    link.stop()
                except Exception:
                    pass
        except Exception:
            pass

    def _note_stopping(self):
        try:
            self._begin_stopping()
        except Exception:
            pass

    def stop_concurrent_thread(self):
        self._note_stopping()
        base = getattr(super(), "stop_concurrent_thread", None)
        if base is not None:
            base()
    stopConcurrentThread = stop_concurrent_thread

    def _close_links(self, ceiling=3.0, per_link=1.5):
        """Wait for the link threads to leave: bounded, never self.sleep (Indigo
        has stopped the thread, so self.sleep would raise here)."""
        deadline = time.time() + ceiling
        for link in list(self._links.values()):
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            try:
                link.join(min(per_link, remaining))
            except Exception:
                pass

    def shutdown(self):
        # v4.3.5: flag first, so nothing below or on another thread calls
        # indigo.* on a connection Indigo may already be closing. Each step is
        # guarded: nothing here may raise out of shutdown().
        self._note_stopping()
        # Indigo writes its own 'Stopping plugin' and 'Stopped plugin' lines
        # around this call, so an event-log line here said it a third time.
        try:
            self.logger.debug("Shelly Direct plugin stopping")
        except Exception:
            pass
        try:
            self._close_links()
        except Exception:
            pass
        try:
            self._save_energy_data()
        except Exception:
            pass
        try:
            self._stop_mdns()
        except Exception:
            pass
        if self.webhook_server:
            try:
                self.webhook_server.shutdown()
            except Exception:
                pass
            try:
                self.webhook_server.server_close()   # release the listening socket FD
            except Exception:
                pass

    # ---------------------------------------------------------------------------
    # Device lifecycle
    # ---------------------------------------------------------------------------

    def _keep_churn_out_of_sql_logger(self, dev):
        """v3.18.4: see SQL_LOGGER_CHURN_STATES. Writes only when something is
        missing, so a restart re-checks every device without rewriting it."""
        try:
            shared = dev.sharedProps
            merged = merge_sql_logger_ignore(shared.get("sqlLoggerIgnoreStates", ""),
                                             sql_logger_churn_states(getattr(dev, "deviceTypeId", "")))
            if merged is None:
                return
            shared["sqlLoggerIgnoreStates"] = merged
            dev.replaceSharedPropsOnServer(shared)
            self.logger.debug(f"[{dev.name}] SQL Logger now skips {merged}")
        except Exception as exc:
            self.logger.warning(f"[{dev.name}] could not set the SQL Logger ignore "
                                f"list ({exc}); history keeps the counters")

    def deviceStartComm(self, dev):
        self.logger.debug(f"deviceStartComm: {dev.name} ({dev.deviceTypeId})")
        drop_bound_set(self)                # the sign-in's bound set (N2)
        stopped = getattr(self, "_stopped_ids", None)
        if stopped is not None:
            stopped.discard(dev.id)
        # AUDIT-P7 N3: a new run, so a poll begun under the last one (at the
        # old address, perhaps) writes nothing when it ends.
        runs = getattr(self, "_dev_runs", None)
        if runs is not None:
            runs[dev.id] = runs.get(dev.id, 0) + 1
        # v4.3.0: give a sensor the native state it reports through, first, so
        # the refresh below brings it into being.
        dev = self._sensor_display(dev)
        # Refresh state list so any new states added in Devices.xml are available
        dev.stateListOrDisplayStateIdChanged()
        self.last_polled[dev.id] = 0
        self.last_seen[dev.id]   = time.time()
        # A device restarted with a different address (a props save, or the
        # plugin following it by MAC) has not had its MAC checked THERE, so
        # an earlier check does not count: the first poll reads it again, and
        # no webhook is written at the new address before that.
        started = getattr(self, "_started_ip", None)
        if started is None:
            started = self._started_ip = {}
        ip_now = dev.pluginProps.get("ip_address", "").strip()
        verified = getattr(self, "_mac_verified", None)
        if dev.id in started and started[dev.id] != ip_now and verified is not None:
            verified.pop(dev.id, None)
        # Started before in this run: a device restart (a props save), not the
        # plugin starting. reading_gap_note words its first change by this.
        restarted = getattr(self, "_restarted", None)
        if restarted is None:
            restarted = self._restarted = set()
        if dev.id in started:
            restarted.add(dev.id)
        else:
            restarted.discard(dev.id)
        started[dev.id] = ip_now
        # v4.3.6: whatever readings the device shows now are from before this
        # start. Until one read succeeds, a single failed poll means offline.
        unconfirmed = getattr(self, "_unconfirmed", None)
        if unconfirmed is not None:
            unconfirmed.add(dev.id)
        # v3.19.0: no longer forces deviceOnline True. A start happens on every
        # props save as well as at launch, and announcing a plug that is off at
        # the wall as online, only for the next poll to take it back, told
        # anything reading the state something false. The first poll decides.
        self._keep_churn_out_of_sql_logger(dev)
        # v4.5.0: liveConnection must not keep a True left by the last run. At
        # plugin start no link exists yet, so this writes False (once, and only
        # if the state is not False already); the tick writes True when the link
        # is really up. The device is fetched again because the state list was
        # refreshed above and `dev` may pre-date the new state.
        self._links_checked = 0.0              # start or review links on the next tick
        try:
            self._sync_live_state(indigo.devices[dev.id])
        except Exception as exc:
            self.logger.debug(f"[{dev.name}] {LIVE_STATE} not seeded: {exc}")
        # A device that was already offline when the plugin started (its
        # deviceOnline is False from the last run) shows "unreachable" from
        # here, not from _mark_offline, whose body runs only on the change.
        # After the state-list refresh and the write above, so neither undoes it.
        sync_error_state(self, dev)
        # v3.14: the initial poll + webhook configure moved OFF the lifecycle
        # thread — with several offline devices, plugin startup used to stall
        # for (devices x timeout) seconds doing serial blocking network I/O.
        if dev.deviceTypeId == "shellyBluSensor":
            self._blu_sensor_display(dev)

        def _start_net():
            # Each step is skipped once the device has been stopped or deleted
            # (a props save stops it again within moments of starting it).
            try:
                # BLU devices are pure-event Bluetooth peripherals — no direct poll
                if dev.deviceTypeId not in BLU_TYPES:
                    self._poll_device(dev)
                if _dev_stopped(self, dev.id) or _is_stopping(self):
                    return
                self._configure_webhooks(dev)
                if _dev_stopped(self, dev.id) or _is_stopping(self):
                    return
                if dev.deviceTypeId == "shellyRelay":
                    self._apply_switch_settings(dev)
            except Exception as exc:
                self.logger.debug(f"[{dev.name}] startComm network init: {exc}")
        threading.Thread(target=_start_net, daemon=True).start()
        # Backfill MAC address for existing devices that pre-date MAC storage.
        # Guard: only run if mac_address not yet stored, avoiding recursive trigger
        # from replacePluginPropsOnServer inside _backfill_mac.
        if not dev.pluginProps.get("mac_address") and dev.deviceTypeId not in GATEWAY_CHILD_TYPES:
            threading.Thread(
                target=self._backfill_mac, args=(dev,), daemon=True
            ).start()

    def deviceStopComm(self, dev):
        self.logger.debug(f"deviceStopComm: {dev.name}")
        drop_bound_set(self)                # the sign-in's bound set (N2)
        # First, so a poll or start thread still in flight for it writes
        # nothing more and puts back none of the records dropped below.
        stopped = getattr(self, "_stopped_ids", None)
        if stopped is not None:
            stopped.add(dev.id)
        self.last_polled.pop(dev.id, None)
        self.last_seen.pop(dev.id, None)
        # What the live link held for it is from this run (and, after an
        # address change, from the Shelly at the old address).
        try:
            self._forget_link_status(dev.id)
        except Exception:
            pass
        unconfirmed = getattr(self, "_unconfirmed", None)
        if unconfirmed is not None:
            unconfirmed.discard(dev.id)
        # A poll error and the last switch change belong to this run of the
        # device: a fault that outlasts a restart is warned about again.
        problems = getattr(self, "_poll_problem", None)
        if problems is not None:
            problems.pop(dev.id, None)
        lock = getattr(self, "_relay_change_lock", None)
        if lock is not None:
            with lock:
                self._relay_changes.pop(dev.id, None)
        # v4.5.0: a stopped device has no live connection, whatever the socket
        # is doing (a second channel may still hold it open). This is also what
        # runs for every device when the plugin itself stops or is disabled, so
        # no device goes on reading "connected" while the plugin is not running.
        # Indigo makes this call before shutdown(), over a connection it is
        # still using, and the write is guarded: it cannot raise.
        self._links_checked = 0.0              # close a link nobody needs on the next tick
        self._sync_live_state(dev, stopped=True)

    # Props whose change means the device must be restarted (re-polled at the
    # new address, webhooks re-pointed). Everything else the plugin writes into
    # the props itself -- a learned MAC, newly seen dynamic fields, the RGBW
    # profile -- used to restart the device too, because Indigo's default says
    # "restart on ANY change". Each restart re-ran the webhook configure, and
    # two of them overlapping is what doubled the hooks on two plugs.
    RESTART_PROPS = ("ip_address", "channel_id", "bthome_id",
                     # v3.20.0: a change here must reach the device, and the
                     # restart is what sends it (see _apply_switch_settings).
                     "manage_switch_settings", "auto_off_minutes", "power_limit_w",
                     "current_limit_a", "initial_state", "display_kind")

    def didDeviceCommPropertyChange(self, orig_dev, new_dev):
        old, new = orig_dev.pluginProps, new_dev.pluginProps
        return any(restart_prop_value(old, k) != restart_prop_value(new, k)
                   for k in self.RESTART_PROPS)

    # ---------------------------------------------------------------------------
    # Trigger lifecycle
    # ---------------------------------------------------------------------------

    def triggerStartProcessing(self, trigger):
        self.triggers.append(trigger)

    def triggerStopProcessing(self, trigger):
        self.triggers = [t for t in self.triggers if t.id != trigger.id]

    # ---------------------------------------------------------------------------
    # Preferences
    # ---------------------------------------------------------------------------

    def validatePrefsConfigUi(self, values_dict):
        errors = indigo.Dict()
        raw = values_dict.get("discovery_subnets", "").strip()
        if not raw:
            # v3.13: a blank field is fine when IndigoSecrets provides the
            # subnets — the dialog help text promises 'set one or the other'.
            if not _SECRETS_SHELLY_SUBNETS:
                errors["discovery_subnets"] = ("At least one subnet is required "
                                               "(e.g. 192.168.1), or set "
                                               "SHELLY_DISCOVERY_SUBNETS in IndigoSecrets.py")
        else:
            for s in raw.split(","):
                s = s.strip()
                parts = s.split(".")
                if len(parts) != 3 or not octets_ok(parts):
                    errors["discovery_subnets"] = (
                        f"Invalid subnet '{s}'. Use three octets only, e.g. 192.168.1"
                    )
                    break
        validate_other_prefs(values_dict, errors)
        return (len(errors) == 0), values_dict, errors

    def closedPrefsConfigUi(self, values_dict, user_cancelled):
        if not user_cancelled:
            # v3.13: mirror __init__'s IndigoSecrets-first resolution exactly —
            # a dialog save used to DROP the secrets precedence for subnets and
            # the Shelly credentials until the next restart.
            self.timeout         = self._pref_int(values_dict, "timeout_secs", 3)
            # Compared as RESOLVED, before and after: with IndigoSecrets
            # supplying the address the dialog's field is blank and ignored,
            # and an edit to it changes nothing.
            old_server_ip        = getattr(self, "server_ip", "")
            self.server_ip       = str(_SECRETS_INDIGO_IP
                                       or values_dict.get("indigo_server_ip", "") or "").strip()
            self.subnets_raw     = (_SECRETS_SHELLY_SUBNETS
                                    or values_dict.get("discovery_subnets", "")).strip()
            self.subnets         = [s.strip() for s in self.subnets_raw.split(",") if s.strip()]
            self.stale_minutes   = self._pref_int(values_dict, "stale_minutes", 10)
            self.shelly_user     = (_SECRETS_SHELLY_USER
                                    or values_dict.get("shelly_username", "")).strip()
            self.shelly_pass     = (_SECRETS_SHELLY_PASS
                                    or values_dict.get("shelly_password", "")).strip()
            self.firmware_notify = values_dict.get("firmware_notify_enabled", False)
            self.log_activity    = as_bool(values_dict.get("logActivityToEventLog"), False)
            self.webhook_source_check = as_bool(values_dict.get("webhook_source_check"), True)
            self._load_price_prefs(values_dict)
            self._price_checked = 0.0          # re-read the price on the next tick
            self.live_connection = as_bool(values_dict.get("live_connection"), True)
            self._links_checked = 0.0          # start or stop links on the next tick
            # AUDIT-P7 N1: the live connection may only now be in use, so the
            # websockets version is checked here too: one warning, and no link
            # is tried that is bound to fail.
            try:
                Plugin._check_websockets_version(self)
            except Exception as exc:
                logger = getattr(self, "logger", None)
                if logger is not None:
                    logger.debug(f"websockets version not checked: {exc}")
            self.mac_verify_secs = max(60, self._pref_int(values_dict, "mac_verify_minutes",
                                                          MAC_VERIFY_MINUTES) * 60)
            self.indigo_log_handler.setLevel(self._pref_int(values_dict, "logLevel", logging.INFO))
            if self.server_ip and self.server_ip != old_server_ip:
                self._start_repoint_webhooks(old_server_ip)

    def _start_repoint_webhooks(self, old_server_ip):
        """The Indigo server address changed in Configure (findings 115, 139):
        point every Shelly's hooks at the new one now, not at the next health
        check up to six hours later. Off the dialog's thread, one run at a
        time, through the normal configure path with all its identity gates;
        hooks at the old address are removed there as stale. A second change
        while a run is going makes it go round once more."""
        guard = getattr(self, "_repoint_guard", None)
        if guard is None:
            guard = self._repoint_guard = threading.Lock()
        with guard:
            if getattr(self, "_repoint_running", False):
                self._repoint_again = True      # the running pass goes round again
                return
            if _is_stopping(self):
                self.logger.debug("server address changed while stopping: no webhook "
                                  "is re-pointed")
                return
            if getattr(self, "_listener_down", False):
                # Nothing can be sent now; the listener sets every Shelly's
                # hooks up, at the new address, once it starts.
                log(f"Indigo server address changed from {old_server_ip or 'none'} to "
                    f"{self.server_ip}. The webhook listener is not running, so the "
                    f"Shellys' webhooks are pointed at it once it starts.")
                return
            self._repoint_running = True
            self._repoint_again   = False
        log(f"Indigo server address changed from {old_server_ip or 'none'} to "
            f"{self.server_ip} - pointing the Shellys' webhooks at it")

        def _run():
            while True:
                try:
                    count = self._configure_all_webhooks()
                    self.logger.debug(f"webhooks re-pointed on {count} device(s)")
                except Exception as exc:
                    self.logger.debug(f"webhook re-point: {exc}")
                with guard:
                    if not self._repoint_again or _is_stopping(self):
                        self._repoint_running = False
                        return
                    self._repoint_again = False
        threading.Thread(target=_run, daemon=True).start()

    def _address_clash(self, ip, values_dict, type_id, dev_id):
        """Name of another device already on this address, or "".

        A single Shelly legitimately backs several Indigo devices — one per
        channel on a 2PM, and every BLU button shares its gateway's address — so
        the test is on address + channel, and only devices with a DIFFERENT MAC
        count as a clash.
        """
        if type_id in GATEWAY_CHILD_TYPES:
            return ""
        chan = str(values_dict.get("channel_id", "0") or "0")
        mac  = normalise_mac(values_dict.get("mac_address", ""))
        for dev in indigo.devices.iter("self"):
            if dev.id == dev_id or dev.deviceTypeId in GATEWAY_CHILD_TYPES:
                continue
            props = dev.pluginProps
            if props.get("ip_address", "").strip() != ip:
                continue
            if str(props.get("channel_id", "0") or "0") != chan:
                continue
            other_mac = normalise_mac(props.get("mac_address", ""))
            if mac and other_mac and mac == other_mac:
                continue        # genuinely the same physical device
            return dev.name
        return ""

    def validateDeviceConfigUi(self, values_dict, type_id, dev_id):
        errors = indigo.Dict()
        self._validate_pick(values_dict, type_id, dev_id, errors)   # v4.4.0
        ip = values_dict.get("ip_address", "").strip()
        if not ip:
            label = "Gateway IP address is required." if type_id in GATEWAY_CHILD_TYPES else "IP address is required."
            errors["ip_address"] = label
        else:
            parts = ip.split(".")
            if len(parts) != 4 or not octets_ok(parts):
                errors["ip_address"] = "Please enter a valid IPv4 address (e.g. 192.168.1.10)."
            else:
                clash = self._address_clash(ip, values_dict, type_id, dev_id)
                if clash:
                    errors["ip_address"] = (
                        f"{ip} is already used by \"{clash}\". Two devices sharing an "
                        f"address poll the same physical Shelly and corrupt each other's "
                        f"energy figures. Give this one its own address."
                    )
        if type_id in GATEWAY_CHILD_TYPES:
            bthome_id = values_dict.get("bthome_id", "").strip()
            if not bthome_id:
                errors["bthome_id"] = "BTHome Device ID is required (integer, e.g. 200)."
            else:
                try:
                    int(bthome_id)
                except ValueError:
                    errors["bthome_id"] = "BTHome Device ID must be an integer (e.g. 200, 201, 202)."
        if type_id == "shellyRelay" and as_bool(values_dict.get("manage_switch_settings"), False):
            # Refused here: text, a negative, nan, inf, a value out of range and
            # one so small it would reach the Shelly as nought.
            for field, (_label, message) in SWITCH_SETTING_FIELDS.items():
                if switch_setting(field, values_dict.get(field))[0] == "bad":
                    errors[field] = message
        if type_id == "shellyRelay" and values_dict.get("power_alert_enabled", False):
            try:
                float(values_dict.get("power_alert_watts", ""))
            except (ValueError, TypeError):
                errors["power_alert_watts"] = "Enter a valid wattage threshold (e.g. 2000)"
        return (len(errors) == 0), values_dict, errors

    # ---------------------------------------------------------------------------
    # Standard device actions  (relay, uni, cover on/off, dimmer on/off)
    # ---------------------------------------------------------------------------

    def actionControlSensor(self, action, dev):
        # Seven device types are declared type="sensor" (shellyHT/I4/Smoke/Flood/EM/BluButton/BluRC4).
        # Without this method Indigo logs "plugin does not define method actionControlSensor" and drops
        # the action. RequestStatus re-polls via _poll_device (a no-op for the push-only types).
        try:
            if action.sensorAction == indigo.kSensorAction.RequestStatus:
                self._poll_device(dev)
            else:
                self.logger.warning(f"{dev.name}: unsupported sensor action {action.sensorAction}")
        except Exception as e:
            self.logger.error(f"{dev.name}: actionControlSensor failed — {e}")

    def actionControlDevice(self, action, dev):
        try:
            if not dev.enabled:
                return

            type_id = dev.deviceTypeId

            if type_id == "shellyCover":
                self._cover_standard_action(action, dev)
                return

            # A status request reads, and the poll gate guards reads itself.
            if action.deviceAction == indigo.kDeviceAction.RequestStatus:
                self._poll_device(dev)
                return

            # Indigo sends a dimmer's brightness actions here, the only
            # device-action callback it calls: actionControlDimmer is the
            # plugin's own handler for them, with Lock Off, the one try for
            # an offline device and the missing-address line. On, off and
            # toggle are not routed, so they work exactly as before.
            if type_id in LIGHT_TYPES and action.deviceAction in (
                    indigo.kDeviceAction.SetBrightness,
                    indigo.kDeviceAction.BrightenBy,
                    indigo.kDeviceAction.DimBy):
                self.actionControlDimmer(action, dev)
                return

            ip = self._command_ip(dev)
            if ip is None:
                return
            if not ip:
                log(f'[{dev.name}] {device_action_words(action.deviceAction)} not sent: '
                    f'no IP address configured', level="ERROR")
                return

            # REPLY_LOST: the reply was lost and _switch_set has already said
            # so in one warning. The command may have arrived, so "failed to
            # send" would contradict it; the state is left alone either way.
            if action.deviceAction == indigo.kDeviceAction.TurnOn:
                asked = time.monotonic()
                sent = self._set_output(dev, ip, True)
                if sent:
                    self._log_activity(f'sent "{dev.name}" on')
                    dev.updateStateOnServer("onOffState", True, clearErrorState=False)
                    note_relay_state(self, dev, True, since=asked)
                elif sent is not REPLY_LOST:
                    log(f'failed to send on to "{dev.name}"', level="ERROR")

            elif action.deviceAction == indigo.kDeviceAction.TurnOff:
                if is_locked(dev):
                    log(f'[{dev.name}] Turn Off blocked - device is locked', level="WARNING")
                    return
                asked = time.monotonic()
                sent = self._set_output(dev, ip, False)
                if sent:
                    self._log_activity(f'sent "{dev.name}" off')
                    dev.updateStateOnServer("onOffState", False, clearErrorState=False)
                    note_relay_state(self, dev, False, since=asked)
                elif sent is not REPLY_LOST:
                    log(f'failed to send off to "{dev.name}"', level="ERROR")

            elif action.deviceAction == indigo.kDeviceAction.Toggle:
                new_state = not dev.onState
                if new_state is False and is_locked(dev):
                    log(f'[{dev.name}] Toggle to Off blocked - device is locked', level="WARNING")
                    return
                asked = time.monotonic()
                sent = self._set_output(dev, ip, new_state)
                if sent:
                    label = "on" if new_state else "off"
                    self._log_activity(f'sent "{dev.name}" toggle -> {label}')
                    dev.updateStateOnServer("onOffState", new_state, clearErrorState=False)
                    note_relay_state(self, dev, new_state, since=asked)
                elif sent is not REPLY_LOST:
                    log(f'failed to toggle "{dev.name}"', level="ERROR")

        except Exception as exc:
            log(f'actionControlDevice exception for "{dev.name}": {exc}', level="ERROR")

    def actionControlDimmer(self, action, dev):
        """Handle brightness actions for shellyDimmer and shellyRGBW devices."""
        try:
            if action.deviceAction == indigo.kDeviceAction.RequestStatus:
                self._poll_device(dev)
                return

            ip = self._command_ip(dev)
            if ip is None:
                return
            if not ip:
                log(f'[{dev.name}] {device_action_words(action.deviceAction)} not sent: '
                    f'no IP address configured', level="ERROR")
                return

            channel_id = self._pref_int(dev.pluginProps, "channel_id", 0)
            locked     = is_locked(dev)
            once       = once_if_offline(dev)
            # v3.12: RGBW devices in rgb/rgbw profile don't answer Light.Set
            component = ("Light" if dev.deviceTypeId != "shellyRGBW"
                         else self._rgbw_set_component(dev, ip))

            if action.deviceAction == indigo.kDeviceAction.TurnOn:
                if self._light_set(ip, channel_id, on=True, component=component, **once):
                    dev.updateStateOnServer("onOffState", True, clearErrorState=False)
                    self._log_activity(f'sent "{dev.name}" on')

            elif action.deviceAction == indigo.kDeviceAction.TurnOff:
                if locked:
                    log(f'[{dev.name}] Turn Off blocked - device is locked', level="WARNING")
                    return
                if self._light_set(ip, channel_id, on=False, component=component, **once):
                    dev.updateStateOnServer("onOffState", False, clearErrorState=False)
                    self._log_activity(f'sent "{dev.name}" off')

            elif action.deviceAction == indigo.kDeviceAction.Toggle:
                new_state = not dev.onState
                if new_state is False and locked:
                    log(f'[{dev.name}] Toggle to Off blocked - device is locked', level="WARNING")
                    return
                if self._light_set(ip, channel_id, on=new_state, component=component, **once):
                    dev.updateStateOnServer("onOffState", new_state, clearErrorState=False)
                    self._log_activity(f'sent "{dev.name}" toggle -> {"on" if new_state else "off"}')

            elif action.deviceAction == indigo.kDeviceAction.SetBrightness:
                level = dimmer_number(action.actionValue)
                if level is None:
                    log(f'[{dev.name}] Set Brightness not sent: no brightness was given',
                        level="WARNING")
                    return
                brightness = max(0, min(100, level))
                if brightness == 0 and locked:
                    log(f'[{dev.name}] Brightness 0 blocked - device is locked', level="WARNING")
                    return
                if self._light_set(ip, channel_id, on=(brightness > 0), brightness=brightness,
                                   component=component, **once):
                    dev.updateStateOnServer("brightnessLevel", brightness, clearErrorState=False)
                    dev.updateStateOnServer("onOffState", brightness > 0, clearErrorState=False)
                    self._log_activity(f'sent "{dev.name}" brightness -> {brightness}%')

            elif action.deviceAction == indigo.kDeviceAction.BrightenBy:
                step    = dimmer_number(action.actionValue)
                current = dimmer_number(dev.states.get("brightnessLevel", 0))
                if step is None or current is None:
                    log(f'[{dev.name}] Brighten By not sent: '
                        + ("no step was given" if step is None
                           else "its brightness is not known"), level="WARNING")
                    return
                brightness = max(0, min(100, current + step))
                if self._light_set(ip, channel_id, on=True, brightness=brightness,
                                   component=component, **once):
                    dev.updateStateOnServer("brightnessLevel", brightness, clearErrorState=False)
                    dev.updateStateOnServer("onOffState", True, clearErrorState=False)
                    self._log_activity(f'sent "{dev.name}" brighten -> {brightness}%')

            elif action.deviceAction == indigo.kDeviceAction.DimBy:
                # Dimming a light that is off would switch it on at a lower
                # level: nothing is sent.
                if not dev.states.get("onOffState", False):
                    self._log_activity(f'"{dev.name}" is off, so Dim By sent nothing')
                    return
                step    = dimmer_number(action.actionValue)
                current = dimmer_number(dev.states.get("brightnessLevel", 100))
                if step is None or current is None:
                    log(f'[{dev.name}] Dim By not sent: '
                        + ("no step was given" if step is None
                           else "its brightness is not known"), level="WARNING")
                    return
                brightness = max(0, min(100, current - step))
                if brightness == 0 and locked:
                    log(f'[{dev.name}] Brightness 0 blocked - device is locked', level="WARNING")
                    return
                if self._light_set(ip, channel_id, on=(brightness > 0), brightness=brightness,
                                   component=component, **once):
                    dev.updateStateOnServer("brightnessLevel", brightness, clearErrorState=False)
                    dev.updateStateOnServer("onOffState", brightness > 0, clearErrorState=False)
                    self._log_activity(f'sent "{dev.name}" dim -> {brightness}%')

        except Exception as exc:
            log(f'actionControlDimmer exception for "{dev.name}": {exc}', level="ERROR")

    # ---------------------------------------------------------------------------
    # Custom actions
    # ---------------------------------------------------------------------------

    def validateActionConfigUi(self, values_dict, type_id, device_id):
        errors = indigo.Dict()
        if type_id == "actionOnForSeconds":
            problem = action_field_error(
                self, values_dict.get("seconds"), on_for_seconds_value,
                "Enter a number of seconds greater than zero, for example 1 or 2.5.")
            if problem:
                errors["seconds"] = problem
        for field, label, low, high, default in ACTION_LEVEL_FIELDS.get(type_id, ()):
            def in_range(raw, low=low, high=high):
                value = action_level_value(raw)
                return value if value is not None and low <= value <= high else None
            problem = action_field_error(
                self, values_dict.get(field, default), in_range,
                f"Enter {label} as a whole number from {low} to {high}.")
            if problem:
                errors[field] = problem
        if errors:
            return (False, values_dict, errors)
        return (True, values_dict)

    def actionOnForSeconds(self, action):
        """Turn relay on for N seconds using Shelly's native toggle_after."""
        try:
            dev = indigo.devices[action.deviceId]
            if not dev.enabled:
                return
            # The Shelly switches the relay off again when the time is up, and
            # that is a switch-off Lock Off exists to stop (as for Turn Off).
            if is_locked(dev):
                log(f'[{dev.name}] Turn On For N Seconds blocked - device is locked, '
                    f'and this action switches it off again', level="WARNING")
                return
            raw     = action.props.get("seconds", 1)
            seconds = on_for_seconds_value(action_field_text(self, raw))
            if seconds is None:
                log(f'[{dev.name}] Turn On For N Seconds not sent: Seconds is '
                    f'{field_shown(self, raw)}, and it must be a number greater than zero',
                    level="ERROR")
                return
            ip      = self._command_ip(dev, f"On for {seconds} seconds")
            chan    = self._pref_int(dev.pluginProps, "channel_id", 0)
            if ip is None:
                return
            if not ip:
                log(f'[{dev.name}] Turn On For N Seconds not sent: no IP address '
                    f'configured', level="ERROR")
                return
            asked = time.monotonic()
            sent = self._switch_set(ip, chan, True, dev.name, toggle_after=seconds,
                                    **once_if_offline(dev))
            if sent:
                self._log_activity(f'[{dev.name}] on for {seconds}s')
                dev.updateStateOnServer("onOffState", True, clearErrorState=False)
                note_relay_state(self, dev, True, since=asked)
            elif sent is not REPLY_LOST:
                log(f'failed to send on for {seconds}s to "{dev.name}"', level="ERROR")
        except Exception as exc:
            log(f'[{action.deviceId}] on_for_seconds failed: {exc}', level="ERROR")

    def actionCoverOpen(self, action):
        self._cover_cmd(action.deviceId, "Cover.Open")

    def actionCoverClose(self, action):
        self._cover_cmd(action.deviceId, "Cover.Close")

    def actionCoverStop(self, action):
        self._cover_cmd(action.deviceId, "Cover.Stop")

    def actionCoverGoToPosition(self, action):
        try:
            dev = indigo.devices[action.deviceId]
            levels, why = action_levels(self, action, "actionCoverGoToPosition")
            if levels is None:
                log(f'[{dev.name}] Go To Position not sent: {why}', level="ERROR")
                return
            pos = levels["position"]
            ip  = self._command_ip(dev, f"Go to position {pos}%")
            if ip is None:
                return
            if not ip:
                log(f'[{dev.name}] Go to position {pos}% not sent: no IP address '
                    f'configured', level="ERROR")
                return
            chan = self._pref_int(dev.pluginProps, "channel_id", 0)
            resp = self._rcommand(f"http://{ip}/rpc/Cover.GoToPosition",
                                  params={"id": chan, "pos": pos}, **once_if_offline(dev))
            resp.raise_for_status()
            dev.updateStateOnServer("targetPosition", pos, clearErrorState=False)
            # Same motor, same reasoning as _cover_cmd above: a blind driven to
            # a position is an action on the house. A blind automated by
            # position alone never calls Cover.Open, so demoting this one would
            # leave no event-log record of it ever moving.
            log(f'[{dev.name}] going to position {pos}%')
        except Exception as exc:
            log(f'[{action.deviceId}] GoToPosition failed: {exc}', level="ERROR")

    def actionCoverSetTilt(self, action):
        """Set venetian blind tilt angle (0=closed slats, 100=open slats)."""
        try:
            dev  = indigo.devices[action.deviceId]
            levels, why = action_levels(self, action, "actionCoverSetTilt")
            if levels is None:
                log(f'[{dev.name}] Set Tilt Angle not sent: {why}', level="ERROR")
                return
            tilt = levels["tilt"]
            ip   = self._command_ip(dev, f"Set tilt {tilt}%")
            if ip is None:
                return
            if not ip:
                log(f'[{dev.name}] Set tilt {tilt}% not sent: no IP address '
                    f'configured', level="ERROR")
                return
            chan = self._pref_int(dev.pluginProps, "channel_id", 0)
            resp = self._rcommand(
                f"http://{ip}/rpc/Cover.GoToPosition",
                params={"id": chan, "slat_pos": tilt}, **once_if_offline(dev)
            )
            resp.raise_for_status()
            dev.updateStateOnServer("tiltTargetPosition", tilt, clearErrorState=False)
            # Slats are driven by the same motor as the blind -- an action on
            # the house, so it keeps its event-log line (see _cover_cmd).
            log(f'[{dev.name}] tilt set to {tilt}%')
        except Exception as exc:
            log(f'[{action.deviceId}] SetTilt failed: {exc}', level="ERROR")

    def actionSetBrightness(self, action):
        try:
            dev        = indigo.devices[action.deviceId]
            levels, why = action_levels(self, action, "actionSetBrightness")
            if levels is None:
                log(f'[{dev.name}] Set Brightness not sent: {why}', level="ERROR")
                return
            brightness = levels["brightness"]
            # Brightness 0 turns the light off, which Lock Off exists to stop.
            if brightness == 0 and is_locked(dev):
                log(f'[{dev.name}] Brightness 0 blocked - device is locked', level="WARNING")
                return
            ip         = self._command_ip(dev, f"Set brightness {brightness}%")
            channel_id = self._pref_int(dev.pluginProps, "channel_id", 0)
            if ip is None:
                return
            if not ip:
                log(f'[{dev.name}] Set brightness {brightness}% not sent: no IP address '
                    f'configured', level="ERROR")
                return
            component = ("Light" if dev.deviceTypeId != "shellyRGBW"
                         else self._rgbw_set_component(dev, ip))
            if self._light_set(ip, channel_id, on=(brightness > 0), brightness=brightness,
                               component=component, **once_if_offline(dev)):
                dev.updateStateOnServer("brightnessLevel", brightness, clearErrorState=False)
                dev.updateStateOnServer("onOffState", brightness > 0, clearErrorState=False)
                self._log_activity(f'[{dev.name}] brightness set to {brightness}%')
        except Exception as exc:
            log(f'[{action.deviceId}] SetBrightness failed: {exc}', level="ERROR")

    def actionSetColor(self, action):
        try:
            dev = indigo.devices[action.deviceId]
            levels, why = action_levels(self, action, "actionSetColor")
            if levels is None:
                log(f'[{dev.name}] Set RGBW Color not sent: {why}', level="ERROR")
                return
            ip  = self._command_ip(dev, "Set colour")
            if ip is None:
                return
            if not ip:
                log(f'[{dev.name}] Set colour not sent: no IP address configured',
                    level="ERROR")
                return
            r, g, b = levels["red"], levels["green"], levels["blue"]
            w, br   = levels["white"], levels["brightness"]
            # v3.12: Gen2+ colour goes through the RGB/RGBW component — the
            # old Light.Set red=/green=/blue= params don't exist on Gen2+.
            prof = self._rgbw_component(dev, ip)
            chan = self._pref_int(dev.pluginProps, "channel_id", 0)
            once = once_if_offline(dev)
            if prof == "rgbw":
                params = {"id": chan, "on": "true",
                          "rgb": qjson([r, g, b]), "white": w,
                          "brightness": br}
                resp = self._rcommand(f"http://{ip}/rpc/RGBW.Set", params=params, **once)
            elif prof == "rgb":
                params = {"id": chan, "on": "true",
                          "rgb": qjson([r, g, b]), "brightness": br}
                resp = self._rcommand(f"http://{ip}/rpc/RGB.Set", params=params, **once)
            else:
                log(f'[{dev.name}] Set Color skipped — device is in "light" '
                    f'profile (independent white channels, no colour component)',
                    level="WARNING")
                return
            resp.raise_for_status()
            dev.updateStateOnServer("onOffState",     True, clearErrorState=False)
            dev.updateStateOnServer("brightnessLevel", br, clearErrorState=False)
            dev.updateStateOnServer("redLevel",        r, clearErrorState=False)
            dev.updateStateOnServer("greenLevel",      g, clearErrorState=False)
            dev.updateStateOnServer("blueLevel",       b, clearErrorState=False)
            dev.updateStateOnServer("whiteLevel",      w, clearErrorState=False)
            dev.updateStateOnServer("colorMode",       "color", clearErrorState=False)
            self._log_activity(f'[{dev.name}] color set R={r} G={g} B={b} W={w} @{br}%')
        except Exception as exc:
            log(f'[{action.deviceId}] SetColor failed: {exc}', level="ERROR")

    def actionSetEffect(self, action):
        """Trigger a built-in light effect on a Shelly RGBW device.

        v3.12: the Gen1-era Light.Set effect= param does not exist on Gen2+
        RPC — the old call silently did nothing. Honest WARNING until a
        Gen2+ effects surface exists to wire up (kept so existing Indigo
        actions don't break with a missing-callback error)."""
        try:
            dev = indigo.devices[action.deviceId]
            log(f'[{dev.name}] Set Effect is not supported on Gen2+ Shelly '
                f'firmware (the Gen1 effect parameter has no RPC equivalent) '
                f'— action skipped', level="WARNING")
        except Exception as exc:
            log(f'[{action.deviceId}] SetEffect failed: {exc}', level="ERROR")

    # ---------------------------------------------------------------------------
    # Polling thread
    # ---------------------------------------------------------------------------

    def runConcurrentThread(self):
        try:
            while True:
              # v3.14: the WHOLE tick body is guarded — a non-StopThread
              # exception outside the per-device loop (e.g. devices.iter
              # hiccup) used to kill polling silently for the rest of the run.
              try:
                self._check_date_change(str(_today()))

                now = time.time()
                self._note_tick(now, time.monotonic())
                self._retry_listener(now)
                self._save_energy_if_dirty(now)

                # Webhook health check every 6 hours
                if (now - self.last_webhook_check) >= 21600:
                    self.last_webhook_check = now
                    threading.Thread(
                        target=self._check_webhook_health, daemon=True
                    ).start()

                # v3.20.0: grouped offline / back-online reporting, and the
                # electricity price on the plugs' LED rings.
                self._flush_presence(now)
                if (now - self._links_checked) >= 60:
                    self._links_checked = now
                    self._manage_links()
                self._apply_link_updates(now)
                self._sync_live_states(now)
                sync_error_states(self)         # backstop: no write when settled
                if (now - self._price_checked) >= 60:
                    self._price_checked = now
                    self._start_price_light()

                # Firmware notification once per day (if enabled)
                if self.firmware_notify and (now - self.last_firmware_check) >= 86400:
                    self.last_firmware_check = now
                    threading.Thread(
                        target=self._firmware_daily_check, daemon=True
                    ).start()

                for dev in indigo.devices.iter("self"):
                    # Whole per-device body guarded: one bad device (config fault,
                    # transient API error in _check_online, etc.) must never escape
                    # to the while-body and kill the entire polling thread.
                    try:
                        if not dev.enabled or not dev.configured:
                            continue
                        # BLU devices are event-driven via gateway webhooks — no polling or
                        # stale-check possible (they sleep between button presses)
                        if dev.deviceTypeId in BLU_TYPES:
                            continue
                        if dev.deviceTypeId in PUSH_ONLY_TYPES:
                            self._check_online(dev, now)
                            continue

                        self._check_online(dev, now)

                        interval = self._pref_int(dev.pluginProps, "poll_interval", 30)
                        if self.fail_count.get(dev.id, 0) >= 3:
                            interval = max(interval, 300)   # offline back-off (v3.13)
                        elif self._link_live_for(dev, now):
                            interval = max(interval, LINK_POLL_INTERVAL)   # v4.0.0 backstop
                        if (now - self.last_polled.get(dev.id, 0)) >= interval:
                            self._poll_device(dev)

                        # Slow self-description sweep. Skipped entirely while a
                        # device is in offline back-off: there is no sense asking
                        # a box that is not answering how strong its signal is.
                        det = self._pref_int(dev.pluginProps, "detail_interval", 300)
                        if det > 0 and self.fail_count.get(dev.id, 0) < 3 \
                           and (now - self.last_detail.get(dev.id, 0)) >= det:
                            self._poll_detail(dev)
                    except Exception as exc:
                        log(f'poll loop error "{getattr(dev, "name", "?")}": {exc}', level="WARNING")
              except self.StopThread:
                raise
              except Exception as exc:
                log(f"poll tick error: {exc}", level="WARNING")

              self._note_tick_done(time.time())
              self.sleep(10)
        except self.StopThread:
            pass

    # ---------------------------------------------------------------------------
    # Menu actions
    # ---------------------------------------------------------------------------

    def menuDiscoverDevices(self, values_dict=None, type_id=""):
        busy = getattr(self, "_discover_busy", None)
        if busy is None:
            busy = self._discover_busy = threading.Lock()
        if not busy.acquire(blocking=False):
            log("Discovery is already running. Wait for it to finish.")
            return True
        subnets = list(self.subnets)

        def _run():
            try:
                threads = []
                for subnet in subnets:
                    if _is_stopping(self):
                        break
                    log(f"Discovery started - scanning {subnet}.1 to {subnet}.254 ...")
                    t = threading.Thread(target=self._discover_thread, args=(subnet,),
                                         daemon=True)
                    t.start()
                    threads.append(t)
                for t in threads:
                    t.join()
            finally:
                busy.release()
        threading.Thread(target=_run, daemon=True).start()
        return True

    def menuCheckFirmware(self, values_dict=None, type_id=""):
        # v3.15: serial network I/O off the menu callback thread
        threading.Thread(target=self._menu_check_firmware_body, daemon=True).start()
        return True

    def _menu_check_firmware_body(self, values_dict=None, type_id=""):
        log("Checking firmware versions ...")
        for dev in self._firmware_candidates():
            ip = dev.pluginProps.get("ip_address", "").strip()
            try:
                target = self._ask_for_update(ip)
                # A Shelly lists versions that are not newer than the one it
                # runs, so its offer alone is not called an update. The
                # running version is read afresh, from the device's own
                # Shelly only: a remembered one may be from before an update
                # made elsewhere.
                running = self._read_running_for_update(ip, dev) if target else None
                newer   = offer_is_newer(target, running) if target else False
                offered = ascii(str(target))[1:-1][:24]
                if newer:
                    msg = f"update available: {target} (it runs {running})"
                elif target and running is None:
                    msg = (f"is offered {offered}, but the version it runs could not be "
                           f"read, so it may not be newer")
                elif newer is None:
                    msg = (f"is offered {offered}, which could not be compared with the "
                           f"version it runs, so it may not be newer")
                else:
                    msg = "up to date"
                log(f'[{dev.name}] ({ip}) firmware {msg}')
            except Exception as exc:
                log(f'[{dev.name}] ({ip}) firmware check failed: {exc}', level="WARNING")
        return True

    def menuResetWebhooks(self, values_dict=None, type_id=""):
        # v3.15: serial network I/O off the menu callback thread
        threading.Thread(target=self._menu_reset_webhooks_body, daemon=True).start()
        return True

    def _menu_reset_webhooks_body(self):
        if getattr(self, "_listener_down", False):
            why = getattr(self, "_listener_why", "") or f"port {self.webhook_port} could not be opened"
            log(f"Webhooks not reconfigured: the webhook listener is not running, because "
                f"{why}. The plugin keeps trying the port and "
                f"sets the webhooks up once it starts.", level="WARNING")
            return True
        log("Reconfiguring webhooks on all devices ...")
        # v3.14: _configure_webhooks returns True when it actually ran —
        # the old `is not None` test counted a bare None return as 0 devices.
        count = sum(1 for dev in indigo.devices.iter("self")
                    if dev.enabled and dev.configured
                    and self._configure_webhooks(dev))
        log(f"Webhook reconfiguration complete ({count} device(s))")
        return True

    def menuAcceptReplaced(self, values_dict=None, type_id=""):
        # v4.3.0: network I/O off the menu callback thread
        threading.Thread(target=self._menu_accept_replaced_body, daemon=True).start()
        return True

    def _menu_accept_replaced_body(self):
        """Adopt the MAC now answering for each device flagged as the wrong
        device -- for a Shelly swapped for a new one at the same address.

        The only way out of that state used to be deleting the device, because
        the message pointed at a MAC field the dialog does not have. Each
        acceptance is checked first: the new box must still be the one
        answering, and the old one must not be on the network somewhere else
        (then the device has moved, which the plugin follows by itself)."""
        accepted, moved, unconfirmed, held = [], [], [], []
        for dev_id, found in list(self._identity_bad.items()):
            try:
                dev = indigo.devices[dev_id]
            except KeyError:
                self._identity_bad.pop(dev_id, None)
                self._identity_bad_ip.pop(dev_id, None)
                continue
            found = normalise_mac(found)
            ip    = dev.pluginProps.get("ip_address", "").strip()
            if not found or normalise_mac(self._read_device_mac(ip)) != found:
                unconfirmed.append(dev.name)
                continue
            holder = self._mac_held_elsewhere(dev, found)
            if holder:
                # Another device here already is that Shelly: two Shellys that
                # swapped addresses must not each take the other's.
                held.append((dev.name, holder))
                continue
            old = normalise_mac(dev.pluginProps.get("mac_address", ""))
            if old and self._old_shelly_still_seen(old, ip):
                moved.append(dev.name)
                continue
            self._update_props(dev, {"mac_address": found})
            self._identity_cleared(dev)
            self._forget_link_status(dev.id)       # the old Shelly's, never the new one's
            self._restart_energy_count(dev)
            self._mac_verified[dev.id] = time.time()
            self.last_polled[dev.id]   = 0
            threading.Thread(target=self._configure_webhooks,
                             args=(indigo.devices[dev.id],), daemon=True).start()
            accepted.append(f"{dev.name} (now {found})")
        if accepted:
            log("Accepted the replaced Shelly for " + join_names(accepted) + ".")
        if moved:
            log(f"Not accepted for {join_names(moved)}: the original Shelly is still "
                f"on the network at another address, so the device has moved "
                f"rather than been replaced. The plugin will follow it by itself.",
                level="WARNING")
        if unconfirmed:
            log(f"Not accepted for {join_names(unconfirmed)}: the new Shelly did not "
                f"answer just now. Make sure it is powered and try again.",
                level="WARNING")
        for name, holder in held:
            log(f"Not accepted for {name}: the Shelly at its address is the one "
                f"{holder} already has, so the two have probably swapped addresses. "
                f"Check the address of each.", level="WARNING")
        if not (accepted or moved or unconfirmed or held):
            log("No device is waiting for a replaced Shelly to be accepted.")
        return True

    def _old_shelly_still_seen(self, old_mac, ip):
        """True when the replaced Shelly is known to be on the network at
        another address, so the device has moved rather than been replaced.

        An mDNS entry at the device's own address proves nothing (the new
        Shelly has just answered there). A recent entry is trusted. An entry
        older than MDNS_TRUST_SECS is believed only when the old MAC answers
        at that address now: the map is never aged, and a stale entry used
        to refuse a genuine swap until the plugin was restarted. Entries are
        never deleted here, so a healthy plug that is off at the wall keeps
        its place in the map."""
        with self._mdns_lock:
            entry = self._mdns_map.get(normalise_mac(old_mac))
        if not entry:
            self._mdns_refresh()
            return False
        addr, _first, last = entry
        if not addr or addr == ip:
            return False
        if (time.time() - last) < MDNS_TRUST_SECS:
            return True
        return normalise_mac(self._read_device_mac(addr)) == normalise_mac(old_mac)

    def _restart_energy_count(self, dev):
        """A replacement Shelly's energy counter starts from its own total, not
        the old one's. Drop this device's day and month baselines (and any
        pending or undo record, and what a counter reset carried over) so the
        next reading becomes the new baseline:
        today's and this month's figures then count from the swap, instead of
        jumping by the difference between the two counters or going through
        the two-strike counter-reset warnings. History rows are kept."""
        key = str(dev.id)
        with self._energy_lock:
            entry = self.energy_data.get(key)
            if not isinstance(entry, dict):
                return False
            for field in ("day_baseline_wh", "month_baseline_wh",
                          "pending_reset_wh", "reset_undo") + ENERGY_CARRY_KEYS:
                entry.pop(field, None)
        self._save_energy_data()
        self._log_activity(f'"{dev.name}": energy counted afresh from the replacement Shelly')
        return True

    def menuDeviceHealthSummary(self, values_dict=None, type_id=""):
        # v3.15: serial network I/O off the menu callback thread
        threading.Thread(target=self._menu_health_summary_body, daemon=True).start()
        return True

    def _menu_health_summary_body(self, values_dict=None, type_id=""):
        """Log a formatted table showing status of every managed device.

        Finding 163: Lock (Lock Off ticked) and Hold (Hold Firmware ticked)
        columns, and no request to a device already marked offline: its
        firmware column says so. An online device's firmware comes from the
        version the plugin already holds where that is recent, and is asked
        for only when it is not."""
        bar = "-" * 118
        log(bar)
        log(
            f"{'Device':<30} {'IP':<18} {'Type':<18} {'Online':<8} {'Live':<5} "
            f"{'Lock':<5} {'Hold':<5} {'Firmware':<12} {'Last Seen'}"
        )
        log(bar)
        now    = time.time()
        seen_n = 0
        known  = getattr(self, "_fw_running", None) or {}
        for dev in sorted(indigo.devices.iter("self"), key=lambda d: d.name):
            if not dev.enabled:
                continue
            ip      = dev.pluginProps.get("ip_address", "").strip()
            online  = dev.states.get("deviceOnline", True)
            last    = self.last_seen.get(dev.id, 0)
            elapsed = int(now - last) if last else -1
            if elapsed < 0:
                age = "never"
            elif elapsed < 60:
                age = f"{elapsed}s ago"
            elif elapsed < 3600:
                age = f"{elapsed // 60}m ago"
            else:
                age = f"{elapsed // 3600}h ago"

            fw  = "?"
            hit = known.get(ip) if ip else None
            if not ip:
                pass
            elif not online:
                fw = "offline"           # not asked again: it was not answering
            elif (hit and 0 <= now - hit[0] < self.FIRMWARE_VERSION_AGE
                  and isinstance(hit[1], str) and hit[1]):
                fw = hit[1]
            else:
                try:
                    r = self._rget(f"http://{ip}/rpc/Shelly.GetDeviceInfo", timeout=2)
                    if r.status_code == 200:
                        fw = r.json().get("ver", "?")
                except Exception:
                    fw = "unreachable"

            status = "Yes" if online else "OFFLINE"
            # v4.5.0: Indigo's own connection to the Shelly, from the link
            # itself; "-" for a type that never holds one.
            if dev.deviceTypeId not in LINK_COMPONENTS:
                live = "-"
            else:
                live = "Yes" if self._live_wanted(dev, now) else "No"
            lock = ("Yes" if is_locked(dev) else "No") if dev.deviceTypeId == "shellyRelay" else "-"
            if dev.deviceTypeId in GATEWAY_CHILD_TYPES or dev.deviceTypeId in PUSH_ONLY_TYPES:
                hold = "-"
            else:
                hold = "Yes" if as_bool(dev.pluginProps.get("hold_firmware"), False) else "No"
            log(
                f"{dev.name:<30} {ip:<18} {dev.deviceTypeId:<18} {status:<8} {live:<5} "
                f"{lock:<5} {hold:<5} {fw:<12} {age}"
            )
            seen_n += 1

        log(bar)
        log(f"Total: {seen_n} device(s)")
        return True

    def menuShowMdns(self, values_dict=None, type_id=""):
        """List every Shelly seen over mDNS and the Indigo device it matches."""
        with self._mdns_lock:
            seen = dict(self._mdns_map)
        if not self._zc:
            log("mDNS browser is not running - address self-healing is unavailable.",
                level="WARNING")
        if not seen:
            log("No Shelly advertisements seen yet. Gen2+ devices advertise on "
                "_shelly._tcp and Gen1 on _http._tcp - both are browsed.")
            self._mdns_refresh()
            return
        by_mac = {}
        for dev in indigo.devices.iter("self"):
            mac = normalise_mac(dev.pluginProps.get("mac_address", ""))
            if mac:
                by_mac.setdefault(mac, dev)
        log(f"mDNS: {len(seen)} Shelly device(s) advertising")
        for mac in sorted(seen):
            ip, _first, last = seen[mac]
            dev  = by_mac.get(mac)
            age  = int(time.time() - last)
            if dev is None:
                note = "no Indigo device"
            elif dev.pluginProps.get("ip_address", "").strip() != ip:
                note = f'{dev.name} - STORED ADDRESS {dev.pluginProps.get("ip_address", "")} IS STALE'
            else:
                note = dev.name
            log(f"  {mac}  {ip:<15}  seen {age}s ago  -  {note}")

    def menuExportEnergyHistory(self, values_dict=None, type_id=""):
        """Write 30-day rolling energy history to CSV in ~/Documents/Indigo/ShellyDirect/"""
        try:
            out_dir = os.path.expanduser("~/Documents/Indigo/ShellyDirect")
            os.makedirs(out_dir, exist_ok=True)
            filename  = f"energy_history_{date.today()}.csv"
            filepath  = os.path.join(out_dir, filename)
            row_count = 0
            skipped   = 0

            with open(filepath, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["Date", "Device", "kWh"])

                with self._energy_lock:
                    energy_snapshot = {k: dict(v) for k, v in self.energy_data.items()}
                energy_snapshot.pop("__meta__", None)
                for dev_id_str, entry in energy_snapshot.items():
                    try:
                        dev  = indigo.devices[int(dev_id_str)]
                        name = dev.name
                    except KeyError:
                        name = f"Device {dev_id_str}"

                    # v4.7.7: a history that is not a list (a damaged file)
                    # gives no rows; the other devices still export.
                    history = entry.get("history")
                    if not isinstance(history, list):
                        continue
                    for record in history:
                        # v4.7.8: one row that is not a table, or whose kWh
                        # is not a readable number, is left out; it used to
                        # stop the whole export for every device.
                        kwh = (stored_energy_number(record.get("kwh"))
                               if isinstance(record, dict) else None)
                        if kwh is None:
                            skipped += 1
                            continue
                        writer.writerow([
                            str(record.get("date", "") or ""),
                            name,
                            round(kwh, 4),
                        ])
                        row_count += 1

            log(f"Energy history exported: {filepath} ({row_count} rows)")
            if skipped:
                log(f"Energy history export: {count_words(skipped, 'row')} could not "
                    f"be read and {'was' if skipped == 1 else 'were'} left out "
                    f"(a damaged energy file).", level="WARNING")
        except Exception as exc:
            log(f"Energy history export failed: {exc}", level="ERROR")
        return True

    # ---------------------------------------------------------------------------
    # Webhook HTTP server
    # URL: http://<indigo_ip>:8178/shellyEvent?devId=<id>&type=<t>&...
    # ---------------------------------------------------------------------------

    @staticmethod
    def _qp(params, key, default=""):
        """First value of a parse_qs query param."""
        return params.get(key, [default])[0]

    @staticmethod
    def _qp_int(params, key, default=0):
        """Guarded int from a query param."""
        try:
            return int(Plugin._qp(params, key, str(default)))
        except (ValueError, TypeError):
            return default

    @staticmethod
    def _qp_float(params, key):
        """Guarded float from a query param (v3.13): blank values and
        unsubstituted '{tC}' / '${ev.x}' placeholder tokens return None so ONE
        bad field skips that field, not the whole request (an unguarded
        float() used to 500 the request and discard its other values)."""
        raw = Plugin._qp(params, key)
        if not raw or raw[0] in "{$":
            return None
        try:
            value = float(raw)
        except (ValueError, TypeError):
            return None
        # "nan" and "inf" parse, but are not readings: refused like any other
        # bad value, so nothing non-finite reaches a state.
        return value if math.isfinite(value) else None

    def _apply_webhook_event(self, target, params):
        """Apply a parsed /shellyEvent query to the target device's states.

        Extracted from the HTTP handler closure (v3.13) so the push path — the
        subject of three of the last four release fixes — is unit-testable.
        """
        ev_type  = self._qp(params, "type", "switch").lower()
        state    = self._qp(params, "state").lower()
        input_id = self._qp_int(params, "input", 0)
        dev_id   = target.id

        if ev_type == "switch" and state in ("on", "off"):
            # v3.20.0: remember that it MOVED, so the next poll -- queued now
            # -- can say who moved it. The poll cannot tell by itself, because
            # this write has already brought the state up to date.
            # The poll is queued for EVERY relay (it used to be deferred for
            # one without power metering): it is where source and tag are read.
            if bool(target.states.get("onOffState")) != (state == "on"):
                self._switch_changed[dev_id] = True
            self.last_polled[dev_id] = 0
            target.updateStateOnServer("onOffState", state == "on")
            self.logger.debug(f'[webhook] "{target.name}" switch -> {state} - poll queued')

        elif ev_type == "button":
            press = self._qp(params, "event", "single")
            inp   = self._qp_int(params, "input_id", 0)
            self._log_activity(f'[webhook] "{target.name}" input{inp} {press}_press')
            self._fire_trigger("inputButtonPress", dev_id, {
                "input_id":   str(inp),
                "press_type": press,
            })

        elif ev_type == "input" and state in ("on", "off"):
            # v3.13: the Uni declares input0/input1 custom states. v4.3.0: the
            # i4's first input is its native onOffState (SupportsOnState, see
            # SENSOR_NATIVE_KIND) -- it was written to a sensorValue the device
            # did not have.
            if target.deviceTypeId == "shellyUni":
                key = f"input{input_id}"
            else:
                key = "onOffState" if input_id == 0 else f"input{input_id}"
            target.updateStateOnServer(key, state == "on")
            self._log_activity(f'[webhook] "{target.name}" input{input_id} -> {state}')

        elif ev_type == "bthome":
            self.last_polled[dev_id] = 0   # a BLU sensor reading changed
            self.logger.debug(f'[webhook] "{target.name}" BLU reading changed - poll queued')

        elif ev_type == "cover_change":
            self.last_polled[dev_id] = 0   # trigger immediate poll
            self.logger.debug(f'[webhook] "{target.name}" cover change - poll queued')

        elif ev_type == "light" and state in ("on", "off"):
            target.updateStateOnServer("onOffState", state == "on")
            # v3.14: force a prompt poll — brightness isn't in the webhook, and
            # stamping last_polled here left it stale for a full interval.
            self.last_polled[dev_id] = 0
            self.logger.debug(f'[webhook] "{target.name}" light -> {state} - poll queued')

        elif ev_type == "ht":
            temp = self._qp_float(params, "tC")
            hum  = self._qp_float(params, "humidity")
            bat  = self._qp_float(params, "battery")
            kv, mirror = [], {}
            if temp is not None:
                kv.append({"key": "sensorValue", "value": temp,
                           "uiValue": f"{temp:.1f} C"})
                # v3.14: also the declared temperature state. v4.3.0: the
                # sensorValue now exists too (SupportsSensorValue).
                kv.append({"key": "temperature", "value": temp,
                           "uiValue": f"{temp:.1f} C"})
                mirror["temp_c"] = f"{temp:.1f}"
            if hum is not None:
                kv.append({"key": "humidity", "value": hum,
                           "uiValue": f"{hum:.1f} %"})
                mirror["humidity"] = f"{hum:.1f}"
            bat = battery_percent(bat)
            if bat is not None:
                kv.append({"key": "batteryPct", "value": bat,
                           "uiValue": f"{bat}%"})
                mirror["battery"] = str(bat)
            if kv:
                target.updateStatesOnServer(kv)
                self._mirror_states(target, mirror)
            self._log_activity(
                f'[webhook] "{target.name}" HT: temp={temp}C  hum={hum}%  bat={bat}%')

        elif ev_type == "smoke":
            alarm = self._qp(params, "alarm", "false").lower() == "true"
            bat   = self._qp_float(params, "battery")
            # v4.3.0: the alarm is the native onOffState (SupportsOnState).
            kv    = [{"key": "onOffState", "value": alarm}]
            bat   = battery_percent(bat)
            if bat is not None:
                kv.append({"key": "batteryPct", "value": bat,
                           "uiValue": f"{bat}%"})
            target.updateStatesOnServer(kv)
            self._mirror_states(target, {"alarm": str(alarm)})
            line = f'[webhook] "{target.name}" smoke: alarm={alarm}  bat={bat}%'
            if alarm:
                self.logger.info(line)
            else:
                self._log_activity(line)

        elif ev_type == "flood":
            flood = self._qp(params, "flood", "false").lower() == "true"
            bat   = self._qp_float(params, "battery")
            # v4.3.0: the alarm is the native onOffState (SupportsOnState). The
            # temperature went: no Gen 2+ flood sensor has a thermometer.
            kv    = [{"key": "onOffState", "value": flood}]
            bat   = battery_percent(bat)
            if bat is not None:
                kv.append({"key": "batteryPct", "value": bat,
                           "uiValue": f"{bat}%"})
            target.updateStatesOnServer(kv)
            self._mirror_states(target, {"flood": str(flood)})
            line = f'[webhook] "{target.name}" flood: flood={flood}  bat={bat}%'
            if flood:
                self.logger.info(line)
            else:
                self._log_activity(line)

    def _repair_stale_webhook(self, shelly_ip, stale_dev_id, blu=False):
        """Rate-limited auto-repair for a webhook carrying a stale devId
        (v3.13): a chatty device used to spawn one repair THREAD PER REQUEST.
        One repair per source IP per 60s; repairs run in a worker thread.

        v3.19.0: the BLU listener shares this path (its own copy had no rate
        limit, and its repair only ever created hooks, so the stale one kept
        firing and every press logged another "auto-reconfiguring"). The
        configure it starts now REMOVES hooks that no longer belong, so the
        repair actually repairs.
        """
        now = time.time()
        last = self._webhook_repairs.get(shelly_ip, 0)
        if (now - last) < 60:
            return
        self._webhook_repairs[shelly_ip] = now
        current_dev = None
        for dev in indigo.devices.iter(PLUGIN_ID):
            # A BLU device stores its GATEWAY's ip_address, so a gateway and the
            # BLU devices it relays share one IP. Matching on the address alone
            # takes whichever comes first and can reconfigure a BLU child's
            # webhooks as though it were the gateway. The other two selections
            # on ip_address in this file already split on BLU_TYPES; this one
            # did not (20-09-2026). v3.19.0: a BLU repair wants a BLU child.
            if blu and dev.deviceTypeId not in BLU_TYPES:
                continue
            if not blu and dev.deviceTypeId in GATEWAY_CHILD_TYPES:
                continue
            if dev.pluginProps.get("ip_address", "").strip() == shelly_ip:
                current_dev = dev
                break
        if current_dev:
            self.logger.info(
                f"[webhook] Stale devId {stale_dev_id} from {shelly_ip} — "
                f"auto-reconfiguring webhooks for \"{current_dev.name}\"")
            threading.Thread(target=self._configure_webhooks,
                             args=(current_dev,), daemon=True).start()
        elif self._mdns_mac_at(shelly_ip):
            # No device of ours lives there any more, so nothing would ever
            # reconfigure it. The dead hooks are removed directly, but only
            # once the MAC read at the sender is the one mDNS announced there.
            threading.Thread(target=self._clean_unknown_sender, daemon=True,
                             args=(shelly_ip, stale_dev_id)).start()
        else:
            # Neither stored nor announced: not known to be a Shelly at all.
            # Nothing is asked of it (the listener answers 404).
            self.logger.debug(f"[webhook] devId {stale_dev_id} from {shelly_ip}, an "
                              f"address no device has and mDNS does not announce - ignored")

    def _mdns_mac_at(self, ip):
        """The MAC mDNS currently announces at this address, or ""."""
        if not ip:
            return ""
        lock = getattr(self, "_mdns_lock", None)
        if lock is None:
            return ""
        with lock:
            for mac, entry in self._mdns_map.items():
                if entry and entry[0] == ip:
                    return mac
        return ""

    def _clean_unknown_sender(self, ip, stale_dev_id):
        """Remove the hooks for a device that no longer exists from a Shelly no
        device here lives on. Runs on a worker. Nothing is deleted unless the
        MAC read at the address (without credentials) is the one mDNS
        announces there."""
        if _is_stopping(self):
            return
        announced = self._mdns_mac_at(ip)
        found     = self._sender_mac(ip)
        if not found or found != announced:
            self.logger.debug(f"[webhook] {ip}: MAC {found or 'not read'} is not the "
                              f"announced {announced or 'none'}; its hooks are left alone")
            return
        log(f"[webhook] Device {stale_dev_id} not found (source IP: "
            f"{ip}) - removing its webhooks from that Shelly", level="WARNING")
        self._remove_hooks_for(ip, stale_dev_id)

    @staticmethod
    def _webhook_target_active(target):
        """True when a webhook's device should act on it: enabled and configured."""
        return bool(getattr(target, "enabled", True)) and bool(getattr(target, "configured", True))

    def _webhook_source_ok(self, target, src_ip):
        """True when a webhook naming `target` really came from its Shelly.

        The sender must be the device's stored address -- or, while the
        stored address has not caught up with a move yet, an address at which
        the device's own MAC has been read (by _check_foreign_sender, without
        credentials, off the listener's thread). An mDNS announcement alone is
        not believed: anything on the network can announce any MAC.
        """
        if not getattr(self, "webhook_source_check", True):
            return True
        stored = target.pluginProps.get("ip_address", "").strip()
        if not stored or stored == src_ip:
            return True
        mac = normalise_mac(target.pluginProps.get("mac_address", ""))
        return bool(mac) and self._sender_mac_cached(src_ip) == mac

    def _refuse_foreign_webhook(self, target, src_ip):
        """A webhook for a device arrived from an address it does not have.

        Nothing is written. Who the sender is gets settled on a worker
        (_check_foreign_sender), at most once a minute for each device and
        sender: its stray hooks are removed only when another Shelly's MAC is
        read there.
        """
        now = time.time()
        rkey = f"foreign:{src_ip}:{target.id}"
        if (now - self._webhook_repairs.get(rkey, 0)) < 60:
            return
        self._webhook_repairs[rkey] = now
        threading.Thread(target=self._check_foreign_sender, daemon=True,
                         args=(target, src_ip)).start()

    def _check_foreign_sender(self, target, src_ip):
        """Read the MAC at the sender of a refused webhook (no credentials) and
        act on it. The device's own MAC: it is the device at another address,
        nothing is removed, and its next events are accepted. Another Shelly's
        MAC: the stray hooks naming the device are removed from it, and that is
        reported once per device and sender. No MAC read: nothing happens."""
        if _is_stopping(self):
            return
        asked = time.time()
        found = self._sender_mac(src_ip)
        mine  = normalise_mac(target.pluginProps.get("mac_address", ""))
        if not found:
            self.logger.debug(f'[webhook] "{target.name}": no MAC read at {src_ip}, '
                              f'so nothing is removed there')
            return
        if found == mine:
            # The device's own MAC, sending from an address it is not stored
            # at (AUDIT-P6a N4): move it there, every channel of it together,
            # the way Discover does, unless it still answers where it is
            # (AUDIT-P8 N1). A MAC kept from before this check is read again.
            self._follow_sender(target, src_ip, mine, since=asked)
            return
        if not mine and not self._mac_stored_elsewhere(found, target):
            self.logger.debug(f'[webhook] "{target.name}" has no MAC stored and {found} '
                              f'at {src_ip} is no other device here; nothing removed')
            return
        key = (target.id, src_ip)
        if key in self._foreign_warned:
            self._remove_hooks_for(src_ip, target.id)
            return
        self._foreign_warned.add(key)
        # Said once, after the attempt, with what it did (AUDIT-P6a N7): a
        # removal can fail quietly, so the line never promises one.
        removed = self._remove_hooks_for(src_ip, target.id, say=False)
        stored  = target.pluginProps.get("ip_address", "").strip() or "no address"
        outcome = (f"That Shelly carried {count_words(removed, 'webhook')} left over from "
                   f"an earlier address, now removed." if removed else
                   "That Shelly carries a webhook left over from an earlier address, which "
                   "could not be removed now. It is tried again if that Shelly sends another.")
        log(f'[webhook] Ignored an event from {src_ip} for "{target.name}", which '
            f'is at {stored}. {outcome}', level="WARNING")

    def _follow_sender(self, target, src_ip, mac, since=None):
        """The device's own MAC was read at `src_ip`, a sender address it is
        not stored at: store that address on every channel of the Shelly
        (AUDIT-P6a N4), unless another device with a different MAC already
        holds it or the plugin is stopping. Said once. The address change
        restarts each device, and the restart points its webhooks.

        Anything on the network can answer with a Shelly's MAC, so the MAC
        at the sender alone moves nothing (AUDIT-P8 N1). It must be a read
        made for this move, not one kept from earlier (N4), and the device's
        stored address is read too, without the sign-in: only when the
        device's own MAC is read there is the address left alone, said once
        at debug. No answer, another Shelly's MAC, or an answer with no MAC
        (something else holds the old address now: a Shelly always gives its
        MAC) means the device is not there, and it is moved. Nothing here
        sends the sign-in to the sender.
        While the channels are moved, a webhook pass on the Shelly counts
        them as at the new address already, so no channel's restart removes
        another's hooks there (N4)."""
        if _is_stopping(self) or not mac or not src_ip:
            return
        if since is None:
            since = time.time()
        for other in indigo.devices.iter("self"):
            if other.deviceTypeId in GATEWAY_CHILD_TYPES:
                continue
            if (other.pluginProps.get("ip_address", "").strip() == src_ip
                    and normalise_mac(other.pluginProps.get("mac_address", "")) != mac):
                self.logger.debug(f'[webhook] "{target.name}" sends from {src_ip}, which '
                                  f'"{other.name}" holds; address left alone')
                return
        if self._sender_mac(src_ip, since=since) != mac:
            self.logger.debug(f'[webhook] "{target.name}": {src_ip} no longer answers '
                              f'with its MAC {mac}; address left alone')
            return
        old = target.pluginProps.get("ip_address", "").strip()
        if old and old != src_ip:
            at_old = self._read_device_mac(old, creds=False)
            if _is_stopping(self):
                return
            if normalise_mac(at_old) == mac:
                # Kept on purpose, and the sender's webhooks are still taken.
                # A Shelly on Ethernet and Wi-Fi answers with its own MAC at
                # both, and the MAC cannot tell that from an imitator, which
                # could switch an unprotected Shelly outright anyway.
                kept = getattr(self, "_follow_kept", None)
                if kept is None:
                    kept = self._follow_kept = set()
                key = (target.id, src_ip, old)
                if key not in kept:
                    kept.add(key)
                    self.logger.debug(f'[webhook] "{target.name}" sends from {src_ip} but '
                                      f'{old} still answers there with its own MAC; '
                                      f'address left alone')
                return
        sibs = [s for s in self._devices_with_mac(mac, target)
                if s.pluginProps.get("ip_address", "").strip() != src_ip]
        moving = getattr(self, "_moving_to", None)
        if moving is None:
            moving = self._moving_to = {}
        for sib in sibs:
            moving[sib.id] = src_ip
        moved = []
        try:
            for sib in sibs:
                if _is_stopping(self):
                    return
                if self._update_props(sib, {"ip_address": src_ip}):
                    self._identity_cleared(sib)
                    self._mac_verified[sib.id] = time.time()
                    moved.append(sib.name)
        finally:
            for sib in sibs:
                moving.pop(sib.id, None)
        if moved:
            kept = getattr(self, "_follow_kept", None)
            if kept:
                ids = {s.id for s in sibs}
                kept.difference_update({k for k in kept if k[0] in ids})
            log(f"[webhook] {join_names(moved)} now {'sends' if len(moved) == 1 else 'send'} "
                f"from {src_ip}, which answers with {'its' if len(moved) == 1 else 'their'} "
                f"own MAC {mac}, so the address is updated from {old or 'none'}.")

    def _mac_stored_elsewhere(self, mac, dev):
        """True when another device of this plugin has this MAC stored."""
        mac = normalise_mac(mac)
        if not mac:
            return False
        for other in indigo.devices.iter("self"):
            if other.id != dev.id and normalise_mac(
                    other.pluginProps.get("mac_address", "")) == mac:
                return True
        return False

    def _remove_hooks_for(self, ip, dev_id, say=True):
        """Delete every plugin webhook on the Shelly at `ip` that names dev_id.
        Only called once the MAC at `ip` has been read and found to be another
        Shelly's (or the one mDNS announces there, for a deleted device).
        Returns how many were removed; `say` False leaves the line to the
        caller."""
        removed = 0
        try:
            if _is_stopping(self):
                return 0
            resp = self._rget(f"http://{ip}/rpc/Webhook.List")
            resp.raise_for_status()
            for hook in (resp.json() or {}).get("hooks", []):
                urls = hook.get("urls", [])
                if urls and all(is_plugin_hook_url(u) and hook_dev_id(u) == dev_id
                                for u in urls):
                    if _is_stopping(self):
                        break
                    if self._delete_hook(ip, hook.get("id"), f"device {dev_id}"):
                        removed += 1
            if removed and say:
                log(f"[webhook] Removed {removed} stray webhook(s) for device "
                    f"{dev_id} from the Shelly at {ip}")
        except Exception as exc:
            self.logger.debug(f"[webhook] could not clean {ip} of device {dev_id}: {exc}")
        return removed

    def _delete_hook(self, ip, hook_id, who):
        """Ask the Shelly at `ip` to delete one webhook. True only when it
        confirmed: HTTP 200 and a JSON reply that carries no error code. A
        refusal is warned about once for each Shelly and hook (it is tried
        again at the next configure), then it is a debug line. A transport
        failure raises, as before, for the caller to report."""
        resp = self._rget(f"http://{ip}/rpc/Webhook.Delete", params={"id": hook_id})
        try:
            body, parsed = resp.json(), True
        except Exception:
            body, parsed = None, False
        refused_code = isinstance(body, dict) and "code" in body
        if resp.status_code == 200 and parsed and not refused_code:
            # A refusal said before is forgotten, so a later one is said again.
            refused = getattr(self, "_delete_refused", None)
            if refused is not None:
                refused.discard((ip, hook_id))
            return True
        detail = (str(body.get("message") or body.get("code")) if isinstance(body, dict)
                  else f"HTTP {resp.status_code}")
        refused = getattr(self, "_delete_refused", None)
        if refused is None:
            refused = self._delete_refused = set()
        if (ip, hook_id) not in refused:
            refused.add((ip, hook_id))
            log(f'[{who}] The Shelly at {ip} did not remove webhook id={hook_id} '
                f'({detail}). It is tried again at the next check.', level="WARNING")
        else:
            self.logger.debug(f'[{who}] webhook id={hook_id} at {ip} still not removed '
                              f'({detail})')
        return False

    def _push_blocked(self, target):
        """True when a webhook for this device must be dropped: a different
        Shelly is known to answer at its address (for a Bluetooth device, at
        its gateway's)."""
        rec = self._identity_record_for(target)
        return rec is not None and self._identity_flagged(rec)

    def _listener_fault(self, kind, text):
        """A request the listener could not use: one WARNING per kind an hour,
        debug lines in between. Never an Error per request and never a
        traceback: anything on the network can send rubbish to the port."""
        warned = getattr(self, "_listener_warned", None)
        if warned is None:
            warned = self._listener_warned = {}
        now = time.time()
        if (now - warned.get(kind, 0.0)) >= LISTENER_WARN_SECS:
            warned[kind] = now
            log(f"{text} (said at most once an hour)", level="WARNING")
        else:
            self.logger.debug(text)

    def _start_webhook_server(self, host=""):
        """Start the listener on every interface (host "" ), or on the one
        address given (the tests bind 127.0.0.1)."""
        plugin = self

        class WebhookHandler(http.server.BaseHTTPRequestHandler):
            # Applied to each connection's socket by StreamRequestHandler: a
            # client that goes quiet is dropped after this long (finding 49).
            timeout = LISTENER_TIMEOUT_SECS

            def setup(self):
                # Each request also has LISTENER_REQUEST_SECS in all (AUDIT-P6b
                # N7): every read goes through DeadlineReader. The stock reader
                # is closed first so the socket is not held open by it.
                super().setup()
                self.rfile.close()
                self.rfile = io.BufferedReader(DeadlineReader(
                    self.connection, time.monotonic() + LISTENER_REQUEST_SECS,
                    LISTENER_TIMEOUT_SECS))

            def do_GET(self):
                try:
                    if _is_stopping(plugin):       # v4.3.5: no indigo.* once stopping
                        self.send_response(503); self.end_headers(); return
                    parsed   = urllib.parse.urlparse(self.path)
                    params   = urllib.parse.parse_qs(parsed.query)
                    dev_id   = Plugin._qp_int(params, "devId", 0)

                    if not dev_id:
                        self.send_response(400); self.end_headers(); return

                    src = self.client_address[0]
                    try:
                        target = indigo.devices[dev_id]
                    except KeyError:
                        target = None
                    if (target is None or target.pluginId != PLUGIN_ID
                            or target.deviceTypeId in BLU_TYPES):
                        # Stale webhook — old devId from before devices were
                        # deleted/recreated. Rate-limited auto-repair (v3.13).
                        plugin._repair_stale_webhook(src, dev_id)
                        self.send_response(404); self.end_headers(); return

                    # v4.3.4: a disabled or unconfigured device takes no
                    # events -- no state writes, no button triggers. Answer
                    # 200 so the Shelly is content and nothing tries to
                    # "repair" a hook that is not stale.
                    if not Plugin._webhook_target_active(target):
                        self.send_response(200); self.end_headers(); self.wfile.write(b"OK")
                        return

                    # A device flagged as having a different Shelly at its
                    # address takes no events: answer, write nothing, and
                    # remove nothing from the sender. The configure path puts
                    # its hooks right once the device is found again.
                    if plugin._push_blocked(target):
                        plugin.logger.debug(f'[webhook] "{target.name}": event dropped, a '
                                            f'different Shelly answers at its address')
                        self.send_response(200); self.end_headers(); self.wfile.write(b"OK")
                        return

                    # v3.19.0: the sender must be the device it names. Until
                    # now anything that reached the listener was believed, so a
                    # plug carrying another device's old hook wrote its own
                    # on/off, and "online", into that device.
                    if not plugin._webhook_source_ok(target, src):
                        plugin._refuse_foreign_webhook(target, src)
                        self.send_response(409); self.end_headers(); return

                    # v4.0.0: while the live link to this Shelly is up it has
                    # already delivered this change (and fired any button
                    # trigger); acting on the webhook too would do it twice.
                    ev = Plugin._qp(params, "type", "").lower()
                    if ev in ("switch", "button", "input") and plugin._link_live_for(target):
                        self.send_response(200); self.end_headers(); self.wfile.write(b"OK")
                        return

                    plugin.last_seen[dev_id] = time.time()
                    if not target.states.get("deviceOnline", True):
                        target.updateStateOnServer("deviceOnline", True,
                                                   clearErrorState=False)
                        sync_error_state(plugin, target)
                        plugin._note_back_online(target.name, " (webhook)")

                    # Event application lives in Plugin._apply_webhook_event
                    # (v3.13) — extracted from this closure for testability.
                    plugin._apply_webhook_event(target, params)

                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"OK")

                except Exception as exc:
                    plugin._listener_fault("webhook", f"[webhook] could not handle a "
                                                      f"request: {exc}")
                    try:
                        self.send_response(500); self.end_headers()
                    except Exception:
                        pass

            def do_POST(self):
                """Handle BLU button webhook POSTs from the Shelly BLE gateway.

                URL: /shellyBluEvent?devId=<id>
                Body (JSON): {"component":"bthomedevice:202","id":202,
                              "event":"single_push","idx":1,"ts":1731931521.19}
                """
                try:
                    if _is_stopping(plugin):       # v4.3.5: no indigo.* once stopping
                        self.send_response(503); self.end_headers(); return
                    parsed  = urllib.parse.urlparse(self.path)
                    params  = urllib.parse.parse_qs(parsed.query)
                    dev_id  = Plugin._qp_int(params, "devId", 0)

                    if not dev_id:
                        self.send_response(400); self.end_headers(); return

                    try:
                        length = int(self.headers.get("Content-Length", 0))
                    except (ValueError, TypeError):
                        length = 0
                    # BLU event payloads are tiny — cap the read so a malformed or
                    # hostile Content-Length on this unauthenticated LAN listener
                    # can't make us allocate an unbounded buffer.
                    if length < 0 or length > 65536:
                        self.send_response(413); self.end_headers(); return
                    try:
                        body = self.rfile.read(length) if length else b"{}"
                    except OSError as exc:      # a timeout: the client went quiet
                        plugin.logger.debug(f"[blu webhook] request body not received "
                                            f"from {self.client_address[0]}: {exc}")
                        self.close_connection = True
                        return
                    try:
                        payload = json.loads(body)
                    except (json.JSONDecodeError, ValueError):
                        payload = None
                    if not isinstance(payload, dict):
                        plugin._listener_fault("blu body", f"[blu webhook] ignored a request "
                                                           f"from {self.client_address[0]} "
                                                           f"whose body is not a JSON object")
                        self.send_response(400); self.end_headers(); return

                    gw_ip = self.client_address[0]
                    try:
                        target = indigo.devices[dev_id]
                    except KeyError:
                        target = None
                    if (target is None or target.pluginId != PLUGIN_ID
                            or target.deviceTypeId not in BLU_TYPES):
                        # Stale devId — reconfigure a BLU device on that
                        # gateway, which now also removes the dead hook.
                        plugin._repair_stale_webhook(gw_ip, dev_id, blu=True)
                        self.send_response(404); self.end_headers(); return
                    if not Plugin._webhook_target_active(target):
                        self.send_response(200); self.end_headers(); self.wfile.write(b"OK")
                        return
                    if plugin._push_blocked(target):
                        plugin.logger.debug(f'[blu webhook] "{target.name}": event dropped, a '
                                            f'different Shelly answers at its gateway address')
                        self.send_response(200); self.end_headers(); self.wfile.write(b"OK")
                        return
                    if not plugin._webhook_source_ok(target, gw_ip):
                        plugin._refuse_foreign_webhook(target, gw_ip)
                        self.send_response(409); self.end_headers(); return

                    if plugin._process_blu_event(target, payload) is False:
                        plugin._listener_fault("blu event", f'[blu webhook] ignored an event '
                                                            f'for "{target.name}" that is not '
                                                            f'a button press it can read')
                        self.send_response(400); self.end_headers(); return
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"OK")

                except Exception as exc:
                    plugin._listener_fault("blu webhook", f"[blu webhook] could not handle "
                                                          f"a request: {exc}")
                    try:
                        self.send_response(500); self.end_headers()
                    except Exception:
                        pass

            def log_message(self, format, *args):
                pass

        class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                # socketserver prints a traceback here; a client that hung up
                # or went quiet is worth a debug line, not that.
                try:
                    plugin.logger.debug(f"[webhook] a connection from {client_address[0]} "
                                        f"ended badly: {_sys.exc_info()[1]}")
                except Exception:
                    pass

        self._listener_host = host
        port = self.webhook_port
        try:
            server = ThreadedHTTPServer((host, port), WebhookHandler)
        except Exception as exc:
            # Finding 54: nothing listens, so no webhook may be written to any
            # Shelly (see _configure_webhooks_locked). The port is tried again
            # by the tick on a slow schedule, said once here.
            self.webhook_server = None
            self._listener_down = True
            if getattr(exc, "errno", None) == errno.EADDRINUSE:
                self._listener_why = f"port {port} is in use"
            else:
                self._listener_why = f"port {port} could not be opened ({exc})"
            tries = getattr(self, "_listener_tries", 0) + 1
            self._listener_tries = tries
            wait = LISTENER_RETRY_SECS[0] if tries < 12 else LISTENER_RETRY_SECS[1]
            self._listener_retry_at = time.time() + wait
            if tries == 1:
                fix = ("set a different port in Plugin Config and reload"
                       if getattr(exc, "errno", None) == errno.EADDRINUSE
                       else "check the port set in Plugin Config")
                log(f"Could not start webhook listener on port {port}: {exc} - {fix}. "
                    f"Until it starts no webhooks are set up on any Shelly, and the "
                    f"plugin tries the port again every few minutes.", level="ERROR")
            else:
                self.logger.debug(f"webhook listener: port {port} still not free "
                                  f"({exc}), try {tries}")
            return False
        self.webhook_server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        was_down = getattr(self, "_listener_down", False)
        self._listener_down  = False
        self._listener_tries = 0
        if was_down:
            log(f"Webhook listener started on port {port} at last - setting up the "
                f"Shellys' webhooks now")
            threading.Thread(target=self._configure_all_webhooks_quietly, daemon=True).start()
        else:
            log(f"Webhook listener started on port {port}")
        return True

    def _retry_listener(self, now):
        """From the tick: try the port again once its wait is over, while the
        listener could not be started."""
        if (getattr(self, "_listener_down", False) and not _is_stopping(self)
                and now >= getattr(self, "_listener_retry_at", 0.0)):
            self._start_webhook_server(getattr(self, "_listener_host", ""))

    def _configure_all_webhooks_quietly(self):
        """_configure_all_webhooks on its own thread: a fault is a debug line,
        never a traceback from a dead thread."""
        try:
            count = self._configure_all_webhooks()
            self.logger.debug(f"webhooks set up on {count} device(s)")
        except Exception as exc:
            self.logger.debug(f"setting up the webhooks: {exc}")

    def _configure_all_webhooks(self):
        """Every enabled device through the normal configure path, with all its
        identity gates. A Shelly whose hooks are right is only read."""
        count = 0
        for dev in indigo.devices.iter("self"):
            if _is_stopping(self):
                break
            if dev.enabled and dev.configured and self._configure_webhooks(dev):
                count += 1
        return count

    # ---------------------------------------------------------------------------
    # Webhook configuration on Shelly devices
    # ---------------------------------------------------------------------------

    def _dup_ids_cached(self, max_age=60):
        """Duplicate-device ids with a short cache (v3.13) — cheap enough to
        consult on EVERY webhook-configure path, not just the 6-hourly health
        check (deviceStartComm and menuResetWebhooks used to let a duplicate
        record clobber the keeper's hooks between checks)."""
        now = time.time()
        cached = getattr(self, "_dup_cache", None)
        if cached and (now - cached[0]) < max_age:
            return cached[1]
        try:
            dup_ids, _collisions = self._duplicate_device_ids()
        except Exception:
            dup_ids = set()
        self._dup_cache = (now, dup_ids)
        return dup_ids

    def _configure_lock(self, dev_id):
        with self._configure_guard:
            return self._configure_locks.setdefault(dev_id, threading.Lock())

    def _device_components(self, ip, max_age=21600):
        """Component keys the Shelly at `ip` reports (Shelly.GetConfig), cached
        for six hours. None when the device could not be asked."""
        now = time.time()
        hit = self._components.get(ip)
        if hit and (now - hit[0]) < max_age:
            return hit[1]
        try:
            resp = self._rget(f"http://{ip}/rpc/Shelly.GetConfig")
            resp.raise_for_status()
            keys = set((resp.json() or {}).keys())
        except Exception as exc:
            self.logger.debug(f"components of {ip}: {exc}")
            return None
        self._components[ip] = (now, keys)
        return keys

    def _hook_base(self, dev):
        return f"http://{self.server_ip}:{self.webhook_port}/shellyEvent?devId={dev.id}"

    def _wanted_webhooks(self, dev, ip):
        """(wanted, inputs_verified) for the mains types, or (None, False) for
        the types configured another way (battery sensors, BLU).

        v3.19.0: the input events carry their REAL names. The plugin asked for
        input.single_push / double_push / long_push / on / off, which do not
        exist, so the device refused every one and the refusal was logged as
        "no input component on this hardware". No i4, Uni or Plus 1 input ever
        pushed an event. Confirmed on a Mini Gen 4 with Webhook.ListAllSupported.
        Input hooks are now only asked for where the device HAS that input, so
        a refusal of one is a real fault again.
        """
        base    = self._hook_base(dev)
        chan    = self._pref_int(dev.pluginProps, "channel_id", 0)
        type_id = dev.deviceTypeId

        def buttons(i):
            return [
                ("input.button_push",       f"{base}&type=button&event=single&input_id={i}", i),
                ("input.button_doublepush", f"{base}&type=button&event=double&input_id={i}", i),
                ("input.button_longpush",   f"{base}&type=button&event=long&input_id={i}",   i),
            ]

        def toggles(i):
            return [
                ("input.toggle_on",  f"{base}&type=input&input={i}&state=on",  i),
                ("input.toggle_off", f"{base}&type=input&input={i}&state=off", i),
            ]

        if type_id == "shellyRelay":
            wanted = [
                ("switch.on",  f"{base}&type=switch&state=on",  chan),
                ("switch.off", f"{base}&type=switch&state=off", chan),
            ]
            # Button webhooks on the channel 0 device only (the input is shared)
            if chan == 0:
                wanted += buttons(0)
        elif type_id == "shellyUni":
            wanted = [
                ("switch.on",  f"{base}&type=switch&state=on",  0),
                ("switch.off", f"{base}&type=switch&state=off", 0),
            ]
            for i in (0, 1):
                wanted += toggles(i) + buttons(i)
        elif type_id == "shellyCover":
            # Each event has its own URL: hooks are judged present by URL, so
            # with one URL for all three, one surviving hook hid the other two
            # for ever (findings 53, 121). The handler reads type only.
            wanted = [
                ("cover.open",    f"{base}&type=cover_change&event=open",    0),
                ("cover.close",   f"{base}&type=cover_change&event=close",   0),
                ("cover.stopped", f"{base}&type=cover_change&event=stopped", 0),
            ]
        elif type_id in LIGHT_TYPES:
            wanted = [
                ("light.on",  f"{base}&type=light&state=on",  chan),
                ("light.off", f"{base}&type=light&state=off", chan),
            ]
        elif type_id == "shellyBluSensor":
            # v3.20.0: one hook per reading, on the gateway. A binary reading
            # (motion, window) fires state_change, a number fires value_change.
            try:
                comps = self._gateway_components(ip)
            except Exception:
                return [], False
            bthome_id = self._pref_int(dev.pluginProps, "bthome_id", 0)
            _st, readings = self._blu_sensor_readings(comps, bthome_id)
            self._obj_name_map(ip, [o for o, _v, _c in readings])
            kinds = self._obj_names.get(f"{ip}#type", {})
            wanted = []
            for obj_id, _val, cid in readings:
                event = ("bthomesensor.state_change" if kinds.get(obj_id) == "binary_sensor"
                         else "bthomesensor.value_change")
                wanted.append((event, f"{base}&type=bthome&sensor={cid}", cid))
            return wanted, True
        elif type_id == "shellyI4":
            # 4 inputs x 5 events = 20, exactly the device's webhook limit, so
            # the triple press is deliberately not asked for.
            wanted = []
            for i in range(4):
                wanted += toggles(i) + buttons(i)
        else:
            return None, False

        comps = self._device_components(ip)
        if comps is None:
            return wanted, False
        wanted = [w for w in wanted
                  if not w[0].startswith("input.") or f"input:{w[2]}" in comps]
        return wanted, True

    def _configure_webhooks(self, dev):
        """Serialised per device (v3.19.0), and always on the device's CURRENT
        props: a caller's copy can predate a props save, which used to point
        this device's hooks at whatever plug now sat at its old address."""
        with self._configure_lock(dev.id):
            try:
                dev = indigo.devices[dev.id]
            except KeyError:
                return False
            return self._configure_webhooks_locked(dev)

    def _configure_webhooks_locked(self, dev):
        ip      = dev.pluginProps.get("ip_address", "").strip()
        type_id = dev.deviceTypeId
        if not ip:
            return False
        if getattr(self, "_listener_down", False):
            # A hook would point at a port nobody listens on. Configured once
            # the listener is up (_start_webhook_server).
            self.logger.debug(f'[{dev.name}] webhooks not set up - the webhook '
                              f'listener is not running')
            return False
        if not self._server_ip_or_say(dev):
            return False
        if dev.id in self._dup_ids_cached():
            self.logger.debug(f'[{dev.name}] webhook configure skipped — '
                              f'duplicate record (see health-check warning)')
            return False

        # Nothing is written to a Shelly whose MAC has not been confirmed as
        # this device's: not to a flagged one, and not on a guess.
        gate = self._hooks_gate(dev, ip)
        if gate != "ok":
            if gate == "noanswer" and type_id not in PUSH_ONLY_TYPES:
                self._note_webhook_setup_failure(dev, f'no answer from {ip}')
            else:
                self.logger.debug(f'[{dev.name}] webhooks left alone at {ip}: '
                                  + ("a different Shelly answers there" if gate == "flagged"
                                     else "its MAC there could not be confirmed"))
            if type_id in PUSH_ONLY_TYPES and gate != "flagged":
                # Asleep, as a battery sensor usually is: say what to set by
                # hand, as a failed attempt always has.
                for _event, url in sensor_hook_urls(type_id, self._hook_base(dev)):
                    log(f'[{dev.name}] Sensor webhook not configured (device likely '
                        f'asleep). Manually configure the device to POST to: {url}')
            return False

        base = self._hook_base(dev)

        wanted, inputs_verified = self._wanted_webhooks(dev, ip)
        if wanted is not None:
            self._ensure_webhooks(ip, dev, wanted, inputs_verified=inputs_verified)

        elif type_id in PUSH_ONLY_TYPES:
            # v3.13: real Gen2+ webhook macros are ${ev.*} (the old {temperature}
            # tokens were never substituted). v4.3.0: every hook also carries
            # the battery through a status token -- no event reports it, so the
            # Battery state never had a value. See sensor_hook_urls.
            # NB: per API docs — no battery sensor hardware in the fleet to
            # live-verify; the handler tolerates unsubstituted tokens either way.
            for event, url in sensor_hook_urls(type_id, base):
                self._setup_sensor_webhook(ip, dev, url, event)

        elif type_id in BLU_TYPES:
            # BLU devices: webhooks registered on the BLE gateway device's IP.
            # Uses a separate handler path to avoid interfering with the gateway's
            # own relay/switch webhooks.
            self._configure_blu_webhooks(ip, dev)

        return True   # configuration dispatched (v3.14 — the menu counts on this)

    def _server_ip_or_say(self, dev):
        """True when the Indigo server address is set. Without it the hook
        URLs would be 'http://:8178/...', which a Shelly accepts and then
        fires at nothing, so nothing is configured (v3.13). Said once, in one
        line, until the address is set; each device skipped meanwhile is a
        debug line."""
        if self.server_ip:
            self._no_server_ip_said = False
            return True
        if not getattr(self, "_no_server_ip_said", False):
            self._no_server_ip_said = True
            log('Webhooks skipped - no Indigo server IP configured (set it in '
                'IndigoSecrets.py or the plugin config)', level="WARNING")
        else:
            self.logger.debug(f'[{dev.name}] webhooks skipped - no Indigo server IP')
        return False

    def _live_devices_by_id(self):
        return live_devices_by_id(self)

    @staticmethod
    def _blu_press_events(dev):
        """The press events a BLU device's hooks carry: the RC4 has a triple
        press, the single button does not."""
        if dev.deviceTypeId == "shellyBluRC4":
            return ["single_push", "double_push", "triple_push", "long_push"]
        return ["single_push", "double_push", "long_push"]

    def _blu_hook_plan(self, ip, dev, hooks):
        """(press_events, have_events, delete) for this BLU device from its
        gateway's Webhook.List: the press events it should have, the
        bthomedevice events already present for it, and [(hook id, why)] to
        remove. One rule for the configure and the health check, so the check
        never calls for a repair the configure would not make."""
        bthome_id     = self._pref_int(dev.pluginProps, "bthome_id", 0)
        devices_by_id = self._live_devices_by_id()
        have_events   = set()
        delete        = []
        for hook in hooks or []:
            urls = hook.get("urls", []) or []
            if not urls or not all("/shellyBluEvent?" in u for u in urls):
                continue            # the gateway's own hooks: never ours to touch
            reasons = [stale_hook_reason(u, ip, devices_by_id,
                                         self.server_ip, self.webhook_port)
                       for u in urls]
            if all(reasons):
                delete.append((hook.get("id"), reasons[0]))
                continue
            if not all(hook_dev_id(u) == dev.id for u in urls):
                continue            # a sibling BLU device's live hook
            try:
                cid = int(hook.get("cid", bthome_id))
            except (TypeError, ValueError):
                cid = bthome_id
            if cid != bthome_id:
                delete.append((hook.get("id"), f"old BTHome id {cid}"))
            elif hook.get("event", "") in have_events:
                delete.append((hook.get("id"), "duplicate"))
            else:
                have_events.add(hook.get("event", ""))
        press_events = [f"bthomedevice.{e}" for e in self._blu_press_events(dev)]
        return press_events, have_events, delete

    def _blu_hook_problem(self, ip, dev, hooks):
        """What is wrong with a BLU device's hooks on its gateway, or ""."""
        press_events, have_events, delete = self._blu_hook_plan(ip, dev, hooks)
        missing = [e for e in press_events if e not in have_events]
        parts = []
        if delete:
            parts.append(f"{len(delete)} to remove")
        if missing:
            parts.append(f"{len(missing)} missing")
        return ", ".join(parts)

    def _configure_blu_webhooks(self, ip, dev):
        """Register bthomedevice press-event webhooks on the BLE gateway for this BLU device.

        The gateway fires POST requests to /shellyBluEvent?devId=<id> for each press.
        We never delete the gateway's own relay webhooks — only manage BLU URLs that
        contain our own devId marker.

        v3.19.0: also REMOVES BLU hooks that no longer belong here (a deleted
        device, an old server address, a device on another gateway) and this
        device's own hooks left on an old BTHome id or registered twice. It
        used to only ever create, so a stale hook fired for ever.
        """
        if not self._server_ip_or_say(dev):
            return
        try:
            bthome_id   = self._pref_int(dev.pluginProps, "bthome_id", 0)
            blu_url     = f"http://{self.server_ip}:{self.webhook_port}/shellyBluEvent?devId={dev.id}"

            resp = self._rget(f"http://{ip}/rpc/Webhook.List")
            resp.raise_for_status()
            hooks = resp.json().get("hooks", [])

            press_events, have_events, delete = self._blu_hook_plan(ip, dev, hooks)

            not_removed = 0
            for hook_id, why in delete:
                try:
                    if self._delete_hook(ip, hook_id, dev.name):
                        log(f'[{dev.name}] Removed BLU webhook id={hook_id} from gateway {ip} ({why})')
                    else:
                        not_removed += 1        # _delete_hook has said so, once
                except Exception as exc:
                    not_removed += 1
                    log(f'[{dev.name}] Could not remove BLU webhook {hook_id}: {exc}',
                        level="WARNING")

            # Create any missing press-event webhooks. A create counts only
            # when the gateway accepted it: HTTP 200 and a JSON reply with no
            # error code. A gateway at its webhook limit refuses with a code.
            created, failed = 0, 0
            for event_key in press_events:
                if event_key not in have_events:
                    cresp = self._rget(
                        f"http://{ip}/rpc/Webhook.Create",
                        params={
                            "cid":    bthome_id,
                            "enable": "true",
                            "event":  event_key,
                            "urls":   qjson([blu_url]),
                        },
                    )
                    try:
                        body = cresp.json()
                    except Exception:
                        body = None
                    if (cresp.status_code != 200 or not isinstance(body, dict)
                            or "code" in body):
                        failed += 1
                        self.logger.debug(
                            f'[{dev.name}] gateway {ip} refused the {event_key} BLU '
                            f'webhook (HTTP {cresp.status_code}: {str(body)[:80]})')
                        continue
                    self.logger.debug(
                        f'[{dev.name}] Created {event_key} BLU webhook (cid={bthome_id})'
                    )
                    created += 1

            bad = getattr(self, "_blu_hook_bad", None)
            if bad is None:
                bad = self._blu_hook_bad = set()
            if failed or not_removed:
                parts = []
                if failed:
                    parts.append(f"{count_words(failed, 'webhook')} could not be created "
                                 f"(the gateway may be at its webhook limit)")
                if not_removed:
                    parts.append(f"{count_words(not_removed, 'webhook')} could not be removed")
                text = (f'[{dev.name}] BLU webhooks on gateway {ip} are not all set up: '
                        + " and ".join(parts))
                if dev.id not in bad:
                    bad.add(dev.id)
                    log(text, level="WARNING")
                else:
                    self.logger.debug(text)
                return False
            if dev.id in bad:
                bad.discard(dev.id)
                log(f'[{dev.name}] BLU webhooks OK again on gateway {ip}'
                    + (f' ({created} created)' if created else ''))
            else:
                log(
                    f'[{dev.name}] BLU webhooks OK on gateway {ip}'
                    + (f' ({created} created)' if created else ' (all present)')
                )
            return True

        except requests.exceptions.ConnectionError:
            log(
                f'[{dev.name}] BLU webhook setup failed — no route to gateway {ip}', level="WARNING"
            )
        except requests.exceptions.Timeout:
            log(
                f'[{dev.name}] BLU webhook setup timed out (gateway {ip})', level="WARNING"
            )
        except Exception as exc:
            log(f'[{dev.name}] BLU webhook setup failed: {exc}', level="WARNING")

    def _ensure_webhooks(self, ip, dev, wanted, inputs_verified=False):
        """Create missing webhooks and delete ones that no longer belong.

        v3.12: the stale test is devId-AWARE, so sibling channels' hooks on a
        multi-channel device survive each other's repairs. v3.19.0 widens what
        counts as stale (see stale_hook_reason / classify_hooks): a hook for a
        device that lives on ANOTHER Shelly, one pointing at an old server
        address or port, and an exact duplicate of a hook already present.
        Deletion is per-HOOK and only when every URL in it is a stale plugin
        URL, so a hand-edited hook that also carries something else survives.
        """
        try:
            resp = self._rget(f"http://{ip}/rpc/Webhook.List")
            resp.raise_for_status()
            hooks = resp.json().get("hooks", [])

            wanted_urls = {url for _, url, _ in wanted}
            devices_by_id = live_devices_by_id(self)
            delete, have_urls = classify_hooks(
                hooks, ip, wanted_urls, devices_by_id,
                getattr(self, "server_ip", ""), getattr(self, "webhook_port", 0))

            for hook_id, why in delete:
                try:
                    if self._delete_hook(ip, hook_id, dev.name):
                        log(f'[{dev.name}] Removed webhook id={hook_id} ({why})')
                except Exception as exc:
                    log(f'[{dev.name}] Could not delete stale hook {hook_id}: {exc}', level="WARNING")

            failed = 0
            for event, url, cid in wanted:
                if url not in have_urls:
                    cresp = self._rget(
                        f"http://{ip}/rpc/Webhook.Create",
                        params={"cid": cid, "enable": "true",
                                "event": event, "urls": qjson([url])}
                    )
                    # v3.14: a failed create used to be invisible. v3.19.0: an
                    # input hook is only asked for where the device reported
                    # that input, so its refusal is a real fault — the debug
                    # excuse only stands when the components could not be read.
                    if cresp.status_code != 200 or "code" in (cresp.json() or {}):
                        if event.startswith("input.") and not inputs_verified:
                            self.logger.debug(
                                f'[{dev.name}] {event} webhook refused (the '
                                f'device did not say which inputs it has)')
                        else:
                            failed += 1
                            self.logger.warning(
                                f'[{dev.name}] Webhook.Create failed for {event} '
                                f'(hook cap reached?)')
                    else:
                        self.logger.debug(f'[{dev.name}] Created {event} webhook (cid={cid})')

            # We got through the RPC calls, so the transport is fine whatever
            # the creates did. Clear the back-off or a device that recovers
            # would carry its old failures into the next outage.
            self._webhook_setup_fails.pop(dev.id, None)

            if failed:
                self._webhook_bad.add(dev.id)
                log(f'[{dev.name}] Webhooks partially configured — {failed} create(s) '
                    f'failed', level="WARNING")
            elif dev.id in self._webhook_bad:
                self._webhook_bad.discard(dev.id)
                log(f'[{dev.name}] Webhooks OK again')
            else:
                self._log_activity(f'[{dev.name}] Webhooks OK')

        except requests.exceptions.ConnectionError:
            self._note_webhook_setup_failure(dev, f'no route to {ip}')
        except requests.exceptions.Timeout:
            self._note_webhook_setup_failure(dev, f'timed out reaching {ip}')
        except Exception as exc:
            # Anything that is NOT a transport failure is a real surprise and
            # keeps shouting on the first occurrence.
            self._webhook_bad.add(dev.id)
            log(f'[{dev.name}] Webhook setup failed: {exc} - poll-only', level="WARNING")

    def _note_webhook_setup_failure(self, dev, reason):
        """Count a transport failure while configuring webhooks, and only
        complain once it has genuinely persisted.

        The device being unreachable right now is the common case and not a
        fault: a plug that has just been switched on is still settling, and one
        that is switched off most of the week (an appliance plug) can
        vanish between the health check's probe and the configure that follows.
        The health check retries on its own, so below the threshold this is a
        debug line. At the threshold it has failed MAX_WEBHOOK_SETUP_FAILS times
        running and is worth one WARNING; past it, it has already been said.
        """
        n = self._webhook_setup_fails.get(dev.id, 0) + 1
        self._webhook_setup_fails[dev.id] = n
        if n < MAX_WEBHOOK_SETUP_FAILS:
            # Deliberately NOT arming _webhook_bad. That latch exists so a
            # WARNING gets its all-clear, and an all-clear for an alarm nobody
            # heard is just a different noise.
            self.logger.debug(
                f'[{dev.name}] Webhook setup failed - {reason} - poll-only '
                f'(attempt {n}, retrying)')
        elif n == MAX_WEBHOOK_SETUP_FAILS:
            self._webhook_bad.add(dev.id)
            log(f'[{dev.name}] Webhook setup failed {n} times running - {reason} '
                f'- staying poll-only', level="WARNING")
        else:
            self.logger.debug(
                f'[{dev.name}] Webhook setup still failing - {reason} - poll-only '
                f'(attempt {n})')

    def _setup_sensor_webhook(self, ip, dev, url_template, event):
        """Attempt to configure a webhook on a battery sensor; log manual URL on failure.

        v3.13: Webhook.List first — the old blind Create accumulated one
        duplicate hook per restart / menuResetWebhooks on any AWAKE sensor.
        List fails harmlessly on a sleeping sensor, preserving the fallback."""
        try:
            try:
                lresp = self._rget(f"http://{ip}/rpc/Webhook.List")
                if lresp.status_code == 200:
                    for hook in (lresp.json() or {}).get("hooks", []):
                        urls = hook.get("urls", [])
                        if hook.get("event") != event or not any(
                                hook_dev_id(u) == dev.id for u in urls):
                            continue
                        if urls == [url_template]:
                            self.logger.debug(
                                f'[{dev.name}] {event} webhook already present')
                            return
                        # v4.3.0: ours, but an older URL (before the battery
                        # token) -- bring it up to date rather than leave the
                        # sensor on the old one for ever.
                        uresp = self._rget(
                            f"http://{ip}/rpc/Webhook.Update",
                            params={"id": hook.get("id"),
                                    "urls": qjson([url_template])})
                        uresp.raise_for_status()
                        log(f'[{dev.name}] Sensor webhook updated for {event}')
                        return
            except Exception:
                pass   # sleeping sensor — fall through to the Create attempt
            resp = self._rget(
                f"http://{ip}/rpc/Webhook.Create",
                params={"cid": 0, "enable": "true",
                        "event": event, "urls": qjson([url_template])}
            )
            resp.raise_for_status()
            log(f'[{dev.name}] Sensor webhook configured for {event}')
        except Exception:
            log(
                f'[{dev.name}] Sensor webhook not configured (device likely asleep). '
                f'Manually configure the device to POST to: {url_template}'
            )

    def _duplicate_device_ids(self):
        """Detect self-owned device records that collide on the same physical Shelly.

        Two Indigo device records bound to one physical device (same MAC, or same
        IP when a MAC isn't stored, AND the same channel) fight over that device's
        webhooks: each health check sees only the other's hooks, deletes them as
        "stale" and reinstalls its own, ping-ponging forever. Discovery normally
        prevents this (existing-IP / existing-MAC checks), but a manual double-add
        or a blank-prop window can still slip a duplicate through.

        Returns (dup_ids, collisions):
          dup_ids    - set of device IDs to treat as duplicates (every member of a
                       colliding group except the canonical lowest-id keeper)
          collisions - list of (key, keeper, [losers]) for warning the user

        Multi-channel devices legitimately share a MAC across channels, so the
        bucket key includes channel_id. BLU devices legitimately share the BLE
        gateway IP, so they're excluded entirely.
        """
        candidates = []
        mac_by_ip  = {}
        for dev in indigo.devices.iter("self"):
            if not dev.enabled or not dev.configured:
                continue
            if dev.deviceTypeId in GATEWAY_CHILD_TYPES:
                continue
            mac     = normalise_mac(dev.pluginProps.get("mac_address", ""))
            ip      = dev.pluginProps.get("ip_address",  "").strip()
            channel = str(dev.pluginProps.get("channel_id", "0"))
            candidates.append((dev, mac, ip, channel))
            if mac and ip:
                mac_by_ip[ip] = mac

        buckets = {}
        for dev, mac, ip, channel in candidates:
            # v3.14: an IP-only record adopts the MAC another record stores for
            # the same IP — the mixed-identity duplicate (one record with MAC,
            # one without) used to land in different buckets and escape.
            ident = mac or mac_by_ip.get(ip) or ip
            if not ident:
                continue
            buckets.setdefault((ident, channel), []).append(dev)

        dup_ids    = set()
        collisions = []
        for (ident, _channel), devs in buckets.items():
            if len(devs) > 1:
                devs_sorted = sorted(devs, key=lambda d: d.id)
                keeper      = devs_sorted[0]
                losers      = devs_sorted[1:]
                dup_ids.update(d.id for d in losers)
                collisions.append((ident, keeper, losers))
        return dup_ids, collisions

    def _hook_problem(self, dev, ip, hooks):
        """What is wrong with a mains device's hook list, in words, or "".

        Missing wanted hooks, and any hook on the Shelly that classify_hooks
        would remove (stray, doubled, pointing at an old address).
        """
        wanted, _verified = self._wanted_webhooks(dev, ip)
        if wanted is None:
            ours = [u for h in hooks for u in h.get("urls", [])
                    if is_plugin_hook_url(u) and hook_dev_id(u) == dev.id]
            return "" if ours else "none present"
        wanted_urls = {u for _, u, _ in wanted}
        delete, have = classify_hooks(hooks, ip, wanted_urls, self._live_devices_by_id(),
                                      self.server_ip, self.webhook_port)
        missing = len(wanted_urls - have)
        parts = []
        if delete:
            parts.append(f"{len(delete)} to remove")
        if missing:
            parts.append(f"{missing} missing")
        return ", ".join(parts)

    def _check_webhook_health(self):
        """Verify webhooks are still registered on all non-battery devices and repair if not.

        With no server address, or the listener down, only the webhook part
        is skipped: the duplicates warning and the switch-settings put-back
        need neither, so they still run."""
        hooks_ok = True
        if not self.server_ip:
            self.logger.debug("Webhook health check skipped — no Indigo server IP")
            hooks_ok = False
        elif getattr(self, "_listener_down", False):
            self.logger.debug("Webhook health check skipped - the listener is not running")
            hooks_ok = False
        else:
            self.logger.debug("Webhook health check starting ...")
        repaired = 0

        # Skip duplicate records so two devices can't ping-pong each other's
        # webhooks. Warn once per colliding identity so the user can delete one.
        dup_ids, collisions = self._duplicate_device_ids()
        for ident, keeper, losers in collisions:
            loser_str = ", ".join(f"'{d.name}' (id={d.id})" for d in losers)
            if ident not in self._dup_warned:
                log(
                    f"Duplicate device records share {ident}: keeping '{keeper.name}' "
                    f"(id={keeper.id}); {loser_str} are duplicates and are being skipped "
                    f"for webhook repair. Delete the duplicate record(s) to silence this.",
                    level="WARNING",
                )
                self._dup_warned.add(ident)

        for dev in (indigo.devices.iter("self") if hooks_ok else ()):
            if not dev.enabled or not dev.configured:
                continue
            if dev.id in dup_ids:
                continue   # duplicate record — never touch its webhooks
            if dev.deviceTypeId in PUSH_ONLY_TYPES:
                continue
            if self._push_blocked(dev):
                continue   # a different Shelly answers there: nothing is read or written
            # BLU devices: health is checked via the BLU-specific URL pattern below
            if dev.deviceTypeId in BLU_TYPES:
                ip = dev.pluginProps.get("ip_address", "").strip()
                if not ip:
                    continue
                try:
                    resp = self._rget(f"http://{ip}/rpc/Webhook.List", timeout=3)
                    if resp.status_code != 200:
                        continue        # not read: nothing is judged missing
                    hooks = resp.json().get("hooks", [])
                    # Finding 55: the whole set is judged, not "one hook for
                    # this device exists", so a partly missing set is repaired.
                    problem = self._blu_hook_problem(ip, dev, hooks)
                    if not problem:
                        self.webhook_repair_fails.pop(dev.id, None)   # all good
                        continue
                    if self._hooks_gate(dev, ip) != "ok":
                        continue
                    # The same give-up as the mains hooks: a gateway at its
                    # hook limit, or a hook it will not delete, is not asked
                    # again every six hours for ever.
                    fails = self.webhook_repair_fails.get(dev.id, 0)
                    if fails >= MAX_WEBHOOK_REPAIR_FAILS:
                        self.logger.debug(
                            f'[{dev.name}] BLU webhooks still need repair ({problem}); '
                            f'gave up after {fails} attempts')
                        continue
                    log(f'[{dev.name}] BLU webhooks need repair ({problem}) - repairing ...')
                    self._configure_blu_webhooks(ip, dev)
                    stuck = False
                    try:
                        recheck = self._rget(f"http://{ip}/rpc/Webhook.List", timeout=3)
                        if recheck.status_code == 200:
                            stuck = not self._blu_hook_problem(
                                ip, dev, recheck.json().get("hooks", []))
                    except Exception:
                        stuck = False
                    if stuck:
                        self.webhook_repair_fails.pop(dev.id, None)
                        repaired += 1
                    else:
                        self.webhook_repair_fails[dev.id] = fails + 1
                        if self.webhook_repair_fails[dev.id] >= MAX_WEBHOOK_REPAIR_FAILS:
                            log(f'[{dev.name}] BLU webhook repair has not held after '
                                f'{MAX_WEBHOOK_REPAIR_FAILS} attempts - it is not tried '
                                f'again until the plugin restarts. Check the gateway at '
                                f'{ip} (its webhook limit, or hooks it will not remove).',
                                level="WARNING")
                except Exception:
                    pass
                continue
            ip = dev.pluginProps.get("ip_address", "").strip()
            if not ip:
                continue
            try:
                resp = self._rget(f"http://{ip}/rpc/Webhook.List", timeout=3)
                if resp.status_code != 200:
                    continue
                hooks = resp.json().get("hooks", [])
                # v3.19.0: "at least one hook for this device exists" was the
                # whole test, so a plug carrying another device's hooks, or
                # every hook twice, passed for ever. Now the device's whole
                # hook list is judged: anything stray, doubled or missing.
                problem = self._hook_problem(dev, ip, hooks)
                if not problem:
                    self.webhook_repair_fails.pop(dev.id, None)   # all good
                    continue

                fails = self.webhook_repair_fails.get(dev.id, 0)
                gate = self._hooks_gate(dev, ip)
                if gate != "ok":
                    self.logger.debug(f'[{dev.name}] webhooks need repair ({problem}) but '
                                      f'are left alone: identity at {ip} is {gate}')
                    continue
                if fails >= MAX_WEBHOOK_REPAIR_FAILS:
                    # Repair hasn't held after several attempts — stay quietly
                    # poll-only. _mark_online clears this on the next good poll.
                    self.logger.debug(
                        f'[{dev.name}] webhooks still missing (gave up after {fails} '
                        f'attempts) - poll-only'
                    )
                    continue

                log(f'[{dev.name}] Webhooks need repair ({problem}) - repairing ...')
                self._configure_webhooks(dev)

                # Did the repair actually stick? (flaky link / duplicate clobber)
                stuck = False
                try:
                    recheck = self._rget(f"http://{ip}/rpc/Webhook.List", timeout=3)
                    rhooks  = recheck.json().get("hooks", []) if recheck.status_code == 200 else None
                    stuck   = rhooks is not None and not self._hook_problem(dev, ip, rhooks)
                except Exception:
                    stuck = False

                if stuck:
                    self.webhook_repair_fails.pop(dev.id, None)
                    repaired += 1
                else:
                    self.webhook_repair_fails[dev.id] = fails + 1
                    if self.webhook_repair_fails[dev.id] >= MAX_WEBHOOK_REPAIR_FAILS:
                        log(
                            f'[{dev.name}] Webhook repair has not held after '
                            f'{MAX_WEBHOOK_REPAIR_FAILS} attempts - staying poll-only. '
                            f'Check device reachability or duplicate device records.',
                            level="WARNING",
                        )
            except Exception:
                pass   # Device unreachable - skip silently
        # v3.20.0: put back any on-device switch setting something else has
        # changed (the Shelly app, a factory reset). Quiet when all is well.
        for dev in indigo.devices.iter("self"):
            if (dev.enabled and dev.deviceTypeId == "shellyRelay"
                    and as_bool(dev.pluginProps.get("manage_switch_settings"), False)
                    and dev.states.get("deviceOnline", True)):
                try:
                    self._apply_switch_settings(dev)
                except Exception as exc:
                    self.logger.debug(f"[{dev.name}] switch settings check: {exc}")

        if repaired:
            log(f"Webhook health check complete: {repaired} device(s) repaired")
        elif hooks_ok:
            self.logger.debug("Webhook health check complete: all OK")

    # ---------------------------------------------------------------------------
    # BLU Bluetooth button event processing
    # ---------------------------------------------------------------------------

    def _process_blu_event(self, dev, payload):
        """Update states and fire trigger for a BLU button press.

        payload example (POST body from gateway):
            {"component":"bthomedevice:202","id":202,
             "event":"single_push","idx":1,"ts":1731931521.19}

        event  : press type string  (single_push / double_push / triple_push / long_push)
        idx    : button number 1-4  (RC4 only; BLU Button always 1)
        batteryPct / rssi: optional — sent periodically by the gateway

        Returns False, having written nothing, for a payload that is not a
        press: not a JSON object, an event that is not text, or a button
        number that is not a whole number (which button was pressed is not
        known, so no trigger is fired for a guess). A battery or signal
        reading that is not a finite number is left out by itself and the
        press still counts.
        """
        if not isinstance(payload, dict):
            return False
        event   = payload.get("event", "")
        raw_idx = payload.get("idx", 1)       # button index 1-4 (RC4), 1 (BLU Button)
        idx_f   = finite_number(raw_idx)
        if not isinstance(event, str) or idx_f is None or idx_f != int(idx_f):
            return False
        idx = int(idx_f)

        self.last_seen[dev.id] = time.time()
        if not dev.states.get("deviceOnline", True):
            dev.updateStateOnServer("deviceOnline", True)
            self._note_back_online(dev.name, " (BLU webhook)")

        # v4.3.0: the press is carried by lastAction / pressCount and the
        # bluButtonPress trigger. The sensorValue True written here went
        # nowhere (no SupportsSensorValue), and a value that is always True
        # would say nothing if it did, so it is gone.
        kv = [
            {"key": "lastAction",  "value": event},
            {"key": "pressCount",  "value": int(dev.states.get("pressCount", 0)) + 1},
        ]
        if dev.deviceTypeId == "shellyBluRC4":
            kv.append({"key": "lastButton", "value": idx})

        bat  = battery_percent(payload.get("batteryPct"))
        rssi = finite_number(payload.get("rssi"))
        if bat  is not None:
            kv.append({"key": "batteryPct", "value": bat})
        if rssi is not None:
            kv.append({"key": "rssi",        "value": int(rssi)})

        dev.updateStatesOnServer(kv)

        label = f"button {idx} " if dev.deviceTypeId == "shellyBluRC4" else ""
        self._log_activity(f'[webhook] "{dev.name}" BLU {label}{event}')

        self._fire_trigger("bluButtonPress", dev.id, {
            "press_type": event,
            "button_idx": str(idx),
        })
        return True

    # ---------------------------------------------------------------------------
    # Firmware daily notification
    # ---------------------------------------------------------------------------

    # The notice is said twice over: its Event Log line and its push. Each
    # keeps its own record, so a push that keeps failing is tried again at each
    # daily check without the Event Log line being written again each time.
    _FW_RECORDS = {"announced": ("_fw_announced", "firmwareAnnounced"),
                   "logged":    ("_fw_logged",    "firmwareLogged")}

    def _firmware_record(self, which):
        """{box key: version} of what has been said ("announced": pushed, or
        no Pushover to push it; "logged": written to the Event Log). Kept in
        pluginPrefs, as lastEnergyDate is, so that a plugin restart does not
        say it all again."""
        attr, pref = self._FW_RECORDS[which]
        known = getattr(self, attr, None)
        if known is None:
            known = parse_announced_firmware(self.pluginPrefs.get(pref, ""))
            setattr(self, attr, known)
        return known

    def _remember_firmware(self, which, pairs):
        """Record (box key, version) pairs as said, and drop the record of any
        Shelly that no longer has a device here."""
        _attr, pref = self._FW_RECORDS[which]
        known = self._firmware_record(which)
        known.update(pairs)
        try:
            live = {firmware_box_key(d.pluginProps) for d in indigo.devices.iter("self")}
            for key in [k for k in known if k not in live]:
                del known[key]
        except Exception as exc:
            self.logger.debug(f"{which} firmware not pruned: {exc}")
        try:
            self.pluginPrefs[pref] = json.dumps(known, sort_keys=True)
        except Exception as exc:
            self.logger.debug(f"{which} firmware not saved: {exc}")

    def _announced_firmware(self):
        return self._firmware_record("announced")

    def _remember_announced(self, pairs):
        self._remember_firmware("announced", pairs)

    def _firmware_daily_check(self):
        """Say which devices have newer stable firmware waiting: once for each
        device and version, not once a day and not once a plugin start.

        Nothing here makes a Shelly ask Shelly's servers. It reads what each
        Shelly already holds (sys.available_updates, which the Shelly brings
        up to date itself every 24 hours) and compares the stable version
        with the one the device runs. A beta never counts, and a Shelly with
        Hold Firmware ticked on any of its devices is left out altogether:
        its update is not going to be installed, so there is nothing to say.
        """
        waiting = []                       # (box key, name, running, offered)
        for dev in self._firmware_candidates(include_held=False):
            if _is_stopping(self):
                return
            if getattr(self, "_identity_bad", {}).get(dev.id):
                continue                   # some other Shelly answers at that address
            ip = dev.pluginProps.get("ip_address", "").strip()
            try:
                resp = self._rget(f"http://{ip}/rpc/Shelly.GetStatus", timeout=3)
                resp.raise_for_status()
                sysblk  = (resp.json() or {}).get("sys") or {}
                mac     = dev.pluginProps.get("mac_address", "")
                offered = self._firmware_offered(ip, sysblk, mac)
                if offered:
                    waiting.append((firmware_box_key(dev.pluginProps), dev.name,
                                    self._running_version(ip, sysblk.get("uptime"), mac),
                                    offered))
            except Exception as exc:
                self.logger.debug(f"[{dev.name}] firmware check skipped: {exc}")

        known = self._announced_firmware()
        fresh = [w for w in waiting if known.get(w[0]) != w[3]]
        if not fresh or _is_stopping(self):
            self.logger.debug(f"Firmware check: nothing new to say "
                              f"({len(waiting)} waiting, all announced before)")
            return

        title, body = firmware_notice([(name, running, offered)
                                       for _key, name, running, offered in fresh])
        logged = self._firmware_record("logged")
        if any(logged.get(key) != offered for key, _n, _r, offered in fresh):
            log(f"{title}. {body}")
            self._remember_firmware("logged", {key: offered for key, _n, _r, offered in fresh})

        # Send via Pushover if that plugin is enabled. The versions are
        # recorded as said only once the send did not raise, or when Pushover
        # is not installed or not enabled (the Event Log line above is then
        # the notice). A send that fails, or a Pushover that is enabled but
        # not running yet (a server start), is tried at the next daily check.
        try:
            po = indigo.server.getPlugin("io.thechad.indigoplugin.pushover")
            if po and po.isEnabled():
                if not po.isRunning():
                    raise RuntimeError("the Pushover plugin is not running")
                po.executeAction("send", props={
                    "msgTitle":    title,
                    "msgBody":     body,
                    "msgPriority": "0",
                })
        except Exception as exc:
            self.logger.debug(f"Firmware notice not pushed, it will be tried again "
                              f"at the next daily check: {exc}")
            return
        self._remember_announced({key: offered for key, _n, _r, offered in fresh})

    # ---------------------------------------------------------------------------
    # Polling dispatch
    # ---------------------------------------------------------------------------

    # ---------------------------------------------------------------------------
    # Identity by MAC + mDNS resolution (v3.16.0)
    # ---------------------------------------------------------------------------

    def _start_mdns(self):
        """Browse both Shelly service types and keep a MAC -> address map.

        zeroconf is optional at runtime: without it the plugin still works, it
        just cannot find a device that has moved. Say so once and carry on.
        """
        try:
            from zeroconf import Zeroconf, ServiceBrowser
        except ImportError:
            log("mDNS is unavailable (the zeroconf package is not installed), so devices "
                "will only be reached at their stored addresses. Restart the plugin once "
                "Indigo has installed requirements.txt to enable address self-healing.",
                level="WARNING")
            return
        try:
            self._zc         = Zeroconf()
            self._zc_browser = ServiceBrowser(self._zc, list(MDNS_SERVICE_TYPES),
                                              handlers=[self._on_mdns_change])
            self.logger.debug(f"mDNS browser started ({', '.join(MDNS_SERVICE_TYPES)})")
        except Exception as exc:
            self._zc = self._zc_browser = None
            log(f"mDNS browser failed to start: {exc}", level="WARNING")

    def _stop_mdns(self):
        try:
            if self._zc_browser:
                self._zc_browser.cancel()
            if self._zc:
                self._zc.close()
        except Exception as exc:
            self.logger.debug(f"mDNS shutdown: {exc}")
        finally:
            self._zc = self._zc_browser = None

    def _on_mdns_change(self, zeroconf=None, service_type="", name="", state_change=None, **_kw):
        """zeroconf callback, on zeroconf's own thread.

        Resolving the record blocks, so it is handed to a short-lived worker —
        never do network waits on the browser thread.
        """
        if _is_stopping(self):
            return
        try:
            from zeroconf import ServiceStateChange
            if state_change is ServiceStateChange.Removed:
                return
        except Exception:
            pass
        if not mac_from_instance(name):
            return          # not a Shelly: every printer on the LAN is on _http._tcp
        threading.Thread(target=self._mdns_resolve,
                         args=(zeroconf, service_type, name), daemon=True).start()

    def _mdns_resolve(self, zeroconf, service_type, name):
        try:
            info = zeroconf.get_service_info(service_type, name, timeout=3000)
            if not info:
                return
            mac = mac_from_mdns(name, getattr(info, "properties", None))
            if not mac:
                return
            for addr in self._mdns_addresses(info):
                self._mdns_note(mac, addr)
                self._probe_soon(mac, addr)     # v4.4.0 discovered list, creates nothing
                return
        except Exception as exc:
            self.logger.debug(f"mDNS resolve {name}: {exc}")

    @staticmethod
    def _mdns_addresses(info):
        """IPv4 addresses from a zeroconf ServiceInfo, newest API first."""
        try:
            addrs = list(info.parsed_addresses())
        except Exception:
            addrs = []
        return [a for a in addrs if a and ":" not in a]

    def _mdns_note(self, mac, ip):
        """Record a MAC seen at an address. Pure bookkeeping, no network."""
        mac = normalise_mac(mac)
        if not mac or not ip:
            return
        now = time.time()
        with self._mdns_lock:
            first = self._mdns_map.get(mac, (None, now, now))[1]
            self._mdns_map[mac] = (ip, first, now)

    def _mdns_lookup(self, mac):
        """Address currently advertised for a MAC, or None.

        A miss nudges a re-browse (throttled) so a device that has just been
        switched back on at the wall is picked up without a plugin restart.
        """
        mac = normalise_mac(mac)
        if not mac:
            return None
        with self._mdns_lock:
            entry = self._mdns_map.get(mac)
        if entry:
            return entry[0]
        self._mdns_refresh()
        return None

    def _mdns_refresh(self):
        """Restart the browser so retained advertisements replay. Throttled."""
        now = time.time()
        if (now - self._mdns_refreshed) < MDNS_REFRESH_INTERVAL:
            return
        self._mdns_refreshed = now
        if not self._zc:
            return
        try:
            from zeroconf import ServiceBrowser
            if self._zc_browser:
                self._zc_browser.cancel()
            self._zc_browser = ServiceBrowser(self._zc, list(MDNS_SERVICE_TYPES),
                                              handlers=[self._on_mdns_change])
            self.logger.debug("mDNS browser restarted")
        except Exception as exc:
            self.logger.debug(f"mDNS refresh: {exc}")

    def _read_device_mac(self, ip, creds=None):
        """The MAC reported by whatever answers at this address, or "".

        Gen2+ answers /rpc/Shelly.GetDeviceInfo. Gen1 has no RPC at all and 404s
        it (live-checked on a Shelly 1, 21-07-2026), but does answer /shelly with
        a mac, so a Gen1 box sitting on a Gen2 device's address is still named
        rather than passed off as unreachable.

        None when nothing answered the first request at all (the box is not
        there: one timeout, never a second request), "" when something answered
        but gave no MAC. Both are falsy, so a caller that only asks "did I get
        a MAC?" needs no change.
        """
        if not ip:
            return ""
        answered = False
        for path in ("/rpc/Shelly.GetDeviceInfo", "/shelly"):
            try:
                if creds is None:
                    resp = self._rget(f"http://{ip}{path}")
                else:
                    resp = self._rget(f"http://{ip}{path}", creds=creds)
                answered = True
                if resp.status_code != 200:
                    continue
                mac = str(resp.json().get("mac", "") or "").strip()
                if mac:
                    return mac
            except Exception as exc:
                self.logger.debug(f"{path} {ip}: {exc}")
                return "" if answered else None
        return ""

    def _update_props(self, dev, changes=None, drop=(), merge=None):
        """Change only the given pluginProps keys, on the device as Indigo
        holds it NOW, and write nothing when nothing changes.

        Every props writer goes through here. A writer that copied the props
        of a device object it fetched earlier (often before a network call)
        and wrote the lot back could undo another writer's change made
        meanwhile -- a learned ip_address or mac_address, a newly seen
        dynamic field. `changes` sets keys, `drop` removes them, and `merge`
        (a function of the fresh props) returns more keys to set, for a value
        built from what is there now. The lock covers the fetch, the merge
        and the write, never a network call. A write that changes nothing is
        not made: Indigo counts any props write as a change. Returns True
        when it wrote. Nothing once the plugin is stopping, nothing for a
        device that no longer exists."""
        dev_id = dev if isinstance(dev, int) else dev.id
        if _is_stopping(self):
            return False
        with self._props_lock:
            try:
                cur = indigo.devices[dev_id]
            except KeyError:
                return False
            old = dict(cur.pluginProps)
            new = dict(old)
            if merge is not None:
                new.update(merge(dict(old)))
            new.update(changes or {})
            for key in drop:
                new.pop(key, None)
            if new == old:
                return False
            cur.replacePluginPropsOnServer(new)
            drop_bound_set(self)            # an address may have moved (N2)
            return True

    def _store_ip(self, dev, ip):
        """Write a new address into the device props."""
        self._update_props(dev, {"ip_address": ip})

    def _flag_identity_bad(self, dev_id, ip, found_mac):
        """Record that a DIFFERENT Shelly answers at this device's address.

        The address is kept with the MAC so the command gate can tell a live
        refusal from a stale one: once the device's address has changed,
        nothing is known to be wrong at the new one.

        An unreadable MAC is not a different one: nothing is known, so nothing
        is flagged. (It used to be stored as "", which every gate read as not
        flagged while the accept menu read it as flagged.)
        """
        found_mac = normalise_mac(found_mac)
        if not found_mac:
            return False
        self._identity_bad[dev_id]    = found_mac
        self._identity_bad_ip[dev_id] = ip
        drop_bound_set(self)                # a flag counts at once (N2)
        sync_error_state(self, dev_id)      # shown as "wrong device"
        return True

    def _identity_cleared(self, dev):
        was_flagged = self._identity_bad.pop(dev.id, None) is not None
        self._identity_bad_ip.pop(dev.id, None)
        drop_bound_set(self)                # a flag counts at once (N2)
        self._identity_warned = {k for k in self._identity_warned if k[0] != dev.id}
        if was_flagged:
            sync_error_state(self, dev)     # "wrong device" goes with the flag

    def _command_ip(self, dev, what="command"):
        """The address to send a command to, "" when none is set, or None to
        refuse the command.

        v4.3.4: commands are refused only when identity is POSITIVELY wrong --
        the check read a different MAC at the very address stored now, so the
        command would switch some other Shelly (the July address clash,
        where two Indigo devices pointed at one plug). A check that merely
        could not be done -- unreachable, no MAC stored yet, not yet verified
        -- never holds a command back, so the garage door and the lights stay
        controllable. The poll gate keeps looking for the device by MAC and
        moves it when found, which clears the refusal, so commands resume by
        themselves.
        """
        ip    = dev.pluginProps.get("ip_address", "").strip()
        found = self._identity_bad.get(dev.id)
        if not ip or not found:
            return ip
        if self._identity_bad_ip.get(dev.id, ip) != ip:
            return ip
        log(f'[{dev.name}] {what} not sent: a different Shelly ({found}) answers at '
            f'{ip}, not this device. Nothing will be sent to it until it is found '
            f'again by MAC. If the Shelly was replaced with a new one, use Plugins -> '
            f'Shelly Direct -> Accept Replaced Shellys.', level="WARNING")
        return None

    def _identity_flagged(self, dev):
        """True while a different Shelly is known to answer at the address
        this device has stored now: the same test the command gate makes. A
        flag raised for an address the device no longer has does not count."""
        bad = getattr(self, "_identity_bad", None) or {}
        ip  = dev.pluginProps.get("ip_address", "").strip()
        if not ip or not bad.get(dev.id):
            return False
        return (getattr(self, "_identity_bad_ip", None) or {}).get(dev.id, ip) == ip

    def _identity_record_for(self, dev):
        """The device whose MAC vouches for this one's address: the device
        itself, or for a Bluetooth device the gateway's own record at the same
        address. None for a Bluetooth device whose gateway has no device here,
        which leaves nothing to check.

        Skips disabled devices and, as it wants the gateway's own device,
        every Bluetooth child. _mac_held_elsewhere skips the same two kinds;
        _bound_walk skips only disabled ones, as it needs a child's address."""
        if dev.deviceTypeId not in GATEWAY_CHILD_TYPES:
            return dev
        ip = dev.pluginProps.get("ip_address", "").strip()
        for other in indigo.devices.iter("self"):
            if (other.deviceTypeId in GATEWAY_CHILD_TYPES
                    or not getattr(other, "enabled", True)):
                continue
            if ip and other.pluginProps.get("ip_address", "").strip() == ip:
                return other
        return None

    def _hooks_gate(self, dev, ip):
        """May webhooks be written (created, updated or deleted) for this
        device at `ip`? "ok", or why not: "flagged" (a different Shelly is
        known to answer there), "noanswer" (nothing answered the MAC read) or
        "unverified" (the MAC there could not be confirmed as this device's).

        A MAC confirmed within the verify interval (every poll keeps it fresh)
        costs nothing. Otherwise the MAC is read once now. A different MAC is
        flagged through the poll gate's own path, _identity_mismatch. A device
        with no MAC stored yet learns it first (_learn_mac, which will not take
        another device's MAC). Webhooks are never written on a guess."""
        rec = self._identity_record_for(dev)
        if rec is None:
            return "ok"
        if self._identity_flagged(rec):
            return "flagged"
        stored = normalise_mac(rec.pluginProps.get("mac_address", ""))
        now    = time.time()
        if not stored:
            return "ok" if self._learn_mac(rec, ip) else "unverified"
        if (now - self._mac_verified.get(rec.id, 0)) < self.mac_verify_secs:
            return "ok"
        found = self._read_device_mac(ip)
        if found is None:
            return "noanswer"
        found = normalise_mac(found)
        if found == stored:
            self._mac_verified[rec.id] = now
            return "ok"
        if found:
            self._identity_mismatch(rec, ip, found)
            return "flagged"
        return "unverified"

    def _sender_mac_cached(self, ip, since=None):
        """The MAC read at a webhook sender's address within SENDER_MAC_TTL,
        or "". With `since`, a read made before that time does not count."""
        hit = (getattr(self, "_sender_macs", None) or {}).get(ip)
        if hit and 0 <= (time.time() - hit[1]) < SENDER_MAC_TTL:
            if since is None or hit[1] >= since:
                return hit[0]
        return ""

    def _sender_mac(self, ip, since=None):
        """The MAC of whatever answers at a webhook sender's address, read
        without credentials and kept for SENDER_MAC_TTL. "" when none was read
        (no answer, or an answer with no MAC). With `since`, a kept read older
        than that is read again (AUDIT-P8 N4: a move acts only on a read made
        for it). Never called on the listener's own thread: the callers run on
        a worker."""
        cached = self._sender_mac_cached(ip, since)
        if cached:
            return cached
        found = normalise_mac(self._read_device_mac(ip, creds=False))
        cache = getattr(self, "_sender_macs", None)
        if cache is None:
            cache = self._sender_macs = {}
        if found:
            cache[ip] = (found, time.time())
        else:
            cache.pop(ip, None)
        return found

    def _identity_mismatch(self, dev, ip, found):
        """Refuse to write anything for this device, and say so once.

        One line, not one per poll: the whole point is that the device stays
        quiet until it is found again.
        """
        found_mac  = normalise_mac(found)
        stored_mac = normalise_mac(dev.pluginProps.get("mac_address", ""))
        if not self._flag_identity_bad(dev.id, ip, found_mac):
            return                          # unreadable: unknown, not wrong
        key = (dev.id, ip, found_mac)
        if key in self._identity_warned:
            return
        self._identity_warned.add(key)
        log(f"[{dev.name}] wrong device at {ip} - expected MAC {stored_mac}, found "
            f"{found_mac}. Nothing will be recorded for this device, "
            f"and no command sent to it, until it is found again by MAC. Check whether its address has changed. "
            f"If the Shelly was replaced with a new one, use Plugins -> Shelly Direct "
            f"-> Accept Replaced Shellys.",
            level="WARNING")

    def _resolve_by_mac(self, dev):
        """Find this device again by MAC and move it if it has a new address.

        Returns the address to use now, or None when the MAC is not currently
        advertised. Confirms the MAC at the new address before rewriting the
        props, so a stale advertisement cannot repeat the very fault this is
        here to prevent.
        """
        mac = normalise_mac(dev.pluginProps.get("mac_address", ""))
        if not mac:
            return None
        found = self._mdns_lookup(mac)
        if not found:
            return None
        stored = dev.pluginProps.get("ip_address", "").strip()
        if found == stored and not self._identity_bad.get(dev.id):
            return stored
        now = time.time()
        if (now - self._confirm_attempt.get(dev.id, 0)) < IDENTITY_CONFIRM_THROTTLE:
            return None
        self._confirm_attempt[dev.id] = now
        if normalise_mac(self._read_device_mac(found)) != mac:
            self.logger.debug(f"[{dev.name}] {found} did not confirm MAC {mac}")
            return None
        if found != stored:
            self._store_ip(dev, found)
            log(f"[{dev.name}] found at {found} by MAC {mac} (was {stored or 'unset'}) "
                f"- address updated")
        if not _dev_stopped(self, dev.id):      # AUDIT-P7 N2: none for a deleted device
            self._mac_verified[dev.id] = now
        self._identity_cleared(dev)
        return found

    def _try_relocate(self, dev):
        """After repeated failures, see whether the device has simply moved.

        Throttled hard, and deliberately silent: an appliance plug switched off
        at the wall between uses is absent by design, so an absent device must
        cost a dictionary lookup and no log lines at all.
        """
        now = time.time()
        if (now - self._relocate_attempt.get(dev.id, 0)) < IDENTITY_RELOCATE_THROTTLE:
            return
        self._relocate_attempt[dev.id] = now
        try:
            self._resolve_by_mac(dev)
        except Exception as exc:
            self.logger.debug(f"[{dev.name}] relocate: {exc}")

    def _learn_mac(self, dev, ip):
        """Record the MAC of a device that has none stored yet. Throttled by
        the answers only: a read that nothing answered is not stamped
        (AUDIT-P6a N3), so a device off at start learns its MAC, and gets its
        webhooks, the first time it answers rather than an interval later."""
        now = time.time()
        if (now - self._mac_verified.get(dev.id, 0)) < self.mac_verify_secs:
            return ""
        found = self._read_device_mac(ip)
        if found is None:
            return ""                       # nothing answered: try again next time
        if _dev_stopped(self, dev.id):
            return ""                       # stopped or deleted while it was asked
        self._mac_verified[dev.id] = now
        mac = normalise_mac(found)
        if not mac:
            return ""
        holder = self._mac_held_elsewhere(dev, mac)
        if holder:
            self._say_learn_refused(dev, mac, ip, holder)
            return ""
        if self._update_props(dev, {"mac_address": mac}):
            log(f"[{dev.name}] MAC {mac} recorded - this device is now identified by MAC")
        return mac

    def _mac_held_elsewhere(self, dev, mac):
        """The name of another enabled device that already has this MAC
        stored, or "". A channel of the same Shelly (same address, different
        channel) shares the MAC by right and does not count.

        Skips disabled devices and Bluetooth children (a child learns no MAC
        of its own, see _learn_mac), as _identity_record_for does. _bound_walk
        keeps the children because it needs their address, not a MAC."""
        mac  = normalise_mac(mac)
        ip   = dev.pluginProps.get("ip_address", "").strip()
        chan = str(dev.pluginProps.get("channel_id", "0") or "0").strip()
        if not mac:
            return ""
        for other in indigo.devices.iter("self"):
            if other.id == dev.id or not getattr(other, "enabled", True):
                continue
            if other.deviceTypeId in GATEWAY_CHILD_TYPES:
                continue
            if normalise_mac(other.pluginProps.get("mac_address", "")) != mac:
                continue
            o_ip   = other.pluginProps.get("ip_address", "").strip()
            o_chan = str(other.pluginProps.get("channel_id", "0") or "0").strip()
            if o_ip == ip and o_chan != chan:
                continue
            return other.name
        return ""

    def _say_learn_refused(self, dev, mac, ip, holder):
        """One warning per device and MAC: the device keeps polling its stored
        address as before, it just does not take on another device's MAC."""
        warned = getattr(self, "_learn_refused", None)
        if warned is None:
            warned = self._learn_refused = set()
        if (dev.id, mac) in warned:
            return
        warned.add((dev.id, mac))
        log(f"[{dev.name}] the Shelly at {ip} is {mac}, which is already the MAC of "
            f"{holder}, so it was not recorded for this device. Check this device's "
            f"address. It is still polled at {ip} meanwhile.", level="WARNING")

    def _target_ip(self, dev, poll=False):
        """The address to poll, or None to write nothing at all this tick.

        Identity is the MAC. Before any state or energy figure is written the
        plugin checks that the box answering on that address really is this
        device. A device with no stored MAC (older config) keeps working on its
        stored address and learns its MAC on the next successful check.

        `poll` is True from the fast poll of each device type. When a device
        that has failed three or more polls does not answer the identity read
        (below), that read IS this tick's poll: it is recorded as a failed poll
        and None is returned, so the absent device still costs one timeout.
        """
        ip         = dev.pluginProps.get("ip_address", "").strip()
        stored_mac = normalise_mac(dev.pluginProps.get("mac_address", ""))

        if self._identity_bad.get(dev.id):
            if ip and self._identity_bad_ip.get(dev.id, ip) != ip:
                # Raised for an address the device no longer has (the user has
                # corrected it): nothing is known to be wrong at the new one.
                # Check the new address on this tick, through the normal path.
                self._identity_cleared(dev)
                self._mac_verified.pop(dev.id, None)
            else:
                return self._resolve_by_mac(dev) or None
        if not ip:
            # No address at all: the MAC may still find it.
            return self._resolve_by_mac(dev) or None
        if not stored_mac:
            # Older config with no MAC: keep working on the stored address, and
            # learn the MAC so the device gets the same protection from here on.
            if self.fail_count.get(dev.id, 0) < 3:
                self._learn_mac(dev, ip)
            return ip
        now = time.time()
        returning = self.fail_count.get(dev.id, 0) >= 3
        if not returning and (now - self._mac_verified.get(dev.id, 0)) < self.mac_verify_secs:
            return ip
        # A device three or more polls deep is read for its MAC in place of
        # the poll's own first request, so the first answer after an outage
        # is checked before anything from it is written (a different Shelly
        # may have taken the address meanwhile). No answer is the failed poll.
        found = self._read_device_mac(ip)
        if found is None and returning:
            if poll:
                self._poll_failed(dev, f"no answer ({ip})")
            return None
        found_mac = normalise_mac(found)
        if not found_mac:
            # Unreachable, or an answer with no readable MAC: unknown, never
            # wrong. Let the normal poll go ahead (and fail, if it is absent).
            return ip
        if found_mac == stored_mac:
            if not _dev_stopped(self, dev.id):  # AUDIT-P7 N2: none for a deleted device
                self._mac_verified[dev.id] = now
            if returning:
                checked = getattr(self, "_return_checked", None)
                if checked is None:
                    checked = self._return_checked = {}
                checked[dev.id] = now
            self._identity_cleared(dev)
            return ip
        self._identity_mismatch(dev, ip, found)
        return self._resolve_by_mac(dev) or None

    # ---------------------------------------------------------------------------
    # Electricity price on the plug LED rings (v3.20.0)
    # ---------------------------------------------------------------------------

    def _load_price_prefs(self, prefs):
        def _num(key, default):
            try:
                return float(str(prefs.get(key, default)).strip())
            except (TypeError, ValueError):
                return float(default)
        self.price_light_enabled = as_bool(prefs.get("price_light_enabled"), False)
        def _ref(key):
            ref = str(prefs.get(key, "") or "").strip()
            return "" if ref == PRICE_NONE else ref
        self.price_rates_vars    = [_ref("price_rates_var"), _ref("price_rates_var2")]
        self.price_now_var       = _ref("price_now_var")
        self.price_cheap_below   = _num("price_cheap_below", 20)
        self.price_peak_above    = _num("price_peak_above", 30)

    def _variable_text(self, ref):
        if not ref:
            return None
        try:
            return indigo.variables[int(ref) if str(ref).isdigit() else ref].value
        except (KeyError, ValueError, TypeError):
            return None

    def _current_price(self):
        """(pence, where it came from) for right now, or (None, "").
        A price that is not a finite number is no price (finding 65)."""
        now = datetime.now(timezone.utc)
        spans, unusable = [], []
        for ref in self.price_rates_vars:
            spans += parse_rate_spans(self._variable_text(ref) or "", unusable)
        self._price_rates_unusable = (unusable[0][:40].encode("ascii", "replace").decode()
                                      if unusable else "")
        pence = price_now(spans, now)
        if pence is not None:
            return pence, "the rate list"
        raw = self._variable_text(self.price_now_var)
        try:
            value = float(str(raw).strip()) if raw not in (None, "") else None
        except ValueError:
            return None, ""
        if value is None or not math.isfinite(value):
            return None, ""
        return value, "the price variable"

    def _led_component(self, dev):
        """'pluguk_ui' / 'plugs_ui' when this device has an LED ring, else ""."""
        ip = dev.pluginProps.get("ip_address", "").strip()
        comps = self._device_components(ip) if ip else None
        for comp in LED_UI_COMPONENTS:
            if comps and comp in comps:
                return comp
        return ""

    def _start_price_light(self):
        """The tick's once-a-minute start (findings 18, 65): a new pass only
        when the last one has finished, so two can never colour or put back
        the same ring at once. A pass still running skips this minute."""
        if price_lock(self).locked():
            self.logger.debug("price light: the last pass is still running, skipped")
            return False
        threading.Thread(target=self._update_price_light, daemon=True).start()
        return True

    def _update_price_light(self):
        """Work out the price band and bring every opted-in ring up to date;
        put a ring back as it was when its device opts out. One pass at a
        time: a second one started while this runs returns at once.

        While the price is not known, an opted-in ring keeps its colour for
        PRICE_STALE_SECS (a variable being rewritten, a gap of a minute), and
        is then put back as its owner set it: no colour is better than the
        colour of a rate that may have ended hours ago (finding 65). A plug
        not opted in is never sent anything here unless it still holds a ring
        this plugin coloured (it opted out), as before."""
        lock = price_lock(self)
        if not lock.acquire(blocking=False):
            return
        try:
            band, stale = None, False
            now = time.time()
            devs = [d for d in indigo.devices.iter("self")
                    if d.deviceTypeId == "shellyRelay" and d.enabled]
            wanted_ids = {d.id for d in devs
                          if self.price_light_enabled
                          and as_bool(d.pluginProps.get("price_light"), False)}
            if self.price_light_enabled:
                pence, where = self._current_price()
                say_price_problems(self, bool(wanted_ids))
                band = price_band(pence, self.price_cheap_below, self.price_peak_above)
                if band and band != self._price_band:
                    self._log_activity(f"Electricity is at the {band} rate now "
                                       f"({pence:.1f}p a unit, from {where})")
                if band:
                    self._price_unknown_since = None
                    self._price_band, self._price_pence = band, pence
                else:
                    since = getattr(self, "_price_unknown_since", None)
                    if since is None:
                        since = self._price_unknown_since = now
                    stale = (now - since) >= PRICE_STALE_SECS
                    if stale:
                        self._price_band, self._price_pence = None, None
            put_back = []
            for dev in devs:
                wanted = dev.id in wanted_ids
                if wanted and band and self._led_applied.get(dev.id) != band:
                    if dev.states.get("deviceOnline", True):
                        self._show_price_band(dev, band)
                elif wanted and stale and dev.pluginProps.get("led_original"):
                    if dev.states.get("deviceOnline", True) and self._restore_led(dev):
                        put_back.append(dev.name)
                elif not wanted and dev.pluginProps.get("led_original"):
                    self._restore_led(dev)
            if put_back:
                log(f"The electricity price has not been known for "
                    f"{PRICE_STALE_SECS // 60} minutes, so the LED ring on "
                    f"{join_names(put_back)} is back as it was until it is.")
        except Exception as exc:
            self.logger.debug(f"price light: {exc}")
        finally:
            lock.release()

    def _led_set(self, ip, comp, leds):
        return self._rcommand(f"http://{ip}/rpc/{comp.upper()}.SetConfig",
                              params={"config": qjson({"leds": leds})})

    def _show_price_band(self, dev, band):
        comp = self._led_component(dev)
        ip   = self._target_ip(dev)
        if not comp or not ip:
            return
        try:
            if not dev.pluginProps.get("led_original"):
                cur = self._rget(f"http://{ip}/rpc/{comp.upper()}.GetConfig")
                cur.raise_for_status()
                leds = (cur.json() or {}).get("leds", {})
                keep = {"mode": leds.get("mode", "switch"),
                        "colors": {"switch:0": (leds.get("colors") or {}).get("switch:0", {})}}
                # Only if none was kept meanwhile: the first copy is the
                # ring as the owner set it.
                saved = json.dumps(keep)
                self._update_props(dev, merge=lambda props: (
                    {} if props.get("led_original") else {"led_original": saved}))
            rgb = PRICE_COLOURS[band]
            resp = self._led_set(ip, comp, {
                "mode": "switch",
                "colors": {"switch:0": {"on":  {"rgb": rgb, "brightness": 60},
                                        "off": {"rgb": rgb, "brightness": 10}}}})
            resp.raise_for_status()
            self._led_applied[dev.id] = band
            self.logger.debug(f"[{dev.name}] LED ring shows the {band} rate")
        except Exception as exc:
            self.logger.debug(f"[{dev.name}] LED ring not updated: {exc}")

    def _restore_led(self, dev):
        """Put the ring back as it was. True once it is."""
        comp = self._led_component(dev)
        ip   = self._target_ip(dev)
        if not comp or not ip:
            return False
        try:
            original = json.loads(dev.pluginProps.get("led_original") or "{}")
            if original:
                self._led_set(ip, comp, original).raise_for_status()
            self._update_props(dev, drop=("led_original",))
            self._led_applied.pop(dev.id, None)
            self._log_activity(f"[{dev.name}] LED ring put back as it was")
            return True
        except Exception as exc:
            self.logger.debug(f"[{dev.name}] LED ring not restored: {exc}")
            return False

    def menuPriceLightAllOn(self, values_dict=None, type_id=""):
        threading.Thread(target=self._set_price_light_all, args=(True,), daemon=True).start()
        return True

    def menuPriceLightAllOff(self, values_dict=None, type_id=""):
        threading.Thread(target=self._set_price_light_all, args=(False,), daemon=True).start()
        return True

    def _set_price_light_all(self, on):
        """Tick (or untick) Show Electricity Price on every plug that has an
        LED ring (v4.1.0) -- one menu item instead of a dialog per plug."""
        changed, no_ring, unasked = [], [], []
        for dev in sorted(indigo.devices.iter("self"), key=lambda d: d.name):
            if dev.deviceTypeId != "shellyRelay" or not dev.enabled:
                continue
            if as_bool(dev.pluginProps.get("price_light"), False) == on:
                continue
            if on:
                ip = dev.pluginProps.get("ip_address", "").strip()
                comps = self._device_components(ip) if ip else None
                if comps is None:
                    # Switched off or away: tick it, and the ring is coloured
                    # when it comes back if it turns out to have one.
                    unasked.append(dev.name)
                elif not any(c in comps for c in LED_UI_COMPONENTS):
                    no_ring.append(dev.name)
                    continue
            self._update_props(dev, {"price_light": on})
            changed.append(dev.name)
        if on:
            msg = (f"The LED ring now shows the electricity price on "
                   f"{count_words(len(changed), 'plug')}" + (f": {join_names(changed)}." if changed else "."))
            if no_ring:
                msg += f" {join_names(no_ring)} {'has' if len(no_ring) == 1 else 'have'} no LED ring."
            if unasked:
                msg += (f" {join_names(unasked)} could not be reached, so "
                        f"{'it shows' if len(unasked) == 1 else 'they show'} the price "
                        f"when back if {'it has' if len(unasked) == 1 else 'they have'} a ring.")
            if not self.price_light_enabled:
                msg += (" The price light is switched off in the plugin settings, so nothing "
                        "changes until it is ticked there with a price source.")
        else:
            msg = (f"The LED ring is back to normal on {count_words(len(changed), 'plug')}"
                   + (f": {join_names(changed)}." if changed else "."))
        log(msg)
        self._price_checked = 0.0          # bring the rings up to date on the next tick

    # ---------------------------------------------------------------------------
    # Switch settings held on the device (v3.20.0)
    # ---------------------------------------------------------------------------

    def _apply_switch_settings(self, dev, quiet_if_same=True):
        """Make the device's own switch settings match what Indigo asks for.
        Returns the changes sent ({} when there was nothing to do).

        Nothing at all is read or written for a device that does not have
        Manage Switch Settings ticked, and a field left blank is neither
        compared nor written. If a field holds something unusable (it reached
        the props some other way than the dialog, which refuses it), nothing
        is written to the device and one warning names the field, once per
        plugin run. It never raises: it runs by itself at device start and
        every six hours."""
        try:
            problems = switch_setting_problems(dev.pluginProps)
            if problems:
                warned = getattr(self, "_switch_setting_warned", None)
                for prop, raw in problems:
                    key = (dev.id, prop, str(raw))
                    if warned is not None:
                        if key in warned:
                            continue
                        warned.add(key)
                    log(f"[{dev.name}] {SWITCH_SETTING_FIELDS[prop][0]} is "
                        f"{ascii(raw)[:40]}, which is not a usable value. None of this "
                        f"device's switch settings will be written to the Shelly until "
                        f"it is put right in the device's settings.", level="WARNING")
                return {}
            wanted = wanted_switch_config(dev.pluginProps)
            if not wanted:
                return {}
            ip = self._target_ip(dev)
            if not ip:
                return {}
            chan = self._pref_int(dev.pluginProps, "channel_id", 0)
            cur = self._rget(f"http://{ip}/rpc/Switch.GetConfig", params={"id": chan})
            cur.raise_for_status()
            changes = switch_config_changes(cur.json() or {}, wanted)
            if not changes:
                return {}
            resp = self._rget(f"http://{ip}/rpc/Switch.SetConfig",
                              params={"id": chan, "config": qjson(changes)})
            resp.raise_for_status()
            reply = resp.json() or {}
            if "code" in reply:
                raise RuntimeError(reply.get("message", "refused"))
            log(f"[{dev.name}] set on the device: {describe_switch_config(changes)}")
            if isinstance(reply, dict) and reply.get("restart_required") is True:
                log(f"[{dev.name}] the Shelly says it must be restarted before this "
                    f"setting takes effect. The plugin does not restart it: restart "
                    f"it from the Shelly app or its web page when that suits.",
                    level="WARNING")
            return changes
        except Exception as exc:
            log(f"[{dev.name}] could not set its switch settings on the device: {exc}",
                level="WARNING")
            return {}

    # ---------------------------------------------------------------------------
    # Firmware updates from Indigo (v3.20.0)
    # ---------------------------------------------------------------------------

    FIRMWARE_WAIT        = 300    # seconds to wait for a device to come back updated
    FIRMWARE_VERSION_AGE = 21600  # seconds a running version is believed before it is read again

    def _box_devices(self, ip):
        """Every Indigo device that is a channel of the Shelly at this address.
        BLU devices store their gateway's address and are no part of it.

        Disabled devices are kept on purpose: the Shelly is shared, so a
        disabled channel's Hold Firmware and Lock Off still count (the two
        callers, _firmware_held and the Lock Off check). _link_devices is the
        list of enabled, configured mains devices the live link uses."""
        if not ip:
            return []
        return [d for d in indigo.devices.iter("self")
                if d.deviceTypeId not in GATEWAY_CHILD_TYPES
                and d.pluginProps.get("ip_address", "").strip() == ip]

    def _firmware_held(self, dev):
        """Hold Firmware is ticked on an Indigo device, but an update restarts
        the whole Shelly. A Shelly with several channels is held when any of
        its devices is, enabled or not."""
        if as_bool(dev.pluginProps.get("hold_firmware"), False):
            return True
        ip = dev.pluginProps.get("ip_address", "").strip()
        return any(as_bool(d.pluginProps.get("hold_firmware"), False)
                   for d in self._box_devices(ip))

    def _firmware_candidates(self, include_held=True):
        """One device per physical Shelly (channels share a box), mains only.
        include_held=False leaves out every Shelly that is held."""
        seen, out = set(), []
        for dev in sorted(indigo.devices.iter("self"), key=lambda d: d.name):
            if (not dev.enabled or dev.deviceTypeId in GATEWAY_CHILD_TYPES
                    or dev.deviceTypeId in PUSH_ONLY_TYPES):
                continue
            ip = dev.pluginProps.get("ip_address", "").strip()
            if not ip or ip in seen:
                continue
            seen.add(ip)
            if not include_held and self._firmware_held(dev):
                continue
            out.append(dev)
        return out

    # ── which firmware a Shelly runs, and whether a newer one is waiting ─────

    def _forget_running_version(self, ip):
        cache = getattr(self, "_fw_running", None)
        if cache is not None:
            cache.pop(ip, None)

    def _running_version(self, ip, uptime=None, mac=""):
        """The firmware version the Shelly at this address runs (the `ver` of
        Shelly.GetDeviceInfo), or None when it could not be read.

        Remembered for each Shelly, because it changes only when the Shelly
        restarts. It is read again when `uptime` (seconds since the Shelly
        started, from sys.uptime) shows a restart since it was last read,
        after FIRMWARE_VERSION_AGE, after an update from here, and when the
        device comes back online. A failed read is never remembered.

        `mac` is the device's stored MAC. The MAC from the same answer is kept
        beside the version, and a version read from a different Shelly (one
        that has taken this address) is never used: it reads as unknown, so
        it can never make an update look available."""
        cache = getattr(self, "_fw_running", None)
        if cache is None:
            cache = self._fw_running = {}
        want = normalise_mac(mac)
        now = time.time()
        hit = cache.get(ip)
        if (hit and 0 <= (now - hit[0]) < self.FIRMWARE_VERSION_AGE
                and (not want or (len(hit) > 2 and hit[2] == want))):
            known_uptime = isinstance(uptime, (int, float)) and not isinstance(uptime, bool)
            if not known_uptime or (now - uptime) < hit[0]:
                return hit[1]
        try:
            resp = self._rget(f"http://{ip}/rpc/Shelly.GetDeviceInfo", timeout=3)
            resp.raise_for_status()
            info = resp.json() or {}
            ver  = info.get("ver")
            seen = normalise_mac(info.get("mac", ""))
        except Exception as exc:
            self.logger.debug(f"running firmware of {ip}: {exc}")
            ver, seen = None, ""
        if not isinstance(ver, str) or not ver.strip():
            cache.pop(ip, None)
            return None
        if want and seen and seen != want:
            cache.pop(ip, None)
            self.logger.debug(f"running firmware of {ip}: answered by {seen}, not {want}")
            return None
        cache[ip] = (now, ver.strip(), seen or want)
        return ver.strip()

    def _firmware_offered(self, ip, sysblk, mac=""):
        """firmware_offer() for the Shelly at this address, from the `sys`
        block of its Shelly.GetStatus. The running version is asked for only
        when a stable version is listed at all, which is the only time the
        answer turns on it."""
        updates = sysblk.get("available_updates") if isinstance(sysblk, dict) else None
        offered = firmware_offer(updates, None)
        if offered is None and isinstance(updates, dict):
            offered = firmware_offer(updates, self._running_version(ip, sysblk.get("uptime"),
                                                                    mac))
        return offered

    @staticmethod
    def _firmware_state_writes(dev, offered):
        """What sysUpdateAvailable and sysUpdateVersion need, as (new, changed).

        `changed` is the batch for the states the device already has, holding
        only those that differ from what it shows now (the version is blank
        when nothing newer is waiting). `new` holds the fields for states it
        does not have yet, for the dynamic-state path to bring into being.
        That path types a state from its first value, so a blank version
        creates nothing."""
        wanted = (("sys_update_available", "sysUpdateAvailable", bool(offered)),
                  ("sys_update_version",   "sysUpdateVersion",   offered))
        new, changed = {}, []
        for raw, key, value in wanted:
            if key not in dev.states:
                if value != "":
                    new[raw] = value
            elif dev.states[key] != value:
                changed.append({"key": key, "value": value})
        return new, changed

    # ── the hand-started update ──────────────────────────────────────────────

    def _ask_for_update(self, ip):
        """Shelly.CheckForUpdate: the stable version the Shelly is offered, or
        "" for none. It makes the Shelly ask Shelly's servers, so it is only
        ever called from something a person started. Raises when the check
        failed or was refused, so a failure is never read as up to date."""
        resp = self._rget(f"http://{ip}/rpc/Shelly.CheckForUpdate")
        raise_with_reason(resp)
        info = resp.json()
        if not isinstance(info, dict):
            raise RuntimeError("its answer could not be read")
        refused = rpc_refusal(info)
        if refused:
            raise RuntimeError(refused)
        stable  = info.get("stable")
        version = stable.get("version") if isinstance(stable, dict) else None
        return version.strip() if isinstance(version, str) else ""

    def _switch_snapshot(self, ip):
        """{switch id: {"output": bool, "timer": bool}} for every switch on the
        Shelly ({} when it has none), or None when that could not be read.
        `timer` is True while one of the device's own timers is running."""
        try:
            resp = self._rget(f"http://{ip}/rpc/Shelly.GetStatus")
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            self.logger.debug(f"outputs of {ip}: {exc}")
            return None
        # Every Gen2+ status carries `sys`. Without it this is not a status,
        # and an empty answer must not be read as "no switches".
        if not isinstance(data, dict) or not isinstance(data.get("sys"), dict):
            return None
        out = {}
        for key, val in data.items():
            if not key.startswith("switch:"):
                continue
            sid = key.split(":", 1)[1]
            if not isinstance(val, dict) or not isinstance(val.get("output"), bool) \
               or not sid.isdigit():
                return None
            out[int(sid)] = {"output": val["output"],
                             "timer":  (val.get("timer_started_at") is not None
                                        or val.get("timer_duration") is not None)}
        return out

    def _put_back_refusal(self, ip, sid, was, snap, snap_at):
        """Why an output that reads different after an update must be left as
        it is, or "" when it may be put back. Every answer but "" means no
        command is sent."""
        if snap.get("timer"):
            return "one of its own timers was running when the update started"
        if not was:
            try:
                locked = any(is_locked(d)
                             and self._pref_int(d.pluginProps, "channel_id", 0) == sid
                             for d in self._box_devices(ip))
            except Exception as exc:
                self.logger.debug(f"Lock Off of {ip} switch {sid}: {exc}")
                return "whether Lock Off is ticked could not be read"
            if locked:
                return "Lock Off is ticked, so Indigo never switches it off"
        try:
            resp = self._rget(f"http://{ip}/rpc/Switch.GetConfig", params={"id": sid})
            resp.raise_for_status()
            cfg = resp.json()
        except Exception as exc:
            self.logger.debug(f"switch {sid} settings of {ip}: {exc}")
            cfg = None
        if (not isinstance(cfg, dict) or not isinstance(cfg.get("auto_off"), bool)
                or not isinstance(cfg.get("auto_on"), bool)):
            return "its settings could not be read, so it may be a relay that switches itself back"
        if cfg["auto_off"] or cfg["auto_on"]:
            return "it is set on the device to switch itself back after a time"
        sent_at = getattr(self, "_switch_cmd_at", {}).get((ip, sid))
        if sent_at is not None and sent_at >= snap_at:
            return "Indigo sent it a command while it was updating"
        if _is_stopping(self):
            return "the plugin is stopping"
        return ""

    def _put_back_outputs(self, dev, ip, before, snap_at):
        """After an update's restart, put each output back to what it was,
        where that is safe, and return one line saying what was put back and
        what was left alone and why ("" when nothing had changed).

        The restart can change an output (a Shelly set to come back on, or
        off, after a restart). But a snapshot is only a moment: a door or
        gate pulse caught while on must never be sent again, and a command
        Indigo sent since must not be undone. So an output is put back only
        when _put_back_refusal finds no reason against it, and then once,
        through _switch_set, which never sends a command twice."""
        if not before:
            return ""
        after = self._switch_snapshot(ip)
        if after is None:
            return ("Its outputs could not be read after the update, so nothing "
                    "was switched back.")
        parts = []
        for sid in sorted(before):
            what = "it" if len(before) == 1 else f"output {sid}"
            was  = before[sid]["output"]
            if sid not in after or after[sid]["output"] == was:
                continue
            now_word, was_word = ("on", "off") if not was else ("off", "on")
            why = self._put_back_refusal(ip, sid, was, before[sid], snap_at)
            if why:
                parts.append(f"The restart left {what} {now_word}, and it was {was_word} "
                             f"before the update. It was not switched back, because {why}.")
                continue
            sent = self._switch_set(ip, sid, was, dev.name)
            if sent:
                parts.append(f"The restart switched {what} {now_word}, and it was {was_word} "
                             f"before the update, so it was switched back {was_word}.")
            elif sent is REPLY_LOST:
                parts.append(f"The restart switched {what} {now_word}, and no reply came "
                             f"back to the command to switch it back {was_word}, so it "
                             f"may still be {now_word}.")
            else:
                parts.append(f"The restart switched {what} {now_word}, and it could not "
                             f"be switched back {was_word}.")
        return " ".join(parts)

    def _update_firmware(self, dev, checked=None):
        """Install the stable update on one device. Returns a sentence.

        Only ever called from something a person started (the Update Firmware
        action, or Update Firmware on All Devices). `checked` is what Update
        Firmware on All Devices' plan has just been told for this device, as
        (ip, offered version): the offer is used, and not asked for again,
        while the device is still at that address. The version the Shelly
        runs is always read here, just before the update is sent, and only
        from the device's own Shelly: the plan may be minutes old by then,
        and another Shelly may have taken the address since."""
        try:
            if (as_bool(dev.pluginProps.get("hold_firmware"), False)
                    or self._firmware_held(dev)):
                return f"{dev.name} is held, so it was left alone"
            if _is_stopping(self):
                return f"{dev.name} was not updated, because the plugin is stopping"
            ip = self._target_ip(dev)
            if not ip:
                return f"{dev.name} could not be reached"
            if checked and checked[0] == ip:
                target = checked[1]
            else:
                try:
                    target = self._ask_for_update(ip)
                except Exception as exc:
                    return (f"{dev.name} could not be checked for an update ({exc}), "
                            f"so nothing was installed")
            if not target:
                return f"{dev.name} is already up to date"
            running = self._read_running_for_update(ip, dev)
            if running is None:
                return (f"{dev.name} was not updated, because the version it runs "
                        f"could not be read")
            newer = offer_is_newer(target, running)
            if newer is None:
                return not_compared_sentence(dev.name, target, running)
            if not newer:
                return f"{dev.name} is already up to date"
            snap_at = time.monotonic()
            before  = self._switch_snapshot(ip)
            if before is None:
                return (f"{dev.name} was not updated, because its outputs could not be "
                        f"read first and so could not have been put back afterwards")
        except Exception as exc:
            return f"{dev.name} could not be updated ({exc})"
        try:
            try:
                resp = self._rget(f"http://{ip}/rpc/Shelly.Update", params={"stage": "stable"})
            except Exception as exc:
                if request_never_sent(exc):
                    return f"{dev.name} could not be updated ({exc})"
                # No reply, but the request may have arrived and the update
                # may be running: wait and judge by the version read back.
                self.logger.debug(f"[{dev.name}] no reply to Shelly.Update: {exc}")
            else:
                try:
                    raise_with_reason(resp)
                except Exception as exc:
                    return f"{dev.name} could not be updated ({exc})"
                try:
                    refused = rpc_refusal(resp.json())
                except ValueError:
                    refused = ""                 # an empty answer is the usual one
                if refused:
                    return f"{dev.name} could not be updated ({refused})"
            log(f"[{dev.name}] installing firmware {target}; it will restart")
            deadline = time.time() + self.FIRMWARE_WAIT
            ver = None
            while time.time() < deadline:
                time.sleep(10)
                if _is_stopping(self):
                    return f"{dev.name} was still updating when the plugin stopped"
                try:
                    ver = (self._rget(f"http://{ip}/rpc/Shelly.GetDeviceInfo", timeout=3)
                           .json() or {}).get("ver")
                except Exception:
                    ver = None                   # the last read decides, not an older one
                    continue
                if ver == target:
                    break
            minutes = count_words(self.FIRMWARE_WAIT // 60, "minute")
            if ver == running:
                return (f"{dev.name} is still on {running}: the Shelly took the request "
                        f"to update to {target} but had not installed it after {minutes}")
            if ver != target:
                if ver:
                    return f"{dev.name} came back on {ver}, not on {target}"
                return f"{dev.name} did not come back on {target} within {minutes}"
            note = self._put_back_outputs(dev, ip, before, snap_at)
            if note:
                log(f"[{dev.name}] {note}", level="WARNING")
            return f"{dev.name} is now on {target}"
        except Exception as exc:
            return f"{dev.name} could not be updated ({exc})"
        finally:
            self._forget_running_version(ip)

    def actionUpdateFirmware(self, action):
        try:
            dev = indigo.devices[action.deviceId]
        except KeyError:
            return
        if dev.deviceTypeId in GATEWAY_CHILD_TYPES or dev.deviceTypeId in PUSH_ONLY_TYPES:
            log(f"[{dev.name}] has no firmware of its own to update from here", level="WARNING")
            return

        def _run():
            if not self._firmware_busy.acquire(blocking=False):
                log("A firmware update is already running. Try again when it has finished.",
                    level="WARNING")
                return
            try:
                log(f"Firmware: {self._update_firmware(dev)}.")
            finally:
                self._firmware_busy.release()
        threading.Thread(target=_run, daemon=True).start()

    def actionSetFirmwareHold(self, action):
        """Tick or untick Hold Firmware on a device (v4.2.0), so it can be set
        from a script or schedule as well as the device dialog."""
        try:
            dev = indigo.devices[action.deviceId]
        except KeyError:
            return
        if dev.deviceTypeId in GATEWAY_CHILD_TYPES or dev.deviceTypeId in PUSH_ONLY_TYPES:
            log(f"[{dev.name}] has no firmware that is updated from here, so there is "
                f"nothing to hold", level="WARNING")
            return
        hold = as_bool(action.props.get("hold"), True)
        if (as_bool(dev.pluginProps.get("hold_firmware"), False) != hold
                and not self._update_props(dev, {"hold_firmware": hold})):
            # AUDIT-P7 N5: the write was refused (the plugin is stopping, or
            # the device is gone), so nothing changed and nothing is said.
            self.logger.debug(f"[{dev.name}] Hold Firmware not changed: the device "
                              f"could not be written")
            return
        log(f"[{dev.name}] firmware is {'held: Update Firmware will leave it alone' if hold else 'no longer held'}")

    def menuUpdateFirmwareAll(self, values_dict=None, type_id=""):
        def _run():
            if not self._firmware_busy.acquire(blocking=False):
                log("A firmware update is already running. Try again when it has finished.",
                    level="WARNING")
                return
            try:
                devs = self._firmware_candidates()
                plan = self._firmware_plan(devs)
                if plan is None:
                    return                      # the plugin is stopping
                update, notes = plan["update"], plan["notes"]
                # Finding 123: what will be updated and what is left alone, in
                # the log before any update is sent.
                log(self._firmware_plan_line(plan))
                results = []
                for dev in update:
                    if _is_stopping(self):
                        return
                    results.append(self._update_firmware(dev, plan["checked"].get(dev.id)))
                done = [r for r in results if " is now on " in r]
                log(f"Firmware update finished: {count_words(len(done), 'device')} updated. "
                    + " ".join(r[:1].upper() + r[1:] + "." for r in results + notes))
            finally:
                self._firmware_busy.release()
        threading.Thread(target=_run, daemon=True).start()
        return True

    def _read_running_for_update(self, ip, dev):
        """The version the Shelly runs, read afresh (not from the memory the
        timed checks use) and only from the device's own Shelly."""
        self._forget_running_version(ip)
        return self._running_version(ip, mac=dev.pluginProps.get("mac_address", ""))

    def _firmware_plan(self, devs):
        """Sort the Shellys Update Firmware on All Devices was asked to update,
        before anything is sent (finding 123). A held Shelly and one already
        marked offline are left without a request. The rest are asked which
        stable version they are offered: none, or one that is not newer than
        the version the Shelly runs, means up to date, so the plan names only
        the Shellys the update will really install on. A version that cannot
        be compared is left alone, as not checked. The update uses the offer
        read here ("checked") rather than asking for it again, and reads the
        running version again itself. Returns {"update": [devices], "held",
        "offline", "current", "unchecked": [names], "notes": [sentences for
        the finished line], "checked": {device id: (ip, offered)}}, or None
        once the plugin is stopping."""
        plan = {"update": [], "held": [], "offline": [], "current": [],
                "unchecked": [], "notes": [], "checked": {}}
        for dev in devs:
            if _is_stopping(self):
                return None
            name = dev.name
            if self._firmware_held(dev):
                plan["held"].append(name)
                plan["notes"].append(f"{name} is held, so it was left alone")
                continue
            if not dev.states.get("deviceOnline", True):
                plan["offline"].append(name)
                plan["notes"].append(f"{name} is offline, so it was left alone")
                continue
            try:
                ip = self._target_ip(dev)
            except Exception as exc:
                self.logger.debug(f"[{name}] firmware plan: {exc}")
                ip = None
            if not ip:
                plan["offline"].append(name)
                plan["notes"].append(f"{name} could not be reached")
                continue
            try:
                target = self._ask_for_update(ip)
            except Exception as exc:
                plan["unchecked"].append(name)
                plan["notes"].append(f"{name} could not be checked for an update ({exc}), "
                                     f"so nothing was installed")
                continue
            running = self._read_running_for_update(ip, dev) if target else None
            if target and running is None:
                plan["unchecked"].append(name)
                plan["notes"].append(f"{name} was not updated, because the version it "
                                     f"runs could not be read")
                continue
            newer = offer_is_newer(target, running) if target else False
            if newer is None:
                plan["unchecked"].append(name)
                plan["notes"].append(not_compared_sentence(name, target, running))
                continue
            if not newer:
                plan["current"].append(name)
                plan["notes"].append(f"{name} is already up to date")
                continue
            plan["update"].append(dev)
            plan["checked"][dev.id] = (ip, target)
        return plan

    @staticmethod
    def _firmware_plan_line(plan):
        """One Event Log line naming what Update Firmware on All Devices will
        update and what it leaves alone, and why."""
        update = [d.name for d in plan["update"]]
        if update:
            line = (f"Updating firmware on {count_words(len(update), 'Shelly', 'Shellys')}, "
                    f"one at a time, each restarting as it updates: {join_names(update)}.")
        elif plan["unchecked"]:
            # Not "no Shelly is offered newer firmware": one that could not
            # be checked may well be offered it.
            line = "Nothing will be updated."
        else:
            line = "No Shelly is offered newer firmware, so nothing will be updated."
        for key, why in (("held", "held"), ("offline", "offline or not answering"),
                         ("current", "already up to date"),
                         ("unchecked", "could not be checked")):
            names = plan[key]
            if names:
                line += f" Left alone, {why}: {join_names(names)}."
        return line

    # ---------------------------------------------------------------------------
    # BLU sensors through a gateway's BTHome component (v3.20.0)
    # ---------------------------------------------------------------------------

    BLU_STALE_HOURS_DEFAULT = 12

    def _sensor_display(self, dev):
        """Set SupportsSensorValue / SupportsOnState on a sensor type that
        reports through a native state (v4.3.0, see SENSOR_NATIVE_KIND), and
        return the device re-fetched so the caller sees the new props.

        Not a restart prop (RESTART_PROPS), so the write does not bounce the
        device. A failure leaves the device as it was and says why in debug."""
        wanted = sensor_supports_props(dev.deviceTypeId)
        if wanted is None:
            return dev
        props = dict(dev.pluginProps)
        if all(as_bool(props.get(k), not v) == v for k, v in wanted.items()):
            return dev
        try:
            self._update_props(dev, wanted)
            dev = indigo.devices[dev.id]
        except Exception as exc:
            self.logger.debug(f"[{dev.name}] could not set its display state: {exc}")
        return dev

    def _blu_sensor_display(self, dev):
        """Point the device list at a reading or at open/closed, from the
        user's choice. Indigo reads these two props to decide the display."""
        onoff = dev.pluginProps.get("display_kind", "value") == "onoff"
        props = dict(dev.pluginProps)
        if (as_bool(props.get("SupportsOnState"), False) == onoff
                and as_bool(props.get("SupportsSensorValue"), True) == (not onoff)):
            return
        self._update_props(dev, {"SupportsOnState":     onoff,
                                 "SupportsSensorValue": not onoff})
        try:
            indigo.devices[dev.id].stateListOrDisplayStateIdChanged()
        except Exception:
            pass

    def _gateway_components(self, ip):
        """Every dynamic component on a gateway, all pages."""
        comps, offset = [], 0
        while True:
            resp = self._rget(f"http://{ip}/rpc/Shelly.GetComponents",
                              params={"dynamic_only": "true", "offset": offset})
            resp.raise_for_status()
            data = resp.json() or {}
            page = data.get("components", []) or []
            comps += page
            offset += len(page)
            if not page or offset >= int(data.get("total", 0) or 0):
                return comps

    def _obj_name_map(self, ip, obj_ids):
        """{obj_id: name} as the gateway itself names BTHome objects."""
        known = self._obj_names.setdefault(ip, {})
        kinds = self._obj_names.setdefault(f"{ip}#type", {})
        missing = sorted({o for o in obj_ids if o not in known})
        if missing:
            try:
                resp = self._rget(f"http://{ip}/rpc/BTHome.GetObjectInfos",
                                  params={"obj_ids": qjson(missing)})
                for obj in (resp.json() or {}).get("objects", []) or []:
                    known[int(obj.get("obj_id"))] = str(obj.get("obj_name", ""))
                    kinds[int(obj.get("obj_id"))] = str(obj.get("type", ""))
            except Exception as exc:
                self.logger.debug(f"BTHome object names from {ip}: {exc}")
        return known

    def _blu_sensor_readings(self, comps, bthome_id):
        """(device status, [(obj_id, value, component id)]) for one BTHome device."""
        dev_key = f"bthomedevice:{bthome_id}"
        dev_comp = next((c for c in comps if c.get("key") == dev_key), None)
        if dev_comp is None:
            return None, []
        addr = str((dev_comp.get("config") or {}).get("addr", "")).lower()
        readings = []
        for c in comps:
            if not str(c.get("key", "")).startswith("bthomesensor:"):
                continue
            cfg = c.get("config") or {}
            if str(cfg.get("addr", "")).lower() != addr:
                continue
            val = (c.get("status") or {}).get("value")
            if val is None:
                continue
            try:
                readings.append((int(cfg.get("obj_id")), val, int(c["key"].split(":")[1])))
            except (TypeError, ValueError):
                continue
        return dev_comp.get("status") or {}, readings

    def _poll_blu_sensor(self, dev):
        # The sensor has no address or MAC of its own; its gateway does, and
        # the gateway's own device record carries the identity check.
        ip = dev.pluginProps.get("ip_address", "").strip()
        if not ip:
            return
        bthome_id = self._pref_int(dev.pluginProps, "bthome_id", 0)
        try:
            comps = self._gateway_components(ip)
        except requests.exceptions.ConnectionError:
            self._poll_failed(dev, f"no route to gateway {ip}")
            return
        except requests.exceptions.Timeout:
            self._poll_failed(dev, f"gateway {ip} timed out")
            return
        except Exception as exc:
            self._poll_failed(dev, f"gateway {ip}: {exc}")
            return
        _note_polled(self, dev.id)
        status, readings = self._blu_sensor_readings(comps, bthome_id)
        if status is None:
            # Warned once, then quiet until it changes or clears (poll_error).
            poll_error(self, dev, f"the gateway at {ip} has no BTHome device {bthome_id}",
                       "Plugins -> Shelly Direct -> Show BLU Devices on Gateways lists them")
            return
        names = self._obj_name_map(ip, [o for o, _v, _c in readings])
        onoff = dev.pluginProps.get("display_kind", "value") == "onoff"
        kv, extra = [], {}
        for obj_id, value, _cid in readings:
            name = names.get(obj_id, f"object{obj_id}")
            # One reading that is not a number (or is null) is skipped by
            # itself; it used to abort the whole sensor's update.
            try:
                if value is None or isinstance(value, (dict, list)):
                    raise ValueError("no value")
                if name == "temperature":
                    kv.append({"key": "temperature", "value": float(value), "uiValue": f"{float(value):.1f} C"})
                    if not onoff:
                        kv.append({"key": "sensorValue", "value": float(value), "uiValue": f"{float(value):.1f} C"})
                elif name == "humidity":
                    kv.append({"key": "humidity", "value": float(value), "uiValue": f"{float(value):.0f} %"})
                elif name == "illuminance":
                    kv.append({"key": "illuminance", "value": float(value), "uiValue": f"{float(value):.0f} lux"})
                    if not onoff and not any(k["key"] == "sensorValue" for k in kv):
                        kv.append({"key": "sensorValue", "value": float(value), "uiValue": f"{float(value):.0f} lux"})
                elif name == "distance_mm":
                    kv.append({"key": "distance", "value": float(value), "uiValue": f"{float(value):.0f} mm"})
                    if not onoff and not any(k["key"] == "sensorValue" for k in kv):
                        kv.append({"key": "sensorValue", "value": float(value), "uiValue": f"{float(value):.0f} mm"})
                elif name == "rotation":
                    kv.append({"key": "rotation", "value": float(value)})
                elif name == "battery":
                    kv.append({"key": "battery", "value": int(value), "uiValue": f"{int(value)}%"})
                elif name in ("motion", "window", "door", "opening", "occupancy", "moisture"):
                    kv.append({"key": "onOffState", "value": bool(value)})
                else:
                    extra[name or f"object{obj_id}"] = value
            except (TypeError, ValueError, OverflowError):
                self.logger.debug(f'[{dev.name}] BLU reading {name} skipped: {value!r}')
        rssi = Plugin._get_total_wh(status, "rssi")
        if rssi is not None:
            kv.append({"key": "rssi", "value": int(rssi)})
        battery = Plugin._get_total_wh(status, "battery")
        if battery is not None and not any(k["key"] == "battery" for k in kv):
            kv.append({"key": "battery", "value": int(battery),
                       "uiValue": f"{int(battery)}%"})
        raw_ts  = status.get("last_updated_ts")
        seen_ts = Plugin._get_total_wh(status, "last_updated_ts")
        ts_unreadable = raw_ts is not None and seen_ts is None
        if seen_ts:
            try:
                kv.append({"key": "lastReport",
                           "value": datetime.fromtimestamp(seen_ts).strftime("%d-%m-%Y %H:%M")})
            except (OverflowError, OSError, ValueError):
                seen_ts, ts_unreadable = None, True
        if not onoff:
            kv = [k for k in kv if k["key"] != "onOffState"]
        else:
            kv = [k for k in kv if k["key"] != "sensorValue"]
        if kv:
            # The gateway answers for a sensor that has itself gone quiet, so
            # this write runs on every poll of an "unreachable" sensor: the
            # error is kept, and _mark_online below clears it when it is over.
            write_states_keeping_error(dev, kv)
        if extra:
            self._capture_unhandled_fields(dev, extra)
        hours = self._pref_int(self.pluginPrefs, "battery_stale_hours", self.BLU_STALE_HOURS_DEFAULT)
        if ts_unreadable:
            # When the sensor last reported is not known, so it is neither
            # called online nor offline from this reading.
            self.logger.debug(f'[{dev.name}] last report time {raw_ts!r} unreadable - '
                              f'online state left as it was')
        elif seen_ts and (time.time() - float(seen_ts)) > hours * 3600:
            self._mark_offline(dev, f"no report from the sensor for over {hours} hours")
        else:
            self._mark_online(dev)

    def menuListBluDevices(self, values_dict=None, type_id=""):
        """Log every BTHome device each gateway knows, with its readings, so a
        BLU button or sensor can be set up without the gateway's web page."""
        def _run():
            gateways = {}
            for dev in indigo.devices.iter("self"):
                if dev.deviceTypeId in GATEWAY_CHILD_TYPES or not dev.enabled:
                    continue
                ip = dev.pluginProps.get("ip_address", "").strip()
                if ip:
                    gateways.setdefault(ip, dev.name)
            found = 0
            for ip, name in sorted(gateways.items()):
                comps = self._device_components(ip) or set()
                if "bthome" not in comps:
                    continue
                try:
                    dyn = self._gateway_components(ip)
                except Exception as exc:
                    log(f"[{name}] could not list its BLU devices: {exc}", level="WARNING")
                    continue
                devices = [c for c in dyn if str(c.get("key", "")).startswith("bthomedevice:")]
                if not devices:
                    log(f"[{name}] ({ip}) is a BLU gateway with nothing paired yet")
                    continue
                for c in devices:
                    found += 1
                    bid = c["key"].split(":")[1]
                    cfg = c.get("config") or {}
                    _st, readings = self._blu_sensor_readings(dyn, bid)
                    names = self._obj_name_map(ip, [o for o, _v, _c in readings])
                    what = join_names(sorted({names.get(o, str(o)) for o, _v, _c in readings}))
                    log(f"[{name}] ({ip}) BTHome device {bid}: "
                        f"\"{cfg.get('name') or 'unnamed'}\" {cfg.get('addr', '')}"
                        + (f" - reports {what}" if what else ""))
            if not found:
                log("No BLU devices found. A Gen 3, Gen 4 or Pro Shelly pairs them from "
                    "its own web page (Components -> Add BTHome device).")
        threading.Thread(target=_run, daemon=True).start()
        return True

    # ---------------------------------------------------------------------------
    # Live connection (v4.0.0) -- see ShellyLink
    # ---------------------------------------------------------------------------

    def _link_capable(self):
        """Live links need the websockets package. v4.8.0: a Shelly with a
        password keeps its live link too (the link answers the Shelly's
        challenge itself, ShellyLink._session); until then a password set in
        the plugin switched every live link off."""
        if not self.live_connection:
            return False
        if getattr(self, "_websockets_too_old", None):
            return False       # said once at start; every connect would fail
        try:
            import websockets.sync.client  # noqa: F401
            return True
        except ImportError:
            return False

    def _check_websockets_version(self):
        """At start, and after a Configure save (AUDIT-P7 N1: the save can
        switch the live connection on, or clear the Shelly user name): when
        the websockets Python finds is older than the live link needs, say
        so once a run, plainly, and keep polling. Nothing is
        installed, upgraded or deleted. Returns the version found when it is
        too old, else None (not installed, unreadable, new enough, or the live
        connection is not in use)."""
        self._websockets_too_old = None
        if not self.live_connection:
            return None
        try:
            import websockets
        except ImportError:
            return None        # _manage_links says it is missing
        found = str(getattr(websockets, "__version__", "") or "")
        ver = version_tuple(found)
        if ver is None or ver >= WEBSOCKETS_MIN:
            return None
        self._websockets_too_old = found
        if getattr(self, "_websockets_said", None) == found:
            return found       # said already this run (a Configure save checks again)
        self._websockets_said = found
        need = ".".join(str(n) for n in WEBSOCKETS_MIN)
        where = os.path.dirname(os.path.dirname(getattr(websockets, "__file__", "") or ""))
        found_in = f" in {where}" if where else ""
        log(f"The live connection needs version {need} or newer of the websockets "
            f"Python package, but Python found version {found}{found_in}. Devices are "
            "polled instead, as they were before the live connection. To fix it, "
            "delete the file ending '-pip-install-log-success.txt' in the plugin's "
            "Contents/Packages folder and restart the plugin, so Indigo installs the "
            "newer version. If the old copy is not in that folder, update websockets "
            "where it is.", level="WARNING")
        return found

    def _link_devices(self, ip):
        """This plugin's enabled mains devices at one address (channels share it).

        Enabled and configured only, because a link serves devices that are
        running. _box_devices lists every channel, disabled ones too, for
        settings that belong to the whole Shelly (Hold Firmware, Lock Off)."""
        return [d for d in indigo.devices.iter("self")
                if d.enabled and d.configured
                and d.deviceTypeId in LINK_COMPONENTS
                and d.pluginProps.get("ip_address", "").strip() == ip]

    def _manage_links(self):
        """Start a link for every Shelly that should have one, stop the rest."""
        if _is_stopping(self):
            return
        wanted = set()
        if self._link_capable():
            for dev in indigo.devices.iter("self"):
                if (dev.enabled and dev.configured and dev.deviceTypeId in LINK_COMPONENTS
                        and dev.id not in self._dup_ids_cached()):
                    ip = dev.pluginProps.get("ip_address", "").strip()
                    if ip and not self._link_held_off(ip):
                        wanted.add(ip)
        elif (self.live_connection
              and not getattr(self, "_websockets_too_old", None)
              and not self._link_warned_import()):
            log("The live connection needs the websockets package, which is not "
                "installed yet. Devices are polled meanwhile; restart the plugin once "
                "Indigo has installed requirements.txt.", level="WARNING")
        for ip in list(self._links):
            if ip not in wanted:
                self._links.pop(ip).stop()
        for ip in sorted(wanted - set(self._links)):
            link = ShellyLink(self, ip, secure=ip in self._https_hosts)
            self._links[ip] = link
            link.start()

    # -- the live link and a Shelly's password (v4.8.0) ----------------------

    def _link_sign_in(self, ip):
        """(user, password, stored MACs) for the live link to answer this
        Shelly's challenge with, or None when no password is set for it.
        Called on the link's thread at the start of each session, so a
        changed password is used from the next connection."""
        pair = sign_in_for(self, ip, None)
        if not pair:
            return None
        macs = [d.pluginProps.get("mac_address", "") for d in self._link_devices(ip)]
        return pair[0], pair[1], macs

    def _link_fingerprint(self, ip):
        pair = sign_in_for(self, ip, None)
        return sign_in_fingerprint(*pair) if pair else ""

    def _link_auth_refused(self, ip, reason):
        """Called on the link's thread when its session ends for want of a
        password that works. The link is not tried again until the password
        set for that Shelly changes or LINK_AUTH_RETRY_SECS pass; the devices
        are polled meanwhile, which signs in over HTTP as before. Said once
        per address and password, never with the password."""
        if _is_stopping(self):
            return
        refused = getattr(self, "_link_refused", None)
        if refused is None:
            refused = self._link_refused = {}
        try:
            fingerprint = self._link_fingerprint(ip)
        except Exception:
            fingerprint = ""
        earlier = refused.get(ip)
        refused[ip] = (time.time(), fingerprint, reason)
        if earlier is not None and earlier[1] == fingerprint and earlier[2] == reason:
            return
        names = join_names(sorted(d.name for d in self._link_devices(ip))) or ip
        if reason == "no password":
            text = (f"The Shelly at {ip} ({names}) has a password set, and none is set for "
                    f"it in Indigo, so it has no live connection and every reading of it "
                    f"fails. Put its password in the device's Password field, or in the "
                    f"plugin's Configure dialog if all your Shellys share one.")
        elif reason == "another shelly":
            text = (f"The Shelly at {ip} ({names}) asked for a password in the name of a "
                    f"different Shelly, so the password was not sent and the live "
                    f"connection is off. The poll checks which Shelly is there.")
        else:
            text = (f"The Shelly at {ip} ({names}) refused the password for its live "
                    f"connection. The device is polled instead. Check the password set "
                    f"for it in Indigo; the live connection is tried again in an hour, or "
                    f"as soon as the password is changed.")
        log(text, level="WARNING")

    def _link_held_off(self, ip, now=None):
        """True while a refused live link should not be tried again."""
        refused = getattr(self, "_link_refused", None)
        held = refused.get(ip) if refused else None
        if held is None:
            return False
        now = time.time() if now is None else now
        if (0 <= now - held[0] < LINK_AUTH_RETRY_SECS
                and self._link_fingerprint(ip) == held[1]):
            return True
        refused.pop(ip, None)
        return False

    def _link_warned_import(self):
        warned = "__import__" in self._link_warned
        self._link_warned.add("__import__")
        return warned

    def _link_up(self, ip):
        """Called on the link's own thread. liveConnection is NOT written here:
        _sync_live_states writes it from the plugin's thread on the next tick,
        so one thread owns the state and a drop that mends itself inside a tick
        costs SQL Logger nothing."""
        self.logger.debug(f"live link to {ip} is up")

    def _link_down(self, ip):
        """Polling resumes its normal pace on its own: _link_live_for says no.
        The status the link held for its devices is dropped: it is from before
        the drop, and the next link starts from its own full status. Its
        devices are polled on the next tick rather than when their interval
        comes round: while the link was live the last poll can be up to
        LINK_POLL_INTERVAL old, and the readings shown came from the link."""
        self.logger.debug(f"live link to {ip} dropped, polling at the normal pace")
        if _is_stopping(self):
            return
        try:
            polled = getattr(self, "last_polled", None)
            for dev in self._link_devices(ip):
                self._forget_link_status(dev.id)
                if (polled is not None and dev.id in polled
                        and not _dev_stopped(self, dev.id)):
                    polled[dev.id] = 0      # poll on the next tick
                    # AUDIT-P7 N9: a stop on Indigo's thread at this instant
                    # marks the device before it drops the record, so a
                    # record put back after that drop is taken out again.
                    if _dev_stopped(self, dev.id):
                        polled.pop(dev.id, None)
        except Exception as exc:
            self.logger.debug(f"live link {ip}: held status not dropped: {exc}")

    def _forget_link_status(self, dev_id):
        """Drop the status the live link holds for a device, any delta
        waiting to be applied from it, and when it last wrote one."""
        for name in ("_link_status", "_link_dirty", "_link_applied"):
            held = getattr(self, name, None)
            if held is not None:
                held.pop(dev_id, None)
        waiting = getattr(self, "_link_poll_waiting", None)
        if waiting is not None:
            waiting.discard(dev_id)

    def _link_live_for(self, dev, now=None):
        if dev.id in (getattr(self, "_link_wrong", None) or {}):
            return False      # the link hears a different Shelly than this device
        link = self._links.get(dev.pluginProps.get("ip_address", "").strip())
        return bool(link and link.live(now))

    # -- liveConnection (v4.5.0) ---------------------------------------------
    # The fact has one owner, ShellyLink.live(). Nothing below keeps a copy:
    # the device state is compared with the link and written only when the two
    # differ, so they cannot drift and a steady link writes nothing.

    def _live_wanted(self, dev, now=None):
        """What liveConnection should read for this device right now."""
        return bool(dev.enabled and dev.configured
                    and dev.deviceTypeId in LINK_COMPONENTS
                    and self._link_live_for(dev, now))

    def _sync_live_state(self, dev, now=None, stopped=False):
        """Bring one device's liveConnection into line with its link. Returns
        True when it wrote. A type that cannot hold a link has no such state
        and is never written. clearErrorState=False: a device shown in error
        (a failed command, say) must not be cleared by a link coming up.

        `stopped` is deviceStopComm: it writes False even while the plugin
        stops, because Indigo makes that call itself, over a connection it is
        still using, before shutdown() (plugin_base._pre_shutdown). Every other
        caller writes nothing once the plugin is stopping (v4.3.5).

        A device with no liveConnection state at all is written only when it is
        enabled and configured, i.e. deviceStartComm has refreshed its state
        list. One that was disabled before 4.5.0 has never been started since,
        and a write to a state it does not have would be an Error in the Event
        Log on every tick."""
        if dev.deviceTypeId not in LINK_COMPONENTS:
            return False
        if _is_stopping(self) and not stopped:
            return False
        try:
            with self._live_lock:
                wanted = False if stopped else self._live_wanted(dev, now)
                shown = dev.states.get(LIVE_STATE)     # None on a device that pre-dates it
                if isinstance(shown, bool) and shown == wanted:
                    return False
                if shown is None and (stopped or not (dev.enabled and dev.configured)):
                    return False
                dev.updateStateOnServer(LIVE_STATE, wanted, uiValue=LIVE_UI[wanted],
                                        clearErrorState=False)
                return True
        except Exception as exc:
            self.logger.debug(f"[{getattr(dev, 'name', '?')}] {LIVE_STATE} not written: {exc}")
            return False

    def _sync_live_states(self, now=None):
        """Every tick, on the plugin's own thread: each link-capable device,
        disabled ones included (a disabled device reads not connected)."""
        if _is_stopping(self):
            return
        for dev in indigo.devices.iter("self"):
            self._sync_live_state(dev, now)

    def _live_report(self, now=None):
        """(connected, not connected) names of the enabled devices that can
        hold a link -- the same answer the liveConnection state is written from."""
        up, down = [], []
        for dev in indigo.devices.iter("self"):
            if dev.deviceTypeId in LINK_COMPONENTS and dev.enabled and dev.configured:
                (up if self._live_wanted(dev, now) else down).append(dev.name)
        return sorted(up), sorted(down)

    def _link_identity_ok(self, ip, msg, devs):
        """True when the frame comes from the Shelly at least one of these
        devices is (or from one that cannot be checked: no MAC in the frame,
        or none stored).

        A device whose stored MAC is a DIFFERENT one is not flagged here and
        nothing is said in the Event Log. It is marked so the link reads not
        live for it (liveConnection False, normal poll pace, webhooks used),
        and its last identity check is forgotten, so the poll gate reads the
        MAC at its address on its next poll and, if it is really another
        Shelly, flags it and says so through the one existing path."""
        src_mac = mac_from_instance(msg.get("src", ""))
        if not src_mac:
            self._link_warned.discard(ip)
            return True
        wrong = getattr(self, "_link_wrong", None)
        if wrong is None:
            wrong = self._link_wrong = {}
        verified = getattr(self, "_mac_verified", None)
        accepted = False
        for dev in devs:
            stored = normalise_mac(dev.pluginProps.get("mac_address", ""))
            if not stored or stored == src_mac:
                wrong.pop(dev.id, None)
                accepted = True
            elif wrong.get(dev.id) != src_mac:
                wrong[dev.id] = src_mac
                if verified is not None:
                    verified.pop(dev.id, None)
                # What the link held for it came from that other Shelly, or
                # from before: never lay a later frame over it.
                for held in (getattr(self, "_link_status", None),
                             getattr(self, "_link_dirty", None)):
                    if held is not None:
                        held.pop(dev.id, None)
        if accepted:
            self._link_warned.discard(ip)
            return True
        if ip not in self._link_warned:
            self._link_warned.add(ip)
            self.logger.debug(f"live link {ip}: frames come from {src_mac}, not the "
                              f"Shelly its devices are; not counted, the poll checks it")
        return False

    def _on_link_message(self, ip, msg):
        """Route one message from a live link (called on the link's thread).

        Returns False when the frame was not accepted (no device of this plugin
        at the address, or it comes from a different Shelly than they are), so
        the link does not count it as being live; True otherwise."""
        if _is_stopping(self):
            return False
        accepted = False
        try:
            devs = self._link_devices(ip)
            if not devs or not self._link_identity_ok(ip, msg, devs):
                return False
            accepted = True
            wrong = getattr(self, "_link_wrong", None) or {}
            devs  = [d for d in devs if d.id not in wrong]
            now = time.time()
            if isinstance(msg.get("result"), dict):          # full status (keepalive)
                status = msg["result"]
                for dev in devs:
                    chan = self._pref_int(dev.pluginProps, "channel_id", 0)
                    for comp in link_components(dev.deviceTypeId, chan):
                        if comp in status and isinstance(status[comp], dict):
                            self._link_status[dev.id] = dict(status[comp])
                            break
                    if dev.deviceTypeId == "shellyRelay" and dev.id in self._link_status:
                        self._link_dirty[dev.id] = 0.0       # apply on the next tick
                        waiting = getattr(self, "_link_poll_waiting", None)
                        if waiting is not None:
                            waiting.discard(dev.id)          # deltas apply over it now
                    else:
                        self._mark_online(dev, polled=False)
                return True
            method = msg.get("method")
            params = msg.get("params") or {}
            if method in ("NotifyStatus", "NotifyFullStatus"):
                for dev in devs:
                    chan = self._pref_int(dev.pluginProps, "channel_id", 0)
                    for comp in link_components(dev.deviceTypeId, chan):
                        delta = params.get(comp)
                        if not isinstance(delta, dict):
                            continue
                        if dev.deviceTypeId == "shellyRelay" and dev.id not in self._link_status:
                            # No full status held for this relay (a new link,
                            # one that dropped, or a Shelly just accepted as a
                            # replacement): there is nothing true to lay the
                            # delta over, and an older copy must never be used.
                            # Nothing is kept from it. A switch change is
                            # written from this frame's own fields alone (a
                            # field it does not carry is never written), and
                            # anything else waits for a poll, queued now, and
                            # for the link's own full status.
                            if "output" in delta:
                                self._link_dirty.pop(dev.id, None)
                                self._link_applied.pop(dev.id, None)
                                self._apply_relay_status(dev, dict(delta), polled=False)
                            else:
                                # One poll until the full status arrives, not
                                # one per delta window (AUDIT-P6a N6).
                                waiting = getattr(self, "_link_poll_waiting", None)
                                if waiting is None:
                                    waiting = self._link_poll_waiting = set()
                                if dev.id not in waiting:
                                    waiting.add(dev.id)
                                    self._link_dirty.setdefault(dev.id, now)
                            break
                        self._link_status[dev.id] = merge_status(self._link_status.get(dev.id), delta)
                        if dev.deviceTypeId == "shellyRelay" and "output" in delta:
                            # A switch changing is applied at once; power alone waits.
                            # The power readings written with it are only those
                            # this frame carries: the merged copy's are from
                            # before the switch moved. And the change does not
                            # count as this device's pushed write, so the power
                            # that follows it is written on the next tick, not
                            # up to LINK_APPLY_INTERVAL later.
                            self._link_dirty.pop(dev.id, None)
                            self._link_applied.pop(dev.id, None)
                            view = {k: v for k, v in self._link_status[dev.id].items()
                                    if k not in LINK_FRAME_ONLY or k in delta}
                            self._apply_relay_status(dev, view, polled=False)
                        else:
                            self._link_dirty.setdefault(dev.id, now)
                # v4.4.0: a switch-type input changing (its state is a bool;
                # a button input's is null and arrives as btn_down / btn_up).
                for comp, delta in params.items():
                    if (str(comp).startswith("input:") and isinstance(delta, dict)
                            and isinstance(delta.get("state"), bool)):
                        try:
                            inp = int(str(comp).split(":", 1)[1])
                        except ValueError:
                            continue
                        self._link_input_edge(devs, ip, inp, delta["state"], via="Shelly")
            elif method == "NotifyEvent":
                for event in params.get("events", []) or []:
                    self._link_event(devs, event, ip)
        except Exception as exc:
            self.logger.debug(f"live link {ip}: message not applied: {exc}")
        return accepted

    def _link_event(self, devs, event, ip=None):
        """A button press pushed over the live link -> the same trigger the
        webhook used to fire (the webhook is ignored while the link is live).
        v4.4.0: btn_down / btn_up also set a Gen 4 device's input state."""
        comp  = str(event.get("component", ""))
        raw   = str(event.get("event", ""))
        if ip and raw in ("btn_down", "btn_up") and comp.startswith("input:"):
            try:
                self._link_input_edge(devs, ip, int(comp.split(":")[1]), raw == "btn_down")
            except (IndexError, ValueError):
                pass
            return
        press = _PRESS_WORDS.get(raw)
        if not comp.startswith("input:") or not press:
            return
        try:
            inp = int(comp.split(":")[1])
        except (IndexError, ValueError):
            return
        for dev in devs:
            if dev.deviceTypeId not in INPUT_TYPES:
                continue
            if (dev.deviceTypeId == "shellyRelay"
                    and self._pref_int(dev.pluginProps, "channel_id", 0) != 0):
                continue          # the input belongs to the channel 0 device
            self._log_activity(f'[live] "{dev.name}" input{inp} {press}_press')
            self._fire_trigger("inputButtonPress", dev.id,
                               {"input_id": str(inp), "press_type": press})
            return

    def _apply_link_updates(self, now):
        """Write pushed readings at most every LINK_APPLY_INTERVAL seconds per
        device. A relay is written from the merged status; other types are
        polled, since their states come from several calls."""
        if _is_stopping(self):
            return
        for dev_id, first in list(self._link_dirty.items()):
            if (now - self._link_applied.get(dev_id, 0)) < LINK_APPLY_INTERVAL:
                continue
            self._link_dirty.pop(dev_id, None)
            self._link_applied[dev_id] = now
            try:
                dev = indigo.devices[dev_id]
            except KeyError:
                continue
            if not dev.enabled:
                continue
            try:
                if dev.deviceTypeId == "shellyRelay" and dev_id in self._link_status:
                    self._apply_relay_status(dev, self._link_status[dev_id], polled=False)
                else:
                    self._poll_device(dev)
            except Exception as exc:
                self.logger.debug(f"[{dev.name}] pushed update not applied: {exc}")

    def _poll_device(self, dev):
        if _is_stopping(self) or _dev_stopped(self, dev.id):
            return
        dispatch = {
            "shellyRelay":  self._poll_relay,
            "shellyUni":    self._poll_uni,
            "shellyCover":  self._poll_cover,
            "shellyDimmer": self._poll_dimmer,
            "shellyI4":     self._poll_i4,
            "shellyEM":     self._poll_em,
            "shellyPM":     self._poll_pm,
            "shellyRGBW":   self._poll_rgbw,
            "shellyBluSensor": self._poll_blu_sensor,
        }
        fn = dispatch.get(dev.deviceTypeId)
        if not fn:
            return      # push-only types (shellyHT, shellySmoke, shellyFlood) are not polled
        # AUDIT-P7 N3: the device's run as this poll begins. A stop-then-start
        # while the read is under way (an address change) moves the run on,
        # and _dev_stopped then refuses every write this poll would make.
        runs = getattr(self, "_dev_runs", None)
        key  = (id(self), dev.id)
        held = getattr(_POLL_RUN, "runs", None)
        if held is None:
            held = _POLL_RUN.runs = {}
        outer = held.get(key)
        if runs is not None and outer is None:
            held[key] = runs.get(dev.id, 0)
        try:
            fn(dev)
        finally:
            if outer is None:
                held.pop(key, None)

    def _poll_relay(self, dev):
        ip         = self._target_ip(dev, poll=True)
        addon_temp = dev.pluginProps.get("addon_temp", False)
        chan       = self._pref_int(dev.pluginProps, "channel_id", 0)
        # Identity gate (v3.16.0): None means the box at that address is not
        # this device, or the device cannot be located - write nothing.
        if not ip:
            return
        try:
            resp = self._rget(f"http://{ip}/rpc/Switch.GetStatus?id={chan}")
            resp.raise_for_status()
            data = resp.json()
            self._apply_relay_status(dev, data, ip=ip if addon_temp else None)
            _note_polled(self, dev.id)
            self._poll_inputs(dev, ip)          # v4.4.0, Gen 4 only, never raises

        except requests.exceptions.ConnectionError:
            self._poll_failed(dev, f"no route to {ip}")
        except requests.exceptions.Timeout:
            self._poll_failed(dev, f"timed out ({ip})")
        except Exception as exc:
            poll_error(self, dev, "poll error", exc)

    def _apply_relay_status(self, dev, data, ip=None, polled=True):
        """Write one switch component's status into the device -- from a poll
        or from the live connection (v4.0.0). `ip` is given only when the
        add-on temperature probe should be read as well. `polled` is False for
        the live link: only a poll that answered clears a poll error.
        Nothing is written for a device stopped or deleted meanwhile."""
        if _dev_stopped(self, dev.id):
            return
        has_pm   = dev.pluginProps.get("has_pm", True)
        kv       = []
        mirror   = {}
        # A status with no "output" (a pushed power-only update merged before
        # the first full status, or a short reply) says nothing about the
        # switch: onOffState, who switched it and the trigger are left alone,
        # and the readings it does carry are still written. It used to read a
        # missing "output" as off.
        output = data.get("output")
        if isinstance(output, bool):
            on_state = output
            kv.append({"key": "onOffState", "value": on_state})
            mirror["on"] = str(on_state)

            # v3.20.0: who switched it. Written only when it changes, so SQL
            # Logger gets a row per change and not one per poll.
            prev_on = dev.states.get("onOffState")
            forced  = self._switch_changed.pop(dev.id, False)
            moved   = forced or (prev_on is not None and bool(prev_on) != on_state)
            who = switch_source_label(data.get("source"), data.get("tag"))
            if who and who != dev.states.get("lastChangedBy"):
                kv.append({"key": "lastChangedBy", "value": who})
            if not moved:
                note_relay_state(self, dev, on_state)
            elif not relay_change_is_new(self, dev, on_state, forced):
                moved = False          # the other thread has reported this change
            if moved and who and who != "Indigo":
                gap = reading_gap_note(self, dev)
                self._log_activity(f'"{dev.name}" turned {"on" if on_state else "off"} '
                                   f'by {who}{gap}')
                self._fire_trigger("switchedOutsideIndigo", dev.id, {"who": who})
        elif output is not None:
            self.logger.debug(f'[{dev.name}] switch output {output!r} is not true or '
                              f'false - the switch state is left as it was')

        if has_pm:
            # v3.14: instantaneous readings are written only when PRESENT —
            # a partial response used to fabricate 0 W / 0 V readings (the
            # non-energy edition of the v3.6 phantom-zero class).
            watts   = self._get_total_wh(data, "apower")
            voltage = self._get_total_wh(data, "voltage")
            current = self._get_total_wh(data, "current")
            temp_c  = self._get_total_wh(data.get("temperature") or {}, "tC")

            if watts is not None:
                kv.append({"key": "powerWatts", "value": watts,
                           "uiValue": f"{watts:.1f} W"})
                mirror["watts"] = f"{watts:.1f}"
            if voltage is not None:
                kv.append({"key": "voltage", "value": voltage,
                           "uiValue": f"{voltage:.1f} V"})
            if current is not None:
                kv.append({"key": "currentAmps", "value": current,
                           "uiValue": f"{current:.3f} A"})
            if temp_c is not None:
                kv.append({"key": "deviceTempC", "value": temp_c,
                           "uiValue": f"{temp_c:.1f} C"})

            # Energy is cumulative — only update from a REAL reading. A missing
            # aenergy.total (partial response, mid-reboot) must not fabricate a 0,
            # which would zero the baseline and corrupt today/month kWh.
            total_wh = Plugin._energy_wh(data.get("aenergy") or {}, "total")
            if total_wh is not None:
                figures = self._calc_energy(dev.id, total_wh, max_w=RESET_CLIMB_MAX_W)
                today_kwh, month_kwh = figures
                kv += energy_state_list(today_kwh, month_kwh)
                kv += energy_date_list(dev.states, today_kwh,
                                       energy_figures_day(self, dev.id, figures))
                if today_kwh is not None:
                    mirror["kwh_today"] = f"{today_kwh:.4f}"
            else:
                self.logger.debug(f'[{dev.name}] no aenergy.total this poll — energy preserved')

            self._check_power_alert(dev, watts)

        if polled:
            # Finding 156: only a poll's reply is a whole status, where no
            # `errors` list means none. A pushed update may simply leave it out.
            kv += device_errors_list(self, dev, data)

        if ip:
            try:
                tr = self._rget(f"http://{ip}/rpc/Temperature.GetStatus?id=100")
                if tr.status_code == 200:
                    # A reply with no tC (probe unplugged) is not 0 C.
                    probe_c = Plugin._get_total_wh(tr.json() or {}, "tC")
                    if probe_c is not None:
                        kv.append({"key": "addonTempC", "value": probe_c,
                                   "uiValue": f"{probe_c:.1f} C"})
            except Exception:
                pass

        kv += ended_timer_clears(data, dev.states)    # v4.5.2
        if kv:
            dev.updateStatesOnServer(kv)
        self._mirror_states(dev, mirror)
        self._capture_unhandled_fields(dev, data)
        if data and polled:
            self._mark_online(dev)
        elif data:
            self._mark_online(dev, polled=False)
        else:
            # An empty status says nothing, not even that the device is there.
            self.logger.debug(f'[{dev.name}] empty switch status - nothing written')

    # ── Gen 4 input states (v4.4.0) ──────────────────────────────────────────
    # A Gen 4 relay or dimmer gets one state per input it owns, input0, input1
    # ..., True while the input is closed, plus inputReadVia saying how it was
    # read. A switch-type input is read over RPC (its state is a plain bool).
    # A button-type input reports null over RPC; it is read over Modbus when
    # the user has enabled Modbus on the Shelly, and otherwise follows the
    # btn_down / btn_up events on the live connection. Nothing is ever
    # written for an input that could not be read: an unknown input is not
    # shown as off. The states are dynamic (_capture_unhandled_fields), so
    # they appear only on devices that have them.

    def _device_gen(self, ip, max_age=21600, mac=""):
        """The Shelly's generation (2, 3, 4) from Shelly.GetDeviceInfo, cached
        for six hours with the MAC that answered. None when it could not be
        read. An answer that gave no generation (an error reply while the box
        restarts) is kept only GEN_UNKNOWN_SECS, so one bad answer no longer
        hides a Gen 4's inputs for six hours. A box that does not answer at
        all (a timeout, no route) is not cached: it is asked again at the
        next poll. Given the MAC the caller expects, an answer from a
        different MAC (another Shelly now at the address), cached or fresh,
        is never used: the result is None."""
        now  = time.time()
        want = normalise_mac(mac)
        hit  = self._gen_cache.get(ip)
        if hit:
            age     = now - hit[0]
            hit_mac = hit[2] if len(hit) > 2 else ""
            keep    = max_age if hit[1] is not None else min(max_age, GEN_UNKNOWN_SECS)
            if age < keep and not (want and hit_mac and hit_mac != want):
                return hit[1]
        gen, found = None, ""
        try:
            resp = self._rget(f"http://{ip}/rpc/Shelly.GetDeviceInfo", timeout=2)
            if resp.status_code == 200:
                info  = resp.json() or {}
                found = normalise_mac(info.get("mac", ""))
                try:
                    gen = int(info.get("gen"))
                except (TypeError, ValueError):
                    gen = None
        except Exception as exc:
            self.logger.debug(f"generation of {ip}: {exc}")
            return None          # not cached: ask again next poll
        self._gen_cache[ip] = (now, gen, found)
        if want and found and found != want:
            return None          # another Shelly's generation, not this device's
        return gen

    def _input_ids_for(self, dev, ip):
        """The Shelly input ids this Indigo device owns. A relay owns the
        input with its own channel number (input:0 with switch:0, input:1 with
        switch:1, Shelly's default pairing); a dimmer owns every input."""
        comps = self._device_components(ip)
        if not comps:
            return []
        present = sorted(int(k.split(":", 1)[1]) for k in comps
                         if k.startswith("input:") and k.split(":", 1)[1].isdigit())
        if dev.deviceTypeId == "shellyRelay":
            chan = self._pref_int(dev.pluginProps, "channel_id", 0)
            return [chan] if chan in present else []
        return present

    def _input_config(self, ip, input_id, max_age=21600):
        """Input.GetConfig for one input, cached six hours. {} if unknown."""
        now = time.time()
        hit = self._input_cfg.get((ip, input_id))
        if hit and (now - hit[0]) < max_age:
            return hit[1]
        try:
            resp = self._rget(f"http://{ip}/rpc/Input.GetConfig?id={input_id}", timeout=2)
            resp.raise_for_status()
            cfg = resp.json() or {}
        except Exception as exc:
            self.logger.debug(f"input {input_id} config of {ip}: {exc}")
            return {}
        self._input_cfg[(ip, input_id)] = (now, cfg)
        return cfg

    def _modbus_enabled(self, ip):
        """Whether the user has turned Modbus on for this Shelly
        (Modbus.GetConfig "enable"), cached ten minutes. The plugin never
        turns it on itself."""
        now = time.time()
        hit = self._modbus_cfg.get(ip)
        if hit and (now - hit[0]) < MODBUS_CONFIG_SECS:
            return hit[1]
        enabled = False
        try:
            resp = self._rget(f"http://{ip}/rpc/Modbus.GetConfig", timeout=2)
            if resp.status_code == 200:
                enabled = bool((resp.json() or {}).get("enable", False))
        except Exception as exc:
            self.logger.debug(f"Modbus config of {ip}: {exc}")
        self._modbus_cfg[ip] = (now, enabled)
        return enabled

    @staticmethod
    def _is_plain_button(cfg):
        """A button input Modbus can be trusted for: enabled, type button and
        not inverted (whether the Modbus bit honours 'invert' is not
        documented, so an inverted input is left to the events)."""
        return (cfg.get("type") == "button" and cfg.get("enable", True) is not False
                and not cfg.get("invert", False))

    def _poll_inputs(self, dev, ip):
        """After a good poll: write the Gen 4 input states. Never raises and
        never touches the device's online verdict."""
        if dev.deviceTypeId not in INPUT_TRACK_TYPES or getattr(self, "_gen_cache", None) is None:
            return
        if _dev_stopped(self, dev.id):
            return
        try:
            if self._device_gen(ip, mac=dev.pluginProps.get("mac_address", "")) != 4:
                return
            fields, buttons, via = {}, [], set()
            for i in self._input_ids_for(dev, ip):
                resp = self._rget(f"http://{ip}/rpc/Input.GetStatus?id={i}", timeout=2)
                if resp.status_code != 200:
                    continue
                state = (resp.json() or {}).get("state")
                if isinstance(state, bool):
                    fields[f"input{i}"] = state
                    via.add("Shelly")
                elif self._is_plain_button(self._input_config(ip, i)):
                    buttons.append(i)
            if buttons:
                sampled = self._modbus_sample(dev, ip, buttons)
                if sampled:
                    for i, state in sampled.items():
                        fields[f"input{i}"] = state
                    via.add("Modbus")
                else:
                    via.add("button presses")
            if via:
                fields["inputReadVia"] = " and ".join(sorted(via))
            if fields:
                self._capture_unhandled_fields(dev, fields)
        except Exception as exc:
            self.logger.debug(f'[{dev.name}] input read skipped: {exc}')

    def _modbus_sample(self, dev, ip, input_ids):
        """{input_id: bool} over Modbus, or {} (Modbus off, backing off after
        a failure, no MAC stored, or the read failed)."""
        now = time.time()
        if (now - self._modbus_backoff.get(ip, 0)) < MODBUS_RETRY_SECS:
            return {}
        if not self._modbus_enabled(ip):
            return {}
        mac = dev.pluginProps.get("mac_address", "")
        try:
            result = modbus_read_inputs(ip, mac, input_ids)
        except ModbusError as exc:
            self._modbus_backoff[ip] = now
            if "is not" in str(exc) and ip not in self._modbus_warned:
                self._modbus_warned.add(ip)
                log(f'[{dev.name}] Modbus input read refused: {exc}. Its input '
                    f'state is not being read over Modbus.', level="WARNING")
            else:
                self.logger.debug(f'[{dev.name}] Modbus read failed: {exc}')
            return {}
        except (OSError, ValueError) as exc:
            self._modbus_backoff[ip] = now
            self.logger.debug(f'[{dev.name}] Modbus read failed: {exc}')
            return {}
        self._modbus_warned.discard(ip)
        return result

    def _link_input_edge(self, devs, ip, inp, held, via="button presses"):
        """An input change over the live connection (btn_down / btn_up, or a
        switch input's NotifyStatus) -> input<N> at once, for Gen 4 devices
        whose generation is already known (no network on the link thread)."""
        hit = getattr(self, "_gen_cache", {}).get(ip)
        if not hit or hit[1] != 4:
            return
        hit_mac = hit[2] if len(hit) > 2 else ""
        for dev in devs:
            if dev.deviceTypeId not in INPUT_TRACK_TYPES:
                continue
            want = normalise_mac(dev.pluginProps.get("mac_address", ""))
            if want and hit_mac and want != hit_mac:
                continue          # the cached generation is another Shelly's
            if (dev.deviceTypeId == "shellyRelay"
                    and self._pref_int(dev.pluginProps, "channel_id", 0) != inp):
                continue
            self._capture_unhandled_fields(dev, {f"input{inp}": bool(held),
                                                 "inputReadVia": via})

    # Fields worth keeping out of Shelly.GetStatus. Deliberately NOT everything
    # the box reports: ram_free, fs_free and the *_rev counters change on almost
    # every read, so capturing them would add ~10 rows per device per sweep to
    # the SQL Logger for numbers nobody ever looks at. What is here is what
    # answers a question — where is this device, how well is it hearing the AP,
    # has it rebooted, and can it reach the things it is meant to reach.
    _DETAIL_WIFI = ("rssi", "ssid", "channel", "bssid", "sta_ip", "status")
    _DETAIL_SYS  = ("uptime", "mac", "restart_required")
    _DETAIL_LINK = ("cloud", "mqtt", "ws")

    def _poll_detail(self, dev):
        """The device's own view of itself — signal, association, uptime, links.

        Kept apart from the fast poll on purpose. Switch.GetStatus drives
        automation and runs every 30s; none of this moves on that timescale, so
        a second call each tick would double the traffic for numbers nobody
        watches second by second.

        `wifi.rssi` is the point of it. UniFi can only report what the AP hears;
        this is what the DEVICE hears, which is the half that decides whether it
        holds a connection. The two legitimately differ — measured 29-08-2026, a
        plug UniFi put at -31 dBm reported -16 itself. `wifi.bssid` is the other
        prize: it names the AP the device actually associated with, so a plug
        clinging to a distant AP is visible without asking the controller.

        A failure here is deliberately silent and does NOT touch fail_count or
        the online verdict — the fast poll owns that judgement, and a device
        that is answering Switch.GetStatus perfectly well must never be marked
        offline because an extra call timed out.

        Nothing is read, written or recorded for a device stopped or deleted
        before or during the sweep (AUDIT-P7 N2): its records were dropped and
        must not come back.
        """
        if _dev_stopped(self, dev.id):
            return
        ip = self._target_ip(dev)
        if not ip:
            return
        try:
            resp = self._rget(f"http://{ip}/rpc/Shelly.GetStatus", timeout=4)
            resp.raise_for_status()
            data = resp.json() or {}
        except Exception as exc:
            if _dev_stopped(self, dev.id):
                return
            # v4.3.6: stamp the failure too, or a dead device is retried (4 s
            # timeout) on every 10 s tick and holds up every other device.
            self.last_detail[dev.id] = time.time()
            self.logger.debug(f'[{dev.name}] detail sweep skipped: {exc}')
            return

        # Only the whole-device blocks. The component blocks (switch:0 and the
        # model's own UI block) are owned by the curated poll — capturing those
        # too would give every plug a second, differently-named copy of its own
        # power reading, and the two would disagree between sweeps.
        fields = {}
        wifi = data.get("wifi") or {}
        for k in self._DETAIL_WIFI:
            if wifi.get(k) not in (None, ""):
                fields[f"wifi_{k}"] = wifi[k]
        sysblk = data.get("sys") or {}
        for k in self._DETAIL_SYS:
            if sysblk.get(k) is not None:
                fields[f"sys_{k}"] = sysblk[k]
        for k in self._DETAIL_LINK:
            blk = data.get(k)
            if isinstance(blk, dict) and "connected" in blk:
                fields[f"{k}_connected"] = bool(blk["connected"])

        # Whether newer firmware is waiting. None means it cannot be said
        # (no such block, or the running version could not be read), and
        # then neither state is touched: an unknown is not a value. States
        # the device already has go in ONE batched write, and only when they
        # differ. Nothing is logged and no trigger of this plugin fires.
        firmware_changed = []
        try:
            offered = self._firmware_offered(ip, sysblk, dev.pluginProps.get("mac_address", ""))
            if offered is not None:
                firmware_new, firmware_changed = self._firmware_state_writes(dev, offered)
                fields.update(firmware_new)
        except Exception as exc:
            self.logger.debug(f'[{dev.name}] firmware states skipped: {exc}')

        if _dev_stopped(self, dev.id):
            return                  # stopped or deleted while it was read
        # Stamped first: a write below that fails must not make the sweep
        # run (and fail) again on every 10 s tick.
        self.last_detail[dev.id] = time.time()
        if fields:
            self._capture_unhandled_fields(dev, fields)
        if firmware_changed:
            failed = getattr(self, "_fw_write_failed", None)
            if failed is None:
                failed = self._fw_write_failed = set()
            try:
                # The sweep never touches the online verdict, so it never
                # touches the error either.
                write_states_keeping_error(dev, firmware_changed)
                failed.discard(dev.id)
            except Exception as exc:
                if dev.id not in failed:           # said once, not every sweep
                    failed.add(dev.id)
                    self.logger.debug(f'[{dev.name}] firmware states not written: {exc}')

    def _poll_uni(self, dev):
        ip = self._target_ip(dev, poll=True)
        # Identity gate (v3.16.0): None means the box at that address is not
        # this device, or the device cannot be located - write nothing.
        if not ip:
            return
        kv     = []
        mirror = {}
        switch_data = {}
        try:
            resp = self._rget(f"http://{ip}/rpc/Switch.GetStatus?id=0")
            resp.raise_for_status()
            switch_data = resp.json() or {}
            # A reading missing from a reply (or null, as a button-type input
            # always is) is unknown: it is not written, so no "off" input and
            # no 0.0 V reading is made up. A null voltage used to fail the
            # whole poll, and three such polls marked the Uni offline.
            if isinstance(switch_data.get("output"), bool):
                on_state = switch_data["output"]
                kv.append({"key": "onOffState", "value": on_state})
                mirror["on"] = str(on_state)

            for i in (0, 1):
                resp = self._rget(f"http://{ip}/rpc/Input.GetStatus?id={i}")
                resp.raise_for_status()
                val = (resp.json() or {}).get("state")
                if isinstance(val, bool):
                    kv.append({"key": f"input{i}", "value": val})
                    mirror[f"input{i}"] = str(val)

            for i in (0, 1):
                resp = self._rget(f"http://{ip}/rpc/Voltmeter.GetStatus?id={i}")
                resp.raise_for_status()
                v = Plugin._get_total_wh(resp.json() or {}, "voltage")
                if v is not None:
                    kv.append({"key": f"voltage{i}", "value": v, "uiValue": f"{v:.3f} V"})
                    mirror[f"v{i}"] = f"{v:.3f}"

            if _dev_stopped(self, dev.id):
                return                  # stopped or deleted while it was read
            if kv:
                dev.updateStatesOnServer(kv)
            self._mirror_states(dev, mirror)
            self._capture_unhandled_fields(
                dev, switch_data,
                extra_handled={"input0", "input1", "voltage0", "voltage1"},
            )
            self._mark_online(dev)
            _note_polled(self, dev.id)

        except requests.exceptions.ConnectionError:
            self._poll_failed(dev, f"no route to {ip}")
        except requests.exceptions.Timeout:
            self._poll_failed(dev, f"timed out ({ip})")
        except Exception as exc:
            poll_error(self, dev, "Uni poll error", exc)

    def _poll_cover(self, dev):
        ip = self._target_ip(dev, poll=True)
        # Identity gate (v3.16.0): None means the box at that address is not
        # this device, or the device cannot be located - write nothing.
        if not ip:
            return
        try:
            chan = self._pref_int(dev.pluginProps, "channel_id", 0)
            resp = self._rget(f"http://{ip}/rpc/Cover.GetStatus?id={chan}")
            resp.raise_for_status()
            data    = resp.json() or {}
            # A reply with no state is unknown, not "stopped" (nor closed).
            state   = data.get("state")
            state   = state if isinstance(state, str) and state else None

            def _as_int(val, default=-1):
                # present-but-null fields (calibrating cover) must not crash
                # the poll and drive the device offline (v3.12)
                try:
                    return int(val)
                except (TypeError, ValueError):
                    return default

            cur_pos = _as_int(data.get("current_pos"))
            tgt_pos = _as_int(data.get("target_pos"))
            obst    = data.get("obstructed")
            # Gen2+ venetian tilt is ONE field, slat_pos (commanded via
            # Cover.GoToPosition slat_pos=) — the old current_tilt/target_tilt
            # keys never exist on Gen2+ (v3.12).
            cur_tilt = _as_int(data.get("slat_pos"))
            tgt_tilt = -1   # no target-slat field in the Gen2+ API

            kv = []
            if state is not None:
                kv.append({"key": "onOffState", "value": state in ("open", "opening")})
                kv.append({"key": "coverState", "value": state})
            if isinstance(obst, bool):
                kv.append({"key": "obstructed", "value": obst})
            if cur_pos >= 0:
                kv.append({"key": "currentPosition", "value": cur_pos,
                           "uiValue": f"{cur_pos}%"})
            if tgt_pos >= 0:
                kv.append({"key": "targetPosition", "value": tgt_pos,
                           "uiValue": f"{tgt_pos}%"})
            if cur_tilt >= 0:
                kv.append({"key": "tiltCurrentPosition", "value": cur_tilt,
                           "uiValue": f"{cur_tilt}%"})
            if tgt_tilt >= 0:
                kv.append({"key": "tiltTargetPosition", "value": tgt_tilt,
                           "uiValue": f"{tgt_tilt}%"})

            if _dev_stopped(self, dev.id):
                return                  # stopped or deleted while it was read
            kv += device_errors_list(self, dev, data)
            if kv:
                dev.updateStatesOnServer(kv)
            cover_mirror = {}
            if state is not None:
                cover_mirror["state"] = state
            if cur_pos >= 0:
                cover_mirror["position"] = str(cur_pos)
            self._mirror_states(dev, cover_mirror)
            self._capture_unhandled_fields(
                dev, data,
                extra_handled={"obstructed", "slat_pos"},
            )
            self._mark_online(dev)
            _note_polled(self, dev.id)
            self.logger.debug(f'[{dev.name}] cover: state={state} pos={cur_pos}%')

        except requests.exceptions.ConnectionError:
            self._poll_failed(dev, f"no route to {ip}")
        except requests.exceptions.Timeout:
            self._poll_failed(dev, f"timed out ({ip})")
        except Exception as exc:
            poll_error(self, dev, "cover poll error", exc)

    def _poll_dimmer(self, dev):
        ip     = self._target_ip(dev, poll=True)
        has_pm = dev.pluginProps.get("has_pm", True)
        chan   = self._pref_int(dev.pluginProps, "channel_id", 0)
        # Identity gate (v3.16.0): None means the box at that address is not
        # this device, or the device cannot be located - write nothing.
        if not ip:
            return
        try:
            resp = self._rget(f"http://{ip}/rpc/Light.GetStatus?id={chan}")
            resp.raise_for_status()
            data       = resp.json() or {}
            # Only what the reply carries is written: a missing output,
            # brightness or power is unknown, not off, 0 % or 0 W.
            kv, mirror = [], {}
            if isinstance(data.get("output"), bool):
                kv.append({"key": "onOffState", "value": data["output"]})
                mirror["on"] = str(data["output"])
            brightness = Plugin._get_total_wh(data, "brightness")
            if brightness is not None:
                brightness = int(brightness)
                kv.append({"key": "brightnessLevel", "value": brightness,
                           "uiValue": f"{brightness}%"})
                mirror["brightness"] = str(brightness)

            if has_pm:
                watts = Plugin._get_total_wh(data, "apower")
                if watts is not None:
                    kv.append({"key": "powerWatts", "value": watts,
                               "uiValue": f"{watts:.1f} W"})
                    mirror["watts"] = f"{watts:.1f}"

            if _dev_stopped(self, dev.id):
                return                  # stopped or deleted while it was read
            kv += device_errors_list(self, dev, data)
            if kv:
                dev.updateStatesOnServer(kv)
            self._mirror_states(dev, mirror)
            self._capture_unhandled_fields(dev, data)
            self._mark_online(dev)
            _note_polled(self, dev.id)
            self._poll_inputs(dev, ip)          # v4.4.0, Gen 4 only, never raises

        except requests.exceptions.ConnectionError:
            self._poll_failed(dev, f"no route to {ip}")
        except requests.exceptions.Timeout:
            self._poll_failed(dev, f"timed out ({ip})")
        except Exception as exc:
            poll_error(self, dev, "dimmer poll error", exc)

    def _poll_i4(self, dev):
        ip = self._target_ip(dev, poll=True)
        # Identity gate (v3.16.0): None means the box at that address is not
        # this device, or the device cannot be located - write nothing.
        if not ip:
            return
        kv     = []
        mirror = {}
        try:
            for i in range(4):
                resp = self._rget(f"http://{ip}/rpc/Input.GetStatus?id={i}")
                if resp.status_code != 200:
                    # v3.14: component-classified input devices may expose
                    # fewer than 4 inputs — a missing id is fine, not an error.
                    if i == 0:
                        resp.raise_for_status()   # no inputs at all IS an error
                    break
                val = (resp.json() or {}).get("state")
                if not isinstance(val, bool):
                    # A button-type input reports null: its state is not
                    # known from a poll, so it is not written as off.
                    continue
                # v4.3.0: input 1 is the native onOffState (SupportsOnState).
                key = "onOffState" if i == 0 else f"input{i}"
                kv.append({"key": key, "value": val})
                mirror[f"input{i}"] = str(val)

            if _dev_stopped(self, dev.id):
                return                  # stopped or deleted while it was read
            if kv:
                dev.updateStatesOnServer(kv)
            self._mirror_states(dev, mirror)
            self._mark_online(dev)
            _note_polled(self, dev.id)

        except requests.exceptions.ConnectionError:
            self._poll_failed(dev, f"no route to {ip}")
        except requests.exceptions.Timeout:
            self._poll_failed(dev, f"timed out ({ip})")
        except Exception as exc:
            poll_error(self, dev, "i4 poll error", exc)

    def _poll_em(self, dev):
        """Poll an energy-meter device.

        v3.12: the RPC wiring is component-correct (verified against the Shelly
        Gen2+ API docs — NB no EM hardware in the dev fleet to live-test):
        - 3-phase (Pro 3EM, `em:0`): EM.GetStatus / EMData.GetStatus, whose
          cumulative field is `total_act` (the old code read `total_act_energy`,
          an EM1Data key that never exists here — EM energy was dead).
        - single-phase (Pro EM, `em1:N`): EM1.GetStatus / EM1Data.GetStatus
          with the device's channel id, where `total_act_energy` IS the field
          (the old code called EM.GetStatus, which EM1 hardware doesn't answer).
        """
        ip        = self._target_ip(dev, poll=True)
        is_3phase = dev.pluginProps.get("is_3phase", False)
        chan      = self._pref_int(dev.pluginProps, "channel_id", 0)
        # Identity gate (v3.16.0): None means the box at that address is not
        # this device, or the device cannot be located - write nothing.
        if not ip:
            return
        try:
            # v4.3.6: only readings the Shelly actually sent are written. Every
            # field used to default to 0.0, so a reply missing act_power wrote
            # 0 W as if it were real (the v3.14 relay fix, never applied here).
            num = self._get_total_wh          # float, or None when absent / not a number
            if is_3phase:
                resp = self._rget(f"http://{ip}/rpc/EM.GetStatus?id=0")
                resp.raise_for_status()
                data = resp.json() or {}
                fields = [("voltageA", num(data, "a_voltage"),   "V"),
                          ("currentA", num(data, "a_current"),   "A"),
                          ("powerA",   num(data, "a_act_power"), "W"),
                          ("voltageB", num(data, "b_voltage"),   "V"),
                          ("currentB", num(data, "b_current"),   "A"),
                          ("powerB",   num(data, "b_act_power"), "W"),
                          ("voltageC", num(data, "c_voltage"),   "V"),
                          ("currentC", num(data, "c_current"),   "A"),
                          ("powerC",   num(data, "c_act_power"), "W")]
                tot = num(data, "total_act_power")
                if tot is None:
                    phases = [num(data, f"{p}_act_power") for p in ("a", "b", "c")]
                    if all(v is not None for v in phases):
                        tot = float(sum(phases))
            else:
                resp = self._rget(f"http://{ip}/rpc/EM1.GetStatus?id={chan}")
                resp.raise_for_status()
                data = resp.json() or {}
                tot  = num(data, "act_power")
                # A single-phase clamp has no B or C phase: those stay at 0, as
                # they always have, because there is nothing to measure.
                fields = [("voltageA", num(data, "voltage"), "V"),
                          ("currentA", num(data, "current"), "A"),
                          ("powerA",   tot,                  "W"),
                          ("voltageB", 0.0, "V"), ("currentB", 0.0, "A"), ("powerB", 0.0, "W"),
                          ("voltageC", 0.0, "V"), ("currentC", 0.0, "A"), ("powerC", 0.0, "W")]

            emdata   = {}
            total_wh = None
            try:
                if is_3phase:
                    er = self._rget(f"http://{ip}/rpc/EMData.GetStatus?id=0")
                else:
                    er = self._rget(f"http://{ip}/rpc/EM1Data.GetStatus?id={chan}")
                if er.status_code == 200:
                    emdata = er.json() or {}
                    total_wh = (self._em_total_wh(emdata) if is_3phase
                                else Plugin._energy_wh(emdata, "total_act_energy"))
            except Exception:
                pass

            kv     = []
            mirror = {}
            if tot is not None:
                kv.append({"key": "sensorValue", "value": round(tot, 1), "uiValue": f"{tot:.1f} W"})
                mirror["watts"] = f"{tot:.1f}"
            else:
                self.logger.debug(f'[{dev.name}] no power figure this poll - last reading kept')
            for key, value, unit in fields:
                if value is None:
                    continue
                shown = f"{value:.3f} A" if unit == "A" else f"{value:.1f} {unit}"
                kv.append({"key": key, "value": value, "uiValue": shown})

            # Energy is cumulative — skip on a missing/failed EMData read rather than
            # fabricating a 0 that would zero the baseline (phantom kWh spike).
            if total_wh is not None:
                figures = self._calc_energy(dev.id, total_wh, max_w=RESET_CLIMB_MAX_EM_W)
                today_kwh, month_kwh = figures
                kv += energy_state_list(today_kwh, month_kwh)
                kv += energy_date_list(dev.states, today_kwh,
                                       energy_figures_day(self, dev.id, figures))
                if today_kwh is not None:
                    mirror["kwh_today"] = f"{today_kwh:.4f}"
            else:
                self.logger.debug(f'[{dev.name}] no EMData/EM1Data total this poll — energy preserved')

            if _dev_stopped(self, dev.id):
                return                  # stopped or deleted while it was read
            kv += device_errors_list(self, dev, data)
            if kv:
                dev.updateStatesOnServer(kv)
            if mirror:
                self._mirror_states(dev, mirror)
            self._capture_unhandled_fields(dev, data)
            if emdata:
                self._capture_unhandled_fields(
                    dev, emdata,
                    extra_handled={"total_act", "total_act_energy",
                                   "a_total_act_energy", "b_total_act_energy",
                                   "c_total_act_energy"},
                )
            self._mark_online(dev)
            _note_polled(self, dev.id)

        except requests.exceptions.ConnectionError:
            self._poll_failed(dev, f"no route to {ip}")
        except requests.exceptions.Timeout:
            self._poll_failed(dev, f"timed out ({ip})")
        except Exception as exc:
            poll_error(self, dev, "EM poll error", exc)

    # v4.8.0: the PM1 readings shown as states, (state, status field, unit).
    PM_READINGS = (("voltage",         "voltage",   "V"),
                   ("current",         "current",   "A"),
                   ("apparentPowerVA", "aprtpower", "VA"),
                   ("powerFactor",     "pf",        ""),
                   ("frequencyHz",     "freq",      "Hz"))

    def _poll_pm(self, dev):
        """Poll a power meter with no relay: PM1.GetStatus (v4.8.0).

        Built from Shelly's PM1 component page (Status: voltage, current,
        apower, aprtpower, pf, freq, aenergy, ret_aenergy, errors, flags) and
        a recorded PM Mini Gen 3 status. Not yet proven on a real one. Only
        readings the Shelly sent are written: a missing field keeps what the
        state shows, and a missing energy total never moves the baseline."""
        ip   = self._target_ip(dev, poll=True)
        chan = self._pref_int(dev.pluginProps, "channel_id", 0)
        if not ip:
            return
        try:
            resp = self._rget(f"http://{ip}/rpc/PM1.GetStatus?id={chan}")
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise ValueError("PM1 status is not a table")
            num    = self._get_total_wh
            kv     = []
            mirror = {}
            watts  = num(data, "apower")
            if watts is not None:
                kv.append({"key": "sensorValue", "value": round(watts, 1),
                           "uiValue": f"{watts:.1f} W"})
                mirror["watts"] = f"{watts:.1f}"
            for key, field, unit in self.PM_READINGS:
                value = num(data, field)
                if value is None:
                    continue
                if unit == "A":
                    shown = f"{value:.3f} A"
                elif unit:
                    shown = f"{value:.1f} {unit}"
                else:
                    shown = f"{value:.2f}"
                kv.append({"key": key, "value": value, "uiValue": shown})

            returned_wh = Plugin._energy_wh(data.get("ret_aenergy"), "total")
            if returned_wh is not None:
                kv.append({"key": "energyReturnedKwh", "value": round(returned_wh / 1000.0, 4),
                           "uiValue": f"{returned_wh / 1000.0:.3f} kWh"})

            total_wh = Plugin._energy_wh(data.get("aenergy"), "total")
            if total_wh is not None:
                figures = self._calc_energy(dev.id, total_wh, max_w=RESET_CLIMB_MAX_W)
                today_kwh, month_kwh = figures
                kv += energy_state_list(today_kwh, month_kwh)
                kv += energy_date_list(dev.states, today_kwh,
                                       energy_figures_day(self, dev.id, figures))
                if today_kwh is not None:
                    mirror["kwh_today"] = f"{today_kwh:.4f}"
            else:
                self.logger.debug(f"[{dev.name}] no PM1 energy total this poll - energy preserved")

            flags = device_errors_phrase(data.get("flags", []), METER_FLAG_WORDS)
            if flags is not None and flags != str(dev.states.get("meterAlarms") or ""):
                kv.append({"key": "meterAlarms", "value": flags})

            if _dev_stopped(self, dev.id):
                return                  # stopped or deleted while it was read
            kv += device_errors_list(self, dev, data)
            if kv:
                write_states_keeping_error(dev, kv)
            if mirror:
                self._mirror_states(dev, mirror)
            self._capture_unhandled_fields(dev, data,
                                           extra_handled={"aprtpower", "flags"})
            self._mark_online(dev)
            _note_polled(self, dev.id)

        except requests.exceptions.ConnectionError:
            self._poll_failed(dev, f"no route to {ip}")
        except requests.exceptions.Timeout:
            self._poll_failed(dev, f"timed out ({ip})")
        except Exception as exc:
            poll_error(self, dev, "power meter poll error", exc)

    def _poll_rgbw(self, dev):
        ip = self._target_ip(dev, poll=True)
        # Identity gate (v3.16.0): None means the box at that address is not
        # this device, or the device cannot be located - write nothing.
        if not ip:
            return
        try:
            # v3.12: poll the profile's actual component — Gen2+ RGBW hardware
            # answers RGB.GetStatus / RGBW.GetStatus, not Light.GetStatus
            # (unless configured in the plain "light" profile).
            component = self._rgbw_set_component(dev, ip)
            chan = self._pref_int(dev.pluginProps, "channel_id", 0)
            resp = self._rget(f"http://{ip}/rpc/{component}.GetStatus?id={chan}")
            resp.raise_for_status()
            data       = resp.json() or {}
            num        = Plugin._get_total_wh
            mode       = data.get("mode", component.lower())

            # Only what the reply carries is written: a missing reading is
            # unknown, not off, 0 %, black or 0 W.
            kv, mirror = [{"key": "colorMode", "value": mode}], {}
            if isinstance(data.get("output"), bool):
                kv.append({"key": "onOffState", "value": data["output"]})
                mirror["on"] = str(data["output"])
            brightness = num(data, "brightness")
            if brightness is not None:
                brightness = int(brightness)
                kv.append({"key": "brightnessLevel", "value": brightness,
                           "uiValue": f"{brightness}%"})
                mirror["brightness"] = str(brightness)
            rgb = data.get("rgb")
            if isinstance(rgb, (list, tuple)) and len(rgb) >= 3:
                levels = [num({"v": rgb[i]}, "v") for i in range(3)]
                if all(v is not None for v in levels):
                    for key, v in zip(("redLevel", "greenLevel", "blueLevel"), levels):
                        kv.append({"key": key, "value": int(v)})
            white = num(data, "white")
            if white is not None:
                kv.append({"key": "whiteLevel", "value": int(white)})
            watts = num(data, "apower")
            if watts is not None:
                kv.append({"key": "powerWatts", "value": watts,
                           "uiValue": f"{watts:.1f} W"})
            if _dev_stopped(self, dev.id):
                return                  # stopped or deleted while it was read
            kv += device_errors_list(self, dev, data)
            dev.updateStatesOnServer(kv)
            self._mirror_states(dev, mirror)
            self._capture_unhandled_fields(dev, data)
            self._mark_online(dev)
            _note_polled(self, dev.id)

        except requests.exceptions.ConnectionError:
            self._poll_failed(dev, f"no route to {ip}")
        except requests.exceptions.Timeout:
            self._poll_failed(dev, f"timed out ({ip})")
        except Exception as exc:
            poll_error(self, dev, "RGBW poll error", exc)

    # ---------------------------------------------------------------------------
    # RPC helpers
    # ---------------------------------------------------------------------------

    def _rgbw_component(self, dev, ip):
        """Return the Gen2+ colour component family for a shellyRGBW device:
        'rgb', 'rgbw' or 'light' (v3.12 — verified against the Shelly API docs;
        NB no RGBW hardware in the dev fleet to live-test). Gen2+ RGBW devices
        expose rgb:0 / rgbw:0 components depending on their configured profile —
        the Gen1-era Light.Set colour params the old code sent do not exist on
        them. Cached on the device props after one Shelly.GetConfig probe."""
        prof = dev.pluginProps.get("rgbw_profile", "")
        if prof in ("rgb", "rgbw", "light"):
            return prof
        prof = "light"
        try:
            resp = self._rget(f"http://{ip}/rpc/Shelly.GetConfig")
            if resp.status_code != 200:
                return "light"   # probe inconclusive — don't persist a guess
            keys = set((resp.json() or {}).keys())
            if any(k.startswith("rgbw:") for k in keys):
                prof = "rgbw"
            elif any(k.startswith("rgb:") for k in keys):
                prof = "rgb"
        except Exception:
            return "light"       # probe failed — don't persist a guess
        try:
            self._update_props(dev, {"rgbw_profile": prof})
        except Exception:
            pass
        return prof

    def _rgbw_set_component(self, dev, ip):
        """RPC component name for Set/GetStatus calls on a shellyRGBW device."""
        return {"rgb": "RGB", "rgbw": "RGBW"}.get(
            self._rgbw_component(dev, ip), "Light")

    @staticmethod
    def _pref_int(prefs, key, default):
        """Coerce a pref/prop value to int, falling back (coerced) on blank/non-numeric.

        Config menu fields can't be blanked through the GUI, but a hand-edited
        .indiPref/.indiDev or a future field-type change can yield '' or a string;
        int('') raises ValueError on the hot path. Guard once, reuse everywhere.
        """
        try:
            return int(prefs.get(key, default))
        except (ValueError, TypeError):
            return int(default)

    @staticmethod
    def _em_total_wh(emdata):
        """Cumulative Wh from a 3-phase EMData.GetStatus payload. Prefers the
        documented `total_act`; falls back to summing the per-phase totals when
        ALL three are present (v3.12 — never fabricate a partial sum)."""
        total = Plugin._energy_wh(emdata, "total_act")
        if total is not None:
            return total
        phases = [Plugin._energy_wh(emdata, f"{p}_total_act_energy")
                  for p in ("a", "b", "c")]
        if all(v is not None for v in phases):
            return float(sum(phases))
        return None

    @staticmethod
    def _get_total_wh(container, key):
        """Return cumulative Wh from an RPC sub-object, or None if the field is absent.

        A None result means 'no reading this poll' — callers MUST NOT treat it as 0.
        A phantom 0 is below the running baseline and would trip _calc_energy's
        counter-reset rule, zeroing the baseline and corrupting today/month kWh.
        """
        if not isinstance(container, dict):
            return None
        raw = container.get(key)
        if raw is None or isinstance(raw, bool):
            # A bool is not a reading: float(True) is 1.0.
            return None
        try:
            value = float(raw)
        except (ValueError, TypeError):
            return None
        # NaN or infinity is not a reading either. Python's json accepts both,
        # and a NaN taken as an energy baseline read 0 kWh for ever.
        return value if math.isfinite(value) else None

    @staticmethod
    def _energy_wh(container, key):
        """A cumulative energy counter in Wh, or None when it is unknown.

        As _get_total_wh, and a negative total is unknown too: a lifetime
        counter cannot run below zero. Kept apart from _get_total_wh because
        that one also reads values that are rightly negative (signal strength,
        temperature, power on an EM channel that exports)."""
        value = Plugin._get_total_wh(container, key)
        if value is None or value < 0:
            return None
        return value

    def _rget(self, url, params=None, timeout=None, creds=None):
        """requests.get() for a Shelly: digest auth when configured, and HTTPS
        for a device that insists on it.

        v3.19.0: a Shelly that left the factory on 2.0.0+ firmware answers
        plain HTTP with a redirect to HTTPS ("enhanced security"). requests
        followed it and then failed the certificate check, so such a device
        could never be reached. The first redirect is caught, the host is
        remembered, and every later call to it goes straight to HTTPS.

        The Shelly username and password go only to an address that is bound:
        the stored address of an enabled device of this plugin that no check
        has found another Shelly at. Anything else (a probe, a subnet scan, a
        host mDNS announced, an unknown sender being cleaned up) is asked
        without them, so a host that is not ours cannot make the plugin answer
        a Digest challenge with the shared password. `creds` False always
        leaves them out, True always sends them, None decides by the address.
        """
        t    = timeout if timeout is not None else self.timeout
        https_hosts = getattr(self, "_https_hosts", None)
        host = urllib.parse.urlsplit(url).hostname or ""
        auth = None
        pair = sign_in_for(self, host, creds)       # v4.8.0: a device's own, or the plugin's
        if pair:
            auth = HTTPDigestAuth(*pair)
        if https_hosts is not None and host in https_hosts and url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        secure = url.startswith("https://")
        resp = requests.get(url, params=params, timeout=t, auth=auth,
                            allow_redirects=False, verify=not secure)
        if (not secure and https_hosts is not None
                and resp.status_code in (301, 302, 303, 307, 308)
                and str(resp.headers.get("Location", "")).startswith("https://")):
            # Remembered only for a bound address (AUDIT-P6a N5, finding 59):
            # a probe of a host that is not ours follows this one redirect
            # and leaves nothing behind.
            bound = creds if creds is not None else self._is_bound_address(host)
            if host not in https_hosts and bound:
                https_hosts.add(host)
                log(f"{host} only accepts HTTPS (Shelly enhanced security) - "
                    f"switching to HTTPS for this device")
            url = "https://" + url[len("http://"):]
            resp = requests.get(url, params=params, timeout=t, auth=auth,
                                allow_redirects=False, verify=False)
        return resp

    def _is_bound_address(self, host):
        """True when `host` is the stored address of an enabled device of this
        plugin that is not flagged as having a different Shelly there. Only
        asked when Shelly sign-in is configured.

        The set is kept for BOUND_SET_SECS (AUDIT-P6a N2) rather than walked
        on every request, and dropped on a device start or
        stop, a props write and an identity flag set or cleared, so a change
        counts at once. A walk that fails is not kept, and binds nothing."""
        if not host:
            return False
        return host in self._bound_addresses()

    def _bound_addresses(self):
        return self._bound_walk()[0]

    def _device_password(self, host):
        """v4.8.0: the password set for the Shelly at this address itself
        (IndigoSecrets by MAC, else a device's Password field), or "". Only
        for a bound address, so it never reaches a host that is not ours."""
        if not host:
            return ""
        return self._bound_walk()[1].get(host, "")

    def _bound_walk(self):
        """(bound addresses, {address: that Shelly's own password}), kept for
        BOUND_SET_SECS. Where two devices share an address (channels of one
        Shelly) and both have a password, the lowest device id's is used.

        Skips disabled devices but keeps Bluetooth children: each stores its
        gateway's address, which counts as bound. _mac_held_elsewhere and
        _identity_record_for leave the children out, as they need a MAC."""
        now  = time.time()
        held = getattr(self, "_bound_cache", None)
        if held is not None and 0 <= (now - held[0]) < BOUND_SET_SECS:
            return held[1], (held[2] if len(held) > 2 else {})
        drops = getattr(self, "_bound_drops", 0)
        bound = set()
        own   = {}
        try:
            for dev in indigo.devices.iter("self"):
                if not getattr(dev, "enabled", True):
                    continue
                ip = dev.pluginProps.get("ip_address", "").strip()
                if ip and not self._identity_flagged(dev):
                    bound.add(ip)
                    if getattr(dev, "deviceTypeId", "") in GATEWAY_CHILD_TYPES:
                        continue        # the gateway's own device holds its password
                    pw = (secrets_device_password(dev.pluginProps.get("mac_address", ""))
                          or str(dev.pluginProps.get("device_password", "") or "").strip())
                    if pw and (ip not in own or dev.id < own[ip][0]):
                        own[ip] = (dev.id, pw)
        except Exception as exc:
            self.logger.debug(f"bound address check: {exc}")
            return frozenset(), {}
        bound = frozenset(bound)
        own   = {ip: pw for ip, (_i, pw) in own.items()}
        # A flag, a props write or a device start or stop during the walk
        # dropped the set: what was found is used for this request only.
        if getattr(self, "_bound_drops", 0) == drops:
            self._bound_cache = (now, bound, own)
        return bound, own


    # One retry for a command that could not reach the device (v3.20.0). The
    # IoT Wi-Fi here drops a packet now and then, and "failed to send off to
    # a speaker plug" (26-09-2026 20:50) is what a single lost
    # packet looked like. The retry is made only when the first attempt
    # provably never reached the Shelly (request_never_sent). Commands are
    # NOT all safe to send twice: a relay that switches itself back -- an
    # auto-off set on the device, such as a door or gate pulse, or On For
    # Seconds -- acts a second time if the first command did arrive and only
    # its reply was lost. After a read timeout, a reset or anything else not
    # recognised, the first error goes to the caller and nothing is re-sent.
    #
    # retry=False (a device that already reads offline, see once_if_offline)
    # drops the second try as well. Every callback Indigo makes into the plugin
    # shares one thread, so a plug that is off at the wall used to hold every
    # other command for two timeouts and the wait between them. It now costs
    # one timeout. The first try is always made, at the full timeout.
    COMMAND_RETRY_DELAY = 1.0

    # The least time worth giving the read-back after a lost reply.
    COMMAND_READBACK_MIN = 0.5

    def _rcommand(self, url, params=None, retry=True):
        try:
            return self._rget(url, params=params)
        except Exception as exc:
            if not retry or not request_never_sent(exc):
                raise
            self.logger.debug(f"command to {url} never reached the device "
                              f"({type(exc).__name__}); sending it once more")
        # Outside the except block on purpose: an error raised inside it would
        # be chained to the first attempt's, and that first attempt's "never
        # connected" must not vouch for the second request.
        time.sleep(self.COMMAND_RETRY_DELAY)
        return self._rget(url, params=params)

    def _set_output(self, dev, ip, on):
        """Dispatch on/off to the correct RPC component for this device type."""
        chan = self._pref_int(dev.pluginProps, "channel_id", 0)
        once = once_if_offline(dev)
        if dev.deviceTypeId in LIGHT_TYPES:
            component = ("Light" if dev.deviceTypeId != "shellyRGBW"
                         else self._rgbw_set_component(dev, ip))
            return self._light_set(ip, chan, on=on, component=component, **once)
        return self._switch_set(ip, chan, on, dev.name, **once)

    def _switch_set(self, ip, channel_id, on, dev_name="", toggle_after=None, retry=True):
        """Send Switch.Set (with toggle_after for On For Seconds).

        True when the Shelly took the command. False when it failed, reported
        here. REPLY_LOST (falsy) when the reply was lost and a read-back could
        not show the command arrived: one warning is logged here, the command
        is not sent again, and the caller must not show it as done."""
        started = time.monotonic()
        # When Indigo last commanded this switch: the firmware put-back reads
        # it, so that it never undoes a command sent since its snapshot.
        sent_at = getattr(self, "_switch_cmd_at", None)
        if sent_at is not None:
            try:
                sent_at[(ip, int(channel_id))] = started
            except (TypeError, ValueError):
                pass
        params  = {"id": channel_id, "on": "true" if on else "false", "tag": COMMAND_TAG}
        if toggle_after is not None:
            params["toggle_after"] = toggle_after
        try:
            # Called exactly as before for a device that reads online.
            once = {} if retry else {"retry": False}
            resp = self._rcommand(f"http://{ip}/rpc/Switch.Set", params=params, **once)
        except Exception as exc:
            # A reply is "lost" only when the request may have gone out. A
            # malformed address or a fault in the plugin itself sent nothing:
            # that is a plain failure, with nothing to read back.
            if not request_never_sent(exc) and request_may_have_left(exc):
                return self._switch_reply_lost(ip, channel_id, on, dev_name,
                                               toggle_after, exc, started)
            if isinstance(exc, requests.exceptions.ConnectionError):
                log(f'[{dev_name}] No route to {ip}', level="ERROR")
            elif isinstance(exc, requests.exceptions.Timeout):
                log(f'[{dev_name}] Timed out ({ip})', level="ERROR")
            else:
                log(f'[{dev_name}] Command failed: {exc}', level="ERROR")
            return False
        try:
            resp.raise_for_status()
            return True
        except Exception as exc:
            log(f'[{dev_name}] Command failed: {exc}', level="ERROR")
        return False

    def _switch_reply_lost(self, ip, channel_id, on, dev_name, toggle_after, exc, started):
        """No reply came back to a Switch.Set, so the Shelly may or may not
        have obeyed. Never send it again: read the switch back once instead.

        True when the Shelly reads as it was asked to be: the output has the
        commanded value and, for On For Seconds, a timer of the length that
        was sent is running (a relay that was already on, or one running some
        other timer, proves nothing about this command). Otherwise REPLY_LOST,
        after one warning. The line for a plain on or off says what the read
        shows and no more: the relay may have been that way already. The
        read-back is given only what is left of the old worst case of two
        timeouts and the retry delay, so Indigo's callback thread is held no
        longer than before; with nothing left it is not made."""
        word = "on" if on else "off"
        if toggle_after is not None:
            word = f"on for {toggle_after} second{'' if toggle_after == 1 else 's'}"
        seen = "could not be read afterwards"
        try:
            left = started + 2 * self.timeout + self.COMMAND_RETRY_DELAY - time.monotonic()
            wait = min(self.timeout, left)
            if wait >= self.COMMAND_READBACK_MIN:
                resp = self._rget(f"http://{ip}/rpc/Switch.GetStatus",
                                  params={"id": channel_id}, timeout=wait)
                resp.raise_for_status()
                status = resp.json()
                output = status.get("output")
                if isinstance(output, bool):
                    reads = "on" if output else "off"
                    if toggle_after is None:
                        if output == bool(on):
                            log(f'[{dev_name}] no reply came back to the {word} command, '
                                f'but the Shelly reads {reads}, which is what was asked '
                                f'for. Nothing was sent again.')
                            return True
                        seen = f"shows it is {reads}"
                    else:
                        timer = timer_seen(status, toggle_after)
                        if output and timer == "":
                            log(f'[{dev_name}] no reply came back to the {word} command, '
                                f'but the Shelly reads on with a timer of that length '
                                f'running, which is what was asked for. Nothing was '
                                f'sent again.')
                            return True
                        seen = f"shows it is {reads}" + (f" {timer}" if output else "")
        except Exception as read_exc:
            self.logger.debug(f"[{dev_name}] read-back after a lost reply failed: "
                              f"{type(read_exc).__name__}: {read_exc}")
        log(f'[{dev_name}] no reply came back to the {word} command '
            f'({type(exc).__name__}) and the Shelly {seen}. The command was not sent '
            f'again, because a relay that switches itself back, such as a door or gate '
            f'pulse, would act twice. The device may or may not have acted.',
            level="WARNING")
        return REPLY_LOST

    def _light_set(self, ip, channel_id, on, brightness=None, component="Light",
                   retry=True):
        """Set on/brightness via the device's RPC component. component is
        'Light' for dimmers, 'RGB'/'RGBW' for Gen2+ colour devices (v3.12 —
        those profiles don't answer Light.Set)."""
        try:
            params = {"id": channel_id, "on": "true" if on else "false"}
            if brightness is not None:
                params["brightness"] = brightness
            once = {} if retry else {"retry": False}
            resp = self._rcommand(f"http://{ip}/rpc/{component}.Set", params=params, **once)
            resp.raise_for_status()
            return True
        except Exception as exc:
            log(f'{component}.Set failed ({ip}): {exc}', level="ERROR")
            return False

    def _cover_cmd(self, dev_id, rpc_method):
        try:
            dev = indigo.devices[dev_id]
            ip  = self._command_ip(dev, rpc_method)
            if ip is None:
                return
            if not ip:
                log(f'[{dev.name}] {rpc_method} not sent: no IP address configured',
                    level="ERROR")
                return
            # v3.12: honour the device's channel (multi-cover devices exist now
            # that per-channel creation covers every channel-addressable type).
            chan = self._pref_int(dev.pluginProps, "channel_id", 0)
            resp = self._rcommand(f"http://{ip}/rpc/{rpc_method}", params={"id": chan},
                                  **once_if_offline(dev))
            resp.raise_for_status()
            # Event log, NOT _log_activity: a motorised cover opening or
            # closing is the plugin moving something in the house, and this is
            # the only record that it did. It is also not part of the volume
            # the v3.18 quietening pass was aimed at -- no cover device exists
            # on this install, so these lines contributed 0 of the 365 event-log
            # lines measured over 31-Aug to 05-Sep-2026, and a cover moves a
            # handful of times a day anywhere else.
            log(f'[{dev.name}] {rpc_method}')
            self.last_polled[dev_id] = 0   # Trigger immediate poll on next tick
        except Exception as exc:
            log(f'[{dev_id}] {rpc_method} failed: {exc}', level="ERROR")

    def _cover_standard_action(self, action, dev):
        """Map standard relay actions to cover commands."""
        if action.deviceAction == indigo.kDeviceAction.TurnOn:
            self._cover_cmd(dev.id, "Cover.Open")
        elif action.deviceAction == indigo.kDeviceAction.TurnOff:
            self._cover_cmd(dev.id, "Cover.Close")
        elif action.deviceAction == indigo.kDeviceAction.Toggle:
            state = dev.states.get("coverState", "stopped")
            if state in ("open", "opening"):
                self._cover_cmd(dev.id, "Cover.Close")
            else:
                self._cover_cmd(dev.id, "Cover.Open")
        elif action.deviceAction == indigo.kDeviceAction.RequestStatus:
            self._poll_cover(dev)

    # ---------------------------------------------------------------------------
    # Online / offline tracking
    # ---------------------------------------------------------------------------

    def _mark_online(self, dev, polled=True):
        """`polled` is False when the live link heard the device: that says
        nothing about a poll error, which only a poll that answered clears
        (a device whose poll fails while its link delivers would otherwise
        warn and say "answering normally again" on every poll).

        Nothing at all for a device stopped or deleted while it was being
        read: its records were dropped and must not come back."""
        if _dev_stopped(self, dev.id):
            return
        was_failing = self.fail_count.get(dev.id, 0) > 0
        self.last_seen[dev.id]  = time.time()
        self.fail_count[dev.id] = 0          # reset consecutive failure counter
        problems = getattr(self, "_poll_problem", None)
        if polled and problems is not None and problems.pop(dev.id, None) is not None:
            log(f'[{dev.name}] answering normally again')
        unconfirmed = getattr(self, "_unconfirmed", None)
        if unconfirmed is not None:
            unconfirmed.discard(dev.id)      # v4.3.6: readings are live again
        checked = getattr(self, "_return_checked", None)
        checked_at = checked.pop(dev.id, None) if checked is not None else None
        if was_failing and (checked_at is None
                            or (time.time() - checked_at) > IDENTITY_RETURN_FRESH):
            # A device that has been away may have come back at a different
            # address, or another device may now hold its old one. Check identity
            # on the next tick rather than waiting out the full verify interval.
            # Not when the poll gate read its MAC for this very poll.
            self._mac_verified.pop(dev.id, None)
        if was_failing:
            # It may have been updated, or swapped, while it was away.
            running = getattr(self, "_fw_running", None)
            if running is not None:
                running.pop(dev.pluginProps.get("ip_address", "").strip(), None)
        # A successful poll proves the device is reachable, so allow the webhook
        # health check to attempt repair afresh next cycle (clears any back-off).
        self.webhook_repair_fails.pop(dev.id, None)
        if not dev.states.get("deviceOnline", True):
            # The owner clears "unreachable" from the state just written, and
            # leaves any error that is not the plugin's own.
            dev.updateStateOnServer("deviceOnline", True, clearErrorState=False)
            sync_error_state(self, dev)
            self._note_back_online(dev.name)
        # Finding 165: Device Came Back Online, once, and only for a device
        # whose Device Went Offline fired in this run. Not at plugin start for
        # one that was already offline before it (its deviceOnline was False
        # from the last run): nothing here saw it go.
        went = getattr(self, "_went_offline", None)
        if went is not None and dev.id in went and not _is_stopping(self):
            went.discard(dev.id)
            self._fire_trigger("deviceBackOnline", dev.id)

    # ---------------------------------------------------------------------------
    # Dynamic-state capture (Z2M v1.7.1 / Ecowitt v2.1 pattern)
    # ---------------------------------------------------------------------------

    def _is_valid_state_id(self, key):
        """Indigo XML state IDs must start with an ASCII letter and contain only
        ASCII letters and digits.  Underscores are NOT permitted despite XML
        allowing them — Indigo's serialiser rejects with LowLevelBadParameterError.
        """
        if not key or not key[0].isascii() or not key[0].isalpha():
            return False
        return all(c.isascii() and c.isalnum() for c in key)

    def _sanitise_state_key(self, key):
        """Convert an RPC field name (snake_case, possibly mixed) into an
        Indigo-safe camelCase ASCII state ID.  See _is_valid_state_id().
        """
        if not key:
            return ""
        parts, cur = [], []
        for c in key:
            if c.isascii() and c.isalnum():
                cur.append(c)
            else:
                if cur:
                    parts.append("".join(cur))
                    cur = []
        if cur:
            parts.append("".join(cur))
        if not parts:
            return ""
        sk = parts[0][0].lower() + parts[0][1:] + "".join(p[:1].upper() + p[1:] for p in parts[1:])
        if not sk[0].isalpha():
            sk = "shelly" + sk[:1].upper() + sk[1:]
        if sk in _RESERVED_STATE_NAMES:
            sk = "shelly" + sk[:1].upper() + sk[1:]
        return sk

    def _capture_unhandled_fields(self, dev, raw_data, extra_handled=None):
        """Persist any RPC payload field not already written by the type-specific
        poll method as a dynamic Indigo state.  Three-phase ordering avoids
        first-encounter "state key not defined" errors:

          1. Identify pending writes + new keys (no I/O)
          2. If new keys, persist seenDynamicKeys + stateListOrDisplay first
          3. Then write all values

        `extra_handled` is a per-poll-method set of keys that the curated path
        already consumed (so we don't duplicate them).  Falsy / None values and
        complex containers (dicts, lists) are skipped at the leaf level — but
        nested numeric/string fields inside dicts (e.g. wifi.rssi) are flattened
        into camelCase keys (wifiRssi).
        """
        if not isinstance(raw_data, dict) or _dev_stopped(self, dev.id):
            return
        handled = set(_RPC_HANDLED_KEYS)
        if extra_handled:
            handled |= set(extra_handled)

        # Flatten one level deep for nested objects (Sys.GetStatus.wifi.rssi etc.)
        def _flatten(prefix, obj):
            for k, v in obj.items():
                if k in handled:
                    continue
                key = f"{prefix}_{k}" if prefix else k
                if isinstance(v, dict):
                    yield from _flatten(key, v)
                elif isinstance(v, list):
                    continue   # arrays not stateable
                elif v is None or v == "":
                    continue
                else:
                    yield key, v

        seen_csv = dev.pluginProps.get("seenDynamicKeys", "")
        seen = parse_seen_keys(seen_csv, self._is_valid_state_id)
        pending = []
        new_keys = []

        for raw_key, raw_val in _flatten("", raw_data):
            state_key = self._sanitise_state_key(raw_key)
            if not state_key or not self._is_valid_state_id(state_key):
                continue
            if isinstance(raw_val, bool):
                state_val = bool(raw_val)
            elif isinstance(raw_val, (int, float)):
                state_val = float(raw_val) if isinstance(raw_val, float) else int(raw_val)
            else:
                state_val = str(raw_val)[:512]
            pending.append((state_key, state_val))
            if state_key not in seen:
                # v3.19.0: record the type the field ARRIVED with. The state
                # list used to type a new key from its current value, which is
                # None until the first write, so every new field was declared
                # a String and later retyped -- and SQL Logger answers a
                # retyped state with a second column (wifirssi_<n>).
                seen[state_key] = state_type_code(state_val)
                new_keys.append(state_key)

        if new_keys:
            added = {k: seen[k] for k in new_keys}

            def _with_new(props):
                # Built from the keys recorded NOW, so a capture on another
                # thread since this one read the props is kept, not undone.
                now_seen = parse_seen_keys(props.get("seenDynamicKeys", ""),
                                           self._is_valid_state_id)
                for k, code in added.items():
                    now_seen.setdefault(k, code)
                return {"seenDynamicKeys": format_seen_keys(now_seen)}

            def _without_new(props):
                now_seen = parse_seen_keys(props.get("seenDynamicKeys", ""),
                                           self._is_valid_state_id)
                for k in added:
                    now_seen.pop(k, None)
                return {"seenDynamicKeys": format_seen_keys(now_seen)}
            try:
                self._update_props(dev, merge=_with_new)
                indigo.devices[dev.id].stateListOrDisplayStateIdChanged()
                log(f'[{dev.name}] imported {len(new_keys)} new field(s): {new_keys}')
            except Exception as e:
                log(f'[{dev.name}] dynamic-state refresh failed; rolling back. err={e}; new_keys={new_keys}', level="ERROR")
                try:
                    self._update_props(dev, merge=_without_new)
                except Exception:
                    pass
                return

        for state_key, state_val in pending:
            try:
                # clearErrorState=False: the detail sweep and the Bluetooth
                # sensor poll come through here for a device that reads
                # offline, and must not clear its "unreachable".
                dev.updateStateOnServer(state_key, state_val, clearErrorState=False)
            except Exception as e:
                if self.debug:
                    log(f'[{dev.name}] dynamic state {state_key!r} write failed: {e}', level="WARNING")

    def getDeviceStateList(self, dev):
        """Override to advertise dynamic states alongside the static Devices.xml ones.
        IMPORTANT: parent returns a LIVE reference to the parser's cache —
        always work on a list() copy to avoid permanent corruption.
        """
        original = indigo.PluginBase.getDeviceStateList(self, dev)
        if original is None:
            return original
        state_list = list(original)
        seen_csv = dev.pluginProps.get("seenDynamicKeys", "")
        if not seen_csv:
            return state_list
        existing = set()
        try:
            for st in state_list:
                k = st.get("Key") if hasattr(st, "get") else st["Key"]
                if k:
                    existing.add(k)
        except Exception:
            existing = set()
        for key, code in parse_seen_keys(seen_csv, self._is_valid_state_id).items():
            if key in existing:
                continue
            label = dynamic_state_label(key)       # v4.5.0
            if code is None:
                # Recorded before v3.19.0 without a type: those states all
                # hold a value by now, so the current value is a safe guide.
                current = dev.states.get(key) if hasattr(dev, "states") else None
                code = state_type_code(current) if current is not None else "s"
            try:
                if code == "b":
                    state_list.append(self.getDeviceStateDictForBoolTrueFalseType(key, label, label))
                elif code == "n":
                    state_list.append(self.getDeviceStateDictForNumberType(key, label, label))
                else:
                    state_list.append(self.getDeviceStateDictForStringType(key, label, label))
                existing.add(key)
            except Exception:
                continue
        return state_list

    def _poll_failed(self, dev, reason=""):
        """Increment consecutive failure counter; only mark offline after 3 failures.

        v3.13: a failed poll now stamps last_polled so the device retries at
        its own cadence (it used to retry on EVERY 10s tick), and the poll
        loop stretches the interval to >=300s once a device is 3+ fails deep —
        a persistently-dead device no longer adds its full timeout to every
        tick of the single poll thread. _mark_online resets the counter, so a
        recovered device returns to normal cadence immediately."""
        if _dev_stopped(self, dev.id):
            return                  # stopped or deleted while it was asked
        count = self.fail_count.get(dev.id, 0) + 1
        self.fail_count[dev.id] = count
        _note_polled(self, dev.id)
        # v4.3.6: a device that has not answered once since it started is
        # offline on its FIRST failure -- its readings are from before the
        # restart and must not keep looking live for three more polls. The
        # failure count (and so the back-off and relocate below) is unchanged.
        unconfirmed = dev.id in getattr(self, "_unconfirmed", ())
        if count >= 3 or unconfirmed:
            self._mark_offline(dev, reason)
        if count >= 3:
            # v3.16.0: it may simply have moved. Quiet and heavily throttled —
            # a plug switched off at the wall must not cost anything.
            self._try_relocate(dev)

    def _mark_offline(self, dev, reason=""):
        if _dev_stopped(self, dev.id):
            return
        if dev.states.get("deviceOnline", True):
            # clearErrorState=False: this write must not clear "wrong device".
            # The error is set AFTER it, by the one owner, from the state
            # just written (sync_error_state reads the device afresh).
            dev.updateStateOnServer("deviceOnline", False, clearErrorState=False)
            sync_error_state(self, dev)
            # as_bool, as error_text_wanted reads it: a script can store the
            # text "false", which read bare counts as ticked, and the device
            # then showed red with no log line and no trigger.
            if not as_bool(dev.pluginProps.get("suppress_offline_alerts"), False):
                # v3.20.0: the trigger fires now; the log line waits a few
                # minutes so that several devices dropping together are
                # reported as one line about the network (_flush_presence).
                with presence_guard(self):
                    self._offline_batch.append((time.time(), dev.name, reason))
                # Finding 165: the pair of this event fires when it answers again.
                went = getattr(self, "_went_offline", None)
                if went is not None:
                    went.add(dev.id)
                self._fire_trigger("deviceWentOffline", dev.id)

    # Devices stopping within this long of each other are reported together.
    OUTAGE_WINDOW = 180
    OUTAGE_MIN    = 3

    def _note_back_online(self, name, how=""):
        """Queue a 'back online' line. A device that dropped and came back
        inside the window is reported once, as a short drop."""
        short_drop = False
        with presence_guard(self):
            for i, (_ts, oname, _reason) in enumerate(self._offline_batch):
                if oname == name:
                    del self._offline_batch[i]
                    short_drop = True
                    break
            else:
                self._online_batch.append((time.time(), name, how))
        if short_drop:
            self._log_activity(f'[{name}] stopped answering for a minute or two, '
                               f'then came back{how}')

    def _flush_presence(self, now=None):
        """Report queued offline and back-online news, grouped when several
        devices moved together (19-09-2026: fifteen plugs 'offline' within an
        hour, each with its own warning, when the IoT Wi-Fi dropped)."""
        now = time.time() if now is None else now
        batch = []
        with presence_guard(self):
            if self._offline_batch and now - self._offline_batch[0][0] >= self.OUTAGE_WINDOW:
                batch, self._offline_batch = self._offline_batch, []
        if batch:
            if len(batch) >= self.OUTAGE_MIN:
                names = [name for _ts, name, _r in batch]
                log(f"{sentence_start(count_words(len(names), 'Shelly device'))} stopped "
                    f"answering within three minutes of each other: {join_names(names)}. "
                    f"When several drop together it is usually the Wi-Fi or the router "
                    f"rather than the devices.", level="WARNING")
                self._fire_trigger("manyDevicesOffline", 0)
            else:
                for _ts, name, reason in batch:
                    log(f'[{name}] offline - {reason}', level="WARNING")
        batch = []
        with presence_guard(self):
            if self._online_batch and now - self._online_batch[0][0] >= self.OUTAGE_WINDOW:
                batch, self._online_batch = self._online_batch, []
        if batch:
            if len(batch) >= self.OUTAGE_MIN:
                names = [name for _ts, name, _h in batch]
                log(f"{sentence_start(count_words(len(names), 'Shelly device'))} "
                    f"{'is' if len(names) == 1 else 'are'} answering again: "
                    f"{join_names(names)}.")
            else:
                for _ts, name, how in batch:
                    log(f'[{name}] back online{how}')

    def _note_tick(self, now, mono=None):
        """Called at the top of every tick. When the tick has not run for
        TICK_GAP_SECS (the Mac slept, or the plugin thread stalled), the
        silence of every device since then is the plugin's, not theirs:
        _check_online then waits for each device's next poll before judging
        it. Normal running is untouched.

        Two signs of a gap, either enough:
        - the time from the END of the last tick's work (_note_tick_done) to
          now, so a tick whose own work is slow is not taken for a sleep: that
          would keep a device nobody polls from ever being judged;
        - the wall clock running ahead of the monotonic clock since the last
          tick began (`mono` is time.monotonic() at this tick's start). On
          macOS the monotonic clock stops while the Mac sleeps and the wall
          clock does not, so this sees a sleep that fell inside a tick's own
          work, which the first sign cannot. A tick that is merely slow moves
          both clocks alike. With no `mono` the second sign is not used.
        The activity line is written once per run of gaps."""
        last  = getattr(self, "_tick_done", 0.0) or getattr(self, "_tick_last", 0.0)
        gap   = (now - last) if last else 0.0
        prev_wall = getattr(self, "_tick_last", 0.0)
        prev_mono = getattr(self, "_tick_mono", None)
        if mono is not None and prev_wall and prev_mono is not None:
            gap = max(gap, (now - prev_wall) - (mono - prev_mono))
        self._tick_last = now
        self._tick_mono = mono
        if gap > TICK_GAP_SECS:
            self._ticks_resumed_at = now
            if not getattr(self, "_tick_gap_said", False):
                self._tick_gap_said = True
                self._log_activity(f"the poll loop had not run for "
                                   f"{count_words(max(1, int(round(gap / 60))), 'minute')}"
                                   f" (the Mac asleep, or busy): each device is polled "
                                   f"again before its silence is judged")
        else:
            self._tick_gap_said = False

    def _note_tick_done(self, now):
        """Called when a tick's work is over, just before the loop sleeps."""
        self._tick_done = now

    def _check_online(self, dev, now):
        last = self.last_seen.get(dev.id, now)
        resumed = getattr(self, "_ticks_resumed_at", 0.0)
        if dev.deviceTypeId in PUSH_ONLY_TYPES:
            # A pushing sensor cannot be polled: its silence counts from when
            # the plugin was listening again.
            last = max(last, resumed)
        elif (resumed and self.last_polled.get(dev.id, 0) < resumed
              and (now - resumed) < self.stale_minutes * 60):
            return      # not yet polled since the gap; the poll decides
        if dev.deviceTypeId in PUSH_ONLY_TYPES:
            # v3.13: battery sensors legitimately report hourly (or only on
            # change) — the global stale_minutes (default 10m) made them
            # flap offline/online all day. Separate, much longer threshold.
            hours = self._pref_int(self.pluginPrefs, "battery_stale_hours", 12)
            limit, label = hours * 3600, f"{hours}h"
        else:
            limit, label = self.stale_minutes * 60, f"{self.stale_minutes}m"
        if (now - last) > limit:
            self._mark_offline(dev, f"no response for >{label}")

    # ---------------------------------------------------------------------------
    # Energy tracking
    # ---------------------------------------------------------------------------

    def _energy_data_path(self):
        base = indigo.server.getInstallFolderPath()
        path = os.path.join(base, "Preferences", "Plugins", PLUGIN_ID)
        os.makedirs(path, exist_ok=True)
        return os.path.join(path, "energy_data.json")

    def _load_energy_data(self):
        path = None
        try:
            path = self._energy_data_path()
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError(f"it holds a {type(data).__name__}, not a table of devices")
                # v4.7.6: every entry is a table. One that is not (null, a
                # number, a list, text) would stop that device's readings, the
                # midnight reset and the export, so it starts again empty.
                for key, entry in data.items():
                    if not isinstance(entry, dict):
                        data[key] = {}
                        self._energy_dirty = True
                self.energy_data = data
                meta = self.energy_data.get("__meta__", {})
                if meta.get("last_date"):
                    self.last_date = meta["last_date"]
                self.logger.debug(f"Energy data loaded ({len(self.energy_data)} device(s))")
        except OSError as exc:
            # It could not be opened or read: nothing says its contents are
            # bad, so it is left where it is (moving it aside would make the
            # owner rename it back), and nothing is saved over it this run.
            self.energy_data = {}
            self._energy_save_blocked = True
            log(f"The energy file could not be opened ({exc}). It is left as it is, "
                f"and energy figures will not be saved until the plugin is restarted. "
                f"Today's and this month's energy count from this restart until the "
                f"file can be read again.", level="ERROR")
        except Exception as exc:
            # It was read but is not an energy file (a parse or shape fault).
            self.energy_data = {}
            self._keep_unreadable_energy_file(path, exc)

    def _keep_unreadable_energy_file(self, path, exc):
        """An energy file that cannot be read is kept aside under a dated name
        beside it, never overwritten: the next save would otherwise replace it
        and every baseline and day of history in it with a fresh, empty file.
        If it cannot be moved, nothing is saved this run, so it stays as it is."""
        if not path or not os.path.exists(path):
            self._energy_save_blocked = True
            log(f"The energy file could not be read ({exc}). Energy figures will "
                f"not be saved until the plugin is restarted.", level="ERROR")
            return
        try:
            # The new file takes the old one's permissions (0600 stays 0600).
            self._energy_file_mode = stat.S_IMODE(os.stat(path).st_mode)
        except OSError:
            pass
        try:
            aside = _corrupt_copy_path(path, str(_today()))
            os.replace(path, aside)
        except OSError as err:
            self._energy_save_blocked = True
            log(f"The energy file {os.path.basename(path)} could not be read ({exc}) "
                f"and could not be kept aside ({err}). It is left as it is, and energy "
                f"figures will not be saved until the plugin is restarted.", level="ERROR")
            return
        log(f"The energy file could not be read ({exc}). It is kept beside the new one "
            f"as {os.path.basename(aside)}. Today's and this month's energy count "
            f"afresh from the next reading, and the daily history starts empty.",
            level="ERROR")

    def _prune_energy_data(self):
        """Drop energy baselines belonging to devices that no longer exist.

        The file was never pruned, so it carried a baseline and 30 days of
        history for every device ever deleted — 24 orphans out of 44 entries by
        July 2026. Runs once at startup, after Indigo has loaded the devices.
        """
        live = {str(dev.id) for dev in indigo.devices.iter("self")}
        with self._energy_lock:
            if not live and any(k != "__meta__" for k in self.energy_data):
                # No devices at all is far more likely a device list that has
                # not loaded than every device deleted. Pruning against it
                # would wipe every baseline and day of history.
                self.logger.debug("energy data prune skipped: the device list is empty")
                return []
            orphans = [k for k in self.energy_data
                       if k != "__meta__" and k not in live]
            for key in orphans:
                self.energy_data.pop(key, None)
        if orphans:
            self._save_energy_data()
            log(f"Energy history: removed {len(orphans)} entries for deleted devices")
        return orphans

    # Every record kept per device id, dropped when the device is deleted.
    _DEVICE_DICTS = ("last_polled", "last_detail", "last_seen", "fail_count",
                     "power_alert_active", "webhook_repair_fails", "_mac_verified",
                     "_identity_bad", "_identity_bad_ip", "_relocate_attempt",
                     "_webhook_setup_fails", "_confirm_attempt", "_return_checked",
                     "_link_wrong", "_started_ip", "_configure_locks",
                     "_switch_changed", "_poll_problem", "_led_applied",
                     "_link_status", "_link_dirty", "_link_applied", "_dev_runs")
    _DEVICE_SETS  = ("_webhook_bad", "_restarted", "_unconfirmed", "_link_poll_waiting",
                     "_went_offline")
    # Sets of tuples whose first item is the device id.
    _DEVICE_KEYED = ("_identity_warned", "_learn_refused", "_foreign_warned",
                     "_switch_setting_warned", "_follow_kept")
    # Dicts keyed by the device id as text, as the energy records are.
    _DEVICE_TEXT_KEYED = ("_prov_tick",)

    def _forget_device_records(self, dev_id):
        """Drop every per-device record of a deleted device."""
        for name in self._DEVICE_DICTS:
            held = getattr(self, name, None)
            if isinstance(held, dict):
                held.pop(dev_id, None)
        for name in self._DEVICE_SETS:
            held = getattr(self, name, None)
            if isinstance(held, set):
                held.discard(dev_id)
        for name in self._DEVICE_KEYED:
            held = getattr(self, name, None)
            if isinstance(held, set):
                for key in [k for k in held
                            if isinstance(k, tuple) and k and k[0] == dev_id]:
                    held.discard(key)
        for name in self._DEVICE_TEXT_KEYED:
            held = getattr(self, name, None)
            if isinstance(held, dict):
                held.pop(str(dev_id), None)
        lock = getattr(self, "_relay_change_lock", None)
        changes = getattr(self, "_relay_changes", None)
        if lock is not None and isinstance(changes, dict):
            with lock:
                changes.pop(dev_id, None)

    def _forget_energy(self, dev_id):
        """Drop one device's energy baselines and history, and save.

        Returns True when there was an entry. Called when a device is deleted
        (v4.5.1): until then the entry stayed in memory and in the file until
        the next plugin start, when _prune_energy_data removed it.
        """
        with self._energy_lock:
            had = self.energy_data.pop(str(dev_id), None) is not None
        if had:
            self._save_energy_data()
        return had

    def deviceCreated(self, dev):
        """v4.8.0: a device of a type not yet proven on real hardware says so
        once, when it is made, and asks for a report. Indigo's own start of
        the device (the base class's work) is unchanged."""
        super().deviceCreated(dev)
        try:
            if getattr(dev, "pluginId", "") == self.pluginId:
                note = unproven_type_note(dev.deviceTypeId, dev.name)
                if note:
                    log(note)
        except Exception as exc:
            self.logger.debug(f"device created: {exc}")

    def deviceDeleted(self, dev):
        super().deviceDeleted(dev)
        stopped = getattr(self, "_stopped_ids", None)
        if stopped is not None:
            stopped.add(dev.id)        # an in-flight poll writes nothing for it
        self._forget_device_records(dev.id)
        try:
            if dev.pluginId == self.pluginId and self._forget_energy(dev.id):
                log(f"{dev.name}: device deleted, so its energy history was removed")
        except Exception as exc:
            self.logger.warning(f"{dev.name}: could not remove its energy history: {exc}")

    def _save_energy_data(self):
        """Replace energy_data.json atomically.

        v4.3.4: it used to be truncated and rewritten in place, so a crash, a
        restart or a full disk part-way through left an empty or half-written
        file, and every baseline went with it. Now the new content goes to a
        temporary file beside it, is flushed to disk, and os.replace swaps it
        in, so the file on disk is always either the old copy or the new one.
        The file keeps its permissions. One save at a time.

        Never over a file that failed to load and could not be kept aside
        (_keep_unreadable_energy_file). A failed save marks the data unsaved so
        the tick tries again, and warns once until a save succeeds.
        """
        if getattr(self, "_energy_save_blocked", False):
            return False
        tmp = None
        try:
            with self._energy_lock:
                snapshot = json.dumps(self.energy_data, indent=2)
                self._energy_dirty = False
            with self._energy_save_lock:
                path = self._energy_data_path()
                try:
                    mode = stat.S_IMODE(os.stat(path).st_mode)
                except FileNotFoundError:
                    mode = getattr(self, "_energy_file_mode", None)
                    if mode is None:
                        mode = 0o644
                fd, tmp = tempfile.mkstemp(prefix=".energy_data.", suffix=".tmp",
                                           dir=os.path.dirname(path) or ".")
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(snapshot)
                    f.flush()
                    os.fsync(f.fileno())
                os.chmod(tmp, mode)
                os.replace(tmp, path)
                tmp = None
            self._energy_saved_at     = time.time()
            self._energy_save_failing = False
            return True
        except Exception as exc:
            self._energy_dirty = True
            if not getattr(self, "_energy_save_failing", False):
                self._energy_save_failing = True
                log(f"Could not save energy data: {exc}", level="WARNING")
            return False
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _calc_energy(self, dev_id, total_wh, max_w=RESET_CLIMB_MAX_W):
        """_calc_energy_figures, with the day the figures belong to read under
        the same take of the energy lock. Returns EnergyFigures: unpacks as
        (today_kwh, month_kwh), and .day is that day. Read separately, a
        poll's figure for one day could be dated the next when the live link
        rolled the device over midnight in between.

        max_w (v4.7.2) is the most this kind of device can draw, given by the
        caller so that nothing is read from Indigo inside the energy lock."""
        lock = getattr(self, "_energy_lock", None) or contextlib.nullcontext()
        with lock:
            today_kwh, month_kwh = Plugin._calc_energy_figures(self, dev_id, total_wh,
                                                               max_w)
            day = energy_figure_day(self, dev_id)
        return EnergyFigures(today_kwh, month_kwh, day)

    def _calc_energy_figures(self, dev_id, total_wh, max_w=RESET_CLIMB_MAX_W):
        """Today's and this month's kWh from a lifetime counter reading in Wh.

        Returns (today_kwh, month_kwh). Either is None when there is no figure
        for that period this time (an unknown reading, or a held low reading
        whose last good figure belongs to an earlier day or month): the caller
        then writes nothing for it rather than a made-up value. A first-ever
        reading of 0 is held until a second reading agrees, and reads 0 meanwhile.

        max_w is the most the device can draw, in watts. It is used only to
        tell a glitch coming back from a new counter climbing after a believed
        counter reset (reset_step_is_a_climb).
        """
        key       = str(dev_id)
        today_str = str(_today())
        month_str = today_str[:7]
        if (isinstance(total_wh, bool) or not isinstance(total_wh, (int, float))
                or not math.isfinite(total_wh) or total_wh < 0):
            # Unknown, and an unknown never sets or moves a baseline.
            return None, None
        with self._energy_lock:
            entry = self.energy_data.get(key, {})
            if drop_unreadable_energy_numbers(entry):
                self._energy_dirty = True

            # v3.16.2 — TWO-STRIKE COUNTER-RESET RULE.
            #
            # A reading BELOW the running baseline used to re-baseline immediately,
            # on the assumption it could only mean the device's cumulative counter
            # had reset. It can also mean the device reported a transient rubbish
            # value, and a Shelly that reports `aenergy.total: 0` for one poll is
            # the case that bit us: `_get_total_wh` only returns None for an ABSENT
            # field, so a REPORTED 0 arrives here as a real 0.0, zeroes the
            # baseline, and the next poll reports the whole LIFETIME total as
            # today's usage. Live consequence (20-Jul-2026): a source Shelly held
            # ~3446 kWh in energyKwhToday for about an hour, Appliance Monitor
            # stored it against 9 of 15 recent cycles, and a doorReady Pushover was
            # armed to announce "Used 3446.59 kWh (~£911.97)".
            #
            # A GENUINE counter reset persists; a glitch does not. So a low reading
            # is now held as PENDING and only committed when a second consecutive
            # reading is also low. While pending we return the last known-good
            # figures rather than a fabricated 0, matching how the callers already
            # preserve energy when a reading is missing entirely.
            # v3.19.0 — UNDO A RESET THAT WAS NOT ONE. Two low readings can
            # arrive seconds apart (a restart polls every device at once), so
            # the two-strike rule can still commit a glitch. A genuine reset
            # starts again from zero and cannot climb back to the old lifetime
            # total within the day; a glitch does exactly that on the next good
            # reading. When it does, put the old baselines back.
            # v4.7.1 - the record is kept at EVERY believed reset, and lives
            # through the day it was believed and the day after
            # (RESET_UNDO_EXTRA_DAYS), so a glitch either side of midnight is
            # undone too. It holds the entry as it stood before the "reset":
            # both baselines, the dates they belong to, and the carries. All
            # of that goes back, the dates included. When the day (or the
            # month) has turned since the old baseline's date, the ordinary
            # rollover further down then does what it does for any device
            # that missed midnight: it banks the old day's row, starts today
            # from this reading and starts a new month's baseline if the
            # month turned. Putting the old day baseline back under today's
            # date would show yesterday's use as today's.
            # v4.7.2 - a reading at or above the old day baseline is only
            # the old total coming back when it got there in one step bigger
            # than the device could have drawn since the reading before
            # (reset_step_is_a_climb). A smaller step is the new counter of a
            # real reset climbing past the old figure: nothing is undone, no
            # row is touched, the record is dropped (a climb is the ordinary
            # end of a real reset, so nothing is logged) and the reading
            # carries on down the ordinary path. The record keeps its own
            # copy of the last reading taken and its time (seen_wh,
            # seen_ts), written with the record and at the foot of this
            # function. Its own copy, because the timed midnight reset
            # moves last_total_wh to a reading this rule has not judged.
            # "At the old baseline" starts ENERGY_JITTER_WH under it. A true
            # total can first come back as an older status a few tenths of
            # a Wh under a baseline taken moments before (the jitter that
            # constant is for). Left unjudged, that reading would be kept as
            # the reading before, and the next one, a few Wh on, would look
            # like a climb.
            # A record that is not a table, or whose day baseline is not a
            # number (a damaged file), is dropped: there is nothing in it
            # to put back.
            undo = entry.get("reset_undo")
            if "reset_undo" in entry:
                undo_base = (stored_energy_number(undo.get("day_baseline_wh"))
                             if isinstance(undo, dict) else None)
                undo_age  = (_days_between(undo.get("date"), today_str)
                             if undo_base is not None else None)
                if undo_age is None or not 0 <= undo_age <= RESET_UNDO_EXTRA_DAYS:
                    entry.pop("reset_undo", None)
                elif total_wh < undo_base - ENERGY_JITTER_WH:
                    pass                      # still under the old total: keep watching
                elif reset_step_is_a_climb(undo, total_wh, max_w, time.time()):
                    entry.pop("reset_undo", None)
                    self._energy_dirty = True
                else:
                    entry["day_baseline_wh"]   = undo["day_baseline_wh"]
                    # A month baseline that is not a number falls back to
                    # the day's, as an absent one always has.
                    entry["month_baseline_wh"] = (
                        undo["month_baseline_wh"]
                        if stored_energy_number(undo.get("month_baseline_wh")) is not None
                        else undo["day_baseline_wh"])
                    # v4.7.0: and the carries as they were BEFORE that reset
                    # (nothing, unless a real reset came earlier the same
                    # day). The use the "reset" carried over is inside the
                    # old baselines' figures again, so keeping its carry
                    # would count it twice.
                    for carry_key in ENERGY_CARRY_KEYS:
                        set_energy_carry(entry, carry_key,
                                         energy_carry_wh(undo, carry_key))
                    # v4.7.1: and the dates the old baselines belong to. A
                    # record written by 4.7.0 holds none: it was only kept
                    # when the old baseline was dated the day of the reset.
                    old_day   = str(undo.get("day_date", undo.get("date")) or "")
                    old_month = str(undo.get("month_date", old_day[:7]) or "")
                    entry["day_date"]   = old_day
                    entry["month_date"] = old_month
                    # A history row banked since the "reset" (midnight came
                    # between it and now) was worked out from the reset's
                    # baseline: the lifetime total, or the day cut short.
                    # The old day was still open when the reset was
                    # believed, so every row dated that day or later goes,
                    # and the rollover below banks the old day afresh.
                    rows = entry.get("history")
                    if isinstance(rows, list) and _days_between(old_day, today_str) is not None:
                        kept = [row for row in rows
                                if not (isinstance(row, dict)
                                        and str(row.get("date") or "") >= old_day)]
                        if len(kept) != len(rows):
                            entry["history"] = kept
                    entry.pop("reset_undo", None)
                    self._energy_dirty = True
                    log(f"[dev {dev_id}] cumulative energy is back to {total_wh:.1f} Wh — "
                        f"the earlier counter reset was a glitch; baselines restored",
                        level="WARNING")

            have_baseline = "day_baseline_wh" in entry
            # Dates compare as ISO strings. A stored day LATER than today means
            # the clock stepped back: it still counts as today, so nothing rolls
            # over and nothing is banked twice when the clock comes right. More
            # than a day later, it was written while the clock read wrong: it is
            # not today, and the day rolls over below without banking anything.
            day_date_s    = str(entry.get("day_date") or "")
            day_ahead     = _too_far_ahead(day_date_s, today_str)
            day_current   = day_date_s >= today_str and not day_ahead
            figures_day   = str(entry.get("last_kwh_date") or "")
            if _too_far_ahead(figures_day, today_str):
                figures_day = ""          # figures from a wrong date are no day's

            # A reading a little BELOW the last one this day is an older status
            # applied late (the poll thread and the link thread each apply what
            # they hold), not a fall: count from the last total, so today's
            # figure never steps back by a few Wh. A bigger fall is left to the
            # rules below, which treat it as they always have.
            last_total = entry.get("last_total_wh")
            if (have_baseline and day_current and figures_day >= today_str
                    and isinstance(last_total, (int, float))
                    and not isinstance(last_total, bool)
                    and last_total - ENERGY_JITTER_WH <= total_wh < last_total):
                total_wh = float(last_total)

            is_low        = (have_baseline and
                             total_wh < entry.get("day_baseline_wh", 0) - ENERGY_JITTER_WH)
            if is_low:
                # The last good figures count only for the day and month they
                # were worked out in. Yesterday's total is not today's. A file
                # from before last_kwh_date goes by the baseline's own dates.
                # One test for both strikes: the first returns the figures it
                # allows, the second carries them on.
                if figures_day:
                    day_ok   = figures_day >= today_str
                    month_ok = figures_day[:7] >= month_str
                else:
                    month_s  = str(entry.get("month_date") or "")
                    day_ok   = day_current
                    month_ok = month_s >= month_str and not _too_far_ahead(month_s, today_str)
                pending = entry.get("pending_reset_wh")
                if pending is None:
                    # First strike — suspect, not yet believed.
                    entry["pending_reset_wh"] = total_wh
                    self.energy_data[key] = entry
                    log(f"[dev {dev_id}] cumulative energy went backwards "
                        f"({total_wh:.1f} Wh < baseline {entry.get('day_baseline_wh', 0):.1f} Wh) — "
                        f"holding for confirmation, energy preserved this poll",
                        level="WARNING")
                    return (entry.get("last_today_kwh", 0.0) if day_ok else None,
                            entry.get("last_month_kwh", 0.0) if month_ok else None)
                # Second strike: believe it. Both baselines move to the new
                # low total, and (v4.7.0) what today and this month had
                # reached is carried beside them, so the figures carry on
                # instead of starting again at 0. Each carry is the last good
                # figure, and only when that figure belongs to today or to
                # this month. It is SET, not added: the last good figure
                # already holds any carry from a reset earlier the same day.
                # The Wh the new counter added between the reset and this
                # reading are not counted (the baseline is this reading), as
                # before.
                day_carry   = (energy_carry_wh(entry, "last_today_kwh") * 1000.0
                               if day_ok else 0.0)
                month_carry = (energy_carry_wh(entry, "last_month_kwh") * 1000.0
                               if month_ok else 0.0)
                entry.pop("pending_reset_wh", None)
                # What to put back should the "reset" turn out a glitch: the
                # baselines, the dates they belong to, and the carries as
                # they are now, before this reset (0 unless a real reset
                # came earlier). v4.7.1: kept whatever the old baseline's
                # date. The first low reading can come before midnight and
                # the second after it, and with no record the true total
                # coming back was shown whole as today's energy.
                entry["reset_undo"] = {
                    "date":              today_str,
                    "day_baseline_wh":   entry.get("day_baseline_wh", total_wh),
                    "day_date":          day_date_s,
                    "month_baseline_wh": entry.get("month_baseline_wh",
                                                   entry.get("day_baseline_wh", total_wh)),
                    "month_date":        str(entry.get("month_date") or ""),
                    "day_carry_wh":      energy_carry_wh(entry, "day_carry_wh"),
                    "month_carry_wh":    energy_carry_wh(entry, "month_carry_wh"),
                    # v4.7.2: the last reading taken and when, for telling
                    # a glitch coming back from a new counter climbing.
                    "seen_wh":           total_wh,
                    "seen_ts":           time.time(),
                }
                entry["day_baseline_wh"]   = total_wh
                entry["day_date"]          = today_str
                entry["month_baseline_wh"] = total_wh
                entry["month_date"]        = month_str
                set_energy_carry(entry, "day_carry_wh", day_carry)
                set_energy_carry(entry, "month_carry_wh", month_carry)
                today_kwh = day_carry / 1000.0
                month_kwh = month_carry / 1000.0
                entry["last_today_kwh"]    = today_kwh
                entry["last_month_kwh"]    = month_kwh
                entry["last_kwh_date"]     = today_str
                entry["last_total_wh"]     = total_wh
                self.energy_data[key]      = entry
                self._energy_dirty         = True
                log(f"[dev {dev_id}] the Shelly's energy counter has started again "
                    f"(it reads {total_wh:.1f} Wh, and a second reading confirms it). "
                    f"Today's and this month's figures carry on from "
                    f"{today_kwh:.3f} kWh and {month_kwh:.3f} kWh.",
                    level="WARNING")
                return today_kwh, month_kwh
            # Reading is back at or above the baseline — any suspicion was a glitch.
            entry.pop("pending_reset_wh", None)

            prov_ticks = getattr(self, "_prov_tick", None)
            if prov_ticks is None:
                prov_ticks = self._prov_tick = {}
            tick = getattr(self, "_tick_last", 0.0)
            if have_baseline:
                entry.pop("provisional_wh", None)
                entry.pop("provisional_date", None)
            elif total_wh == 0 and "provisional_wh" not in entry:
                # A first-ever reading of 0 may be the phantom 0 a Shelly can
                # report for one poll. Taken as the baseline, the next real
                # reading would show the whole lifetime total as today's energy.
                # Hold it until a second reading agrees. Today and this month
                # read 0 meanwhile, which is true whichever way it goes. Held
                # with its date, and the tick it came in.
                entry["provisional_wh"]   = 0.0
                entry["provisional_date"] = today_str
                prov_ticks[key]           = tick
                self.energy_data[key]     = entry
                return 0.0, 0.0
            elif "provisional_wh" in entry:
                if total_wh == 0 and prov_ticks.get(key) == tick:
                    # A second 0 in the same tick is the same status applied
                    # twice (the poll and the live link both hold it at start),
                    # not a second reading: it agrees with nothing yet.
                    return 0.0, 0.0
                prov      = stored_energy_number(entry.pop("provisional_wh"))
                prov_date = str(entry.pop("provisional_date", "") or "")
                prov_ticks.pop(key, None)
                if (prov is not None
                        and total_wh <= prov + ENERGY_FIRST_AGREE_WH
                        and prov_date == today_str):
                    # The second reading agrees: a counter that really started at 0.
                    total_base = float(prov)
                else:
                    # The 0 was a phantom, or it was held on an earlier day (or
                    # by a version that kept no date), when the use since it is
                    # not all today's: count from this reading.
                    total_base = total_wh
                entry["day_baseline_wh"]   = total_base
                entry["day_date"]          = today_str
                entry["month_baseline_wh"] = total_base
                entry["month_date"]        = month_str
                for carry_key in ENERGY_CARRY_KEYS:   # a new day and a new month
                    entry.pop(carry_key, None)
                self._energy_dirty         = True

            if "day_baseline_wh" not in entry:
                entry["day_baseline_wh"] = total_wh
                entry["day_date"]        = today_str
                entry.pop("day_carry_wh", None)       # a new day's baseline
                self._energy_dirty       = True
            elif have_baseline and not day_current:
                # v3.12: this device MISSED its _midnight_reset (offline at the
                # boundary, or the plugin was down). The old code kept
                # accumulating onto the stale baseline — yesterday's usage
                # leaked into today's figure and the history row was lost.
                # Roll over in place: bank the elapsed period as one history
                # row against the recorded day_date (best effort — includes any
                # post-midnight usage up to now), then re-baseline.
                # v4.7.0: the day's whole figure, so with what a counter reset
                # that day carried over.
                stale_kwh = energy_figure_kwh(entry, "day", total_wh)
                # v3.16.2: only bank a history row if the gap is plausibly ONE day's
                # absence. A device offline for weeks (live example: an appliance
                # plug sat on a 04-May baseline while offline) would otherwise
                # bank months of accumulation as a single day's row — a number that
                # then reads as a real daily total everywhere downstream. Re-baseline
                # either way; just don't invent the history.
                banked_days = _days_between(entry.get("day_date", ""), today_str)
                if day_ahead:
                    self._say_future_energy_date(day_date_s, today_str)
                elif banked_days is not None and 0 < banked_days <= STALE_BANK_MAX_DAYS:
                    # v4.7.2: a history that is not a list (a damaged file)
                    # is left as it is and no row is banked. The append used
                    # to raise on it, and an undo that turns the day now
                    # comes this way.
                    if isinstance(entry.setdefault("history", []), list):
                        entry["history"].append({
                            "date": entry.get("day_date", ""),
                            "kwh":  round(stale_kwh, 4),
                        })
                        entry["history"] = entry["history"][-HISTORY_DAYS:]
                elif stale_kwh > 0:
                    log(f"[dev {dev_id}] energy baseline was {banked_days} days stale "
                        f"({entry.get('day_date','?')} -> {today_str}); "
                        f"discarding {stale_kwh:.3f} kWh rather than banking it as one day",
                        level="WARNING")
                entry["day_baseline_wh"] = total_wh
                entry["day_date"]        = today_str
                entry.pop("day_carry_wh", None)       # the carry was that day's
                self._energy_dirty       = True

            if "month_baseline_wh" not in entry:
                entry["month_baseline_wh"] = total_wh
                entry["month_date"]        = month_str
                entry.pop("month_carry_wh", None)     # a new month's baseline
                self._energy_dirty         = True
            elif (str(entry.get("month_date") or "") < month_str
                  or _too_far_ahead(entry.get("month_date"), today_str)):
                # Same in-place rollover for the month boundary (v3.12), and a
                # month written while the clock read wrong.
                entry["month_baseline_wh"] = total_wh
                entry["month_date"]        = month_str
                entry.pop("month_carry_wh", None)     # the carry was that month's
                self._energy_dirty         = True

            # v4.7.0: each figure is its carry plus what the counter has added
            # since the baseline. No carry (no reset this period) adds nothing.
            today_kwh = energy_figure_kwh(entry, "day", total_wh)
            month_kwh = energy_figure_kwh(entry, "month", total_wh)
            # Remembered so a pending (unconfirmed) counter reset can return the
            # last known-good pair instead of fabricating a 0.
            entry["last_today_kwh"] = today_kwh
            entry["last_month_kwh"] = month_kwh
            entry["last_kwh_date"]  = today_str   # the day these figures belong to
            entry["last_total_wh"]  = total_wh    # the last total applied, for the step-back test
            # v4.7.2: while a believed reset's undo record lives, each
            # reading taken is kept in it with its time, so the next one is
            # judged on the step from this one. Marked for saving, so a
            # restart knows the last reading too. A held low reading never
            # reaches here: it is not taken. A device with no record reads
            # no clock and gains no key.
            undo = entry.get("reset_undo")
            if isinstance(undo, dict):
                undo["seen_wh"]    = total_wh
                undo["seen_ts"]    = time.time()
                self._energy_dirty = True
            self.energy_data[key]   = entry
        return today_kwh, month_kwh

    def _check_date_change(self, today_str):
        """The tick's date test: run the midnight reset once the date moves on.

        Compared as ISO date strings, so a date EARLIER than the stored one (the
        Mac's clock stepped back across midnight) runs nothing: a reset there
        would move every baseline to the earlier day and bank the same day
        twice once the clock came right. The reset simply waits until the clock
        passes the stored date again, and the Event Log says so once. A stored
        date more than a day ahead was written while the clock read wrong: it
        is not waited for, and today's reset runs now (it banks nothing for
        a device whose own date is that wrong one).
        """
        if today_str == self.last_date:
            return False
        if (today_str < str(self.last_date or "")
                and _too_far_ahead(self.last_date, today_str)):
            # More than a day ahead: written while the clock read wrong. Not a
            # date to wait for (it could be months away): today's reset runs now.
            self._say_future_energy_date(self.last_date, today_str)
        elif today_str < str(self.last_date or ""):
            if getattr(self, "_clock_back_warned", None) != self.last_date:
                self._clock_back_warned = self.last_date
                log(f"The Mac's clock reads {today_str}, earlier than the energy day "
                    f"{self.last_date}. The daily energy reset waits until the clock "
                    f"reaches {self.last_date} again.", level="WARNING")
            return False
        self._clock_back_warned = None
        try:
            self._midnight_reset(today_str)
        except Exception as exc:
            log(f"Midnight reset error: {exc}", level="ERROR")
        self.last_date = today_str
        self.pluginPrefs["lastEnergyDate"] = today_str   # survive a restart
        with self._energy_lock:                          # survive a CRASH (v3.14)
            self.energy_data.setdefault("__meta__", {})["last_date"] = today_str
        return True

    def _say_future_energy_date(self, stored, today_str):
        """One WARNING per wrong date, whichever device or path finds it."""
        warned = getattr(self, "_future_date_warned", None)
        if warned is None:
            warned = self._future_date_warned = set()
        stored = str(stored or "")
        if stored in warned:
            return
        warned.add(stored)
        log(f"The energy records hold the date {stored}, more than a day after "
            f"today's date {today_str}, so the Mac's clock must have been wrong for a "
            f"while. That date is not trusted: today's energy counts afresh from now, "
            f"and nothing is recorded for the days in between.", level="WARNING")

    def _save_energy_if_dirty(self, now):
        """Save energy_data.json when a baseline changed, at most every
        ENERGY_SAVE_MIN_SECS, so a crash costs minutes of changes, not a day."""
        if not getattr(self, "_energy_dirty", False):
            return False
        if (now - getattr(self, "_energy_saved_at", 0.0)) < ENERGY_SAVE_MIN_SECS:
            return False
        self._energy_saved_at = now   # a failed save waits its turn too
        return self._save_energy_data()

    def _midnight_reset(self, today_str):
        month_str = today_str[:7]
        self._log_activity(f"Date changed to {today_str} - resetting daily energy baselines")
        energy_types = {"shellyRelay", "shellyEM", "shellyPM"}
        stale = []   # devices whose gap was too long to bank as one day
        for dev in indigo.devices.iter("self"):
            if dev.deviceTypeId not in energy_types:
                continue
            if dev.deviceTypeId == "shellyRelay" and not dev.pluginProps.get("has_pm", True):
                continue
            if not dev.pluginProps.get("ip_address", "").strip():
                continue
            # v3.19.0: a device whose baseline already moved to today -- the
            # first poll after a restart across midnight rolls it over in
            # _calc_energy -- has nothing to bank, and banking again wrote a
            # second, near-zero history row for the same date.
            with self._energy_lock:
                stored  = str(self.energy_data.get(str(dev.id), {}).get("day_date") or "")
                already = stored >= today_str and not _too_far_ahead(stored, today_str)
            if already:
                self.logger.debug(f"[{dev.name}] Midnight: already rolled over to {today_str}")
                continue
            # v3.16.3: a device already known offline has nothing to read, so both
            # warning branches below would fire every midnight for as long as it
            # stays away. An appliance plug switched off at the wall between uses
            # is off by design, and _mark_offline already
            # reported the transition for anything that wants alerting.
            # NB default True — an ABSENT state must not read as offline, or a
            # device that has never reported its status silently stops resetting.
            if not dev.states.get("deviceOnline", True):
                self.logger.debug(
                    f"[{dev.name}] Midnight: offline, baseline left unchanged")
                continue
            # v3.19.0: through the identity gate, like every poll. The reset
            # read the stored address directly, so a different plug answering
            # there at midnight would have become this device's baseline.
            ip = self._target_ip(dev)
            if not ip:
                self.logger.debug(
                    f"[{dev.name}] Midnight: identity not confirmed, baseline left unchanged")
                continue
            try:
                if dev.deviceTypeId == "shellyEM":
                    # v3.12: component-correct energy reads (see _poll_em).
                    if dev.pluginProps.get("is_3phase", False):
                        er = self._rget(f"http://{ip}/rpc/EMData.GetStatus?id=0")
                        total_wh = self._em_total_wh(er.json() or {}) \
                                   if er.status_code == 200 else None
                    else:
                        emchan = self._pref_int(dev.pluginProps, "channel_id", 0)
                        er = self._rget(f"http://{ip}/rpc/EM1Data.GetStatus?id={emchan}")
                        total_wh = Plugin._energy_wh(er.json() or {}, "total_act_energy") \
                                   if er.status_code == 200 else None
                elif dev.deviceTypeId == "shellyPM":
                    pmchan = self._pref_int(dev.pluginProps, "channel_id", 0)
                    pr = self._rget(f"http://{ip}/rpc/PM1.GetStatus?id={pmchan}")
                    total_wh = Plugin._energy_wh((pr.json() or {}).get("aenergy") or {}, "total") \
                               if pr.status_code == 200 else None
                else:
                    chan = self._pref_int(dev.pluginProps, "channel_id", 0)
                    sr   = self._rget(f"http://{ip}/rpc/Switch.GetStatus?id={chan}")
                    total_wh = Plugin._energy_wh((sr.json() or {}).get("aenergy") or {}, "total") \
                               if sr.status_code == 200 else None

                # No real reading at the boundary (timeout, non-200, missing field)?
                # Leave the baseline untouched and skip — fabricating a 0 here would
                # append a bogus history row and zero the baseline (phantom spike).
                if total_wh is None:
                    # INFO, not WARNING. An appliance plug switched off at the
                    # wall between uses is usually off at midnight, which is
                    # how it is meant to be used, not a fault. There is also
                    # nothing to account for: an appliance that was never on
                    # used no energy. Logged as a warning, this line was once
                    # read as a week of corrupted energy figures.
                    log(f'[{dev.name}] Midnight: no energy reading (device off '
                        f'or unreachable) — baseline left unchanged')
                    continue

                key          = str(dev.id)
                rebaselined  = False
                month_rolled = False
                with self._energy_lock:
                    entry = self.energy_data.get(key, {})
                    if drop_unreadable_energy_numbers(entry):
                        self._energy_dirty = True

                    # Looked at again under the lock: a poll on another thread
                    # may have rolled this device over while the read above was
                    # in flight, and banking again would write a second row
                    # dated today.
                    day_date = str(entry.get("day_date") or "")
                    if day_date >= today_str and not _too_far_ahead(day_date, today_str):
                        self.logger.debug(
                            f"[{dev.name}] Midnight: rolled over by a poll meanwhile")
                        continue

                    # v3.19.0: a reading BELOW the running baseline is the
                    # phantom-zero shape (a plug reporting aenergy.total 0).
                    # Taking it as the new baseline let the next poll publish
                    # the whole lifetime total as today -- the 3446 kWh fault
                    # by the back door, since this path skipped the two-strike
                    # rule. Leave it for _calc_energy, which applies the rule
                    # and rolls the day over itself once the reading is real.
                    base = entry.get("day_baseline_wh")
                    if base is not None and total_wh < base:
                        log(f'[{dev.name}] Midnight: energy counter read '
                            f'{total_wh:.1f} Wh, below the {base:.1f} Wh baseline '
                            f'- not trusted, left for the next poll to confirm')
                        continue

                    # No baseline yet and a 0: possibly the phantom 0. Leave
                    # it for _calc_energy, which holds a first 0 until a second
                    # reading agrees.
                    if base is None and total_wh == 0:
                        continue

                    # Bank yesterday's total as a history row, but only a real
                    # one: a baseline with a date, from at most
                    # STALE_BANK_MAX_DAYS ago (the same cap the in-place
                    # rollover uses). After a plugin stop of several days the
                    # whole gap would otherwise read as one day's use.
                    if base is not None and _too_far_ahead(day_date, today_str):
                        # Written while the clock read wrong: no day to bank.
                        self._say_future_energy_date(day_date, today_str)
                    elif base is not None and day_date:
                        # v4.7.0: the day's whole figure, with its carry.
                        yesterday_kwh = energy_figure_kwh(entry, "day", total_wh)
                        banked_days   = _days_between(day_date, today_str)
                        if banked_days is not None and 0 < banked_days <= STALE_BANK_MAX_DAYS:
                            # v4.7.7: a history that is not a list (a damaged
                            # file) is left as it is and no row is banked; the
                            # day still starts again below.
                            if isinstance(entry.setdefault("history", []), list):
                                entry["history"].append({
                                    "date": day_date,
                                    "kwh":  round(yesterday_kwh, 4),
                                })
                                # Keep only the last HISTORY_DAYS entries
                                entry["history"] = entry["history"][-HISTORY_DAYS:]
                        elif yesterday_kwh > 0:
                            stale.append(dev.name)

                    entry["day_baseline_wh"] = total_wh
                    entry["day_date"]        = today_str
                    entry.pop("day_carry_wh", None)   # the carry was yesterday's
                    month_s   = str(entry.get("month_date") or "")
                    month_old = month_s < month_str or _too_far_ahead(month_s, today_str)
                    if "month_baseline_wh" not in entry or month_old:
                        month_rolled = month_old
                        entry["month_baseline_wh"] = total_wh
                        entry["month_date"]        = month_str
                        entry.pop("month_carry_wh", None)   # and that month's
                        self._log_activity(f'[{dev.name}] Monthly baseline reset for {month_str}')
                    # The figures the reading gives now, dated, so a held low
                    # reading later today never shows yesterday's total. The
                    # month's keeps its carry until the month turns.
                    entry["last_today_kwh"] = 0.0
                    entry["last_month_kwh"] = energy_figure_kwh(entry, "month", total_wh)
                    entry["last_kwh_date"]  = today_str
                    entry["last_total_wh"]  = total_wh
                    self.energy_data[key] = entry
                    rebaselined = True

                # Today starts at 0 now, not at the next poll: until then the
                # state showed yesterday's total as today's. Only for a device
                # whose baseline was just taken, and never once stopping.
                # Not to a disabled device: nothing polls it, so the 0 would
                # stand all day while its plug may be drawing power.
                if rebaselined and dev.enabled and not _is_stopping(self):
                    kv = energy_state_list(0.0, 0.0 if month_rolled else None)
                    kv += energy_date_list(dev.states, 0.0, today_str)
                    try:
                        # Not a reading that says the device is itself again.
                        write_states_keeping_error(dev, kv)
                    except Exception as exc:
                        self.logger.debug(
                            f"[{dev.name}] Midnight: today's energy not written: {exc}")

            except (requests.exceptions.ConnectionError,
                    requests.exceptions.Timeout) as exc:
                # Could not reach the plug. For an appliance monitor that is the
                # NORMAL state — see the note above — so this is information,
                # not a warning. Kept rather than silenced so the log still
                # shows what happened.
                log(f'[{dev.name}] Midnight: device not reachable '
                    f'({type(exc).__name__}) — baseline left unchanged')
            except Exception as exc:
                # Anything that is NOT a network failure is still a real
                # problem and keeps its colour.
                log(f'[{dev.name}] Midnight reset failed: {exc}', level="WARNING")

        if stale:
            names = sorted(stale)
            joined = names[0] if len(names) == 1 else \
                f"{', '.join(names[:-1])} and {names[-1]}"
            log(f"Midnight: the energy baseline of {joined} was more than "
                f"{STALE_BANK_MAX_DAYS} days old, so the use over that gap was not "
                f"recorded as one day's history. Today's figure counts from now.",
                level="WARNING")

        # v3.19.0: record the date WITH the baselines it describes. It was set
        # after this save, in memory only, so a crash before the next save made
        # the restart run the whole reset again in the middle of the day.
        with self._energy_lock:
            self.energy_data.setdefault("__meta__", {})["last_date"] = today_str
        self._save_energy_data()

    # ---------------------------------------------------------------------------
    # Variable mirroring  (ShellyDirect variable folder)
    # ---------------------------------------------------------------------------

    def _get_or_create_var_folder(self):
        """Return the ShellyDirect variable folder ID, creating it if needed."""
        if self.var_folder_id is not None:
            # Confirm it still exists
            for folder in indigo.variables.folders:
                if folder.id == self.var_folder_id:
                    return self.var_folder_id
        for folder in indigo.variables.folders:
            if folder.name == VAR_FOLDER:
                self.var_folder_id = folder.id
                return folder.id
        folder = indigo.variables.folder.create(VAR_FOLDER)
        log(f"Created variable folder: {VAR_FOLDER}")
        self.var_folder_id = folder.id
        return folder.id

    def _get_or_create_var(self, name, folder_id, value=""):
        """Update variable if it exists, create it in ShellyDirect folder if not."""
        # Variable names must not have spaces or special chars (CLAUDE.md rule)
        safe_name = re.sub(r"[^A-Za-z0-9_]", "_", name)
        try:
            indigo.variables[safe_name]   # existence check — KeyError means create
            indigo.variable.updateValue(safe_name, str(value))
        except KeyError:
            indigo.variable.create(safe_name, value=str(value), folder=folder_id)

    def _sanitise_var_name(self, s):
        """Convert a device name to a safe variable name component."""
        return re.sub(r"[^A-Za-z0-9]", "_", s).lower().strip("_")

    def _mirror_states(self, dev, states_to_mirror):
        """Write selected states to Indigo variables in the ShellyDirect folder."""
        if not dev.pluginProps.get("mirror_to_variable", False):
            return
        if not states_to_mirror:
            return
        try:
            folder_id = self._get_or_create_var_folder()
            prefix    = "shelly_" + self._sanitise_var_name(dev.name)[:30]
            for suffix, value in states_to_mirror.items():
                if value is None or value == "":
                    continue
                var_name = f"{prefix}_{suffix}"
                self._get_or_create_var(var_name, folder_id, str(value))
        except Exception as exc:
            log(f'[{dev.name}] Variable mirror failed: {exc}', level="WARNING")

    # ---------------------------------------------------------------------------
    # Power alert
    # ---------------------------------------------------------------------------

    def _check_power_alert(self, dev, watts):
        """Fire highPowerAlert trigger and log if watts exceeds per-device threshold.

        v4.3.0: a reading with no power figure (a partial answer, or a live
        update that did not include it) leaves the alert as it was. Comparing
        None with the threshold raised, and the device got a poll error."""
        if watts is None:
            return
        if not dev.pluginProps.get("power_alert_enabled", False):
            return
        try:
            threshold = float(dev.pluginProps.get("power_alert_watts", "0"))
        except (ValueError, TypeError):
            return

        if threshold <= 0:
            return

        was_alerting = self.power_alert_active.get(dev.id, False)

        if watts > threshold and not was_alerting:
            self.power_alert_active[dev.id] = True
            log(
                f'[{dev.name}] High power alert: {watts:.1f} W exceeds {threshold:.0f} W threshold', level="WARNING"
            )
            self._fire_trigger("highPowerAlert", dev.id)

        elif watts <= threshold and was_alerting:
            self.power_alert_active[dev.id] = False
            log(f'[{dev.name}] Power back within threshold: {watts:.1f} W')
            self._fire_trigger("powerBackWithinLimit", dev.id)   # finding 164

    # ---------------------------------------------------------------------------
    # Trigger helpers
    # ---------------------------------------------------------------------------

    def _fire_trigger(self, type_id, dev_id, event_props=None):
        """Execute any matching Indigo triggers for this event type and device."""
        for trigger in self.triggers:
            if trigger.pluginTypeId != type_id:
                continue
            # Check device filter — "any" or blank matches all
            t_dev = trigger.pluginProps.get("deviceId", "any")
            if t_dev and t_dev != "any" and str(dev_id) != t_dev:
                continue
            # For wired button press: apply optional input / press-type filters
            if type_id == "inputButtonPress" and event_props:
                t_input = trigger.pluginProps.get("inputId", "any")
                t_press = trigger.pluginProps.get("pressType", "any")
                if t_input != "any" and t_input != str(event_props.get("input_id", "0")):
                    continue
                if t_press != "any" and t_press != event_props.get("press_type", ""):
                    continue
            # For BLU button press: apply optional press-type / button-index filters
            if type_id == "bluButtonPress" and event_props:
                t_press = trigger.pluginProps.get("pressType", "any")
                t_idx   = trigger.pluginProps.get("buttonIdx", "any")
                if t_press != "any" and t_press != event_props.get("press_type", ""):
                    continue
                if t_idx != "any" and t_idx != str(event_props.get("button_idx", "1")):
                    continue
            try:
                indigo.trigger.execute(trigger)
            except Exception as exc:
                log(f'Trigger execute failed ({type_id}): {exc}', level="WARNING")

    def getAllShellyDevices(self, filter="", valuesDict=None, typeId="", targetId=0):
        """Dynamic list of all plugin devices for use in Events.xml selectors."""
        result = [("any", "Any Device")]
        for dev in sorted(indigo.devices.iter("self"), key=lambda d: d.name):
            result.append((str(dev.id), dev.name))
        return result

    def getRelayDevices(self, filter="", valuesDict=None, typeId="", targetId=0):
        """Relays, for the Switched Outside Indigo trigger."""
        # DELIBERATELY includes disabled relays, unlike _update_price_light()
        # and _set_price_light_all(). This is a picker: a trigger set up on a
        # relay that is disabled for now must still show its relay, or its
        # dialog goes blank. The two price-light functions send commands, so
        # they rightly skip what is disabled.
        result = [("any", "Any Relay")]
        for dev in sorted(indigo.devices.iter("self"), key=lambda d: d.name):
            if dev.deviceTypeId == "shellyRelay":
                result.append((str(dev.id), dev.name))
        return result

    def getVariableChoices(self, filter="", valuesDict=None, typeId="", targetId=0):
        """Every Indigo variable, for the price source menus."""
        # "none", not "": Indigo drops a menu option whose value is empty, so
        # the menu opened on the FIRST variable in the list and saving the
        # dialog stored it as the price source (found setting it up, 26-09-2026).
        result = [(PRICE_NONE, "- none -")]
        for var in sorted(indigo.variables, key=lambda v: v.name.lower()):
            result.append((str(var.id), var.name))
        return result

    def getInputDevices(self, filter="", valuesDict=None, typeId="", targetId=0):
        """Dynamic list of devices that have physical button inputs."""
        result = [("any", "Any Device")]
        for dev in sorted(indigo.devices.iter("self"), key=lambda d: d.name):
            if dev.deviceTypeId in INPUT_TYPES:
                result.append((str(dev.id), dev.name))
        return result

    def getBluDevices(self, filter="", valuesDict=None, typeId="", targetId=0):
        """Dynamic list of BLU Bluetooth button devices for Events.xml selectors."""
        result = [("any", "Any BLU Device")]
        for dev in sorted(indigo.devices.iter("self"), key=lambda d: d.name):
            if dev.deviceTypeId in BLU_TYPES:
                result.append((str(dev.id), dev.name))
        return result

    def getPMDevices(self, filter="", valuesDict=None, typeId="", targetId=0):
        """Dynamic list of devices that can fire the High Power Alert.

        Only shellyRelay (with PM) evaluates the threshold — _check_power_alert is
        called solely from _poll_relay, and the power_alert_* config fields exist
        only on the relay device type. Offering dimmer/RGBW PM devices here would
        list options whose trigger can never fire.
        """
        result = [("any", "Any Device")]
        for dev in sorted(indigo.devices.iter("self"), key=lambda d: d.name):
            if dev.deviceTypeId == "shellyRelay" and dev.pluginProps.get("has_pm", True):
                result.append((str(dev.id), dev.name))
        return result

    def getRGBWEffects(self, filter="", valuesDict=None, typeId="", targetId=0):
        """Dynamic list of RGBW built-in effects for Actions.xml."""
        return [(k, v) for k, v in sorted(RGBW_EFFECTS.items(), key=lambda x: int(x[0]))]

    # ---------------------------------------------------------------------------
    # Discovery
    # ---------------------------------------------------------------------------

    def _get_or_create_device_folder(self):
        folder_name = "ShellyDirect"
        for folder in indigo.devices.folders:
            if folder.name == folder_name:
                return folder.id
        folder = indigo.devices.folder.create(folder_name)
        log(f"Created device folder: {folder_name}")
        return folder.id

    def _existing_device_ips(self):
        ips = set()
        for dev in indigo.devices.iter("self"):
            if dev.deviceTypeId in GATEWAY_CHILD_TYPES:
                # v3.13: BLU records store their GATEWAY's IP — counting it
                # here made the gateway Shelly itself undiscoverable.
                continue
            ip = dev.pluginProps.get("ip_address", "").strip()
            if ip:
                ips.add(ip)
        return ips

    def _devices_with_mac(self, mac, first=None):
        """Every non-gateway device of this plugin with this MAC stored (the
        channels of one Shelly), `first` included even if the list is stale."""
        mac = normalise_mac(mac)
        out = [first] if first is not None else []
        seen = {first.id} if first is not None else set()
        for dev in indigo.devices.iter("self"):
            if dev.id in seen or dev.deviceTypeId in GATEWAY_CHILD_TYPES:
                continue
            if mac and normalise_mac(dev.pluginProps.get("mac_address", "")) == mac:
                out.append(dev)
                seen.add(dev.id)
        return out

    def _existing_device_macs(self):
        """Return {MAC: dev} for all plugin devices that have mac_address stored."""
        result = {}
        for dev in indigo.devices.iter("self"):
            if dev.deviceTypeId in GATEWAY_CHILD_TYPES:
                continue
            mac = normalise_mac(dev.pluginProps.get("mac_address", ""))
            if mac:
                result[mac] = dev
        return result

    def _backfill_mac(self, dev):
        """Fetch and store MAC address for devices created before MAC storage was added."""
        ip = dev.pluginProps.get("ip_address", "").strip()
        if not ip:
            return
        try:
            resp = self._rget(f"http://{ip}/rpc/Shelly.GetDeviceInfo", timeout=3)
            if resp.status_code == 200:
                mac = normalise_mac(resp.json().get("mac", ""))
                if mac:
                    holder = self._mac_held_elsewhere(dev, mac)
                    if holder:
                        self._say_learn_refused(dev, mac, ip, holder)
                        return
                    self._update_props(dev, {"mac_address": mac})
                    self.logger.debug(f"[{dev.name}] MAC backfilled: {mac}")
        except Exception as exc:
            self.logger.debug(f"[{dev.name}] MAC backfill failed: {exc}")

    def _build_device_name(self, shelly_name, label, ip, suffix=""):
        last_oct = ip.split(".")[-1]
        base     = f"{label} {last_oct}{suffix}"
        # Use Shelly's own name if the user has set one (not a MAC-based default)
        if shelly_name and not re.fullmatch(r".+-[0-9A-Fa-f]{6}", shelly_name):
            base = f"{shelly_name}{suffix}"
        name = base
        n    = 2
        while name in indigo.devices:
            name = f"{base} ({n})"
            n   += 1
        return name

    def _is_cover_mode(self, ip, data=None, why=None):
        """Return True/False for a definitive answer, None when INCONCLUSIVE
        (v3.14 — a transient timeout on the flaky subnet used to read as
        'not cover mode' and permanently misclassify a 2PM as two relays;
        discovery now skips the device this run and retries next time).

        The `profile` in the Shelly.GetDeviceInfo answer (`data`), which a
        Shelly gives without its sign-in, settles it first. A Shelly with a
        password answers the cover probe 401 or 403 when asked without it,
        which is no answer at all (AUDIT-P6a N1): None, and "sign-in" is
        added to `why` when it is a list."""
        profile = (data or {}).get("profile") if isinstance(data, dict) else None
        if isinstance(profile, str) and profile.strip():
            return profile.strip().lower() == "cover"
        try:
            resp = self._rget(f"http://{ip}/rpc/Cover.GetStatus?id=0", timeout=2)
            if resp.status_code == 200:
                return "state" in resp.json()
            if resp.status_code in (401, 403):
                if isinstance(why, list):
                    why.append("sign-in")
                return None    # it wants a password: unknown, not "no"
            return False   # answered, not a cover profile
        except Exception:
            return None    # unreachable — don't guess

    def _create_device(self, ip, type_id, has_pm, name, folder_id, extra_props=None):
        props = {
            "ip_address":           ip,
            "has_pm":               has_pm,
            "poll_interval":        "30",
            "detail_interval":      "300",
            "lock_off":             False,
            "channel_id":           "0",
            "addon_temp":           False,
            "mirror_to_variable":   False,
            "power_alert_enabled":  False,
            "power_alert_watts":    "2000",
        }
        if extra_props:
            props.update(extra_props)
        if _is_stopping(self):
            return None                 # nothing is created once the plugin is stopping
        try:
            dev = indigo.device.create(
                protocol     = indigo.kProtocol.Plugin,
                name         = name,
                pluginId     = PLUGIN_ID,
                deviceTypeId = type_id,
                folder       = folder_id,
                props        = props,
            )
            return dev
        except Exception as exc:
            log(f"[Discovery] Could not create device for {ip}: {exc}", level="ERROR")
            return None

    # ---------------------------------------------------------------------------
    # Discovered Shellys — remembered, never created automatically (v4.4.0)
    # ---------------------------------------------------------------------------
    # Sources: every mDNS advertisement (probed once, re-probed after
    # DISCOVERED_REPROBE_SECS or when the address changes), the probe-only
    # subnet scan, and the older Discover Shelly Devices run. Readers: the
    # "Discovered Shelly" menu in every IP device dialog, and Plugins ->
    # ShellyDirect -> Create Indigo Devices...

    def _remember_shelly(self, ip, data, label, has_pm, base_type, num_ch,
                         cover_mode="probe"):
        """Record one classified Shelly in the discovered list. Returns the entry.

        cover_mode "probe" asks the Shelly (multi-relay devices only); a probe
        that cannot reach it leaves cover_mode None, and channel_specs() then
        offers nothing for it rather than guess relay vs blind.
        """
        mac = normalise_mac((data or {}).get("mac", ""))
        if not mac or not ip:
            return None
        try:
            multi = int(num_ch or 1) > 1
        except (TypeError, ValueError):
            multi = False
        why = []
        if cover_mode == "probe":
            cover_mode = (self._is_cover_mode(ip, data, why)
                          if base_type == "shellyRelay" and multi else False)
        entry = {
            "mac":           mac,
            "raw_mac":       str(data.get("mac", "") or "").strip(),
            "ip":            ip,
            "name":          str(data.get("name", "") or "").strip(),
            "model":         str(data.get("model", "") or data.get("app", "") or ""),
            "gen":           str(data.get("gen", "?")),
            "label":         str(label or ""),
            "specs":         channel_specs(label, has_pm, base_type, num_ch, cover_mode),
            "cover_unknown": cover_mode is None,
            "needs_sign_in": "sign-in" in why,
            "seen":          time.time(),
        }
        with self._discovered_lock:
            self._discovered[mac] = entry
        return entry

    def _probe_shelly(self, ip, timeout=2):
        """Ask whatever answers at ip what it is, and remember it. Creates nothing.

        Returns the entry, or None (not a Gen 2+ Shelly, unreachable, or no
        controllable type identified). Gen 1 answers 404 here and is skipped:
        the ShellyGen1 plugin owns those.
        """
        if _is_stopping(self) or not ip:
            return None
        with self._discovered_lock:
            if ip in self._probing:
                return None
            self._probing.add(ip)
        try:
            resp = self._rget(f"http://{ip}/rpc/Shelly.GetDeviceInfo", timeout=timeout)
            if resp.status_code != 200:
                return None
            data = resp.json()
            if not isinstance(data, dict) or not normalise_mac(data.get("mac", "")):
                return None
            classified = self._classify_shelly(ip, data, say=self.logger.debug)
            if classified is None:
                return None
            label, has_pm, base_type, num_ch = classified
            return self._remember_shelly(ip, data, label, has_pm, base_type, num_ch)
        except Exception as exc:
            self.logger.debug(f"[Discovered] probe {ip}: {exc}")
            return None
        finally:
            with self._discovered_lock:
                self._probing.discard(ip)

    def _probe_soon(self, mac, ip, force=False):
        """Probe a Shelly mDNS has just announced, on a short-lived thread,
        unless it was probed recently at the same address. Returns the thread
        or None."""
        lock = getattr(self, "_discovered_lock", None)
        mac  = normalise_mac(mac)
        if lock is None or not mac or not ip or _is_stopping(self):
            return None
        with lock:
            entry = self._discovered.get(mac)
            fresh = (entry is not None and entry.get("ip") == ip
                     and not entry.get("cover_unknown")
                     and (time.time() - entry.get("seen", 0)) < DISCOVERED_REPROBE_SECS)
            if (fresh and not force) or ip in self._probing:
                return None
        worker = threading.Thread(target=self._probe_shelly, args=(ip,), daemon=True)
        worker.start()
        return worker

    def _probe_known_shellys(self, force=False, wait=0.0):
        """Probe every Shelly mDNS currently knows about. With wait > 0, give
        the probes up to that many seconds to finish so a dialog that asked
        can show the result straight away."""
        with self._mdns_lock:
            known = [(mac, rec[0]) for mac, rec in self._mdns_map.items()]
        workers = [w for w in (self._probe_soon(mac, ip, force=force) for mac, ip in known) if w]
        deadline = time.time() + max(0.0, float(wait))
        for w in workers:
            left = deadline - time.time()
            if left <= 0:
                break
            w.join(left)
        return len(workers)

    def _scan_only_thread(self, subnets):
        """Probe every address on the given /24s and remember the Shellys found.
        Unlike Discover Shelly Devices, this creates NO Indigo devices."""
        try:
            ips = [f"{sn}.{i}" for sn in subnets for i in range(1, 255)]
            log(f"[Discovered] Scanning {', '.join(f'{sn}.x' for sn in subnets)} for "
                f"Shellys -- nothing will be created ...")
            with concurrent.futures.ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
                results = list(pool.map(lambda a: self._probe_shelly(a, timeout=1), ips))
            if _is_stopping(self):
                return
            found    = [e for e in results if e]
            assigned = self._assigned_channels()
            free     = sum(1 for e in found for s in e["specs"]
                           if channel_owner(e, s, assigned) is None)
            log(f"[Discovered] Scan complete: {count_words(len(found), 'Shelly device')} "
                f"found, {count_words(free, 'channel')} not yet in Indigo. Use Plugins -> "
                f"ShellyDirect -> Create Indigo Devices..., or a device's Discovered "
                f"Shelly menu.")
        except Exception as exc:
            log(f"[Discovered] Scan failed: {exc}", level="ERROR")
        finally:
            self._scan_running = False

    def _assigned_channels(self):
        """{(identity, channel): (dev_id, dev_name)} for every plugin device that
        owns a Shelly channel. Identity is the stored MAC, or the stored IP
        when no MAC is stored. Disabled devices still own their channel (they
        would collide the moment they were enabled). BLU devices live on their
        gateway's address and own no channel of it."""
        assigned = {}
        for dev in indigo.devices.iter("self"):
            if dev.deviceTypeId in GATEWAY_CHILD_TYPES:
                continue
            props = dev.pluginProps
            chan  = str(props.get("channel_id", "0") or "0")
            ident = (normalise_mac(props.get("mac_address", ""))
                     or str(props.get("ip_address", "") or "").strip())
            if ident:
                assigned.setdefault((ident, chan), (dev.id, dev.name))
        return assigned

    def _discovered_entries(self):
        """Snapshot of the discovered list, sorted by the name a person sees."""
        with self._discovered_lock:
            entries = [dict(e) for e in self._discovered.values()]
        return sorted(entries, key=lambda e: (shelly_display_name(e).lower(), e.get("ip", "")))

    def _lookup_pick(self, key):
        """(entry, spec) for a Discovered Shelly menu id, or None."""
        parsed = parse_pick_key(key)
        if parsed is None:
            return None
        mac, type_id, channel = parsed
        with self._discovered_lock:
            entry = self._discovered.get(mac)
            entry = dict(entry) if entry else None
        if not entry:
            return None
        for spec in entry["specs"]:
            if spec["type_id"] == type_id and spec["channel"] == channel:
                return entry, spec
        return None

    @staticmethod
    def _pick_label(entry, spec):
        name  = shelly_display_name(entry) + spec.get("suffix", "")
        model = entry.get("label", "")
        if model and model != shelly_display_name(entry):
            return f"{name}  ({entry.get('ip', '')}, {model})"
        return f"{name}  ({entry.get('ip', '')})"

    # ── Device dialog: Discovered Shelly menu ────────────────────────────────

    def getDiscoveredChannels(self, filter="", valuesDict=None, typeId="", targetId=0):
        """Discovered channels of THIS device type that no other Indigo device
        owns. The device being edited keeps its own channel in the list."""
        try:
            assigned = self._assigned_channels()
            rows = []
            for entry in self._discovered_entries():
                for spec in entry["specs"]:
                    if spec["type_id"] != typeId:
                        continue
                    owner = channel_owner(entry, spec, assigned)
                    if owner and owner[0] != targetId:
                        continue
                    rows.append((pick_key(entry["mac"], spec["type_id"], spec["channel"]),
                                 self._pick_label(entry, spec)))
            head = ("- pick a Shelly found on the network, or type the address below -"
                    if rows else
                    "- none found yet: click Refresh, or type the address below -")
            return [(NO_PICK, head)] + rows
        except Exception as exc:
            log(f"Discovered Shelly list failed: {exc}", level="WARNING")
            return [(NO_PICK, "- list unavailable, see the Event Log -")]

    def discoveredChannelPicked(self, valuesDict, typeId="", devId=0):
        """Fill the address, channel and power-monitoring fields from the pick.
        The MAC is stored by validateDeviceConfigUi, and only if the address
        and channel still match the pick when the dialog is saved."""
        found = self._lookup_pick(valuesDict.get("shelly_pick"))
        if not found:
            return valuesDict
        entry, spec = found
        valuesDict["ip_address"] = entry["ip"]
        valuesDict["channel_id"] = str(spec["channel"])
        valuesDict["has_pm"]     = bool(spec["has_pm"])
        if "is_3phase" in spec["extra"]:
            valuesDict["is_3phase"] = bool(spec["extra"]["is_3phase"])
        return valuesDict

    def refreshDiscoveredShellys(self, valuesDict=None, typeId="", devId=0):
        """Re-ask every Shelly mDNS knows about, waiting up to 3 s, so the
        Discovered Shelly lists show what is on the network now."""
        try:
            n = self._probe_known_shellys(force=True, wait=3.0)
            self.logger.debug(f"[Discovered] refresh: {n} Shelly(s) re-probed")
        except Exception as exc:
            log(f"Refreshing discovered Shellys failed: {exc}", level="WARNING")
        return valuesDict

    def _validate_pick(self, values_dict, type_id, dev_id, errors):
        """Device dialog save: store the picked Shelly's MAC when the address
        and channel still match it; refuse a channel another device took while
        the dialog was open. A pick the user then overrode by typing is
        dropped, and the typed address is used as before."""
        key = values_dict.get("shelly_pick", NO_PICK)
        if not key or key == NO_PICK:
            return
        found = self._lookup_pick(key)
        if not found:
            return          # list lost (plugin restarted): the typed fields stand
        entry, spec = found
        ip   = str(values_dict.get("ip_address", "") or "").strip()
        chan = str(values_dict.get("channel_id", "0") or "0")
        if spec["type_id"] != type_id or ip != entry["ip"] or chan != str(spec["channel"]):
            values_dict["shelly_pick"] = NO_PICK
            return
        owner = channel_owner(entry, spec, self._assigned_channels())
        if owner and owner[0] != dev_id:
            errors["shelly_pick"] = (f"That channel is already the Indigo device "
                                     f"\"{owner[1]}\". Pick another, or edit that device.")
            return
        values_dict["mac_address"] = entry["raw_mac"] or entry["mac"]

    # ── Plugins -> ShellyDirect -> Create Indigo Devices... ──────────────────

    def getDiscoveredShellys(self, filter="", valuesDict=None, typeId="", targetId=0):
        try:
            assigned = self._assigned_channels()
            rows, with_free = [], 0
            for entry in self._discovered_entries():
                total = len(entry["specs"])
                free  = sum(1 for s in entry["specs"] if channel_owner(entry, s, assigned) is None)
                if entry.get("needs_sign_in"):
                    state = "has a password - add it by its address to use it"
                elif entry.get("cover_unknown"):
                    state = "relay or blind mode unknown - Refresh to retry"
                elif free:
                    state = f"{free} of {total} not in Indigo"
                    with_free += 1
                else:
                    state = "all in Indigo"
                rows.append((entry["mac"],
                             f"{shelly_display_name(entry)}  ({entry['ip']}, "
                             f"{entry.get('label', '')}) - {state}"))
            if not rows:
                return [(ALL_SHELLYS, "- none found yet: click Refresh or Scan below -")]
            head = (f"All discovered Shellys ({count_words(with_free, 'Shelly', 'Shellys')} "
                    f"with devices to create)")
            return [(ALL_SHELLYS, head)] + rows
        except Exception as exc:
            log(f"Discovered Shellys list failed: {exc}", level="WARNING")
            return [(ALL_SHELLYS, "- list unavailable, see the Event Log -")]

    def menuScanForShellys(self, valuesDict=None, typeId=""):
        """Dialog button: probe-only scan of the configured subnets."""
        if not self.subnets:
            log("No discovery subnets configured, so there is nothing to scan. Set "
                "Discovery Subnets in Plugins -> ShellyDirect -> Configure.", level="WARNING")
        elif self._scan_running:
            log("[Discovered] A scan is already running.")
        else:
            self._scan_running = True
            threading.Thread(target=self._scan_only_thread, args=(list(self.subnets),),
                             daemon=True).start()
        return valuesDict

    def menuCreateDiscoveredDevices(self, valuesDict, typeId=""):
        """Create the ticked kinds of device for the chosen Shelly (or all),
        skipping every channel that is already an Indigo device. Network checks
        and creation run on a worker thread; results go to the Event Log."""
        errors = indigo.Dict()
        types  = set()
        for field, family in CREATE_FAMILIES.items():
            if as_bool(valuesDict.get(field), True):
                types.update(family)
        if not types:
            errors["inc_relays"] = "Tick at least one kind of device to create."
            return (False, valuesDict, errors)
        if self._create_lock.locked():
            errors["shelly_choice"] = "Devices are still being created from the last run."
            return (False, valuesDict, errors)

        choice  = valuesDict.get("shelly_choice") or ALL_SHELLYS
        entries = self._discovered_entries()
        if choice != ALL_SHELLYS:
            entries = [e for e in entries if e["mac"] == normalise_mac(choice)]
        assigned = self._assigned_channels()
        work = []
        for entry in entries:
            wanted = [s for s in entry["specs"]
                      if s["type_id"] in types and channel_owner(entry, s, assigned) is None]
            if wanted:
                work.append(entry)
        if not work:
            errors["shelly_choice"] = ("Nothing to create: every matching channel is "
                                       "already an Indigo device, or nothing has been "
                                       "found yet (click Refresh or Scan).")
            return (False, valuesDict, errors)
        threading.Thread(target=self._create_discovered_thread, args=(work, types),
                         daemon=True).start()
        return True

    def _create_discovered_thread(self, entries, types):
        """Worker for Create Indigo Devices... One device per free channel.

        Before creating, the Shelly is asked for its MAC at the address it
        will be stored under (mDNS's current address first), so a Shelly that
        has moved, or an address now held by a different box, is not bound.
        The owned-channel check is repeated here because a dialog save or a
        Discover run may have taken a channel since the menu was opened.
        """
        with self._create_lock:
            created, refused = [], []
            folder_id = self._get_or_create_device_folder()
            for entry in entries:
                if _is_stopping(self):
                    return
                mac = entry["mac"]
                ip  = None
                for candidate in dict.fromkeys(a for a in (self._mdns_lookup(mac), entry["ip"]) if a):
                    if normalise_mac(self._read_device_mac(candidate)) == mac:
                        ip = candidate
                        break
                name = shelly_display_name(entry)
                if ip is None:
                    refused.append(name)
                    log(f"[Create] {name} ({mac}) did not answer at {entry['ip']} -- "
                        f"skipped. Click Refresh or Scan and try again.", level="WARNING")
                    continue
                here     = dict(entry, ip=ip)
                assigned = self._assigned_channels()
                for spec in entry["specs"]:
                    if spec["type_id"] not in types or channel_owner(here, spec, assigned):
                        continue
                    dev_name = self._build_device_name(entry["name"], spec["label"], ip,
                                                       spec["suffix"])
                    extra = dict(spec["extra"])
                    extra["mac_address"] = entry["raw_mac"] or mac
                    new_dev = self._create_device(ip, spec["type_id"], spec["has_pm"],
                                                  dev_name, folder_id, extra)
                    if new_dev:
                        created.append(new_dev.name)
                        assigned[(mac, str(spec["channel"]))] = (new_dev.id, new_dev.name)
                        log(f"[Create] {ip:<18} {entry.get('label', ''):<22} "
                            f"-- created '{new_dev.name}'")
            log(f"Create Indigo Devices: {count_words(len(created), 'device')} created"
                + (f", {count_words(len(refused), 'Shelly', 'Shellys')} skipped (not answering)"
                   if refused else ""))
            for n in created:
                log(f"  [+] {n}")

    def _classify_shelly(self, ip, data, say=None):
        """(label, has_pm, base_type, num_ch) for the Shelly that answered
        Shelly.GetDeviceInfo with data, or None when no controllable Indigo
        type could be identified (it is retried next time).

        Moved out of _discover_thread unchanged in v4.4.0 so the probe-only
        scan and mDNS probes classify a Shelly exactly as discovery does.
        say is the logger for the per-device lines (discovery: log; the quiet
        background probes: self.logger.debug).
        """
        say   = say or log
        app   = data.get("app",   "")
        model = data.get("model", app or "Unknown")
        info  = app_info_for(app)

        if info:
            label, has_pm, base_type, num_ch = info
        else:
            # App not in the curated APP_INFO table — classify from the
            # device's live component set (Shelly.GetConfig) instead of
            # blindly assuming a single relay. Without this, an unknown
            # model that is really a dimmer/cover/RGBW/multi-channel was
            # created as the wrong type (or lost channels). detect_shelly_
            # devices returns one spec per channel; feed the first spec's
            # type + the channel count into the existing creation logic
            # below (which already handles num_ch channels + cover mode).
            specs = []
            try:
                cfg = self._rget(f"http://{ip}/rpc/Shelly.GetConfig", timeout=1)
                if cfg.status_code in (401, 403):
                    # A password: what it is cannot be read without the
                    # sign-in, which goes only to a bound address (N1).
                    say(f"[Discovery] {ip:<18} app={app or '(none)'} {SIGN_IN_NEEDED}")
                    return None
                if cfg.status_code == 200:
                    specs = detect_shelly_devices(data, list(cfg.json().keys()))
            except Exception:
                specs = []
            if specs:
                base_type = specs[0]["device_type_id"]
                has_pm    = bool(specs[0]["has_pm"])
                num_ch    = len(specs)
                label     = model
                # v3.13: switch-classified unknowns get one PM probe —
                # the component heuristic (pm1/em only) marked PM-capable
                # relays as no-PM and their power data was then discarded.
                if base_type == "shellyRelay" and not has_pm:
                    try:
                        sw = self._rget(f"http://{ip}/rpc/Switch.GetStatus?id=0",
                                        timeout=1)
                        if sw.status_code in (401, 403):
                            say(f"[Discovery] {ip:<18} app={app or '(none)'} "
                                f"{SIGN_IN_NEEDED}")
                            return None        # unknown, never "no meter"
                        if sw.status_code == 200 and "apower" in (sw.json() or {}):
                            has_pm = True
                    except Exception:
                        pass
                say(f"[Discovery] {ip:<18} app={app or '(none)'} not in table "
                    f"-- classified from components as {base_type} x{num_ch}")
            else:
                # v3.13: honour the classifier's contract — an EMPTY spec
                # list means no controllable components were found, so
                # never persist a guessed relay. (A GetConfig FAILURE
                # also lands here; the device is retried next run.)
                say(f"[Discovery] {ip:<18} app={app or '(none)'} not in "
                    f"table and no controllable components identified "
                    f"-- skipped (will retry next discovery)")
                return None
        return label, has_pm, base_type, num_ch

    def _discover_thread(self, subnet):
        found         = []
        created       = []
        skipped       = []
        existing_ips  = self._existing_device_ips()
        existing_macs = self._existing_device_macs()
        folder_id     = self._get_or_create_device_folder()

        unexpected = 0
        for i in range(1, 255):
            if _is_stopping(self):
                return                  # nothing is created or written once stopping
            ip = f"{subnet}.{i}"
            holding_create_lock = False
            if i % 64 == 0:
                # v3.15: progress feedback — a sparse subnet used to mean
                # minutes of total silence.
                log(f"[Discovery] {subnet}.x scan progress: {i}/254 "
                    f"({len(found)} Shelly device(s) so far)")
            try:
                resp = self._rget(f"http://{ip}/rpc/Shelly.GetDeviceInfo", timeout=1)
                if resp.status_code != 200:
                    continue

                data  = resp.json()
                name  = data.get("name",  "")
                mac   = data.get("mac",   "")
                gen   = data.get("gen",   "?")
                classified = self._classify_shelly(ip, data)
                if classified is None:
                    skipped.append(ip)
                    continue
                label, has_pm, base_type, num_ch = classified
                self._remember_shelly(ip, data, label, has_pm, base_type, num_ch)

                found.append(ip)

                # v4.4.1: the two snapshots above were taken when the scan
                # started, which can be minutes ago. Create Indigo Devices may
                # have made this very Shelly since (live-hit 06-Nov-2026: a
                # second 'Conservatory Test Plug (2)'). Take the create lock,
                # which that menu holds while it works, and re-read both.
                self._create_lock.acquire()
                holding_create_lock = True
                if _is_stopping(self):
                    return              # stopped while this Shelly was being asked
                existing_ips  = self._existing_device_ips()
                existing_macs = self._existing_device_macs()

                # MAC-based match: device moved to a new IP — update the existing
                # Indigo device rather than creating a duplicate.
                mac_upper = normalise_mac(mac)
                if mac_upper and mac_upper in existing_macs:
                    old_dev     = existing_macs[mac_upper]
                    old_ip      = old_dev.pluginProps.get("ip_address", "")
                    was_offline = not old_dev.states.get("deviceOnline", True)
                    if old_ip != ip:
                        # Every channel of the Shelly moves, not just one.
                        for sib in self._devices_with_mac(mac_upper, old_dev):
                            if _is_stopping(self):
                                return
                            if sib.pluginProps.get("ip_address", "").strip() == ip:
                                continue
                            self._update_props(sib, {"ip_address": ip})
                            self._identity_cleared(sib)
                        # v3.13: keep the scan snapshots current — the freed
                        # old IP must be creatable for a NEW device later in
                        # this same run, and the new IP is now taken.
                        existing_ips.discard(old_ip)
                        existing_ips.add(ip)
                        # The address change restarts the device, and the
                        # restart re-points its webhooks. A second configure
                        # started here raced it (v3.19.0).
                        log(
                            f"[Discovery] {old_dev.name:<30} IP updated {old_ip} -> {ip} -- reconfiguring webhooks"
                        )
                    elif was_offline:
                        log(
                            f"[Discovery] {old_dev.name:<30} {ip:<18} -- reachable but offline, repairing webhooks"
                        )
                        threading.Thread(
                            target=self._configure_webhooks, args=(old_dev,), daemon=True
                        ).start()
                    else:
                        log(
                            f"[Discovery] {old_dev.name:<30} {ip:<18} -- already configured"
                        )
                    skipped.append(ip)
                    continue

                if ip in existing_ips:
                    # v3.13: verify the LIVE MAC against the stored one — a
                    # replaced device at the same IP was silently misbound, and
                    # its stale stored MAC could later hijack this record.
                    # DELIBERATELY no enabled/configured guard, unlike
                    # _link_devices(): a disabled record still owns its address,
                    # and missing it here would bind a replaced box to the wrong
                    # record or create a duplicate.
                    ip_dev = next((d for d in indigo.devices.iter("self")
                                   if d.deviceTypeId not in GATEWAY_CHILD_TYPES
                                   and d.pluginProps.get("ip_address", "").strip() == ip),
                                  None)
                    if ip_dev is not None and mac_upper:
                        stored = normalise_mac(ip_dev.pluginProps.get("mac_address", ""))
                        if stored and stored != mac_upper:
                            # v3.16.0: do NOT adopt the live MAC here. Identity is
                            # the MAC, so a different MAC at this address means the
                            # record is pointed at the wrong box — rewriting its
                            # identity would make the mistake permanent. Say so and
                            # leave it; the poll gate refuses to write meanwhile.
                            # v4.3.0: flag it, so the poll gate stops writing now
                            # and Accept Replaced Shellys can act on it.
                            self._flag_identity_bad(ip_dev.id, ip, mac_upper)
                            log(f"[Discovery] {ip_dev.name:<30} {ip:<18} -- {mac_upper} "
                                f"answers here, but this device is {stored}. Its stored "
                                f"address is wrong (or the hardware was replaced). No "
                                f"data is being recorded for it and no commands are "
                                f"sent to it. Correct the address, or "
                                f"if the unit really was swapped use Plugins -> Shelly "
                                f"Direct -> Accept Replaced Shellys.", level="WARNING")
                        elif not stored and not _is_stopping(self):
                            self._update_props(ip_dev, {"mac_address": mac_upper})
                            existing_macs[mac_upper] = ip_dev
                    log(
                        f"[Discovery] {ip:<18} gen={gen}  {label:<22} -- already configured"
                    )
                    skipped.append(ip)
                    continue

                # EM special case: num_ch == 3 encodes the 3-PHASE profile
                # (Pro 3EM family) — that is ONE device, not three channels.
                em_3phase = (base_type == "shellyEM" and num_ch == 3)

                # Multi-channel: one Indigo device per channel for EVERY
                # channel-addressable type (v3.12 — the old gate applied only
                # to shellyRelay, so a Pro Dimmer 2PM or a multi-EM1 device
                # silently lost every channel but the first). Relay types
                # still get the cover-mode probe first: a multi-relay Shelly
                # in cover profile becomes ONE cover device.
                if num_ch > 1 and not em_3phase:
                    why = []
                    cover_mode = (self._is_cover_mode(ip, data, why)
                                  if base_type == "shellyRelay" else False)
                    if cover_mode is None:
                        if why:
                            log(f"[Discovery] {ip:<18} {SIGN_IN_NEEDED}")
                        else:
                            log(f"[Discovery] {ip:<18} cover-mode probe inconclusive "
                                f"(device unreachable) -- skipped this run")
                        skipped.append(ip)
                        continue
                    if cover_mode:
                        dev_name = self._build_device_name(name, label + " Cover", ip)
                        new_dev  = self._create_device(
                            ip, "shellyCover", False, dev_name, folder_id,
                            {"poll_interval": "10", "mac_address": mac}
                        )
                        if new_dev:
                            created.append(new_dev.name)
                            log(
                                f"[Discovery] {ip:<18} gen={gen}  {label:<22} "
                                f"-- created '{new_dev.name}' (cover mode)"
                            )
                        continue

                    # Create N devices, one per channel
                    for ch in range(num_ch):
                        suffix   = f" Ch{ch + 1}"
                        dev_name = self._build_device_name(name, label, ip, suffix)
                        extra    = {"channel_id": str(ch), "mac_address": mac}
                        if base_type == "shellyEM":
                            extra["is_3phase"] = False   # multi-channel EM = EM1 components
                        if base_type == "shellyCover":
                            extra["poll_interval"] = "10"
                        new_dev  = self._create_device(
                            ip, base_type, has_pm, dev_name, folder_id, extra
                        )
                        if new_dev:
                            created.append(new_dev.name)
                    log(
                        f"[Discovery] {ip:<18} gen={gen}  {label:<22} "
                        f"-- created {num_ch} channel device(s)"
                    )
                    existing_ips.add(ip)                      # keep the scan
                    if mac_upper and new_dev:                 # snapshots current
                        existing_macs[mac_upper] = new_dev    # (v3.13)
                    continue

                # Single device
                dev_name = self._build_device_name(name, label, ip)
                extra    = {"mac_address": mac}
                if base_type == "shellyEM":
                    extra["is_3phase"] = em_3phase
                if base_type == "shellyCover":
                    extra["poll_interval"] = "10"

                new_dev = self._create_device(ip, base_type, has_pm, dev_name, folder_id, extra)
                if new_dev:
                    created.append(new_dev.name)
                    existing_ips.add(ip)
                    if mac_upper:
                        existing_macs[mac_upper] = new_dev
                    pm_str = "PM" if has_pm else "no PM"
                    log(
                        f"[Discovery] {ip:<18} gen={gen}  {label:<22} "
                        f"name={name or '(none)'}  mac={mac}  ({pm_str})  "
                        f"-- created '{new_dev.name}'"
                    )

            except (OSError, ValueError):
                pass                    # nothing there, or not a Shelly's answer
            except Exception as exc:
                # A device that could not be created or updated must say why,
                # once a run; the rest go to the plugin's own log.
                unexpected += 1
                if unexpected == 1:
                    log(f"[Discovery] {ip:<18} -- not completed: {exc}", level="WARNING")
                else:
                    self.logger.debug(f"[Discovery] {ip}: {exc}")
            finally:
                if holding_create_lock:
                    self._create_lock.release()

        # v3.15: say which configured devices on this subnet were NOT seen —
        # discovery used to report only what it found.
        unseen = []
        for dev in indigo.devices.iter("self"):
            if not dev.enabled or dev.deviceTypeId in GATEWAY_CHILD_TYPES:
                continue
            dip = dev.pluginProps.get("ip_address", "").strip()
            if dip.startswith(f"{subnet}.") and dip not in found and dip not in skipped:
                unseen.append(f"{dev.name} ({dip})")
        if unseen:
            log(f"[Discovery] {len(unseen)} configured device(s) on {subnet}.x did "
                f"NOT respond: " + ", ".join(sorted(set(unseen))), level="WARNING")

        total = len(found)
        if total == 0:
            log(f"Discovery complete: no Shelly devices found on {subnet}.0/24")
        else:
            log(
                f"Discovery complete: {total} found  |  "
                f"{len(created)} created  |  {len(skipped)} already configured"
            )
            for n in created:
                log(f"  [+] {n}")

    # ---------------------------------------------------------------------------
    # Menu handlers
    # ---------------------------------------------------------------------------

    def _banner_extras(self):
        """One source of truth for the diagnostic banner lines — used by both
        showPluginInfo and Test Shelly Connection (estate convention)."""
        devs    = [d for d in indigo.devices.iter("self")]
        online  = sum(1 for d in devs if d.states.get("deviceOnline", False))
        # v4.5.0: named from the links themselves, as liveConnection is.
        missing = self._live_report()[1] if self._links else []
        extras = [
            ("Webhook Port:",      str(self.webhook_port)),
            ("Webhook Listener:",  "running" if getattr(self, "webhook_server", None) else "NOT RUNNING"),
            ("Indigo Server IP:",  self.server_ip or "(not configured)"),
            ("Discovery Subnets:", self.subnets_raw or "(not configured)"),
            ("Devices:",           f"{len(devs)} ({online} online)"),
            ("mDNS Browser:",      ("running" if self._zc else "not running")
                                   + f" ({len(self._mdns_map)} Shellys seen)"),
            ("Live Connections:",  (f"{sum(1 for lk in self._links.values() if lk.live())} of "
                                    f"{len(self._links)} Shellys" if self._links
                                    else ("off" if not self.live_connection else "none yet"))),
            ("No Live Connection:", short_name_list(missing)),
            ("Shelly Passwords:",  password_summary(self, devs)),
            ("Firmware Notify:",   "Yes" if self.firmware_notify else "No"),
            ("Timestamps in Log:", "ON" if self.timestamp_enabled else "OFF"),
        ] + support_banner_lines(self, devs)
        return [(label, value) for label, value in extras
                if label != "No Live Connection:" or missing]

    def showPluginInfo(self, valuesDict=None, typeId=None):
        extras = self._banner_extras()
        if log_startup_banner:
            log_startup_banner(self.pluginId, self.pluginDisplayName, self.pluginVersion, extras=extras)
        else:
            indigo.server.log(f"{self.pluginDisplayName} v{self.pluginVersion}")
            for label, value in extras:
                indigo.server.log(f"  {label} {value}")

    def menuTestConnection(self, values_dict=None, type_id=""):
        """Menu: full banner + live checks in one log dump (estate convention —
        exactly what a user pastes into a forum support post). v3.15."""
        self.showPluginInfo()

        def _run_checks():
            problems = []
            if not self.server_ip:
                problems.append("no Indigo server IP configured (webhooks cannot work)")
            if not getattr(self, "webhook_server", None):
                problems.append(f"webhook listener is NOT running on port "
                                f"{self.webhook_port} (port collision?)")
            if not self.subnets:
                problems.append("no discovery subnets configured")
            devs = [d for d in indigo.devices.iter("self")
                    if d.enabled and d.configured
                    and d.deviceTypeId not in GATEWAY_CHILD_TYPES
                    and d.deviceTypeId not in PUSH_ONLY_TYPES]
            unreachable = []
            hook_lines, hooks_read = [], set()
            for dev in devs:
                ip = dev.pluginProps.get("ip_address", "").strip()
                if not ip:
                    continue
                try:
                    r = self._rget(f"http://{ip}/rpc/Shelly.GetDeviceInfo", timeout=2)
                    if r.status_code != 200:
                        unreachable.append(f"{dev.name} ({ip}: HTTP {r.status_code})")
                        continue
                except Exception:
                    unreachable.append(f"{dev.name} ({ip}: no route/timeout)")
                    continue
                # Finding 125: the other direction. One read of the Shelly's
                # webhook list (channels share one Shelly, so it is read once).
                if ip not in hooks_read:
                    hooks_read.add(ip)
                    hook_lines.append(self._webhook_target_line(dev, ip))
            if unreachable:
                problems.append(f"{len(unreachable)} device(s) unreachable: "
                                + ", ".join(unreachable))
            for line in hook_lines:
                self.logger.info(f"Webhooks: {line}")
            if problems:
                for pr in problems:
                    self.logger.error(f"Connection test FAILED — {pr}")
            else:
                self.logger.info(f"Connection test PASSED — listener up, all "
                                 f"{len(devs)} pollable device(s) reachable")

        # Serial network I/O — run off the menu thread (estate rule).
        threading.Thread(target=_run_checks, daemon=True).start()
        return True

    def _webhook_target_line(self, dev, ip):
        """Read one Shelly's Webhook.List (read only) and say whether this
        plugin's hooks on it point at this Mac (finding 125)."""
        label = f"{dev.name} ({ip})"
        try:
            r = self._rget(f"http://{ip}/rpc/Webhook.List", timeout=2)
            if r.status_code != 200:
                return f"{label}: its webhooks could not be read (HTTP {r.status_code})."
            body  = r.json()
            hooks = body.get("hooks", []) if isinstance(body, dict) else None
            if not isinstance(hooks, list):
                return f"{label}: its webhook list could not be read."
        except Exception as exc:
            return f"{label}: its webhooks could not be read ({exc})."
        return webhook_target_summary(label, hooks, self.server_ip, self.webhook_port)

    def menuToggleTimestamps(self):
        self.timestamp_enabled = not self.timestamp_enabled
        self.pluginPrefs["timestampEnabled"] = self.timestamp_enabled
        if self._ts_filter:
            self._ts_filter.enabled = self.timestamp_enabled
        state = "ON" if self.timestamp_enabled else "OFF"
        indigo.server.log(f"[{self.pluginDisplayName}] Timestamps in Log -> {state}")
