"""Ingestion pipelines (M1): targets, uploads, graph validation, versions, worker, API."""
import io
import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import text

from back import pipelines, targets, uploads, worker
from back.config import Settings
from back.db import make_engine, query
from back.migrate import migrate
from back.uploads import UploadError, UploadStore
from mock_llm.server import sync_transport

INCIDENT_TEXT = (
    "Rapport mensuel.\n\n"
    "Le 02/03/2025, fuite au joint de la pompe A-001, arrêt de 3,5 h.\n\n"
    "Capteur défaillant sur A-002 le 2025-04-14, 1 h d'arrêt.\n\n"
    "Bruit anormal sur A-004, date inconnue."
)


# ---------- helpers ----------

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'p.db'}")
    monkeypatch.setenv("UPLOADS_DIR", str(tmp_path / "uploads"))
    settings = Settings()
    engine = make_engine(settings.database_url)
    migrate(engine)
    return settings, engine, UploadStore(engine, settings.uploads_dir)


def chain(*steps):
    """Linear graph from (type, config) pairs; the first is the source."""
    nodes = [{"id": f"n{i}", "type": t, "config": c} for i, (t, c) in enumerate(steps)]
    edges = [{"from": f"n{i}", "to": f"n{i + 1}"} for i in range(len(steps) - 1)]
    return {"nodes": nodes, "edges": edges}


def run_file(env, graph, data, filename, transport=None):
    settings, engine, store = env
    p = pipelines.create(engine, f"p-{filename}-{len(pipelines.list_pipelines(engine))}", graph)
    up = store.save(data, filename)
    run, _ = pipelines.enqueue(engine, p["id"], up["id"])
    worker.run_once(engine, settings, "test-worker", sync_transport=transport or sync_transport())
    return pipelines.get_run(engine, run["id"])


def staged(engine, run_id):
    rows = query(engine, "SELECT data, errors, provenance FROM staging_rows WHERE run_id = :r ORDER BY row_index", r=run_id)
    return [{"data": json.loads(r["data"]), "errors": json.loads(r["errors"]), "provenance": json.loads(r["provenance"])} for r in rows]


def xlsx_bytes(rows):
    from openpyxl import Workbook

    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def docx_bytes(paragraphs):
    from docx import Document

    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def pdf_bytes(lines):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig = plt.figure(figsize=(8, 4))
    for i, line in enumerate(lines):
        fig.text(0.05, 0.9 - i * 0.12, line, fontsize=11)
    buf = io.BytesIO()
    fig.savefig(buf, format="pdf")
    plt.close(fig)
    return buf.getvalue()


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

# ---------- targets ----------

@pytest.mark.parametrize(
    "raw, iso",
    [("2025-03-02", "2025-03-02"), ("02/03/2025", "2025-03-02"), ("2.3.2025", "2025-03-02"), ("2 mars 2025", "2025-03-02"),
     ("1er août 2024", "2024-08-01"), ("31/02/2025", None), ("mars 2025", None), ("hier", None)],
)
def test_dates_are_normalised_never_guessed(raw, iso):
    assert targets.parse_date(raw) == iso


def test_validate_normalises_and_reports():
    clean, errors = targets.validate("incidents", {"asset_id": " A-001 ", "date": "02/03/2025", "description": "fuite", "downtime_h": "3,5 h", "extra": "x"})
    assert clean == {"asset_id": "A-001", "date": "2025-03-02", "category": None, "description": "fuite", "downtime_h": 3.5} and errors == []
    clean, errors = targets.validate("incidents", {"asset_id": "A 001!", "date": "bientôt", "downtime_h": -2})
    assert clean["date"] is None
    assert len(errors) == 4  # asset format, date, description missing, negative downtime


def test_failure_mode_rpn_and_ranges():
    clean, errors = targets.validate("failure_modes", {"asset_id": "A-001", "mode": "fuite", "severity": "8", "occurrence": 2, "detection": 3})
    assert clean["rpn"] == 48 and errors == []
    _, errors = targets.validate("failure_modes", {"asset_id": "A-001", "mode": "x", "severity": 11, "occurrence": 2.5})
    assert any("hors limites" in e for e in errors) and any("entier" in e for e in errors)


def test_json_schema_constrains_dates_and_required():
    schema = targets.json_schema("incidents")["properties"]["rows"]["items"]
    assert schema["properties"]["date"]["pattern"] == targets.ISO_DATE
    assert set(schema["required"]) == {"asset_id", "date", "description"}


# ---------- uploads ----------

