"""Phase 8 export tests: real xlsx/csv/json/docx generation, reopening and redaction."""

from __future__ import annotations

import csv
import io
import json
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select

from meridian.db.models import AuditLog, Export
from meridian.main import create_app
from meridian.reports.builders import build_csv, build_docx, build_xlsx
from meridian.tasks import repository as repo
from tests.conftest import make_settings

SECRET_VALUES = (
    "leak-config-secret",
    "leakedcookievalue",
    "supersecrettoken123",
    "nvapi-abcdef1234567890",
    "Bearer abcdefghijkl",
    "sessionid=abcd1234",
)


def _seed_task(app: Any) -> str:
    factory = app.state.session_factory
    task, _ = repo.create_task(
        factory,
        prompt="Research the fixture product and compare prices",
        title="Fixture Export Task",
        config={"api_key": "leak-config-secret", "nested": {"cookie": "leakedcookievalue"}},
    )
    repo.add_visited_page(
        factory,
        task.id,
        url="https://fixture.example/page-1",
        final_url="https://fixture.example/page-1",
        title="Fixture Guide Page",
        status="loaded",
        source_adapter="general_web",
        text_excerpt="Page text with cookie: sessionid=abcd1234 should not leak.",
    )
    result = {
        "question": "Find fixture book offers",
        "generated_at": "2026-12-30T10:00:15+00:00",
        "verified_count": 1,
        "unverified_count": 0,
        "verification_summary": {
            "claims": {
                "verified": 1,
                "partially_verified": 0,
                "conflicting_evidence": 0,
                "unverified": 0,
                "source_unavailable": 0,
                "extraction_failed": 0,
            },
            "records": {
                "verified": 1,
                "partially_verified": 0,
                "conflicting_evidence": 0,
                "unverified": 0,
                "source_unavailable": 0,
                "extraction_failed": 0,
            },
            "total_claims": 1,
            "total_records": 1,
            "duplicates": 0,
            "conflicts": 0,
            "unavailable_sources": 0,
            "extraction_failures": 0,
        },
        "schema": {
            "task_schema": {
                "name": "BookOfferRecord",
                "identifier_field": "title",
                "description": "Book offers",
                "fields": [
                    {"name": "title", "type": "string", "required": True, "description": "Title"},
                    {"name": "price", "type": "number", "required": False, "description": "Price"},
                    {"name": "formula", "type": "string", "required": False, "description": "Text"},
                ],
            },
            "json_schema": {"type": "object"},
            "generator": "llm",
            "generated_at": "2026-12-30T10:00:10+00:00",
        },
        "records": [
            {
                "id": "record-1",
                "record_index": 0,
                "entity": "fixture guide",
                "values": {
                    "title": "Fixture Guide",
                    "price": 19.99,
                    "formula": '=HYPERLINK("http://evil.example","click")',
                },
                "field_statuses": {"title": "verified", "price": "verified", "formula": "verified"},
                "field_claims": {"title": ["claim-1"], "price": ["claim-1"], "formula": ["claim-1"]},
                "missing_fields": [],
                "claims": ["claim-1"],
                "status": "verified",
                "display_status": "Verified",
                "reason": "evidence verified",
                "extraction_status": "ok",
                "extraction_error": None,
                "source_title": "Fixture Guide Page",
                "source_url": "https://fixture.example/page-1",
                "source_adapter": "general_web",
                "retrieved_at": "2026-12-30T10:00:02+00:00",
            }
        ],
        "claims": [
            {
                "id": "claim-1",
                "record_id": "record-1",
                "field": "title",
                "value": "Fixture Guide",
                "claim": "title: Fixture Guide",
                "evidence_text": "Quote with Bearer abcdefghijkl and token=supersecrettoken123",
                "quote": "Quote with token=supersecrettoken123",
                "source_url": "https://fixture.example/page-1",
                "source_title": "Fixture Guide Page",
                "source_adapter": "general_web",
                "retrieved_at": "2026-12-30T10:00:02+00:00",
                "method": "llm_extraction",
                "verification_method": "deterministic_evidence_checks",
                "confidence": 0.93,
                "status": "verified",
                "display_status": "Verified",
                "reason": "secret nvapi-abcdef1234567890 token=supersecrettoken123",
                "checks": {"evidence_verbatim": {"passed": True}},
                "access_token": "supersecrettoken123",
                "headers": {"cookie": "sessionid=abcd1234"},
            }
        ],
        "sources": [
            {
                "url": "https://fixture.example/page-1",
                "title": "Fixture Guide Page",
                "status": "loaded",
                "adapter": "general_web",
                "retrieved_at": "2026-12-30T10:00:02+00:00",
                "error": None,
            }
        ],
        "unavailable_sources": [],
        "duplicates": [],
        "conflicts": [],
        "research_results": [],
        "report_markdown": (
            "# Fixture report\n\n## Verified findings\n\n"
            "- title: Fixture Guide\n- token=supersecrettoken123\n"
        ),
    }
    repo.update_task(factory, task.id, status="completed", result_json=result)
    return task.id


