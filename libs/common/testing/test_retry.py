import asyncio
import time
import pytest
from common.retry import retry, retry_async


def test_temporary_errors_recover_and_report_attempts(monkeypatch):
    monkeypatch.setenv('RETRY_BASE_DELAY','0')
    calls, trace = [], []
    def request():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError()
        return 'ready'
    assert retry(request, on_retry=lambda attempt, _: trace.append(attempt)) == 'ready'
    assert len(calls) == 3 and trace == [1,2]


def test_bad_request_does_not_retry():
    calls = []
    def request():
        calls.append(1)
        raise ValueError('bad input')
    with pytest.raises(ValueError):
        retry(request)
    assert len(calls) == 1


def test_expired_deadline_never_starts_request():
    calls = []
    async def request():
        calls.append(1)
    with pytest.raises(TimeoutError):
        asyncio.run(retry_async(request, deadline=time.monotonic()-1))
    assert calls == []
