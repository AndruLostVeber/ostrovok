"""Единственный слой повторов HTTP: бюджет источника и дедлайн gRPC-хода."""
import contextvars
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from common.retry import retry, temporary

_deadline = contextvars.ContextVar("parsing_deadline", default=None)
_metrics = contextvars.ContextVar("parsing_http_metrics", default=None)


@contextmanager
def request_scope(deadline=None):
    token = _deadline.set(deadline)
    try:
        yield
    finally:
        _deadline.reset(token)


@contextmanager
def measured():
    metrics = {"attempts": 0, "http_code": None}
    parent = _metrics.get()
    token = _metrics.set(metrics)
    try:
        yield metrics
    finally:
        _metrics.reset(token)
        if parent is not None:
            parent['attempts'] += metrics['attempts']
            parent['http_code'] = metrics['http_code']


def temporary_network(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return temporary(exc)
    return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, OSError))


def read(request, *, timeout, attempts, budget):
    """Timeout включает чтение тела; число попыток относится к urlopen, без внешнего retry."""
    deadline = min(time.monotonic()+budget, _deadline.get() or float("inf"))
    def once():
        remaining = deadline-time.monotonic()
        if remaining <= 0:
            raise TimeoutError("истёк дедлайн источника")
        metrics = _metrics.get()
        if metrics is not None:
            metrics["attempts"] += 1
        try:
            with urllib.request.urlopen(request, timeout=min(timeout, remaining)) as response:
                # socket timeout сам по себе сбрасывается каждым recv; дополнительно ограничиваем
                # полное тело по monotonic и его размер, чтобы медленный поток не держал ход вечно.
                chunks = []
                total = 0
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("истёк дедлайн тела ответа")
                    sock = getattr(getattr(getattr(response,'fp',None),'raw',None),'_sock',None)
                    if sock is not None:
                        sock.settimeout(max(.001,min(timeout,deadline-time.monotonic())))
                    if hasattr(response, "read1"):
                        chunk = response.read1(65536)
                    else:
                        chunk = response.read()
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > 8*1024*1024:
                        raise ValueError("слишком большой ответ источника")
                    chunks.append(chunk)
                    if not hasattr(response, "read1"):
                        break
                if metrics is not None:
                    metrics["http_code"] = getattr(response, "status", 200)
                return b"".join(chunks), response.headers
        except urllib.error.HTTPError as exc:
            if metrics is not None:
                metrics["http_code"] = exc.code
            raise
    # Максимальная пауза jitter=.2: .6+1.2. Бюджет жёсткий и сокращает последнюю попытку.
    return retry(once, attempts=attempts, delays=(.5, 1), deadline=deadline, retry_on=temporary_network)


def bounded(seconds):
    import functools
    def decorate(fn):
        @functools.wraps(fn)
        def call(*args,**kwargs):
            with request_scope(min(time.monotonic()+seconds,_deadline.get() or float('inf'))):
                return fn(*args,**kwargs)
        return call
    return decorate
