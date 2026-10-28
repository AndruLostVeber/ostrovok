"""Сервис не стартует без PostgreSQL и успешных миграций."""
from pathlib import Path
import os
import socket
import uvicorn
from common.db import migrate


def bind_host():
    """Собственный адрес сети БД; общий DNS-alias не годится для нескольких реплик."""
    peer=os.getenv('GATEWAY_BIND_PEER')
    if not peer:
        return '0.0.0.0'
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as route:
        route.connect((peer,5432))
        return route.getsockname()[0]


if __name__ == '__main__':
    migrate(Path(__file__).resolve().parents[1], 'gateway')
    uvicorn.run('app.main:app', host=bind_host(), port=8000, timeout_graceful_shutdown=5,
        forwarded_allow_ips=os.getenv("GATEWAY_TRUSTED_PROXIES","127.0.0.1"))