def test_kind_is_detected_from_content():
    assert uploads.detect_kind(b"%PDF-1.7 ...", "x.bin") == "pdf"
    assert uploads.detect_kind(PNG, "photo") == "png"
    assert uploads.detect_kind(xlsx_bytes([["a"]]), "x.zip") == "xlsx"
    assert uploads.detect_kind(docx_bytes(["a"]), "x") == "docx"
    assert uploads.detect_kind(b"a;b\n1;2", "x.csv") == "csv"
    for data, name in [(b"MZ\x90\x00", "x.exe"), (b"a\x00b", "x.txt"), (b"PK\x03\x04garbage", "x.xlsx")]:
        with pytest.raises(UploadError):
            uploads.detect_kind(data, name)


def test_zip_bomb_is_refused(monkeypatch):
    monkeypatch.setattr(uploads, "MAX_UNZIPPED", 1000)
    with pytest.raises(UploadError, match="volumineuse"):
        uploads.detect_kind(xlsx_bytes([["x" * 2000]]), "big.xlsx")


def test_upload_is_stored_once_by_content(env):
    _, _, store = env
    first = store.save(b"a,b\n1,2\n", "../../etc/x.csv")
    again = store.save(b"a,b\n1,2\n", "other.csv")
    assert first["id"] == again["id"] and again["existing"] and first["filename"] == "x.csv"
    assert store.read(first["id"]) == b"a,b\n1,2\n"
    with pytest.raises(UploadError):
        store.path("../secret")


# ---------- graph validation and versions ----------

@pytest.mark.parametrize(
    "graph, message",
    [
        ({"nodes": [{"id": "a", "type": "map_columns"}], "edges": []}, "exactement un nœud Fichier"),
        ({"nodes": [{"id": "a", "type": "nope"}], "edges": []}, "type inconnu"),
        (chain(("file_source", {}), ("llm_extract", {"chunk_chars": 10})), "chunk_chars"),
        (chain(("file_source", {}), ("map_columns", {"unknown": 1})), "Extra inputs"),
        (chain(("file_source", {}), ("llm_extract", {}), ("vlm_extract", {})), "attend image"),
        (chain(("file_source", {}), ("llm_extract", {"target": "assets"}), ("to_staging", {"target": "incidents"})), "extrait pour assets"),
        ({"nodes": [{"id": "s", "type": "file_source"}, {"id": "a", "type": "map_columns"}, {"id": "b", "type": "map_columns"}],
          "edges": [{"from": "s", "to": "a"}, {"from": "a", "to": "b"}, {"from": "b", "to": "a"}]}, "entrée"),
        ({"nodes": [{"id": "s", "type": "file_source"}], "edges": [{"from": "s", "to": "zz"}]}, "inconnu"),
    ],
)
def test_invalid_graphs_are_refused(graph, message):
    with pytest.raises(pipelines.GraphError) as exc:
        pipelines.validate_graph(graph)
    assert message in str(exc.value)


def test_versions_are_immutable(env):
    _, engine, _ = env
    g1 = chain(("file_source", {}), ("to_staging", {}))
    p = pipelines.create(engine, "Incidents", g1)
    assert p["version"] == 1 and p["graph"]["nodes"][0]["config"] == {"sheet": None, "fill_down_columns": []}  # defaults filled
    assert pipelines.save_version(engine, p["id"], g1)["version"] == 1  # unchanged: no new version
    g2 = chain(("file_source", {"sheet": "Feuil2"}), ("to_staging", {}))
    assert pipelines.save_version(engine, p["id"], g2)["version"] == 2
    assert pipelines.get(engine, p["id"], 1)["graph"]["nodes"][0]["config"]["sheet"] is None
    with pytest.raises(pipelines.Conflict):
        pipelines.create(engine, "Incidents", g1)


def test_same_file_same_version_is_not_run_twice(env):
    _, engine, store = env
    p = pipelines.create(engine, "x", chain(("file_source", {}), ("to_staging", {})))
    up = store.save(b"asset_id\nA-001\n", "a.csv")
    first, reused1 = pipelines.enqueue(engine, p["id"], up["id"])
    second, reused2 = pipelines.enqueue(engine, p["id"], up["id"])
    third, reused3 = pipelines.enqueue(engine, p["id"], up["id"], force=True)
    assert (reused1, reused2, reused3) == (False, True, False)
    assert first["id"] == second["id"] != third["id"]


# ---------- worker: end to end ----------

