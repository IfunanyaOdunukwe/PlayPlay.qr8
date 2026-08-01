"""Derived views over the content store.

A SharePoint library does not physically folder its documents by file type -- it
stores them flat and lets you group a view by a column. We do the same: `store/`
holds one copy of every byte, and each view is a tree of hardlinks into it. A
view costs no extra disk, and can be deleted and rebuilt from the catalogue at
any time without re-downloading anything.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any, Callable, Iterable

from pohi_connector.catalog import STATUS_DOWNLOADED, safe_name

log = logging.getLogger(__name__)

UNSORTED = "_unsorted"


def slug(value: str | None) -> str:
    """Fold a metadata value into a directory name."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return cleaned[:80] or UNSORTED


def _bucket_by_format(record: dict[str, Any]) -> str:
    return ((record.get("file") or {}).get("extension") or UNSORTED).lower()


def _bucket_by_field(field: str) -> Callable[[dict[str, Any]], str]:
    def bucket(record: dict[str, Any]) -> str:
        fields = (record.get("listItem") or {}).get("fields") or {}
        return slug(fields.get(field))

    return bucket


VIEW_BUCKETS: dict[str, Callable[[dict[str, Any]], str]] = {
    "by-format": _bucket_by_format,
    "by-phase": _bucket_by_field("phase"),
    "by-type": _bucket_by_field("evidenceType"),
}


def _link(source: Path, destination: Path) -> None:
    """Hardlink, degrading to symlink then copy if the filesystem objects."""
    if destination.exists() or destination.is_symlink():
        destination.unlink()
    try:
        os.link(source, destination)
        return
    except OSError:
        pass
    try:
        destination.symlink_to(source.resolve())
        return
    except OSError:
        shutil.copy2(source, destination)


def build(views_dir: Path, records: Iterable[dict[str, Any]], view_names: Iterable[str]) -> dict[str, int]:
    """(Re)build the named views. Each is emptied first so it always matches the catalogue."""
    records = [r for r in records if r.get("status") == STATUS_DOWNLOADED and r.get("localPath")]
    counts: dict[str, int] = {}

    for view_name in view_names:
        bucket_of = VIEW_BUCKETS.get(view_name)
        if bucket_of is None:
            log.warning("Skipping unknown view %r", view_name)
            continue

        view_root = views_dir / view_name
        if view_root.exists():
            shutil.rmtree(view_root)
        view_root.mkdir(parents=True, exist_ok=True)

        linked = 0
        for record in records:
            source = Path(record["localPath"])
            if not source.exists():
                continue
            bucket_dir = view_root / safe_name(bucket_of(record), fallback=UNSORTED)
            bucket_dir.mkdir(parents=True, exist_ok=True)
            # Prefix with the URN so files from different items never collide.
            name = f"{record.get('parentItemId') or 'UNKNOWN'}__{record.get('name') or source.name}"
            _link(source, bucket_dir / safe_name(name, fallback=source.name))
            linked += 1

        counts[view_name] = linked
        log.info("Built view %s: %d files", view_name, linked)

    return counts


def summarise_formats(records: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Count downloaded files per format, for the run summary."""
    tally: dict[str, int] = {}
    for record in records:
        if record.get("status") != STATUS_DOWNLOADED:
            continue
        tally[_bucket_by_format(record)] = tally.get(_bucket_by_format(record), 0) + 1
    return dict(sorted(tally.items(), key=lambda kv: (-kv[1], kv[0])))
