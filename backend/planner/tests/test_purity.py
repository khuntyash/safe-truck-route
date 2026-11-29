"""The pure service modules must not load Django or requests (CLAUDE.md rule).

Each check runs in a fresh Python process, because pytest has already loaded Django here.
"""

import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2]
PURE_MODULES = ["risk", "geo", "checkpoints", "heatmap", "hour_pick", "timeutil"]


@pytest.mark.parametrize("name", PURE_MODULES)
def test_pure_module_does_not_import_django_or_requests(name):
    code = (
        "import sys; "
        f"import planner.services.{name}; "
        "print('django' in sys.modules, 'requests' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND_DIR, capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "False False"
