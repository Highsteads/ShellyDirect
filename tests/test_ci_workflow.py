#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_ci_workflow.py
# Description: The GitHub workflow runs the suite in three time zones with
#              pinned test tools, and a failing test fails the job
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026 23:20 GMT
# Version:     1.0
"""Checks on what the workflow executes.

PyYAML is not a test dependency, so the `run:` commands are read with a small
reader of the two shapes this workflow uses (one line, or a `|` block).
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW  = REPO_ROOT / ".github" / "workflows" / "test.yml"
DEV_REQS  = REPO_ROOT / "requirements-dev.txt"
ZONES     = ("Europe/London", "Pacific/Auckland", "America/Los_Angeles")


def run_commands(text):
    """Every shell line a `run:` step executes, comments dropped."""
    lines = text.splitlines()
    out = []
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)(?:-\s+)?run:\s*(.*)$", lines[i])
        if not m:
            i += 1
            continue
        indent, rest = len(m.group(1)), m.group(2).strip()
        if rest and rest != "|":
            out.append(rest)
            i += 1
            continue
        i += 1
        while i < len(lines) and (not lines[i].strip()
                                  or len(lines[i]) - len(lines[i].lstrip()) > indent):
            body = lines[i].strip()
            if body and not body.startswith("#"):
                out.append(body)
            i += 1
    return out


def test_the_reader_sees_both_shapes():
    sample = "    steps:\n      - name: a\n        run: echo one\n      - name: b\n" \
             "        run: |\n          echo two\n          # note\n          echo three\n" \
             "      - name: c\n"
    assert run_commands(sample) == ["echo one", "echo two", "echo three"]


def test_pytest_runs_with_nothing_that_could_hide_a_failure():
    cmds = [c for c in run_commands(WORKFLOW.read_text(encoding="utf-8"))
            if "pytest" in c and not c.startswith("pip")]
    assert cmds == ["python -m pytest tests -q"]


def test_no_step_swallows_an_exit_code():
    for cmd in run_commands(WORKFLOW.read_text(encoding="utf-8")):
        assert "|| true" not in cmd and "&& echo" not in cmd, cmd
        assert not re.search(r"(?<!\|)\|(?!\|)", cmd), f"pipe in: {cmd}"


def test_test_tools_come_from_the_pinned_file():
    cmds = run_commands(WORKFLOW.read_text(encoding="utf-8"))
    assert "pip install -r requirements-dev.txt" in cmds
    for cmd in cmds:
        if cmd.startswith("pip install") and "-r" not in cmd.split():
            raise AssertionError(f"unpinned install: {cmd}")


def test_the_dev_requirements_bound_pytest_and_ruff():
    reqs = {}
    for line in DEV_REQS.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name = re.split(r"[<>=!~ ]", line, maxsplit=1)[0].lower()
            reqs[name] = line
    for tool in ("pytest", "ruff", "requests"):
        assert tool in reqs, tool
        assert ">=" in reqs[tool] and "<" in reqs[tool].replace("<=", ""), reqs[tool]


def test_the_suite_runs_in_three_zones():
    text = WORKFLOW.read_text(encoding="utf-8")
    m = re.search(r"^\s*tz:\s*\[(.*)\]\s*$", text, re.M)
    assert m, "no tz matrix"
    zones = [z.strip().strip("\"'") for z in m.group(1).split(",")]
    assert sorted(zones) == sorted(ZONES)
    assert re.search(r"^\s*TZ:\s*\$\{\{\s*matrix\.tz\s*\}\}\s*$", text, re.M)
