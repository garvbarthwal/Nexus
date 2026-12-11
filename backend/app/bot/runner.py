import argparse
import logging
import signal
from types import FrameType

from app.bot.client import create_bot
from app.bot.handlers import register_handlers
from app.config import get_settings
from app.db.database import check_database, create_database, database_error_hint
from app.logging import configure_logging
from app.services.message_service import MessageService
from app.bot.documents import TelegramDocumentDownloader
from app.services.document_service import DocumentService
from app.models import User
from sqlalchemy import select
from app.repositories.task_repository import TaskRepository
from app.version import build_id


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Nexus Telegram polling worker")
    parser.add_argument("--remove-webhook", action="store_true", help="Remove an existing webhook before polling; keep queued updates")
    parser.add_argument("--check", action="store_true", help="Check configuration and schema without Telegram or OpenAI calls")
    args = parser.parse_args()
    settings = get_settings()
    settings.require_bot()
    configure_logging(settings.log_level)
    logger = logging.getLogger("nexus.worker")
    engine, sessions = create_database(settings)
    bot = create_bot(settings)
    service = MessageService(sessions, settings, documents=DocumentService(settings, TelegramDocumentDownloader(bot)))

    def stop(signum: int, frame: FrameType | None) -> None:
        logger.info("polling_stopping")
        bot.stop_polling()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        check_database(engine)
        with sessions() as session:
            session.execute(select(User).limit(0))
            TaskRepository(session).check_schema()
        if args.check:
            print(f"Bot configuration and schema ready; build={build_id()}")
            return
        if args.remove_webhook:
            bot.delete_webhook(drop_pending_updates=False)
        register_handlers(bot, service)
        logger.info("response_service_ready", extra={"fields": {
            "ai_enabled": bool(settings.openai_api_key.get_secret_value().strip()),
            "model": settings.openai_model,
            "build": build_id(),
        }})
        logger.info("polling_started")
        bot.infinity_polling(timeout=20, long_polling_timeout=20, skip_pending=False,
                             allowed_updates=["message", "callback_query"], logger_level=None)
    except Exception as error:
        hint = database_error_hint(error)
        logger.error("database_schema_outdated" if hint else "worker_failed", extra={"fields": {
            "error_type": type(error).__name__, **({"action": hint} if hint else {}),
        }})
        raise SystemExit(1) from None
    finally:
        bot.stop_polling()
        service.close()
        engine.dispose()


if __name__ == "__main__":
    main()
