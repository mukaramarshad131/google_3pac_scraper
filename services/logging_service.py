"""Centralized logging service with rotating file handlers and in-memory ring buffer."""

from __future__ import annotations

import logging
import threading
from collections import deque
from logging.handlers import RotatingFileHandler
from typing import Any

from config import Config
from utils.helpers import utc_now_iso


class InMemoryLogHandler(logging.Handler):
    """Thread-safe ring buffer of recent log records for the UI."""

    def __init__(self, limit: int = 500) -> None:
        super().__init__()
        self._limit = limit
        self._records: deque[dict[str, Any]] = deque(maxlen=limit)
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        entry = {
            "timestamp": utc_now_iso(),
            "level": record.levelname,
            "logger": record.name,
            "message": self.format(record),
            "raw_message": record.getMessage(),
        }
        with self._lock:
            self._records.append(entry)

    def get_records(self, limit: int | None = None, level: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._records)
        if level:
            level_upper = level.upper()
            items = [item for item in items if item["level"] == level_upper]
        if limit is not None:
            items = items[-limit:]
        return items

    def clear(self) -> None:
        with self._lock:
            self._records.clear()


class LoggingService:
    """Configures application loggers used across layers."""

    _configured = False
    _memory_handler: InMemoryLogHandler | None = None
    _lock = threading.Lock()

    @classmethod
    def configure(cls) -> InMemoryLogHandler:
        """Configure root and named loggers once."""
        with cls._lock:
            if cls._configured and cls._memory_handler is not None:
                return cls._memory_handler

            Config.ensure_directories()
            level = getattr(logging, Config.LOG_LEVEL.upper(), logging.INFO)
            formatter = logging.Formatter(
                fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )

            memory_handler = InMemoryLogHandler(Config.IN_MEMORY_LOG_LIMIT)
            memory_handler.setFormatter(
                logging.Formatter("%(levelname)s | %(name)s | %(message)s")
            )
            memory_handler.setLevel(level)

            root = logging.getLogger()
            root.handlers.clear()
            root.setLevel(level)

            console = logging.StreamHandler()
            console.setFormatter(formatter)
            console.setLevel(level)
            root.addHandler(console)
            root.addHandler(memory_handler)

            named_logs = (
                ("app", "application.log", level),
                ("processing", "processing.log", level),
                ("performance", "performance.log", level),
                ("errors", "errors.log", logging.ERROR),
                ("retry", "retry.log", level),
                ("checkpoint", "checkpoint.log", level),
                ("browser", "browser.log", level),
            )

            for name, filename, handler_level in named_logs:
                logger = logging.getLogger(name)
                logger.setLevel(level)
                logger.propagate = True
                logger.handlers = [
                    h for h in logger.handlers if not isinstance(h, RotatingFileHandler)
                ]
                file_handler = RotatingFileHandler(
                    Config.LOG_FOLDER / filename,
                    maxBytes=Config.LOG_MAX_BYTES,
                    backupCount=Config.LOG_BACKUP_COUNT,
                    encoding="utf-8",
                )
                file_handler.setFormatter(formatter)
                file_handler.setLevel(handler_level)
                logger.addHandler(file_handler)

            cls._memory_handler = memory_handler
            cls._configured = True
            logging.getLogger("app").info("Logging service configured.")
            return memory_handler

    @classmethod
    def get_memory_handler(cls) -> InMemoryLogHandler:
        """Return the in-memory log handler, configuring logging if needed."""
        if cls._memory_handler is None:
            return cls.configure()
        return cls._memory_handler

    @classmethod
    def get_recent_logs(cls, limit: int = 100, level: str | None = None) -> list[dict[str, Any]]:
        """Return recent log entries for the UI."""
        handler = cls.get_memory_handler()
        return handler.get_records(limit=limit, level=level)


def get_logger(name: str) -> logging.Logger:
    """Return a named logger after ensuring logging is configured."""
    LoggingService.configure()
    return logging.getLogger(name)
