from pathlib import Path

import pytest

from pohi_connector import catalog, views


def make_record(tmp_path: Path, urn: str, name: str, extension: str, phase: str) -> dict:
    path = tmp_path / "store" / urn / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"content of " + name.encode())
    return {
        "id": catalog.make_id(urn, name),
        "parentItemId": urn,
        "name": name,
        "title": f"{urn} - Something",
        "status": catalog.STATUS_DOWNLOADED,
        "localPath": str(path),
        "file": {"extension": extension, "mimeType": "x", "hashes": {"sha256": "abc"}},
        "listItem": {"fields": {"urn": urn, "phase": phase, "evidenceType": "Document"}},
    }


@pytest.fixture
def records(tmp_path):
    return [
        make_record(tmp_path, "POL00458421", "a.pdf", "pdf", "Phase 2 Horizon IT System"),
        make_record(tmp_path, "FUJ00121975", "b.pdf", "pdf", "Phase 2 Horizon IT System"),
        make_record(tmp_path, "WITN02850100", "c.xlsx", "xlsx", "Phase 3 Operation of Horizon"),
    ]


def test_by_format_view_buckets_files_by_extension(tmp_path, records):
    counts = views.build(tmp_path / "views", records, ["by-format"])
    assert counts["by-format"] == 3
    root = tmp_path / "views" / "by-format"
    assert sorted(p.name for p in root.iterdir()) == ["pdf", "xlsx"]
    assert len(list((root / "pdf").iterdir())) == 2
    assert (root / "xlsx" / "WITN02850100__c.xlsx").exists()


def test_view_entries_are_hardlinks_not_copies(tmp_path, records):
    """The whole point: format organisation must not double the disk usage."""
    views.build(tmp_path / "views", records, ["by-format"])
    source = Path(records[0]["localPath"])
    linked = tmp_path / "views" / "by-format" / "pdf" / "POL00458421__a.pdf"
    assert linked.stat().st_ino == source.stat().st_ino
    assert source.stat().st_nlink == 2


def test_filenames_are_prefixed_so_items_cannot_collide(tmp_path):
    records = [
        make_record(tmp_path, "POL00000001", "minutes.pdf", "pdf", "Phase 2 Horizon IT System"),
        make_record(tmp_path, "POL00000002", "minutes.pdf", "pdf", "Phase 2 Horizon IT System"),
    ]
    views.build(tmp_path / "views", records, ["by-format"])
    assert len(list((tmp_path / "views" / "by-format" / "pdf").iterdir())) == 2


def test_by_phase_view(tmp_path, records):
    views.build(tmp_path / "views", records, ["by-phase"])
    root = tmp_path / "views" / "by-phase"
    assert sorted(p.name for p in root.iterdir()) == [
        "phase-2-horizon-it-system",
        "phase-3-operation-of-horizon",
    ]


def test_views_are_rebuilt_from_scratch(tmp_path, records):
    """A stale entry from a previous run must not survive a rebuild."""
    views.build(tmp_path / "views", records, ["by-format"])
    stale = tmp_path / "views" / "by-format" / "pdf" / "STALE__old.pdf"
    stale.write_bytes(b"left over")
    views.build(tmp_path / "views", records, ["by-format"])
    assert not stale.exists()


def test_undownloaded_records_are_skipped(tmp_path, records):
    records[0]["status"] = catalog.STATUS_PENDING
    counts = views.build(tmp_path / "views", records, ["by-format"])
    assert counts["by-format"] == 2


def test_missing_extension_lands_in_unsorted(tmp_path, records):
    records[0]["file"]["extension"] = None
    views.build(tmp_path / "views", records, ["by-format"])
    assert (tmp_path / "views" / "by-format" / views.UNSORTED).exists()


def test_summarise_formats_counts_by_extension(records):
    assert views.summarise_formats(records) == {"pdf": 2, "xlsx": 1}
