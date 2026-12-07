"""ECT Data & Governance Portal: a private, read-only view of the catalog and compliance (GOV-179).

    uv run ect-portal              # collect, build and open the portal
    uv run ect-portal --no-open    # collect and build only

Tabs:
- Policies (GOV-197): one page per policy, one tile per numbered statement, with a plain-words status from the
  Common Control Framework's daily control status (fct_control_status). No codes and no statement wording.
- Audit view: every control with its status, codes, tests and policy statements, plus the POL-03 detailed
  measures (compliance % per statement and the queries that list what to fix).
- Explore and Findings: every table and column in `raw`, `staging` and `marts` with its classification,
  owner, steward and labels, and the CLS findings.

It only reads (owner decision P2, 2026-11-28): the register (BigQuery's copy), BigQuery metadata and
`marts.fct_classification_findings`. Changes are asked for with "Request an edit", which opens a
prefilled Jira task for the steward to propose and the owner to approve.

Private (decision P1): the output goes to output/portal/ (git-ignored) and must never be committed or
published. It holds metadata and findings only, never row-level data, and is Internal (POL-03).
"""
import argparse
import csv
import html
import json
import re
import sys
import webbrowser
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from .config import GCP_PROJECT, LOCATION, MAX_BYTES_BILLED, OUTPUT_DIR, ROOT

PORTAL_DIR = OUTPUT_DIR / "portal"
REGISTER_PATH = ROOT / "dbt" / "seeds" / "governance" / "column_classification_register.csv"
MANIFEST_PATH = ROOT / "dbt" / "target" / "manifest.json"
DATASETS = ("raw", "staging", "marts")
TIERS = ("Public", "Internal", "Sensitive", "Confidential", "Secret")
# Labeling Standard: required on every table
REQUIRED_LABELS = ("domain", "layer", "data_owner", "data_steward", "classification", "source_system", "data_origin")

JIRA = "https://empire-city-taxi.atlassian.net"
WIKI = f"{JIRA}/wiki/spaces/ECTG/pages"
GOV_PROJECT_ID = "10000"
TASK_TYPE_ID = "10004"
EDIT_LABEL = "catalog-edit-request"
POL03_URL = f"{WIKI}/426094"

RULES = {
    "CLS-01": "Column not classified",
    "CLS-02": "Register entry for missing column",
    "CLS-03": "Classification not approved",
    "CLS-04": "Table label inconsistent with columns",
    "CLS-05": "Classification changes between raw and staging",
    "CLS-06": "Above the marts cap",
    "CLS-07": "Register steward differs from table label",
    "CLS-08": "Invalid classification value",
}

# POL-03 v2.0 section 5: each statement is a control. "measure" names the population it is tested on;
# None means it is checked by people, not measured here.
STATEMENTS = [
    (1, "One valid tier per column", "Every data element has exactly one of the five tiers, spelled exactly. "
        "Cardholder data is Secret.", ["CLS-01", "CLS-08"], "columns"),
    (2, "Table takes highest column tier", "Classified at column level; a table takes the highest "
        "classification of its columns.", ["CLS-04"], "tables"),
    (3, "Owner-approved classifications", "The steward proposes and the owner approves before production; CISO "
        "and Privacy Officer review Secret and Confidential.", ["CLS-03"], "register"),
    (4, "Unclassified columns resolved", "A column found unclassified is proposed within 5 and approved within 10 "
        "business days.", ["CLS-01", "CLS-03"], "columns"),
    (5, "Unclassified handled as Confidential", "Unclassified data is handled as Confidential (or Secret if it "
        "might hold cardholder or similar data).", [], None),
    (6, "Inherited columns keep source tier", "A column copied without change keeps its source classification.",
     ["CLS-05"], "inherited"),
    (7, "Register complete", "Classifications are recorded in the register with owner, steward, approver and "
        "approval date.", ["CLS-03"], "register_fields"),
    (8, "Required table labels", "Every dataset and table carries the required labels; the classification label "
        "equals its highest column.", ["CLS-04", "CLS-07"], "labels"),
    (9, "Reviewed every 12 months", "Owners review their domain's classifications at least every 12 months.",
     [], "review"),
    (10, "Handling by tier", "Data is handled by tier (store, share, print, analytics, dispose).", [], None),
    (11, "Marts capped at Sensitive", "`marts` is capped at Sensitive; tested on every daily run.",
     ["CLS-06"], "marts"),
    (12, "Cardholder data per POL-04", "Cardholder data also follows POL-04 and DOC-01.", [], None),
    (13, "No classified data in public places", "No classified data in labels, tickets, pages, commits or chat; "
        "the public repository holds Public only.", [], None),
    (14, "No Secret data in the platform", "Secret data found in the data platform is an incident and removed "
        "within 5 business days.", [], "secret"),
    (15, "Checks run every day", "The CLS checks run on every daily run; findings are fixed within 10 business "
        "days.", [], "runs"),
    (16, "Secret/Confidential accuracy", "Classification accuracy for Secret and Confidential is reported to the "
        "council; target 100%.", [], "accuracy"),
]
UNITS = {"columns": "columns", "tables": "tables", "register": "register entries", "inherited": "inherited columns",
         "register_fields": "register entries", "labels": "tables", "review": "approved classifications",
         "marts": "marts columns", "secret": "register entries", "runs": "days", "accuracy": "Secret/Confidential columns"}


# ---------- remediation SQL (shown behind the info icons) ----------
# Each query LISTS what needs fixing; paste it into the BigQuery console. It never changes anything: the register
# is a dbt seed rebuilt from the repository file every run, labels are set in code, and `raw` is append-only, so
# a direct UPDATE would be overwritten and would bypass change control (POL-07). The comments say how to fix.
P = GCP_PROJECT
FINDINGS_T = f"`{P}.marts.fct_classification_findings`"
REGISTER_T = f"`{P}.staging.column_classification_register`"
REGISTER_FILE = "data-platform/dbt/seeds/governance/column_classification_register.csv"
CHANGE = (f"-- Changes go by pull request (POL-07): the steward proposes, the data owner approves (POL-03 st. 3).\n"
          f"-- The next daily run re-checks and clears the finding.\n")

RULE_FIX = {
    "CLS-01": f"Steward adds a register row for each column ({REGISTER_FILE}), status 'proposed'; the owner approves.",
    "CLS-02": "Steward removes the register row for a column that no longer exists.",
    "CLS-03": "Owner approves: status 'approved', approved_by and approved_on filled in. Secret and Confidential "
              "also need CISO and Privacy Officer review.",
    "CLS-04": "Make the table's `classification` label equal its highest column tier: fix the label in code "
              "(loader for raw, dbt `labels` config for staging/marts) or the column classifications.",
    "CLS-05": "Steward reconciles raw and staging. A lower tier is allowed only if the value is masked, generalized "
              "or aggregated and the treatment is recorded.",
    "CLS-06": "Mask, generalize or aggregate the column in the mart, or remove it. Secret in marts is a security "
              "incident (POL-08).",
    "CLS-07": "Make the register's data_steward match the table's data_steward label (or correct the label).",
    "CLS-08": "Replace the value with one of: Secret, Confidential, Sensitive, Internal, Public (exact spelling).",
}


GENERIC_CHANGE = ("-- Changes go through the normal process (POL-07: pull request or ticket, with the owner's "
                  "approval).\n-- The next daily run re-checks and clears the finding.\n")


def _header(title: str, fixes: list[str], change: str = CHANGE) -> str:
    return (f"-- {title}\n" + "".join(f"-- Fix: {f}\n" for f in fixes) + change)


