"""Unit-aware value parsers. Each returns (normalised value, note) or None."""

from __future__ import annotations

import math
import re
from decimal import Decimal

PERSON_KG = 75
WEEKS_PER_MONTH = Decimal("4.345")
TR_TO_KW = Decimal("3.517")

MONEY_RE = re.compile(r"\(?-?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?\)?|\(?-?\d+\.\d{2}\)?")
INT_RE = re.compile(r"(?<![\w.,-])\d{1,4}(?![\w.,])")
WORD_NUM = {"twelve": 12, "eighteen": 18, "twenty-four": 24, "thirty-six": 36, "sixty": 60, "ninety": 90}

Parsed = tuple[object, str | None]


def money_values(text: str) -> list[Decimal]:
    out = []
    for m in MONEY_RE.finditer(text):
        tok = m.group(0)
        neg = (tok.startswith("(") and tok.endswith(")")) or tok.startswith("-")
        v = Decimal(tok.strip("()-").replace(",", ""))
        out.append(-v if neg else v)
    return out


def load_kg(text: str, header: str = "") -> Parsed | None:
    t = text.lower()
    m = re.search(r"(\d[\d,]*)\s*kg", t)
    if m:
        return int(m.group(1).replace(",", "")), None
    m = re.search(r"(\d+)\s*(persons|passengers|pax|people)", t)
    if m:
        n = int(m.group(1))
        return n * PERSON_KG, f"{n} persons converted at {PERSON_KG} kg/person"
    if "kg" in header.lower():
        m = re.fullmatch(r"\s*(\d[\d,]*)\s*", t)
        if m:
            return int(m.group(1).replace(",", "")), None
    if "person" in header.lower():
        m = re.fullmatch(r"\s*(\d+)\s*", t)
        if m:
            return int(m.group(1)) * PERSON_KG, f"{m.group(1)} persons converted at {PERSON_KG} kg/person"
    return None


def speed_ms(text: str, header: str = "") -> Parsed | None:
    t = text.lower()
    m = re.search(r"(\d+(?:\.\d+)?)\s*m/s", t)
    if m:
        return Decimal(m.group(1)), None
    m = re.search(r"(\d+(?:\.\d+)?)\s*m/min", t)
    if m:
        v = (Decimal(m.group(1)) / 60).quantize(Decimal("0.01"))
        return v, f"{m.group(1)} m/min converted to m/s"
    h = header.lower()
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", t)
    if m and "m/s" in h:
        return Decimal(m.group(1)), None
    if m and "m/min" in h:
        return (Decimal(m.group(1)) / 60).quantize(Decimal("0.01")), "converted from m/min"
    return None


def capacity_kw(text: str, header: str = "") -> Parsed | None:
    t = text.lower()
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*kw(?!h)", t)
    if m:
        return Decimal(m.group(1).replace(",", "")), None
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(tr|tons? of refrigeration|rt)\b", t)
    if m:
        tr = Decimal(m.group(1).replace(",", ""))
        return (tr * TR_TO_KW).quantize(Decimal("0.1")), f"{tr} TR converted at {TR_TO_KW} kW/TR"
    h = header.lower()
    m = re.fullmatch(r"\s*(\d[\d,]*(?:\.\d+)?)\s*", t)
    if m and "kw" in h:
        return Decimal(m.group(1).replace(",", "")), None
    if m and ("tr" in re.findall(r"\b\w+\b", h) or "tons" in h):
        tr = Decimal(m.group(1).replace(",", ""))
        return (tr * TR_TO_KW).quantize(Decimal("0.1")), f"{tr} TR converted at {TR_TO_KW} kW/TR"
    return None


def cop(text: str, header: str = "") -> Parsed | None:
    t = text.lower()
    m = re.search(r"cop\s*[:=]?\s*(\d+(?:\.\d+)?)", t)
    if m:
        return Decimal(m.group(1)), None
    m = re.search(r"eer\s*[:=]?\s*(\d+(?:\.\d+)?)", t)
    if m:
        v = Decimal(m.group(1))
        if v > 7:
            return (v / Decimal("3.412")).quantize(Decimal("0.01")), "EER (Btu/Wh) converted to COP"
        return v, None
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", t)
    if m and ("cop" in header.lower() or "efficiency" in header.lower()):
        return Decimal(m.group(1)), None
    return None


def airflow_m3s(text: str, header: str = "") -> Parsed | None:
    t = text.lower()
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(m3/s|m³/s)", t)
    if m:
        return Decimal(m.group(1).replace(",", "")), None
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*l/s", t)
    if m:
        return (Decimal(m.group(1).replace(",", "")) / 1000).quantize(Decimal("0.001")), "l/s converted to m3/s"
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*cfm", t)
    if m:
        return (Decimal(m.group(1).replace(",", "")) * Decimal("0.000471947")).quantize(Decimal("0.001")), "CFM converted to m3/s"
    m = re.fullmatch(r"\s*(\d[\d,]*(?:\.\d+)?)\s*", t)
    if m and "m3/s" in header.lower():
        return Decimal(m.group(1).replace(",", "")), None
    return None


def integer(text: str, header: str = "") -> Parsed | None:
    m = re.fullmatch(r"\s*(\d{1,4})\s*", text)
    return (int(m.group(1)), None) if m else None


PARSERS = {
    "load_kg": load_kg,
    "speed_ms": speed_ms,
    "capacity_kw": capacity_kw,
    "cop": cop,
    "airflow_m3s": airflow_m3s,
    "integer": integer,
}


def duration_weeks(text: str) -> Parsed | None:
    t = text.lower()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(weeks?|wks?)\b", t)
    if m:
        v = Decimal(m.group(1))
        w = math.ceil(v)
        return w, (None if v == w else f"{v} weeks rounded up to {w}")
    m = re.search(r"(\d+)\s*(calendar\s+)?days?\b", t)
    if m:
        d = int(m.group(1))
        w = math.ceil(d / 7)
        return w, f"{d} days converted to weeks" + ("" if d % 7 == 0 else " (rounded up)")
    m = re.search(r"(\d+(?:\.\d+)?)\s*months?\b", t)
    if m:
        mo = Decimal(m.group(1))
        w = math.ceil(mo * WEEKS_PER_MONTH)
        return w, f"assumption: {mo} months x {WEEKS_PER_MONTH} weeks/month, rounded up"
    return None


def months(text: str) -> int | None:
    t = text.lower()
    m = re.search(r"\((\d+)\)\s*months", t) or re.search(r"(\d+)\s*months", t)
    if m:
        return int(m.group(1))
    for w, n in WORD_NUM.items():
        if re.search(rf"\b{w}\s*months", t):
            return n
    return None


def start_event(text: str) -> str | None:
    t = text.lower()
    m = re.search(r"from (?:the )?(?:date of )?(handover|delivery|commissioning|installation|taking over|practical completion|shipment)", t)
    if not m:
        return None
    ev = m.group(1)
    return {"taking over": "handover", "practical completion": "handover"}.get(ev, ev)


def percent(text: str, after: str) -> Decimal | None:
    m = re.search(after + r"[^%\d]{0,40}?(\d+(?:\.\d+)?)\s*%", text, re.IGNORECASE)
    return Decimal(m.group(1)) if m else None
