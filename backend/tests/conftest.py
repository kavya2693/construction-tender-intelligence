import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
ADMIN_URL = os.environ.get("TEST_ADMIN_DATABASE_URL", "postgresql://tender:tender@127.0.0.1:5433/postgres")
TEST_DB = "tender_intelligence_test"


def _session_env(tmp: Path) -> None:
    os.environ["DATABASE_URL"] = ADMIN_URL.rsplit("/", 1)[0].replace("postgresql://", "postgresql+psycopg://") + f"/{TEST_DB}"
    os.environ["STORAGE_DIR"] = str(tmp / "storage")
    os.environ["LEDGER_FLOOR_PATH"] = str(tmp / "floor.jsonl")
    os.environ["APP_MODE"] = "offline"
    os.environ["LIVE_CALLS_ENABLED"] = "false"
    os.environ["OPENAI_API_KEY"] = ""


@pytest.fixture(scope="session", autouse=True)
def database(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    tmp = tmp_path_factory.mktemp("ti")
    _session_env(tmp)
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        c.execute(f"CREATE DATABASE {TEST_DB}")
    from tender_intelligence.settings import get_settings

    get_settings.cache_clear()
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, check=True, env=os.environ.copy(), capture_output=True)
    from tender_intelligence import graph
    from tender_intelligence.db.session import reset_caches

    reset_caches()
    graph.setup_checkpointer()
    yield
    graph.reset_graph()
    reset_caches()


@pytest.fixture(scope="session")
def elevator_folder(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict]:
    import json

    out = tmp_path_factory.mktemp("gen") / "elevators-s7"
    keys = tmp_path_factory.mktemp("keys")
    subprocess.run(
        [sys.executable, "-m", "datagen.tenderdata", "--seed", "7", "--out", str(out), "--answers", str(keys)], cwd=REPO, check=True, capture_output=True
    )
    ref = json.loads((out / "manifest.json").read_text())["tender_ref"]
    return out, json.loads((keys / f"{ref}.json").read_text())


@pytest.fixture()
def seeded(elevator_folder: tuple[Path, dict]) -> Iterator[tuple[str, dict, Path]]:
    from tender_intelligence.db.session import session_scope
    from tender_intelligence.services import load_folder

    folder, key = elevator_folder
    with session_scope() as s:
        t = load_folder(s, folder, "Elevator test tender", "elevators")
        tid = t.id
    yield tid, key, folder