def rule_sql(rules: list[str], title: str = "", layer: str | None = None) -> str:
    rl = ", ".join(f"'{r}'" for r in rules)
    where = f"rule_id in ({rl})" + (f" and layer = '{layer}'" if layer else "")
    return (_header(title or ", ".join(f"{r} {RULES[r]}" for r in rules), [RULE_FIX[r] for r in rules]) +
            f"select rule_id, layer, table_name, column_name, detail\nfrom {FINDINGS_T}\nwhere {where}\n"
            f"order by layer, table_name, column_name;")


def table_sql(layer: str, table: str) -> str:
    return (_header(f"Open classification findings for {layer}.{table}", ["See the rule's fix on the Findings tab."]) +
            f"select f.rule_id, f.column_name, f.detail, r.classification, r.status, r.data_steward, r.data_owner\n"
            f"from {FINDINGS_T} f\nleft join {REGISTER_T} r using (layer, table_name, column_name)\n"
            f"where f.layer = '{layer}' and f.table_name = '{table}'\norder by f.column_name, f.rule_id;")


def _labels_sql() -> str:
    keys = ", ".join(f"'{k}'" for k in REQUIRED_LABELS)
    tabs = "\n  union all ".join(f"select '{d}' as layer, table_name from `{P}.{d}.INFORMATION_SCHEMA.TABLES`"
                                 for d in DATASETS)
    labs = "\n  union all ".join(f"select '{d}' as layer, table_name, option_value from "
                                 f"`{P}.{d}.INFORMATION_SCHEMA.TABLE_OPTIONS` where option_name = 'labels'"
                                 for d in DATASETS)
    return (_header("Statement 8: tables missing a required label, or with a CLS-04 / CLS-07 finding",
                    ["Add the missing label in code (loader for raw, dbt `labels` config for staging/marts).",
                     RULE_FIX["CLS-04"], RULE_FIX["CLS-07"]]) +
            f"with tabs as (\n  {tabs}\n),\nlabs as (\n  {labs}\n)\n"
            f"select t.layer, t.table_name, concat('Missing required label: ', k) as detail\n"
            f"from tabs t cross join unnest([{keys}]) as k\nleft join labs l using (layer, table_name)\n"
            f"where l.option_value is null or strpos(l.option_value, concat('STRUCT(\"', k, '\"')) = 0\n"
            f"union all\nselect distinct layer, table_name, concat(rule_id, ': ', detail)\nfrom {FINDINGS_T}\n"
            f"where rule_id in ('CLS-04', 'CLS-07')\norder by layer, table_name, detail;")


def statement_sql(num: int) -> str | None:
    cols = "layer, table_name, column_name, classification, status, data_steward, data_owner"
    if num == 1:
        return rule_sql(["CLS-01", "CLS-08"], "Statement 1: columns with no valid tier")
    if num == 2:
        return rule_sql(["CLS-04"], "Statement 2: tables whose label isn't their highest column tier")
    if num == 3:
        return (_header("Statement 3: register entries not approved by the owner", [RULE_FIX["CLS-03"]]) +
                f"select {cols}, proposed_by, approved_by\nfrom {REGISTER_T}\n"
                f"where coalesce(status, '') != 'approved' or coalesce(approved_by, '') = ''\n"
                f"order by data_owner, layer, table_name, column_name;")
    if num == 4:
        return rule_sql(["CLS-01", "CLS-03"], "Statement 4: columns unclassified or not yet approved "
                        "(propose within 5, approve within 10 business days)")
    if num == 6:
        return rule_sql(["CLS-05"], "Statement 6: staging columns whose tier differs from their raw source",
                        layer="staging")
    if num == 7:
        return (_header("Statement 7: register entries missing an owner, steward, approver or approval date",
                        [RULE_FIX["CLS-03"], "Fill in data_owner, data_steward, approved_by and approved_on."]) +
                f"select {cols}, approved_by, approved_on\nfrom {REGISTER_T}\n"
                f"where coalesce(status, '') != 'approved' or coalesce(data_owner, '') = ''\n"
                f"   or coalesce(data_steward, '') = '' or coalesce(approved_by, '') = '' or approved_on is null\n"
                f"order by data_owner, layer, table_name, column_name;")
    if num == 8:
        return _labels_sql()
    if num == 9:
        return (_header("Statement 9: approved classifications older than 12 months",
                        ["The data owner reviews and re-approves (new approved_on), or reclassifies per st. 3."]) +
                f"select {cols}, approved_on\nfrom {REGISTER_T}\nwhere status = 'approved'\n"
                f"  and safe_cast(cast(approved_on as string) as date) < date_sub(current_date(), interval 12 month)\n"
                f"order by approved_on;")
    if num == 11:
        return rule_sql(["CLS-06"], "Statement 11: marts columns above the Sensitive cap")
    if num == 14:
        return (_header("Statement 14: columns recorded as Secret in the data platform",
                        ["Report as a security incident (POL-08, Jira SI) and remove within 5 business days, "
                         "including history tables, views, exports and local files. Exceptions need the data "
                         "owner and CISO."]) +
                f"select {cols}, treatment, rationale\nfrom {REGISTER_T}\nwhere classification = 'Secret'\n"
                f"order by layer, table_name, column_name;")
    if num == 15:
        return ("-- Statement 15: the CLS checks run on every daily run\n"
                "-- Days without a run are found from the run records (the `records` branch), not BigQuery.\n"
                "-- Fix: re-run the Daily refresh in GitHub Actions; it catches up missed days.\n"
                "-- This shows when the checks last ran:\n"
                f"select max(evaluated_at) as last_check, count(*) as open_findings\nfrom {FINDINGS_T};")
    if num == 16:
        return ("-- Statement 16: Secret and Confidential columns classified wrongly (simulation answer key)\n"
                "-- Fix: the steward proposes the expected tier in the register; the owner approves.\n" + CHANGE +
                f"select layer, table_name, column_name, expected_classification, recorded_classification, verdict\n"
                f"from `{P}.marts.fct_classification_scorecard`\nwhere is_high_risk and verdict != 'correct'\n"
                f"order by layer, table_name, column_name;")
    return None


# ---------- collect ----------

def parse_labels(option_value: str) -> dict:
    """BigQuery's TABLE_OPTIONS labels text, e.g. [STRUCT("domain", "trips"), ...], as a dict."""
    return dict(re.findall(r'STRUCT\("([^"]+)", "([^"]*)"\)', option_value or ""))


def read_register(path: Path = REGISTER_PATH) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def read_manifest(path: Path = MANIFEST_PATH) -> dict:
    """Descriptions from the local dbt manifest, keyed (layer, table) -> {"table": str, "columns": {name: str}}."""
    if not path.exists():
        return {"generated_at": None, "docs": {}}
    m = json.loads(path.read_text())
    docs = {}
    for node in list(m.get("nodes", {}).values()) + list(m.get("sources", {}).values()):
        if node.get("resource_type") not in ("model", "seed", "source"):
            continue
        layer = node.get("schema")
        name = node.get("identifier") or node.get("alias") or node.get("name")
        docs[f"{layer}.{name}"] = {
            "table": node.get("description") or "",
            "columns": {c: v.get("description") or "" for c, v in node.get("columns", {}).items()},
        }
    return {"generated_at": m.get("metadata", {}).get("generated_at"), "docs": docs}


