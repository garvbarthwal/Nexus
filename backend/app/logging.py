import json
import logging
from datetime import datetime, timezone


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        payload.update(getattr(record, "fields", {}))
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("nexus")
    logger.handlers = [handler]
    logger.setLevel(level)
    logger.propagate = False
    # Transport debug/error output can contain token-bearing URLs or message bodies.
    for name in ("TeleBot", "telebot", "urllib3", "httpx", "httpcore", "openai", "sqlalchemy.engine"):
        external = logging.getLogger(name)
        external.handlers = [logging.NullHandler()]
        external.propagate = False
        external.setLevel(logging.CRITICAL + 1)
