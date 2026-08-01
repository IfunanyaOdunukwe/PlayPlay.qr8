# Post Office Horizon Inquiry evidence connector

Bulk-downloads evidence documents from the [Post Office Horizon IT Inquiry](https://www.postofficehorizoninquiry.org.uk/evidence/all-evidence)
archive, filtered the same way you would filter them in the browser, and organises the
result by file format.

It is built like an enterprise content connector rather than a scraper: documents land
in a flat content store keyed by their URN, all the descriptive data lives in a
catalogue alongside it, and the format folders you actually browse are a **derived
view** built from that catalogue. Re-running is incremental — it fetches only what is
new or changed.

## Why it is shaped this way

A SharePoint document library does not physically sort files into folders by type. It
stores them flat and lets you *group a view* by a column. Copying that model means:

- **Re-cutting the corpus is free.** Want it by phase instead of by format? Rebuild the
  view. No re-downloading, no second copy on disk.
- **Views cost no disk space.** They are hardlinks into the single stored copy.
- **Re-runs are cheap.** Conditional requests (`If-None-Match` / `If-Modified-Since`)
  plus stored hashes mean a second run downloads nothing.
- **Interruptions are survivable.** The catalogue is the resume point. Kill it at
  document 800 of 1,200 and re-run; it picks up where it stopped.

## Requirements

- Python 3.11 or newer (needs `tomllib`)
- Roughly 3 GB of free disk for a Phase 2 run; ~10-20 GB for the full archive

All dependencies are pure Python or ship prebuilt Apple Silicon wheels, so nothing
compiles on an M1.

## Setup (macOS, Apple Silicon)

```bash
cd horizon_connector
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp config.example.toml config.toml
# Edit config.toml -- at minimum set http.contact to a real email address.
```

## Usage

Always run from the `horizon_connector` directory.

```bash
# 1. See what the site's filter form actually offers. Do this first.
python -m pohi_connector filters

# 2. Inventory the evidence matching your filters -- metadata only, no downloads.
python -m pohi_connector crawl

# 3. Download a small batch first to check everything looks right.
python -m pohi_connector sync --limit 10

# 4. Download the rest.
python -m pohi_connector sync

# Or do the whole thing in one go.
python -m pohi_connector run
```

| Command | What it does |
| --- | --- |
| `filters` | Prints every filter on the listing page, its query parameter, and its options |
| `crawl` | Walks the paginated listing and catalogues every evidence item and file |
| `sync` | Downloads catalogued files that are not already present, then rebuilds views |
| `views` | Rebuilds the derived views from the catalogue |
| `verify` | Re-hashes the content store and reports anything missing or altered |
| `run` | `crawl`, then `sync`, then views |

Useful flags: `--limit N` (stop after N evidence items on `crawl`/`run`, N files on
`sync`), `--force` (re-download everything), `--retry-failed`, `--save-fixtures DIR`
(dump raw HTML for debugging), `-v` (debug logging), `-o DIR` (override output
directory).

`crawl` and `sync` are separate on purpose: you get a complete, inspectable inventory
in seconds before committing to gigabytes of downloads, and you can re-download without
re-crawling.

## Filters

Filters are written using the labels you see on the page, not query parameter names:

```toml
[filters]
"Phase" = "Phase 2 Horizon IT System"
"Evidence type" = "Witness Statement"
"Search evidence" = "Horizon"
"Evidence uploaded since" = "01/01/2020"
```

The connector reads the site's own filter form at runtime and works out which query
parameter each label maps to. That means it keeps working if the site renames its
internal parameters, and a typo produces a helpful error listing the real options
instead of silently downloading the entire archive. Unambiguous abbreviations work
(`"Phase 2"` resolves), ambiguous ones are rejected rather than guessed.

Run `python -m pohi_connector filters` to see everything available.

**On format variety:** filtering to a single phase narrows the mix of file types, since
some phases are almost entirely witness statements. Removing the `[filters]` section
crawls everything and gives the widest spread of PDF, DOCX, XLSX and MSG files.

## Output

```
output/
  store/<URN>/<filename>          # the only copy of each file
  metadata/<URN>.json             # per-item metadata
  catalog.jsonl                   # one record per file
  catalog.csv                     # same, for Excel
  views/by-format/pdf/...         # hardlinks, grouped by format
  views/by-format/xlsx/...
  state/delta.json                # last run details
```

`catalog.csv` has one row per file with `extension`, `mimeType`, `size`, `sha256`,
`phase`, `evidenceType`, `evidenceCategory`, `witness` and both URLs — sort or pivot it
in Excel to slice the corpus any way you like.

Metadata field names follow the Microsoft Graph `driveItem` shape (`id`, `name`,
`webUrl`, `file.mimeType`, `file.hashes.sha256`, `listItem.fields`), so the output maps
onto a real connector target with little translation.

Available views: `by-format` (default), `by-phase`, `by-type`. Set them in
`[output] views` and run `python -m pohi_connector views`.

### Formats are detected from the bytes

The stored extension comes from the file's magic bytes, cross-checked against the
`Content-Type` header and the URL. A PDF served from a `.doc` URL is filed as a PDF, and
a document URL that quietly returns an HTML error page is recorded as a failure rather
than saved as a corrupt file. ZIP and OLE2 containers (`docx`/`xlsx` and `doc`/`xls`/`msg`)
share one signature, so the URL extension breaks the tie.

## Being a good citizen

The archive is public, but it is a public inquiry's website, not a CDN. By default the
connector:

- reads `robots.txt` and **refuses to run** if the evidence path is disallowed, and
  slows itself to any `Crawl-delay` it finds
- sends one request per second at most, across all workers combined — adding workers
  makes the pipeline concurrent, not the site's load heavier
- identifies itself with a User-Agent containing your contact address
- backs off exponentially on `429`/`5xx` and honours `Retry-After`
- never retries a `404`

Please set `http.contact` to a real address and leave the defaults alone unless you have
a reason not to.

## Expected scale and runtime

| | Phase 2 only | Whole archive |
| --- | --- | --- |
| Evidence items | ~1,000-1,500 | ~5,000+ |
| Disk | ~2-3 GB | ~10-20 GB |
| Runtime on an M1 | ~30-60 min | ~2-4 hours |

Runtime is dominated by the 1-second politeness delay, not by your machine.

## Running it on AWS instead

**Recommendation: run it on the MacBook.** The work is I/O-bound and deliberately rate
limited, so a cloud machine finishes in the same hour a laptop does. AWS costs pennies,
but it buys nothing here unless you want the scrape running on a schedule without your
laptop being awake.

Figures below are on-demand, `eu-west-2` (London), and **approximate — check the
[AWS Pricing Calculator](https://calculator.aws) before committing**. Assumes ~1,200
documents, ~3 GB, ~1 hour of wall-clock.

### One-off run on EC2

`t4g.small` is Graviton (ARM), the same architecture as your M1, so the Python wheels
are identical.

| Item | Rate | 1-hour run |
| --- | --- | --- |
| t4g.small compute (2 vCPU, 2 GB) | ~$0.019/hr | $0.02 |
| Public IPv4 address | $0.005/hr | $0.01 |
| EBS gp3, 30 GB | ~$0.093/GB-month | $0.004 |
| Data transfer in | free | $0.00 |
| **Total** | | **≈ $0.04** |

### Keeping the corpus

| Item | Rate | Monthly |
| --- | --- | --- |
| S3 Standard, 3 GB | ~$0.024/GB-month | $0.07 |
| ~1,500 PUT requests | $0.0053/1,000 | $0.01 once |
| Pulling 3 GB back to your Mac | first 100 GB/month free | $0.00 |

### Recurring weekly delta (ECS Fargate ARM, 0.5 vCPU, ~15 min/week)

| Item | Monthly |
| --- | --- |
| Fargate compute | ~$0.02 |
| CloudWatch Logs | ~$0.05 |
| S3 storage | ~$0.10 |
| **Total** | **under $0.25/month** |

### Cost traps that dwarf everything above

- **NAT Gateway: ~$35/month plus $0.048/GB.** That is roughly 700× the compute cost of
  the actual job. This task needs no inbound access — put it in a public subnet with an
  auto-assigned public IP and skip the NAT Gateway entirely. This is by far the easiest
  way to turn a $0.04 job into a $35 one.
- Leaving a `t4g.small` running after the job finishes: ~$14/month.
- Unattached Elastic IPs (~$3.60/month each) and forgotten EBS volumes or snapshots.

### One caveat before you choose AWS

During development, every request to the inquiry site from a cloud environment was
answered with `403 Forbidden`. That may have been the sandbox's own egress policy rather
than the site's WAF, but blocking datacentre IP ranges is common. **Before committing to
a full cloud run, do a smoke test:**

```bash
python -m pohi_connector crawl --limit 10
```

If that returns real evidence items on AWS, you are fine. From a home connection this
question does not arise.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest tests -q
```

The test suite runs entirely offline. Parsing tests work against HTML fixtures in
`tests/fixtures/`, and `test_end_to_end.py` stands up a local HTTP server that imitates
the site so the real client, pager, downloader and view builder are all exercised.

Because the live site could not be reached from the development environment, the
fixtures are modelled on the site's Drupal markup rather than captured from it. If the
parsers turn out to need adjusting against the real thing, capture the genuine markup
and rebuild the fixtures from it:

```bash
python -m pohi_connector crawl --limit 5 --save-fixtures tests/fixtures
```

Selectors are written as fallback chains for this reason — the listing parser tries the
row wrapper class, then heading links, then any URL that looks like an evidence page —
so a cosmetic change to the site's markup should not break it.

## Troubleshooting

**`filters` prints nothing.** The exposed filter form was not found. Re-run with
`--save-fixtures` and check the saved HTML — if the form is absent from the raw markup,
it is rendered by JavaScript and the listing would need a headless browser instead.

**`crawl` finds zero items.** Same check. The saved `listing_page.html` will show
whether the results are in the HTML or loaded over AJAX.

**Lots of "server returned an HTML page instead of a document" failures.** The site is
serving error or challenge pages rather than files — usually rate limiting or an IP
block. Raise `delay_seconds`, and if you are on a cloud host, try from a home
connection.

**Downloads are slow.** That is the 1-second politeness delay working as intended.
`workers` raises concurrency but the shared rate limit still caps overall throughput,
which is the point.