def query_bigquery() -> dict:
    """Metadata and findings only. Every query is capped by MAX_BYTES_BILLED."""
    from google.cloud import bigquery

    client = bigquery.Client(project=GCP_PROJECT, location=LOCATION)
    cfg = bigquery.QueryJobConfig(maximum_bytes_billed=MAX_BYTES_BILLED, labels={"pipeline": "ect-portal"})

    def rows(sql):
        return [dict(r.items()) for r in client.query(sql, job_config=cfg).result()]

    columns, labels, tables = [], {}, []
    for ds in DATASETS:
        columns += rows(f"select '{ds}' as layer, table_name, column_name, data_type, ordinal_position "
                        f"from `{GCP_PROJECT}.{ds}.INFORMATION_SCHEMA.COLUMNS`")
        for r in rows(f"select table_name, option_value from `{GCP_PROJECT}.{ds}.INFORMATION_SCHEMA.TABLE_OPTIONS` "
                      f"where option_name = 'labels'"):
            labels[f"{ds}.{r['table_name']}"] = parse_labels(r["option_value"])
        tables += rows(f"select '{ds}' as layer, table_id as table_name, row_count, size_bytes, "
                       f"timestamp_millis(last_modified_time) as last_modified, "
                       f"case type when 1 then 'table' when 2 then 'view' else 'other' end as kind "
                       f"from `{GCP_PROJECT}.{ds}.__TABLES__`")
    findings = rows(f"select rule_id, layer, table_name, column_name, detail, evaluated_at "
                    f"from `{GCP_PROJECT}.marts.fct_classification_findings`")
    accuracy = rows(f"select countif(verdict = 'correct') as correct, count(*) as total "
                    f"from `{GCP_PROJECT}.marts.fct_classification_scorecard` where is_high_risk")[0]
    # The register as BigQuery holds it (dbt seed in `staging`): the same copy the CLS checks ran on, so the
    # snapshot is consistent even when the repository file has changed since the last daily run.
    register = [{k: ("" if v is None else str(v)) for k, v in r.items()}
                for r in rows(f"select * from `{GCP_PROJECT}.staging.column_classification_register`")]
    # Common Control Framework (GOV-197): statement links, test links, controls and the latest daily status.
    ccf = {
        "ccf_statements": rows(f"select policy_id, policy_version, statement, statement_title, link_type, control_id, "
                               f"points_to, confluence_page_id from `{GCP_PROJECT}.staging.ccf_control_statements`"),
        "ccf_tests": rows(f"select control_id, test_type, test_ref, test_name, coverage "
                          f"from `{GCP_PROJECT}.staging.ccf_control_tests`"),
        "ccf_controls": rows(f"select control_id, title, owner_role, frequency, nature, is_key_control, status "
                             f"from `{GCP_PROJECT}.marts.dim_controls`"),
        "ccf_status": rows(f"select * from `{GCP_PROJECT}.marts.fct_control_status` where status_date = "
                           f"(select max(status_date) from `{GCP_PROJECT}.marts.fct_control_status`)"),
        "policy_register": rows(f"select doc_id, title, doc_type, version, confluence_page_id "
                                f"from `{GCP_PROJECT}.staging.policy_register`"),
    }
    return {"columns": columns, "labels": labels, "tables": tables, "findings": findings, "accuracy": accuracy,
            "register": register, **ccf}


# ---------- assemble ----------

def edit_link(subject: str, current: str, steward: str = "", owner: str = "") -> str:
    """A prefilled Jira task. The steward proposes the change and the owner approves it (POL-03 statement 3)."""
    description = (
        "h2. Description\n"
        f"Requested change to: {subject}\n"
        f"Current value: {current}\n"
        "Requested value: (fill in)\n\n"
        "h2. Why it matters\n(fill in)\n\n"
        "h2. Potential blockers\n(fill in)\n\n"
        "h2. Intended outcome\n"
        f"The steward ({steward or 'domain steward'}) proposes the change and the owner ({owner or 'data owner'}) "
        "approves it (POL-03 statement 3). It is then made in Knowledge Catalog, or in the repository register "
        "by pull request until the GOV-167 import.\n\n"
        "Raised from the ECT Data & Governance Portal."
    )
    return f"{JIRA}/secure/CreateIssueDetails!init.jspa?" + urlencode({
        "pid": GOV_PROJECT_ID, "issuetype": TASK_TYPE_ID, "labels": EDIT_LABEL,
        "summary": f"Catalog edit request: {subject}"[:250], "description": description,
    })


def _iso(v):
    return v.isoformat() if isinstance(v, (datetime, date)) else v


def assemble(bq: dict, register: list[dict], manifest: dict, today: date, run_days: set = frozenset()) -> dict:
    reg = {(r["layer"], r["table_name"], r["column_name"]): r for r in register}
    docs = manifest["docs"]
    findings = [{k: _iso(v) for k, v in f.items()} for f in bq["findings"]]
    by_col, by_table = {}, {}
    for f in findings:
        if f["column_name"] == "*":
            by_table.setdefault((f["layer"], f["table_name"]), []).append(f["rule_id"])
        else:
            by_col.setdefault((f["layer"], f["table_name"], f["column_name"]), []).append(f["rule_id"])

    tables = {}
    for t in bq["tables"]:
        key = f"{t['layer']}.{t['table_name']}"
        lab = bq["labels"].get(key, {})
        tables[key] = {
            "layer": t["layer"], "name": t["table_name"], "kind": t["kind"], "rows": t["row_count"],
            "bytes": t["size_bytes"], "last_modified": _iso(t["last_modified"]), "labels": lab,
            "missing_labels": [k for k in REQUIRED_LABELS if k not in lab],
            "description": docs.get(key, {}).get("table", ""),
            "findings": sorted(set(by_table.get((t["layer"], t["table_name"]), []))),
            "sql": table_sql(t["layer"], t["table_name"]),
            "columns": [],
        }
    for c in sorted(bq["columns"], key=lambda c: (c["layer"], c["table_name"], c["ordinal_position"])):
        key = f"{c['layer']}.{c['table_name']}"
        if key not in tables:
            continue
        r = reg.get((c["layer"], c["table_name"], c["column_name"]), {})
        t = tables[key]
        steward = r.get("data_steward") or t["labels"].get("data_steward", "")
        owner = r.get("data_owner") or t["labels"].get("data_owner", "")
        t["columns"].append({
            "name": c["column_name"], "type": c["data_type"],
            "classification": r.get("classification", ""), "category": r.get("data_category", ""),
            "treatment": r.get("treatment", ""), "owner": owner, "steward": steward,
            "status": r.get("status", ""), "approved_by": r.get("approved_by", ""),
            "approved_on": r.get("approved_on", ""), "rationale": r.get("rationale", ""),
            "description": docs.get(key, {}).get("columns", {}).get(c["column_name"], ""),
            "findings": sorted(set(by_col.get((c["layer"], c["table_name"], c["column_name"]), []))),
            "edit": edit_link(f"{key}.{c['column_name']} classification",
                              r.get("classification") or "not classified", steward, owner),
        })

    counts = {rid: 0 for rid in RULES}
    for f in findings:
        counts[f["rule_id"]] = counts.get(f["rule_id"], 0) + 1
    last_eval = max((f["evaluated_at"] for f in findings), default=None)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "as_of": today.isoformat(),
        "manifest_generated_at": manifest["generated_at"],
        "tables": sorted(tables.values(), key=lambda t: (DATASETS.index(t["layer"]), t["name"])),
        "findings": findings,
        "rule_counts": counts,
        "rule_sql": {r: rule_sql([r]) for r in RULES},
        "last_check": last_eval,
        "statements": evaluate_statements(findings, register, tables, bq["accuracy"], run_days, today),
        "tier_counts": {tier: sum(1 for r in register if r["classification"] == tier) for tier in TIERS},
        "register_rows": len(register),
        **policy_pages(bq, today),
    }


def run_record_days() -> set:
    """Dates with a daily run record, from the working copy and the `records` branch (read-only git)."""
    import subprocess
    names = [f.name for f in (ROOT / "run-records").glob("*.md")]
    try:
        out = subprocess.run(["git", "ls-tree", "--name-only", "origin/records", "data-platform/run-records/"],
                             cwd=ROOT, capture_output=True, text=True, timeout=20).stdout
        names += [Path(n).name for n in out.split()]
    except (OSError, subprocess.SubprocessError):
        pass
    return {date.fromisoformat(n[:10]) for n in names if re.match(r"\d{4}-\d{2}-\d{2}", n)}