def test_csv_mapping_to_staging_with_provenance(env):
    graph = chain(
        ("file_source", {}),
        ("map_columns", {"mapping": {"asset_id": "Moyen", "date": "Date", "description": "Libellé", "downtime_h": "Arrêt (h)"}, "constants": {"category": "mechanical"}}),
        ("to_staging", {"target": "incidents"}),
    )
    data = "Moyen;Date;Libellé;Arrêt (h)\nA-001;02/03/2025;Fuite;3,5\nA-002;;Capteur;1\n".encode("cp1252")
    run = run_file(env, graph, data, "export.csv")
    assert run["status"] == "succeeded" and run["staging"] == {"pending": 2}
    rows = staged(env[1], run["id"])
    assert rows[0]["data"] == {"asset_id": "A-001", "date": "2025-03-02", "category": "mechanical", "description": "Fuite", "downtime_h": 3.5}
    assert rows[0]["errors"] == [] and rows[1]["errors"] == ["date : obligatoire"]
    prov = rows[0]["provenance"]
    assert prov["filename"] == "export.csv" and prov["pipeline_version"] == 1 and prov["run_id"] == run["id"] and prov["node"] == "n2"
    by_node = {n["node_id"]: n for n in run["nodes"]}
    assert by_node["n0"]["preview"]["count"] == 2 and by_node["n0"]["preview"]["columns"] == ["Arrêt (h)", "Date", "Libellé", "Moyen"]


def test_text_extraction_with_model(env):
    graph = chain(("file_source", {}), ("llm_extract", {"target": "incidents", "chunk_chars": 500}), ("to_staging", {"target": "incidents"}))
    run = run_file(env, graph, INCIDENT_TEXT.encode(), "rapport.txt")
    assert run["status"] == "succeeded"
    rows = staged(env[1], run["id"])
    assert [r["data"]["asset_id"] for r in rows] == ["A-001", "A-002", "A-004"]
    assert rows[0]["data"]["date"] == "2025-03-02" and rows[0]["data"]["downtime_h"] == 3.5
    assert rows[2]["errors"] == ["date : obligatoire"]  # not invented: flagged for the reviewer
    assert rows[0]["provenance"]["model"] == Settings().extract_model and "instructions_sha256" in rows[0]["provenance"]


@pytest.mark.parametrize("maker, filename", [(docx_bytes, "rapport.docx"), (pdf_bytes, "rapport.pdf")])
def test_word_and_pdf_are_read(env, maker, filename):
    lines = ["Le 02/03/2025, fuite sur A-001, arrêt de 3,5 h.", "Le 2025-04-14, capteur A-002, 1 h."]
    graph = chain(("file_source", {}), ("llm_extract", {}), ("to_staging", {}))
    run = run_file(env, graph, maker(lines), filename)
    assert run["status"] == "succeeded", run["error"]
    assert [r["data"]["asset_id"] for r in staged(env[1], run["id"])] == ["A-001", "A-002"]


def test_scanned_pdf_gives_a_clear_error(env):
    graph = chain(("file_source", {}), ("llm_extract", {}), ("to_staging", {}))
    run = run_file(env, graph, pdf_bytes([]), "scan.pdf")
    assert run["status"] == "failed" and "scanné" in run["error"] and run["attempts"] == 1  # permanent: no retry


def test_image_extraction_with_vision_model(env):
    graph = chain(("file_source", {}), ("vlm_extract", {"target": "incidents"}), ("to_staging", {"target": "incidents"}))
    run = run_file(env, graph, PNG, "fiche.png")
    assert run["status"] == "succeeded"
    assert staged(env[1], run["id"])[0]["data"]["asset_id"] == "A-003"


def test_excel_merged_cells_fill_down(env):
    data = xlsx_bytes([["Moyen", "Mode", "G"], ["A-001", "Fuite", 5], [None, "Usure", 3], ["A-002", "Bruit", 2]])
    graph = chain(
        ("file_source", {"fill_down_columns": ["Moyen"]}),
        ("map_columns", {"mapping": {"asset_id": "Moyen", "mode": "Mode", "severity": "G"}}),
        ("to_staging", {"target": "failure_modes"}),
    )
    run = run_file(env, graph, data, "amdec.xlsx")
    assert [r["data"]["asset_id"] for r in staged(env[1], run["id"])] == ["A-001", "A-001", "A-002"]


def test_permanent_error_stops_run_and_skips_downstream(env):
    graph = chain(("file_source", {}), ("map_columns", {"mapping": {"asset_id": "Absente"}}), ("to_staging", {}))
    run = run_file(env, graph, b"Moyen\nA-001\n", "x.csv")
    status = {n["node_id"]: n["status"] for n in run["nodes"]}
    assert run["status"] == "failed" and run["attempts"] == 1
    assert status == {"n0": "ok", "n1": "error", "n2": "skipped"}
    assert "Absente" in run["error"] and "Moyen" in run["error"]


