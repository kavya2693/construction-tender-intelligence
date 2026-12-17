"""Loads a tender folder laid out as tender/, bids/<supplier>/ and correspondence/."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .pipeline import DocInput

SKIP = {"manifest.json"}


def folder_inputs(root: Path, include_amendments: bool = False) -> tuple[list[DocInput], list[str]]:
    inputs: list[DocInput] = []
    suppliers = sorted(p.name for p in (root / "bids").iterdir() if p.is_dir()) if (root / "bids").exists() else []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name in SKIP or path.name.startswith("."):
            continue
        rel = path.relative_to(root)
        if rel.parts[0] == "amendments" and not include_amendments:
            continue
        supplier = rel.parts[1] if rel.parts[0] in ("bids", "amendments") and len(rel.parts) > 2 else None
        data = path.read_bytes()
        doc_id = hashlib.sha256(data).hexdigest()[:16]
        inputs.append(DocInput(doc_id, 1, path.name, path.suffix.lower(), data, supplier))
    return inputs, suppliers
