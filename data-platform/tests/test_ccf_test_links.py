"""Common Control Framework test links (GOV-195).

Every row in ccf_control_tests.csv says "this control is tested by X". These tests check that X really
exists, so a renamed or deleted check can't leave a control looking tested when nothing tests it.
A control with no row is an honest, recorded gap; a row pointing at nothing is a false claim.
"""
import csv
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]          # data-platform/
REPO = ROOT.parent
SEEDS = ROOT / "dbt" / "seeds" / "governance"
SRC = ROOT / "src" / "ect_platform"


def _read(path):
    return path.read_text(encoding="utf-8")


def _links():
    with open(SEEDS / "ccf_control_tests.csv", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# --- Where each kind of test lives -------------------------------------------------------------------

# dbt rules: declared in the model YAML as `rule_id: ACC-01` (data-quality, classification, HR, PCI and
# role-access rules all run as dbt tests in the daily build).
RULE_IDS = {m for y in (ROOT / "dbt" / "models").rglob("*.yml")
            for m in re.findall(r"rule_id:\s*([A-Z]+-\d+)", _read(y))}

# Configuration checks and security-review alert types: quoted IDs in their check code.
CONFIG_CODE = _read(SRC / "config_check.py")
SECURITY_CODE = _read(SRC / "security_review.py")

# Daily commands: an `ect-*` command or `dbt build` that a GitHub workflow actually runs.
WORKFLOWS = "\n".join(_read(p) for p in (REPO / ".github" / "workflows").glob("*.yml"))

DBT_MODELS = {p.stem for p in (ROOT / "dbt" / "models").rglob("*.sql")}
DBT_SINGULAR_TESTS = {p.stem for p in (ROOT / "dbt" / "tests").glob("*.sql")}
# Recurring Jira epics: listed, with their first due date, in ccf_recurring_tasks.csv (GOV-196).
with open(SEEDS / "ccf_recurring_tasks.csv", newline="", encoding="utf-8") as _f:
    RECURRING_EPICS = {r["epic_key"] for r in csv.DictReader(_f)}

UNIT_TESTS = {m for p in (ROOT / "tests").glob("test_*.py")
              for m in re.findall(r"^def (test_\w+)\(", _read(p), flags=re.M)}


def _quoted(code, ref):
    """The ID opens a string literal in the check code, e.g. "CFG-01 Project roles match..." or "IAM_CHANGED"."""
    return re.search(rf"""["']{re.escape(ref)}(?![\w-])""", code) is not None


# pyproject [project.scripts]: command name -> module file, e.g. ect-watchdog -> watchdog.py
SCRIPTS = dict(re.findall(r'^(ect-[\w-]+) = "ect_platform\.(\w+):main"', _read(ROOT / "pyproject.toml"), flags=re.M))


def _scheduled(ref):
    """A workflow runs the command, either as `uv run ect-x` or by its file (the watchdog runs as plain python3)."""
    if ref == "dbt build":
        return re.search(r"\bdbt build\b", WORKFLOWS) is not None
    if re.search(rf"uv run {re.escape(ref)}(?![\w-])", WORKFLOWS):
        return True
    return ref in SCRIPTS and f"src/ect_platform/{SCRIPTS[ref]}.py" in WORKFLOWS


# One rule per test type. Manual evidence (Jira, minutes) can't be checked from here, so only its form is.
RESOLVERS = {
    "dq_rule": lambda ref: ref in RULE_IDS,
    "classification_rule": lambda ref: ref in RULE_IDS,
    "pci_rule": lambda ref: ref in RULE_IDS,
    "role_access_test": lambda ref: ref in RULE_IDS,
    "config_check": lambda ref: _quoted(CONFIG_CODE, ref),
    "security_alert": lambda ref: _quoted(SECURITY_CODE, ref),
    "daily_check": _scheduled,
    "dbt_model": lambda ref: ref in DBT_MODELS,
    "dbt_test": lambda ref: ref in DBT_SINGULAR_TESTS,
    "unit_test": lambda ref: ref in UNIT_TESTS,
    "recurring_task": lambda ref: ref in RECURRING_EPICS,
    "jira_records": lambda ref: bool(ref.strip()),
    "meeting_minutes": lambda ref: bool(ref.strip()),
}


def test_every_test_type_is_known():
    unknown = sorted({r["test_type"] for r in _links()} - RESOLVERS.keys())
    assert not unknown, f"test_type values with no rule for checking them: {unknown}"


def test_every_linked_test_exists():
    missing = [f'{r["control_id"]}: {r["test_type"]} {r["test_ref"]!r}'
               for r in _links()
               if r["test_type"] in RESOLVERS and not RESOLVERS[r["test_type"]](r["test_ref"])]
    assert not missing, "Controls linked to tests that don't exist:\n" + "\n".join(missing)


@pytest.mark.parametrize("test_type, ref", [
    ("dq_rule", "ACC-99"),
    ("config_check", "CFG-99"),
    ("security_alert", "NOT_AN_ALERT"),
    ("daily_check", "ect-not-a-command"),
    ("dbt_model", "fct_does_not_exist"),
    ("dbt_test", "assert_does_not_exist"),
    ("unit_test", "test_does_not_exist"),
    ("recurring_task", "the access review"),
    ("recurring_task", "GOV-9999"),
])
def test_a_made_up_reference_is_caught(test_type, ref):
    """The check would be worthless if it passed everything: each rule must reject a reference that isn't real."""
    assert not RESOLVERS[test_type](ref)
