import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def clear_cache():
    """Start every test with an empty cache, so throttle and budget counters are zero."""
    cache.clear()
    yield
    cache.clear()
