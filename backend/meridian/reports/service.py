"""Export service: creates persisted, redacted, downloadable task exports."""

from __future__ import annotations

import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meridian.core.config import Settings
from meridian.core.logging import get_logger, log_extra
from meridian.core.redaction import redact_mapping
from meridian.db.audit import write_audit
from meridian.db.models import Export
from meridian.reports.builders import build_csv, build_docx, build_json, build_xlsx
from meridian.reports.errors import ExportError
from meridian.tasks import repository as task_repo

logger = get_logger("meridian.reports.service")

EXPORT_FORMATS: dict[str, dict[str, str]] = {
    "xlsx": {
        "extension": "xlsx",
        "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "label": "Excel workbook (.xlsx)",
        "description": "Summary, extracted records, claims, sources and report sheets.",
    },
    "csv": {
        "extension": "csv",
        "media_type": "text/csv; charset=utf-8",
        "label": "CSV records (.csv)",
        "description": "Extracted record rows with field columns and source attribution.",
    },
    "json": {
        "extension": "json",
        "media_type": "application/json",
        "label": "JSON dataset (.json)",
        "description": "Complete structured dataset: task, schema, records, claims, sources and report.",
    },
    "docx": {
        "extension": "docx",
        "media_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "label": "Readable document (.docx)",
        "description": "Formatted research report, records table, evidence appendix and sources.",
    },
}


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


