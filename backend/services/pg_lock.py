"""Reusable non-blocking lock across PostgreSQL replicas (advisory lock) or local threads (SQLite)."""
from __future__ import annotations

from contextlib import contextmanager
import threading

from backend.database import engine

_LOCAL_LOCKS_GUARD = threading.Lock()
_LOCAL_LOCKS: dict[int, threading.Lock] = {}


def _local_lock(key: int) -> threading.Lock:
    with _LOCAL_LOCKS_GUARD:
        lock = _LOCAL_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCAL_LOCKS[key] = lock
        return lock


@contextmanager
def try_advisory_lock(lock_id: int):
    """Acquire a non-blocking cluster lock on PostgreSQL (or process lock on SQLite).

    Yields True if acquired, False if another worker/replica currently holds it.
    """
    if engine.dialect.name == "postgresql":
        connection = None
        cursor = None
        locked = False
        try:
            connection = engine.raw_connection()
            cursor = connection.cursor()
            cursor.execute("SELECT pg_try_advisory_lock(%s)", (int(lock_id),))
            locked = bool(cursor.fetchone()[0])
            yield locked
        finally:
            if cursor is not None:
                if locked:
                    try:
                        cursor.execute("SELECT pg_advisory_unlock(%s)", (int(lock_id),))
                        connection.commit()
                    except Exception:
                        pass
                cursor.close()
            if connection is not None:
                connection.close()
    else:
        lock = _local_lock(int(lock_id))
        locked = lock.acquire(blocking=False)
        try:
            yield locked
        finally:
            if locked:
                lock.release()
