import os
import uuid
import pytest
from memory_service.stm import STM


@pytest.fixture
def stm():
    value = STM(os.getenv('MEMORY_TEST_REDIS_URL', 'redis://redis-test:6379/15'), prefix='memory-test:'+uuid.uuid4().hex+':')
    value.client.ping()  # An actual Redis is required, never silently skipped in CI.
    yield value
    keys = list(value.client.scan_iter(match=value.prefix+'*'))
    if keys:
        value.client.delete(*keys)
    value.close()

