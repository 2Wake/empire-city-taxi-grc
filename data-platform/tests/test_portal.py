"""ECT Data & Governance Portal (GOV-179): assembly and page build, without BigQuery."""
import json
import re
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, urlparse

from ect_platform import portal

TODAY = date(2026, 11, 28)
RUN = datetime(2026, 11, 28, 11, 43, tzinfo=timezone.utc)


def reg(table, col, tier, approved_on="2026-11-20", layer="staging"):
    return {"layer": layer, "table_name": table, "column_name": col, "classification": tier,
            "data_category": "x", "treatment": "inherited", "data_owner": "vp-hr", "data_steward": "hr-data-steward",
            "status": "approved", "approved_by": "vp-hr", "approved_on": approved_on, "rationale": "r"}


def fake_bq(findings=(), accuracy=(5, 5)):
    return {
        "columns": [{"layer": "staging", "table_name": "stg_emp", "column_name": c, "data_type": "STRING",
                     "ordinal_position": i} for i, c in enumerate(["employee_id", "ssn_last4", "notes"])],
        "labels": {"staging.stg_emp": portal.parse_labels(
            '[STRUCT("domain", "hr"), STRUCT("layer", "staging"), STRUCT("data_owner", "vp-hr"), '
            'STRUCT("data_steward", "hr-data-steward"), STRUCT("classification", "confidential")]')},
        "tables": [{"layer": "staging", "table_name": "stg_emp", "row_count": 10, "size_bytes": 100,
                    "last_modified": RUN, "kind": "view"}],
        "findings": list(findings),
        "accuracy": {"correct": accuracy[0], "total": accuracy[1]},
    }


def finding(rule, col="notes"):
    return {"rule_id": rule, "layer": "staging", "table_name": "stg_emp", "column_name": col, "detail": "d",
            "evaluated_at": RUN}


REGISTER = [reg("stg_emp", "employee_id", "Internal"), reg("stg_emp", "ssn_last4", "Confidential")]
MANIFEST = {"generated_at": None, "docs": {"staging.stg_emp": {"table": "Employees", "columns": {"notes": "Free text"}}}}


def statement(snap, n):
    return next(s for s in snap["statements"] if s["number"] == n)


def test_parse_labels():
    assert portal.parse_labels('[STRUCT("domain", "trips"), STRUCT("pci_scope", "false")]') == {
        "domain": "trips", "pci_scope": "false"}
    assert portal.parse_labels(None) == {}


def test_assemble_joins_register_labels_and_findings():
    snap = portal.assemble(fake_bq([finding("CLS-01")]), REGISTER, MANIFEST, TODAY)
    t = snap["tables"][0]
    assert t["description"] == "Employees"
    assert t["missing_labels"] == ["source_system", "data_origin"]
    notes = next(c for c in t["columns"] if c["name"] == "notes")
    assert notes["classification"] == "" and notes["findings"] == ["CLS-01"]
    assert notes["steward"] == "hr-data-steward"  # falls back to the table label
    assert snap["rule_counts"]["CLS-01"] == 1


def test_statements_are_measured_controls():
    snap = portal.assemble(fake_bq([finding("CLS-01"), finding("CLS-01"), finding("CLS-06")]), REGISTER, MANIFEST,
                           TODAY, {TODAY})
    s1 = statement(snap, 1)
    assert (s1["population"], s1["failing"], s1["pct"]) == (3, 1, 66.7)  # duplicate findings count once
    assert s1["unit"] == "columns" and s1["status"] == "findings"
    assert (statement(snap, 2)["failing"], statement(snap, 2)["pct"]) == (0, 100.0)
    assert statement(snap, 8)["failing"] == 1      # the table is missing two required labels
    assert statement(snap, 10)["pct"] is None and statement(snap, 10)["status"] == "manual"
    assert statement(snap, 11)["population"] == 0  # no marts entries in this register
    assert statement(snap, 16)["pct"] == 100.0
    assert "edit" not in s1                        # Request an edit lives on the Explore tab only


def test_review_age_secret_accuracy_and_runs():
    register = REGISTER + [reg("stg_cards", "card_number", "Secret", approved_on="2025-10-01")]
    run_days = {date(2026, 11, 24), date(2026, 11, 25), date(2026, 11, 26), date(2026, 11, 28)}
    snap = portal.assemble(fake_bq(accuracy=(4, 5)), register, MANIFEST, TODAY, run_days)
    assert (statement(snap, 9)["failing"], statement(snap, 9)["population"]) == (1, 3)
    s14 = statement(snap, 14)
    assert (s14["failing"], s14["population"]) == (1, 3) and "staging.stg_cards.card_number" in s14["note"]
    assert statement(snap, 16)["pct"] == 80.0
    s15 = statement(snap, 15)
    assert (s15["population"], s15["failing"]) == (5, 1)  # 11-24 to 11-28; 11-27 had no run


