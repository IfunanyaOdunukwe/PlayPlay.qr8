"""HTTP client: one shared session, paced across threads, with polite retries."""
from __future__ import annotations

import logging
import random
import threading
import time
import urllib.robotparser
from contextlib import contextmanager
from typing import Iterator
from urllib.parse import urljoin, urlparse

import requests

log = logging.getLogger(__name__)

# Worth retrying: transient server trouble and explicit rate limiting.
RETRY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 120.0


class FetchError(RuntimeError):
    """A request failed after exhausting retries, or returned a fatal status."""


class Pacer:
    """Enforces a minimum gap between requests across all worker threads.

    Threads reserve their slot under the lock and sleep outside it, so N workers
    interleave to a steady 1/delay request rate rather than each sleeping in
    parallel and firing in bursts.
    """

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait(self) -> None:
        if self.delay <= 0:
            return
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_at)
            self._next_at = slot + self.delay
        sleep_for = slot - time.monotonic()
        if sleep_for > 0:
            time.sleep(sleep_for)


class Client:
    """A requests.Session with pacing, bounded retries and a fixed User-Agent."""

    def __init__(
        self,
        user_agent: str,
        *,
        delay: float = 1.0,
        timeout: float = 60.0,
        max_retries: int = 4,
    ) -> None:
        self.timeout = timeout
        self.max_retries = max_retries
        self.pacer = Pacer(delay)
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-GB,en;q=0.9",
            }
        )

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _backoff(self, attempt: int, response: requests.Response | None) -> float:
        """Honour Retry-After when the server sends one, else exponential + jitter."""
        if response is not None:
            header = response.headers.get("Retry-After")
            if header:
                try:
                    return min(float(header), MAX_RETRY_AFTER)
                except ValueError:
                    pass  # HTTP-date form; fall through to exponential backoff
        return min(2.0**attempt + random.uniform(0, 0.5), MAX_RETRY_AFTER)

    def _request(self, method: str, url: str, *, stream: bool = False, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", self.timeout)
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            self.pacer.wait()
            response = None
            try:
                response = self.session.request(method, url, stream=stream, **kwargs)
            except requests.RequestException as exc:
                last_error = exc
            else:
                if response.status_code not in RETRY_STATUS:
                    return response
                last_error = FetchError(f"HTTP {response.status_code} for {url}")
                if stream:
                    response.close()

            if attempt < self.max_retries:
                wait = self._backoff(attempt, response)
                log.warning(
                    "%s %s failed (%s); retrying in %.1fs (attempt %d/%d)",
                    method, url, last_error, wait, attempt + 1, self.max_retries,
                )
                time.sleep(wait)

        raise FetchError(f"Gave up on {url} after {self.max_retries + 1} attempts: {last_error}")

    def get(self, url: str, **kwargs) -> requests.Response:
        return self._request("GET", url, **kwargs)

    def get_html(self, url: str, **kwargs) -> str:
        """GET a page and return its decoded text, raising on any non-2xx."""
        response = self.get(url, **kwargs)
        if not response.ok:
            raise FetchError(f"HTTP {response.status_code} for {response.url}")
        # The inquiry site serves UTF-8 but does not always say so.
        if response.encoding is None or response.encoding.lower() == "iso-8859-1":
            response.encoding = response.apparent_encoding or "utf-8"
        return response.text

    @contextmanager
    def stream(self, url: str, **kwargs) -> Iterator[requests.Response]:
        response = self._request("GET", url, stream=True, **kwargs)
        try:
            yield response
        finally:
            response.close()


def check_robots(client: Client, base_url: str, path: str, user_agent: str) -> str | None:
    """Return None if crawling `path` is permitted, else a human-readable reason.

    A missing or unreadable robots.txt is treated as permission granted, which is
    the conventional reading. Crawl-delay, if present, is applied to the pacer.
    """
    robots_url = urljoin(base_url.rstrip("/") + "/", "robots.txt")
    try:
        response = client.get(robots_url)
    except FetchError as exc:
        log.warning("Could not fetch %s (%s); proceeding.", robots_url, exc)
        return None
    if response.status_code >= 400:
        log.info("No usable robots.txt at %s (HTTP %s); proceeding.", robots_url, response.status_code)
        return None

    parser = urllib.robotparser.RobotFileParser()
    parser.parse(response.text.splitlines())

    target = urljoin(base_url, path)
    if not parser.can_fetch(user_agent, target):
        return f"robots.txt at {robots_url} disallows {urlparse(target).path} for this user agent"

    crawl_delay = parser.crawl_delay(user_agent)
    if crawl_delay and crawl_delay > client.pacer.delay:
        log.info("robots.txt requests a %.1fs crawl delay; slowing down to match.", crawl_delay)
        client.pacer.delay = float(crawl_delay)
    return None
