import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import config  # noqa: E402


@pytest.fixture
def cfg():
    return config.load()
