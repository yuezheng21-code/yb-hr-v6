"""Tests for Batch 2 optimizations: server-side JWT revocation on logout and S3/R2 object storage offloading in file_store."""
from __future__ import annotations

import io
import os
import unittest
from unittest.mock import patch

import bcrypt
from fastapi import HTTPException, Response
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from backend.database import Base
from backend.middleware.auth import SESSION_COOKIE_NAME, get_current_user, token_for
from backend.models.user import User
from backend.routers.auth import logout
from backend.services.file_store import file_response, read_bytes, store_bytes


def _make_request(path: str, cookie: str | None = None, bearer: str | None = None) -> Request:
    headers = []
    if cookie:
        headers.append((b"cookie", cookie.encode()))
    if bearer:
        headers.append((b"authorization", f"Bearer {bearer}".encode()))
    return Request({
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 443),
    })


class JwtRevocationAndFileStoreTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.user = User(
            username="revokable-user",
            password_hash=bcrypt.hashpw(b"test-password-123", bcrypt.gensalt()).decode(),
            display_name="Revokable User",
            role="hr",
            account_category="employee",
            is_active=True,
        )
        self.db.add(self.user)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_logout_immediately_revokes_existing_jwt_server_side(self):
        token = token_for(self.user, auth_time=1_700_000_000)
        # Before logout, token authenticates normally
        resolved = get_current_user(
            _make_request("/api/v1/auth/me", cookie=f"{SESSION_COOKIE_NAME}={token}"),
            credentials=None,
            db=self.db,
        )
        self.assertEqual(resolved.id, self.user.id)

        # Call logout with bearer token and db session
        resp = Response()
        logout(_make_request("/api/v1/auth/logout", bearer=token), resp, db=self.db)
        self.db.refresh(self.user)
        self.assertIsNotNone(self.user.token_revoked_before)
        self.assertGreaterEqual(self.user.token_revoked_before, 1_700_000_000)

        # Replaying the old token now raises 401
        with self.assertRaises(HTTPException) as ctx:
            get_current_user(
                _make_request("/api/v1/auth/me", cookie=f"{SESSION_COOKIE_NAME}={token}"),
                credentials=None,
                db=self.db,
            )
        self.assertEqual(ctx.exception.status_code, 401)

    def test_file_store_s3_offload_and_db_fallback(self):
        pdf_bytes = b"%PDF-1.4\n%test-pdf-content"
        bucket_store: dict[tuple[str, str], bytes] = {}

        class FakeS3Client:
            def put_object(self, Bucket, Key, Body, ContentType):
                bucket_store[(Bucket, Key)] = bytes(Body)

            def get_object(self, Bucket, Key):
                return {"Body": io.BytesIO(bucket_store[(Bucket, Key)])}

        env = {
            "FILE_S3_BUCKET": "yb-test-bucket",
            "FILE_S3_ACCESS_KEY_ID": "AKIA_TEST",
            "FILE_S3_SECRET_ACCESS_KEY": "SECRET_TEST",
            "FILE_S3_PREFIX": "hr-attachments",
        }
        with patch.dict(os.environ, env, clear=False), patch(
            "backend.services.file_store._s3_client", return_value=FakeS3Client()
        ):
            blob = store_bytes(self.db, pdf_bytes, "contract.pdf", "application/pdf", "admin")
            self.db.commit()
            self.assertIsNotNone(blob.storage_key)
            self.assertTrue(blob.storage_key.startswith("hr-attachments/"))
            # Inline DB data is omitted when S3 offload succeeds
            self.assertIsNone(blob.data)
            # Reading back fetches from S3 transparently
            self.assertEqual(read_bytes(blob), pdf_bytes)
            resp = file_response(blob, inline=True)
            self.assertEqual(resp.body, pdf_bytes)

        # Fallback: if S3 upload fails, store_bytes falls back to inline DB bytes without failing the upload
        class FailingS3Client:
            def put_object(self, **kwargs):
                raise RuntimeError("S3 temporarily unreachable")

        with patch.dict(os.environ, env, clear=False), patch(
            "backend.services.file_store._s3_client", return_value=FailingS3Client()
        ):
            fallback_blob = store_bytes(self.db, pdf_bytes, "fallback.pdf", "application/pdf", "admin")
            self.db.commit()
            self.assertIsNone(fallback_blob.storage_key)
            self.assertEqual(fallback_blob.data, pdf_bytes)
            self.assertEqual(read_bytes(fallback_blob), pdf_bytes)


if __name__ == "__main__":
    unittest.main()
