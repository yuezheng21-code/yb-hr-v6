"""
渊博579 HR V7 — 文件存储

文件内容存在数据库 file_blobs 表（Railway 容器无持久磁盘）。
限制类型与大小；按 SHA-256 记录指纹，便于核对文件是否被替换。
"""
from __future__ import annotations
import hashlib
import mimetypes
import os
import re
import unicodedata
from datetime import datetime
from typing import Optional
from uuid import uuid4
from zoneinfo import ZoneInfo
from fastapi import HTTPException, UploadFile
from fastapi.responses import Response
from urllib.parse import quote
from sqlalchemy.orm import Session
from backend.models.personnel import FileBlob

MAX_BYTES = 15 * 1024 * 1024
ALLOWED_EXT = {
    ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif",
    ".doc", ".docx", ".xls", ".xlsx", ".csv", ".txt", ".odt", ".ods",
    ".ppt", ".pptx", ".mp4", ".mov",
}
# Signatures for formats where a renamed file would be dangerous to open
_MAGIC = {
    ".pdf": [b"%PDF"],
    ".png": [b"\x89PNG"],
    ".jpg": [b"\xff\xd8\xff"], ".jpeg": [b"\xff\xd8\xff"],
    ".docx": [b"PK\x03\x04"], ".xlsx": [b"PK\x03\x04"], ".pptx": [b"PK\x03\x04"],
}


def normalize_upload_filename(name: str) -> str:
    """Build a safe, collision-resistant, Europe/Berlin timestamped upload name."""
    base = os.path.basename((name or "file").replace("\\", "/")).strip() or "file"
    suffix = os.path.splitext(base)[1].lower()
    stem = os.path.splitext(base)[0]
    stem = unicodedata.normalize("NFKC", stem)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]+', "_", stem)
    stem = re.sub(r"\s+", "_", stem)
    stem = re.sub(r"[^\w.-]+", "_", stem, flags=re.UNICODE)
    stem = re.sub(r"_+", "_", stem).strip(" ._-")[:100] or "file"
    timestamp = datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y%m%d_%H%M%S")
    return f"{timestamp}_{stem}_{uuid4().hex[:8]}{suffix}"


def _clean_name(name: str) -> str:
    base = os.path.basename(name or "file").replace("\\", "_").strip() or "file"
    return base[:200]


def _s3_config() -> dict:
    """Resolve optional S3 / Cloudflare R2 object storage settings.
    Prefers FILE_S3_* variables and optionally reuses BACKUP_S3_* credentials when FILE_S3_BUCKET is set
    or FILE_S3_REUSE_BACKUP_BUCKET=1 is enabled.

    Off unless configured, and not ready to be switched on for personnel files (review of 2026-11-19): the bytes are
    stored as they are (the backups are encrypted, these are not), and nothing removes an object when its row is
    deleted or the data is cleared (services/clean_start), so an erased file would stay in the bucket.
    """
    reuse_backup = os.getenv("FILE_S3_REUSE_BACKUP_BUCKET", "").strip().lower() in {"1", "true", "yes", "on"}
    bucket = (os.getenv("FILE_S3_BUCKET") or (os.getenv("BACKUP_S3_BUCKET") if reuse_backup else "") or "").strip()
    access_key = (os.getenv("FILE_S3_ACCESS_KEY_ID") or os.getenv("BACKUP_S3_ACCESS_KEY_ID") or "").strip()
    secret_key = (os.getenv("FILE_S3_SECRET_ACCESS_KEY") or os.getenv("BACKUP_S3_SECRET_ACCESS_KEY") or "").strip()
    endpoint = (os.getenv("FILE_S3_ENDPOINT") or os.getenv("BACKUP_S3_ENDPOINT") or "").strip() or None
    region = (os.getenv("FILE_S3_REGION") or os.getenv("BACKUP_S3_REGION") or "").strip() or None
    style = (os.getenv("FILE_S3_URL_STYLE") or os.getenv("BACKUP_S3_URL_STYLE") or "auto").strip().lower()
    if style == "virtual-host":
        style = "virtual"
    if style not in {"auto", "path", "virtual"}:
        style = "auto"
    prefix = (os.getenv("FILE_S3_PREFIX") or "yb-hr-files").strip("/")
    enabled = bool(bucket and access_key and secret_key)
    return {
        "enabled": enabled,
        "bucket": bucket,
        "access_key": access_key,
        "secret_key": secret_key,
        "endpoint": endpoint,
        "region": region,
        "style": style,
        "prefix": f"{prefix}/" if prefix else "",
    }