def evaluate_statements(findings: list[dict], register: list[dict], tables: dict, accuracy: dict,
                        run_days: set, today: date) -> list[dict]:
    """Each POL-03 statement as a control: population, items failing it, and % compliant.

    An item (a column, table, register entry or day) counts once, however many findings it has."""
    cols = {(t["layer"], t["name"], c["name"]) for t in tables.values() for c in t["columns"]}
    tabs = {(t["layer"], t["name"]) for t in tables.values()}
    regk = {(r["layer"], r["table_name"], r["column_name"]): r for r in register}

    def hit(rules, layer=None):
        return {(f["layer"], f["table_name"], f["column_name"]) for f in findings
                if f["rule_id"] in rules and (layer is None or f["layer"] == layer)}

    out = []
    for num, short, text, rules, measure in STATEMENTS:
        pop = fail = None
        note = ""
        if measure == "columns":
            pop, fail = cols, cols & hit(rules)
        elif measure == "tables" or measure == "labels":
            pop = tabs
            fail = {k[:2] for k in hit(rules)} & tabs
            if measure == "labels":
                fail |= {(t["layer"], t["name"]) for t in tables.values() if t["missing_labels"]}
        elif measure == "register":
            pop = set(regk)
            fail = pop & hit(rules)
        elif measure == "register_fields":
            pop = set(regk)
            fail = (pop & hit(rules)) | {k for k, r in regk.items() if not all(
                r.get(f) for f in ("data_owner", "data_steward", "approved_by", "approved_on"))}
        elif measure == "inherited":
            pop = {k for k, r in regk.items() if r["layer"] == "staging" and r.get("treatment") == "inherited"}
            fail = pop & hit(rules, "staging")
        elif measure == "review":
            pop = {k for k, r in regk.items() if r.get("status") == "approved" and r.get("approved_on")}
            fail = {k for k in pop if (today - date.fromisoformat(regk[k]["approved_on"])).days > 365}
        elif measure == "marts":
            pop = {k for k in regk if k[0] == "marts"}
            fail = pop & hit(rules)
        elif measure == "secret":
            pop = set(regk)
            fail = {k for k, r in regk.items() if r["classification"] == "Secret"}
            note = "Secret: " + ", ".join(".".join(k) for k in sorted(fail)) if fail else ""
        elif measure == "runs":
            first = min(run_days, default=today)
            start = max(first, date.fromordinal(today.toordinal() - 29))
            pop = {date.fromordinal(d) for d in range(start.toordinal(), today.toordinal() + 1)}
            fail = pop - run_days
            note = (f"Days since {start.isoformat()} (the first run record, last 30 days at most). "
                    "Fix times within 10 business days aren't measured yet.")
        elif measure == "accuracy":
            total, correct = accuracy.get("total", 0), accuracy.get("correct", 0)
            pop, fail = set(range(total)), set(range(total - correct))
            note = "Measured against the simulation answer key."
        if num == 4:
            note = "The 5 and 10 business-day clocks aren't measured yet: findings carry no first-found date."
        if pop is None:
            out.append({"number": num, "short": short, "text": text, "rules": rules, "status": "manual", "sql": None,
                        "population": None, "failing": None, "pct": None, "unit": "",
                        "note": "Checked by people; not measured automatically"})
            continue
        n, f = len(pop), len(fail)
        pct = round(100 * (n - f) / n, 1) if n else 100.0
        out.append({"number": num, "short": short, "text": text, "rules": rules,
                    "status": "pass" if f == 0 else "findings", "population": n, "failing": f, "pct": pct,
                    "unit": UNITS[measure], "note": note, "sql": statement_sql(num)})
    return out


# ---------- policy pages and audit view (GOV-197) ----------
# Policy pages show promises, not codes (owner decisions 2026-11-30): one tile per numbered statement with its
# short title, a Confluence link, one status and one line on how it's checked. No control IDs, check codes or
# statement wording. The Audit view is the only place codes appear. The same data drives both.

RULE_TYPES = {"dq_rule", "classification_rule", "pci_rule", "role_access_test"}

# Tile statuses, worst first. A statement met by several controls shows its worst (owner decision 2026-12-07).
TILE_STATUSES = [
    ("failing", "Failing"),
    ("overdue", "Overdue"),
    ("not_tested", "Not tested yet"),
    ("not_shown", "Checked automatically · results not shown here yet"),
    ("not_due", "Not due yet"),
    ("partly", "Partly checked · passing"),
    ("people", "Done by people"),
    ("passing", "Passing"),
    ("background", "Background"),
]
RANK = {k: i for i, (k, _) in enumerate(TILE_STATUSES)}
LEGEND = {
    "failing": "An automatic check found problems today; the number is how many.",
    "overdue": "A check done by people is past its due date.",
    "not_tested": "No check exists yet. Recorded as a gap, never invented.",
    "not_shown": "Checked by a daily or monthly job whose results aren't loaded into this portal yet.",
    "not_due": "Done by people, and the first due date hasn't come yet.",
    "partly": "The checks that exist pass, but they cover only part of the promise.",
    "people": "Done by people, with evidence recorded, and not yet due again.",
    "passing": "Checked automatically every day, and the check covering the whole promise passes.",
    "background": "Scope or a condition, not a requirement: nothing to test.",
}
CONTROL_TO_TILE = {"failing": "failing", "evidence_overdue": "overdue", "no_test": "not_tested",
                   "not_measured": "not_shown", "evidence_not_yet_due": "not_due",
                   "partly_tested_passing": "partly"}


# Remediation on failing tiles (owner decision 2026-12-07): plain-words steps first, then the query that lists
# exactly what to fix. Codes appear only inside the query box. Steps never name a check code.
REMEDIATION = {
    "ACC-01": ("Access granted outside the approved roles",
               "Remove the grant. If the job needs it, request the matching role from the access matrix."),
    "ACC-02": ("A leaver still has access",
               "Revoke it now (the rule is within 24 hours of leaving), then find out why offboarding missed it."),
    "ACC-03": ("A mover kept access from their old job",
               "Remove what the new job doesn't need (the rule is within 5 business days of the move)."),
    "ACC-04": ("Access approved by the person who got it",
               "Revoke the grant. The person asks again and someone else approves it."),
    "ACC-05": ("Time-limited access still active after its end date",
               "Revoke it, or renew it with a fresh approval and a new end date."),
    "ACC-06": ("Access granted with no approval recorded",
               "Revoke it until an approval is recorded, then grant it again."),
    "ACC-07": ("Access approved by the wrong person",
               "Get approval from the approver the access matrix names, or revoke the grant."),
    "ACC-08": ("A role account can reach more data than it should",
               "Remove the extra permission from the role account in the Google Cloud console."),
    "ACC-09": ("A role account can't reach data it should",
               "Add the missing permission, as far as the access matrix allows."),
    "ACC-10": ("The access check couldn't run for a role account",
               "Read the daily run log, fix the check, and run it again."),
    "CLS-01": ("Columns with no classification",
               "The steward proposes a tier in the classification register; the data owner approves."),
    "CLS-02": ("Register entries for columns that no longer exist", "The steward removes the entries."),
    "CLS-03": ("Classifications not yet approved",
               "The data owner approves. Secret and Confidential also need the CISO and the Privacy Officer."),
    "CLS-04": ("Table label doesn't match its most sensitive column",
               "Correct the table's classification label, or the column classifications."),
    "CLS-05": ("Copied columns that changed tier between layers",
               "Restore the source tier, unless the value is masked, generalized or aggregated and that's recorded."),
    "CLS-06": ("Columns above the marts limit (Sensitive)",
               "Mask, generalize or aggregate the column, or remove it. Secret data here is a security incident."),
    "CLS-07": ("Register steward differs from the table's steward label", "Make the two match."),
    "CLS-08": ("Classification values that aren't one of the five tiers",
               "Use Secret, Confidential, Sensitive, Internal or Public, spelled exactly."),
    "HR-01": ("Active drivers without a cleared background check",
              "Stop the driver taking trips until the check clears (PRC-04)."),
    "HR-02": ("Raw or staging access without screening", "Remove the access until screening is complete."),
    "HR-03": ("Confidentiality terms not agreed before starting", "Get the terms signed and recorded."),
    "HR-04": ("Security training more than 30 days overdue",
              "The person completes the course; escalation follows POL-14."),
    "PCI-01": ("Card terminal inspections overdue", "Inspect the terminal and record the inspection."),
    "PCI-02": ("Payment page scripts not approved",
               "Approve the script with a recorded reason, or remove it from the page."),
    "PCI-03": ("Payment page change checks done late", "Run the check, record it, and find out why it was late."),
}
DQ_T = f"`{P}.marts.fct_dq_findings`"
ROLE_T = f"`{P}.marts.fct_role_access_tests`"


