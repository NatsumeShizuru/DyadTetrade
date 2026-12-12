"""Keep API tests independent of any user's local paper account or market store."""

import os
import tempfile
from pathlib import Path

import pytest

_test_dir = tempfile.TemporaryDirectory(prefix="dyadtetrade-test-")
_root = Path(_test_dir.name)
os.environ["DYADTETRADE_SQLITE_URL"] = f"sqlite+aiosqlite:///{(_root / 'tests.db').as_posix()}"
os.environ["DYADTETRADE_DUCKDB_PATH"] = str(_root / "tests.duckdb")
os.environ["DYADTETRADE_EXECUTION_MODE"] = "paper"
os.environ["DYADTETRADE_ENABLE_LIVE_TRADING"] = "false"


def pytest_sessionfinish(session: pytest.Session) -> None:
    import asyncio

    from dyadtetrade.db.session import engine

    asyncio.run(engine.dispose())
    _test_dir.cleanup()