def _s3_client(cfg: dict):
    import boto3
    from botocore.config import Config
    return boto3.client(
        "s3",
        endpoint_url=cfg["endpoint"],
        region_name=cfg["region"],
        aws_access_key_id=cfg["access_key"],
        aws_secret_access_key=cfg["secret_key"],
        config=Config(s3={"addressing_style": cfg["style"]}),
    )


def read_bytes(blob: FileBlob) -> bytes:
    """Return raw file bytes from inline DB column or S3/R2 object storage."""
    if blob.data is not None:
        return bytes(blob.data)
    if blob.storage_key:
        cfg = _s3_config()
        if not cfg["enabled"]:
            raise HTTPException(500, "文件对象存储未配置，无法读取外部存储文件")
        resp = _s3_client(cfg).get_object(Bucket=cfg["bucket"], Key=blob.storage_key)
        body = resp["Body"].read()
        return bytes(body)
    return b""


def store_bytes(db: Session, data: bytes, filename: str, content_type: Optional[str], user_name: str,
                max_bytes: int = MAX_BYTES) -> FileBlob:
    name = _clean_name(filename)
    ext = os.path.splitext(name)[1].lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(400, f"不支持的文件类型 {ext or '(无扩展名)'}；允许：PDF、图片、Office 文档、CSV/TXT、视频")
    if not data:
        raise HTTPException(400, "文件为空")
    if len(data) > max_bytes:
        raise HTTPException(413, f"文件过大（上限 {max_bytes // 1024 // 1024}MB）")
    sigs = _MAGIC.get(ext)
    if sigs and not any(data.startswith(s) for s in sigs):
        raise HTTPException(400, f"文件内容与扩展名 {ext} 不符")
    ctype = mimetypes.guess_type(name)[0] or content_type or "application/octet-stream"
    digest = hashlib.sha256(data).hexdigest()

    storage_key: Optional[str] = None
    inline_data: Optional[bytes] = data
    cfg = _s3_config()
    if cfg["enabled"]:
        day_prefix = datetime.utcnow().strftime("%Y/%m")
        candidate_key = f"{cfg['prefix']}{day_prefix}/{digest[:16]}_{uuid4().hex[:8]}{ext}"
        try:
            _s3_client(cfg).put_object(
                Bucket=cfg["bucket"],
                Key=candidate_key,
                Body=data,
                ContentType=ctype,
            )
            storage_key = candidate_key
            inline_data = None
        except Exception as exc:
            # Never fail an employee/finance upload over transient object-storage errors: fall back to PostgreSQL.
            print(f"⚠ File S3 upload failed ({type(exc).__name__}), falling back to database blob")

    blob = FileBlob(filename=name, content_type=ctype, size=len(data), sha256=digest,
                    storage_key=storage_key, data=inline_data, uploaded_by=user_name)
    db.add(blob)
    db.flush()
    return blob


async def store_upload(db: Session, upload: UploadFile, user_name: str) -> FileBlob:
    data = await upload.read(MAX_BYTES + 1)
    return store_bytes(db, data, normalize_upload_filename(upload.filename or "file"), upload.content_type, user_name)


def file_response(blob: FileBlob, inline: bool = False) -> Response:
    disp = "inline" if inline and blob.content_type in ("application/pdf", "image/png", "image/jpeg", "image/webp", "image/gif", "text/plain") else "attachment"
    return Response(
        content=read_bytes(blob), media_type=blob.content_type,
        headers={
            "Content-Disposition": f"{disp}; filename*=UTF-8''{quote(blob.filename)}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


def blob_meta(blob: Optional[FileBlob]) -> Optional[dict]:
    if blob is None:
        return None
    return {"id": blob.id, "filename": blob.filename, "content_type": blob.content_type, "size": blob.size,
            "sha256": blob.sha256, "created_at": blob.created_at}
