import pytest

from pohi_connector import listing

BASE = "https://www.postofficehorizoninquiry.org.uk/evidence/all-evidence"


@pytest.mark.parametrize(
    "value,expected",
    [
        ("/evidence/pol00458421-pol-board-meeting-minutes", "POL00458421"),
        ("https://x/evidence/fuj00121975-horizon-known-error-log", "FUJ00121975"),
        ("/evidence/witn02850100-david-farry-witness-statement", "WITN02850100"),
        ("/evidence/witn0285_0100r-supplemental", "WITN0285_0100R"),
        ("/evidence/all-evidence", ""),
        ("/evidence/some-page-without-a-urn", ""),
        ("/hearings/listing", ""),
    ],
)
def test_extract_urn(value, expected):
    assert listing.extract_urn(value) == expected


def test_extract_items_reads_the_row_wrappers(listing_html):
    items = listing.extract_items(listing_html, BASE)
    assert [i.urn for i in items] == ["POL00458421", "FUJ00121975", "WITN02850100"]
    assert items[0].title == "POL00458421 - POL Board Meeting Minutes"
    assert items[0].date_text == "26 September 2024"
    assert items[0].url.endswith("/evidence/pol00458421-pol-board-meeting-minutes")


def test_extract_items_ignores_navigation_links(listing_html):
    urls = {i.url for i in listing.extract_items(listing_html, BASE)}
    assert not any(url.endswith("/evidence/all-evidence") for url in urls)


def test_extract_items_falls_back_when_wrapper_class_differs():
    html = """
    <div class="something-else">
      <h2><a href="/evidence/pol00111111-a-document">POL00111111 - A Document</a></h2>
    </div>
    """
    items = listing.extract_items(html, BASE)
    assert [i.urn for i in items] == ["POL00111111"]


def test_find_next_url_follows_rel_next(listing_html):
    assert listing.find_next_url(listing_html, BASE) == (
        "https://www.postofficehorizoninquiry.org.uk/evidence/all-evidence"
        "?field_phase_target_id=33&page=1"
    )


def test_find_next_url_returns_none_on_last_page(listing_html_page2):
    assert listing.find_next_url(listing_html_page2, BASE) is None


def test_crawl_listing_walks_every_page(listing_html, listing_html_page2):
    pages = {}

    def fetch(url: str) -> str:
        pages[url] = pages.get(url, 0) + 1
        if "page=1" in url:
            return listing_html_page2
        if "page=" in url:
            return "<html><body><div class='view-content'></div></body></html>"
        return listing_html

    items = list(listing.crawl_listing(fetch, BASE, {"field_phase_target_id": "33"}))
    assert [i.urn for i in items] == [
        "POL00458421", "FUJ00121975", "WITN02850100", "POL00029123", "WITN09020200",
    ]


def test_crawl_listing_applies_filter_params(listing_html_page2):
    seen = []

    def fetch(url: str) -> str:
        seen.append(url)
        return listing_html_page2

    list(listing.crawl_listing(fetch, BASE, {"field_phase_target_id": "33"}, max_pages=1))
    assert "field_phase_target_id=33" in seen[0]


def test_crawl_listing_honours_max_items(listing_html, listing_html_page2):
    def fetch(url: str) -> str:
        return listing_html_page2 if "page=1" in url else listing_html

    items = list(listing.crawl_listing(fetch, BASE, None, max_items=2))
    assert len(items) == 2


def test_crawl_listing_stops_when_a_page_repeats_itself(listing_html):
    """A pager that keeps serving page one must not loop forever."""
    calls = {"n": 0}

    def fetch(url: str) -> str:
        calls["n"] += 1
        assert calls["n"] < 10, "crawl did not terminate"
        return listing_html

    items = list(listing.crawl_listing(fetch, BASE, None, max_pages=50))
    assert len(items) == 3