def fix_queries(rules: list[str]) -> list[dict]:
    """Read-only queries that list what to fix, one per findings table. Fix steps go in the comments."""
    rules = sorted(set(rules))
    out = []
    cls = [r for r in rules if r.startswith("CLS-")]
    role = [r for r in rules if r in ("ACC-08", "ACC-09", "ACC-10")]
    dq = [r for r in rules if r not in cls and r not in role]
    steps = lambda rs: [f"{REMEDIATION[r][0]}: {REMEDIATION[r][1]}" for r in rs if r in REMEDIATION]
    if cls:
        out.append({"label": "Columns and tables to fix", "sql": rule_sql(cls)})
    if role:
        rl = ", ".join(f"'{r}'" for r in role)
        out.append({"label": "Role accounts to fix", "sql":
                    _header("Role account access that doesn't match the access matrix", steps(role), GENERIC_CHANGE) +
                    f"select rule_id, service_account, access_role, dataset, method, expected, observed, detail\n"
                    f"from {ROLE_T}\nwhere rule_id in ({rl}) and result != 'pass'\n"
                    f"order by rule_id, service_account, dataset;"})
    if dq:
        rl = ", ".join(f"'{r}'" for r in dq)
        out.append({"label": "Records to fix", "sql":
                    _header("Records failing the check (record_id is the record's own ID in that table)", steps(dq), GENERIC_CHANGE) +
                    f"select rule_id, table_name, record_id\nfrom {DQ_T}\nwhere rule_id in ({rl})\n"
                    f"order by rule_id, record_id;"})
    return out


def _stmt_key(s: str):
    m = re.match(r"(\d+)(.*)", str(s))
    return (int(m.group(1)), m.group(2)) if m else (10**6, str(s))


def _failing_counts(text) -> dict:
    """'CLS-01 (325), CLS-08 (2)' -> {'CLS-01': 325, 'CLS-08': 2}; used to count without showing codes."""
    return {r: int(n) for r, n in re.findall(r"([A-Z]+-\d+) \((\d+)\)", text or "")}


def control_tile(control_id: str, status: dict, tests: list[dict]) -> str:
    st = status.get(control_id)
    if not st:
        return "not_tested"
    cs = st["control_status"]
    if cs == "passing":
        auto = any(t["test_type"] in RULE_TYPES and t["coverage"] == "full" for t in tests)
        return "passing" if auto else "people"
    return CONTROL_TO_TILE.get(cs, "not_tested")


def how_checked(tile: str, st: dict | None, as_of: str) -> str:
    st = st or {}
    nd, last = st.get("evidence_next_due"), st.get("last_evidence_on")
    if tile in ("passing", "failing", "partly"):
        return f"Checked automatically every day · last run {as_of}"
    if tile in ("people", "overdue", "not_due"):
        return f"Done by people · last done {_iso(last) or 'not yet'} · next due {_iso(nd) or 'not set'}"
    if tile == "not_shown":
        return "Checked automatically outside this portal (daily or monthly jobs)"
    if tile == "not_tested":
        return "No check yet: recorded as a gap"
    return "Scope or condition: nothing to test"


def policy_pages(bq: dict, today: date) -> dict:
    as_of = today.isoformat()
    status = {s["control_id"]: {k: _iso(v) for k, v in s.items()} for s in bq.get("ccf_status", [])}
    tests_by = {}
    for t in bq.get("ccf_tests", []):
        tests_by.setdefault(t["control_id"], []).append(t)
    register = {r["doc_id"]: r for r in bq.get("policy_register", [])}
    owner_of = {c["control_id"]: c.get("owner_role", "") for c in bq.get("ccf_controls", [])}

    grouped = {}
    for r in bq.get("ccf_statements", []):
        grouped.setdefault((r["policy_id"], str(r["statement"])), []).append(r)

    policies = {}
    for (pid, num), rows in grouped.items():
        ctl_ids = sorted({r["control_id"] for r in rows if r.get("control_id")})
        if not ctl_ids:
            tile, worst = ("background", None) if all(r["link_type"] == "background" for r in rows) else \
                          ("not_tested", None)
        else:
            tiles = {c: control_tile(c, status, tests_by.get(c, [])) for c in ctl_ids}
            worst = min(ctl_ids, key=lambda c: RANK[tiles[c]])
            tile = tiles[worst]
        count = fix = None
        if tile == "failing":
            merged, owners = {}, set()
            for c in ctl_ids:
                if status.get(c, {}).get("control_status") == "failing":
                    merged.update(_failing_counts(status[c].get("failing_tests")))
                    owners.add(status[c].get("owner_role") or owner_of.get(c, ""))
            count = sum(merged.values())
            fix = {"items": [{"what": REMEDIATION.get(r, ("Other problems", ""))[0],
                              "steps": REMEDIATION.get(r, ("", "See the Audit view."))[1], "count": n}
                             for r, n in sorted(merged.items())],
                   "who": ", ".join(sorted(o for o in owners if o)),
                   "queries": fix_queries(list(merged))}
        pointer = next((r.get("points_to") for r in rows if r["link_type"] == "pointer" and r.get("points_to")), "")
        first = rows[0]
        policies.setdefault(pid, []).append({
            "statement": num, "title": first.get("statement_title") or f"Statement {num}",
            "url": f"{WIKI}/{first.get('confluence_page_id')}" if first.get("confluence_page_id") else "",
            "version": str(first.get("policy_version") or ""),
            "status": tile, "label": dict(TILE_STATUSES)[tile], "count": count,
            "how": how_checked(tile, status.get(worst) if worst else None, as_of),
            "via": f"Met through {pointer}" if pointer else "",
            "fix": fix,
        })

    pages = []
    for pid in sorted(policies, key=lambda p: (p[:3], int(p[4:]) if p[4:].isdigit() else 0)):
        tiles = sorted(policies[pid], key=lambda t: _stmt_key(t["statement"]))
        reg = register.get(pid, {})
        page_id = reg.get("confluence_page_id") or next((t["url"].rsplit("/", 1)[-1] for t in tiles if t["url"]), "")
        pages.append({
            "policy": pid, "title": reg.get("title", ""), "version": str(reg.get("version", "")),
            "url": f"{WIKI}/{page_id}" if page_id else "",
            "tiles": tiles,
            "counts": {k: sum(1 for t in tiles if t["status"] == k) for k, _ in TILE_STATUSES},
        })

    links_by = {}
    for (pid, num), rows in grouped.items():
        for r in rows:
            if r.get("control_id"):
                links_by.setdefault(r["control_id"], set()).add((pid, num))
    controls = []
    for c in bq.get("ccf_controls", []):
        if c.get("status") != "active":
            continue
        st = status.get(c["control_id"], {})
        ts = tests_by.get(c["control_id"], [])
        controls.append({
            "id": c["control_id"], "title": c["title"], "owner": c["owner_role"], "frequency": c["frequency"],
            "nature": c["nature"], "key": bool(c.get("is_key_control")),
            "status": st.get("control_status", "no_test"), "tile": control_tile(c["control_id"], status, ts),
            "findings": st.get("findings"), "failing": st.get("failing_tests") or "",
            "overdue": st.get("overdue_tests") or "", "last": st.get("last_evidence_on"),
            "next_due": st.get("evidence_next_due"),
            "statements": [f"{p} st. {n}" for p, n in sorted(links_by.get(c["control_id"], set()),
                                                            key=lambda x: (x[0], _stmt_key(x[1])))],
            "policies": sorted({p for p, _ in links_by.get(c["control_id"], set())}),
            "tests": [f"{t['test_type']} {t['test_ref']} ({t['coverage']})" for t in ts],
        })
    controls.sort(key=lambda c: c["id"])
    return {"policies": pages, "controls": controls, "tile_statuses": TILE_STATUSES, "legend": LEGEND,
            "control_status_date": next(iter(status.values()), {}).get("status_date")}


