import os
import sys
from pathlib import Path

# до импорта приложения: мок-агент; PostgreSQL предоставляет общая фикстура
os.environ["AGENT_MODE"] = "mock"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
