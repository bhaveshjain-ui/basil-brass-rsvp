import os

import pytest

from basil_brass import clock


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Every test gets its own empty database; the real data/ file is never touched."""
    path = tmp_path / "test.db"
    monkeypatch.setenv("BASIL_BRASS_DB", str(path))
    # Always start from the safe default: simulated email, no credentials.
    monkeypatch.setenv("BASIL_BRASS_SCHEDULER", "off")   # tests drive the scheduler by hand
    clock.reset()
    for name in list(os.environ):
        if name.startswith("BASIL_BRASS_") and name not in ("BASIL_BRASS_DB", "BASIL_BRASS_SCHEDULER"):
            monkeypatch.delenv(name)
    yield path
    clock.reset()
