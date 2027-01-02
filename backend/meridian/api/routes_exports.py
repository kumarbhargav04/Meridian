"""Task exports API (Phase 8): xlsx, csv, json and readable docx generation/download."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict

from meridian.reports.errors import ExportError

router = APIRouter(tags=["exports"])


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}})


class CreateExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["xlsx", "csv", "json", "docx"]


@router.get("/export-formats")
def list_export_formats(request: Request) -> Any:
    return {"formats": request.app.state.exports.formats()}


@router.post("/tasks/{task_id}/exports")
def create_task_export(task_id: str, payload: CreateExportRequest, request: Request) -> Any:
    try:
        record = request.app.state.exports.create_export(task_id, payload.format)
    except ExportError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return JSONResponse(status_code=201, content=record)


@router.get("/tasks/{task_id}/exports")
def list_task_exports(task_id: str, request: Request) -> Any:
    try:
        exports = request.app.state.exports.list_exports(task_id)
    except ExportError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return {"task_id": task_id, "exports": exports}


@router.get("/exports/{export_id}/download")
def download_export(export_id: str, request: Request) -> Any:
    try:
        path, filename, media_type = request.app.state.exports.get_download(export_id)
    except ExportError as exc:
        return _error(exc.status_code, exc.code, exc.message)
    return FileResponse(
        path=str(path),
        filename=filename,
        media_type=media_type,
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/exports/{export_id}")
def delete_export(export_id: str, request: Request) -> Any:
    try:
        return request.app.state.exports.delete_export(export_id)
    except ExportError as exc:
        return _error(exc.status_code, exc.code, exc.message)
