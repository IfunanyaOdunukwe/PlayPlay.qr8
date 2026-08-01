from pohi_connector import detail

URL = "https://www.postofficehorizoninquiry.org.uk/evidence/pol00458421-pol-board-meeting-minutes"


def test_parses_identity_and_title(detail_html):
    item = detail.parse_detail(detail_html, URL)
    assert item.urn == "POL00458421"
    assert item.title == "POL00458421 - POL Board Meeting Minutes"
    assert item.web_url == URL


def test_parses_the_metadata_fields(detail_html):
    fields = detail.parse_detail(detail_html, URL).fields
    assert fields["phase"] == "Phase 2 Horizon IT System"
    assert fields["evidenceType"] == "Document"
    assert fields["evidenceCategory"] == "Board Papers"
    assert fields["uploadedDate"] == "01 October 2024"


def test_multi_valued_fields_are_collapsed(detail_html):
    assert detail.parse_detail(detail_html, URL).fields["witness"] == "Alan Bates; Paula Vennells"


def test_finds_every_attached_document(detail_html):
    files = detail.parse_detail(detail_html, URL).files
    assert [f.filename for f in files] == ["POL00458421.pdf", "POL00458421_annex.xlsx"]
    assert files[0].url.endswith("/sites/default/files/2024-10/POL00458421.pdf")


def test_excludes_theme_assets_and_image_derivatives(detail_html):
    urls = [f.url for f in detail.parse_detail(detail_html, URL).files]
    assert not any("/styles/" in url for url in urls), "image thumbnails are not evidence"
    assert not any(url.endswith(".css") for url in urls)


def test_finds_files_without_the_drupal_file_span():
    html = """
    <h1>FUJ00121975 - Known Error Log</h1>
    <a href="/sites/default/files/2024-01/FUJ00121975.docx">Download the log</a>
    """
    item = detail.parse_detail(html, "https://x/evidence/fuj00121975-known-error-log")
    assert [f.filename for f in item.files] == ["FUJ00121975.docx"]
    assert item.files[0].link_text == "Download the log"


def test_reads_definition_list_markup():
    html = """
    <h1>POL00222222 - Something</h1>
    <dl><dt>Phase</dt><dd>Phase 3 Operation of Horizon</dd>
        <dt>Evidence type</dt><dd>Transcript</dd></dl>
    <a href="/sites/default/files/a.pdf">a.pdf</a>
    """
    fields = detail.parse_detail(html, "https://x/evidence/pol00222222-something").fields
    assert fields["phase"] == "Phase 3 Operation of Horizon"
    assert fields["evidenceType"] == "Transcript"


def test_reads_inline_bold_label_markup():
    html = """
    <h1>POL00333333 - Something</h1>
    <p><strong>Phase:</strong> Phase 4 Action against subpostmasters</p>
    <a href="/sites/default/files/b.pdf">b.pdf</a>
    """
    fields = detail.parse_detail(html, "https://x/evidence/pol00333333-something").fields
    assert fields["phase"] == "Phase 4 Action against subpostmasters"


def test_url_encoded_filenames_are_decoded():
    html = '<a href="/sites/default/files/2024-01/Board%20Minutes%20A.pdf">x</a>'
    item = detail.parse_detail(html, "https://x/evidence/pol00444444-x")
    assert item.files[0].filename == "Board Minutes A.pdf"


def test_page_with_no_files_yields_an_empty_list():
    item = detail.parse_detail("<h1>POL00555555 - Nothing</h1>", "https://x/evidence/pol00555555-nothing")
    assert item.files == []
    assert item.urn == "POL00555555"
