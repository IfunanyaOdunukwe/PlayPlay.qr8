"""Downloading: conditional, resumable, hashed, and honest about formats."""
from __future__ import annotations

import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Iterable

from pohi_connector import formats
from pohi_connector.catalog import STATUS_DOWNLOADED, STATUS_FAILED, now_iso, safe_name
from pohi_connector.http import Client, FetchError

log = logging.getLogger(__name__)

CHUNK_SIZE = 64 * 1024
HEAD_SIZE = 8192

RESULT_DOWNLOADED = "downloaded"
RESULT_UNCHANGED = "unchanged"
RESULT_FAILED = "failed"


def target_path(store_dir: Path, record: dict[str, Any]) -> Path:
    urn = safe_name(record.get("parentItemId") or "UNKNOWN", fallback="UNKNOWN")
    name = safe_name(record.get("name") or "download", fallback="download")
    return store_dir / urn / name


def _already_present(path: Path, record: dict[str, Any]) -> bool:
    """True when the stored file matches what the catalogue says we fetched."""
    if record.get("status") != STATUS_DOWNLOADED or not path.exists():
        return False
    if not (record.get("file") or {}).get("hashes", {}).get("sha256"):
        return False
    expected = record.get("size")
    return expected is None or path.stat().st_size == expected


def download_one(
    client: Client,
    record: dict[str, Any],
    store_dir: Path,
    *,
    force: bool = False,
) -> str:
    """Fetch one file, updating `record` in place. Returns a result constant."""
    path = target_path(store_dir, record)

    if not force and _already_present(path, record):
        return RESULT_UNCHANGED

    headers: dict[str, str] = {}
    if not force:
        # Ask the server whether anything actually changed before pulling bytes.
        if record.get("eTag"):
            headers["If-None-Match"] = record["eTag"]
        if record.get("lastModifiedDateTime") and path.exists():
            headers["If-Modified-Since"] = record["lastModifiedDateTime"]

    url = record["downloadUrl"]
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")

    try:
        with client.stream(url, headers=headers) as response:
            if response.status_code == 304:
                record["lastFetchedDateTime"] = now_iso()
                return RESULT_UNCHANGED
            if not response.ok:
                raise FetchError(f"HTTP {response.status_code}")

            digest = hashlib.sha256()
            head = b""
            size = 0
            with part.open("wb") as handle:
                for chunk in response.iter_content(CHUNK_SIZE):
                    if not chunk:
                        continue
                    handle.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                    if len(head) < HEAD_SIZE:
                        head += chunk[: HEAD_SIZE - len(head)]

            if size == 0:
                raise FetchError("empty response body")

            extension, mime = formats.resolve(url, response.headers.get("Content-Type"), head)
            if extension == "html":
                # A document URL that returns a web page is an error page, a
                # login wall, or a WAF challenge -- not evidence.
                raise FetchError("server returned an HTML page instead of a document")

            part.replace(path)
            record.update(
                size=size,
                eTag=response.headers.get("ETag"),
                lastModifiedDateTime=response.headers.get("Last-Modified") or record.get("lastModifiedDateTime"),
                status=STATUS_DOWNLOADED,
                localPath=str(path),
                lastFetchedDateTime=now_iso(),
                error=None,
            )
            record["file"] = {"mimeType": mime, "extension": extension, "hashes": {"sha256": digest.hexdigest()}}
            return RESULT_DOWNLOADED

    except (FetchError, OSError) as exc:
        part.unlink(missing_ok=True)
        record["status"] = STATUS_FAILED
        record["error"] = str(exc)
        record["lastFetchedDateTime"] = now_iso()
        log.warning("Failed %s (%s): %s", record.get("id"), url, exc)
        return RESULT_FAILED


def sync(
    client: Client,
    records: Iterable[dict[str, Any]],
    store_dir: Path,
    *,
    workers: int = 2,
    force: bool = False,
    on_result: Callable[[dict[str, Any], str], None] | None = None,
) -> dict[str, int]:
    """Download many files in parallel. Pacing is enforced by the shared client."""
    records = list(records)
    counts = {RESULT_DOWNLOADED: 0, RESULT_UNCHANGED: 0, RESULT_FAILED: 0}
    if not records:
        return counts

    store_dir.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {
            pool.submit(download_one, client, record, store_dir, force=force): record
            for record in records
        }
        for future in as_completed(futures):
            record = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # a bug in our own code, not an HTTP failure
                log.exception("Unexpected error downloading %s", record.get("id"))
                record["status"] = STATUS_FAILED
                record["error"] = repr(exc)
                result = RESULT_FAILED
            counts[result] += 1
            if on_result is not None:
                on_result(record, result)
    return counts


def verify(records: Iterable[dict[str, Any]]) -> dict[str, list[str]]:
    """Re-hash the store and report anything missing, altered or never fetched."""
    report: dict[str, list[str]] = {"missing": [], "corrupt": [], "unfetched": [], "ok": []}
    for record in records:
        record_id = record.get("id") or "?"
        if record.get("status") != STATUS_DOWNLOADED or not record.get("localPath"):
            report["unfetched"].append(record_id)
            continue
        path = Path(record["localPath"])
        if not path.exists():
            report["missing"].append(record_id)
            continue
        expected = (record.get("file") or {}).get("hashes", {}).get("sha256")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
                digest.update(chunk)
        if expected and digest.hexdigest() != expected:
            report["corrupt"].append(record_id)
        else:
            report["ok"].append(record_id)
    return report
