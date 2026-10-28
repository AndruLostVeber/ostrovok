"""Сервис не стартует без PostgreSQL и успешных миграций."""
from pathlib import Path
import uvicorn
from common.db import migrate

if __name__ == '__main__':
    migrate(Path(__file__).resolve().parents[1], 'gateway')
    uvicorn.run('app.main:app', host='0.0.0.0', port=8000, timeout_graceful_shutdown=5)
