import os
import sqlite3
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
