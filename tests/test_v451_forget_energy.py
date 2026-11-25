#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_v451_forget_energy.py
# Description: Deleting a device removes its energy history at once (v4.5.1).
#              Until then the entry stayed in energy_data, in memory and in the
#              file, until the next plugin start pruned it.
# Author:      CliveS & Claude Fable 5.2
# Date:        25-11-2026
# Version:     1.0

import threading


class Host:
    """Carries only what _forget_energy touches."""

    def __init__(self, plugin_mod):
        self.energy_data = {"__meta__": {"last_date": "2026-11-25"},
                            "111": {"day_baseline_wh": 5.0, "history": [{"date": "2026-11-24", "kwh": 1.0}]},
                            "222": {"day_baseline_wh": 9.0, "history": []}}
        self._energy_lock = threading.RLock()
        self.saves = 0
        self._forget_energy = plugin_mod.Plugin._forget_energy.__get__(self)

    def _save_energy_data(self):
        self.saves += 1


def test_the_deleted_device_goes_and_the_file_is_saved(plugin_mod):
    host = Host(plugin_mod)
    assert host._forget_energy(111) is True
    assert "111" not in host.energy_data
    assert host.saves == 1


def test_every_other_entry_is_left_alone(plugin_mod):
    host = Host(plugin_mod)
    host._forget_energy(111)
    assert host.energy_data["222"] == {"day_baseline_wh": 9.0, "history": []}
    assert host.energy_data["__meta__"] == {"last_date": "2026-11-25"}


def test_a_device_with_no_history_saves_nothing(plugin_mod):
    host = Host(plugin_mod)
    assert host._forget_energy(999) is False
    assert host.saves == 0
    assert set(host.energy_data) == {"__meta__", "111", "222"}


def test_device_deleted_asks_for_it(plugin_mod):
    import inspect
    src = inspect.getsource(plugin_mod.Plugin.deviceDeleted)
    assert "super().deviceDeleted(dev)" in src
    assert "self._forget_energy(dev.id)" in src