def _client(tmp_path: Path, **overrides: Any) -> TestClient:
    settings = make_settings(tmp_path, engine_autostart=False, **overrides)
    return TestClient(create_app(settings))


def _assert_no_secrets(payload: bytes | str) -> None:
    text = payload.decode("utf-8", errors="ignore") if isinstance(payload, bytes) else payload
    for secret in SECRET_VALUES:
        assert secret not in text, f"secret leaked into export: {secret}"


def _extracted_text(payload: bytes, fmt: str) -> str:
    """Extract human-readable text, incl. decompressed XML for xlsx/docx archives."""
    if fmt in ("xlsx", "docx"):
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            parts = [
                archive.read(name).decode("utf-8", errors="ignore")
                for name in archive.namelist()
                if name.endswith(".xml")
            ]
        return "\n".join(parts)
    return payload.decode("utf-8-sig", errors="ignore")


def test_export_formats_endpoint_and_creation_validation(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        formats = client.get("/api/export-formats")
        assert formats.status_code == 200
        names = [f["format"] for f in formats.json()["formats"]]
        assert names == ["xlsx", "csv", "json", "docx"]

        assert client.post("/api/tasks/missing/exports", json={"format": "xlsx"}).status_code == 404
        assert client.post("/api/tasks/missing/exports", json={"format": "pdf"}).status_code == 422
        task_id = _seed_task(client.app)
        assert client.post(f"/api/tasks/{task_id}/exports", json={"format": "pdf"}).status_code == 422
        assert client.post(f"/api/tasks/{task_id}/exports", json={"format": "xlsx", "extra": 1}).status_code == 422
        assert client.get("/api/tasks/missing/exports").status_code == 404


@pytest.mark.parametrize("fmt", ["xlsx", "csv", "json", "docx"])
def test_export_roundtrip_reopens_and_excludes_secrets(tmp_path: Path, fmt: str) -> None:
    with _client(tmp_path) as client:
        task_id = _seed_task(client.app)
        created = client.post(f"/api/tasks/{task_id}/exports", json={"format": fmt})
        assert created.status_code == 201, created.text
        meta = created.json()
        assert meta["format"] == fmt
        assert meta["task_id"] == task_id
        assert meta["filename"].endswith(f".{fmt}")
        assert meta["download_url"] == f"/api/exports/{meta['id']}/download"
        assert meta["size_bytes"] > 0

        export_dir = Path(client.app.state.settings.resolved_export_dir)
        stored = export_dir / meta["filename"]
        assert stored.is_file()
        assert stored.resolve().parent == export_dir.resolve()

        listed = client.get(f"/api/tasks/{task_id}/exports")
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()["exports"]] == [meta["id"]]

        download = client.get(meta["download_url"])
        assert download.status_code == 200
        assert download.content == stored.read_bytes()
        assert meta["filename"] in download.headers.get("content-disposition", "")
        _assert_no_secrets(download.content)
        # xlsx/docx are compressed zip archives: prove secrets are absent from their XML too.
        _assert_no_secrets(_extracted_text(download.content, fmt))

        if fmt == "json":
            data = json.loads(download.content.decode("utf-8"))
            assert data["task"]["id"] == task_id
            assert data["task"]["title"] == "Fixture Export Task"
            assert data["records"][0]["values"]["title"] == "Fixture Guide"
            assert data["claims"][0]["field"] == "title"
            assert data["pages"][0]["title"] == "Fixture Guide Page"
            assert "api_key" not in data["task"]
            assert "config" not in data
            assert data["claims"][0]["access_token"] == "***REDACTED***"
            assert data["claims"][0]["headers"]["cookie"] == "***REDACTED***"
            assert "=HYPERLINK" in data["records"][0]["values"]["formula"]
            assert "Fixture report" in json.dumps(data)
        elif fmt == "csv":
            text = download.content.decode("utf-8-sig")
            rows = list(csv.reader(io.StringIO(text)))
            assert rows[0][0] == "record_id"
            assert rows[0][1] == "status"
            assert "title" in rows[0]
            assert len(rows) == 2
            record = dict(zip(rows[0], rows[1]))
            assert record["title"] == "Fixture Guide"
            assert record["status"] == "verified"
            assert record["source_url"] == "https://fixture.example/page-1"
            # Formula injection is neutralised in CSV text cells.
            assert record["formula"].startswith("'=HYPERLINK")
            assert record["price"] == "19.99"
        elif fmt == "xlsx":
            wb = load_workbook(io.BytesIO(download.content), data_only=False)
            assert {"Summary", "Records", "Claims", "Sources", "Report"} <= set(wb.sheetnames)
            summary_values = [
                cell.value for row in wb["Summary"].iter_rows() for cell in row if cell.value is not None
            ]
            assert "Fixture Export Task" in summary_values
            assert "Task ID" in summary_values
            ws_records = wb["Records"]
            headers = [cell.value for cell in ws_records[1]]
            assert headers[:6] == [
                "Record ID",
                "Status",
                "Source title",
                "Source URL",
                "Source adapter",
                "Retrieved at",
            ]
            title_col = headers.index("title") + 1
            formula_col = headers.index("formula") + 1
            assert ws_records.cell(row=2, column=title_col).value == "Fixture Guide"
            formula_cell = ws_records.cell(row=2, column=formula_col)
            assert formula_cell.value == '=HYPERLINK("http://evil.example","click")'
            assert formula_cell.data_type == "s"
            ws_claims = wb["Claims"]
            claim_headers = [cell.value for cell in ws_claims[1]]
            quote_col = claim_headers.index("Evidence quote") + 1
            assert "***REDACTED***" in ws_claims.cell(row=2, column=quote_col).value
            report_lines = [cell.value for cell in wb["Report"]["A"] if cell.value is not None]
            assert "# Fixture report" in report_lines
            assert any("Fixture Guide" in line for line in report_lines)
        else:  # docx
            doc = Document(io.BytesIO(download.content))
            texts = [p.text for p in doc.paragraphs]
            table_texts = [
                cell.text for table in doc.tables for row in table.rows for cell in row.cells
            ]
            combined = "\n".join(texts + table_texts)
            assert "Meridian Research Report" in combined
            assert "Fixture Export Task" in combined
            assert "Fixture Guide" in combined
            assert "Fixture report" in texts
            assert "Verified findings" in texts
            assert len(doc.tables) >= 3

        deleted = client.delete(f"/api/exports/{meta['id']}")
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert not stored.exists()
        assert client.get(meta["download_url"]).status_code == 404
        assert client.delete(f"/api/exports/{meta['id']}").status_code == 404


