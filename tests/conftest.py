import pytest

import siftctx.store as store_mod
from siftctx import accounts, config, limits


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Keep every test's store out of the real ~/.siftctx."""
    monkeypatch.setenv("SIFTCTX_HOME", str(tmp_path))
    monkeypatch.setattr(store_mod, "_default", None)
    monkeypatch.setattr(limits, "_latest", None)
    monkeypatch.setattr(limits, "_saved_at", {})
    monkeypatch.setattr(accounts, "_FOLDERS_CACHE", {})
    config.current.cache_clear()
    yield tmp_path
    config.current.cache_clear()
