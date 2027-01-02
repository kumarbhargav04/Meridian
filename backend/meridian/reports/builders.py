"""Pure serializers for task export formats.

All inputs are expected to be already redacted (`redact_mapping`) and built from
whitelisted task result fields; these functions only shape them into files.
"""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Any

from meridian.core.redaction import REDACTED

_DANGEROUS_CSV_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

SENSITIVE_PLACEHOLDER = REDACTED


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _xml_safe(value: Any) -> str:
    return _XML_ILLEGAL.sub("", _clean_text(value))


def _csv_safe(value: Any) -> str:
    text = _clean_text(value)
    if isinstance(value, str) and text.startswith(_DANGEROUS_CSV_PREFIXES):
        return "'" + text
    return text


def _record_columns(records: list[dict[str, Any]], schema: dict[str, Any] | None) -> list[str]:
    columns: list[str] = []
    schema_fields = (schema or {}).get("task_schema", {}).get("fields") if isinstance(schema, dict) else None
    if isinstance(schema_fields, list):
        for field in schema_fields:
            if isinstance(field, dict) and isinstance(field.get("name"), str):
                name = field["name"]
                if name and name not in columns:
                    columns.append(name)
    for record in records:
        values = record.get("values") if isinstance(record, dict) else None
        if isinstance(values, dict):
            for key in values:
                if isinstance(key, str) and key not in columns:
                    columns.append(key)
    return columns


def _unique_headers(headers: list[str]) -> list[str]:
    """Make header labels unique case-insensitively while preserving position/order."""
    used: set[str] = set()
    result: list[str] = []
    for header in headers:
        candidate = header
        suffix = 2
        while candidate.casefold() in used:
            candidate = f"{header} ({suffix})"
            suffix += 1
        used.add(candidate.casefold())
        result.append(candidate)
    return result


def _flat_record_row(record: dict[str, Any], columns: list[str]) -> list[Any]:
    values = record.get("values") if isinstance(record.get("values"), dict) else {}
    return [
        record.get("id") or "",
        record.get("status") or "",
        record.get("source_title") or "",
        record.get("source_url") or "",
        record.get("source_adapter") or "",
        record.get("retrieved_at") or "",
        *[values.get(column, "") for column in columns],
    ]


def _flat_claim_row(claim: dict[str, Any]) -> list[Any]:
    return [
        claim.get("id") or "",
        claim.get("record_id") or "",
        claim.get("field") or "",
        claim.get("value"),
        claim.get("claim") or "",
        claim.get("evidence_text") or claim.get("quote") or "",
        claim.get("status") or "",
        claim.get("display_status") or "",
        claim.get("source_title") or "",
        claim.get("source_url") or "",
        claim.get("source_adapter") or "",
        claim.get("retrieved_at") or "",
        claim.get("reason") or "",
        claim.get("confidence"),
        claim.get("verification_method") or claim.get("method") or "",
    ]


# --------------------------------------------------------------------------- JSON
def build_json(dataset: dict[str, Any]) -> bytes:
    return (json.dumps(dataset, ensure_ascii=False, indent=2, sort_keys=False) + "\n").encode("utf-8")


# --------------------------------------------------------------------------- CSV
def build_csv(dataset: dict[str, Any]) -> bytes:
    records = [r for r in (dataset.get("records") or []) if isinstance(r, dict)]
    columns = _record_columns(records, dataset.get("schema"))
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    header = _unique_headers(
        [
            "record_id",
            "status",
            "source_title",
            "source_url",
            "source_adapter",
            "retrieved_at",
            *columns,
        ]
    )
    writer.writerow([_csv_safe(cell) for cell in header])
    for record in records:
        writer.writerow([_csv_safe(v) for v in _flat_record_row(record, columns)])
    return buffer.getvalue().encode("utf-8-sig")


# --------------------------------------------------------------------------- XLSX
def _xlsx_set(ws: Any, row: int, column: int, value: Any) -> None:
    from openpyxl.styles import Alignment

    cell = ws.cell(row=row, column=column)
    if value is None:
        cell.value = ""
    elif isinstance(value, bool):
        cell.value = value
    elif isinstance(value, (int, float)):
        cell.value = value
    elif isinstance(value, (dict, list, tuple)):
        cell.value = _xml_safe(value)
        cell.data_type = "s"
    else:
        text = _xml_safe(value)
        cell.value = text
        # Force text storage for anything a spreadsheet could interpret as a formula.
        if text.startswith(("=", "+", "-", "@")):
            cell.data_type = "s"
    cell.alignment = Alignment(vertical="top", wrap_text=True)
    return cell


def _xlsx_header(ws: Any, row: int, headers: list[str]) -> None:
    from openpyxl.styles import Font

    bold = Font(bold=True)
    for index, header in enumerate(headers, start=1):
        cell = _xlsx_set(ws, row, index, header)
        cell.font = bold
    ws.freeze_panes = ws.cell(row=row + 1, column=1)


