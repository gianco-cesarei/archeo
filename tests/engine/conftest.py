"""Engine tests run with one yt-dlp slot, exactly like the web (ARCHEO_PARALLEL=1)."""
import os
import sys
from pathlib import Path

os.environ["ARCHEO_PARALLEL"] = "1"
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest


@pytest.fixture(autouse=True)
def reset_provider_cooldowns():
    """Same autouse fixture as the backend's tests/conftest.py."""
    from engine.download_engine import PROVIDER_COOLDOWNS
    PROVIDER_COOLDOWNS.clear()
    yield
    PROVIDER_COOLDOWNS.clear()
