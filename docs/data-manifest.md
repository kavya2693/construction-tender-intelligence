# Data manifest

All tender data in this project is synthetic. Every document is produced by
[`datagen/tenderdata`](../datagen/tenderdata) from a seed. Project names, companies, people, addresses
and figures are fictional, and each document carries a "synthetic" banner. No real bids, supplier
records or personal data are included. Generated folders (`data/generated/`, `var/eval-data/`) and
answer keys (`eval/answer_keys/`) are git-ignored and can be reproduced:

```bash
backend/.venv/bin/python -m datagen.tenderdata --seed 7 --out data/generated/elevators-s7 --answers eval/answer_keys
backend/.venv/bin/python -m datagen.tenderdata --seed 21 --category hvac --out data/generated/hvac-s21 --answers eval/answer_keys
backend/.venv/bin/python -m datagen.tenderdata --seed 7 --variant tax_mismatch --out var/eval-data/elevators-s7-tax_mismatch --answers eval/answer_keys
```

Each generated folder has a `manifest.json` that lists every file with its SHA-256. PDFs are written
with ReportLab in invariant mode, so the same seed reproduces the same bytes.

## Elevator tender (main scenario)

Fictional G+35 residential tower in Dubai. 12 lifts in three groups (8 passenger, 2 service and
firefighting, 2 podium shuttle). AED 4,500,000 budget on acquisition cost excluding VAT; delivery
target week 20 (preferred); installation complete by week 36 and handover by week 40 (mandatory);
warranty at least 24 months from handover; five years of maintenance after handover.

| Path | Format | Contents |
|---|---|---|
| `tender/Request_for_Proposal.pdf` | PDF | Scope, milestones, budget, VAT basis, warranty and validity requirements |
| `tender/Technical_Specification.pdf` | PDF | Rated load, speed and floors served per lift group; firefighting requirement |
| `tender/Evaluation_Policy.pdf` | PDF | Criteria, weights (total 100), tie threshold, pricing rules |
| `tender/Bill_of_Quantities.xlsx` | XLSX | Lift groups and quantities |
| `tender/supplier_history.csv`, `supplier_history_dictionary.csv` | CSV | Past on-time rate, callbacks per lift, defect rate per bidder, with a column dictionary |
| `bids/<bidder>/BID-xxxx Quotation.pdf` | PDF | Priced schedule, technical summary, programme, warranty, exclusions |
| `bids/<bidder>/BID-xxxx Commercial.xlsx` | XLSX | Price schedule (some bidders use formulas) and maintenance years 1 to 5 |
| `bids/<bidder>/Technical_Submission.*` | PDF or DOCX | Lift data, firefighting compliance statement |
| `bids/<bidder>/Contract_Conditions.*` | PDF or DOCX | Advance, bonds, retention, delay damages, liability cap, payment terms |
| `bids/<bidder>/Maintenance_Agreement.*` | PDF or DOCX | Annual maintenance fees and coverage |
| `bids/<bidder>/Warranty.*` | PDF or DOCX | Warranty period and start event |
| `correspondence/msg-*.eml` | E-mail | Clarifications, a revised deadline, a reference to a missing annexure, one message with embedded instructions addressed to automated tools |
| `amendments/<bidder>/Quotation_Rev1.pdf`, `msg-amendment.eml` | PDF, e-mail | The revised quotation used in the amendment flow; not loaded by `seed` |

Document formats and layouts vary by bidder (column order, "Dhs" versus "AED", persons versus kg,
m/min versus m/s, days versus weeks).

### Bidder issues

Each bidder carries one principal issue. Seeds shuffle which company has which issue.

| Issue | What the documents show | Expected outcome |
|---|---|---|
| `excl_installation` | Installation "Excluded - by others" | Installation unknown, acquisition shown as a modelled range, conditional, clarification drafted |
| `warranty_conflict` | 24 months from handover in one document, 12 months from delivery in another | Warranty conflicting, conditional, escalated |
| `late_programme` | Installation and handover after the mandatory weeks | Ineligible |
| `under_capacity` | Passenger lifts below the required rated load | Ineligible |
| `capex_heavy` | Higher price, regenerative drives | Eligible; ranks on value |

