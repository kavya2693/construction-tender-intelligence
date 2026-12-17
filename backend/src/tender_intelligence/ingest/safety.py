"""Upload validation. Every upload is untrusted: filenames are never used as paths, macro-enabled
and unknown formats are rejected, and archives are unpacked only within strict limits."""

from __future__ import annotations

import io
import re
import stat
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath

ALLOWED = {".pdf", ".docx", ".xlsx", ".csv", ".eml", ".txt"}
REJECTED_HINT = {".xlsm": "macro-enabled workbook", ".docm": "macro-enabled document", ".xls": "legacy binary workbook", ".doc": "legacy binary document"}
MAX_ARCHIVE_ENTRIES = 200
MAX_ARCHIVE_TOTAL = 200 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100


class UploadRejected(ValueError):
    pass


@dataclass
class CheckedFile:
    filename: str
    suffix: str
    data: bytes
    warnings: list[str]


def display_name(name: str) -> str:
    base = PurePosixPath(name.replace("\\", "/")).name
    base = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", base).strip(" .")
    return base[:180] or "upload"


def _suffix(name: str) -> str:
    return PurePosixPath(name.lower()).suffix


def check_file(name: str, data: bytes, max_bytes: int) -> CheckedFile:
    fname = display_name(name)
    suffix = _suffix(fname)
    if len(data) == 0:
        raise UploadRejected("empty file")
    if len(data) > max_bytes:
        raise UploadRejected(f"file exceeds {max_bytes // (1024 * 1024)} MB limit")
    if suffix in REJECTED_HINT:
        raise UploadRejected(f"{REJECTED_HINT[suffix]} files are not accepted")
    if suffix not in ALLOWED:
        raise UploadRejected(f"unsupported file type {suffix or '(none)'}")
    warnings: list[str] = []
    if suffix == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise UploadRejected("file content is not a PDF")
        if b"/JavaScript" in data or b"/JS " in data:
            warnings.append("PDF contains JavaScript actions; they are ignored")
        if b"/EmbeddedFile" in data:
            warnings.append("PDF contains embedded files; they are not extracted")
    elif suffix in (".docx", ".xlsx"):
        warnings += _check_office(data)
    else:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as e:
            raise UploadRejected("text file is not valid UTF-8") from e
    return CheckedFile(fname, suffix, data, warnings)


def _check_office(data: bytes) -> list[str]:
    if not data.startswith(b"PK"):
        raise UploadRejected("file content is not an Office Open XML package")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise UploadRejected("corrupt Office package") from e
    names = zf.namelist()
    if "[Content_Types].xml" not in names:
        raise UploadRejected("not an Office Open XML package")
    _check_archive_limits(zf)
    warnings = []
    lowered = [n.lower() for n in names]
    if any(n.endswith("vbaproject.bin") for n in lowered):
        raise UploadRejected("package contains macros")
    if any("externallink" in n for n in lowered):
        warnings.append("workbook references external links; links are not followed")
    if any(n.endswith(".rels") and b'TargetMode="External"' in zf.read(n) for n in names if n.endswith(".rels")):
        warnings.append("package has external relationships; they are not followed")
    return warnings


def _check_archive_limits(zf: zipfile.ZipFile) -> None:
    infos = zf.infolist()
    if len(infos) > MAX_ARCHIVE_ENTRIES:
        raise UploadRejected("archive has too many entries")
    total = 0
    for info in infos:
        total += info.file_size
        if info.compress_size and info.file_size / max(info.compress_size, 1) > MAX_COMPRESSION_RATIO:
            raise UploadRejected("archive compression ratio is suspicious")
    if total > MAX_ARCHIVE_TOTAL:
        raise UploadRejected("archive expands beyond the size limit")


def unpack_bundle(data: bytes, max_bytes: int) -> list[CheckedFile]:
    """Unpacks a .zip bundle of tender documents into memory, never onto disk."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise UploadRejected("corrupt archive") from e
    _check_archive_limits(zf)
    out: list[CheckedFile] = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = info.filename
        p = PurePosixPath(name.replace("\\", "/"))
        if p.is_absolute() or ".." in p.parts or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            raise UploadRejected(f"archive entry has an unsafe path: {name!r}")
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise UploadRejected("archive contains a symbolic link")
        if _suffix(name) == ".zip":
            raise UploadRejected("nested archives are not accepted")
        if p.name.startswith(".") or "__MACOSX" in p.parts:
            continue
        out.append(check_file(p.name, zf.read(info), max_bytes))
    return out
