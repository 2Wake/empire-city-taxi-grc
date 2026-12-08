"""Knowledge Catalog: the one-time import of column classifications and the glossary (GOV-167; STD-02 v1.0).

    uv run ect-catalog plan      # offline: what the import would write (no cloud access)
    uv run ect-catalog setup     # create the ect-governance aspect type and the ECT Business Glossary
    uv run ect-catalog probe     # one-column test: can ect-catalog write a column aspect?
    uv run ect-catalog import    # write all register rows; checks every table and column first
    uv run ect-catalog verify    # read every aspect back and compare with the register

STD-02 section 7 (council decision GV-D-003): after this import, Knowledge Catalog is the official copy of
column classifications and glossary terms. The repository register becomes a starting record, not a source.

Runs from GitHub Actions as `ect-catalog` (catalog.yml, started by hand), which has catalog roles only and
can't read table data. Locally, `plan` needs nothing; the other commands use your own gcloud sign-in.
Every command writes catalog-runs/<date>_<command>.md, saved as evidence on the records branch.

Rules that come from the council, not from this code:
  - Field list and allowed values: STD-02 section 6 (GV-D-004).
  - A value outside the allowed list is imported as `proposed`, with the original value kept in
    `rationale`, never silently corrected (GV-D-004, option a).
  - No field is marked required in the aspect type. A missing value must show up as a finding in the daily
    checks (STD-02 8.2), not make the import fail and hide the row.
"""
import argparse
import csv
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .config import GCP_PROJECT, ROOT
from .sim import NY

REPO_ROOT = ROOT.parent
REGISTER = ROOT / "dbt" / "seeds" / "governance" / "column_classification_register.csv"
GLOSSARY_CSV = REPO_ROOT / "01-governance-program" / "governance" / "business-glossary.csv"
RUNS_DIR = ROOT / "catalog-runs"

ASPECT_TYPE_ID = "ect-governance"
ASPECT_LOCATION = "global"          # a global aspect type can be attached to entries in any location
ENTRY_LOCATION = "us"               # the BigQuery datasets are in the US multi-region
GLOSSARY_ID = "ect-business-glossary"
GLOSSARY_LOCATION = "global"
ASPECT_KEY = f"{GCP_PROJECT}.{ASPECT_LOCATION}.{ASPECT_TYPE_ID}"
PROBE = ("marts", "dim_campaigns", "campaign_id")   # an Internal column; the import writes the same values

# STD-02 section 6, column level (GV-D-004). Order sets the field index, which can never change once created.
TIERS = ["Secret", "Confidential", "Sensitive", "Internal", "Public"]
TREATMENTS = ["source", "passthrough", "derived", "inherited", "masked", "aggregated", "generalized", "seed"]
STATUSES = ["proposed", "approved"]
FIELDS = [
    ("classification", "enum", TIERS, "Classification tier (STD-03)"),
    ("data_category", "string", None, "Kind of data. Free text until the closed list is approved (action A6)"),
    ("treatment", "enum", TREATMENTS, "How the column got its value"),
    ("data_owner", "string", None, "Role slug of the data owner"),
    ("data_steward", "string", None, "Role slug of the data steward"),
    ("status", "enum", STATUSES, "proposed or approved"),
    ("proposed_by", "string", None, "Role slug"),
    ("approved_by", "string", None, "Role slug; filled when approved"),
    ("approved_on", "string", None, "Date approved, YYYY-MM-DD"),
    ("rationale", "string", None, "Why this classification"),
    ("change_ref", "string", None, "Jira key of the approval; needed for Secret or Confidential changes"),
]
FIELD_NAMES = [f[0] for f in FIELDS]


# --- What gets written (pure functions, tested offline) ---------------------------------------------------

