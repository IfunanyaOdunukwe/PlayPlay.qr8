"""Command line interface."""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

from pohi_connector import __version__, catalog, detail, filters, fetcher, listing, views
from pohi_connector.config import Config, load_config
from pohi_connector.http import Client, FetchError, check_robots

log = logging.getLogger("pohi_connector")


def _build_client(config: Config) -> Client:
    return Client(
        config.http.resolved_user_agent(),
        delay=config.http.delay_seconds,
        timeout=config.http.timeout_seconds,
        max_retries=config.http.max_retries,
    )


def _preflight(client: Client, config: Config) -> None:
    """Refuse to crawl anything robots.txt puts off limits."""
    if not config.http.obey_robots:
        log.warning("robots.txt checking is disabled in config.")
        return
    reason = check_robots(client, config.base_url, config.listing_path, config.http.resolved_user_agent())
    if reason:
        raise SystemExit(
            f"Refusing to crawl: {reason}.\n"
            "Set obey_robots = false in config.toml only if you have permission to proceed."
        )


def _discover_filters(client: Client, config: Config) -> dict[str, filters.ExposedFilter]:
    html = client.get_html(config.listing_url)
    return filters.discover(html)


def _resolve_params(client: Client, config: Config) -> dict[str, str]:
    if not config.filters:
        return {}
    discovered = _discover_filters(client, config)
    if not discovered:
        raise SystemExit(
            "Could not find any exposed filters on the listing page, but config.toml "
            "asks for filters. Run `filters` to inspect, or clear the [filters] section."
        )
    try:
        params = filters.build_params(config.filters, discovered)
    except ValueError as exc:
        raise SystemExit(f"Filter problem: {exc}") from exc
    log.info("Filters resolved to: %s", params)
    return params


def _save_catalog(config: Config, records: dict[str, dict[str, Any]]) -> None:
    values = list(records.values())
    catalog.save_catalog(config.catalog_path, values)
    catalog.save_csv(config.catalog_csv_path, values)
    catalog.save_item_metadata(config.metadata_dir, values)


# --------------------------------------------------------------------------- commands


def cmd_filters(config: Config, args: argparse.Namespace) -> int:
    with _build_client(config) as client:
        _preflight(client, config)
        discovered = _discover_filters(client, config)
    print(filters.describe(discovered))
    if config.filters:
        print("\nYour configured filters resolve to:")
        try:
            for param, value in filters.build_params(config.filters, discovered).items():
                print(f"  {param} = {value}")
        except ValueError as exc:
            print(f"  ERROR: {exc}")
            return 1
    return 0


def cmd_crawl(config: Config, args: argparse.Namespace) -> int:
    fixtures_dir = Path(args.save_fixtures) if args.save_fixtures else None
    if fixtures_dir:
        fixtures_dir.mkdir(parents=True, exist_ok=True)

    records = catalog.load_catalog(config.catalog_path)
    known_before = len(records)
    max_items = args.limit if args.limit is not None else config.max_items

    with _build_client(config) as client:
        _preflight(client, config)
        params = _resolve_params(client, config)

        def on_page(index: int, url: str, html: str) -> None:
            log.info("Listing page %d: %s", index + 1, url)
            if fixtures_dir and index == 0:
                (fixtures_dir / "listing_page.html").write_text(html, encoding="utf-8")

        items = 0
        saved_detail_fixture = False
        for ref in listing.crawl_listing(
            client.get_html,
            config.listing_url,
            params,
            max_pages=config.max_pages,
            max_items=max_items,
            on_page=on_page,
        ):
            try:
                html = client.get_html(ref.url)
            except FetchError as exc:
                log.warning("Could not fetch %s: %s", ref.url, exc)
                continue

            if fixtures_dir and not saved_detail_fixture:
                (fixtures_dir / "detail_page.html").write_text(html, encoding="utf-8")
                saved_detail_fixture = True

            item = detail.parse_detail(html, ref.url)
            if not item.urn:
                item.urn = ref.urn
            if not item.title:
                item.title = ref.title
            if not item.files:
                log.warning("No files found on %s", ref.url)
                continue

            for file_ref in item.files:
                record = catalog.new_record(item, file_ref)
                existing = records.get(record["id"])
                if existing:
                    # Keep download state; refresh metadata, which may have changed.
                    for key in ("title", "webUrl", "downloadUrl", "listItem", "linkText"):
                        existing[key] = record[key]
                else:
                    records[record["id"]] = record
            items += 1
            if items % 25 == 0:
                log.info("Crawled %d evidence items (%d files catalogued)", items, len(records))

    _save_catalog(config, records)
    print(
        f"Crawled {items} evidence items. "
        f"Catalogue holds {len(records)} files ({len(records) - known_before} new).\n"
        f"  {config.catalog_path}\n  {config.catalog_csv_path}"
    )
    return 0


