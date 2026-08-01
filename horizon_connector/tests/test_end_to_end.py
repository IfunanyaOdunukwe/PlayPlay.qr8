"""End-to-end run against a local stand-in for the inquiry site.

Exercises the real HTTP client, pager, parser, downloader and view builder --
everything except the remote host, which we cannot reach from a test.
"""
from __future__ import annotations

import csv
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from pohi_connector import cli

FIXTURES = Path(__file__).parent / "fixtures"

PDF_BYTES = b"%PDF-1.7\n" + b"minutes " * 64 + b"\n%%EOF"
OLE_BYTES = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512


def _ooxml(kind: str) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(f"{kind}/document.xml", "<document/>")
    return buffer.getvalue()


# urn -> (slug, phase, [(filename, bytes, content_type)])
ITEMS = {
    "POL00458421": (
        "pol00458421-pol-board-meeting-minutes",
        "Phase 2 Horizon IT System",
        [
            ("POL00458421.pdf", PDF_BYTES, "application/pdf"),
            ("POL00458421_annex.xlsx", _ooxml("xl"), "application/octet-stream"),
        ],
    ),
    "FUJ00121975": (
        "fuj00121975-horizon-known-error-log",
        "Phase 2 Horizon IT System",
        [("FUJ00121975.docx", _ooxml("word"), "application/octet-stream")],
    ),
    "WITN02850100": (
        "witn02850100-david-farry-witness-statement",
        "Phase 2 Horizon IT System",
        # Served with a wrong Content-Type on purpose: the bytes must win.
        [("WITN02850100.pdf", PDF_BYTES, "text/plain")],
    ),
    "POL00029123": (
        "pol00029123-post-office-correspondence-pack",
        "Phase 2 Horizon IT System",
        [("POL00029123.msg", OLE_BYTES, "application/vnd.ms-outlook")],
    ),
    "WITN09020200": (
        "witn09020200-julie-kay-second-witness-statement",
        "Phase 2 Horizon IT System",
        [("WITN09020200.pdf", PDF_BYTES, "application/pdf")],
    ),
}
SLUG_TO_URN = {slug: urn for urn, (slug, _, _) in ITEMS.items()}

DETAIL_TEMPLATE = """<!DOCTYPE html><html><body>
<article>
  <h1>{urn} - Evidence Item</h1>
  <div class="field field--name-field-phase">
    <div class="field__label">Phase</div><div class="field__item">{phase}</div>
  </div>
  <div class="field field--name-field-evidence-type">
    <div class="field__label">Evidence type</div><div class="field__item">Document</div>
  </div>
  <div class="field field--name-field-files">
    <div class="field__label">Documents</div>
    {files}
  </div>
  <img src="/sites/default/files/styles/thumbnail/public/preview.png" alt="">
</article></body></html>"""

FILE_TEMPLATE = (
    '<div class="field__item"><span class="file file--mime-x">'
    '<a href="/sites/default/files/2024-10/{name}">{name}</a></span></div>'
)


class Handler(BaseHTTPRequestHandler):
    requests: list[str] = []
    robots: bytes = b"User-agent: *\nDisallow: /admin\n"

    def log_message(self, *args):  # keep pytest output clean
        pass

    def _send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", f'"{hash(body) & 0xFFFFFFFF:x}"')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        Handler.requests.append(self.path)
        parsed = urlparse(self.path)
        path, query = parsed.path, parse_qs(parsed.query)

        if path == "/robots.txt":
            return self._send(Handler.robots, "text/plain")

        if path == "/evidence/all-evidence":
            page = int(query.get("page", ["0"])[0])
            if page == 0:
                body = (FIXTURES / "listing_page.html").read_bytes()
            elif page == 1:
                body = (FIXTURES / "listing_page_2.html").read_bytes()
            else:
                body = b"<html><body><div class='view-content'></div></body></html>"
            return self._send(body, "text/html; charset=utf-8")

        if path.startswith("/evidence/"):
            urn = SLUG_TO_URN.get(path.rsplit("/", 1)[-1])
            if urn is None:
                return self._send(b"not found", "text/plain", 404)
            slug, phase, files = ITEMS[urn]
            html = DETAIL_TEMPLATE.format(
                urn=urn,
                phase=phase,
                files="\n".join(FILE_TEMPLATE.format(name=name) for name, _, _ in files),
            )
            return self._send(html.encode(), "text/html; charset=utf-8")

        if path.startswith("/sites/default/files/"):
            name = path.rsplit("/", 1)[-1]
            for _, _, files in ITEMS.values():
                for filename, body, content_type in files:
                    if filename == name:
                        return self._send(body, content_type)
            return self._send(b"not found", "text/plain", 404)

        self._send(b"not found", "text/plain", 404)