def read_register(path: Path = REGISTER) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def aspect_values(row: dict) -> tuple[dict, list[str]]:
    """The aspect data for one register row, and any notes about values outside the allowed lists.

    Never corrects a value: a value that isn't allowed is left out of its field, kept in `rationale`,
    and the row becomes `proposed` (GV-D-004, option a)."""
    data, notes = {}, []
    for name in FIELD_NAMES:
        value = (row.get(name) or "").strip()
        if value:
            data[name] = value
    for name, _, allowed, _ in FIELDS:
        if allowed and name in data and data[name] not in allowed:
            notes.append(f"{name} '{data.pop(name)}' isn't an allowed value")
    if notes:
        data["status"] = "proposed"
        data.pop("approved_by", None)
        data.pop("approved_on", None)
        kept = "; ".join(notes)
        data["rationale"] = f"Imported as proposed (GV-D-004): {kept}. Original rationale: {row.get('rationale', '')}"
    return data, notes


def plan(rows: list[dict]) -> dict:
    """Group register rows by table: {(layer, table): {column: aspect data}}, plus the notes."""
    tables, notes = defaultdict(dict), []
    for r in rows:
        data, n = aspect_values(r)
        tables[(r["layer"], r["table_name"])][r["column_name"]] = data
        notes += [f"{r['layer']}.{r['table_name']}.{r['column_name']}: {x}" for x in n]
    return {"tables": dict(tables), "notes": notes}


def entry_name(layer: str, table: str) -> str:
    return (f"projects/{GCP_PROJECT}/locations/{ENTRY_LOCATION}/entryGroups/@bigquery/entries/"
            f"bigquery.googleapis.com/projects/{GCP_PROJECT}/datasets/{layer}/tables/{table}")


def aspect_key(column: str) -> str:
    return f"{ASPECT_KEY}@Schema.{column}"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def read_glossary(path: Path = GLOSSARY_CSV) -> list[dict]:
    """The 19 agreed terms. The glossary API has no synonym or related-term fields, so they go in the
    description as text (links between terms and columns come later)."""
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    terms = []
    for r in rows:
        text = r["description"].strip()
        if r.get("synonyms"):
            text += f"\n\nAlso called: {r['synonyms'].replace(';', ', ')}."
        if r.get("relatedTerms"):
            text += f"\nRelated terms: {r['relatedTerms'].replace(';', ', ')}."
        terms.append({"id": slug(r["name"]), "display_name": r["displayName"].strip(), "description": text})
    return terms


# --- Cloud calls (each command reports what happened; nothing is retried silently) --------------------------

def _clients():
    from google.cloud import dataplex_v1
    return dataplex_v1, dataplex_v1.CatalogServiceClient(), dataplex_v1.BusinessGlossaryServiceClient()


def _struct(data: dict):
    from google.protobuf import struct_pb2
    s = struct_pb2.Struct()
    s.update(data)
    return s


def aspect_type_resource(dp):
    T = dp.AspectType.MetadataTemplate
    fields = []
    for i, (name, kind, allowed, desc) in enumerate(FIELDS, start=1):
        f = T(index=i, name=name, type_=kind, annotations=T.Annotations(description=desc))
        if allowed:
            f.enum_values = [T.EnumValue(index=j, name=v) for j, v in enumerate(allowed, start=1)]
        fields.append(f)
    return dp.AspectType(
        display_name="ECT governance",
        description="Column classification, owner and steward (STD-02 section 6; council decision GV-D-004).",
        metadata_template=T(name="ect_governance", type_="record", record_fields=fields))


