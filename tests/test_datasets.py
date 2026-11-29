"""Datasets, visibility and migrations (M0)."""
import sqlite3

import pytest

from back import datasets, tools
from back.db import make_engine, query
from back.files import FileStore
from back.migrate import MIGRATIONS, migrate
from ingestion.load import load_all


@pytest.fixture
def engine(tmp_path, synth_dir):
    eng = make_engine(f"sqlite:///{tmp_path / 'd.db'}")
    migrate(eng)
    load_all(eng, synth_dir)
    return eng


def ctx(engine, tmp_path):
    return tools.ToolContext(engine=engine, files=FileStore(tmp_path / "f"))


# ---------- migrations ----------

def test_migrations_are_idempotent(tmp_path):
    eng = make_engine(f"sqlite:///{tmp_path / 'm.db'}")
    first = migrate(eng)
    assert first == sorted(first) and first[0] == 1
    assert migrate(eng) == []


def test_upgrade_keeps_existing_rows_in_dataset_1(tmp_path):
    """A database created before datasets existed (old schema.sql + data) upgrades without losing rows."""
    path = tmp_path / "legacy.db"
    con = sqlite3.connect(path)
    con.executescript((MIGRATIONS / "0001_initial.sql").read_text(encoding="utf-8"))
    con.execute("INSERT INTO assets VALUES ('A-001', 'Pump', 'North', 1, 'in service')")
    con.execute("INSERT INTO incidents VALUES (7, 'A-001', '2024-01-01', 'mechanical', 'x', 2.0)")
    con.commit()
    con.close()
    eng = make_engine(f"sqlite:///{path}")
    assert 2 in migrate(eng)
    assert query(eng, "SELECT dataset_id FROM incidents") == [{"dataset_id": 1}]
    assert datasets.get(eng, 1)["counts"] == {"assets": 1, "failure_modes": 0, "incidents": 1}


def test_migration_file_names_are_valid():
    for path in MIGRATIONS.glob("*"):
        assert path.suffix == ".sql", path.name


# ---------- loading ----------

def test_load_is_idempotent_and_scoped(engine, synth_dir):
    before = datasets.get(engine, 1)["counts"]
    load_all(engine, synth_dir)  # same dataset again: replaced, not duplicated
    assert datasets.get(engine, 1)["counts"] == before
    assert before["assets"] > 0 and before["incidents"] > 0 and before["failure_modes"] > 0


def test_asset_owned_by_another_dataset_is_refused(engine, synth_dir):
    with pytest.raises(datasets.DatasetError, match="autre dataset"):
        load_all(engine, synth_dir, dataset="Copie")
    assert [d["name"] for d in datasets.list_datasets(engine)] == ["Données initiales"]  # rolled back


def test_second_dataset_gets_its_own_ids(engine):
    with engine.begin() as conn:
        ds = datasets.get_or_create(conn, "Site Est")
        datasets.replace_rows(
            conn,
            ds,
            {
                "assets": [{"id": "E-001", "name": "Pump E", "site": "Est", "criticality": 2, "status": "in service"}],
                "incidents": [{"asset_id": "E-001", "date": "2025-02-01", "category": "mechanical", "description": "leak", "downtime_h": 3.5}],
            },
        )
    assert datasets.get(engine, ds)["counts"] == {"assets": 1, "failure_modes": 0, "incidents": 1}
    ids = [r["id"] for r in query(engine, "SELECT id FROM incidents")]
    assert len(ids) == len(set(ids))


# ---------- visibility ----------

def test_disabled_dataset_is_invisible_to_every_tool(engine, tmp_path):
    c = ctx(engine, tmp_path)
    assert "error" not in tools.execute(c, "get_asset_status", {"asset_id": "A-001"})
    assert tools.execute(c, "list_open_actions", {})["count"] > 0

    datasets.set_enabled(engine, 1, False)
    for name in tools.REGISTRY:
        args = {} if name == "list_open_actions" else {"asset_id": "A-001"}
        result = tools.execute(c, name, args)
        assert result.get("error") == "asset_not_found" or result.get("count") == 0, (name, result)

    datasets.set_enabled(engine, 1, True)
    assert "error" not in tools.execute(c, "get_asset_status", {"asset_id": "A-001"})


def test_tools_never_read_base_tables():
    source = (tools.__file__)
    text = open(source, encoding="utf-8").read()
    for table in datasets.TABLES:
        assert f"FROM {table}" not in text and f"JOIN {table}" not in text, table


def test_delete_removes_dataset_and_rows(engine):
    removed = datasets.delete(engine, 1)
    assert removed["assets"] > 0
    assert datasets.list_datasets(engine) == []
    assert query(engine, "SELECT COUNT(*) AS n FROM incidents") == [{"n": 0}]
    assert datasets.delete(engine, 1) is None


# ---------- API ----------

def test_api_list_toggle_delete(client):
    listed = client.get("/v1/datasets").json()["data"]
    assert [d["id"] for d in listed] == [1] and listed[0]["enabled"] is True and listed[0]["counts"]["assets"] > 0

    off = client.patch("/v1/datasets/1", json={"enabled": False})
    assert off.status_code == 200 and off.json()["enabled"] is False
    chat = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "Quel est le statut du moyen A-001 ?"}]})
    assert chat.status_code == 200  # the tool answers "not found" instead of reading hidden data

    assert client.patch("/v1/datasets/99", json={"enabled": True}).status_code == 404
    assert client.patch("/v1/datasets/1", json={"enabled": "maybe"}).status_code == 422

    gone = client.delete("/v1/datasets/1")
    assert gone.status_code == 200 and gone.json()["rows"]["assets"] > 0
    assert client.get("/v1/datasets").json()["data"] == []
    assert client.delete("/v1/datasets/1").status_code == 404


def test_api_changes_are_audited(client, tmp_path):
    client.patch("/v1/datasets/1", json={"enabled": False})
    client.delete("/v1/datasets/1")
    log = (tmp_path / "audit.jsonl").read_text()
    assert '"event": "dataset_visibility"' in log and '"event": "dataset_deleted"' in log
