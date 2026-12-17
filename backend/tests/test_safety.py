import io
import zipfile

import pytest

from tender_intelligence.ingest.safety import UploadRejected, check_file, display_name, unpack_bundle

MB = 1024 * 1024
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_path_traversal_in_bundle_is_rejected() -> None:
    with pytest.raises(UploadRejected):
        unpack_bundle(_zip({"../../etc/passwd.pdf": PDF}), 25 * MB)
    with pytest.raises(UploadRejected):
        unpack_bundle(_zip({"/abs/quote.pdf": PDF}), 25 * MB)


def test_nested_archive_is_rejected() -> None:
    with pytest.raises(UploadRejected):
        unpack_bundle(_zip({"inner.zip": _zip({"a.pdf": PDF})}), 25 * MB)


def test_zip_bomb_ratio_is_rejected() -> None:
    with pytest.raises(UploadRejected):
        unpack_bundle(_zip({"big.pdf": b"%PDF-" + b"0" * (30 * MB)}), 25 * MB)


def test_oversized_file_is_rejected() -> None:
    with pytest.raises(UploadRejected):
        check_file("big.pdf", PDF + b"0" * (2 * MB), MB)


@pytest.mark.parametrize("name", ["quote.xlsm", "terms.docm", "old.xls", "run.exe", "page.html"])
def test_disallowed_types_are_rejected(name: str) -> None:
    with pytest.raises(UploadRejected):
        check_file(name, PDF, MB)


def test_content_must_match_extension() -> None:
    with pytest.raises(UploadRejected):
        check_file("quote.pdf", b"MZ\x90\x00 not a pdf", MB)


def test_office_file_with_macros_is_rejected() -> None:
    data = _zip({"[Content_Types].xml": b"<Types/>", "xl/vbaProject.bin": b"\x00", "xl/workbook.xml": b"<workbook/>"})
    with pytest.raises(UploadRejected):
        check_file("prices.xlsx", data, MB)


def test_pdf_javascript_is_flagged() -> None:
    checked = check_file("quote.pdf", PDF.replace(b"<<>>endobj", b"<</JavaScript (app.alert(1))>>endobj"), MB)
    assert any("javascript" in w.lower() for w in checked.warnings)


def test_display_name_strips_paths_and_control_characters() -> None:
    assert display_name("../../secret/quote.pdf") == "quote.pdf"
    assert display_name("C:\\temp\\a<b>.pdf") == "a_b_.pdf"