def test_edit_link_is_a_prefilled_gov_task():
    q = parse_qs(urlparse(portal.edit_link("staging.stg_emp.notes classification", "not classified",
                                           "hr-data-steward", "vp-hr")).query)
    assert q["pid"] == ["10000"] and q["issuetype"] == ["10004"] and q["labels"] == ["catalog-edit-request"]
    for section in ("Description", "Why it matters", "Potential blockers", "Intended outcome"):
        assert f"h2. {section}" in q["description"][0]


def test_page_escapes_script_breakout():
    bq = fake_bq([dict(finding("CLS-08"), detail="</script><img src=x onerror=alert(1)>")])
    page = portal.build_html(portal.assemble(bq, REGISTER, MANIFEST, TODAY))
    assert "</script><img" not in page
    assert page.count("</script>") == 1


def test_remediation_sql_lists_and_never_changes():
    snap = portal.assemble(fake_bq([finding("CLS-01")]), REGISTER, MANIFEST, TODAY, {TODAY})
    measured = [s for s in snap["statements"] if s["pct"] is not None]
    assert all(s["sql"] for s in measured)
    assert all(s["sql"] is None for s in snap["statements"] if s["pct"] is None)
    every = [s["sql"] for s in measured] + list(snap["rule_sql"].values()) + [t["sql"] for t in snap["tables"]]
    for q in every:
        body = "\n".join(l for l in q.splitlines() if not l.startswith("--")).lower()
        assert body.lstrip().startswith(("select", "with"))
        assert not any(w in body.split() for w in ("update", "delete", "insert", "merge", "drop", "alter"))
        assert "empire-city-taxi." in q          # fully qualified, ready to paste
    assert "-- Fix:" in snap["rule_sql"]["CLS-03"]


def test_compliance_tab_has_info_icons_not_details():
    page = portal.build_html(portal.assemble(fake_bq([finding("CLS-01")]), REGISTER, MANIFEST, TODAY, {TODAY}))
    assert 'id="stm"' not in page and "<h3>Detail" not in page
    assert "copySql" in page


# ---------- policy pages and audit view (GOV-197) ----------

def ccf_bq():
    st = lambda c, s, **k: dict({"control_id": c, "control_status": s, "status_date": TODAY, "findings": None,
                                 "failing_tests": None, "overdue_tests": None, "last_evidence_on": None,
                                 "evidence_next_due": None}, **k)
    link = lambda n, lt, c="", title="Promise", pt="": {"policy_id": "POL-02", "policy_version": "2.0", "statement": n,
                                                       "statement_title": title, "link_type": lt, "control_id": c,
                                                       "points_to": pt, "confluence_page_id": "557061"}
    return dict(fake_bq(), **{
        "ccf_statements": [
            link("1", "control", "ECT-AC-01", "Access only through approved roles"),
            link("1", "control", "ECT-AC-02"),               # same statement, second control
            link("2", "background"),
            link("3", "control", "ECT-AC-03"),
            link("4", "control", "ECT-AC-04"),
            link("10", "pointer", "ECT-HR-07", pt="POL-14"),
            link("16a", "control", "ECT-AC-05"),
        ],
        "ccf_tests": [
            {"control_id": "ECT-AC-01", "test_type": "dq_rule", "test_ref": "ACC-01", "test_name": "x", "coverage": "full"},
            {"control_id": "ECT-AC-02", "test_type": "dq_rule", "test_ref": "ACC-06", "test_name": "x", "coverage": "full"},
            {"control_id": "ECT-AC-05", "test_type": "recurring_task", "test_ref": "GOV-180", "test_name": "x",
             "coverage": "full"},
            {"control_id": "ECT-HR-07", "test_type": "dq_rule", "test_ref": "HR-04", "test_name": "x", "coverage": "full"},
        ],
        "ccf_controls": [{"control_id": c, "title": "t", "owner_role": "ciso", "frequency": "daily", "nature": "automated",
                          "is_key_control": True, "status": "active"}
                         for c in ("ECT-AC-01", "ECT-AC-02", "ECT-AC-03", "ECT-AC-04", "ECT-AC-05", "ECT-HR-07")],
        "ccf_status": [
            st("ECT-AC-01", "passing"),
            st("ECT-AC-02", "failing", findings=9, failing_tests="ACC-06 (5), ACC-07 (4)"),
            st("ECT-AC-03", "partly_tested_passing"),
            st("ECT-AC-04", "no_test"),
            st("ECT-AC-05", "evidence_not_yet_due", evidence_next_due=date(2027, 3, 31)),
            st("ECT-HR-07", "passing"),
        ],
        "policy_register": [{"doc_id": "POL-02", "title": "Access Control Policy", "doc_type": "policy", "version": "2.0",
                             "confluence_page_id": "557061"}],
    })


