"""Knowledge Catalog import (GOV-167): what gets written, checked offline against STD-02 section 6."""
from ect_platform import catalog as c


def row(**kw):
    base = dict(layer="marts", table_name="t", column_name="x", classification="Internal", data_category="Operational",
                treatment="passthrough", data_owner="cfo", data_steward="finance-data-steward", status="approved",
                proposed_by="finance-data-steward", approved_by="cfo", approved_on="2026-11-20", rationale="why")
    return base | kw


def test_fields_match_std02_section_6():
    assert c.FIELD_NAMES == ["classification", "data_category", "treatment", "data_owner", "data_steward", "status",
                             "proposed_by", "approved_by", "approved_on", "rationale", "change_ref"]
    assert c.TIERS == ["Secret", "Confidential", "Sensitive", "Internal", "Public"]


def test_valid_row_is_copied_as_it_is():
    data, notes = c.aspect_values(row())
    assert notes == [] and data["classification"] == "Internal" and data["status"] == "approved"
    assert "change_ref" not in data          # empty values are left out, not written as ""


def test_value_outside_the_list_becomes_proposed_and_is_kept_in_rationale():
    data, notes = c.aspect_values(row(classification="Restricted"))
    assert "classification" not in data      # never silently corrected to a real tier (GV-D-004)
    assert data["status"] == "proposed" and "approved_by" not in data and "approved_on" not in data
    assert "'Restricted'" in data["rationale"] and "why" in data["rationale"]
    assert notes


def test_plan_covers_every_register_row_and_finds_the_two_restricted_rows():
    rows = c.read_register()
    p = c.plan(rows)
    assert sum(len(cols) for cols in p["tables"].values()) == len(rows)
    assert len(p["notes"]) == 2 and all("amount" in n for n in p["notes"])


def test_every_register_value_is_allowed_apart_from_the_known_two():
    for r in c.read_register():
        assert r["treatment"] in c.TREATMENTS and r["status"] in c.STATUSES


def test_probe_column_is_in_the_register():
    assert any((r["layer"], r["table_name"], r["column_name"]) == c.PROBE for r in c.read_register())


def test_names_and_keys():
    assert c.entry_name("marts", "dim_x").endswith("entryGroups/@bigquery/entries/bigquery.googleapis.com/"
                                                  "projects/empire-city-taxi/datasets/marts/tables/dim_x")
    assert c.aspect_key("ssn_last4") == "empire-city-taxi.global.ect-governance@Schema.ssn_last4"


def test_glossary_has_the_19_agreed_terms_with_unique_ids():
    terms = c.read_glossary()
    assert len(terms) == 19 and len({t["id"] for t in terms}) == 19
    pii = next(t for t in terms if t["id"] == "pii")
    assert pii["display_name"] == "Personally Identifiable Information" and "Also called: Personal Data" in pii["description"]


def test_aspect_type_definition_builds():
    from google.cloud import dataplex_v1 as dp
    t = c.aspect_type_resource(dp).metadata_template
    assert [f.name for f in t.record_fields] == c.FIELD_NAMES
    assert [f.index for f in t.record_fields] == list(range(1, 12))
    cls = t.record_fields[0]
    assert [v.name for v in cls.enum_values] == c.TIERS


class _CheckedClient:
    """Stands in for a Google client: every call is checked against the real method's signature and recorded."""
    def __init__(self, real_cls, answers=None):
        self.real, self.calls, self.answers = real_cls, [], answers or {}

    def __getattr__(self, name):
        import inspect
        sig = inspect.signature(getattr(self.real, name))

        def call(*args, **kwargs):
            sig.bind(None, *args, **kwargs)          # raises TypeError on an argument the library doesn't take
            self.calls.append((name, kwargs))
            return self.answers.get(name)
        return call