def cmd_sync(config: Config, args: argparse.Namespace) -> int:
    records = catalog.load_catalog(config.catalog_path)
    if not records:
        print("Catalogue is empty. Run `crawl` first.", file=sys.stderr)
        return 1

    pending = [
        record
        for record in records.values()
        if args.force or record.get("status") != catalog.STATUS_DOWNLOADED
    ]
    if args.retry_failed:
        pending = [r for r in pending if r.get("status") == catalog.STATUS_FAILED] or pending
    if args.limit is not None:
        pending = pending[: args.limit]

    if not pending:
        print(f"Nothing to download; all {len(records)} catalogued files are present.")
        return 0

    print(f"Downloading {len(pending)} of {len(records)} catalogued files...")
    done = 0

    def on_result(record: dict[str, Any], result: str) -> None:
        nonlocal done
        done += 1
        if done % 25 == 0 or done == len(pending):
            log.info("Progress: %d/%d", done, len(pending))

    with _build_client(config) as client:
        _preflight(client, config)
        counts = fetcher.sync(
            client,
            pending,
            config.store_dir,
            workers=config.http.workers,
            force=args.force,
            on_result=on_result,
        )

    _save_catalog(config, records)
    view_counts = views.build(config.views_dir, records.values(), config.views)

    print(
        f"Downloaded {counts['downloaded']}, unchanged {counts['unchanged']}, failed {counts['failed']}."
    )
    _print_summary(config, records, view_counts)
    return 0 if counts["failed"] == 0 else 2


def cmd_views(config: Config, args: argparse.Namespace) -> int:
    records = catalog.load_catalog(config.catalog_path)
    if not records:
        print("Catalogue is empty. Run `crawl` and `sync` first.", file=sys.stderr)
        return 1
    view_counts = views.build(config.views_dir, records.values(), config.views)
    _print_summary(config, records, view_counts)
    return 0


def cmd_verify(config: Config, args: argparse.Namespace) -> int:
    records = catalog.load_catalog(config.catalog_path)
    if not records:
        print("Catalogue is empty. Run `crawl` first.", file=sys.stderr)
        return 1
    report = fetcher.verify(records.values())
    print(
        f"Verified {len(report['ok'])} files. "
        f"missing={len(report['missing'])} corrupt={len(report['corrupt'])} "
        f"not-downloaded={len(report['unfetched'])}"
    )
    for label in ("missing", "corrupt"):
        for record_id in report[label][:20]:
            print(f"  {label}: {record_id}")
    return 0 if not report["missing"] and not report["corrupt"] else 2


def cmd_run(config: Config, args: argparse.Namespace) -> int:
    status = cmd_crawl(config, args)
    if status != 0:
        return status
    # --limit on `run` caps evidence items during the crawl; the follow-on sync
    # should then fetch everything that crawl catalogued, not re-apply the cap.
    args.limit = None
    return cmd_sync(config, args)


def _print_summary(config: Config, records: dict[str, dict[str, Any]], view_counts: dict[str, int]) -> None:
    tally = views.summarise_formats(records.values())
    total = sum(tally.values())
    print(f"\nContent store: {config.store_dir}  ({total} files)")
    if tally:
        print("Formats:")
        for extension, count in tally.items():
            print(f"  {extension:<8} {count}")
    for view_name, count in view_counts.items():
        print(f"View {view_name}: {count} files under {config.views_dir / view_name}")


COMMANDS = {
    "filters": cmd_filters,
    "crawl": cmd_crawl,
    "sync": cmd_sync,
    "views": cmd_views,
    "verify": cmd_verify,
    "run": cmd_run,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pohi_connector",
        description="Pull evidence documents from the Post Office Horizon IT Inquiry archive.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-c", "--config", type=Path, default=None, help="Path to config.toml")
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug-level logging")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Override the output directory")

    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("filters", help="Show the filters available on the listing page")

    crawl = subparsers.add_parser("crawl", help="Walk the listing and catalogue evidence (no downloads)")
    crawl.add_argument("--limit", type=int, default=None, help="Stop after N evidence items")
    crawl.add_argument("--save-fixtures", metavar="DIR", default=None, help="Save raw HTML for tests")

    sync = subparsers.add_parser("sync", help="Download catalogued files that are not already present")
    sync.add_argument("--limit", type=int, default=None, help="Download at most N files")
    sync.add_argument("--force", action="store_true", help="Re-download even if already present")
    sync.add_argument("--retry-failed", action="store_true", help="Retry only previously failed files")

    subparsers.add_parser("views", help="Rebuild the derived views from the catalogue")
    subparsers.add_parser("verify", help="Re-hash the content store and report drift")

    run = subparsers.add_parser("run", help="crawl, then sync, then build views")
    run.add_argument("--limit", type=int, default=None, help="Stop after N evidence items")
    run.add_argument("--save-fixtures", metavar="DIR", default=None, help="Save raw HTML for tests")
    run.add_argument("--force", action="store_true", help="Re-download even if already present")
    run.add_argument("--retry-failed", action="store_true", help="Retry only previously failed files")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )

    try:
        config = load_config(args.config)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 1

    if args.output is not None:
        config = Config(**{**config.__dict__, "output_dir": args.output})

    # argparse only defines these on some subcommands; fill in the rest.
    for attribute, default in (
        ("limit", None), ("save_fixtures", None), ("force", False), ("retry_failed", False),
    ):
        if not hasattr(args, attribute):
            setattr(args, attribute, default)

    config.output_dir.mkdir(parents=True, exist_ok=True)
    config.state_dir.mkdir(parents=True, exist_ok=True)

    try:
        status = COMMANDS[args.command](config, args)
    except KeyboardInterrupt:
        print("\nInterrupted. Progress is saved; re-run to resume.", file=sys.stderr)
        return 130
    except FetchError as exc:
        print(f"Network error: {exc}", file=sys.stderr)
        return 1

    catalog.save_state(
        config.state_path,
        {
            "lastRun": catalog.now_iso(),
            "command": args.command,
            "listingUrl": config.listing_url,
            "filters": config.filters,
            "version": __version__,
        },
    )
    return status
