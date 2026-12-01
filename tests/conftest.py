"""Keep shell startup separate from each deterministic wrapper invocation."""
import os
import tempfile
from pathlib import Path

import pytest

from powershell_startup import prepare_powershell
from test_wrappers import _resolve_powershell


@pytest.fixture(scope='session', autouse=True)
def powershell_startup():
    # Fail on startup/module errors; never turn them into skips or retries.
    prepare_powershell(_resolve_powershell())


@pytest.fixture(autouse=True)
def _isolate_temp_from_parent_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Stop git from walking out of pytest's temp tree into a host home repo."""
    ceilings = [str(tmp_path.parent.resolve()), str(Path(tempfile.gettempdir()).resolve())]
    existing = os.environ.get("GIT_CEILING_DIRECTORIES")
    if existing:
        ceilings.append(existing)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.pathsep.join(dict.fromkeys(ceilings)))
