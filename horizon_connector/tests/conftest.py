import sys
from pathlib import Path

import pytest

# Allow `import pohi_connector` when pytest is run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FIXTURES = Path(__file__).parent / "fixtures"


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def listing_html() -> str:
    return read_fixture("listing_page.html")


@pytest.fixture
def listing_html_page2() -> str:
    return read_fixture("listing_page_2.html")


@pytest.fixture
def detail_html() -> str:
    return read_fixture("detail_page.html")
