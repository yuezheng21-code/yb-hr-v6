"""Job orchestration and daily scheduler for encrypted database backups."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime, timedelta

from sqlalchemy import select

from backend.database import SessionLocal, engine
from backend.models.admin_workspace import AdminBackupRun
from backend.services.backup import configuration, perform_backup

# A backup run still queued/running after this long was orphaned by a crash/restart: pg_dump is
# capped at 6 h (backup.py) plus verification/upload, so no live run can be this old.
STALE_RUN_AFTER = timedelta(hours=8)

_LOCAL_LOCK = threading.Lock()
_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_STARTED = False


@contextmanager
def _backup_lock():
    connection = None
    cursor = None
    locked = False
    try:
        if engine.dialect.name == "postgresql":
            connection = engine.raw_connection()
            cursor = connection.cursor()
            cursor.execute("SELECT pg_try_advisory_lock(497782011)")
            locked = bool(cursor.fetchone()[0])
        else:
            locked = _LOCAL_LOCK.acquire(blocking=False)
        yield locked
    finally:
        if cursor is not None:
            if locked:
                try:
                    cursor.execute("SELECT pg_advisory_unlock(497782011)")
                    connection.commit()
                except Exception:
                    pass
            cursor.close()
        if connection is not None:
            connection.close()
        elif locked and engine.dialect.name != "postgresql":
            _LOCAL_LOCK.release()


def fail_stale_backup_runs(db, now: datetime | None = None) -> int:
    """Mark orphaned queued/running runs as failed so they no longer block new backups."""
    cutoff = (now or datetime.utcnow()) - STALE_RUN_AFTER
    stale = db.scalars(select(AdminBackupRun).where(
        AdminBackupRun.status.in_(["queued", "running"]),
        AdminBackupRun.started_at < cutoff,
    )).all()
    for run in stale:
        run.status = "failed"
        run.error_summary = "备份任务超时未完成（进程重启或中断），已自动标记为失败"
        run.completed_at = datetime.utcnow()
    if stale:
        db.commit()
    return len(stale)


def execute_backup_run(run_id: int) -> None:
    with _backup_lock() as acquired:
        db = SessionLocal()
        try:
            run = db.get(AdminBackupRun, run_id)
            if run is None or run.status not in {"queued", "running"}:
                return
            if not acquired:
                # Leave the row queued; the active backup or scheduler will pick it up.
                return
            run.status = "running"
            run.started_at = datetime.utcnow()  # stale detection measures from the actual start
            db.commit()
            try:
                result = perform_backup()
                run = db.get(AdminBackupRun, run_id)
                if run is None:
                    return
                run.status = "success"
                run.destination = result["destination"]
                run.filename = result["filename"]
                run.size_bytes = result["size_bytes"]
                run.sha256 = result["sha256"]
                run.verified_at = datetime.utcnow() if result["verified"] else None
                run.completed_at = datetime.utcnow()
                run.error_summary = None
                db.commit()
            except Exception as exc:
                db.rollback()
                run = db.get(AdminBackupRun, run_id)
                if run is not None:
                    run.status = "failed"
                    run.error_summary = f"备份失败：{type(exc).__name__}（检查配置和运行日志）"[:500]
                    run.completed_at = datetime.utcnow()
                    db.commit()
        finally:
            db.close()


def queue_backup(db, destination: str = "configured") -> AdminBackupRun:
    fail_stale_backup_runs(db)
    active = db.scalar(select(AdminBackupRun).where(AdminBackupRun.status.in_(["queued", "running"])))
    if active is not None:
        return active
    row = AdminBackupRun(status="queued", destination=destination)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def backup_status(db) -> dict:
    cfg = configuration()
    latest = db.scalar(select(AdminBackupRun).order_by(AdminBackupRun.started_at.desc()).limit(1))
    last_success = db.scalar(select(AdminBackupRun).where(
        AdminBackupRun.status == "success"
    ).order_by(AdminBackupRun.completed_at.desc()).limit(1))
    next_at = None
    if cfg["enabled"]:
        base = last_success.completed_at if last_success else datetime.utcnow()
        next_at = base + timedelta(hours=cfg["interval_hours"])
    return {
        "configuration": cfg,
        "latest": _run_dict(latest) if latest else None,
        "last_success": _run_dict(last_success) if last_success else None,
        "next_scheduled_at": next_at,
    }


def _run_dict(run: AdminBackupRun) -> dict:
    return {
        "id": run.id, "status": run.status, "destination": run.destination,
        "filename": run.filename, "size_bytes": run.size_bytes, "sha256": run.sha256,
        "verified_at": run.verified_at, "started_at": run.started_at,
        "completed_at": run.completed_at, "error_summary": run.error_summary,
    }


def list_backup_runs(db, limit: int = 30) -> list[dict]:
    rows = db.scalars(select(AdminBackupRun).order_by(AdminBackupRun.started_at.desc()).limit(limit)).all()
    return [_run_dict(row) for row in rows]


def _scheduler_loop(stop_event: threading.Event | None = None) -> None:
    stop = stop_event or threading.Event()
    while not stop.is_set():
        cfg = configuration()
        if cfg["enabled"] and _SCHEDULER_LOCK.acquire(blocking=False):
            try:
                db = SessionLocal()
                try:
                    fail_stale_backup_runs(db)
                    active = db.scalar(select(AdminBackupRun).where(AdminBackupRun.status.in_(["queued", "running"]))
                                       .order_by(AdminBackupRun.started_at.asc()).limit(1))
                    last_success = db.scalar(select(AdminBackupRun).where(
                        AdminBackupRun.status == "success"
                    ).order_by(AdminBackupRun.completed_at.desc()).limit(1))
                    due = last_success is None or (
                        datetime.utcnow() - (last_success.completed_at or last_success.started_at)
                    ).total_seconds() >= cfg["interval_hours"] * 3600
                    if active is None and due:
                        run = queue_backup(db)
                        run_id = run.id
                    elif active is not None and active.status == "queued" and due:
                        run_id = active.id
                    else:
                        run_id = None
                finally:
                    db.close()
                if run_id is not None:
                    execute_backup_run(run_id)
            except Exception as exc:
                print(f"⚠ Scheduled backup check failed: {type(exc).__name__}")
            finally:
                _SCHEDULER_LOCK.release()
        stop.wait(60)


def start_backup_scheduler(stop_event: threading.Event | None = None) -> threading.Event:
    global _SCHEDULER_STARTED
    stop = stop_event or threading.Event()
    if _SCHEDULER_STARTED or not configuration()["enabled"]:
        return stop
    _SCHEDULER_STARTED = True
    try:
        db = SessionLocal()
        try:
            fail_stale_backup_runs(db)
        finally:
            db.close()
    except Exception as exc:
        print(f"⚠ Stale backup run cleanup failed: {type(exc).__name__}")
    threading.Thread(target=_scheduler_loop, args=(stop,), name="yb-encrypted-backup", daemon=True).start()
    return stop
