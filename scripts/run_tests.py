"""Миграции тестовой базы и общий pytest, без замены PostgreSQL другим хранилищем."""
import os
import sys
from pathlib import Path
from common.db import migrate

ROOT = Path(__file__).resolve().parents[1]
for service in ['gateway','parsing','memory']:
    migrate(ROOT/'services'/service,service,os.environ[service.upper()+'_DATABASE_URL'])
import pytest
raise SystemExit(pytest.main(['-q','-p','no:cacheprovider',*sys.argv[1:]]))
