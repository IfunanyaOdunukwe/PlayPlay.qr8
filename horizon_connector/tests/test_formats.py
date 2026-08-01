import zipfile
from io import BytesIO

import pytest

from pohi_connector import formats

PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj"
OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64


def ooxml(kind: str) -> bytes:
    """A minimal but genuine OOXML container, so the sniffer sees real bytes."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(f"{kind}/document.xml", "<document/>")
    return buffer.getvalue()


@pytest.mark.parametrize(
    "payload,expected",
    [
        (PDF, "pdf"),
        (b"{\\rtf1\\ansi", "rtf"),
        (b"\x89PNG\r\n\x1a\n", "png"),
        (b"\xff\xd8\xff\xe0", "jpg"),
        (b"GIF89a", "gif"),
        (b"ID3\x03", "mp3"),
        (b"\x00\x00\x00\x18ftypmp42", "mp4"),
        (OLE2, "ole"),
        (b"<!DOCTYPE html><html>", "html"),
        (b"", ""),
        (b"random noise", ""),
    ],
)
def test_sniff(payload, expected):
    assert formats.sniff(payload) == expected


def test_sniff_distinguishes_ooxml_members():
    assert formats.sniff(ooxml("word")) == "docx"
    assert formats.sniff(ooxml("xl")) == "xlsx"
    assert formats.sniff(ooxml("ppt")) == "pptx"


def test_bytes_beat_a_lying_url_extension():
    """A PDF served from a .doc URL is a PDF."""
    extension, mime = formats.resolve("https://x/file.doc", "application/msword", PDF)
    assert (extension, mime) == ("pdf", "application/pdf")


def test_bytes_beat_a_lying_content_type():
    extension, _ = formats.resolve("https://x/file.pdf", "application/octet-stream", PDF)
    assert extension == "pdf"


def test_url_extension_disambiguates_ole_containers():
    """doc, xls and msg share one signature; only the URL can tell them apart."""
    assert formats.resolve("https://x/mail.msg", None, OLE2)[0] == "msg"
    assert formats.resolve("https://x/book.xls", None, OLE2)[0] == "xls"


def test_url_extension_disambiguates_zip_containers():
    plain_zip = b"PK\x03\x04" + b"\x00" * 40
    assert formats.resolve("https://x/bundle.zip", None, plain_zip)[0] == "zip"
    assert formats.resolve("https://x/notes.odt", None, plain_zip)[0] == "odt"


def test_falls_back_to_content_type_then_url_then_bin():
    assert formats.resolve("https://x/thing", "application/pdf", b"???")[0] == "pdf"
    assert formats.resolve("https://x/thing.xlsx", None, b"???")[0] == "xlsx"
    assert formats.resolve("https://x/thing", None, b"???")[0] == "bin"


def test_extension_from_url_ignores_nonsense_suffixes():
    assert formats.extension_from_url("https://x/a/b/report.PDF") == "pdf"
    assert formats.extension_from_url("https://x/evidence/pol00458421-board-minutes") == ""
    assert formats.extension_from_url("https://x/file.pdf?download=1") == "pdf"
