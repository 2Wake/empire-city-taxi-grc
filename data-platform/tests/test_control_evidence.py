"""ect-control-evidence: results of checks that run outside dbt, read from the saved records."""
from datetime import date

from ect_platform import control_evidence as ce
from ect_platform.security_review import ALERTS

CONFIG = """# Configuration check — 2026-12-02

| Check | Policy | Status | Detail |
|---|---|---|---|
| CFG-01 Project roles match the access matrix | POL-02 Appendix A | ok | every binding expected |
| CFG-05 Dataset `raw`: labels | POL-03 | ok | all five labels |
| CFG-05 Dataset `marts`: labels | POL-03 | finding | missing label: layer |
| CFG-09 Dependabot alerts on | POL-10 st. 1 | not_checked | needs admin read |
"""

RECORD = """# Run record — 2026-12-09

## dbt build

pass: 172, success: 77, warn: 43

## Policy acknowledgments (simulated)

- People: 443 of 525 done, 82 left, 0 overdue

## Security review (POL-09)

- Status: ok
- Days reviewed (UTC): 2026-12-08
- Alerts: 1

| Alert | Severity | Identity | Detail | Count | First seen (UTC) |
|---|---|---|---|---|---|
| {iam} | SEV3 | google-system-account | SetIamPolicy on project | 2 | 2026-12-08T20:00:11.445913Z |
""".format(iam=ALERTS["IAM_CHANGED"][0])


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return p


def test_config_check_rows_one_per_check(tmp_path):
    rows = {r["check_ref"]: r for r in ce.config_check_rows(_write(tmp_path, "2026-12-02.md", CONFIG))}
    assert rows["CFG-01"]["result"] == "pass"
    assert rows["CFG-05"]["result"] == "fail" and rows["CFG-05"]["detail"] == "missing label: layer"  # any dataset fails it
    assert rows["CFG-09"]["result"] == "not_checked"
    assert rows["CFG-01"]["evidence_date"] == "2026-12-02" and rows["CFG-01"]["max_age_days"] == 35


def test_every_alert_type_gets_a_row_and_raised_ones_fail(tmp_path):
    rows = {r["check_ref"]: r for r in ce.security_alert_rows(_write(tmp_path, "2026-12-09_1404.md", RECORD))}
    assert set(rows) == set(ALERTS)
    assert rows["IAM_CHANGED"]["result"] == "fail" and rows["IAM_CHANGED"]["detail"] == "2 raised on 2026-12-08"
    assert rows["SA_KEY_CREATED"]["result"] == "pass"
    assert rows["SA_KEY_CREATED"]["evidence_date"] == "2026-12-08"   # the day reviewed, not the run day


def test_a_review_that_did_not_run_gives_no_alert_rows(tmp_path):
    text = RECORD.replace("- Status: ok", "- Status: error: PermissionDenied")
    assert ce.security_alert_rows(_write(tmp_path, "2026-12-09_1404.md", text)) == []


def test_daily_commands(tmp_path):
    rec = _write(tmp_path, "2026-12-09_1404.md", RECORD)
    cfg = _write(tmp_path, "2026-12-02.md", CONFIG)
    rows = {r["check_ref"]: r for r in ce.daily_command_rows(rec, cfg, ("failure", date(2026, 12, 9)))}
    assert rows["dbt build"]["result"] == "pass"
    assert rows["ect-ack-summary"]["result"] == "pass" and rows["ect-security-review"]["result"] == "pass"
    assert rows["ect-config-check"]["max_age_days"] == 35
    assert rows["ect-watchdog"]["result"] == "fail"
    broken = _write(tmp_path, "2026-12-10_0600.md", RECORD.replace("pass: 172", "error: 1, pass: 171"))
    assert {r["check_ref"]: r for r in ce.daily_command_rows(broken, None, None)}["dbt build"]["result"] == "fail"


def test_rows_match_the_table_schema(tmp_path):
    rec = _write(tmp_path, "2026-12-09_1404.md", RECORD)
    row = ce.daily_command_rows(rec, None, None)[0]
    assert set(row) | {"load_date", "loaded_at"} == {n for n, _ in ce.SCHEMA}


def test_every_linked_check_can_be_judged():
    """Every config check, alert type, daily command and unit test linked in the CCF has a row source here,
    so no link stays 'not measured' because the loader forgot it."""
    import csv
    seeds = ce.ROOT / "dbt" / "seeds" / "governance" / "ccf_control_tests.csv"
    links = list(csv.DictReader(open(seeds, encoding="utf-8")))
    commands = {"dbt build", "ect-security-review", "ect-ack-summary", "ect-config-check", "ect-watchdog"}
    for l in links:
        if l["test_type"] == "security_alert":
            assert l["test_ref"] in ALERTS
        elif l["test_type"] == "daily_check":
            assert l["test_ref"] in commands, l["test_ref"]
        elif l["test_type"] == "config_check":
            assert l["test_ref"].startswith("CFG-")