def test_write_table_sends_aspect_keys_inside_the_request():
    from google.cloud import dataplex_v1 as dp
    cat = _CheckedClient(dp.CatalogServiceClient)
    c._write_table(dp, cat, "marts", "dim_campaigns", {"campaign_id": {"classification": "Internal"}})
    (name, kw), = cat.calls
    req = kw["request"]
    assert name == "update_entry" and list(req.aspect_keys) == [c.aspect_key("campaign_id")]
    assert list(req.update_mask.paths) == ["aspects"] and c.aspect_key("campaign_id") in req.entry.aspects


def test_a_crash_is_recorded_and_fails_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "RUNS_DIR", tmp_path)
    monkeypatch.setitem(c.COMMANDS, "probe", lambda log: 1 / 0)
    assert c.main(["probe"]) == 1
    (record,) = tmp_path.iterdir()
    assert "Stopped by an error:** ZeroDivisionError" in record.read_text()


# --- After the import (2026-12-08): the catalog is the official copy -----------------------------------------

REGISTER_AT_IMPORT = "09d896d060fee69f210c65845b8cd79f1e935af087b2d917e7af71f9b8b76416"


def test_register_is_frozen_since_the_import():
    """STD-02 7.1: classification changes are made in Knowledge Catalog, never in this file. It's the record
    of what was imported on 2026-12-08 (551 rows, verified). If this fails, undo the edit and make the change
    in the catalog instead."""
    import hashlib
    assert hashlib.sha256(c.REGISTER.read_bytes()).hexdigest() == REGISTER_AT_IMPORT


def test_import_refuses_once_the_catalog_holds_classifications(monkeypatch):
    lines = []
    monkeypatch.setattr(c, "_clients", lambda: (None, None, None))
    monkeypatch.setattr(c, "_read_aspects", lambda dp, cat, l, t: {"x": {"classification": "Internal"}})
    assert c.run_import(lines.append) is False
    assert "Refused" in lines[0] and "official copy" in lines[0]


def test_extract_rows_match_the_raw_table_schema():
    from datetime import date
    rows = c.column_rows(date(2026, 12, 9), "2026-12-09T06:00:00-05:00", "raw", "t",
                         {"a": ({"classification": "Secret", "status": "approved", "change_ref": ""}, "2026-12-08T20:15:00+00:00")})
    assert set(rows[0]) == {n for n, _ in c.EXTRACT_SCHEMA[c.COLUMN_TABLE]}
    assert rows[0]["classification"] == "Secret" and rows[0]["change_ref"] is None   # empty means missing
    assert rows[0]["rationale"] is None and rows[0]["aspect_updated_at"] == "2026-12-08T20:15:00+00:00"


def test_extract_reads_aspects_with_calls_the_library_accepts():
    from google.cloud import dataplex_v1 as dp
    entry = dp.Entry(aspects={c.aspect_key("a"): dp.Aspect(data=c._struct({"classification": "Public"})),
                              "dataplex-types.global.schema": dp.Aspect()})
    cat = _CheckedClient(dp.CatalogServiceClient, {"lookup_entry": entry})
    got = c._read_aspects_full(dp, cat, "marts", "dim_x")
    assert list(got) == ["a"] and got["a"][0] == {"classification": "Public"}
    glo = _CheckedClient(dp.BusinessGlossaryServiceClient,
                         {"list_glossary_terms": [dp.GlossaryTerm(name="g/terms/pii", display_name="PII", description="d")]})
    from datetime import date
    terms = c.term_rows(date(2026, 12, 9), "x", glo.list_glossary_terms(
        request=dp.ListGlossaryTermsRequest(parent="projects/p/locations/global/glossaries/g")))
    assert terms[0]["term_id"] == "pii" and {n for n, _ in c.EXTRACT_SCHEMA[c.TERM_TABLE]} == set(terms[0])


def test_checks_read_the_catalog_not_the_frozen_register():
    """GOV-167 PR 3: dbt models read the classifications from the catalog extract. A model that read the
    frozen register would report stale classifications as if they were current."""
    from pathlib import Path
    models = Path(__file__).resolve().parents[1] / "dbt" / "models"
    readers = [p.name for p in models.rglob("*.sql") if "ref('column_classification_register')" in p.read_text()]
    assert not readers, f"models still reading the frozen register: {readers}"
