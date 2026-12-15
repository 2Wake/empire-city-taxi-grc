"""Results of the checks that run outside dbt, loaded into BigQuery so control status can judge them.

    uv run ect-control-evidence            # daily, before dbt (as ect-pipeline)
    uv run ect-control-evidence --dry-run  # print the rows, write nothing

The Common Control Framework links 19 controls to checks whose results only lived in files on the
records branch or in GitHub's run history: configuration checks (CFG), security-review alert types,
daily commands and unit tests. fct_control_status couldn't see them, so it reported those controls as
"not measured". This reads the newest evidence for each and writes one row per check to
raw.control_check_results, with the date of the evidence and how old it may get before it counts as
overdue. It only reads records and run history; it never runs or changes a check.

Results:
  - config check (monthly, 35 days): ok -> pass, finding -> fail, not checked -> not_checked
  - security alert type (daily, 3 days): no alert of that type in the newest review -> pass; one or more
    -> fail. A raised alert is an exception to triage, so it counts against the control until a later
    review is clean.
  - daily command (3 days; config check 35): it ran and produced its result -> pass, else fail
  - unit tests (3 days): this step runs after the full pytest suite in the same job, so reaching it
    means every unit test passed today.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import urllib.request
from datetime import date, datetime
from pathlib import Path

from .config import GCP_PROJECT, ROOT
from .security_review import ALERTS

NY_TZ = "America/New_York"
RECORDS_DIR = ROOT / "run-records"
CHECKS_DIR = ROOT / "config-checks"
TABLE = "control_check_results"
SCHEMA = [("load_date", "DATE"), ("loaded_at", "TIMESTAMP"), ("source", "STRING"), ("check_ref", "STRING"),
          ("result", "STRING"), ("detail", "STRING"), ("evidence_date", "DATE"), ("max_age_days", "INTEGER"),
          ("evidence_ref", "STRING")]
DAILY, MONTHLY = 3, 35


def _row(source, ref, result, detail, evidence_date, max_age, evidence_ref):
    return {"source": source, "check_ref": ref, "result": result, "detail": detail,
            "evidence_date": evidence_date.isoformat() if evidence_date else None,
            "max_age_days": max_age, "evidence_ref": evidence_ref}


def _newest(folder: Path, pattern: str) -> Path | None:
    files = sorted(folder.glob(pattern)) if folder.exists() else []
    return files[-1] if files else None


def _date_of(path: Path) -> date:
    return date.fromisoformat(path.name[:10])


def _section(text: str, title: str) -> str | None:
    m = re.search(rf"^## {re.escape(title)}\s*\n(.*?)(?=^## |\Z)", text, flags=re.M | re.S)
    return m.group(1) if m else None


def config_check_rows(path: Path | None) -> list[dict]:
    """One row per CFG id from the newest configuration-check record. CFG-05 has a row per dataset:
    any finding fails it, all ok passes it."""
    if path is None:
        return []
    by_id: dict[str, list[tuple[str, str]]] = {}
    for line in path.read_text().splitlines():
        m = re.match(r"\|\s*(CFG-\d+)[^|]*\|[^|]*\|\s*(ok|finding|not_checked)\s*\|\s*(.*?)\s*\|\s*$", line)
        if m:
            by_id.setdefault(m.group(1), []).append((m.group(2), m.group(3)))
    rows = []
    for ref, results in sorted(by_id.items()):
        statuses = {s for s, _ in results}
        result = "fail" if "finding" in statuses else ("pass" if statuses == {"ok"} else "not_checked")
        details = list(dict.fromkeys(d for s, d in results if s != "ok")) or list(dict.fromkeys(d for _, d in results))
        detail = "; ".join(details)
        rows.append(_row("config_check", ref, result, detail[:500], _date_of(path), MONTHLY,
                         f"records: config-checks/{path.name}"))
    return rows


def security_alert_rows(path: Path | None) -> list[dict]:
    """One row per alert type from the newest run record whose security review ran."""
    if path is None:
        return []
    section = _section(path.read_text(), "Security review (POL-09)")
    if not section or not re.search(r"^- Status: ok\b", section, flags=re.M):
        return []
    days = re.search(r"^- Days reviewed \(UTC\): (.+)$", section, flags=re.M)
    reviewed = days.group(1).split(",")[-1].strip() if days else ""
    reviewed_on = date.fromisoformat(reviewed) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", reviewed) else _date_of(path)
    rows = []
    for code, (title, _sev) in ALERTS.items():
        hits = [l for l in section.splitlines() if l.startswith(f"| {title} |")]
        count = sum(int(c) for l in hits for c in re.findall(r"\|\s*(\d+)\s*\|\s*[\dT:.\-Z]+\s*\|\s*$", l))
        rows.append(_row("security_alert", code, "fail" if hits else "pass",
                         f"{count or len(hits)} raised on {reviewed_on}" if hits else f"none on {reviewed_on}",
                         reviewed_on, DAILY, f"records: run-records/{path.name}"))
    return rows


def daily_command_rows(record: Path | None, config: Path | None, watchdog: tuple[str, date] | None) -> list[dict]:
    rows = []
    text = record.read_text() if record else ""
    day = _date_of(record) if record else None
    ref = f"records: run-records/{record.name}" if record else None
    dbt = _section(text, "dbt build")
    if record:
        ok = bool(dbt) and "dbt did not run" not in dbt and not re.search(r"\berror: [1-9]", dbt) \
            and not re.search(r"\bfail: [1-9]", dbt)
        rows.append(_row("daily_command", "dbt build", "pass" if ok else "fail",
                         (dbt or "no dbt section").strip().splitlines()[0][:200], day, DAILY, ref))
        sec = _section(text, "Security review (POL-09)") or ""
        rows.append(_row("daily_command", "ect-security-review",
                         "pass" if re.search(r"^- Status: ok\b", sec, flags=re.M) else "fail",
                         (re.search(r"^- Status: .*$", sec, flags=re.M) or ["no security review section"])[0],
                         day, DAILY, ref))
        ack = _section(text, "Policy acknowledgments (simulated)") or ""
        people = re.search(r"^- People: .*$", ack, flags=re.M)
        rows.append(_row("daily_command", "ect-ack-summary", "pass" if people else "fail",
                         people.group(0)[2:] if people else "no acknowledgment summary", day, DAILY, ref))
    if config:
        rows.append(_row("daily_command", "ect-config-check", "pass", "configuration check record written",
                         _date_of(config), MONTHLY, f"records: config-checks/{config.name}"))
    if watchdog:
        conclusion, ran_on = watchdog
        rows.append(_row("daily_command", "ect-watchdog", "pass" if conclusion == "success" else "fail",
                         f"latest run: {conclusion}", ran_on, DAILY, "GitHub Actions: watchdog.yml"))
    return rows


def unit_test_rows(today: date) -> list[dict]:
    return [_row("unit_test", "pytest", "pass", "full unit test suite passed earlier in this run", today, DAILY,
                 "GitHub Actions: daily-refresh.yml, step 'Generator tests'")]


def latest_watchdog() -> tuple[str, date] | None:
    """The newest completed watchdog run, from GitHub (needs GITHUB_TOKEN with actions: read)."""
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return None
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/actions/workflows/watchdog.yml/runs?status=completed&per_page=1",
        headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        runs = json.loads(r.read()).get("workflow_runs", [])
    if not runs:
        return None
    return runs[0]["conclusion"], date.fromisoformat(runs[0]["run_started_at"][:10])


def collect(today: date, watchdog=None) -> list[dict]:
    record = _newest(RECORDS_DIR, "*.md")
    config = _newest(CHECKS_DIR, "*.md")
    reviewed = next((p for p in sorted(RECORDS_DIR.glob("*.md"), reverse=True)
                     if security_alert_rows(p)), None) if RECORDS_DIR.exists() else None
    return (config_check_rows(config) + security_alert_rows(reviewed)
            + daily_command_rows(record, config, watchdog) + unit_test_rows(today))


def write(rows: list[dict], today: date) -> None:
    from google.api_core.exceptions import NotFound
    from google.cloud import bigquery

    from .registry import _labels
    client = bigquery.Client(project=GCP_PROJECT)
    table_id = f"{GCP_PROJECT}.raw.{TABLE}"
    fields = [bigquery.SchemaField(n, t) for n, t in SCHEMA]
    try:
        client.get_table(table_id)
    except NotFound:
        t = bigquery.Table(table_id, schema=fields)
        t.description = ("Newest result of each check that runs outside dbt (configuration checks, security-review "
                         "alert types, daily commands, unit tests), one row per check per day, so "
                         "fct_control_status can judge the controls they test. Loaded by ect-control-evidence.")
        t.labels = _labels("governance", "internal", "github", pii=False, retention="indefinite", origin="observed")
        t.time_partitioning = bigquery.TimePartitioning(type_=bigquery.TimePartitioningType.DAY, field="load_date")
        client.create_table(t)
    config = bigquery.LoadJobConfig(schema=fields, write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
                                    labels={"component": "ect-control-evidence"})
    client.load_table_from_json(rows, f"{table_id}${today:%Y%m%d}", job_config=config).result(timeout=300)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="print the rows; write nothing")
    args = ap.parse_args(argv)
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo(NY_TZ))
    try:
        watchdog = latest_watchdog()
    except Exception as e:  # noqa: BLE001 - recorded as missing evidence, never fails the run
        print(f"Couldn't read watchdog runs: {type(e).__name__}")
        watchdog = None
    rows = [dict(r, load_date=now.date().isoformat(), loaded_at=now.isoformat()) for r in collect(now.date(), watchdog)]
    for r in rows:
        print(f"{r['result']:12} {r['source']:15} {r['check_ref']:22} {r['evidence_date']}  {r['detail'][:80]}")
    if not args.dry_run:
        write(rows, now.date())
        print(f"Wrote {len(rows)} rows to raw.{TABLE}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
