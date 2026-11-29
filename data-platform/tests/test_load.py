"""The loader creates every registered raw table, even one with no rows yet."""
import json

from ect_platform import load
from ect_platform.registry import TABLES


class NotFound(Exception):
    pass


class FakeClient:
    def __init__(self, existing=()):
        self.tables = set(existing)
        self.created = []
        self.loaded = []

    def get_table(self, table_id):
        if table_id not in self.tables:
            raise NotFound(table_id)
        return table_id

    def create_table(self, t):
        self.tables.add(t.table_id)
        self.created.append(t.table_id.split(".")[-1])
        return t

    def load_table_from_file(self, f, target, job_config):
        self.loaded.append(target)

        class Job:
            output_rows = 1

            def result(self):
                return None
        return Job()


class FakeTable:
    def __init__(self, table_id, schema):
        self.table_id = table_id


class FakeBigQuery:
    Table = FakeTable

    class SchemaField:
        def __init__(self, *a):
            pass

    class TimePartitioning:
        def __init__(self, **k):
            pass

    class TimePartitioningType:
        DAY = "DAY"

    class LoadJobConfig:
        def __init__(self, **k):
            pass

    class SourceFormat:
        NEWLINE_DELIMITED_JSON = "NEWLINE_DELIMITED_JSON"

    class WriteDisposition:
        WRITE_TRUNCATE = "WRITE_TRUNCATE"
        WRITE_APPEND = "WRITE_APPEND"


def test_load_day_creates_tables_with_no_rows(tmp_path, monkeypatch):
    import google.api_core.exceptions as gexc
    monkeypatch.setattr(gexc, "NotFound", NotFound)
    monkeypatch.setattr(load, "OUTPUT_DIR", tmp_path)
    day = tmp_path / "2026-11-29"
    day.mkdir()
    (day / "app_trips.jsonl").write_text("{}\n")
    (day / "manifest.json").write_text(json.dumps({"tables": {"app_trips": {"rows": 1}}}))
    client = FakeClient()
    from datetime import date
    load.load_day(client, FakeBigQuery, date(2026, 11, 29), dry_run=False)
    assert "hris_training_completions" in client.created
    assert set(client.created) == set(TABLES)
    assert len(client.loaded) == 1          # only the table with rows gets a load job


def test_dry_run_creates_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(load, "OUTPUT_DIR", tmp_path)
    day = tmp_path / "2026-11-29"
    day.mkdir()
    (day / "manifest.json").write_text(json.dumps({"tables": {"app_trips": {"rows": 1}}}))
    from datetime import date
    load.load_day(None, None, date(2026, 11, 29), dry_run=True)


def test_ensure_all_tables_leaves_existing_tables(monkeypatch):
    import google.api_core.exceptions as gexc
    monkeypatch.setattr(gexc, "NotFound", NotFound)
    from ect_platform.config import GCP_PROJECT, RAW_DATASET
    existing = {f"{GCP_PROJECT}.{RAW_DATASET}.{t}" for t in TABLES if t != "hris_training_completions"}
    client = FakeClient(existing)
    load.ensure_all_tables(client, FakeBigQuery)
    assert client.created == ["hris_training_completions"]
