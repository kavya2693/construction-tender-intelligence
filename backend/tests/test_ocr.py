import sys
from pathlib import Path

import pytest

from tender_intelligence.ingest import readers
from tender_intelligence.settings import REPO_DIR


@pytest.fixture(scope="module")
def scanned_pdf(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    sys.path.insert(0, str(REPO_DIR))
    from datagen.tenderdata.render import PdfSpec, write_pdf

    path = tmp_path_factory.mktemp("scan") / "Technical_Submission.pdf"
    write_pdf(path, PdfSpec("Technical Submission").scan(["LIFT DATA (scanned)", "Group A  load 1600 kg  speed 2.5 m/s"]))
    return Path(path).read_bytes()


def _read(data: bytes) -> readers.ExtractedDoc:
    return readers.read_document("d1", 1, "Technical_Submission.pdf", ".pdf", data)


READABLE = "LIFT DATA scanned\nGroup A load 1600 kg speed 2.5 m/s"


@pytest.mark.parametrize(
    ("installed", "ocr_result", "reason", "kept_text"),
    [
        (False, None, "OCR unavailable", False),
        (True, None, "local OCR failed", False),
        (True, "", "no usable text", False),
        (True, "~ | . ,\n\x0c", "no usable text", False),
        (True, READABLE, "unverified", True),
    ],
)
def test_scanned_page_always_needs_review(
    scanned_pdf: bytes, monkeypatch: pytest.MonkeyPatch, installed: bool, ocr_result: str | None, reason: str, kept_text: bool
) -> None:
    monkeypatch.setattr(readers, "ocr_available", lambda: installed)
    monkeypatch.setattr(readers, "_ocr_page", lambda page: ocr_result)
    doc = _read(scanned_pdf)
    assert doc.unreadable_pages, "a scanned page must be flagged for human review"
    assert any(reason in w for w in doc.warnings)
    assert not any("1600" in ln.text for ln in doc.lines), "OCR values must not reach extraction"
    assert ("1600" in doc.full_text) is kept_text


def test_ocr_engine_errors_are_reported_as_failure(scanned_pdf: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*a: object, **k: object) -> object:
        raise OSError("engine crashed")

    monkeypatch.setattr(readers, "ocr_available", lambda: True)
    monkeypatch.setattr(readers.subprocess, "run", broken)
    doc = _read(scanned_pdf)
    assert doc.unreadable_pages
    assert any("local OCR failed" in w for w in doc.warnings)