def test_model_outage_is_retried_then_fails(env):
    settings, engine, _ = env
    down = httpx.MockTransport(lambda request: httpx.Response(503, text="overloaded"))
    graph = chain(("file_source", {}), ("llm_extract", {}), ("to_staging", {}))
    run = run_file(env, graph, INCIDENT_TEXT.encode(), "r.txt", transport=down)
    assert run["status"] == "queued" and run["attempts"] == 1 and "nouvelle tentative" in run["error"]
    assert run["not_before"] > worker._ts()  # back-off: not retried at once...
    assert worker.run_once(engine, settings, "w", sync_transport=down) is None
    for _ in range(2):
        with engine.begin() as conn:  # ...only once the delay has passed
            conn.execute(text("UPDATE runs SET not_before = :t WHERE id = :id"), {"t": worker._ts(worker._now() - timedelta(seconds=1)), "id": run["id"]})
        assert worker.run_once(engine, settings, "w", sync_transport=down) == run["id"]
    run = pipelines.get_run(engine, run["id"])
    assert run["status"] == "failed" and run["attempts"] == worker.MAX_ATTEMPTS
    assert worker.run_once(engine, settings, "w", sync_transport=down) is None  # nothing left to do


def test_retry_after_success_does_not_duplicate_staging(env):
    settings, engine, _ = env
    graph = chain(("file_source", {}), ("llm_extract", {}), ("to_staging", {}))
    run = run_file(env, graph, INCIDENT_TEXT.encode(), "r.txt")
    with engine.begin() as conn:
        conn.execute(text("UPDATE runs SET status = 'queued' WHERE id = :id"), {"id": run["id"]})
    worker.run_once(engine, settings, "w", sync_transport=sync_transport())
    assert pipelines.get_run(engine, run["id"])["staging"] == {"pending": 3}


def test_lost_worker_run_is_requeued(env):
    settings, engine, store = env
    p = pipelines.create(engine, "x", chain(("file_source", {}), ("to_staging", {})))
    run, _ = pipelines.enqueue(engine, p["id"], store.save(b"a\n1\n", "a.csv")["id"])
    assert worker.claim(engine, "dead-worker") == run["id"]
    assert worker.claim(engine, "other") is None  # already taken
    assert worker.recover_stale(engine) == 0  # heartbeat is fresh
    later = worker._now() + worker.STALE_AFTER + timedelta(minutes=1)
    assert worker.recover_stale(engine, now=later) == 1
    assert pipelines.get_run(engine, run["id"])["status"] == "queued"


# ---------- API ----------

def test_api_end_to_end(make_client, monkeypatch):
    monkeypatch.setenv("MAX_UPLOAD_MB", "1")
    with make_client() as c:
        types = {t["type"]: t for t in c.get("/v1/node-types").json()["data"]}
        assert {"file_source", "map_columns", "llm_extract", "vlm_extract", "to_staging"} <= set(types)
        assert "target" in types["llm_extract"]["config_schema"]["properties"]

        up = c.post("/v1/uploads", params={"filename": "rapport.txt"}, content=INCIDENT_TEXT.encode())
        assert up.status_code == 200 and up.json()["kind"] == "text"
        assert c.post("/v1/uploads", params={"filename": "x.exe"}, content=b"MZ\x90").status_code == 415
        assert c.post("/v1/uploads", params={"filename": "big.txt"}, content=b"a" * (1024 * 1024 + 1)).status_code == 413

        graph = chain(("file_source", {}), ("llm_extract", {}), ("to_staging", {}))
        created = c.post("/v1/pipelines", json={"name": "Rapports", "graph": graph})
        assert created.status_code == 201 and created.json()["version"] == 1
        assert c.post("/v1/pipelines", json={"name": "Rapports", "graph": graph}).status_code == 409
        bad = c.post("/v1/pipelines", json={"name": "Bad", "graph": {"nodes": [], "edges": []}})
        assert bad.status_code == 422 and bad.json()["detail"]["errors"]
        pid = created.json()["id"]

        run = c.post(f"/v1/pipelines/{pid}/runs", json={"upload_id": up.json()["id"]})
        assert run.status_code == 202 and run.json()["status"] == "queued" and run.json()["reused"] is False
        assert c.post(f"/v1/pipelines/{pid}/runs", json={"upload_id": up.json()["id"]}).json()["reused"] is True
        assert c.post(f"/v1/pipelines/{pid}/runs", json={"upload_id": "0" * 64}).status_code == 404

        settings = Settings()
        worker.run_once(make_engine(settings.database_url), settings, "w", sync_transport=sync_transport())
        done = c.get(f"/v1/runs/{run.json()['id']}").json()
        assert done["status"] == "succeeded" and done["staging"] == {"pending": 3}
        assert [n["status"] for n in done["nodes"]] == ["ok", "ok", "ok"]
        assert c.get("/v1/runs", params={"pipeline_id": pid}).json()["data"][0]["id"] == done["id"]
        assert c.get("/v1/runs/999").status_code == 404

        v2 = c.put(f"/v1/pipelines/{pid}", json={"graph": chain(("file_source", {}), ("llm_extract", {"instructions": "x"}), ("to_staging", {}))})
        assert v2.json()["version"] == 2
        assert c.get(f"/v1/pipelines/{pid}", params={"version": 1}).json()["version"] == 1
