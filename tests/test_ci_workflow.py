#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_ci_workflow.py
# Description: The GitHub workflow runs the suite in three time zones with
#              pinned test tools, and a failing test fails the job: nothing
#              may skip the test step, let it fail quietly, or set its zone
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


def step_blocks(text):
    """Each item of the job's `steps:` list as its own block of lines."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if re.match(r"^\s*steps:\s*$", line))
    base  = len(lines[start]) - len(lines[start].lstrip())
    blocks = []
    for line in lines[start + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= base:
            break                                   # past the steps list
        if re.match(r"^\s*-\s", line):
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
    return ["\n".join(block) for block in blocks]


def _keys(block):
    """The keys a step block sets, `- ` stripped from the first."""
    return [m.group(1) for m in re.finditer(r"^\s*(?:-\s+)?([A-Za-z_-]+):", block, re.M)]


def _test_step(text):
    found = [b for b in step_blocks(text) if "pytest tests" in b]
    assert len(found) == 1, found
    return found[0]


def test_the_step_reader_sees_each_step():
    sample = ("jobs:\n  t:\n    steps:\n      - uses: a\n      - name: b\n"
              "        if: false\n        run: x\n  other:\n    runs-on: y\n")
    blocks = step_blocks(sample)
    assert len(blocks) == 2 and "if" in _keys(blocks[1]) and "runs-on" not in blocks[1]


def test_nothing_lets_a_failing_test_pass_the_job():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "continue-on-error" not in text
    assert not re.search(r"^\s*defaults:\s*$", text, re.M)


def test_the_test_step_always_runs():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "if" not in _keys(_test_step(text))
    job_head = text.split("steps:", 1)[0].split("jobs:", 1)[1]
    assert not re.search(r"^\s*if:", job_head, re.M)


def test_only_the_matrix_sets_the_time_zone():
    text  = WORKFLOW.read_text(encoding="utf-8")
    sets  = re.findall(r"^\s*TZ:\s*(.*)$", text, re.M)
    assert sets == ["${{ matrix.tz }}"]
    assert not re.search(r"^\s*TZ:", _test_step(text), re.M)