def tiles_of(snap):
    return {t["statement"]: t for t in snap["policies"][0]["tiles"]}


def test_policy_tiles_show_the_worst_status_in_plain_words():
    snap = portal.assemble(ccf_bq(), REGISTER, MANIFEST, TODAY)
    t = tiles_of(snap)
    assert [x["statement"] for x in snap["policies"][0]["tiles"]] == ["1", "2", "3", "4", "10", "16a"]
    assert t["1"]["status"] == "failing" and t["1"]["count"] == 9      # worst of passing and failing
    assert t["2"]["status"] == "background"
    assert t["3"]["status"] == "partly"
    assert t["4"]["status"] == "not_tested"
    assert t["10"]["status"] == "passing" and t["10"]["via"] == "Met through POL-14"
    assert t["16a"]["status"] == "not_due" and "next due 2027-03-31" in t["16a"]["how"]
    assert snap["policies"][0]["counts"]["failing"] == 1


def test_policy_pages_carry_no_codes():
    snap = portal.assemble(ccf_bq(), REGISTER, MANIFEST, TODAY)
    # Codes may appear only inside the remediation query box (owner decision 2026-12-07).
    faces = [{k: v for k, v in tile.items() if k != "fix"} for p in snap["policies"] for tile in p["tiles"]]
    steps = [i for p in snap["policies"] for tile in p["tiles"] if tile["fix"] for i in tile["fix"]["items"]]
    text = json.dumps(faces) + json.dumps(steps)
    assert not re.search(r"ECT-[A-Z]+-\d|\b(ACC|CLS|CFG|DQ|HR|PCI)-\d", text)
    assert "Read the full statement" not in text   # link text lives in the page template, URL only here
    assert all(t["url"].endswith("/557061") for t in snap["policies"][0]["tiles"])


def test_audit_view_lists_controls_with_codes():
    snap = portal.assemble(ccf_bq(), REGISTER, MANIFEST, TODAY)
    c = {x["id"]: x for x in snap["controls"]}
    assert c["ECT-AC-02"]["tile"] == "failing" and "ACC-06" in c["ECT-AC-02"]["failing"]
    assert c["ECT-AC-05"]["tile"] == "not_due"
    assert c["ECT-AC-01"]["statements"] == ["POL-02 st. 1"]
    page = portal.build_html(snap)
    assert 'id="aud"' in page and 'id="pols"' in page and "Read the full statement in Confluence" in page


def test_manual_control_passing_is_done_by_people():
    bq = ccf_bq()
    bq["ccf_status"] = [dict(s, control_status="passing", last_evidence_on=date(2026, 12, 1),
                             evidence_next_due=date(2027, 1, 5)) if s["control_id"] == "ECT-AC-05" else s
                        for s in bq["ccf_status"]]
    t = tiles_of(portal.assemble(bq, REGISTER, MANIFEST, TODAY))["16a"]
    assert t["status"] == "people" and "last done 2026-12-01" in t["how"]


def test_failing_tiles_carry_plain_fix_steps_and_read_only_queries():
    t = tiles_of(portal.assemble(ccf_bq(), REGISTER, MANIFEST, TODAY))
    fix = t["1"]["fix"]
    assert [i["count"] for i in fix["items"]] == [5, 4]
    assert fix["items"][0]["what"] == "Access granted with no approval recorded"
    assert fix["who"] == "ciso"
    assert len(fix["queries"]) == 1
    q = fix["queries"][0]["sql"]
    assert "'ACC-06', 'ACC-07'" in q and "-- Fix:" in q and "empire-city-taxi." in q
    body = "\n".join(l for l in q.splitlines() if not l.startswith("--")).lower()
    assert body.lstrip().startswith("select")
    assert not any(w in body.split() for w in ("update", "delete", "insert", "merge", "drop", "alter"))
    assert t["3"]["fix"] is None and t["4"]["fix"] is None     # only failing tiles get the icon


def test_fix_queries_split_by_source():
    qs = portal.fix_queries(["CLS-01", "ACC-08", "HR-01", "PCI-02"])
    assert [q["label"] for q in qs] == ["Columns and tables to fix", "Role accounts to fix", "Records to fix"]
    assert "fct_role_access_tests" in qs[1]["sql"] and "result != 'pass'" in qs[1]["sql"]
    assert "'HR-01', 'PCI-02'" in qs[2]["sql"]
    assert "POL-03 st. 3" not in qs[1]["sql"] + qs[2]["sql"]   # the classification process is for CLS only
    assert "POL-03 st. 3" in qs[0]["sql"]
    assert set(portal.REMEDIATION) >= {r for r in portal.RULES}   # every CLS rule has plain steps
