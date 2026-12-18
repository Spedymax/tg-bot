import os
from contextlib import asynccontextmanager
import shutil
import subprocess
import tempfile
import pytest


def pytest_collection_modifyitems(items):
    """Auto-mark all async test functions with pytest.mark.asyncio."""
    for item in items:
        if item.get_closest_marker("asyncio") is None:
            if hasattr(item, "function") and __import__("asyncio").iscoroutinefunction(item.function):
                item.add_marker(pytest.mark.asyncio)


@pytest.fixture(autouse=True)
def _no_real_llm_keys(monkeypatch):
    """Tests must never reach paid providers. Run from the prod checkout, config.settings loads the
    real .env (OpenRouter/Together/Gemini keys) and fallback chains would make live, billed calls.
    A test that needs a key sets a fake one explicitly (monkeypatch.setattr(..., "x"))."""
    import os
    import sys
    src = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "src"))
    # src/ must win over the repo root: pytest puts the root first (tests/ is a package), and the root's
    # legacy config.py (scripts/songs.py) would shadow the src/config package for every later test.
    sys.path[:] = [src] + [p for p in sys.path if os.path.normpath(p or ".") != src]
    if not hasattr(sys.modules.get("config"), "__path__"):
        sys.modules.pop("config", None)
    try:
        from config.settings import Settings
    except Exception:
        return
    for name in ("OPENROUTER_API_KEY", "TOGETHER_API_KEY", "GEMINI_API_KEY", "BRAVE_API_KEY"):
        if hasattr(Settings, name):
            monkeypatch.setattr(Settings, name, None, raising=False)


class LocalDB:
    def __init__(self, path):
        self.path = path

    @asynccontextmanager
    async def connection(self):
        import psycopg
        async with await psycopg.AsyncConnection.connect(
                host=self.path, dbname="postgres", user="slot_test") as conn:
            yield conn

    async def execute_query_strict(self, sql, args=()):
        async with self.connection() as conn:
            cur = await conn.execute(sql, args)
            return await cur.fetchall() if cur.description else []


@pytest.fixture
def local_db(monkeypatch):
    for key in ("PGHOSTADDR", "PGSERVICE", "PGPORT", "PGOPTIONS"):
        monkeypatch.delenv(key, raising=False)
    if not all(shutil.which(cmd) for cmd in ("initdb", "pg_ctl")) or (
            hasattr(os, "geteuid") and os.geteuid() == 0):
        pytest.skip("needs local PostgreSQL tools and a non-root user")
    with tempfile.TemporaryDirectory(dir="/tmp") as path:
        data = path + "/data"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        subprocess.run(["initdb", "-D", data, "-U", "slot_test", "-A", "trust",
                        "--locale=C", "-E", "UTF8"], check=True, env=env, stdout=subprocess.DEVNULL)
        ctl = ["pg_ctl", "-D", data, "-w"]
        subprocess.run(ctl + ["-l", path + "/log", "-o", f"-h '' -k {path}", "start"],
                       env=env, check=True)
        try:
            yield LocalDB(path)
        finally:
            subprocess.run(ctl + ["-m", "fast", "stop"], env=env, check=True)
