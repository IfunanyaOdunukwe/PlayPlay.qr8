"""Walk the paginated evidence listing and collect links to evidence pages."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Callable, Iterator
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

# Evidence unique reference numbers: a short alphabetic prefix, then digits,
# optionally suffixed. POL00458421, FUJ00121975, WITN02850100, WITN0285_0100R.
URN_RE = re.compile(r"^([a-z]{2,6}[0-9][0-9_]*[a-z0-9]*)(?:-|$)", re.IGNORECASE)
EVIDENCE_HREF_RE = re.compile(r"/evidence/(?!all-evidence|listing)([^/?#]+)", re.IGNORECASE)


@dataclass(frozen=True)
class ItemRef:
    url: str
    urn: str
    title: str = ""
    date_text: str = ""


def extract_urn(url_or_slug: str) -> str:
    """Pull the URN out of an evidence URL or slug, uppercased. '' if absent."""
    slug = url_or_slug
    match = EVIDENCE_HREF_RE.search(url_or_slug)
    if match:
        slug = match.group(1)
    slug = slug.strip("/").split("/")[-1]
    urn_match = URN_RE.match(slug)
    if not urn_match:
        return ""
    urn = urn_match.group(1)
    # A slug token needs real digits to be a URN, not just a word like "post2".
    if len(re.sub(r"\D", "", urn)) < 4:
        return ""
    return urn.upper()


def extract_items(html: str, page_url: str) -> list[ItemRef]:
    """Find evidence links on a listing page, most reliable signal first."""
    soup = BeautifulSoup(html, "lxml")
    items: dict[str, ItemRef] = {}

    def add(href: str, title: str = "", date_text: str = "") -> None:
        url = urljoin(page_url, href)
        parsed = urlparse(url)
        if not EVIDENCE_HREF_RE.search(parsed.path):
            return
        urn = extract_urn(parsed.path)
        if not urn:
            return
        clean = urlunparse(parsed._replace(query="", fragment=""))
        if clean in items:
            return
        items[clean] = ItemRef(url=clean, urn=urn, title=title.strip(), date_text=date_text.strip())

    # 1. The Drupal listing row wrapper, e.g. <div class="evidence-item-wrapper">.
    for wrapper in soup.select('div[class*="item-wrapper"], article[class*="item-wrapper"]'):
        heading = wrapper.find(["h2", "h3"])
        link = heading.find("a", href=True) if heading else wrapper.find("a", href=True)
        if not link:
            continue
        time_el = wrapper.find("time")
        add(
            link["href"],
            title=link.get_text(" ", strip=True),
            date_text=time_el.get_text(" ", strip=True) if time_el else "",
        )

    # 2. Headed rows without the wrapper class.
    if not items:
        for heading in soup.select("h2 a[href], h3 a[href]"):
            add(heading["href"], title=heading.get_text(" ", strip=True))

    # 3. Last resort: every link on the page that looks like an evidence URL.
    if not items:
        for link in soup.select("a[href]"):
            add(link["href"], title=link.get_text(" ", strip=True))

    return list(items.values())


def find_next_url(html: str, page_url: str) -> str | None:
    """Follow the pager. rel="next" is what this site emits."""
    soup = BeautifulSoup(html, "lxml")
    link = soup.find("a", rel="next") or soup.select_one('a[rel~="next"]')
    if link and link.get("href"):
        return urljoin(page_url, link["href"])

    # Some themes label the control instead of marking it up semantically.
    for anchor in soup.select("li.pager__item--next a[href], a.pager__link--next[href]"):
        return urljoin(page_url, anchor["href"])
    return None


def _bump_page(url: str) -> str:
    """Increment Drupal's zero-based `page` query parameter."""
    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query["page"] = str(int(query.get("page", "0") or 0) + 1)
    return urlunparse(parsed._replace(query=urlencode(query)))


def crawl_listing(
    fetch: Callable[[str], str],
    start_url: str,
    params: dict[str, str] | None = None,
    *,
    max_pages: int = 500,
    max_items: int = 0,
    on_page: Callable[[int, str, str], None] | None = None,
) -> Iterator[ItemRef]:
    """Yield evidence refs across every listing page, de-duplicated.

    `fetch` takes a URL and returns HTML, which keeps this testable without a
    network. Stops at `max_pages`, at `max_items`, on an empty page, or when a
    page repeats content already seen (a pager that loops back on itself).
    """
    url = start_url
    if params:
        parsed = urlparse(start_url)
        merged = dict(parse_qsl(parsed.query, keep_blank_values=True))
        merged.update(params)
        url = urlunparse(parsed._replace(query=urlencode(merged)))

    seen_urls: set[str] = set()
    seen_items: set[str] = set()
    emitted = 0

    for page_number in range(max_pages):
        if url in seen_urls:
            log.info("Pager returned to %s; stopping.", url)
            return
        seen_urls.add(url)

        html = fetch(url)
        if on_page is not None:
            on_page(page_number, url, html)

        page_items = extract_items(html, url)
        if not page_items:
            log.info("No evidence items on page %d (%s); stopping.", page_number + 1, url)
            return

        fresh = [item for item in page_items if item.url not in seen_items]
        if not fresh:
            log.info("Page %d repeated items already seen; stopping.", page_number + 1)
            return

        for item in fresh:
            seen_items.add(item.url)
            yield item
            emitted += 1
            if max_items and emitted >= max_items:
                log.info("Reached max_items=%d; stopping.", max_items)
                return

        next_url = find_next_url(html, url)
        if next_url is None:
            # No pager markup. Try the conventional ?page=N anyway; the
            # empty-page and repeated-items guards above make this safe, and it
            # costs one wasted request when the listing really is one page.
            next_url = _bump_page(url)
        url = next_url
    else:
        log.warning("Hit the max_pages=%d safety limit; there may be more results.", max_pages)
