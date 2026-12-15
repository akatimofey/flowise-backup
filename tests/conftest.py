"""Shared fixtures. All tests use synthetic data; nothing contacts a real server."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from flowise_backup.client import FlowiseClient  # noqa: E402
from flowise_backup.selftest import SELFTEST_URL, FakeOpener, synthetic_data  # noqa: E402

# A distinctive fake key, so leak checks can search for it.
KEY = 'fb-test-KEY-6f1c0d2e-DO-NOT-LEAK'


@pytest.fixture
def data():
    return synthetic_data()


@pytest.fixture
def make_client():
    def factory(data=None, **kwargs):
        opener = FakeOpener(synthetic_data() if data is None else data, **kwargs)
        return FlowiseClient(SELFTEST_URL, KEY, opener=opener), opener
    return factory


@pytest.fixture
def collect():
    events = []
    return events


def files_under(root: Path):
    return sorted(p for p in root.rglob('*') if p.is_file())
