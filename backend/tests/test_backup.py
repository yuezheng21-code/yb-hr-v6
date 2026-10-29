import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine

from backend.services import backup


class EncryptedBackupTests(unittest.TestCase):
    def test_sqlite_snapshot_is_encrypted_and_restorable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = create_engine(f"sqlite:///{root / 'source.sqlite'}")
            with source.begin() as connection:
                connection.exec_driver_sql("CREATE TABLE sample (value TEXT NOT NULL)")
                connection.exec_driver_sql("INSERT INTO sample(value) VALUES ('durable row')")
            original_engine = backup.engine
            original_url = backup.DATABASE_URL
            backup.engine = source
            backup.DATABASE_URL = f"sqlite:///{root / 'source.sqlite'}"
            env = {
                "BACKUP_ENCRYPTION_KEY": "1a" * 32,
                "BACKUP_LOCAL_DIR": str(root / "backups"),
                "BACKUP_INTERVAL_HOURS": "24",
            }
            try:
                with patch.dict(os.environ, env, clear=False):
                    for key in ("BACKUP_S3_BUCKET", "BACKUP_S3_ACCESS_KEY_ID", "BACKUP_S3_SECRET_ACCESS_KEY"):
                        os.environ.pop(key, None)
                    result = backup.perform_backup()
                    encrypted = root / "backups" / result["filename"]
                    self.assertTrue(encrypted.exists())
                    self.assertTrue(result["verified"])
                    self.assertNotIn(b"durable row", encrypted.read_bytes())
                    restored = root / "restored.sqlite"
                    backup.decrypt_file(encrypted, restored, bytes.fromhex(env["BACKUP_ENCRYPTION_KEY"]))
                    db = sqlite3.connect(f"file:{restored}?mode=ro", uri=True)
                    try:
                        self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
                        self.assertEqual(db.execute("SELECT value FROM sample").fetchone()[0], "durable row")
                    finally:
                        db.close()
            finally:
                backup.engine = original_engine
                backup.DATABASE_URL = original_url
                source.dispose()

    def test_invalid_interval_falls_back_to_daily_schedule(self):
        with patch.dict(os.environ, {"BACKUP_INTERVAL_HOURS": "not-a-number"}, clear=False):
            self.assertEqual(backup.configuration()["interval_hours"], 24)

    def test_object_storage_retention_deletes_only_snapshots_beyond_limit(self):
        class FakePaginator:
            def paginate(self, **kwargs):
                now = datetime.now(timezone.utc)
                return [{"Contents": [
                    {"Key": "yb-hr-backups/yb-backup-20261003T020000Z.dump.enc", "LastModified": now},
                    {"Key": "yb-hr-backups/yb-backup-20261002T020000Z.dump.enc", "LastModified": now - timedelta(days=1)},
                    {"Key": "yb-hr-backups/yb-backup-20261001T020000Z.dump.enc", "LastModified": now - timedelta(days=2)},
                    # Not a snapshot written by perform_backup(): never pruned, however old.
                    {"Key": "yb-hr-backups/manual-export.dump.enc", "LastModified": now - timedelta(days=30)},
                ]}]

        class FakeClient:
            def __init__(self):
                self.deleted = []

            def get_paginator(self, name):
                self.paginator_name = name
                return FakePaginator()

            def delete_object(self, **kwargs):
                self.deleted.append(kwargs["Key"])

        client = FakeClient()
        env = {"BACKUP_S3_BUCKET": "bucket", "BACKUP_RETAIN_S3": "2"}
        with patch.dict(os.environ, env, clear=False), patch.object(backup, "_s3_client", return_value=client):
            backup._prune_s3()
        self.assertEqual(client.deleted, ["yb-hr-backups/yb-backup-20261001T020000Z.dump.enc"])


if __name__ == "__main__":
    unittest.main()
