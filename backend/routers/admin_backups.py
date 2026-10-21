"""Admin backup status and safe asynchronous backup trigger."""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.middleware.auth import get_current_user
from backend.models.user import User
from backend.services.backup import configuration
from backend.services.backup_jobs import backup_status, execute_backup_run, list_backup_runs, queue_backup

router = APIRouter(prefix="/api/v1/admin-workspace/backups", tags=["admin-backups"])


def _admin(user: User) -> None:
    if user.role != "admin":
        raise HTTPException(403, "仅管理员可查看和运行备份")


@router.get("/status")
def get_status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _admin(user)
    return backup_status(db)


@router.get("")
def get_runs(
    limit: int = Query(30, ge=1, le=100),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    _admin(user)
    return list_backup_runs(db, limit)


@router.post("/run", status_code=202)
def run_backup(
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    _admin(user)
    cfg = configuration()
    if not cfg["enabled"]:
        raise HTTPException(
            503,
            "备份尚未启用：需要持久目录或 S3 目标，以及固定的 32 字节加密密钥。",
        )
    row = queue_backup(db)
    if row.status == "queued":
        background_tasks.add_task(execute_backup_run, row.id)
    return {"id": row.id, "status": row.status, "message": "备份任务已排队，可在备份记录中查看进度。"}