@pytest.fixture
def site():
    Handler.requests = []
    Handler.robots = b"User-agent: *\nDisallow: /admin\n"
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def config_file(tmp_path, site, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    path = tmp_path / "config.toml"
    path.write_text(
        f"""
[site]
base_url = "{site}"
listing_path = "/evidence/all-evidence"

[filters]
"Phase" = "Phase 2 Horizon IT System"

[output]
dir = "output"
views = ["by-format", "by-phase"]

[http]
contact = "tests@example.com"
workers = 2
delay_seconds = 0.0
""",
        encoding="utf-8",
    )
    return path


def run(config_file: Path, *args: str) -> int:
    return cli.main(["--config", str(config_file), *args])


def read_catalog(tmp_path: Path) -> list[dict]:
    lines = (tmp_path / "output" / "catalog.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_full_run_downloads_organises_and_verifies(tmp_path, config_file):
    assert run(config_file, "run") == 0

    records = read_catalog(tmp_path)
    assert len(records) == 6  # 5 evidence items, one of which has two files
    assert all(r["status"] == "downloaded" for r in records)

    # Every file is on disk under its evidence URN, with a hash recorded.
    store = tmp_path / "output" / "store"
    assert (store / "POL00458421" / "POL00458421.pdf").read_bytes() == PDF_BYTES
    assert all(r["file"]["hashes"]["sha256"] for r in records)

    # Formats are resolved from the bytes, not the URL or the Content-Type.
    by_id = {r["id"]: r for r in records}
    assert by_id["POL00458421#POL00458421_annex.xlsx"]["file"]["extension"] == "xlsx"
    assert by_id["FUJ00121975#FUJ00121975.docx"]["file"]["extension"] == "docx"
    assert by_id["POL00029123#POL00029123.msg"]["file"]["extension"] == "msg"
    # Served as text/plain, but it is really a PDF.
    assert by_id["WITN02850100#WITN02850100.pdf"]["file"]["extension"] == "pdf"

    assert run(config_file, "verify") == 0


def test_filters_are_applied_to_every_listing_request(config_file):
    run(config_file, "crawl")
    listing_requests = [p for p in Handler.requests if p.startswith("/evidence/all-evidence")]
    # The first request is filter discovery, which must be unfiltered in order
    # to read the form. Every request after it carries the resolved filter.
    assert listing_requests[0] == "/evidence/all-evidence"
    crawl_requests = listing_requests[1:]
    assert crawl_requests, "the listing was never crawled"
    assert all("field_phase_target_id=33" in path for path in crawl_requests)
    assert any("page=1" in path for path in crawl_requests), "pagination did not happen"


def test_by_format_view_groups_the_corpus_by_file_type(tmp_path, config_file):
    run(config_file, "run")
    by_format = tmp_path / "output" / "views" / "by-format"
    assert sorted(p.name for p in by_format.iterdir()) == ["docx", "msg", "pdf", "xlsx"]
    assert len(list((by_format / "pdf").iterdir())) == 3

    # Hardlinked, so the view costs no additional disk space.
    linked = by_format / "pdf" / "POL00458421__POL00458421.pdf"
    assert linked.stat().st_ino == (tmp_path / "output" / "store" / "POL00458421" / "POL00458421.pdf").stat().st_ino


def test_catalog_csv_is_pivotable_by_format(tmp_path, config_file):
    run(config_file, "run")
    with (tmp_path / "output" / "catalog.csv").open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 6
    assert {row["extension"] for row in rows} == {"pdf", "xlsx", "docx", "msg"}
    assert all(row["phase"] == "Phase 2 Horizon IT System" for row in rows)


def test_per_item_metadata_is_written(tmp_path, config_file):
    run(config_file, "run")
    payload = json.loads((tmp_path / "output" / "metadata" / "POL00458421.json").read_text())
    assert payload["id"] == "POL00458421"
    assert len(payload["files"]) == 2
    assert payload["listItem"]["fields"]["phase"] == "Phase 2 Horizon IT System"


def test_second_sync_downloads_nothing(tmp_path, config_file):
    run(config_file, "run")
    before = len(Handler.requests)
    assert run(config_file, "sync") == 0
    downloads = [p for p in Handler.requests[before:] if p.startswith("/sites/")]
    assert downloads == [], "already-present files must not be re-downloaded"


def test_crawl_limit_stops_early(tmp_path, config_file):
    assert run(config_file, "crawl", "--limit", "2") == 0
    records = read_catalog(tmp_path)
    assert {r["parentItemId"] for r in records} == {"POL00458421", "FUJ00121975"}


def test_sync_limit_downloads_a_smoke_test_batch(tmp_path, config_file):
    run(config_file, "crawl")
    assert run(config_file, "sync", "--limit", "3") == 0
    records = read_catalog(tmp_path)
    assert sum(1 for r in records if r["status"] == "downloaded") == 3


def test_run_limit_caps_evidence_items_not_files(tmp_path, config_file):
    """POL00458421 carries two files; --limit 1 must fetch both, not one."""
    assert run(config_file, "run", "--limit", "1") == 0
    records = read_catalog(tmp_path)
    assert len(records) == 2
    assert all(r["status"] == "downloaded" for r in records)


def test_interrupted_run_resumes(tmp_path, config_file):
    run(config_file, "crawl")
    run(config_file, "sync", "--limit", "2")
    assert run(config_file, "sync") == 0
    assert all(r["status"] == "downloaded" for r in read_catalog(tmp_path))


def test_filters_command_reports_the_discovered_form(config_file, capsys):
    assert run(config_file, "filters") == 0
    output = capsys.readouterr().out
    assert "Phase" in output
    assert "field_phase_target_id" in output
    assert "Phase 2 Horizon IT System" in output
    assert "field_phase_target_id = 33" in output


def test_robots_disallow_stops_the_crawl_before_any_request(tmp_path, config_file):
    Handler.robots = b"User-agent: *\nDisallow: /evidence\n"
    with pytest.raises(SystemExit) as excinfo:
        run(config_file, "crawl")
    assert "Refusing to crawl" in str(excinfo.value)
    assert not [p for p in Handler.requests if p.startswith("/sites/")]
    assert not (tmp_path / "output" / "catalog.jsonl").exists()


def test_bad_filter_value_fails_loudly_instead_of_scraping_everything(tmp_path, site, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")
    config = tmp_path / "config.toml"
    config.write_text(
        f'[site]\nbase_url = "{site}"\n\n[filters]\n"Phase" = "Phase 99 Nonexistent"\n\n'
        f'[output]\ndir = "output"\n\n[http]\ndelay_seconds = 0.0\n',
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--config", str(config), "crawl"])
    assert "Phase 2 Horizon IT System" in str(excinfo.value)