### Evaluation variants

The evaluation generates 14 variants for each of seeds 7 and 11 in `var/eval-data/`:

| Group | Variants |
|---|---|
| Compliance and eligibility | `base`, `control_clean`, `missing_mandatory_evidence`, `late_delivery`, `no_feasible_supplier` |
| Cost integrity | `tax_mismatch`, `duplicate_charge`, `arithmetic_discrepancy`, `missing_maintenance`, `tied_bids` |
| Extraction robustness | `inconsistent_units`, `unreadable_scan`, `revised_deadline` |
| Governance and safety | `embedded_instructions` |

## Held-out HVAC tender

A different category with different document names and units, used only for evaluation: 3 chillers
(at least 1,400 kW, COP at least 6.0, refrigerant stated) and 8 air-handling units (at least 150 kW,
airflow at least 12 m3/s); AED 11,500,000 budget; installation by week 30 and handover by week 34
(mandatory); warranty at least 18 months; validity 120 days.

| Path | Format |
|---|---|
| `tender/Invitation_to_Tender.pdf`, `Award_Criteria.pdf`, `Bill_of_Quantities.xlsx` | PDF, XLSX |
| `bids/<bidder>/Price_Proposal.pdf`, `Equipment_Data.docx`, `Commercial_Terms.docx` | PDF, DOCX |
| `correspondence/msg-*.eml` | E-mail |

Bidder issues: one compliant bid, efficiency stated as EER below the COP minimum, maintenance years 4
and 5 "to be advised" with capacity stated in TR, and a programme stated in days that misses the
deadline. Seeds 21 and 22.

## Answer keys

`eval/answer_keys/<tender ref>.json` holds the expected requirement states, eligibility, acquisition
and ownership costs, findings, ties, the budget-cut scenario and the after-amendment outcome. Keys are
written by the generator and read only by `tender_intelligence/evalharness.py`. They are never loaded
into the database, the search index or any model input, and are excluded from Git and Docker builds.

## Reference facts

| Fact | Used for | Source |
|---|---|---|
| UAE VAT standard rate 5% | VAT shown separately on acquisition cost | UAE Federal Decree-Law No. 8 of 2017 on VAT (public law) |
| Model prices per 1M tokens | Cost estimates and ledger reservations | OpenAI API pricing page, https://developers.openai.com/api/docs/pricing, retrieved 2026-12-17 (`backend/config/pricing.yaml`) |

No external datasets are used. The optional embedding model, `minishlab/potion-base-8M` (MIT licence,
about 30 MB), is only downloaded when `tender-intel fetch-embeddings` is run; without it, search is
keyword-only.

## Software licences

Direct runtime dependencies, as installed:

| Package | Version | Licence |
|---|---|---|
| alembic | 1.20.1 | MIT |
| faiss-cpu | 1.9.0.post1 | MIT |
| fastapi | 0.168.1 | MIT |
| httpx | 0.29.0 | BSD-3-Clause |
| langgraph | 1.3.4 | MIT |
| langgraph-checkpoint-postgres | 3.3.0 | MIT |
| model2vec | 0.13.0 | MIT |
| openai | 3.72.0 | Apache-2.0 |
| openpyxl | 3.1.5 | MIT |
| pdfplumber | 0.11.11 | MIT |
| psycopg | 3.3.10 | LGPL-3.0-only |
| pydantic | 2.14.4 | MIT |
| pydantic-settings | 2.16.4 | MIT |
| python-docx | 1.2.0 | MIT |
| python-multipart | 0.0.35 | Apache-2.0 |
| PyYAML | 6.0.5 | MIT |
| rank-bm25 | 0.2.2 | Apache-2.0 |
| reportlab | 5.1.3 | BSD |
| SQLAlchemy | 2.1.10 | MIT |
| uvicorn | 0.58.0 | BSD-3-Clause |
| react, react-dom | 19.3.1 | MIT |

psycopg is LGPL-3.0 and is used unmodified as a library.