def _autosize(ws: Any, *, max_width: int = 60) -> None:
    from openpyxl.utils import get_column_letter

    for column_cells in ws.columns:
        letter = get_column_letter(column_cells[0].column)
        longest = 8
        for cell in column_cells[:200]:
            text = str(cell.value) if cell.value is not None else ""
            longest = max(longest, min(len(text) + 2, max_width))
        ws.column_dimensions[letter].width = longest


def build_xlsx(dataset: dict[str, Any]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    from openpyxl.styles import Font

    summary.append(["Field", "Value"])
    summary.cell(row=1, column=1).font = Font(bold=True)
    summary.cell(row=1, column=2).font = Font(bold=True)
    summary.freeze_panes = "A2"

    task = dataset.get("task") or {}
    result = dataset
    summary_rows: list[tuple[str, Any]] = [
        ("Task ID", task.get("id")),
        ("Title", task.get("title")),
        ("Topic", task.get("prompt")),
        ("Question", task.get("question") or result.get("question")),
        ("Task status", task.get("status")),
        ("Generated at", task.get("generated_at") or result.get("generated_at")),
        ("Exported at", dataset.get("exported_at")),
        ("Verified count", result.get("verified_count")),
        ("Unverified count", result.get("unverified_count")),
        ("Total claims", result.get("verification_summary", {}).get("total_claims")),
        ("Total records", result.get("verification_summary", {}).get("total_records")),
        ("Duplicates", result.get("verification_summary", {}).get("duplicates")),
        ("Conflicts", result.get("verification_summary", {}).get("conflicts")),
        (
            "Unavailable sources",
            result.get("verification_summary", {}).get("unavailable_sources"),
        ),
        (
            "Extraction failures",
            result.get("verification_summary", {}).get("extraction_failures"),
        ),
        ("Task error", task.get("error")),
    ]
    verification = result.get("verification_summary") or {}
    for category in ("claims", "records"):
        counts = verification.get(category)
        if isinstance(counts, dict):
            for status, count in counts.items():
                summary_rows.append((f"{category} · {status}", count))
    for offset, (label, value) in enumerate(summary_rows, start=2):
        _xlsx_set(summary, offset, 1, label)
        _xlsx_set(summary, offset, 2, value)
    _autosize(summary, max_width=90)

    # Records sheet
    records = [r for r in (dataset.get("records") or []) if isinstance(r, dict)]
    columns = _record_columns(records, dataset.get("schema"))
    ws_records = wb.create_sheet("Records")
    _xlsx_header(
        ws_records,
        1,
        _unique_headers(
            [
                "Record ID",
                "Status",
                "Source title",
                "Source URL",
                "Source adapter",
                "Retrieved at",
                *columns,
            ]
        ),
    )
    for index, record in enumerate(records, start=2):
        for col, value in enumerate(_flat_record_row(record, columns), start=1):
            _xlsx_set(ws_records, index, col, value)
    _autosize(ws_records)

    # Claims sheet
    claims = [c for c in (dataset.get("claims") or []) if isinstance(c, dict)]
    ws_claims = wb.create_sheet("Claims")
    _xlsx_header(
        ws_claims,
        1,
        [
            "Claim ID",
            "Record ID",
            "Field",
            "Value",
            "Claim",
            "Evidence quote",
            "Status",
            "Display status",
            "Source title",
            "Source URL",
            "Source adapter",
            "Retrieved at",
            "Reason",
            "Confidence",
            "Verification method",
        ],
    )
    for index, claim in enumerate(claims, start=2):
        for col, value in enumerate(_flat_claim_row(claim), start=1):
            _xlsx_set(ws_claims, index, col, value)
    _autosize(ws_claims)

    # Sources sheet
    sources = [s for s in (dataset.get("sources") or []) if isinstance(s, dict)]
    ws_sources = wb.create_sheet("Sources")
    _xlsx_header(ws_sources, 1, ["URL", "Title", "Status", "Adapter", "Retrieved at", "Error"])
    for index, source in enumerate(sources, start=2):
        values = [
            source.get("url"),
            source.get("title"),
            source.get("status"),
            source.get("adapter"),
            source.get("retrieved_at"),
            source.get("error"),
        ]
        for col, value in enumerate(values, start=1):
            _xlsx_set(ws_sources, index, col, value)
    _autosize(ws_sources)

    # Report sheet (line-per-row so long reports stay readable in Excel)
    report = dataset.get("report_markdown") or ""
    ws_report = wb.create_sheet("Report")
    report_lines = report.splitlines() if report else ["No report was generated for this task."]
    for index, line in enumerate(report_lines, start=1):
        _xlsx_set(ws_report, index, 1, line)
    ws_report.column_dimensions["A"].width = 120

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


# --------------------------------------------------------------------------- DOCX
def _docx_add_markdown(document: Any, markdown: str) -> None:
    for raw_line in markdown.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            document.add_paragraph("")
            continue
        stripped = line.strip()
        if stripped.startswith("### "):
            document.add_heading(_xml_safe(stripped[4:]), level=3)
        elif stripped.startswith("## "):
            document.add_heading(_xml_safe(stripped[3:]), level=2)
        elif stripped.startswith("# "):
            document.add_heading(_xml_safe(stripped[2:]), level=1)
        elif stripped.startswith(("- ", "* ")):
            document.add_paragraph(_xml_safe(stripped[2:]), style="List Bullet")
        elif re.match(r"^\d+\.\s+", stripped):
            document.add_paragraph(_xml_safe(re.sub(r"^\d+\.\s+", "", stripped)), style="List Number")
        elif stripped in ("---", "***"):
            continue
        else:
            document.add_paragraph(_xml_safe(stripped))


def _docx_table(document: Any, headers: list[str], rows: list[list[Any]]) -> None:
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for index, header in enumerate(headers):
        table.rows[0].cells[index].text = _xml_safe(header)
    for row in rows:
        cells = table.add_row().cells
        for index, value in enumerate(row):
            cells[index].text = _xml_safe(value)


def build_docx(dataset: dict[str, Any]) -> bytes:
    from docx import Document
    from docx.shared import Pt

    document = Document()
    styles = document.styles
    styles["Normal"].font.name = "Calibri"
    styles["Normal"].font.size = Pt(10.5)

    task = dataset.get("task") or {}
    result = dataset
    title = _xml_safe(task.get("title") or "Meridian research task")
    document.add_heading("Meridian Research Report", level=0)
    document.add_heading(title, level=1)

    meta_rows = [
        ["Task ID", task.get("id") or ""],
        ["Question", task.get("question") or result.get("question") or ""],
        ["Task status", task.get("status") or ""],
        ["Generated at", task.get("generated_at") or result.get("generated_at") or ""],
        ["Exported at", dataset.get("exported_at") or ""],
    ]
    _docx_table(document, ["Field", "Value"], meta_rows)

    summary = result.get("verification_summary") or {}
    document.add_heading("Verification summary", level=1)
    document.add_paragraph(
        _xml_safe(
            f"Verified findings: {result.get('verified_count', 0)} · "
            f"Unverified: {result.get('unverified_count', 0)} · "
            f"Total claims: {summary.get('total_claims', 0)} · "
            f"Total records: {summary.get('total_records', 0)}"
        )
    )
    counts_rows: list[list[Any]] = []
    for category in ("claims", "records"):
        counts = summary.get(category)
        if isinstance(counts, dict):
            for status, count in counts.items():
                counts_rows.append([category, status, count])
    if counts_rows:
        _docx_table(document, ["Category", "Status", "Count"], counts_rows)
    document.add_paragraph(
        _xml_safe(
            f"Duplicates: {summary.get('duplicates', 0)} · "
            f"Conflicts: {summary.get('conflicts', 0)} · "
            f"Unavailable sources: {summary.get('unavailable_sources', 0)} · "
            f"Extraction failures: {summary.get('extraction_failures', 0)}"
        )
    )

    report = result.get("report_markdown") or ""
    document.add_heading("Research report", level=1)
    if report:
        _docx_add_markdown(document, _xml_safe(report))
    else:
        document.add_paragraph("No narrative report was generated for this task.")

    records = [r for r in (dataset.get("records") or []) if isinstance(r, dict)]
    document.add_heading("Extracted records", level=1)
    if records:
        columns = _record_columns(records, dataset.get("schema"))
        headers = _unique_headers(["Status", *columns, "Source"])
        rows: list[list[Any]] = []
        for record in records:
            values = record.get("values") if isinstance(record.get("values"), dict) else {}
            rows.append(
                [
                    record.get("status") or "",
                    *[_clean_text(values.get(column, "")) for column in columns],
                    record.get("source_url") or record.get("source_title") or "",
                ]
            )
        _docx_table(document, headers, rows)
    else:
        document.add_paragraph("No structured records were extracted for this task.")

    claims = [c for c in (dataset.get("claims") or []) if isinstance(c, dict)]
    document.add_heading("Evidence appendix", level=1)
    if claims:
        claim_rows = [
            [
                claim.get("field") or "",
                _clean_text(claim.get("value")),
                claim.get("display_status") or claim.get("status") or "",
                claim.get("evidence_text") or claim.get("quote") or "",
                claim.get("source_url") or "",
            ]
            for claim in claims
        ]
        _docx_table(document, ["Field", "Value", "Status", "Evidence quote", "Source URL"], claim_rows)
    else:
        document.add_paragraph("No claims were recorded for this task.")

    sources = [s for s in (dataset.get("sources") or []) if isinstance(s, dict)]
    if sources:
        document.add_heading("Sources", level=1)
        source_rows = [
            [
                source.get("title") or "",
                source.get("url") or "",
                source.get("status") or "",
                source.get("adapter") or "",
                source.get("error") or "",
            ]
            for source in sources
        ]
        _docx_table(document, ["Title", "URL", "Status", "Adapter", "Error"], source_rows)

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
