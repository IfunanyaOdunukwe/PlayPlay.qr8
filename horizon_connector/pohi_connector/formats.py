"""File format detection.

Bucketing documents by format is the whole point of the output views, so the
format must not be guessed from the URL alone -- Drupal file URLs are routinely
extension-less or wrong, and a WAF error page served with a `.pdf` URL would
otherwise be filed as a PDF. We combine three signals and prefer the honest one.
"""
from __future__ import annotations

import re
from urllib.parse import unquote, urlparse

MIME_TO_EXTENSION = {
    "application/pdf": "pdf",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.ms-outlook": "msg",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
    "text/plain": "txt",
    "text/csv": "csv",
    "text/html": "html",
    "application/zip": "zip",
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/tiff": "tiff",
    "audio/mpeg": "mp3",
    "video/mp4": "mp4",
    "application/xml": "xml",
    "text/xml": "xml",
}

EXTENSION_TO_MIME = {
    "pdf": "application/pdf",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "msg": "application/vnd.ms-outlook",
    "rtf": "application/rtf",
    "txt": "text/plain",
    "csv": "text/csv",
    "html": "text/html",
    "zip": "application/zip",
    "jpg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "tiff": "image/tiff",
    "mp3": "audio/mpeg",
    "mp4": "video/mp4",
    "xml": "application/xml",
}

# Formats stored inside a ZIP container; the URL extension tells them apart.
ZIP_FAMILY = frozenset({"docx", "xlsx", "pptx", "odt", "ods", "odp", "zip", "epub"})
# Formats stored in an OLE2 compound file; likewise ambiguous from bytes alone.
OLE_FAMILY = frozenset({"doc", "xls", "ppt", "msg"})


def extension_from_url(url: str) -> str:
    """Extension from the URL path, lowercased and without the dot."""
    name = unquote(urlparse(url).path).rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    suffix = name.rsplit(".", 1)[-1].lower()
    return suffix if re.fullmatch(r"[a-z0-9]{1,5}", suffix) else ""


def extension_from_content_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    return MIME_TO_EXTENSION.get(content_type.split(";")[0].strip().lower(), "")


def sniff(head: bytes) -> str:
    """Identify a format from its leading bytes. Returns '' when unrecognised."""
    if not head:
        return ""
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        # OOXML parts appear early in the central directory listing.
        if b"word/" in head:
            return "docx"
        if b"xl/" in head:
            return "xlsx"
        if b"ppt/" in head:
            return "pptx"
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole"  # doc/xls/ppt/msg -- needs the URL extension to disambiguate
    if head.startswith(b"{\\rtf"):
        return "rtf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if head.startswith(b"ID3") or head.startswith(b"\xff\xfb"):
        return "mp3"
    if len(head) > 11 and head[4:8] == b"ftyp":
        return "mp4"
    if head.startswith(b"%!PS"):
        return "ps"

    lowered = head[:512].lstrip().lower()
    if lowered.startswith(b"<!doctype html") or lowered.startswith(b"<html"):
        return "html"
    if lowered.startswith(b"<?xml"):
        return "xml"
    return ""


def resolve(url: str, content_type: str | None, head: bytes) -> tuple[str, str]:
    """Decide the format. Returns (extension, mime_type).

    Byte signatures win, because they are the only signal the server cannot get
    wrong -- except for ZIP and OLE2 containers, where several formats share one
    signature and the URL extension is the tiebreak.
    """
    url_ext = extension_from_url(url)
    header_ext = extension_from_content_type(content_type)
    magic = sniff(head)

    if magic == "ole":
        extension = url_ext if url_ext in OLE_FAMILY else (header_ext or "doc")
    elif magic == "zip":
        extension = url_ext if url_ext in ZIP_FAMILY else "zip"
    elif magic in {"docx", "xlsx", "pptx"}:
        # Trust the URL when it names a sibling ZIP format (e.g. .odt).
        extension = url_ext if url_ext in ZIP_FAMILY and url_ext != "zip" else magic
    elif magic:
        extension = magic
    else:
        extension = header_ext or url_ext or "bin"

    mime = EXTENSION_TO_MIME.get(extension) or (content_type or "").split(";")[0].strip()
    return extension, mime or "application/octet-stream"
