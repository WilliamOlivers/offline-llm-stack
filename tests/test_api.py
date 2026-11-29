import json
import re

import yaml
from pathlib import Path


def ask(client, text, **kwargs):
    return client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": text}], **kwargs})


def test_health_and_models(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/v1/models").json()["data"][0]["id"] == "local-model"


def test_chat_calls_status_tool(client):
    response = ask(client, "Quel est le statut du moyen A-001 ?")
    assert response.status_code == 200
    body = response.json()
    assert body["x_sources"] == [{"tool": "get_asset_status", "arguments": {"asset_id": "A-001"}}]
    assert "A-001" in body["choices"][0]["message"]["content"]


def test_unknown_asset_is_reported_not_invented(client):
    content = ask(client, "statut du moyen Z-999").json()["choices"][0]["message"]["content"]
    assert "asset_not_found" in content


def test_question_without_matching_tool(client):
    content = ask(client, "Raconte une blague").json()["choices"][0]["message"]["content"]
    assert "non trouvé" in content


def test_stream_has_progress_events_sources_and_done(client):
    response = ask(client, "Historique des incidents de A-003 depuis 2024", stream=True)
    assert response.headers["content-type"].startswith("text/event-stream")
    lines = [l[5:].strip() for l in response.text.splitlines() if l.startswith("data:")]
    assert lines[-1] == "[DONE]"
    chunks = [json.loads(l) for l in lines[:-1]]
    assert any(c.get("x_event", {}).get("name") == "get_incident_history" for c in chunks)
    text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
    assert "get_incident_history" in text
    assert chunks[-1]["x_sources"][0]["arguments"]["since_year"] == 2024


def _download(client, content):
    match = re.search(r"\(/files/([0-9a-f]{32})\)", content)
    assert match, content
    return client.get(f"/files/{match.group(1)}")


def test_export_xlsx(client):
    content = ask(client, "Exporte l'historique de A-004 en Excel").json()["choices"][0]["message"]["content"]
    file = _download(client, content)
    assert file.status_code == 200
    assert file.content[:2] == b"PK"
    assert "history_A-004.xlsx" in file.headers["content-disposition"]


def test_export_docx(client):
    content = ask(client, "Génère la fiche santé de A-005").json()["choices"][0]["message"]["content"]
    file = _download(client, content)
    assert file.content[:2] == b"PK" and file.headers["content-disposition"].count(".docx") == 1


def test_chart_png(client):
    content = ask(client, "Trace les heures d'arrêt de A-006").json()["choices"][0]["message"]["content"]
    assert "![" in content
    assert _download(client, content).content[:4] == b"\x89PNG"


def test_file_ids_cannot_traverse(client):
    assert client.get("/files/..%2F..%2Fetc%2Fpasswd").status_code == 404
    assert client.get("/files/" + "0" * 32).status_code == 404


def test_asset_endpoint(client):
    assert client.get("/assets/A-001").json()["asset"]["id"] == "A-001"
    assert client.get("/assets/Z-999").status_code == 404


def test_audit_log_records_tools_not_messages(client, tmp_path):
    ask(client, "statut A-002 confidentiel-xyz")
    log = (tmp_path / "audit.jsonl").read_text()
    assert "get_asset_status" in log and "confidentiel-xyz" not in log


def test_requires_user_message(client):
    response = client.post("/v1/chat/completions", json={"messages": [{"role": "system", "content": "x"}]})
    assert response.status_code == 400


def test_contract_matches_implementation(client):
    contract = yaml.safe_load((Path(__file__).parent.parent / "contract" / "openapi.yaml").read_text())
    methods = {"get", "post", "put", "patch", "delete"}  # ignore path-level keys such as "parameters"
    expected = {(p, m) for p, item in contract["paths"].items() for m in item if m in methods}
    actual = {(p, m) for p, item in client.app.openapi()["paths"].items() for m in item if m in methods}
    assert expected == actual


def test_front_files_are_revalidated(make_client, monkeypatch):
    monkeypatch.setenv("FRONT_DIR", str(Path(__file__).parent.parent / "front"))
    with make_client() as c:
        response = c.get("/style.css")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-cache"


def test_presets_listed_and_selectable(make_client, tmp_path, monkeypatch):
    (tmp_path / "presets").mkdir()
    (tmp_path / "presets" / "quick.env").write_text(
        'PRESET_LABEL="Rapide"  # label\nLLM_MODEL=other-model\nLLM_EXTRA_BODY=\'{"max_tokens": 50}\'\nMAX_TOOL_ROUNDS=2\n'
    )
    (tmp_path / "presets" / "broken.env").write_text("LLM_EXTRA_BODY={not json\n")
    monkeypatch.setenv("PRESETS_DIR", str(tmp_path / "presets"))
    with make_client() as c:
        data = c.get("/v1/presets").json()
        assert [p["id"] for p in data["data"]] == ["default", "quick"]  # broken preset skipped
        assert data["data"][1]["label"] == "Rapide" and data["data"][1]["model"] == "other-model"
        ok = c.post("/v1/chat/completions", json={"x_preset": "quick", "messages": [{"role": "user", "content": "Statut de A-001 ?"}]})
        assert ok.status_code == 200 and ok.json()["model"] == "other-model"
        default = c.post("/v1/chat/completions", json={"x_preset": "default", "messages": [{"role": "user", "content": "Statut de A-001 ?"}]})
        assert default.status_code == 200 and default.json()["model"] != "other-model"
        bad = c.post("/v1/chat/completions", json={"x_preset": "nope", "messages": [{"role": "user", "content": "x"}]})
        assert bad.status_code == 400


def test_preset_files_in_repo_parse():
    from back import presets

    found = presets.load(Path(__file__).parent.parent / "presets")
    assert {"fast", "baseline"} <= set(found)
    assert found["fast"].extra_body == {"reasoning_effort": "none", "max_tokens": 400} and found["fast"].max_tool_rounds == 3
