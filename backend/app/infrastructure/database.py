import logging
import time
from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """Base for future SQLAlchemy ORM models."""


engine = create_engine(get_settings().database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


@event.listens_for(engine, "before_cursor_execute")
def _start_query_timer(connection, _cursor, statement, _parameters, _context, _executemany):
    connection.info.setdefault("_query_started_at", []).append(time.perf_counter())
    operation = (
        statement.lstrip().split(maxsplit=1)[0].upper()[:12] if statement.strip() else "EMPTY"
    )
    connection.info.setdefault("_query_operation", []).append(operation)


@event.listens_for(engine, "after_cursor_execute")
def _finish_query_timer(connection, _cursor, _statement, _parameters, _context, _executemany):
    _log_query_duration(connection)


@event.listens_for(engine, "handle_error")
def _log_failed_query_duration(context):
    if context.connection is not None:
        _log_query_duration(context.connection, failed=True)


def _log_query_duration(connection, *, failed: bool = False) -> None:
    started_values = connection.info.get("_query_started_at", [])
    operation_values = connection.info.get("_query_operation", [])
    if not started_values:
        return
    started = started_values.pop()
    operation = operation_values.pop() if operation_values else "UNKNOWN"
    logger.info(
        "database query operation=%s outcome=%s duration_ms=%d",
        operation,
        "error" if failed else "success",
        round((time.perf_counter() - started) * 1000),
    )


def get_db_session() -> Generator[Session, None, None]:
    """Yield a transaction-scoped database session for future API routes."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