def setup(log) -> bool:
    from google.api_core import exceptions as gx
    dp, cat, glo = _clients()
    ok = True
    parent = f"projects/{GCP_PROJECT}/locations/{ASPECT_LOCATION}"
    name = f"{parent}/aspectTypes/{ASPECT_TYPE_ID}"
    try:
        cat.get_aspect_type(name=name)
        log(f"- Aspect type `{ASPECT_TYPE_ID}`: already exists, left as it is.")
    except gx.NotFound:
        try:
            cat.create_aspect_type(parent=parent, aspect_type_id=ASPECT_TYPE_ID,
                                   aspect_type=aspect_type_resource(dp)).result(timeout=300)
            log(f"- Aspect type `{ASPECT_TYPE_ID}`: **created** with {len(FIELDS)} fields.")
        except gx.GoogleAPICallError as e:
            ok = False
            log(f"- Aspect type `{ASPECT_TYPE_ID}`: **failed**: {e.message}")

    gparent = f"projects/{GCP_PROJECT}/locations/{GLOSSARY_LOCATION}"
    gname = f"{gparent}/glossaries/{GLOSSARY_ID}"
    try:
        glo.get_glossary(name=gname)
        log(f"- Glossary `{GLOSSARY_ID}`: already exists.")
    except gx.NotFound:
        try:
            glo.create_glossary(parent=gparent, glossary_id=GLOSSARY_ID, glossary=dp.Glossary(
                display_name="ECT Business Glossary",
                description="Agreed business terms (STD-02 section 6). Changes follow STD-02 section 7.")
            ).result(timeout=300)
            log(f"- Glossary `{GLOSSARY_ID}`: **created**.")
        except gx.GoogleAPICallError as e:
            log(f"- Glossary `{GLOSSARY_ID}`: **failed**: {e.message}")
            return False
    made = kept = 0
    for t in read_glossary():
        tname = f"{gname}/terms/{t['id']}"
        try:
            glo.get_glossary_term(name=tname)
            kept += 1
        except gx.NotFound:
            try:
                glo.create_glossary_term(parent=gname, term_id=t["id"], term=dp.GlossaryTerm(
                    display_name=t["display_name"], description=t["description"], parent=gname))
                made += 1
            except gx.GoogleAPICallError as e:
                ok = False
                log(f"- Term `{t['id']}`: **failed**: {e.message}")
    log(f"- Glossary terms: {made} created, {kept} already there.")
    return ok


def _write_table(dp, cat, layer, table, columns: dict) -> None:
    """One request per table, touching only the ect-governance aspects of the listed columns."""
    entry = dp.Entry(name=entry_name(layer, table),
                     aspects={aspect_key(c): dp.Aspect(aspect_type=ASPECT_KEY, data=_struct(d))
                              for c, d in columns.items()})
    # aspect_keys only exists on the request object, not as a direct argument (first probe, 2026-12-08).
    cat.update_entry(request=dp.UpdateEntryRequest(
        entry=entry, update_mask={"paths": ["aspects"]}, aspect_keys=[aspect_key(c) for c in columns]))


def _schema_columns(dp, cat, layer, table) -> set[str] | None:
    """Top-level column names of a BigQuery table, from its catalog entry; None if there's no entry."""
    from google.api_core import exceptions as gx
    try:
        e = cat.lookup_entry(request=dp.LookupEntryRequest(
            name=f"projects/{GCP_PROJECT}/locations/{ENTRY_LOCATION}", entry=entry_name(layer, table),
            view=dp.EntryView.ALL))
    except gx.NotFound:
        return None
    for key, aspect in e.aspects.items():
        if key.endswith(".schema"):
            return {f["name"] for f in aspect.data.get("fields", [])}
    return set()


def probe(log) -> bool:
    from google.api_core import exceptions as gx
    dp, cat, _ = _clients()
    layer, table, column = PROBE
    rows = [r for r in read_register() if (r["layer"], r["table_name"], r["column_name"]) == PROBE]
    data = plan(rows)["tables"][(layer, table)]
    log(f"Test column: `{layer}.{table}.{column}` (written with its own register values).")
    try:
        _write_table(dp, cat, layer, table, data)
        log("- **Write with catalog permissions only (update_entry): worked.** No BigQuery permission is needed.")
    except gx.GoogleAPICallError as e:
        log(f"- Write with catalog permissions only (update_entry): **refused**: {e.message}")
        log("- Nothing else was tried. Any wider access is the owner's decision (GOV-167 blocker 3).")
        return False
    back = _read_aspects(dp, cat, layer, table).get(column)
    log(f"- Read back: {'matches the register' if back == data[column] else f'**differs**: {back}'}.")
    return back == data[column]


