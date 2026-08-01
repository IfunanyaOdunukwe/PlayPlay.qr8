"""Configuration loading. TOML in, frozen dataclass out."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

from pohi_connector import __version__

DEFAULT_BASE_URL = "https://www.postofficehorizoninquiry.org.uk"
DEFAULT_LISTING_PATH = "/evidence/all-evidence"
KNOWN_VIEWS = ("by-format", "by-phase", "by-type")


@dataclass(frozen=True)
class HttpConfig:
    contact: str = "unknown@example.com"
    user_agent: str = ""
    workers: int = 2
    delay_seconds: float = 1.0
    timeout_seconds: float = 60.0
    max_retries: int = 4
    obey_robots: bool = True

    def resolved_user_agent(self) -> str:
        if self.user_agent:
            return self.user_agent
        return (
            f"pohi-connector/{__version__} (+{self.contact}) "
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        )


@dataclass(frozen=True)
class Config:
    base_url: str = DEFAULT_BASE_URL
    listing_path: str = DEFAULT_LISTING_PATH
    filters: dict[str, str] = field(default_factory=dict)
    output_dir: Path = Path("output")
    views: tuple[str, ...] = ("by-format",)
    http: HttpConfig = field(default_factory=HttpConfig)
    max_pages: int = 500
    max_items: int = 0

    @property
    def listing_url(self) -> str:
        return urljoin(self.base_url.rstrip("/") + "/", self.listing_path.lstrip("/"))

    # Output layout. `store` holds the only copy of every byte; everything
    # else is derived from the catalogue and can be deleted and rebuilt.
    @property
    def store_dir(self) -> Path:
        return self.output_dir / "store"

    @property
    def metadata_dir(self) -> Path:
        return self.output_dir / "metadata"

    @property
    def views_dir(self) -> Path:
        return self.output_dir / "views"

    @property
    def state_dir(self) -> Path:
        return self.output_dir / "state"

    @property
    def catalog_path(self) -> Path:
        return self.output_dir / "catalog.jsonl"

    @property
    def catalog_csv_path(self) -> Path:
        return self.output_dir / "catalog.csv"

    @property
    def state_path(self) -> Path:
        return self.state_dir / "delta.json"


def load_config(path: Path | None) -> Config:
    """Load config from TOML. A missing path yields defaults."""
    raw: dict = {}
    if path is not None:
        if not path.exists():
            raise FileNotFoundError(f"Config file not found: {path}")
        with path.open("rb") as fh:
            raw = tomllib.load(fh)

    site = raw.get("site", {})
    output = raw.get("output", {})
    http = raw.get("http", {})
    limits = raw.get("limits", {})

    views = tuple(output.get("views", ["by-format"]))
    unknown = [v for v in views if v not in KNOWN_VIEWS]
    if unknown:
        raise ValueError(
            f"Unknown view(s) {unknown}. Available views: {', '.join(KNOWN_VIEWS)}"
        )

    # Filter values are stringified so that a bare TOML number or date still works.
    filters = {str(k): str(v) for k, v in (raw.get("filters") or {}).items() if str(v).strip()}

    base = Path(path).parent if path is not None else Path(".")
    out_dir = Path(output.get("dir", "output"))
    if not out_dir.is_absolute():
        out_dir = base / out_dir

    return Config(
        base_url=site.get("base_url", DEFAULT_BASE_URL),
        listing_path=site.get("listing_path", DEFAULT_LISTING_PATH),
        filters=filters,
        output_dir=out_dir,
        views=views,
        http=HttpConfig(
            contact=http.get("contact", "unknown@example.com"),
            user_agent=http.get("user_agent", ""),
            workers=max(1, int(http.get("workers", 2))),
            delay_seconds=max(0.0, float(http.get("delay_seconds", 1.0))),
            timeout_seconds=float(http.get("timeout_seconds", 60.0)),
            max_retries=max(0, int(http.get("max_retries", 4))),
            obey_robots=bool(http.get("obey_robots", True)),
        ),
        max_pages=max(1, int(limits.get("max_pages", 500))),
        max_items=max(0, int(limits.get("max_items", 0))),
    )
