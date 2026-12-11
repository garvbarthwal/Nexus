import argparse
import logging
import signal
from threading import Event
from types import FrameType

from app.bot.client import create_bot
from app.config import get_settings
from app.db.database import check_database, create_database, database_error_hint
from app.logging import configure_logging
from app.repositories.task_repository import TaskRepository
from app.worker.service import TaskWorker, worker_health


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the persistent Nexus scheduled-notification worker")
    parser.add_argument("--healthcheck", action="store_true", help="Check database and live worker heartbeat without sending messages")
    parser.add_argument("--check", action="store_true", help="Validate configuration, database and queue schema without sending messages")
    args = parser.parse_args()
    settings = get_settings()
    configure_logging(settings.log_level)
    logger = logging.getLogger("nexus.worker.runner")
    engine, sessions = create_database(settings)
    stop = Event()
    worker = None

    def shutdown(signum: int, frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    try:
        check_database(engine)
        with sessions() as session:
            TaskRepository(session).check_schema()
        if args.check:
            settings.require_bot()
            print("Worker configuration and database schema ready")
            return
        if args.healthcheck:
            healthy = worker_health(sessions, settings, settings.worker_name).healthy
            print("Worker healthy" if healthy else "No recent running worker heartbeat")
            raise SystemExit(0 if healthy else 1)
        settings.require_bot()
        worker = TaskWorker(sessions, settings, create_bot(settings))
        logger.info("task_worker_started", extra={"fields": {"worker_id": str(worker.worker_id)}})
        while not stop.is_set():
            try:
                worked = worker.run_once()
            except Exception as error:
                logger.error("task_worker_operation_failed", extra={"fields": {"error_type": type(error).__name__}})
                worked = False
            # Cap send throughput and use an interruptible wait for graceful shutdown.
            stop.wait(1.1 if worked else settings.worker_poll_seconds)
    except Exception as error:
        hint = database_error_hint(error)
        logger.error("database_schema_outdated" if hint else "task_worker_start_failed", extra={"fields": {
            "error_type": type(error).__name__, **({"action": hint} if hint else {}),
        }})
        raise SystemExit(1) from None
    finally:
        if worker is not None:
            try:
                worker.heartbeat("stopped")
            except Exception:
                logger.warning("worker_shutdown_heartbeat_failed")
        engine.dispose()


if __name__ == "__main__":
    main()
