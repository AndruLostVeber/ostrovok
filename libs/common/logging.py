"""JSON-логи с контекстом запроса; текст пользователя в сообщения логов не передаётся."""
import json
import logging
from datetime import datetime, timezone


class Formatter(logging.Formatter):
    def format(self, record):
        from common.grpc import session_id, trace_id
        return json.dumps({"at": datetime.now(timezone.utc).isoformat(), "level": record.levelname,
            "logger": record.name, "session_id": session_id.get(), "trace_id": trace_id.get(),
            "message": record.getMessage()}, ensure_ascii=False)


def configure():
    handler = logging.StreamHandler()
    handler.setFormatter(Formatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
