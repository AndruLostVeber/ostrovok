import os
import sys
from pathlib import Path

# до импорта приложения: мок-агент и база в памяти
os.environ["AGENT_MODE"] = "mock"
os.environ["DB_PATH"] = ":memory:"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