def test_export_audit_log_written_without_secret_text(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        task_id = _seed_task(client.app)
        response = client.post(f"/api/tasks/{task_id}/exports", json={"format": "json"})
        assert response.status_code == 201
        export_id = response.json()["id"]
        with client.app.state.session_factory() as session:
            logs = list(session.scalars(select(AuditLog).where(AuditLog.action == "export.create")))
            assert len(logs) == 1
            assert logs[0].resource == f"export:{export_id}"
            details = json.dumps(logs[0].details_redacted_json)
            assert task_id in details
            assert "Fixture Export Task" not in details
            _assert_no_secrets(details)


def test_export_download_rejects_path_traversal_and_missing_file(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        task_id = _seed_task(client.app)
        secret_file = Path(client.app.state.settings.data_dir) / "secret.txt"
        secret_file.parent.mkdir(parents=True, exist_ok=True)
        secret_file.write_text("DO NOT DOWNLOAD", encoding="utf-8")
        factory = client.app.state.session_factory
        with factory() as session:
            traversal = Export(
                id=str(uuid.uuid4()),
                task_id=task_id,
                format="json",
                file_path="../secret.txt",
            )
            missing = Export(
                id=str(uuid.uuid4()),
                task_id=task_id,
                format="json",
                file_path="does-not-exist.json",
            )
            session.add_all([traversal, missing])
            session.commit()
            traversal_id, missing_id = traversal.id, missing.id

        bad = client.get(f"/api/exports/{traversal_id}/download")
        assert bad.status_code == 400
        assert bad.json()["error"]["code"] == "invalid_export_path"
        assert b"DO NOT DOWNLOAD" not in bad.content

        gone = client.get(f"/api/exports/{missing_id}/download")
        assert gone.status_code == 404
        assert gone.json()["error"]["code"] == "export_file_missing"
        assert client.get("/api/exports/unknown/download").status_code == 404


def test_export_of_task_without_results_is_honest_and_empty(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        task, _ = repo.create_task(
            client.app.state.session_factory, prompt="Task without results yet"
        )
        response = client.post(f"/api/tasks/{task.id}/exports", json={"format": "xlsx"})
        assert response.status_code == 201
        wb = load_workbook(io.BytesIO(client.get(response.json()["download_url"]).content))
        report_lines = [cell.value for cell in wb["Report"]["A"] if cell.value is not None]
        assert "No report was generated for this task." in report_lines
        assert wb["Records"].max_row == 1
        assert wb["Claims"].max_row == 1

def test_csv_headers_are_formula_safe_and_unique_columns_are_kept() -> None:
    dataset = {
        "task": {"id": "t", "title": "Header task", "status": "completed"},
        "schema": {
            "task_schema": {
                "fields": [
                    {"name": "=1+1"},
                    {"name": "status"},
                    {"name": "title"},
                ]
            }
        },
        "records": [
            {
                "id": "r1",
                "status": "verified",
                "source_title": "Source",
                "source_url": "https://fixture.example/page-1",
                "source_adapter": "general_web",
                "retrieved_at": "2026-12-30T10:00:00+00:00",
                "values": {"=1+1": "x", "status": "field-status", "title": "Guide"},
            }
        ],
        "claims": [],
        "sources": [],
        "exported_at": "2026-12-30T10:00:05+00:00",
    }
    csv_text = build_csv(dataset).decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert rows[0][:6] == [
        "record_id",
        "status",
        "source_title",
        "source_url",
        "source_adapter",
        "retrieved_at",
    ]
    assert rows[0][6] == "'=1+1"
    assert rows[0][7] == "status (2)"
    assert rows[0][8] == "title"
    assert rows[1][6] == "x"
    assert rows[1][7] == "field-status"
    assert rows[1][8] == "Guide"

    wb = load_workbook(io.BytesIO(build_xlsx(dataset)), data_only=False)
    record_headers = [cell.value for cell in wb["Records"][1]]
    assert record_headers[6] == "=1+1"
    assert record_headers[7] == "status (2)"
    assert record_headers[8] == "title"
    assert wb["Records"].cell(row=2, column=7).data_type == "s"
    assert wb["Records"].cell(row=2, column=8).value == "field-status"

    doc = Document(io.BytesIO(build_docx(dataset)))
    doc_text = "\n".join(
        cell.text for table in doc.tables for row in table.rows for cell in row.cells
    )
    assert "status (2)" in doc_text
    assert "field-status" in doc_text


def test_task_delete_removes_generated_export_files(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        task_id = _seed_task(client.app)
        created = client.post(f"/api/tasks/{task_id}/exports", json={"format": "json"})
        assert created.status_code == 201, created.text
        meta = created.json()
        stored = Path(client.app.state.settings.resolved_export_dir) / meta["filename"]
        assert stored.is_file()
        deleted = client.delete(f"/api/tasks/{task_id}")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True
        assert not stored.exists()
        with client.app.state.session_factory() as session:
            assert session.get(Export, meta["id"]) is None
