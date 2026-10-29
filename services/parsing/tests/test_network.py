"""DNS источника подчиняется таймауту попытки: зависший резолвер не съедает бюджет одной попыткой."""
import socket
import threading
import time
import urllib.error

import pytest

from travel_mcp import network


def test_hanging_dns_is_retried_within_budget(monkeypatch):
    release = threading.Event()
    lookups = []

    def hanging(*args, **kwargs):
        lookups.append(args[0])
        release.wait(5)  # как резолвер Docker на имени остановленного контейнера
        raise socket.gaierror(-3, "Temporary failure in name resolution")

    monkeypatch.setattr(network.socket, "getaddrinfo", hanging)
    monkeypatch.setattr(network.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("urlopen без адреса"))
    started = time.monotonic()
    with network.measured() as metrics, pytest.raises(TimeoutError):
        network.read("http://source.invalid/prices", timeout=.2, attempts=3, budget=3)
    release.set()
    assert metrics["attempts"] == 3 and len(lookups) == 3
    assert time.monotonic() - started < 3


def test_failed_dns_is_a_temporary_network_error(monkeypatch):
    def missing(*args, **kwargs):
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(network.socket, "getaddrinfo", missing)
    with pytest.raises(urllib.error.URLError):
        network._resolve("https://source.invalid/x", 1)
    assert network.temporary_network(urllib.error.URLError("dns"))


def test_proxy_resolves_the_source_itself(monkeypatch):
    monkeypatch.setattr(network.urllib.request, "getproxies", lambda: {"https": "http://proxy:3128"})
    monkeypatch.setattr(network.socket, "getaddrinfo", lambda *a, **kw: pytest.fail("резолв мимо прокси"))
    network._resolve("https://api.travelpayouts.com/x", 1)