def _read_aspects(dp, cat, layer, table) -> dict:
    e = cat.lookup_entry(request=dp.LookupEntryRequest(
        name=f"projects/{GCP_PROJECT}/locations/{ENTRY_LOCATION}", entry=entry_name(layer, table),
        view=dp.EntryView.CUSTOM, aspect_types=[f"projects/{GCP_PROJECT}/locations/{ASPECT_LOCATION}/aspectTypes/{ASPECT_TYPE_ID}"]))
    out = {}
    for key, aspect in e.aspects.items():
        if "@Schema." in key and ASPECT_TYPE_ID in key:
            out[key.split("@Schema.", 1)[1]] = {k: v for k, v in dict(aspect.data).items()}
    return out


def run_import(log) -> bool:
    """All or nothing at the check stage: every table and column must exist before anything is written."""
    dp, cat, _ = _clients()
    p = plan(read_register())
    problems = []
    for (layer, table), cols in sorted(p["tables"].items()):
        have = _schema_columns(dp, cat, layer, table)
        if have is None:
            problems.append(f"{layer}.{table}: no catalog entry (table missing?)")
        else:
            problems += [f"{layer}.{table}.{c}: column not in the table" for c in cols if c not in have]
    if problems:
        log(f"**Stopped before writing anything:** {len(problems)} register rows don't match BigQuery.")
        log("".join(f"\n- {x}" for x in problems[:50]))
        return False
    written = 0
    for (layer, table), cols in sorted(p["tables"].items()):
        _write_table(dp, cat, layer, table, cols)
        written += len(cols)
    log(f"- **Written:** {written} column aspects on {len(p['tables'])} tables.")
    _notes(p, log)
    return True


def verify(log) -> bool:
    dp, cat, _ = _clients()
    p = plan(read_register())
    missing, differ, total = [], [], 0
    for (layer, table), cols in sorted(p["tables"].items()):
        have = _read_aspects(dp, cat, layer, table)
        for c, want in cols.items():
            total += 1
            if c not in have:
                missing.append(f"{layer}.{table}.{c}")
            elif have[c] != want:
                differ.append(f"{layer}.{table}.{c}")
    log(f"- Register rows: {total}. In the catalog and matching: {total - len(missing) - len(differ)}.")
    log(f"- Missing: {len(missing)}. Different: {len(differ)}.")
    for x in (missing + differ)[:30]:
        log(f"  - {x}")
    return not missing and not differ


def _notes(p, log):
    if p["notes"]:
        log(f"- **Imported as proposed** (values outside the allowed lists, GV-D-004): {len(p['notes'])}")
        for n in p["notes"]:
            log(f"  - {n}")


def show_plan(log) -> bool:
    p = plan(read_register())
    rows = sum(len(c) for c in p["tables"].values())
    status = defaultdict(int)
    for cols in p["tables"].values():
        for d in cols.values():
            status[d.get("status", "(none)")] += 1
    log(f"- Register rows: {rows}, on {len(p['tables'])} tables.")
    log(f"- Status after import: " + ", ".join(f"{k} {v}" for k, v in sorted(status.items())))
    _notes(p, log)
    log(f"- Glossary terms: {len(read_glossary())}")
    return True


COMMANDS = {"plan": show_plan, "setup": setup, "probe": probe, "import": run_import, "verify": verify}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=list(COMMANDS))
    args = ap.parse_args(argv)
    lines = []

    def log(text=""):
        print(text)
        lines.append(text)

    now = datetime.now(NY)
    log(f"# Catalog {args.command}: {now:%Y-%m-%d %H:%M} New York\n")
    try:
        ok = COMMANDS[args.command](log)
    except Exception as e:  # a crash is still evidence: record it, then fail the run
        log(f"- **Stopped by an error:** {type(e).__name__}: {e}")
        ok = False
    log(f"\n**Result: {'OK' if ok else 'NOT OK'}**")
    if args.command != "plan":
        RUNS_DIR.mkdir(exist_ok=True)
        (RUNS_DIR / f"{now:%Y-%m-%d_%H%M}_{args.command}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
