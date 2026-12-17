# Copilot Studio connector

Status:

| Part | State |
|---|---|
| Read-only OpenAPI description (`openapi-connector.json`) | Generated from the running API |
| Connector import into Power Platform / Copilot Studio | Not done; not tested |
| Live use from a Copilot agent | Not verified |

The application runs on `127.0.0.1` and must not be exposed to the internet to make this work. A
connector needs an HTTPS endpoint that your organisation hosts behind its own authentication (for
example an internal gateway with Microsoft Entra ID). Setting that up is outside this project.

## Scope

The connector exposes only read and what-if operations:

| Operation | Purpose |
|---|---|
| `GET /api/tenders` | List tenders |
| `GET /api/tenders/{tid}` | Overview: requirements, bidders, recommendation |
| `GET /api/tenders/{tid}/evaluation` | Full evaluation with evidence references |
| `POST /api/tenders/{tid}/scenario` | What-if budget, deadline or weights; changes nothing |
| `GET /api/tenders/{tid}/search` | Search the tender's documents |
| `GET /api/tenders/{tid}/clarifications` | Clarification drafts and their status |
| `GET /api/tenders/{tid}/runs`, `/runs/{rid}` | Analysis runs and their timelines |

Uploads, parameter changes, analysis runs, approvals and anything that can start paid model work are
deliberately left out. Approval stays in the application, bound to a named reviewer and authority limit.

## Regenerate the description

```bash
cd backend
uv run tender-intel export-openapi --scope connector --server https://<your-internal-host>
```

The output is OpenAPI 3.1, as FastAPI produces it. Check the import requirements of your Power
Platform environment before importing; custom connectors have historically required OpenAPI 2.0, in
which case convert the file first.

## Setup outline

1. Host the backend behind your organisation's HTTPS gateway with authentication. Requests need an
   `X-Demo-User` header only in this demo; a real deployment replaces demo users with real identity.
2. In Power Apps or Copilot Studio, create a custom connector from the OpenAPI file and set the host
   and security scheme to match your gateway.
3. Add the connector's operations as tools in a Copilot Studio agent. Describe each one plainly, for
   example "Get the evaluation of a tender, with evidence for each figure".
4. Tell the agent that recommendations are for human review and that it cannot approve or award.
