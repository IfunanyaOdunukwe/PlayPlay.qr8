"""Parse an evidence detail page into metadata plus the files attached to it."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from pohi_connector.listing import extract_urn

# Drupal serves uploaded files from here. `/styles/` holds generated image
# derivatives (thumbnails), which are presentation, not evidence.
FILE_PATH_HINT = "/sites/default/files/"
EXCLUDED_PATH_PARTS = ("/styles/", "/css/", "/js/")
EXCLUDED_EXTENSIONS = frozenset({".css", ".js", ".ico", ".svg", ".woff", ".woff2", ".ttf"})

# Page labels -> the metadata keys we publish.
FIELD_ALIASES = {
    "phase": "phase",
    "evidencetype": "evidenceType",
    "type": "evidenceType",
    "evidencecategory": "evidenceCategory",
    "category": "evidenceCategory",
    "witness": "witness",
    "witnesses": "witness",
    "uploaded": "uploadedDate",
    "dateuploaded": "uploadedDate",
    "evidenceuploaded": "uploadedDate",
    "uploadedon": "uploadedDate",
    "date": "date",
    "documentdate": "date",
    "urn": "urn",
    "uniquereferencenumber": "urn",
    "hearing": "hearing",
    "hearingdate": "hearing",
}


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


@dataclass(frozen=True)
class FileRef:
    url: str
    filename: str
    link_text: str = ""


@dataclass
class EvidenceItem:
    urn: str
    title: str
    web_url: str
    fields: dict[str, str] = field(default_factory=dict)
    files: list[FileRef] = field(default_factory=list)


def _filename_from_url(url: str) -> str:
    name = unquote(urlparse(url).path.rsplit("/", 1)[-1])
    return name or "download"


def _is_document_link(url: str) -> bool:
    parsed = urlparse(url)
    path = parsed.path.lower()
    if any(part in path for part in EXCLUDED_PATH_PARTS):
        return False
    suffix = path[path.rfind(".") :] if "." in path.rsplit("/", 1)[-1] else ""
    if suffix in EXCLUDED_EXTENSIONS:
        return False
    return FILE_PATH_HINT in path


def extract_files(soup: BeautifulSoup, page_url: str) -> list[FileRef]:
    """Collect attached files, preferring Drupal's semantic file markup."""
    found: dict[str, FileRef] = {}

    def add(href: str, link_text: str) -> None:
        url = urljoin(page_url, href)
        clean = urlparse(url)._replace(fragment="").geturl()
        if clean in found or not _is_document_link(clean):
            return
        found[clean] = FileRef(url=clean, filename=_filename_from_url(clean), link_text=link_text.strip())

    # Drupal wraps file links as <span class="file file--mime-application-pdf ...">.
    for span in soup.select('span[class*="file--"], span[class*="file-"]'):
        link = span.find("a", href=True)
        if link:
            add(link["href"], link.get_text(" ", strip=True))

    # Anything else served out of the files directory.
    for link in soup.select("a[href]"):
        add(link["href"], link.get_text(" ", strip=True))

    return list(found.values())


def _add_field(fields: dict[str, str], label: str, value: str) -> None:
    label, value = label.strip().rstrip(":").strip(), value.strip()
    if not label or not value:
        return
    key = FIELD_ALIASES.get(_key(label))
    if key is None:
        return
    existing = fields.get(key)
    if existing:
        # Multi-valued fields (several witnesses) collapse to one cell.
        parts = [p.strip() for p in existing.split("; ")]
        if value not in parts:
            fields[key] = existing + "; " + value
    else:
        fields[key] = value


def extract_fields(soup: BeautifulSoup) -> dict[str, str]:
    """Read label/value pairs out of the page, whichever way they are marked up."""
    fields: dict[str, str] = {}

    # Pattern A: Drupal field wrappers.
    for wrapper in soup.select('[class*="field"]'):
        if not isinstance(wrapper, Tag):
            continue
        label_el = wrapper.find(class_=re.compile(r"field.*label", re.I))
        if label_el is None or label_el.parent is not wrapper:
            continue
        value_els = [
            el for el in wrapper.find_all(class_=re.compile(r"field.*item", re.I)) if el is not label_el
        ]
        if value_els:
            for value_el in value_els:
                _add_field(fields, label_el.get_text(" ", strip=True), value_el.get_text(" ", strip=True))
        else:
            remainder = wrapper.get_text(" ", strip=True)
            label_text = label_el.get_text(" ", strip=True)
            if remainder.startswith(label_text):
                _add_field(fields, label_text, remainder[len(label_text) :])

    # Pattern B: definition lists.
    for dl in soup.find_all("dl"):
        current_label = ""
        for child in dl.find_all(["dt", "dd"]):
            if child.name == "dt":
                current_label = child.get_text(" ", strip=True)
            elif current_label:
                _add_field(fields, current_label, child.get_text(" ", strip=True))

    # Pattern C: "<strong>Label:</strong> value" inline runs.
    for strong in soup.find_all(["strong", "b"]):
        label_text = strong.get_text(" ", strip=True)
        if not label_text.endswith(":") and _key(label_text) not in FIELD_ALIASES:
            continue
        value_parts: list[str] = []
        for sibling in strong.next_siblings:
            if isinstance(sibling, Tag):
                if sibling.name in {"strong", "b", "br"}:
                    break
                value_parts.append(sibling.get_text(" ", strip=True))
            else:
                value_parts.append(str(sibling).strip())
        _add_field(fields, label_text, " ".join(p for p in value_parts if p))

    # A <time> element is the most reliable date on the page.
    if "date" not in fields:
        time_el = soup.find("time")
        if time_el is not None:
            fields["date"] = (time_el.get("datetime") or time_el.get_text(" ", strip=True)).strip()

    return fields


def parse_detail(html: str, page_url: str) -> EvidenceItem:
    """Turn a detail page into an EvidenceItem."""
    soup = BeautifulSoup(html, "lxml")

    heading = soup.find("h1")
    title = heading.get_text(" ", strip=True) if heading else ""

    fields = extract_fields(soup)
    files = extract_files(soup, page_url)

    urn = extract_urn(page_url) or fields.get("urn", "")
    if not urn and title:
        urn = extract_urn(title.split()[0]) if title.split() else ""
    if not urn and files:
        urn = extract_urn(files[0].filename)

    fields.pop("urn", None)  # promoted to a top-level identifier
    return EvidenceItem(urn=urn, title=title, web_url=page_url, fields=fields, files=files)
