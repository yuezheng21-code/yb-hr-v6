"""Where the server's log lines go (backend/log_config.json, used by start.sh).

uvicorn writes every one of its lines - "Started server process", "Application startup complete" - to the
error stream, and the hosting platform files whatever arrives there as an error. A search for errors then
shows only start and stop lines and a real error is one line among them. With this configuration ordinary
lines go to the output stream and only warnings and errors to the error stream.
"""
from __future__ import annotations

import logging


class BelowWarning(logging.Filter):
    """Passes what is not a warning or worse (those have their own handler on the error stream)."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno < logging.WARNING
