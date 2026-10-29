"""Encrypted database snapshots with a durable local spool and optional S3 copy."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from sqlalchemy.engine import make_url

from backend.database import DATABASE_URL, engine

MAGIC = b"YBHRBK1\x00"
CHUNK = 1024 * 1024


def configuration() -> dict:
    s3_names = ("BACKUP_S3_BUCKET", "BACKUP_S3_ACCESS_KEY_ID", "BACKUP_S3_SECRET_ACCESS_KEY")
    s3_ready = all(os.getenv(name) for name in s3_names)
    if os.getenv("BACKUP_S3_ENDPOINT") and not os.getenv("BACKUP_S3_REGION"):
        s3_ready = False
    try:
        interval_hours = int(os.getenv("BACKUP_INTERVAL_HOURS", "24"))
    except (TypeError, ValueError):
        interval_hours = 24
    return {
        "encryption_key_configured": bool(os.getenv("BACKUP_ENCRYPTION_KEY")),
        "local_directory_configured": bool(os.getenv("BACKUP_LOCAL_DIR")),
        "s3_configured": s3_ready,
        "enabled": bool(os.getenv("BACKUP_ENCRYPTION_KEY")) and
                   (bool(os.getenv("BACKUP_LOCAL_DIR")) or s3_ready),
        "interval_hours": max(1, min(168, interval_hours)),
    }


def _key() -> bytes:
    raw = os.getenv("BACKUP_ENCRYPTION_KEY", "").strip()
    try:
        key = bytes.fromhex(raw)
    except ValueError as exc:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY must be 64 hexadecimal characters") from exc
    if len(key) != 32:
        raise RuntimeError("BACKUP_ENCRYPTION_KEY must decode to 32 bytes")
    return key


def _snapshot(destination: Path) -> str:
    if engine.dialect.name == "sqlite":
        with engine.connect() as source:
            raw = source.connection.driver_connection
            target = sqlite3.connect(str(destination))
            try:
                raw.backup(target)
                target.commit()
            finally:
                target.close()
        return "sqlite"

    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    url = make_url(DATABASE_URL.replace("postgres://", "postgresql://", 1))
    if not shutil.which("pg_dump"):
        raise RuntimeError("pg_dump is unavailable in the runtime image")
    args = ["pg_dump", "--format=custom", "--no-owner", "--no-acl", "--file", str(destination)]
    if url.host:
        args += ["--host", url.host]
    if url.port:
        args += ["--port", str(url.port)]
    if url.username:
        args += ["--username", url.username]
    for name, value in (url.query or {}).items():
        if name in {"sslmode", "application_name", "connect_timeout"}:
            env_name = {"sslmode": "PGSSLMODE", "application_name": "PGAPPNAME", "connect_timeout": "PGCONNECT_TIMEOUT"}[name]
            os.environ.setdefault(env_name, str(value))
    if not url.database:
        raise RuntimeError("DATABASE_URL is missing a database name")
    args.append(url.database)
    env = os.environ.copy()
    if url.password:
        env["PGPASSWORD"] = url.password
    result = subprocess.run(args, capture_output=True, text=True, env=env, timeout=6 * 60 * 60)
    if result.returncode:
        raise RuntimeError(f"pg_dump failed with exit code {result.returncode}")
    return "postgresql"


def _encrypt_file(source: Path, target: Path, key: bytes) -> tuple[int, str]:
    nonce = os.urandom(12)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    digest = hashlib.sha256()
    size = 0
    temporary = target.with_suffix(target.suffix + ".tmp")
    with source.open("rb") as src, temporary.open("wb") as out:
        header = MAGIC + nonce
        out.write(header)
        digest.update(header)
        while True:
            block = src.read(CHUNK)
            if not block:
                break
            encrypted = encryptor.update(block)
            out.write(encrypted)
            digest.update(encrypted)
            size += len(encrypted)
        final = encryptor.finalize()
        out.write(final)
        digest.update(final)
        size += len(final)
        out.write(encryptor.tag)
        digest.update(encryptor.tag)
        size += len(encryptor.tag)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, target)
    return size + len(MAGIC) + len(nonce), digest.hexdigest()


def decrypt_file(source: Path, target: Path, key: bytes) -> None:
    total_size = source.stat().st_size
    header_size = len(MAGIC) + 12
    if total_size < header_size + 16:
        raise RuntimeError("Backup file is incomplete")
    with source.open("rb") as src:
        header = src.read(header_size)
        if header[:len(MAGIC)] != MAGIC:
            raise RuntimeError("Unknown backup format")
        nonce = header[len(MAGIC):]
        ciphertext_size = total_size - header_size - 16
        src.seek(total_size - 16)
        tag = src.read(16)
        src.seek(header_size)
        decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        with target.open("wb") as out:
            remaining = ciphertext_size
            while remaining:
                block = src.read(min(CHUNK, remaining))
                if not block:
                    raise RuntimeError("Backup file ended early")
                remaining -= len(block)
                out.write(decryptor.update(block))
            out.write(decryptor.finalize())
            out.flush()
            os.fsync(out.fileno())


def _verify(path: Path, kind: str) -> None:
    if kind == "sqlite":
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            result = db.execute("PRAGMA quick_check").fetchone()
            if not result or result[0] != "ok":
                raise RuntimeError("SQLite backup failed quick_check")
        finally:
            db.close()
        return
    if not shutil.which("pg_restore"):
        raise RuntimeError("pg_restore is unavailable; cannot verify the backup archive")
    result = subprocess.run(["pg_restore", "--list", str(path)], capture_output=True, text=True, timeout=300)
    if result.returncode:
        raise RuntimeError("PostgreSQL backup archive verification failed")


def _s3_client():
    import boto3
    from botocore.config import Config

    endpoint = os.getenv("BACKUP_S3_ENDPOINT") or None
    region = os.getenv("BACKUP_S3_REGION") or None
    addressing_style = os.getenv("BACKUP_S3_URL_STYLE", "auto").strip().lower()
    if addressing_style == "virtual-host":
        addressing_style = "virtual"
    if addressing_style not in {"auto", "path", "virtual"}:
        addressing_style = "auto"
    return boto3.client(
        "s3", endpoint_url=endpoint, region_name=region,
        aws_access_key_id=os.getenv("BACKUP_S3_ACCESS_KEY_ID"),
        aws_secret_access_key=os.getenv("BACKUP_S3_SECRET_ACCESS_KEY"),
        config=Config(s3={"addressing_style": addressing_style}),
    )


def _s3_prefix() -> str:
    prefix = os.getenv("BACKUP_S3_PREFIX", "yb-hr-backups").strip("/")
    return f"{prefix}/" if prefix else ""


def _upload_s3(path: Path, filename: str) -> None:
    client = _s3_client()
    key = f"{_s3_prefix()}{filename}"
    client.upload_file(str(path), os.environ["BACKUP_S3_BUCKET"], key)


BACKUP_FILE_PATTERN = re.compile(r"^yb-backup-\d{8}T\d{6}Z\.dump\.enc$")


def _prune_s3() -> None:
    """Keep a bounded number of encrypted snapshots in object storage.

    Only objects named like the snapshots perform_backup() writes are candidates; with an empty
    prefix the bucket may hold unrelated data, so pruning is skipped entirely.
    """
    prefix = _s3_prefix()
    if not prefix:
        return
    try:
        retain = int(os.getenv("BACKUP_RETAIN_S3", os.getenv("BACKUP_RETAIN_LOCAL", "14")))
    except (TypeError, ValueError):
        retain = 14
    retain = max(2, min(365, retain))
    client = _s3_client()
    bucket = os.environ["BACKUP_S3_BUCKET"]
    paginator = client.get_paginator("list_objects_v2")
    objects = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            key = item.get("Key") or ""
            # Direct children of the prefix only — not objects in nested "folders".
            if key.startswith(prefix) and BACKUP_FILE_PATTERN.match(key[len(prefix):]):
                objects.append(item)
    objects.sort(key=lambda item: item.get("LastModified"), reverse=True)
    for old in objects[retain:]:
        client.delete_object(Bucket=bucket, Key=old["Key"])


def perform_backup() -> dict:
    """Create, encrypt, verify and persist one backup. Raises a safe exception on failure."""
    cfg = configuration()
    if not cfg["enabled"]:
        raise RuntimeError("Encrypted backup is not configured; set a durable destination and encryption key")
    key = _key()
    local_dir = os.getenv("BACKUP_LOCAL_DIR", "").strip()
    s3_ready = cfg["s3_configured"]
    destination = Path(local_dir) if local_dir else None
    if destination:
        destination.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(destination, 0o700)
        except OSError:
            pass
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    filename = f"yb-backup-{timestamp}.dump.enc"
    with tempfile.TemporaryDirectory(prefix="yb-backup-") as tmp:
        tmpdir = Path(tmp)
        raw = tmpdir / "snapshot.dump"
        encrypted_tmp = tmpdir / filename
        kind = _snapshot(raw)
        size, digest = _encrypt_file(raw, encrypted_tmp, key)
        decoded = tmpdir / "verify.dump"
        decrypt_file(encrypted_tmp, decoded, key)
        _verify(decoded, kind)
        if destination:
            final = destination / filename
            staged = destination / f".{filename}.tmp"
            try:
                shutil.copyfile(encrypted_tmp, staged)
                os.chmod(staged, 0o600)
                with staged.open("rb") as fh:
                    os.fsync(fh.fileno())
                os.replace(staged, final)
                try:
                    directory_fd = os.open(destination, os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                except OSError:
                    pass
            finally:
                staged.unlink(missing_ok=True)
        else:
            final = encrypted_tmp
        if s3_ready:
            _upload_s3(final, filename)
            _prune_s3()
        if destination:
            try:
                retain = int(os.getenv("BACKUP_RETAIN_LOCAL", "14"))
            except (TypeError, ValueError):
                retain = 14
            retain = max(2, min(60, retain))
            old_files = sorted(destination.glob("yb-backup-*.dump.enc"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in old_files[retain:]:
                old.unlink(missing_ok=True)
        return {
            "filename": filename,
            "size_bytes": size,
            "sha256": digest,
            "verified": True,
            "destination": "local+s3" if destination and s3_ready else "local" if destination else "s3",
        }