class ExportService:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.export_dir = Path(settings.resolved_export_dir)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ helpers
    def _export_dir(self) -> Path:
        directory = self.export_dir.resolve()
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _safe_path(self, filename: str) -> Path:
        """Resolve a stored export filename inside the configured export directory only."""
        root = self._export_dir()
        raw = str(filename or "")
        if (
            not raw
            or raw != Path(raw).name
            or raw in (".", "..")
            or "/" in raw
            or "\\" in raw
            or "\x00" in raw
        ):
            raise ExportError("invalid_export_path", "Export path is outside the export directory.", 400)
        candidate = (root / raw).resolve()
        if candidate.parent != root:
            raise ExportError("invalid_export_path", "Export path is outside the export directory.", 400)
        return candidate

    def _row_to_dict(self, row: Export) -> dict[str, Any]:
        file_path = Path(row.file_path)
        size_bytes: int | None = None
        try:
            candidate = self._safe_path(row.file_path)
            if candidate.is_file():
                size_bytes = candidate.stat().st_size
        except Exception:  # noqa: BLE001 - missing/inaccessible file just omits size
            size_bytes = None
        return {
            "id": row.id,
            "task_id": row.task_id,
            "format": row.format,
            "filename": file_path.name,
            "label": EXPORT_FORMATS.get(row.format, {}).get("label", row.format),
            "download_url": f"/api/exports/{row.id}/download",
            "created_at": _iso(row.created_at),
            "size_bytes": size_bytes,
        }

    def _build_dataset(self, task: Any, pages: list[dict[str, Any]], exported_at: str) -> dict[str, Any]:
        """Whitelist fields from a task result and redact anything secret-like.

        Task configuration, browser cookies/headers, API keys and environment values are
        never included. Redaction is applied again over the whole payload as defense in depth.
        """
        result = task.result_json or {}
        if not isinstance(result, dict):
            result = {}
        dataset: dict[str, Any] = {
            "export_format_version": 1,
            "exported_at": exported_at,
            "task": {
                "id": task.id,
                "title": task.title,
                "prompt": task.prompt,
                "status": task.status,
                "created_at": _iso(task.created_at),
                "started_at": _iso(task.started_at),
                "finished_at": _iso(task.finished_at),
                "generated_at": result.get("generated_at"),
                "question": result.get("question"),
                "error": task.error,
            },
            "schema": task.output_schema_json or result.get("schema"),
            "records": result.get("records") or [],
            "claims": result.get("claims") or [],
            "sources": result.get("sources") or [],
            "pages": [
                {
                    "id": page.get("id"),
                    "url": page.get("url"),
                    "final_url": page.get("final_url"),
                    "title": page.get("title"),
                    "status": page.get("status"),
                    "adapter": page.get("source_adapter"),
                    "retrieved_at": page.get("fetched_at"),
                    "error": page.get("error"),
                }
                for page in pages
                if isinstance(page, dict)
            ],
            "unavailable_sources": result.get("unavailable_sources") or [],
            "duplicates": result.get("duplicates") or [],
            "conflicts": result.get("conflicts") or [],
            "research_results": result.get("research_results") or [],
            "verification_summary": result.get("verification_summary")
            or {
                "claims": {},
                "records": {},
                "total_claims": 0,
                "total_records": 0,
                "duplicates": 0,
                "conflicts": 0,
                "unavailable_sources": 0,
                "extraction_failures": 0,
            },
            "verified_count": int(result.get("verified_count") or 0),
            "unverified_count": int(result.get("unverified_count") or 0),
            "report_markdown": result.get("report_markdown"),
        }
        return redact_mapping(dataset)

    def _audit(self, action: str, *, outcome: str, resource: str | None, details: dict[str, Any]) -> None:
        try:
            with self.session_factory() as session:
                write_audit(
                    session,
                    actor="user",
                    action=action,
                    outcome=outcome,
                    resource=resource,
                    details=details,
                )
                session.commit()
        except Exception:  # noqa: BLE001 - audit must not crash a completed export
            logger.exception("export_audit_failed")

    # ------------------------------------------------------------------ public API
    def formats(self) -> list[dict[str, str]]:
        return [
            {"format": fmt, **meta} for fmt, meta in EXPORT_FORMATS.items()
        ]

    def create_export(self, task_id: str, fmt: str) -> dict[str, Any]:
        normalized = (fmt or "").strip().lower()
        if normalized not in EXPORT_FORMATS:
            raise ExportError(
                "unsupported_export_format",
                f"Unsupported export format '{fmt}'. Supported: {', '.join(EXPORT_FORMATS)}.",
                422,
            )
        task = task_repo.get_task(self.session_factory, task_id)
        if task is None:
            raise ExportError("task_not_found", f"task '{task_id}' was not found", 404)

        pages = task_repo.list_visited_pages(self.session_factory, task_id)
        exported_at = datetime.now(timezone.utc).isoformat()
        dataset = self._build_dataset(task, pages, exported_at)

        builders = {"xlsx": build_xlsx, "csv": build_csv, "json": build_json, "docx": build_docx}
        try:
            content = builders[normalized](dataset)
        except Exception as exc:  # noqa: BLE001 - report generic failure, log details
            logger.exception("export_build_failed", extra=log_extra(format=normalized, task_id=task_id))
            self._audit(
                "export.create",
                outcome="failure",
                resource=f"task:{task_id}",
                details={"task_id": task_id, "format": normalized, "error_type": type(exc).__name__},
            )
            raise ExportError(
                "export_failed",
                f"Could not generate the {normalized} export.",
                500,
            ) from exc

        export_id = str(uuid.uuid4())
        extension = EXPORT_FORMATS[normalized]["extension"]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        filename = f"meridian-{task_id[:8]}-{stamp}-{export_id[:8]}.{extension}"

        with self._lock:
            try:
                directory = self._export_dir()
                target = self._safe_path(filename)
            except Exception as exc:  # noqa: BLE001 - directory creation/permission failure
                logger.exception("export_write_failed", extra=log_extra(format=normalized, task_id=task_id))
                raise ExportError("export_failed", "Could not write the export file.", 500) from exc
            temp = target.with_name(f".{filename}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                temp.write_bytes(content)
                os.replace(temp, target)
            except Exception as exc:  # noqa: BLE001
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
                logger.exception("export_write_failed", extra=log_extra(format=normalized, task_id=task_id))
                raise ExportError("export_failed", "Could not write the export file.", 500) from exc

        try:
            with self.session_factory() as session:
                row = Export(
                    id=export_id,
                    task_id=task_id,
                    format=normalized,
                    file_path=filename,
                )
                session.add(row)
                session.commit()
                session.refresh(row)
                record = self._row_to_dict(row)
        except Exception as exc:  # noqa: BLE001
            target.unlink(missing_ok=True)
            logger.exception("export_record_failed", extra=log_extra(format=normalized, task_id=task_id))
            raise ExportError("export_failed", "Could not record the export.", 500) from exc

        record["size_bytes"] = len(content)
        self._audit(
            "export.create",
            outcome="success",
            resource=f"export:{export_id}",
            details={
                "export_id": export_id,
                "task_id": task_id,
                "format": normalized,
                "filename": filename,
                "size_bytes": len(content),
            },
        )
        return record

    def list_exports(self, task_id: str) -> list[dict[str, Any]]:
        if task_repo.get_task(self.session_factory, task_id) is None:
            raise ExportError("task_not_found", f"task '{task_id}' was not found", 404)
        with self.session_factory() as session:
            rows = session.scalars(
                select(Export)
                .where(Export.task_id == task_id)
                .order_by(Export.created_at.desc(), Export.id.desc())
            )
            return [self._row_to_dict(row) for row in rows]

    def get_download(self, export_id: str) -> tuple[Path, str, str]:
        with self.session_factory() as session:
            row = session.get(Export, export_id)
            if row is None:
                raise ExportError("export_not_found", f"export '{export_id}' was not found", 404)
            fmt = row.format
            relative_path = row.file_path
        try:
            path = self._safe_path(relative_path)
        except ExportError:
            raise
        except Exception as exc:  # noqa: BLE001 - filesystem access failure
            logger.exception("export_download_failed", extra=log_extra(export_id=export_id))
            raise ExportError("export_failed", "Could not access the export file.", 500) from exc
        if not path.is_file():
            raise ExportError(
                "export_file_missing",
                "The export file is no longer present on disk.",
                404,
            )
        meta = EXPORT_FORMATS.get(fmt, {"media_type": "application/octet-stream"})
        return path, path.name, meta["media_type"]

    def delete_export(self, export_id: str) -> dict[str, Any]:
        with self.session_factory() as session:
            row = session.get(Export, export_id)
            if row is None:
                raise ExportError("export_not_found", f"export '{export_id}' was not found", 404)
            relative_path = row.file_path
            task_id = row.task_id
            fmt = row.format
            # Remove the file before the DB row so a failed unlink is reported honestly
            # and the export stays manageable/retryable.
            try:
                path = self._safe_path(relative_path)
                path.unlink(missing_ok=True)
            except Exception as exc:  # noqa: BLE001
                logger.exception("export_file_cleanup_failed", extra=log_extra(export_id=export_id))
                self._audit(
                    "export.delete",
                    outcome="failure",
                    resource=f"export:{export_id}",
                    details={"export_id": export_id, "task_id": task_id, "format": fmt},
                )
                raise ExportError(
                    "export_delete_failed", "Could not remove the export file.", 500
                ) from exc
            session.delete(row)
            session.commit()
        self._audit(
            "export.delete",
            outcome="success",
            resource=f"export:{export_id}",
            details={"export_id": export_id, "task_id": task_id, "format": fmt},
        )
        return {"deleted": True, "export_id": export_id}


def cleanup_task_export_files(session_factory: sessionmaker[Session], export_dir: str | Path, task_id: str) -> int:
    """Best-effort removal of persisted export files when their task is deleted.

    Called before the task row is deleted (FK cascade would otherwise drop export rows
    and leave orphan files on disk). Invalid/unsafe stored names are skipped.
    """
    root = Path(export_dir).resolve()
    with session_factory() as session:
        names = list(
            session.scalars(select(Export.file_path).where(Export.task_id == task_id))
        )
    removed = 0
    for name in names:
        raw = str(name or "")
        if (
            not raw
            or raw != Path(raw).name
            or raw in (".", "..")
            or "/" in raw
            or "\\" in raw
            or "\x00" in raw
        ):
            continue
        try:
            candidate = (root / raw).resolve()
            if candidate.parent == root and candidate.is_file():
                candidate.unlink()
                removed += 1
        except OSError:
            logger.warning("task_export_cleanup_failed", extra=log_extra(task_id=task_id))
    return removed
