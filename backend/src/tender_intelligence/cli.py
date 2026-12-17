"""Command line entry point: tender-intel <command>."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

from .settings import BACKEND_DIR, REPO_DIR, get_settings


def cmd_migrate(_: argparse.Namespace) -> None:
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND_DIR, check=True)
    from .graph import setup_checkpointer

    setup_checkpointer()
    print("database migrated; checkpoint tables ready")


def cmd_seed(a: argparse.Namespace) -> None:
    from .db.session import session_scope
    from .services import load_folder

    root = Path(a.folder).resolve()
    if not (root / "tender").exists():
        raise SystemExit(f"{root} does not look like a tender folder (missing tender/)")
    with session_scope() as s:
        t = load_folder(s, root, a.title or root.name, a.category, synthetic=True)
        print(json.dumps({"tender_id": t.id, "ref": t.ref, "version": t.version}))


def cmd_ledger(a: argparse.Namespace) -> None:
    from .db.session import session_scope
    from .llm.ledger import Ledger

    led = Ledger()
    with session_scope() as s:
        if a.action == "init":
            st = led.initialise(s, Decimal(a.cap or str(get_settings().llm_max_budget_usd)))
        elif a.action == "set-cap":
            st = led.set_cap(s, Decimal(a.cap), actor="cli")
        else:
            st = led.state(s)
        print(json.dumps(st.as_dict(), indent=2))


def cmd_run(a: argparse.Namespace) -> None:
    from .db.models import AnalysisRun
    from .db.session import session_scope
    from .graph import start_run

    run_id = start_run(a.tender_id, actor="cli", mode=a.mode)
    with session_scope() as s:
        run = s.get(AnalysisRun, run_id)
        assert run is not None
        print(json.dumps({"run_id": run_id, "status": run.status, "recommendation": (run.result or {}).get("recommendation")}, indent=2, default=str))


def cmd_eval(a: argparse.Namespace) -> None:
    from . import evalharness

    if a.mode == "live":
        raise SystemExit("live evaluation: use tender-intel eval-live (prints a cost estimate; --execute makes paid calls)")
    result = evalharness.run_deterministic() if a.mode == "deterministic" else evalharness.run_mock()
    path = evalharness.write(a.mode, result)
    for m in result.get("metrics", []):
        print(f"{m['name']}: {m['numerator']}/{m['denominator']}")
    print(f"written {path}")
    failed = [m["name"] for m in result.get("metrics", []) if m["numerator"] != m["denominator"]]
    if result.get("status") != "complete" or not result.get("metrics"):
        raise SystemExit(f"{a.mode} evaluation did not run: {result.get('note', result.get('status'))}")
    if failed:
        raise SystemExit(f"{a.mode} evaluation failed: {', '.join(failed)}")


def cmd_eval_live(a: argparse.Namespace) -> None:
    import os

    from . import evalharness, heldout
    from .db.session import session_scope
    from .llm.ledger import Ledger
    from .settings import get_settings

    if a.execute and not a.label:
        raise SystemExit("--execute needs --label; results go to a new file and never replace earlier ones")
    if a.label and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", a.label):
        raise SystemExit("--label may use lower-case letters, digits and hyphens only")
    out_name = f"live-{a.suite}-{a.label}"
    if a.execute and (evalharness.RESULTS / f"{out_name}.json").exists():
        raise SystemExit(f"eval/results/{out_name}.json already exists; choose another --label")
    if a.suite == "heldout":
        cases: list[str] = []
        est = heldout.estimate(a.model, a.repeats)
    else:
        cases = evalharness.PILOT_CASES if a.cases == "pilot" else list(evalharness.LIVE_CASES) if a.cases == "all" else a.cases.split(",")
        unknown = [c for c in cases if c not in evalharness.LIVE_CASES]
        if unknown:
            raise SystemExit(f"unknown cases: {unknown}; choose from {list(evalharness.LIVE_CASES)}")
        est = evalharness.estimate_live(a.model, cases, a.repeats)
    with session_scope() as s:
        ledger = Ledger().state(s).as_dict()
    print(json.dumps({"estimate": est, "ledger": ledger}, indent=2))
    if not a.execute:
        print("dry run only: no model calls were made")
        return
    if a.max_usd is None or a.confirm_spend != a.max_usd:
        raise SystemExit("--execute needs --max-usd and the same amount repeated in --confirm-spend")
    limit = Decimal(a.max_usd)
    if limit <= 0 or limit > Decimal(str(get_settings().llm_max_budget_usd)):
        raise SystemExit("spending limit must be positive and within LLM_MAX_BUDGET_USD")
    os.environ["OPENAI_MODEL"] = a.model
    get_settings.cache_clear()
    if a.suite == "heldout":
        result = heldout.run_live(a.model, a.repeats, limit)
    else:
        result = evalharness.run_live(a.model, cases, a.repeats, limit, a.phase)
    path = evalharness.write(out_name, result)
    for m in result["metrics"]:
        print(f"{m['name']}: {m['numerator']}/{m['denominator']}")
    print(f"spent USD {result['spent_usd']} of {result['limit_usd']}; written {path}")


# Read-only operations an assistant connector may call. Decisions, uploads, parameter changes and
# anything that starts paid work stay out of the connector.
CONNECTOR_SCOPE = {
    ("/api/tenders", "get"),
    ("/api/tenders/{tid}", "get"),
    ("/api/tenders/{tid}/evaluation", "get"),
    ("/api/tenders/{tid}/scenario", "post"),
    ("/api/tenders/{tid}/search", "get"),
    ("/api/tenders/{tid}/clarifications", "get"),
    ("/api/tenders/{tid}/runs", "get"),
    ("/api/tenders/{tid}/runs/{rid}", "get"),
}


def cmd_export_openapi(a: argparse.Namespace) -> None:
    from .api import app

    spec = app.openapi()
    if a.scope == "connector":
        spec = json.loads(json.dumps(spec))
        spec["paths"] = {
            path: {m: op for m, op in ops.items() if (path, m) in CONNECTOR_SCOPE}
            for path, ops in spec["paths"].items()
            if any((path, m) in CONNECTOR_SCOPE for m in ops)
        }
        spec["info"]["title"] = "Tender Intelligence (read-only connector scope)"
        spec["servers"] = [{"url": a.server}]
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(spec, indent=2) + "\n")
    print(f"{len(spec['paths'])} paths written to {out}")


def cmd_fetch_embeddings(_: argparse.Namespace) -> None:
    target = get_settings().embedding_model_dir
    print(f"Downloading minishlab/potion-base-8M (about 30 MB, MIT licence) to {target}")
    from huggingface_hub import snapshot_download

    snapshot_download("minishlab/potion-base-8M", local_dir=str(target), allow_patterns=["*.json", "*.safetensors", "*.md", "LICENSE*"])
    print("done")


def main() -> None:
    ap = argparse.ArgumentParser(prog="tender-intel")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate").set_defaults(fn=cmd_migrate)
    p = sub.add_parser("seed")
    p.add_argument("folder", nargs="?", default=str(REPO_DIR / "data" / "generated" / "elevators-s7"))
    p.add_argument("--category", default="elevators")
    p.add_argument("--title", default="Vertical transportation package - Halcyon Heights (synthetic)")
    p.set_defaults(fn=cmd_seed)
    p = sub.add_parser("ledger")
    p.add_argument("action", choices=["init", "status", "set-cap"])
    p.add_argument("--cap")
    p.set_defaults(fn=cmd_ledger)
    p = sub.add_parser("run")
    p.add_argument("tender_id")
    p.add_argument("--mode", choices=["offline", "mock", "live"])
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("eval")
    p.add_argument("mode", choices=["deterministic", "mock", "live"])
    p.set_defaults(fn=cmd_eval)
    p = sub.add_parser("eval-live", help="estimate (default) or run the live-model evaluation")
    p.add_argument("--model", required=True)
    p.add_argument("--cases", default="pilot", help="pilot, all, or a comma-separated list")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--phase", choices=["pilot", "full"], default="pilot")
    p.add_argument("--execute", action="store_true", help="make paid calls; without it only the estimate is printed")
    p.add_argument("--max-usd")
    p.add_argument("--confirm-spend")
    p.add_argument("--suite", choices=["benchmark", "heldout"], default="benchmark")
    p.add_argument("--label", help="name for the results file: eval/results/live-<suite>-<label>.json")
    p.set_defaults(fn=cmd_eval_live)
    p = sub.add_parser("export-openapi")
    p.add_argument("--scope", choices=["full", "connector"], default="connector")
    p.add_argument("--server", default="https://tender-intelligence.example.invalid")
    p.add_argument("--out", default=str(REPO_DIR / "docs" / "connectors" / "openapi-connector.json"))
    p.set_defaults(fn=cmd_export_openapi)
    sub.add_parser("fetch-embeddings").set_defaults(fn=cmd_fetch_embeddings)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
