import pytest

import slimctx.store as store_mod


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Keep every test's store out of the real ~/.slimctx."""
    monkeypatch.setenv("SLIMCTX_HOME", str(tmp_path))
    monkeypatch.setattr(store_mod, "_default", None)
    yield tmp_path
