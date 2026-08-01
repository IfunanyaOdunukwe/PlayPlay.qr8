"""The catalogue: one record per file, in a driveItem-shaped schema.

This is the connector's source of truth. `store/` holds bytes; everything else
-- per-item metadata, the CSV, every view -- is regenerated from these records.
"""
from __future__ import annotations

import csv
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

# Flattened columns for the spreadsheet-friendly catalogue.
CSV_COLUMNS = [
    "id",
    "parentItemId",
    "name",
    "title",
    "extension",
    "mimeType",
    "size",
    "sha256",
    "phase",
    "evidenceType",
    "evidenceCategory",
    "witness",
    "uploadedDate",
    "date",
    "status",
    "localPath",
    "webUrl",
    "downloadUrl",
    "lastFetchedDateTime",
]

STATUS_PENDING = "pending"
STATUS_DOWNLOADED = "downloaded"
STATUS_FAILED = "failed"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def safe_name(name: str, *, fallback: str = "file") -> str:
    """Make a string safe to use as a single path segment."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (name or "").strip())
    cleaned = cleaned.strip(". ")
    return cleaned[:180] or fallback


def make_id(urn: str, filename: str) -> str:
    """Stable per-file identifier. An evidence page may carry several files."""
    return f"{urn}#{filename}"


def new_record(item, file_ref) -> dict[str, Any]:
    """Build a catalogue record from a parsed evidence item and one of its files."""
    filename = safe_name(file_ref.filename, fallback=f"{item.urn or 'item'}.bin")
    fields = dict(item.fields)
    return {
        "id": make_id(item.urn, filename),
        "parentItemId": item.urn,
        "name": filename,
        "title": item.title,
        "webUrl": item.web_url,
        "downloadUrl": file_ref.url,
        "linkText": file_ref.link_text,
        "size": None,
        "eTag": None,
        "createdDateTime": fields.get("date"),
        "lastModifiedDateTime": None,
        "file": {"mimeType": None, "extension": None, "hashes": {"sha256": None}},
        "listItem": {"fields": {"urn": item.urn, **fields}},
        "status": STATUS_PENDING,
        "localPath": None,
        "lastFetchedDateTime": None,
        "error": None,
    }


def flatten(record: dict[str, Any]) -> dict[str, Any]:
    """Project a nested record onto the flat CSV columns."""
    file_info = record.get("file") or {}
    fields = (record.get("listItem") or {}).get("fields") or {}
    return {
        "id": record.get("id"),
        "parentItemId": record.get("parentItemId"),
        "name": record.get("name"),
        "title": record.get("title"),
        "extension": file_info.get("extension"),
        "mimeType": file_info.get("mimeType"),
        "size": record.get("size"),
        "sha256": (file_info.get("hashes") or {}).get("sha256"),
        "phase": fields.get("phase"),
        "evidenceType": fields.get("evidenceType"),
        "evidenceCategory": fields.get("evidenceCategory"),
        "witness": fields.get("witness"),
        "uploadedDate": fields.get("uploadedDate"),
        "date": fields.get("date"),
        "status": record.get("status"),
        "localPath": record.get("localPath"),
        "webUrl": record.get("webUrl"),
        "downloadUrl": record.get("downloadUrl"),
        "lastFetchedDateTime": record.get("lastFetchedDateTime"),
    }


def _atomic_write(path: Path, write) -> None:
    """Write via a temp file in the same directory, then rename over the target."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            write(handle)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def load_catalog(path: Path) -> dict[str, dict[str, Any]]:
    """Read catalog.jsonl into an id-keyed dict. Bad lines are skipped."""
    records: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return records
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            record_id = record.get("id")
            if record_id:
                records[record_id] = record
    return records


def save_catalog(path: Path, records: Iterable[dict[str, Any]]) -> None:
    ordered = sorted(records, key=lambda r: (r.get("parentItemId") or "", r.get("name") or ""))

    def write_jsonl(handle) -> None:
        for record in ordered:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    _atomic_write(path, write_jsonl)


def save_csv(path: Path, records: Iterable[dict[str, Any]]) -> None:
    ordered = sorted(records, key=lambda r: (r.get("parentItemId") or "", r.get("name") or ""))

    def write_csv(handle) -> None:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for record in ordered:
            writer.writerow(flatten(record))

    _atomic_write(path, write_csv)


def save_item_metadata(metadata_dir: Path, records: Iterable[dict[str, Any]]) -> int:
    """Write one JSON file per evidence item, grouping its files together."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        grouped.setdefault(record.get("parentItemId") or "UNKNOWN", []).append(record)

    metadata_dir.mkdir(parents=True, exist_ok=True)
    for urn, item_records in grouped.items():
        first = item_records[0]
        payload = {
            "id": urn,
            "title": first.get("title"),
            "webUrl": first.get("webUrl"),
            "listItem": first.get("listItem"),
            "files": [
                {
                    "id": r.get("id"),
                    "name": r.get("name"),
                    "size": r.get("size"),
                    "file": r.get("file"),
                    "downloadUrl": r.get("downloadUrl"),
                    "localPath": r.get("localPath"),
                    "status": r.get("status"),
                }
                for r in sorted(item_records, key=lambda r: r.get("name") or "")
            ],
        }
        _atomic_write(
            metadata_dir / f"{safe_name(urn, fallback='item')}.json",
            lambda handle, payload=payload: json.dump(payload, handle, ensure_ascii=False, indent=2),
        )
    return len(grouped)


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    _atomic_write(path, lambda handle: json.dump(state, handle, ensure_ascii=False, indent=2))
