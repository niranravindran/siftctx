import pytest

import siftctx.store as store_mod
from siftctx import config


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Keep every test's store out of the real ~/.siftctx."""
    monkeypatch.setenv("SIFTCTX_HOME", str(tmp_path))
    monkeypatch.setattr(store_mod, "_default", None)
    config.current.cache_clear()
    yield tmp_path
    config.current.cache_clear()