# ---------- build ----------

def build_html(snapshot: dict) -> str:
    data = json.dumps(snapshot, default=str).replace("</", "<\\/")
    return (TEMPLATE
            .replace("__DATA__", data)
            .replace("__AS_OF__", html.escape(snapshot["as_of"]))
            .replace("__POL03__", POL03_URL))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--no-open", action="store_true", help="build without opening the browser")
    args = p.parse_args(argv)
    today = date.today()
    bq = query_bigquery()
    snapshot = assemble(bq, bq.pop("register") or read_register(), read_manifest(), today, run_record_days())
    PORTAL_DIR.mkdir(parents=True, exist_ok=True)
    (PORTAL_DIR / f"snapshot-{today.isoformat()}.json").write_text(json.dumps(snapshot, indent=1, default=str))
    page = PORTAL_DIR / "index.html"
    page.write_text(build_html(snapshot))
    cols = sum(len(t["columns"]) for t in snapshot["tables"])
    print(f"Portal built: {len(snapshot['tables'])} tables, {cols} columns, {len(snapshot['findings'])} findings.")
    print(f"Open: {page}")
    if not args.no_open:
        webbrowser.open(page.as_uri())
    return 0


TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ECT Data & Governance Portal</title>
<style>
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1b;--mute:#6b6b66;--line:#e2e2dc;--acc:#2b5fd9;
--pass:#1f7a4d;--find:#b3261e;--att:#9a6700;--man:#6b6b66}
@media(prefers-color-scheme:dark){:root{--bg:#161615;--card:#1f1f1d;--ink:#ecece8;--mute:#a3a39c;--line:#33332f;
--acc:#7aa2ff;--pass:#5fc28d;--find:#ff8a80;--att:#e3b341;--man:#a3a39c}}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 system-ui,-apple-system,sans-serif;background:var(--bg);color:var(--ink)}
header{padding:20px 28px;border-bottom:1px solid var(--line);background:var(--card)}
h1{font-size:20px;margin:0}.sub{color:var(--mute);font-size:13px}
nav{display:flex;gap:4px;padding:0 28px;background:var(--card);border-bottom:1px solid var(--line)}
nav button{border:0;background:none;padding:10px 14px;font:inherit;color:var(--mute);cursor:pointer;border-bottom:2px solid transparent}
nav button.on{color:var(--ink);border-color:var(--acc)}
main{padding:24px 28px;max-width:1300px}section{display:none}section.on{display:block}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:22px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.tile b{display:block;font-size:22px;font-variant-numeric:tabular-nums}.tile span{color:var(--mute);font-size:12px}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:8px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--mute);font-weight:600}tr:last-child td{border-bottom:0}
.pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600;border:1px solid currentColor}
.pass{color:var(--pass)}.findings{color:var(--find)}.attention{color:var(--att)}.manual{color:var(--man)}
a{color:var(--acc)}.muted{color:var(--mute)}code{font-size:12px}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
input,select{font:inherit;padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--ink)}
input{min-width:260px}.tbl{cursor:pointer}.tbl:hover{background:color-mix(in srgb,var(--acc) 6%,transparent)}
.detail td{background:var(--bg)}.tag{font-size:11px;color:var(--mute);margin-right:8px;white-space:nowrap}
.ctls{display:grid;grid-template-columns:repeat(auto-fill,minmax(215px,1fr));gap:12px;margin-bottom:26px}
.ctl{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px;display:flex;flex-direction:column;gap:4px}
.ctl .hd{font-size:12px;color:var(--mute)}.ctl .t{font-weight:600;min-height:2.6em}
.ctl b{font-size:28px;font-variant-numeric:tabular-nums;line-height:1.1}.ctl .m{font-size:12px;color:var(--mute)}
.meter{height:6px;border-radius:3px;background:var(--line);overflow:hidden}.meter i{display:block;height:100%}
.ctl.manual b{font-size:16px;color:var(--man)}td.r,th.r{text-align:right;font-variant-numeric:tabular-nums}
.info{position:relative;display:inline-block;vertical-align:middle;margin-left:6px}
.i{display:inline-flex;align-items:center;justify-content:center;width:17px;height:17px;border-radius:50%;
border:1.5px solid var(--acc);color:var(--acc);font:italic 700 11px Georgia,serif;cursor:help;user-select:none}
.pop{display:none;position:absolute;top:calc(100% + 2px);z-index:20;width:min(700px,90vw);background:var(--card);
border:1px solid var(--line);border-radius:8px;box-shadow:0 8px 28px rgba(0,0,0,.18);padding:10px 12px;text-align:left;
font-weight:400;color:var(--ink);cursor:auto}
.pop::before{content:"";position:absolute;left:0;right:0;top:-6px;height:6px}
.info:hover .pop,.info:focus-within .pop{display:block}
.pop .ph{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:6px;font-size:12px;color:var(--mute)}
.pop pre{margin:0;max-height:320px;overflow:auto;background:var(--bg);border:1px solid var(--line);border-radius:6px;
padding:8px 10px;font:12px/1.45 ui-monospace,Menlo,monospace;white-space:pre-wrap;word-break:break-word;user-select:text}
.pop button{font:inherit;font-size:12px;padding:3px 10px;border:1px solid var(--acc);color:var(--acc);background:none;border-radius:5px;cursor:pointer}
.ctl .hd{display:flex;justify-content:space-between;align-items:center}
.rules{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px}.rules span.r{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:5px 10px}
.tgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px;margin:12px 0 22px}
.st{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--man);border-radius:8px;padding:12px 14px;display:flex;flex-direction:column;gap:5px}
.st .hd{font-size:12px;color:var(--mute);display:flex;justify-content:space-between;align-items:center}
.fx{margin:6px 0 8px;padding-left:18px}.fx li{margin-bottom:4px}.q{margin-top:8px}.st .t{font-weight:600}.st .m{font-size:12px;color:var(--mute)}
.s-failing,.s-overdue{border-left-color:var(--find)}.s-not_tested,.s-not_shown{border-left-color:var(--att)}
.s-passing,.s-people{border-left-color:var(--pass)}.s-partly,.s-not_due{border-left-color:var(--acc)}
.c-failing,.c-overdue{color:var(--find)}.c-not_tested,.c-not_shown{color:var(--att)}.c-passing,.c-people{color:var(--pass)}
.c-partly,.c-not_due{color:var(--acc)}.c-background{color:var(--man)}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:6px 0}.chips span{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:2px 10px;font-size:12px}
.legend{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 14px}.legend summary{cursor:pointer;font-weight:600}
.legend dl{display:grid;grid-template-columns:max-content 1fr;gap:4px 14px;margin:8px 0 0}.legend dt{font-weight:600}.legend dd{margin:0;color:var(--mute)}
.h2{font-size:16px;margin:26px 0 10px}#phead h2{margin:4px 0 0;font-size:18px}
.note{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--att);padding:10px 14px;border-radius:6px;margin-bottom:18px}
</style></head><body>
<header><h1>ECT Data &amp; Governance Portal</h1>
<div class="sub">Snapshot __AS_OF__ · read-only · <strong>Internal: private copy, never commit or publish</strong> ·
policies, controls and the data catalog</div></header>
<nav><button class="on" data-s="pols">Policies</button><button data-s="aud">Audit view</button><button data-s="exp">Explore</button><button data-s="fnd">Findings</button></nav>
<main>
<section id="pols" class="on"><div class="bar"><select id="pp"></select></div>
<div id="phead"></div><div class="chips" id="pchips"></div><div class="tgrid" id="ptiles"></div>
<details class="legend" open><summary>What each status means</summary><dl id="legend"></dl></details>
</section>
<section id="aud"><div class="note"><strong>Audit view.</strong> The only page that shows control IDs and check codes, for auditors
and the GRC team. Policy pages show the same results in plain words.</div>
<div class="bar"><select id="ap"><option value="">All policies</option></select><select id="ao"><option value="">All owners</option></select>
<select id="as"><option value="">All statuses</option></select></div>
<table><thead><tr><th>Control</th><th>Status</th><th>Owner · nature</th><th>Policy statements</th><th>Tests</th><th>Detail</th></tr></thead>
<tbody id="ctlrows"></tbody></table>
<h2 class="h2">POL-03 detailed measures</h2><div class="tiles" id="tiles"></div>
<div class="note">Each POL-03 statement is a control. <strong>Compliant %</strong> = items passing ÷ items tested. An item
(column, table, register entry or day) counts once, however many findings it has. Hover <span class="i">i</span> for
the query that lists what to fix; copy it into the BigQuery console. To change a classification, use <em>Request an edit</em> on the Explore tab.</div>
<div class="ctls" id="ctls"></div>
</section>
<section id="exp"><div class="bar"><input id="q" placeholder="Search tables and columns"><select id="fl"><option value="">All layers</option>
<option>raw</option><option>staging</option><option>marts</option></select><select id="ft"><option value="">All classifications</option></select>
<select id="ff"><option value="">With or without findings</option><option value="y">With findings only</option></select></div>
<table><thead><tr><th>Table</th><th>Domain</th><th>Owner / steward</th><th>Classification</th><th>Columns</th><th>Rows</th><th>Findings</th></tr></thead>
<tbody id="tbls"></tbody></table></section>
<section id="fnd"><div class="rules" id="rulestrip"></div><div class="bar"><select id="fr"><option value="">All rules</option></select></div>
<table><thead><tr><th>Rule</th><th>Table</th><th>Column</th><th>Detail</th></tr></thead><tbody id="fnds"></tbody></table></section>
</main>
<script>
const D=__DATA__;
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const RULES={"CLS-01":"Column not classified","CLS-02":"Register entry for missing column","CLS-03":"Classification not approved",
"CLS-04":"Table label inconsistent with columns","CLS-05":"Classification changes between raw and staging","CLS-06":"Above the marts cap",
"CLS-07":"Register steward differs from table label","CLS-08":"Invalid classification value"};
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{document.querySelectorAll('nav button,section').forEach(e=>e.classList.remove('on'));
b.classList.add('on');document.getElementById(b.dataset.s).classList.add('on')});
const cols=D.tables.reduce((n,t)=>n+t.columns.length,0), classified=D.tables.reduce((n,t)=>n+t.columns.filter(c=>c.classification).length,0);
const info=(sql,label)=>sql?`<span class="info" tabindex="0" onclick="event.stopPropagation()"><span class="i">i</span>
<span class="pop" tabindex="-1"><span class="ph"><span>${esc(label||'Query: lists what to fix')} · paste into BigQuery</span>
<button type="button" onclick="copySql(this)">Copy</button></span><pre>${esc(sql)}</pre></span></span>`:'';
function copySql(b){const t=(b.closest('.q')||b.closest('.pop')).querySelector('pre').textContent,done=()=>{b.textContent='Copied';setTimeout(()=>b.textContent='Copy',1500)};
if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(t).then(done,()=>fallback(t,done))}else fallback(t,done)}
function fallback(t,done){const a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();
try{document.execCommand('copy');done()}finally{a.remove()}}
document.addEventListener('mouseover',e=>{const w=e.target.closest('.info');if(!w)return;const p=w.querySelector('.pop'),r=w.getBoundingClientRect(),
pw=Math.min(700,innerWidth*.9);if(r.left+pw>innerWidth-12){p.style.left='auto';p.style.right='-8px'}else{p.style.left='-8px';p.style.right='auto'}});
const meas=D.statements.filter(x=>x.pct!==null), avg=meas.reduce((n,x)=>n+x.pct,0)/meas.length;
const fmt=n=>Number(n).toLocaleString(), col=p=>p===100?'var(--pass)':p>=90?'var(--att)':'var(--find)';
document.getElementById('tiles').innerHTML=[[avg.toFixed(1)+'%','average compliance, '+meas.length+' measured controls'],
[meas.filter(x=>x.pct===100).length+' of '+meas.length,'controls fully compliant'],[D.statements.length-meas.length,'controls checked by people'],
[fmt(D.findings.length),'open CLS findings'],[fmt(cols),'columns in the warehouse']]
.map(([v,l])=>`<div class="tile"><b>${esc(v)}</b><span>${esc(l)}</span></div>`).join('');
document.getElementById('ctls').innerHTML=D.statements.map(s=>s.pct===null?
`<div class="ctl manual"><div class="hd">Statement ${s.number}</div><div class="t">${esc(s.short)}</div><b>Manual</b><div class="m">Checked by people</div></div>`:
`<div class="ctl"><div class="hd"><span>Statement ${s.number}${s.rules.length?' · '+s.rules.map(esc).join(', '):''}</span>${info(s.sql,'Statement '+s.number+': '+s.text)}</div><div class="t">${esc(s.short)}</div>
<b style="color:${col(s.pct)}">${s.pct.toFixed(1)}%</b><div class="meter"><i style="width:${s.pct}%;background:${col(s.pct)}"></i></div>
<div class="m"><strong>${fmt(s.failing)}</strong> failing of ${fmt(s.population)} ${esc(s.unit)}</div></div>`).join('');
const TS=Object.fromEntries(D.tile_statuses);
const pp=document.getElementById('pp');pp.innerHTML=D.policies.map((p,i)=>`<option value="${i}">${esc(p.policy)} ${esc(p.title)}</option>`).join('');
document.getElementById('legend').innerHTML=D.tile_statuses.map(([k,l])=>`<dt class="c-${k}">${esc(l)}</dt><dd>${esc(D.legend[k])}</dd>`).join('');
function renderPolicy(){const p=D.policies[+pp.value||0];if(!p)return;
document.getElementById('phead').innerHTML=`<h2>${esc(p.policy)} ${esc(p.title)}</h2><div class="muted">Version ${esc(p.version)} · ${p.tiles.length} statements ·
${p.url?`<a href="${esc(p.url)}" target="_blank">Open the policy in Confluence</a>`:''}</div>`;
document.getElementById('pchips').innerHTML=D.tile_statuses.filter(([k])=>p.counts[k]).map(([k,l])=>`<span class="c-${k}">${esc(l)}: ${p.counts[k]}</span>`).join('');
const fixPop=f=>`<span class="info" tabindex="0"><span class="i">i</span><span class="pop" tabindex="-1"><strong>What to fix</strong>
<ul class="fx">${f.items.map(i=>`<li><strong>${esc(i.what)}</strong> (${fmt(i.count)}): ${esc(i.steps)}</li>`).join('')}</ul>
${f.who?`<p class="muted">Owner: ${esc(f.who)}. Changes go through the normal process (pull request or ticket), never edited directly in BigQuery.</p>`:''}
${f.queries.map(q=>`<div class="q"><span class="ph"><span>Query: ${esc(q.label)} · paste into BigQuery</span><button type="button" onclick="copySql(this)">Copy</button></span><pre>${esc(q.sql)}</pre></div>`).join('')}</span></span>`;
document.getElementById('ptiles').innerHTML=p.tiles.map(t=>`<div class="st s-${t.status}"><div class="hd"><span>${esc(p.policy)} · Statement ${esc(t.statement)}</span>${t.fix?fixPop(t.fix):''}</div>
<div class="t">${esc(t.title)}</div><div><span class="pill c-${t.status}">${esc(t.label)}${t.count!=null?' ('+fmt(t.count)+')':''}</span></div>
<div class="m">${esc(t.how)}${t.via?' · '+esc(t.via):''}</div>${t.url?`<div class="m"><a href="${esc(t.url)}" target="_blank">Read the full statement in Confluence</a></div>`:''}</div>`).join('')}
pp.oninput=renderPolicy;renderPolicy();
const ap=document.getElementById('ap'),ao=document.getElementById('ao'),as=document.getElementById('as');
ap.innerHTML+=D.policies.map(p=>`<option>${esc(p.policy)}</option>`).join('');
ao.innerHTML+=[...new Set(D.controls.map(c=>c.owner))].sort().map(o=>`<option>${esc(o)}</option>`).join('');
as.innerHTML+=D.tile_statuses.filter(([k])=>k!=='background').map(([k,l])=>`<option value="${k}">${esc(l)}</option>`).join('');
function renderControls(){const P=ap.value,O=ao.value,S=as.value;
const rows=D.controls.filter(c=>(!P||c.policies.includes(P))&&(!O||c.owner===O)&&(!S||c.tile===S));
document.getElementById('ctlrows').innerHTML=rows.map(c=>`<tr><td><strong>${esc(c.id)}</strong>${c.key?' <span class="tag">key</span>':''}<br>${esc(c.title)}</td>
<td><span class="pill c-${c.tile}">${esc(TS[c.tile])}</span><br><span class="muted">${esc(c.status)}</span></td>
<td>${esc(c.owner)}<br><span class="muted">${esc(c.nature)} · ${esc(c.frequency)}</span></td><td>${c.statements.map(esc).join('<br>')||'<span class="attention">none</span>'}</td>
<td>${c.tests.map(esc).join('<br>')||'<span class="attention">no test</span>'}</td>
<td>${c.failing?'Failing: '+esc(c.failing)+'<br>':''}${c.overdue?'Overdue: '+esc(c.overdue)+'<br>':''}${c.last?'Last evidence '+esc(c.last)+'<br>':''}${c.next_due?'Next due '+esc(c.next_due):''}</td></tr>`).join('')||
'<tr><td colspan="6" class="muted">No controls match</td></tr>'}
[ap,ao,as].forEach(e=>e.oninput=renderControls);renderControls();
const tiers=['Secret','Confidential','Sensitive','Internal','Public'];
document.getElementById('ft').innerHTML+=tiers.map(t=>`<option>${t}</option>`).join('')+'<option value="-">Not classified</option>';
Object.keys(RULES).forEach(r=>document.getElementById('fr').innerHTML+=`<option value="${r}">${r} ${esc(RULES[r])} (${D.rule_counts[r]||0})</option>`);
const open=new Set();
function nf(t){return t.findings.length+t.columns.reduce((n,c)=>n+c.findings.length,0)}
function renderTables(){const q=document.getElementById('q').value.toLowerCase(),L=document.getElementById('fl').value,
T=document.getElementById('ft').value,F=document.getElementById('ff').value;let h='';
for(const t of D.tables){if(L&&t.layer!==L)continue;const key=t.layer+'.'+t.name;
let cs=t.columns.filter(c=>(!T||(T==='-'?!c.classification:c.classification===T))&&(!q||key.includes(q)||c.name.toLowerCase().includes(q)||(c.description||'').toLowerCase().includes(q)));
if(!cs.length&&!(!T&&q&&key.includes(q)))continue;if(F&&!nf(t))continue;const lb=t.labels;
h+=`<tr class="tbl" data-k="${esc(key)}"><td><strong>${esc(key)}</strong> <span class="tag">${esc(t.kind)}</span>${nf(t)?info(t.sql,'Findings for '+key):''}<br><span class="muted">${esc(t.description)}</span></td>
<td>${esc(lb.domain)}</td><td>${esc(lb.data_owner)}<br><span class="muted">${esc(lb.data_steward)}</span></td><td>${esc(lb.classification)}</td>
<td>${t.columns.length}</td><td>${t.rows==null?'':Number(t.rows).toLocaleString()}</td>
<td>${nf(t)?`<span class="findings">${nf(t)}</span>`:'<span class="pass">0</span>'}${t.missing_labels.length?`<br><span class="attention">missing labels: ${t.missing_labels.map(esc).join(', ')}</span>`:''}</td></tr>`;
if(open.has(key)||q||T){h+=`<tr class="detail"><td colspan="7">${t.findings.length?`<p>Table findings: ${t.findings.map(r=>`<span class="findings">${r} ${esc(RULES[r])}</span>`).join(', ')}</p>`:''}
<p>${Object.entries(lb).map(([k,v])=>`<span class="tag">${esc(k)}=${esc(v)}</span>`).join('')}</p>
<table><thead><tr><th>Column</th><th>Type</th><th>Classification</th><th>Category / treatment</th><th>Status</th><th>Findings</th><th></th></tr></thead><tbody>
${cs.map(c=>`<tr><td><code>${esc(c.name)}</code><br><span class="muted">${esc(c.description||c.rationale)}</span></td><td>${esc(c.type)}</td>
<td>${c.classification?esc(c.classification):'<span class="findings">not classified</span>'}</td><td>${esc(c.category)}<br><span class="muted">${esc(c.treatment)}</span></td>
<td>${esc(c.status)}${c.approved_by?`<br><span class="muted">${esc(c.approved_by)} ${esc(c.approved_on)}</span>`:''}</td>
<td>${c.findings.map(r=>`<span class="findings" title="${esc(RULES[r])}">${r}</span>`).join(' ')}</td><td><a href="${esc(c.edit)}" target="_blank">Request an edit</a></td></tr>`).join('')}
</tbody></table></td></tr>`}}
document.getElementById('tbls').innerHTML=h||'<tr><td colspan="7" class="muted">No matches</td></tr>';
document.querySelectorAll('.tbl').forEach(r=>r.onclick=()=>{const k=r.dataset.k;open.has(k)?open.delete(k):open.add(k);renderTables()})}
['q','fl','ft','ff'].forEach(i=>document.getElementById(i).oninput=renderTables);renderTables();
function renderFindings(){const R=document.getElementById('fr').value;
document.getElementById('fnds').innerHTML=D.findings.filter(f=>!R||f.rule_id===R).map(f=>`<tr><td><span class="findings">${esc(f.rule_id)}</span><br>
<span class="muted">${esc(RULES[f.rule_id])}</span></td><td>${esc(f.layer+'.'+f.table_name)}</td><td><code>${esc(f.column_name)}</code></td><td>${esc(f.detail)}</td></tr>`).join('')}
document.getElementById('rulestrip').innerHTML=Object.keys(RULES).map(r=>`<span class="r"><strong>${r}</strong> ${esc(RULES[r])}
<span class="muted">(${fmt(D.rule_counts[r]||0)})</span>${info(D.rule_sql[r],r+' '+RULES[r])}</span>`).join('');
document.getElementById('fr').oninput=renderFindings;renderFindings();
</script></body></html>"""


if __name__ == "__main__":
    sys.exit(main())
